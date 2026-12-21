from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppConfig:
    host: str
    port: int
    data_dir: Path
    db_path: Path
    snapshots_dir: Path
    password: str
    session_secret: str
    snapshot_keep_days: int
    frontend_dir: Path


def load_config(base_dir: Path | None = None) -> AppConfig:
    root = base_dir or Path(__file__).resolve().parent.parent
    data_dir = Path(os.environ.get("CALENDAR_DATA_DIR", str(root / "data"))).resolve()
    db_path = data_dir / "calendar.sqlite"
    snapshots_dir = data_dir / "snapshots"
    host = os.environ.get("CALENDAR_HOST", "127.0.0.1")
    port = int(os.environ.get("CALENDAR_PORT", "8765"))
    password = os.environ.get("CALENDAR_PASSWORD", "").strip()
    session_secret = os.environ.get("CALENDAR_SESSION_SECRET", "").strip()
    snapshot_keep_days = int(os.environ.get("CALENDAR_SNAPSHOT_KEEP_DAYS", "14"))
    frontend_dir = root / "frontend"
    return AppConfig(
        host=host,
        port=port,
        data_dir=data_dir,
        db_path=db_path,
        snapshots_dir=snapshots_dir,
        password=password,
        session_secret=session_secret,
        snapshot_keep_days=snapshot_keep_days,
        frontend_dir=frontend_dir,
    )
