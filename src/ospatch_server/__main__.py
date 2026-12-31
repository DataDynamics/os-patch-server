import argparse
import json
import sqlite3
import sys
import urllib.request
from datetime import datetime

from . import db
from .config import PROJECT_ROOT, load_config
from .logs import log_config


def health(url: str) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"{url}/healthz", timeout=5) as response:
            print(json.load(response)["version"])
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(exc, file=sys.stderr)
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="ospatch_server")
    parser.add_argument("command", choices=["serve", "migrate", "backup", "health", "check-config"])
    command = parser.parse_args().command
    try:
        config = load_config()
        db_path = config.resolve(config.database.path)
        if command == "check-config":
            return 0
        if command == "health":
            return health(config.local_url())
        if command == "migrate":
            db.migrate(db_path)
            return 0
        if command == "backup":
            target = PROJECT_ROOT / "var" / "backup" / f"ospatch-{datetime.now():%Y%m%d-%H%M%S}.db"
            db.backup(db_path, target)
            print(target)
            return 0

        import uvicorn

        from .app import create_app

        logging_config = log_config(
            PROJECT_ROOT / "log", config.server.log_level, config.log.max_size_mb, config.log.backup_count
        )
        app = create_app(config, db.Database(db_path))
    except (OSError, ValueError, sqlite3.Error, db.DatabaseError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    server = uvicorn.Server(uvicorn.Config(
        app, host=config.server.host, port=config.server.port, log_level=config.server.log_level,
        log_config=logging_config,
        # 자동 승인이 접속 IP를 기준으로 하므로 위조 가능한 X-Forwarded-For를 믿지 않는다.
        proxy_headers=False, access_log=config.server.log_level == "debug",
        timeout_graceful_shutdown=5,
    ))
    handle_exit = server.handle_exit

    def exit_gracefully(sig, frame) -> None:
        app.state.notifier.close()
        handle_exit(sig, frame)

    server.handle_exit = exit_gracefully
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
