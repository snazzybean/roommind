"""CSV-based rolling history store for RoomMind analytics."""

from __future__ import annotations

import csv
import logging
import os
import time

from ..const import MODE_COOLING, MODE_DEHUMIDIFYING, MODE_HEATING, MODE_HUMIDIFYING

_LOGGER = logging.getLogger(__name__)

MODEL_INPUT_FIELDS = ("model_power", "model_solar", "model_residual", "model_occupancy")

DETAIL_FIELDS = [
    "timestamp",
    "room_temp",
    "outdoor_temp",
    "target_temp",
    "mode",
    "predicted_temp",
    "window_open",
    "heating_power",
    "solar_irradiance",
    "blind_position",
    "cover_reason",
    "device_setpoint",
    "occupancy",
    "humidity",
    "heat_target",
    "cool_target",
    "target_reason",
    "mold_boost",
    "price",
    "price_level",
    "price_shift",
    # Runs starting at this row, summed per history bucket: the bucket keeps only its first
    # mode, its transitions lose the short runs
    "heat_starts",
    "cool_starts",
    # Extremes of a history bucket: a short run peaks inside it, the bucket mean hides the peak
    "room_temp_max",
    "room_temp_min",
    # Room air CO2 in ppm (#267) and particulate matter (µg/m³)
    "co2",
    "pm25",
    "pm10",
    # Humidity control telemetry
    "humidity_action",
    "humidify_target",
    "dehumidify_target",
    "humidifying_power",
    "humidify_starts",
    "dehumidify_starts",
    # What the model learned from (analytics backtest): signed delivered power share
    # (+ heating, - cooling), sun behind the covers, residual heat share, occupancy
    *MODEL_INPUT_FIELDS,
    # Boiler flow temperature (global sensor), display only (#251)
    "flow_temp",
]
START_FIELDS = {MODE_HEATING: "heat_starts", MODE_COOLING: "cool_starts"}
HUMIDITY_START_FIELDS = {MODE_HUMIDIFYING: "humidify_starts", MODE_DEHUMIDIFYING: "dehumidify_starts"}

PLANT_DETAIL_FIELDS = [
    "timestamp",
    "state",
    "supply_temp",
    "target_supply_temp",
    "return_temp",
    "dhw_temp",
    "dhw_supply_temp",
    "flue_temp",
    "feeder_temp",
    "delta_t",
    "blower_pct",
    "feeder_duty_pct",
    "real_efficiency_pct",
    "thermal_kw",
    "burn_rate_per_h",
    "burn_rate_per_24h",
    "fuel_consumed_today",
    "fuel_remaining_kg",
    "cost_today",
    "avg_radiator_temp",
    "distribution_temp_drop_k",
    "distribution_loss_kw",
    "distribution_loss_pct",
    "ch_pump_active",
    "dhw_pump_active",
]
DETAIL_MAX_AGE = 48 * 3600  # 48 hours
HISTORY_MAX_AGE = 90 * 24 * 3600  # 90 days


class HistoryStore:
    """Per-room CSV rolling buffer for analytics data."""

    def __init__(self, base_dir: str) -> None:
        self._base_dir = base_dir
        self._last_mode: dict[str, str] = {}
        self._last_humidity_action: dict[str, str] = {}

    def _ensure_dir(self) -> None:
        os.makedirs(self._base_dir, exist_ok=True)

    @staticmethod
    def _is_safe_id(area_id: str) -> bool:
        """True when the id cannot point outside the history directory ('../x', absolute paths)."""
        return bool(area_id) and os.path.basename(area_id) == area_id and "\0" not in area_id

    def _room_path(self, area_id: str, kind: str) -> str:
        if not self._is_safe_id(area_id):
            raise ValueError(f"Unsafe room id for history files: {area_id!r}")
        return os.path.join(self._base_dir, f"{area_id}_{kind}.csv")

    def _detail_path(self, area_id: str) -> str:
        return self._room_path(area_id, "detail")

    def _history_path(self, area_id: str) -> str:
        return self._room_path(area_id, "history")

    def _plant_path(self, plant_id: str, kind: str) -> str:
        if not self._is_safe_id(plant_id):
            raise ValueError(f"Unsafe plant id for history files: {plant_id!r}")
        return os.path.join(self._base_dir, f"_plant_{plant_id}_{kind}.csv")

    @staticmethod
    def _migrate_header(path: str, fields: list[str] | None = None) -> None:
        """Rewrite CSV with current header if columns changed."""
        target_fields = fields or DETAIL_FIELDS
        if not os.path.isfile(path):
            return
        try:
            with open(path, newline="") as f:
                reader = csv.DictReader(f)
                if reader.fieldnames == target_fields:
                    return
                rows = list(reader)
            with open(path, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=target_fields, extrasaction="ignore")
                writer.writeheader()
                for row in rows:
                    writer.writerow({k: row.get(k, "") for k in target_fields})
        except Exception:  # noqa: BLE001
            pass

    def record(self, area_id: str, data: dict, timestamp: float | None = None) -> None:
        """Append a data point to the detail CSV."""
        self._ensure_dir()
        ts = timestamp or time.time()
        path = self._detail_path(area_id)
        self._migrate_header(path)
        mode = data.get("mode", "")
        if area_id not in self._last_mode:
            last = self.read_detail(area_id)[-1:]
            self._last_mode[area_id] = last[0].get("mode", "") if last else mode
            self._last_humidity_action[area_id] = (
                last[0].get("humidity_action", "") if last else data.get("humidity_action", "")
            )
        previous = self._last_mode[area_id]
        self._last_mode[area_id] = mode
        h_action = data.get("humidity_action", "") or ""
        prev_h_action = self._last_humidity_action.get(area_id, h_action)
        self._last_humidity_action[area_id] = h_action

        with open(path, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=DETAIL_FIELDS)
            if os.path.getsize(path) == 0:
                writer.writeheader()
            writer.writerow(
                {
                    "timestamp": ts,
                    "room_temp": data.get("room_temp", ""),
                    "outdoor_temp": data.get("outdoor_temp", ""),
                    "target_temp": data.get("target_temp", ""),
                    "mode": data.get("mode", ""),
                    "predicted_temp": data.get("predicted_temp", ""),
                    "window_open": data.get("window_open", ""),
                    "heating_power": data.get("heating_power", ""),
                    "solar_irradiance": data.get("solar_irradiance", ""),
                    "blind_position": data.get("blind_position", ""),
                    "cover_reason": data.get("cover_reason", ""),
                    "device_setpoint": data.get("device_setpoint", ""),
                    "occupancy": data.get("occupancy", ""),
                    "humidity": data.get("humidity", ""),
                    "heat_target": data.get("heat_target", ""),
                    "cool_target": data.get("cool_target", ""),
                    "target_reason": data.get("target_reason", ""),
                    "mold_boost": data.get("mold_boost", ""),
                    "price": data.get("price", ""),
                    "price_level": data.get("price_level", ""),
                    "price_shift": data.get("price_shift", ""),
                    "co2": data.get("co2", ""),
                    "pm25": data.get("pm25", ""),
                    "pm10": data.get("pm10", ""),
                    "humidity_action": h_action,
                    "humidify_target": data.get("humidify_target", ""),
                    "dehumidify_target": data.get("dehumidify_target", ""),
                    "humidifying_power": data.get("humidifying_power", ""),
                    **{field: data.get(field, "") for field in MODEL_INPUT_FIELDS},
                    "flow_temp": data.get("flow_temp", ""),
                    **{key: int(mode == run and previous != run) for run, key in START_FIELDS.items()},
                    **{
                        key: int(h_action == run and prev_h_action != run) for run, key in HUMIDITY_START_FIELDS.items()
                    },
                }
            )

    def record_plant(self, plant_id: str, data: dict, timestamp: float | None = None) -> None:
        """Append a heat plant telemetry point to its detail CSV."""
        self._ensure_dir()
        ts = timestamp or time.time()
        path = self._plant_path(plant_id, "detail")
        self._migrate_header(path, PLANT_DETAIL_FIELDS)

        def _opt(key: str) -> object:
            v = data.get(key)
            return v if v is not None else ""

        with open(path, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=PLANT_DETAIL_FIELDS)
            if os.path.getsize(path) == 0:
                writer.writeheader()
            writer.writerow(
                {
                    "timestamp": ts,
                    "state": data.get("state", ""),
                    "supply_temp": _opt("supply_temp"),
                    "target_supply_temp": _opt("target_supply_temp"),
                    "return_temp": _opt("return_temp"),
                    "dhw_temp": _opt("dhw_temp"),
                    "dhw_supply_temp": _opt("dhw_supply_temp"),
                    "flue_temp": _opt("flue_temp"),
                    "feeder_temp": _opt("feeder_temp"),
                    "delta_t": _opt("delta_t"),
                    "blower_pct": _opt("blower_pct"),
                    "feeder_duty_pct": _opt("feeder_duty_pct"),
                    "real_efficiency_pct": _opt("real_efficiency_pct"),
                    "thermal_kw": data.get("current_thermal_kw", ""),
                    "burn_rate_per_h": data.get("burn_rate_per_h", ""),
                    "burn_rate_per_24h": _opt("burn_rate_per_24h"),
                    "fuel_consumed_today": data.get("fuel_consumed_today", ""),
                    "fuel_remaining_kg": _opt("fuel_remaining_kg"),
                    "cost_today": data.get("cost_today", ""),
                    "avg_radiator_temp": _opt("avg_radiator_temp"),
                    "distribution_temp_drop_k": _opt("distribution_temp_drop_k"),
                    "distribution_loss_kw": _opt("distribution_loss_kw"),
                    "distribution_loss_pct": _opt("distribution_loss_pct"),
                    "ch_pump_active": bool(data.get("ch_pump_active", False)),
                    "dhw_pump_active": bool(data.get("dhw_pump_active", False)),
                }
            )

    def read_plant_detail(
        self,
        plant_id: str,
        max_age: float | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
    ) -> list[dict]:
        """Read heat plant detail CSV rows."""
        if not self._is_safe_id(plant_id):
            return []
        return self._read_csv(self._plant_path(plant_id, "detail"), max_age, start_ts, end_ts)

    def read_plant_history(
        self,
        plant_id: str,
        max_age: float | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
    ) -> list[dict]:
        """Read heat plant downsampled history CSV rows."""
        if not self._is_safe_id(plant_id):
            return []
        return self._read_csv(self._plant_path(plant_id, "history"), max_age, start_ts, end_ts)

    def rotate_plant(self, plant_id: str) -> None:
        """Downsample old heat plant detail rows to history and trim."""
        if not self._is_safe_id(plant_id):
            return
        now = time.time()
        detail_rows = self.read_plant_detail(plant_id)
        cutoff = now - DETAIL_MAX_AGE
        keep = []
        archive = []
        for r in detail_rows:
            ts = self._safe_ts(r)
            if ts <= 0:
                continue
            if ts >= cutoff:
                keep.append(r)
            else:
                archive.append(r)
        if archive:
            downsampled = self._downsample_plant(archive, bucket_seconds=300)
            hist_path = self._plant_path(plant_id, "history")
            self._migrate_header(hist_path, PLANT_DETAIL_FIELDS)
            exists = os.path.isfile(hist_path)
            with open(hist_path, "a", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=PLANT_DETAIL_FIELDS)
                if not exists:
                    writer.writeheader()
                writer.writerows(downsampled)
        self._rewrite_csv(self._plant_path(plant_id, "detail"), keep, PLANT_DETAIL_FIELDS)
        history_rows = self.read_plant_history(plant_id)
        history_cutoff = now - HISTORY_MAX_AGE
        trimmed = [r for r in history_rows if self._safe_ts(r) >= history_cutoff]
        if len(trimmed) < len(history_rows):
            self._rewrite_csv(self._plant_path(plant_id, "history"), trimmed, PLANT_DETAIL_FIELDS)

    def _downsample_plant(self, rows: list[dict], bucket_seconds: int) -> list[dict]:
        if not rows:
            return []
        buckets: dict[int, list[dict]] = {}
        for row in rows:
            ts = self._safe_ts(row)
            if ts <= 0:
                continue
            buckets.setdefault(int(ts // bucket_seconds), []).append(row)
        result = []
        for bk in sorted(buckets):
            bucket = buckets[bk]
            avg_row: dict = {
                "timestamp": bk * bucket_seconds,
                "state": bucket[0].get("state", ""),
                "ch_pump_active": bucket[0].get("ch_pump_active", ""),
                "dhw_pump_active": bucket[0].get("dhw_pump_active", ""),
            }
            for field in (
                "supply_temp",
                "target_supply_temp",
                "return_temp",
                "dhw_temp",
                "dhw_supply_temp",
                "flue_temp",
                "feeder_temp",
                "delta_t",
                "blower_pct",
                "feeder_duty_pct",
                "real_efficiency_pct",
                "thermal_kw",
                "burn_rate_per_h",
                "burn_rate_per_24h",
                "fuel_consumed_today",
                "fuel_remaining_kg",
                "cost_today",
                "avg_radiator_temp",
                "distribution_temp_drop_k",
                "distribution_loss_kw",
                "distribution_loss_pct",
            ):
                vals = [v for r in bucket if (v := self._float(r.get(field, ""))) is not None]
                avg_row[field] = round(sum(vals) / len(vals), 2) if vals else ""
            result.append(avg_row)
        return result

    def read_detail(
        self,
        area_id: str,
        max_age: float | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
    ) -> list[dict]:
        """Read detail CSV rows, optionally filtered by age or timestamp range."""
        if not self._is_safe_id(area_id):
            return []
        return self._read_csv(self._detail_path(area_id), max_age, start_ts, end_ts)

    def read_history(
        self,
        area_id: str,
        max_age: float | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
    ) -> list[dict]:
        """Read history CSV rows."""
        if not self._is_safe_id(area_id):
            return []
        return self._read_csv(self._history_path(area_id), max_age, start_ts, end_ts)

    def _read_csv(
        self,
        path: str,
        max_age: float | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
    ) -> list[dict]:
        """Read CSV rows with safe timestamp parsing."""
        if not os.path.isfile(path):
            return []
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
        cutoff_start: float | None = None
        if start_ts is not None:
            cutoff_start = start_ts
        elif max_age is not None:
            cutoff_start = time.time() - max_age
        if cutoff_start is not None or end_ts is not None:
            filtered = []
            for r in rows:
                try:
                    ts = float(r["timestamp"])
                    if cutoff_start is not None and ts < cutoff_start:
                        continue
                    if end_ts is not None and ts > end_ts:
                        continue
                    filtered.append(r)
                except (ValueError, TypeError, KeyError):
                    pass  # skip rows with corrupt timestamps
            rows = filtered
        return rows

    def rotate(self, area_id: str) -> None:
        """Downsample old detail rows to history, trim both files."""
        now = time.time()
        # Read detail, split into keep (< 48h) and archive (>= 48h)
        detail_rows = self.read_detail(area_id)
        cutoff = now - DETAIL_MAX_AGE
        keep = []
        archive = []
        for r in detail_rows:
            try:
                ts = float(r["timestamp"])
            except (ValueError, TypeError, KeyError):
                continue
            if ts >= cutoff:
                keep.append(r)
            else:
                archive.append(r)

        # Downsample archive to 5-min buckets and append to history
        if archive:
            downsampled = self._downsample(archive, bucket_seconds=300)
            self._append_history(area_id, downsampled)

        # Rewrite detail with only recent rows
        self._rewrite_csv(self._detail_path(area_id), keep)

        # Trim history older than 90 days
        history_rows = self.read_history(area_id)
        history_cutoff = now - HISTORY_MAX_AGE
        trimmed = [r for r in history_rows if self._safe_ts(r) >= history_cutoff]
        if len(trimmed) < len(history_rows):
            self._rewrite_csv(self._history_path(area_id), trimmed)

    def remove_room(self, area_id: str) -> None:
        """Delete all history files for a room."""
        self._last_mode.pop(area_id, None)
        self._last_humidity_action.pop(area_id, None)
        if not self._is_safe_id(area_id):
            return
        for path in (self._detail_path(area_id), self._history_path(area_id)):
            if os.path.isfile(path):
                os.remove(path)

    def _downsample(self, rows: list[dict], bucket_seconds: int) -> list[dict]:
        """Average rows into time buckets."""
        if not rows:
            return []
        buckets: dict[int, list[dict]] = {}
        starts: dict[int, dict[str, int]] = {}
        all_start_keys = [*START_FIELDS.values(), *HUMIDITY_START_FIELDS.values()]
        for i, row in enumerate(rows):
            ts = float(row["timestamp"])
            bucket_key = int(ts // bucket_seconds)
            buckets.setdefault(bucket_key, []).append(row)
            counts = starts.setdefault(bucket_key, dict.fromkeys(all_start_keys, 0))
            for run, key in START_FIELDS.items():
                counts[key] += self._row_starts(row, rows[i - 1] if i else None, run, key)
            for run, key in HUMIDITY_START_FIELDS.items():
                counts[key] += self._row_starts(row, rows[i - 1] if i else None, run, key, mode_field="humidity_action")

        result = []
        for bucket_key in sorted(buckets):
            bucket = buckets[bucket_key]
            avg_row = {
                "timestamp": bucket_key * bucket_seconds,
                "mode": bucket[0]["mode"],
                "humidity_action": bucket[0].get("humidity_action", ""),
                "window_open": bucket[0].get("window_open", ""),
                "device_setpoint": bucket[0].get("device_setpoint", ""),
                "target_reason": bucket[0].get("target_reason", ""),
                "price_level": bucket[0].get("price_level", ""),
            }
            for field in (
                "room_temp",
                "outdoor_temp",
                "target_temp",
                "predicted_temp",
                "heating_power",
                "solar_irradiance",
                "blind_position",
                "humidity",
                "heat_target",
                "cool_target",
                "mold_boost",
                "price",
                "price_shift",
                "co2",
                "pm25",
                "pm10",
                "humidify_target",
                "dehumidify_target",
                "humidifying_power",
                *MODEL_INPUT_FIELDS,
                "flow_temp",
            ):
                vals = [v for r in bucket if (v := self._float(r.get(field, ""))) is not None]
                avg_row[field] = round(sum(vals) / len(vals), 2) if vals else ""
            temps = [t for r in bucket if (t := self._float(r.get("room_temp", ""))) is not None]
            avg_row["room_temp_max"] = max(temps) if temps else ""
            avg_row["room_temp_min"] = min(temps) if temps else ""
            avg_row.update(starts[bucket_key])
            result.append(avg_row)
        return result

    @staticmethod
    def _float(value: str) -> float | None:
        if value == "":
            return None
        try:
            return float(value)
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _row_starts(
        row: dict,
        previous: dict | None,
        run: str,
        key: str,
        mode_field: str = "mode",
    ) -> int:
        """Runs of ``run`` starting at ``row``; rows from before the column compare to the row before."""
        try:
            return int(row.get(key, ""))
        except (ValueError, TypeError):
            return int(row.get(mode_field) == run and previous is not None and previous.get(mode_field) != run)

    @staticmethod
    def _safe_ts(row: dict) -> float:
        """Return timestamp as float, or 0.0 on failure."""
        try:
            return float(row["timestamp"])
        except (ValueError, TypeError, KeyError):
            return 0.0

    def _append_history(self, area_id: str, rows: list[dict]) -> None:
        self._ensure_dir()
        path = self._history_path(area_id)
        self._migrate_header(path)
        file_exists = os.path.isfile(path)
        with open(path, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=DETAIL_FIELDS)
            if not file_exists:
                writer.writeheader()
            writer.writerows(rows)

    def _rewrite_csv(self, path: str, rows: list[dict], fields: list[str] | None = None) -> None:
        self._ensure_dir()
        target_fields = fields or DETAIL_FIELDS
        with open(path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=target_fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
