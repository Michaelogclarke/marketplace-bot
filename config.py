from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml
from dotenv import load_dotenv


@dataclass
class SearchConfig:
    keyword: str
    max_price: int
    min_price: int = 0
    category: Optional[str] = None
    radius_km: int = 40
    enabled: bool = True


@dataclass
class AppConfig:
    fb_email: str
    fb_password: str
    anthropic_api_key: str
    anthropic_model: str
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    alert_email_to: str
    poll_interval_minutes: int
    session_dir: Path
    db_path: Path
    log_level: str
    searches: list[SearchConfig] = field(default_factory=list)


def load_config(env_path: str = ".env", searches_path: str = "searches.yaml") -> AppConfig:
    load_dotenv(env_path)

    cfg = AppConfig(
        fb_email=_require("FB_EMAIL"),
        fb_password=_require("FB_PASSWORD"),
        anthropic_api_key=_require("ANTHROPIC_API_KEY"),
        anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5-20251001"),
        smtp_host=_require("SMTP_HOST"),
        smtp_port=int(os.getenv("SMTP_PORT", "587")),
        smtp_user=_require("SMTP_USER"),
        smtp_password=_require("SMTP_PASSWORD"),
        alert_email_to=_require("ALERT_EMAIL_TO"),
        poll_interval_minutes=int(os.getenv("POLL_INTERVAL_MINUTES", "15")),
        session_dir=Path(os.getenv("SESSION_DIR", "./session")),
        db_path=Path(os.getenv("DB_PATH", "./marketplace.db")),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )
    cfg.searches = _load_searches(searches_path)
    return cfg


def _require(key: str) -> str:
    val = os.getenv(key)
    if not val:
        raise ValueError(
            f"Required environment variable '{key}' is not set. "
            f"Copy .env.example to .env and fill in your values."
        )
    return val


def _load_searches(path: str) -> list[SearchConfig]:
    try:
        with open(path) as f:
            data = yaml.safe_load(f)
    except FileNotFoundError:
        raise ValueError(f"searches.yaml not found at '{path}'. Create it from the example.")

    raw = data.get("searches", [])
    if not raw:
        raise ValueError("searches.yaml contains no searches. Add at least one.")

    results = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"Search entry #{i} in searches.yaml is not a mapping.")
        if "keyword" not in item:
            raise ValueError(f"Search entry #{i} in searches.yaml is missing 'keyword'.")
        results.append(
            SearchConfig(
                keyword=item["keyword"],
                max_price=int(item.get("max_price", 99999)),
                min_price=int(item.get("min_price", 0)),
                category=item.get("category"),
                radius_km=int(item.get("radius_km", 40)),
                enabled=bool(item.get("enabled", True)),
            )
        )
    return results
