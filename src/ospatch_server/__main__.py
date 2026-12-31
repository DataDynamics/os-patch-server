import argparse
import getpass
import json
import os
import sqlite3
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

from . import db
from .config import PROJECT_ROOT, load_config
from .logs import log_config
from .service import ServiceError


def health(url: str) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"{url}/healthz", timeout=5) as response:
            print(json.load(response)["version"])
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(exc, file=sys.stderr)
        return 1


def repo_command(args: argparse.Namespace, config, db_path: Path) -> int:
    from . import snapshots
    from .repository import Repository, RepositoryError, find_repos

    database = db.Database(db_path)
    actor = os.environ.get("SUDO_USER") or getpass.getuser()
    try:
        if args.action == "list":
            with database.read() as connection:
                rows = snapshots.list_ready(connection)
            for row in rows:
                print(f"{row['id']}  {row['os_id']} {row['os_major']} {row['arch']}  {row['kind']}  "
                      f"RPM {row['package_count']}개  {row['size_bytes'] / 1e9:.2f}GB  "
                      f"보안 권고 정보 {'있음' if row['has_advisories'] else '없음'}")
            if not rows:
                print("반입한 스냅샷이 없습니다")
            return 0
        repository = Repository(
            config.resolve(config.repo.path), database, lambda text: print(text, flush=True))
        if args.action == "delete":
            repository.delete(args.name, actor)
            print(f"삭제했습니다: {args.name}")
            return 0
        name = args.name or f"{args.os}{args.version}-{datetime.now():%Y%m%d-%H%M%S}"
        paths = [path.resolve() for path in args.paths]
        if len(paths) == 1 and paths[0].is_dir() and find_repos(paths[0]):
            info = repository.import_mirror(
                paths[0], name, args.os, args.version, args.arch, actor, args.allow_missing)
        else:
            info = repository.import_rpms(paths, name, args.os, args.version, args.arch, actor)
        print(f"반입 완료: {info['id']} (RPM {info['package_count']}개, "
              f"{info['size_bytes'] / 1e9:.2f}GB, repo {', '.join(info['repos'])})")
        return 0
    except (RepositoryError, ServiceError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1
    finally:
        database.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="ospatch_server")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "migrate", "backup", "health", "check-config"):
        commands.add_parser(name)
    actions = commands.add_parser("repo", prog="server-repo.sh").add_subparsers(
        dest="action", required=True)
    importer = actions.add_parser("import", help="미러 디렉터리, ISO, RPM 파일을 반입")
    importer.add_argument("paths", nargs="+", type=Path, help="디렉터리, ISO 또는 RPM 파일")
    importer.add_argument("--os", required=True, choices=["centos", "rocky", "rhel", "any"])
    importer.add_argument("--version", required=True, choices=["7", "8", "9", "10", "any"])
    importer.add_argument("--arch", default="x86_64", choices=["x86_64", "aarch64", "any"])
    importer.add_argument("--name", help="스냅샷 이름 (기본값: OS와 시각)")
    importer.add_argument("--allow-missing", action="store_true",
                          help="메타데이터에 있는 RPM 일부가 없어도 반입")
    actions.add_parser("list", help="스냅샷 목록")
    actions.add_parser("delete", help="스냅샷 삭제").add_argument("name")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    command = args.command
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

        if command == "repo":
            return repo_command(args, config, db_path)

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
