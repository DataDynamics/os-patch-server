"""config/config.yaml 로더. 알 수 없는 키는 오타로 보고 거부한다."""
import os
from ipaddress import IPv4Network, IPv6Network
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "config.yaml"


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServerConfig(Section):
    host: str = "0.0.0.0"
    port: int = Field(8080, ge=1, le=65535)
    log_level: Literal["debug", "info", "warning", "error"] = "info"


class LogConfig(Section):
    max_size_mb: int = Field(50, ge=1)
    backup_count: int = Field(10, ge=1)


class DatabaseConfig(Section):
    path: Path = Path("var/data/ospatch.db")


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
    log: LogConfig = LogConfig()
    database: DatabaseConfig = DatabaseConfig()
    admin: AdminConfig = AdminConfig()
    enrollment: EnrollmentConfig = EnrollmentConfig()
    agent: AgentConfig = AgentConfig()
    tui: TuiConfig = TuiConfig()

    @staticmethod
    def resolve(path: Path) -> Path:
        return path if path.is_absolute() else PROJECT_ROOT / path

    def read_admin_token(self) -> str:
        path = self.resolve(self.admin.token_file)
        token = path.read_text(encoding="utf-8").strip()
        if not token:
            raise ValueError(f"관리자 토큰 파일이 비어 있습니다: {path}")
        return token


def load_config(path: str | Path | None = None) -> Config:
    config_path = Path(path or os.environ.get("OSPATCH_CONFIG") or DEFAULT_CONFIG)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    return Config.model_validate(data)
