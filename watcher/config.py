"""Settings from YAML, secrets from the environment or .env. Fails loudly on typos."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

BERLIN = ZoneInfo("Europe/Berlin")


class ConfigError(Exception):
    pass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Schedule(_Strict):
    interval_minutes: int = Field(15, ge=5)
    jitter_seconds: int = Field(120, ge=0)
    maintenance_time: str = "03:30"

    @field_validator("maintenance_time")
    @classmethod
    def _time(cls, v: str) -> str:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
            raise ValueError("must be HH:MM, in quotes")
        return v

    @model_validator(mode="after")
    def _jitter(self):
        if self.jitter_seconds >= self.interval_minutes * 60:
            raise ValueError("jitter_seconds must be shorter than the interval")
        return self


class Collector(_Strict):
    max_pages: int = Field(3, ge=1, le=5)
    min_delay_seconds: float = Field(3, ge=1)
    max_delay_seconds: float = Field(8, ge=1)
    run_timeout_seconds: float = Field(300, gt=0)

    @model_validator(mode="after")
    def _delays(self):
        if self.max_delay_seconds < self.min_delay_seconds:
            raise ValueError("max_delay_seconds is below min_delay_seconds")
        return self


class SearchDefaults(_Strict):
    place_id: int = Field(945, ge=1)
    place_name: str = Field("Köln", min_length=1)
    radius_km: int = Field(10, ge=1, le=200)
    initial_lookback: int = Field(25, ge=10, le=50)
    allow_vb_without_price: bool = True
    allow_free: bool = True


class GlobalRules(_Strict):
    block_title_words: list[str] = []
    skip_wanted_ads: bool = True


class Scoring(_Strict):
    model: str = "deepseek-flash"
    monthly_limit_usd: float = Field(20, ge=0)
    silent_below: int = Field(0, ge=0, le=10)


class Settings(_Strict):
    schedule: Schedule = Schedule()
    collector: Collector = Collector()
    search_defaults: SearchDefaults = SearchDefaults()
    global_rules: GlobalRules = GlobalRules()
    scoring: Scoring = Scoring()

    @property
    def outage(self) -> timedelta:
        """Without a successful check for longer than this, something is wrong: three missed runs."""
        return timedelta(minutes=3 * self.schedule.interval_minutes)


@dataclass(frozen=True)
class Secrets:
    bot_token: SecretStr
    server_id: int
    home: tuple[float, float] | None = field(default=None, repr=False)  # for the distance on cards
    deepseek_key: SecretStr | None = None  # without it there is no AI reviewer


@dataclass(frozen=True)
class Paths:
    config: Path
    data: Path
    logs: Path
    backups: Path

    @property
    def db(self) -> Path:
        return self.data / "watcher.db"


def load_paths() -> Paths:
    env = os.environ.get
    return Paths(
        config=Path(env("WATCHER_CONFIG", "config/settings.yaml")),
        data=Path(env("WATCHER_DATA_DIR", "data")),
        logs=Path(env("WATCHER_LOG_DIR", "logs")),
        backups=Path(env("WATCHER_BACKUP_DIR", "backups")),
    )


def load_settings(path: Path) -> Settings:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return Settings.model_validate(raw)
    except (OSError, yaml.YAMLError, ValueError) as e:
        raise ConfigError(f"{path}: {e}") from e


def load_secrets(env_file: Path = Path(".env")) -> Secrets:
    load_dotenv(env_file)
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    server = os.environ.get("DISCORD_SERVER_ID", "").strip()
    if not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token):
        raise ConfigError("DISCORD_BOT_TOKEN is missing or malformed (see .env.example)")
    if not re.fullmatch(r"[1-9]\d{16,19}", server):
        raise ConfigError("DISCORD_SERVER_ID must be the number of your Discord server (see .env.example)")
    home = os.environ.get("HOME_LOCATION", "").strip()
    m = re.fullmatch(r"(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)", home)
    if home and not m:
        raise ConfigError("HOME_LOCATION must look like 50.94,6.96, or be empty (see .env.example)")
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key and not re.fullmatch(r"sk-[\w-]+", key):
        raise ConfigError("DEEPSEEK_API_KEY is malformed (see .env.example)")
    return Secrets(SecretStr(token), int(server), (float(m[1]), float(m[2])) if m else None, SecretStr(key) if key else None)
