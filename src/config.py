"""Settings loading. All runtime settings come from settings.yaml."""

from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import yaml

DEFAULT_SETTINGS_PATH = Path("settings.yaml")


def load_settings(path: Path = DEFAULT_SETTINGS_PATH) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        settings = yaml.safe_load(f) or {}
    if "timezone" not in settings:
        raise ValueError(f"'timezone' is missing from {path}")
    return settings


def today_in(timezone: str, now: Optional[datetime] = None) -> date:
    """Current date in the given timezone. `now` (timezone-aware) is for tests."""
    tz = ZoneInfo(timezone)
    current = now.astimezone(tz) if now is not None else datetime.now(tz)
    return current.date()
