"""Simplified configuration loading and validation for OfferBomber v1.0.

Design notes:
- Pydantic v2 models are the single source of truth for config shape.
- YAML is loaded from an explicit path; missing fields fall back to documented defaults.
- Email passwords / authorization codes are NEVER stored in config.yaml.
"""

from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, Field, field_validator

VERSION = "1.0.0"

DEFAULT_CONFIG_YAML = """# OfferBomber v1.0 Configuration
# Local-first domestic job screening, batch application, and status tracking.
# Note: Email passwords / authorization codes are NEVER stored in this file.
# Use `offerbomber email setup` or the Web UI (stored in OS Keyring or 0600 local files).

app:
  name: OfferBomber
  timezone: Asia/Shanghai
  ui_host: 127.0.0.1
  ui_port: 8765

applications:
  daily_send_limit: 30
  send_interval_seconds: 8.0
  require_recipient_evidence: true

email:
  timeout_seconds: 15.0
  allow_insecure_local: false

storage:
  db_path: .offerbomber/offerbomber.db
  resumes_dir: .offerbomber/resumes
"""


class AppConfig(BaseModel):
    name: str = "OfferBomber"
    timezone: str = "Asia/Shanghai"
    ui_host: str = "127.0.0.1"
    ui_port: int = Field(default=8765, ge=1, le=65535)

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"invalid timezone: {value}") from exc
        return value


class ApplicationsConfig(BaseModel):
    daily_send_limit: int = Field(default=30, ge=0)
    send_interval_seconds: float = Field(default=8.0, ge=0.0)
    require_recipient_evidence: bool = True


class EmailConfig(BaseModel):
    timeout_seconds: float = Field(default=15.0, gt=0)
    allow_insecure_local: bool = False


class StorageConfig(BaseModel):
    db_path: str = ".offerbomber/offerbomber.db"
    resumes_dir: str = ".offerbomber/resumes"


class Settings(BaseModel):
    app: AppConfig = Field(default_factory=AppConfig)
    applications: ApplicationsConfig = Field(default_factory=ApplicationsConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)

    @field_validator("app")
    @classmethod
    def _check_timezone(cls, value: AppConfig) -> AppConfig:
        try:
            ZoneInfo(value.timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"invalid timezone: {value.timezone}") from exc
        return value


def load_settings(path: str | Path) -> Settings:
    """Load YAML config from *path*. A missing file raises FileNotFoundError."""
    config_path = Path(path)
    if not config_path.is_file():
        raise FileNotFoundError(f"config file not found: {config_path}")
    with config_path.open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"config root must be a mapping: {config_path}")  # noqa: TRY004
    return Settings.model_validate(raw)


def write_default_config(path: str | Path, source: str | Path | None = None) -> Path:
    """Create a config file at *path*. Existing files are never overwritten.

    When *source* is omitted and repo-root ``config.example.yaml`` is unavailable
    (e.g. non-editable install run outside the repo), falls back to the embedded
    default v1 YAML template generated from ``Settings`` defaults.
    """
    target = Path(path)
    if target.exists():
        raise FileExistsError(f"config already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if source is not None:
        template = Path(source)
        if not template.is_file():
            raise FileNotFoundError(f"config template not found: {template}")
        target.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
        return target

    repo_template = Path(__file__).resolve().parents[2] / "config.example.yaml"
    if repo_template.is_file():
        target.write_text(repo_template.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        target.write_text(DEFAULT_CONFIG_YAML, encoding="utf-8")
    return target
