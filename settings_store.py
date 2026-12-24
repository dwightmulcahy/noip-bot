import json
import os
import tempfile
import threading
from typing import Any

MIN_INTERVAL_DAYS = 1
MAX_INTERVAL_DAYS = 30


def settings_path() -> str:
    explicit = os.environ.get("SETTINGS_FILE")
    if explicit:
        return explicit
    state = os.environ.get("STATE_FILE") or os.path.join(
        os.getcwd(), "data", "state.json"
    )
    return os.path.join(os.path.dirname(os.path.abspath(state)), "settings.json")


def validate(values: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    if "max_check_interval_days" in values:
        days = values["max_check_interval_days"]
        if isinstance(days, bool) or not isinstance(days, int):
            raise ValueError("check interval must be a whole number of days")
        if not MIN_INTERVAL_DAYS <= days <= MAX_INTERVAL_DAYS:
            raise ValueError(
                f"check interval must be {MIN_INTERVAL_DAYS}-{MAX_INTERVAL_DAYS} days"
            )
        clean["max_check_interval_days"] = days
    for key in ("notifications_enabled", "dry_run"):
        if key in values:
            if not isinstance(values[key], bool):
                raise ValueError(f"{key} must be true or false")
            clean[key] = values[key]
    return clean


class SettingsStore:
    """Runtime overrides edited from the status page; absent keys use config defaults."""

    _LOCK = threading.RLock()

    def __init__(self, path: str | None = None) -> None:
        self.path = path or settings_path()

    def overrides(self) -> dict[str, Any]:
        try:
            with open(self.path, encoding="utf-8") as handle:
                loaded = json.load(handle)
        except (OSError, ValueError):
            return {}
        if not isinstance(loaded, dict):
            return {}
        clean: dict[str, Any] = {}
        for key, value in loaded.items():
            try:
                clean.update(validate({key: value}))
            except ValueError:
                continue
        return clean

    def get(self, key: str, default: Any) -> Any:
        return self.overrides().get(key, default)

    def clear(self, key: str) -> None:
        with self._LOCK:
            current = self.overrides()
            if key not in current:
                return
            del current[key]
            self._write(current)

    def update(self, values: dict[str, Any]) -> dict[str, Any]:
        clean = validate(values)
        with self._LOCK:
            merged = {**self.overrides(), **clean}
            self._write(merged)
        return merged

    def _write(self, merged: dict[str, Any]) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".settings-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(merged, handle, indent=2, sort_keys=True)
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
