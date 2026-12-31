"""config/config.yaml 로더. 알 수 없는 키는 오타로 보고 거부한다."""
import os
from ipaddress import IPv4Network, IPv6Network
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from sqlalchemy import URL

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "config.yaml"


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServerConfig(Section):
    host: str = "0.0.0.0"
    port: int = Field(8080, ge=1, le=65535)
    log_level: Literal["debug", "info", "warning", "error"] = "info"


class DatabaseConfig(Section):
    host: str = "127.0.0.1"
    port: int = Field(5432, ge=1, le=65535)
    name: str = "ospatch"
    user: str = "ospatch"
    password_file: Path = Path("var/secrets/db.password")


class AdminConfig(Section):
    token_file: Path = Path("var/secrets/admin.token")


class EnrollmentConfig(Section):
    auto_approve_cidrs: list[IPv4Network | IPv6Network] = []


class AgentConfig(Section):
    poll_timeout_seconds: int = Field(25, ge=1, le=60)
    inventory_interval_seconds: int = Field(21600, ge=60)
    offline_after_seconds: int = Field(120, ge=30)


class TuiConfig(Section):
    server_url: str = "http://127.0.0.1:8080"
    refresh_seconds: int = Field(10, ge=2)


class Config(Section):
    server: ServerConfig = ServerConfig()
    database: DatabaseConfig = DatabaseConfig()
    admin: AdminConfig = AdminConfig()
    enrollment: EnrollmentConfig = EnrollmentConfig()
    agent: AgentConfig = AgentConfig()
    tui: TuiConfig = TuiConfig()

    _root: Path = PrivateAttr(default=PROJECT_ROOT)

    def read_secret(self, path: Path) -> str:
        full = path if path.is_absolute() else self._root / path
        value = full.read_text(encoding="utf-8").strip()
        if not value:
            raise ValueError(f"비밀 파일이 비어 있습니다: {full}")
        return value

    def database_url(self) -> URL:
        db = self.database
        return URL.create(
            "postgresql+psycopg",
            username=db.user,
            password=self.read_secret(db.password_file),
            host=db.host,
            port=db.port,
            database=db.name,
        )


def load_config(path: str | Path | None = None) -> Config:
    config_path = Path(path or os.environ.get("OSPATCH_CONFIG") or DEFAULT_CONFIG)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    return Config.model_validate(data)
