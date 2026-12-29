"""Device quirks reported in issues. Add a class + register it to model a new one."""

from __future__ import annotations

from collections import deque
from typing import Any

from .base import CommandResult, SimDevice

QUIRKS: dict[str, type[Quirk]] = {}


def register(name: str):  # noqa: ANN201
    def deco(cls: type[Quirk]) -> type[Quirk]:
        cls.name = name
        QUIRKS[name] = cls
        return cls

    return deco


def make_quirk(spec: dict[str, Any]) -> Quirk:
    kind = spec.get("type")
    if kind not in QUIRKS:
        raise ValueError(f"unknown quirk {kind!r} (known: {sorted(QUIRKS)})")
    return QUIRKS[kind]({k: v for k, v in spec.items() if k != "type"})


class Quirk:
    name = ""

    def __init__(self, params: dict[str, Any]) -> None:
        self.p = params

    def before_command(self, dev: SimDevice, service: str, data: dict[str, Any], now: float) -> CommandResult | None:
        return None

    def after_command(
        self, dev: SimDevice, service: str, data: dict[str, Any], now: float, result: CommandResult
    ) -> None:
        return None

    def on_step(self, dev: SimDevice, dt: float, now: float) -> None:
        return None

    def transform_attributes(self, dev: SimDevice, attrs: dict[str, Any], now: float) -> dict[str, Any]:
        return attrs

    def state_override(self, dev: SimDevice, now: float) -> str | None:
        return None

    def suppress_report(self, dev: SimDevice, now: float) -> bool:
        """True: the integration writes no state now (``last_reported`` stays)."""
        return False

    def snapshot(self) -> dict[str, Any]:
        return {}

    def restore(self, data: dict[str, Any]) -> None:
        return None


def _temps(data: dict[str, Any]) -> list[float]:
    return [float(data[k]) for k in ("temperature", "target_temp_low", "target_temp_high") if data.get(k) is not None]


@register("reject_values")
class RejectValues(Quirk):
    """Device-side validation (#396 Dyson Kelvin range, #162 Sonoff rejects 0). ``silent``: the
    integration takes the call without error and the device keeps its setpoint (#619).
    ``mode_min``: a floor per hvac mode below the reported ``min_temp`` (#624, #628).
    ``max``: the device's own maximum below the reported ``max_temp`` (Eurotronic SPZB0001, #688).
    ``validation``: the refusal is a ``ServiceValidationError`` (Mitsubishi WF-RAC, #628)."""

    def before_command(self, dev, service, data, now):  # noqa: ANN001, ANN201
        if service != "set_temperature":
            return None
        message = self.p.get("message", "value rejected by device")
        invalid = bool(self.p.get("validation"))
        refuse = CommandResult(True) if self.p.get("silent") else CommandResult(False, message, invalid=invalid)
        floor = self.p.get("mode_min", {}).get(data.get("hvac_mode") or dev.hvac_mode)
        for value in _temps(data):
            if value in [float(v) for v in self.p.get("values", [])]:
                return refuse
            if floor is not None and value < float(floor):
                return refuse
            if "max" in self.p and value > float(self.p["max"]):
                return refuse
            kelvin = self.p.get("kelvin_range")
            if kelvin and not (kelvin[0] <= dev.to_c(value) + 273.15 <= kelvin[1]):
                return CommandResult(False, message)
        return None


@register("duty_cycle")
class DutyCycle(Quirk):
    """Radio duty-cycle budget (#317 Homematic): too many frames per hour get rejected.
    ``charge_rejected``: a refused command still costs airtime (the CCU retries it, #626), so a
    sender that repeats it keeps the budget exhausted."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.sent: deque[float] = deque()

    def before_command(self, dev, service, data, now):  # noqa: ANN001, ANN201
        while self.sent and now - self.sent[0] > 3600:
            self.sent.popleft()
        if len(self.sent) >= int(self.p.get("budget_per_hour", 30)):
            if self.p.get("charge_rejected"):
                self.sent.append(now)
            return CommandResult(False, self.p.get("reject_message", "duty cycle exhausted"))
        self.sent.append(now)
        return None

    def snapshot(self):  # noqa: ANN201
        return {"sent": list(self.sent)}

    def restore(self, data):  # noqa: ANN001, ANN201
        self.sent = deque(data.get("sent", []))


@register("command_side_effect")
class CommandSideEffect(Quirk):
    """A command shortly after another has a side effect (#337 Midea turns off)."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.last_after: float | None = None

    def after_command(self, dev, service, data, now, result):  # noqa: ANN001, ANN201
        if not result.ok:
            return
        if (
            service == self.p.get("then")
            and self.last_after is not None
            and now - self.last_after <= float(self.p.get("within_s", 2))
        ):
            if self.p.get("effect", "turn_off") == "turn_off":
                dev.force_mode("off")
        if service == self.p.get("after") or (
            service == "set_temperature" and data.get("hvac_mode") and self.p.get("after") == "set_hvac_mode"
        ):
            self.last_after = now


@register("state_lag")
class StateLag(Quirk):
    """Reported state trails commands by ``seconds`` (cloud polling, slow radios; #436)."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.frozen: dict[str, Any] | None = None
        self.frozen_state: str | None = None
        self.until = 0.0
        self.pending = False

    def before_command(self, dev, service, data, now):  # noqa: ANN001, ANN201
        if self.frozen is None or now >= self.until:
            self.pending = True
            self._capture_next = (dev.state(now), dev.attributes(now))
        return None

    def after_command(self, dev, service, data, now, result):  # noqa: ANN001, ANN201
        if self.pending and result.ok and result.changed:
            self.frozen_state, self.frozen = self._capture_next
            self.until = now + float(self.p.get("seconds", 30))
        self.pending = False

    def transform_attributes(self, dev, attrs, now):  # noqa: ANN001, ANN201
        if self.frozen is not None and now < self.until:
            return {**self.frozen, "current_temperature": attrs.get("current_temperature")}
        self.frozen = None
        return attrs

    def state_override(self, dev, now):  # noqa: ANN001, ANN201
        if self.frozen is not None and now < self.until:
            return self.frozen_state
        return None


@register("no_state_feedback")
class NoStateFeedback(Quirk):
    """IR device (#416, #298): every frame beeps; optionally the state is unknown."""

    def after_command(self, dev, service, data, now, result):  # noqa: ANN001, ANN201
        if result.ok and self.p.get("beep_per_command", True):
            dev.counters.beeps += 1

    def transform_attributes(self, dev, attrs, now):  # noqa: ANN001, ANN201
        if not self.p.get("current_temperature", False):
            attrs = {**attrs, "current_temperature": None}
        if self.p.get("hvac_action", False) is False:
            attrs.pop("hvac_action", None)
        return attrs

    def state_override(self, dev, now):  # noqa: ANN001, ANN201
        return "unknown" if self.p.get("state") == "unknown" else None


@register("report_on_change")
class ReportOnChange(Quirk):
    """Push integration that writes the HA state only when state or attributes change: a call
    the integration refuses and a unit holding its values leave ``last_reported`` where it was.
    Without ``current_temperature`` (``no_state_feedback``) the entity stays silent for as long
    as nothing changes on it (#628 follow-up; polling integrations write on every poll)."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.shown: tuple[str, str] | None = None

    def suppress_report(self, dev, now):  # noqa: ANN001, ANN201
        shown = (dev.state(now), repr(sorted(dev.attributes(now).items())))
        if shown == self.shown:
            return True
        self.shown = shown
        return False


@register("availability")
class Availability(Quirk):
    """Unavailable after HA start (#437, #181), offline when held off (#183), flapping."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.off_since: float | None = None
        self.asleep = False

    def _down(self, dev: SimDevice, now: float) -> bool:
        after_start = float(self.p.get("unavailable_after_start_s", 0))
        if after_start and now - dev.boot_time < after_start:
            return True
        if self.asleep:
            return True
        flap = self.p.get("flap")
        if flap:
            every, dur = float(flap["every_s"]), float(flap["for_s"])
            return (now - dev.boot_time) % every > every - dur
        return False

    def on_step(self, dev, dt, now):  # noqa: ANN001, ANN201
        limit = self.p.get("offline_when_off_after_s")
        if limit:
            if dev.hvac_mode == "off":
                self.off_since = self.off_since if self.off_since is not None else now
                if now - self.off_since >= float(limit):
                    self.asleep = True
            else:
                self.off_since = None
        if self.asleep:
            checkin = float(self.p.get("checkin_s", 0) or 0)
            if checkin and self.off_since is not None and (now - self.off_since) % checkin < dt:
                self.asleep = False
                self.off_since = now
        dev.available = not self._down(dev, now)

    def snapshot(self):  # noqa: ANN201
        return {"off_since": self.off_since, "asleep": self.asleep}

    def restore(self, data):  # noqa: ANN001, ANN201
        self.off_since = data.get("off_since")
        self.asleep = data.get("asleep", False)


@register("rounding")
class Rounding(Quirk):
    """Device shows whole degrees (Ecobee, many ACs; #416 dedup, #396 cap)."""

    def transform_attributes(self, dev, attrs, now):  # noqa: ANN001, ANN201
        if not self.p.get("whole_degrees", True):
            return attrs
        out = dict(attrs)
        for key in ("temperature", "target_temp_low", "target_temp_high", "current_temperature"):
            if out.get(key) is not None:
                out[key] = float(round(out[key]))
        return out


@register("off_unsupported")
class OffUnsupported(Quirk):
    """Marker: the profile omits "off" from hvac_modes (#199); HA rejects the service."""


@register("mode_switch_restores_setpoint")
class ModeSwitchRestoresSetpoint(Quirk):
    """Switched on from off, the device takes the new setpoint and falls back to the one it
    had before ``delay_s`` later, also when the setpoint came right after the mode (tado X over
    Matter: heat and 29 °C in the same second, 5 °C again 3 s later). A setpoint sent once
    the fallback is through stays (the real unit kept the 29 sent again 5.5 min later)."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.before: tuple[str, float] | None = None
        self.restore_at: float | None = None
        self.restore_to: float | None = None

    def before_command(self, dev, service, data, now):  # noqa: ANN001, ANN201
        self.before = (dev.hvac_mode, dev.target)
        return None

    def after_command(self, dev, service, data, now, result):  # noqa: ANN001, ANN201
        if not result.ok or self.before is None:
            return
        mode_before, target_before = self.before
        if mode_before == "off" and dev.hvac_mode != "off":
            self.restore_at = now + float(self.p.get("delay_s", 3))
            self.restore_to = target_before

    def on_step(self, dev, dt, now):  # noqa: ANN001, ANN201
        if self.restore_at is not None and now >= self.restore_at:
            if dev.hvac_mode != "off" and self.restore_to is not None:
                dev.target = self.restore_to
            self.restore_at = None

    def snapshot(self):  # noqa: ANN201
        return {"restore_at": self.restore_at, "restore_to": self.restore_to}

    def restore(self, data):  # noqa: ANN001, ANN201
        self.restore_at = data.get("restore_at")
        self.restore_to = data.get("restore_to")


@register("lost_off")
class LostOff(Quirk):
    """The off (and the setpoint sent right before it) never reaches the device, while HA shows
    what the integration assumed after sending: "off" at the sent setpoint. The device runs on;
    ``revert_after_s`` later its next report shows its own setpoint again, the mode stays "off"
    (Zigbee2MQTT and a Tuya TRV that heated for 13 h behind "off"). From ``after_s`` after HA
    start, the next ``count`` offs sent while the device is on are lost."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.lost = 0
        self.shown: float | None = None
        self.since: float | None = None
        self.setpoint_sent: tuple[float, float] | None = None  # (time, setpoint before it)

    def before_command(self, dev, service, data, now):  # noqa: ANN001, ANN201
        if service == "set_temperature" and not data.get("hvac_mode"):
            self.setpoint_sent = (now, dev.target)
            return None
        if service != "set_hvac_mode" or data.get("hvac_mode") != "off":
            return None
        if now - dev.boot_time < float(self.p.get("after_s", 0)) or self.lost >= int(self.p.get("count", 1)):
            return None
        if dev.hvac_mode == "off" and self.since is None:
            return None
        self.lost += 1
        shown = dev.target
        if self.setpoint_sent is not None and now - self.setpoint_sent[0] <= 2:
            dev.target = self.setpoint_sent[1]
        if self.since is None:
            self.shown, self.since = shown, now
        return CommandResult(True)

    def after_command(self, dev, service, data, now, result):  # noqa: ANN001, ANN201
        # An off that got through, or a switch-on: the integration shows the device again
        mode = data.get("hvac_mode")
        if self.since is not None and result.ok and (result.changed or mode not in (None, "off")):
            self.shown = self.since = None

    def transform_attributes(self, dev, attrs, now):  # noqa: ANN001, ANN201
        if self.since is None:
            return attrs
        out = {**attrs, "hvac_mode": "off"}
        if now - self.since < float(self.p.get("revert_after_s", 2200)):
            out["temperature"] = self.shown
        return out

    def state_override(self, dev, now):  # noqa: ANN001, ANN201
        return "off" if self.since is not None else None

    def snapshot(self):  # noqa: ANN201
        return {"lost": self.lost, "shown": self.shown, "since": self.since}

    def restore(self, data):  # noqa: ANN001, ANN201
        self.lost = data.get("lost", 0)
        self.shown = data.get("shown")
        self.since = data.get("since")


@register("setpoint_limit")
class SetpointLimit(Quirk):
    """The device keeps a setpoint within its own ``min``..``max``, narrower than the range the
    integration reports: a Daikin heats up to 31 while HA shows 7..35 (#620), a Gree takes 8 and
    keeps 16 (#617). The integration shows the sent value for ``report_after_s`` first (0: it
    reads the device back at once)."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.shown: float | None = None
        self.held: float | None = None
        self.until = 0.0

    def after_command(self, dev, service, data, now, result):  # noqa: ANN001, ANN201
        if not result.ok or service != "set_temperature" or data.get("temperature") is None:
            return
        sent = dev.target
        kept = min(max(sent, float(self.p.get("min", dev.min_temp))), float(self.p.get("max", dev.max_temp)))
        self.shown = None
        if kept == sent:
            return
        dev.target = kept
        if float(self.p.get("report_after_s", 0)) > 0:
            self.shown, self.held = sent, kept
            self.until = now + float(self.p["report_after_s"])

    def transform_attributes(self, dev, attrs, now):  # noqa: ANN001, ANN201
        if self.shown is None or now >= self.until or dev.target != self.held:
            self.shown = None
            return attrs
        return {**attrs, "temperature": self.shown}

    def snapshot(self):  # noqa: ANN201
        return {"shown": self.shown, "held": self.held, "until": self.until}

    def restore(self, data):  # noqa: ANN001, ANN201
        self.shown, self.held = data.get("shown"), data.get("held")
        self.until = data.get("until", 0.0)


@register("write_cache")
class WriteCache(Quirk):
    """The integration shows a written setpoint as sent while the device keeps it on its own
    ``device_step`` grid (``rounding`` floor or nearest) and reports that ``report_after_s``
    later (ZHA: zigpy caches the written value, a SONOFF TRVZB answered 23.9 with 23.5; #589).
    A turn on the device shows at once."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.shown: float | None = None
        self.held: float | None = None
        self.until = 0.0

    def after_command(self, dev, service, data, now, result):  # noqa: ANN001, ANN201
        if not result.ok or service != "set_temperature" or data.get("temperature") is None:
            return
        sent = float(data["temperature"])
        step = float(self.p.get("device_step", 0.5))
        cells = sent / step + 1e-9
        kept = (cells // 1 if self.p.get("rounding", "floor") == "floor" else round(cells)) * step
        dev.target = round(min(max(kept, dev.min_temp), dev.max_temp), 2)
        self.shown, self.held = sent, dev.target
        self.until = now + float(self.p.get("report_after_s", 60))

    def transform_attributes(self, dev, attrs, now):  # noqa: ANN001, ANN201
        if self.shown is None or now >= self.until or dev.target != self.held:
            self.shown = None
            return attrs
        return {**attrs, "temperature": self.shown}

    def snapshot(self):  # noqa: ANN201
        return {"shown": self.shown, "held": self.held, "until": self.until}

    def restore(self, data):  # noqa: ANN001, ANN201
        self.shown, self.held = data.get("shown"), data.get("held")
        self.until = data.get("until", 0.0)


@register("lost_valve_writes")
class LostValveWrites(Quirk):
    """Valve degree writes from ``after_s`` to ``after_s + for_s`` after HA start never reach the
    TRV, while the call returns without error and the number entities keep the old degrees
    (Zigbee2MQTT publishes the write, the Zigbee delivery fails behind a dead router; #640).
    ``error``: the call fails with this message instead (ZHA waits for the answer, #626)."""

    def before_command(self, dev, service, data, now):  # noqa: ANN001, ANN201
        if not service.startswith("set_valve_"):
            return None
        since_start = now - dev.boot_time
        after = float(self.p.get("after_s", 0))
        if after <= since_start < after + float(self.p.get("for_s", 0)):
            error = self.p.get("error")
            return CommandResult(False, error) if error else CommandResult(True)
        return None


@register("heat_mode_boost")
class HeatModeBoost(Quirk):
    """HA's Netatmo integration (#562): ``set_hvac_mode(heat)`` is the boost preset (valves
    manual at max_temp, thermostats max), a setpoint is the manual mode, which a poll reports as
    "auto". The cloud applies the boost ``delay_s`` after the call, so it lands after the setpoint
    sent right behind it and stays until the next setpoint (assumed order; the reporter saw the
    device alternate between boost and RoomMind's setpoint every few minutes). Not modelled:
    "heat" on a device already showing "heat" returns it to its schedule in HA."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.boost_at: float | None = None

    def after_command(self, dev, service, data, now, result):  # noqa: ANN001, ANN201
        if not result.ok:
            return
        if service == "set_hvac_mode" and data.get("hvac_mode") == "heat":
            self.boost_at = now + float(self.p.get("delay_s", 60))
        elif service == "set_temperature":
            dev.force_mode("auto")

    def on_step(self, dev, dt, now):  # noqa: ANN001, ANN201
        if self.boost_at is not None and now >= self.boost_at:
            dev.force_mode("heat")
            dev.target = dev.limits()[1]
            self.boost_at = None

    def snapshot(self):  # noqa: ANN201
        return {"boost_at": self.boost_at}

    def restore(self, data):  # noqa: ANN001, ANN201
        self.boost_at = data.get("boost_at")


@register("heat_flag_boost")
class HeatFlagBoost(Quirk):
    """Eurotronic SPZB0001 over deCONZ (#687): the mode "heat" sets the device's boost flag. The
    valve opens fully and the setpoint reads ``boost_target`` until ``for_s`` have passed or a
    setpoint or another mode arrives; then the device is back in "auto" (its manual heating), after
    ``for_s`` on the setpoint from before. The integration ignores a mode sent with a setpoint, so
    that neither boosts nor switches on. List it after ``reject_values``: a refused setpoint must
    not get here, it leaves the boost running."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.until: float | None = None
        self.kept: float | None = None
        self.before: tuple[str, float] | None = None

    def before_command(self, dev, service, data, now):  # noqa: ANN001, ANN201
        self.before = (dev.hvac_mode, dev.target)
        return None

    def after_command(self, dev, service, data, now, result):  # noqa: ANN001, ANN201
        before, self.before = self.before, None
        if before is None or not result.ok:
            return
        mode, target = before
        if service == "set_temperature":
            dev.force_mode("auto" if mode == "heat" else mode)
            self.until = None
        elif service == "set_hvac_mode" and data.get("hvac_mode") == "heat":
            self.kept = target if self.until is None else self.kept
            self.until = now + float(self.p.get("for_s", 960))
            dev.target = float(self.p.get("boost_target", 30))
        elif service == "set_hvac_mode" and self.until is not None:
            dev.target = self.kept
            self.until = None

    def on_step(self, dev, dt, now):  # noqa: ANN001, ANN201
        if self.until is not None and now >= self.until:
            dev.force_mode("auto")
            dev.target = self.kept
            self.until = None

    def snapshot(self):  # noqa: ANN201
        return {"until": self.until, "kept": self.kept}

    def restore(self, data):  # noqa: ANN001, ANN201
        self.until, self.kept = data.get("until"), data.get("kept")


@register("late_first_state")
class LateFirstState(Quirk):
    """Push integration (MQTT) after a restart of HA: unavailable, then unknown without values until
    the device's first message (#714, #715). Not at the start of the scenario."""

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.first_boot: float | None = None

    def state_override(self, dev, now):  # noqa: ANN001, ANN201
        if not dev.boot_time:
            return None
        if self.first_boot is None:
            self.first_boot = dev.boot_time
        if dev.boot_time == self.first_boot:
            return None
        age = now - dev.boot_time
        if age < float(self.p.get("unavailable_s", 0)):
            return "unavailable"
        return "unknown" if age < float(self.p.get("unknown_s", 60)) else None

    def transform_attributes(self, dev, attrs, now):  # noqa: ANN001, ANN201
        if self.state_override(dev, now) is None:
            return attrs
        hidden = ("temperature", "target_temp_low", "target_temp_high", "current_temperature", "hvac_action")
        return {k: None if k in hidden else v for k, v in attrs.items()}

    def snapshot(self):  # noqa: ANN201
        return {"first_boot": self.first_boot}

    def restore(self, data):  # noqa: ANN001, ANN201
        self.first_boot = data.get("first_boot")
