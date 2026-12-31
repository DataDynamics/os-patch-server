import argparse
import json
import sys
import urllib.request

from pydantic import ValidationError

from .config import load_config


def health(host: str, port: int) -> int:
    host = {"0.0.0.0": "127.0.0.1", "::": "[::1]"}.get(host, host)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{host}:{port}/healthz", timeout=5) as response:
            print(json.load(response)["version"])
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(exc, file=sys.stderr)
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="ospatch_server")
    parser.add_argument("command", choices=["serve", "migrate", "health", "check-config"])
    command = parser.parse_args().command
    try:
        config = load_config()
        if command == "check-config":
            config.database_url()
            config.read_secret(config.admin.token_file)
            return 0
        if command == "health":
            return health(config.server.host, config.server.port)

        from .db import make_sessions, migrate

        if command == "migrate":
            migrate(config.database_url())
            return 0

        import uvicorn

        from .app import create_app

        app = create_app(
            config, make_sessions(config.database_url()), config.read_secret(config.admin.token_file)
        )
    except (OSError, ValueError, ValidationError) as exc:
        print(f"설정 오류: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(
        app, host=config.server.host, port=config.server.port, log_level=config.server.log_level,
        # 자동 승인이 접속 IP를 기준으로 하므로 위조 가능한 X-Forwarded-For를 믿지 않는다.
        proxy_headers=False, access_log=config.server.log_level == "debug",
        timeout_graceful_shutdown=5,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
