"""Application paths and settings.

Settings are stored as JSON in the user's local app-data folder. No credentials
are ever stored: the app does not log in to Blinkit.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_DIR_NAME = "BlinkitIntelligencePro"


def app_data_dir() -> Path:
    base = os.environ.get("BIP_DATA_DIR") or os.environ.get("LOCALAPPDATA") or str(Path.home())
    p = Path(base) / APP_DIR_NAME if not os.environ.get("BIP_DATA_DIR") else Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def resource_path(rel: str) -> Path:
    """Path to a bundled resource, working both from source and from a PyInstaller build."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / rel


@dataclass
class Settings:
    output_dir: str = str(Path.home() / "Documents" / "Blinkit Intelligence Reports")
    database_path: str = ""  # empty = default under app data
    # Safe defaults: one browser context, several seconds between requests.
    concurrency: int = 1
    request_delay_sec: float = 4.0
    retry_attempts: int = 3
    backoff_base_sec: float = 5.0
    page_timeout_sec: int = 30
    max_scrolls: int = 6
    relevance_threshold: float = 55.0
    headless: bool = True
    desktop_notifications: bool = True
    in_app_notifications: bool = True
    theme: str = "light"
    debug_mode: bool = False
    postal_api_enabled: bool = True
    current_project_id: int = 0

    def db_path(self) -> Path:
        return Path(self.database_path) if self.database_path else app_data_dir() / "blinkit_intel.db"

    # Hard limits so "advanced" settings cannot be pushed into abusive territory.
    def clamp(self) -> "Settings":
        self.concurrency = max(1, min(int(self.concurrency), 3))
        self.request_delay_sec = max(2.0, float(self.request_delay_sec))
        self.retry_attempts = max(0, min(int(self.retry_attempts), 5))
        self.backoff_base_sec = max(1.0, float(self.backoff_base_sec))
        self.page_timeout_sec = max(10, min(int(self.page_timeout_sec), 120))
        self.max_scrolls = max(0, min(int(self.max_scrolls), 20))
        self.relevance_threshold = max(0.0, min(float(self.relevance_threshold), 100.0))
        return self


def settings_file() -> Path:
    return app_data_dir() / "settings.json"


def load_settings() -> Settings:
    f = settings_file()
    s = Settings()
    if f.exists():
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            known = {fl.name for fl in fields(Settings)}
            for k, v in data.items():
                if k in known:
                    setattr(s, k, v)
        except (OSError, ValueError):
            pass
    return s.clamp()


def save_settings(s: Settings) -> None:
    s.clamp()
    f = settings_file()
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(s), indent=2), encoding="utf-8")
    tmp.replace(f)
