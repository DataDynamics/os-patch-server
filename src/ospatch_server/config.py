"""config/config.yaml 로더. 알 수 없는 키는 오타로 보고 거부한다."""
import os
from ipaddress import IPv4Network, IPv6Network
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "config.yaml"


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServerConfig(Section):
    host: str = "0.0.0.0"
    port: int = Field(11111, ge=1, le=65535)
    log_level: Literal["debug", "info", "warning", "error"] = "info"


class LogConfig(Section):
    max_size_mb: int = Field(50, ge=1)
    backup_count: int = Field(10, ge=1)


class DatabaseConfig(Section):
    path: Path = Path("db/ospatch.db")


class RepoConfig(Section):
    path: Path = Path("repo")


class ReportConfig(Section):
    path: Path = Path("report")


class AdminConfig(Section):
    allowed_cidrs: list[IPv4Network | IPv6Network] = [
        IPv4Network("127.0.0.1/32"), IPv6Network("::1/128")
    ]


class EnrollmentConfig(Section):
    auto_approve_cidrs: list[IPv4Network | IPv6Network] = []


class AgentConfig(Section):
    poll_timeout_seconds: int = Field(25, ge=1, le=60)
    inventory_interval_seconds: int = Field(21600, ge=60)
    offline_after_seconds: int = Field(120, ge=30)


class JobsConfig(Section):
    expire_minutes: int = Field(60, ge=1)
    unknown_after_seconds: int = Field(900, ge=120)


class RebootConfig(Section):
    # 위험한 작업이므로 따로 허용해야 하고, true/false가 아닌 값은 해석하지 않고 거부한다.
    enabled: StrictBool = False


class TuiConfig(Section):
    server_url: str | None = None
    refresh_seconds: int = Field(10, ge=2)


class Config(Section):
    server: ServerConfig = ServerConfig()
    log: LogConfig = LogConfig()
    database: DatabaseConfig = DatabaseConfig()
    repo: RepoConfig = RepoConfig()
    report: ReportConfig = ReportConfig()
    admin: AdminConfig = AdminConfig()
    enrollment: EnrollmentConfig = EnrollmentConfig()
    agent: AgentConfig = AgentConfig()
    jobs: JobsConfig = JobsConfig()
    reboot: RebootConfig = RebootConfig()
    tui: TuiConfig = TuiConfig()

    def local_url(self) -> str:
        """같은 서버에서 접속할 주소. 모든 주소에서 받는 설정이면 loopback을 쓴다."""
        host = {"0.0.0.0": "127.0.0.1", "::": "[::1]"}.get(self.server.host, self.server.host)
        return f"http://{host}:{self.server.port}"

    @staticmethod
    def resolve(path: Path) -> Path:
        return path if path.is_absolute() else PROJECT_ROOT / path


def load_config(path: str | Path | None = None) -> Config:
    return parse_config((Path(path) if path else config_file()).read_text(encoding="utf-8"))


def config_file() -> Path:
    return Path(os.environ.get("OSPATCH_CONFIG") or DEFAULT_CONFIG)


def parse_config(text: str) -> Config:
    return Config.model_validate(yaml.safe_load(text) or {})
