from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import URL, create_engine
from sqlalchemy.orm import sessionmaker


def make_sessions(url: URL | str) -> sessionmaker:
    engine = create_engine(url, pool_size=10, max_overflow=20, pool_pre_ping=True)
    return sessionmaker(engine, expire_on_commit=False)


def migrate(url: URL | str) -> None:
    cfg = AlembicConfig()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    # 비밀번호의 % 문자가 INI 보간으로 해석되지 않도록 attributes로 전달한다.
    cfg.attributes["url"] = url
    command.upgrade(cfg, "head")
