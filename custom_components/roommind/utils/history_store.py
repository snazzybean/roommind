"""CSV-based rolling history store for RoomMind analytics."""

from __future__ import annotations

import csv
import logging
import os
import time

from ..const import MODE_COOLING, MODE_HEATING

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
    "shared_system_id",
    "shared_system_schedule_active",
    "shared_system_demand_blocked",
    "shared_system_block_reason",
    "shared_system_zone_action",
    "shared_system_master_action",
    "shared_system_master_setpoint",
    "learning_pause_reason",
    # Runs starting at this row, summed per history bucket: the bucket keeps only its first
    # mode, its transitions lose the short runs
    "heat_starts",
    "cool_starts",
    # Extremes of a history bucket: a short run peaks inside it, the bucket mean hides the peak
    "room_temp_max",
    "room_temp_min",
    # Room air CO2 in ppm (#267)
    "co2",
    # What the model learned from (analytics backtest): signed delivered power share
    # (+ heating, - cooling), sun behind the covers, residual heat share, occupancy
    *MODEL_INPUT_FIELDS,
    # Boiler flow temperature (global sensor), display only (#251)
    "flow_temp",
]
START_FIELDS = {MODE_HEATING: "heat_starts", MODE_COOLING: "cool_starts"}
DETAIL_MAX_AGE = 48 * 3600  # 48 hours
HISTORY_MAX_AGE = 90 * 24 * 3600  # 90 days


class HistoryStore:
    """Per-room CSV rolling buffer for analytics data."""

    def __init__(self, base_dir: str) -> None:
        self._base_dir = base_dir
        self._last_mode: dict[str, str] = {}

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

    @staticmethod
    def _migrate_header(path: str) -> None:
        """Rewrite CSV with current DETAIL_FIELDS header if columns changed."""
        if not os.path.isfile(path):
            return
        try:
            with open(path, newline="") as f:
                reader = csv.DictReader(f)
                if reader.fieldnames == DETAIL_FIELDS:
                    return
                rows = list(reader)
            with open(path, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=DETAIL_FIELDS, extrasaction="ignore")
                writer.writeheader()
                for row in rows:
                    writer.writerow({k: row.get(k, "") for k in DETAIL_FIELDS})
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
        previous = self._last_mode[area_id]
        self._last_mode[area_id] = mode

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
                    "shared_system_id": data.get("shared_system_id", ""),
                    "shared_system_schedule_active": data.get("shared_system_schedule_active", ""),
                    "shared_system_demand_blocked": data.get("shared_system_demand_blocked", ""),
                    "shared_system_block_reason": data.get("shared_system_block_reason", ""),
                    "shared_system_zone_action": data.get("shared_system_zone_action", ""),
                    "shared_system_master_action": data.get("shared_system_master_action", ""),
                    "shared_system_master_setpoint": data.get("shared_system_master_setpoint", ""),
                    "learning_pause_reason": data.get("learning_pause_reason", ""),
                    "co2": data.get("co2", ""),
                    **{field: data.get(field, "") for field in MODEL_INPUT_FIELDS},
                    "flow_temp": data.get("flow_temp", ""),
                    **{key: int(mode == run and previous != run) for run, key in START_FIELDS.items()},
                }
            )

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
        for i, row in enumerate(rows):
            ts = float(row["timestamp"])
            bucket_key = int(ts // bucket_seconds)
            buckets.setdefault(bucket_key, []).append(row)
            counts = starts.setdefault(bucket_key, dict.fromkeys(START_FIELDS.values(), 0))
            for run, key in START_FIELDS.items():
                counts[key] += self._row_starts(row, rows[i - 1] if i else None, run, key)

        result = []
        for bucket_key in sorted(buckets):
            bucket = buckets[bucket_key]
            avg_row = {
                "timestamp": bucket_key * bucket_seconds,
                "mode": bucket[0]["mode"],
                "window_open": bucket[0].get("window_open", ""),
                "device_setpoint": bucket[0].get("device_setpoint", ""),
                "target_reason": bucket[0].get("target_reason", ""),
                "price_level": bucket[0].get("price_level", ""),
                "shared_system_id": bucket[0].get("shared_system_id", ""),
                "shared_system_schedule_active": bucket[0].get("shared_system_schedule_active", ""),
                "shared_system_demand_blocked": bucket[0].get("shared_system_demand_blocked", ""),
                "shared_system_block_reason": bucket[0].get("shared_system_block_reason", ""),
                "shared_system_zone_action": bucket[0].get("shared_system_zone_action", ""),
                "shared_system_master_action": bucket[0].get("shared_system_master_action", ""),
                "shared_system_master_setpoint": bucket[0].get("shared_system_master_setpoint", ""),
                "learning_pause_reason": bucket[0].get("learning_pause_reason", ""),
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
    def _row_starts(row: dict, previous: dict | None, run: str, key: str) -> int:
        """Runs of ``run`` starting at ``row``; rows from before the column compare to the row before."""
        try:
            return int(row.get(key, ""))
        except (ValueError, TypeError):
            return int(row.get("mode") == run and previous is not None and previous.get("mode") != run)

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

    def _rewrite_csv(self, path: str, rows: list[dict]) -> None:
        self._ensure_dir()
        with open(path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=DETAIL_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
