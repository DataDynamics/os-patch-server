import argparse
import csv
import getpass
import json
import os
import sqlite3
import sys
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import backups, db
from .config import PROJECT_ROOT, config_file, load_config, parse_config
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


def os_user() -> str:
    return os.environ.get("SUDO_USER") or getpass.getuser()


def read_password() -> str:
    from . import users

    if not sys.stdin.isatty():
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass("새 비밀번호: ")
        if password != getpass.getpass("한 번 더 입력: "):
            raise ServiceError(422, "두 비밀번호가 다릅니다")
    users.check_password_rule(password)
    return password


def user_command(args: argparse.Namespace, db_path: Path) -> int:
    from . import users

    database = db.Database(db_path)
    actor = f"os:{os_user()}"
    try:
        if args.action == "list":
            with database.read() as connection:
                rows = users.list_users(connection)
            for row in rows:
                state = "사용 중지" if row["disabled_at"] else "사용"
                print(f"{row['username']:<20} {state:<6} {','.join(row['roles'])}")
            if not rows:
                print("계정이 없습니다. 로그인 없이 관리자 기능을 쓸 수 있는 상태입니다")
            return 0
        name = args.name
        if args.action == "add":
            roles = users.parse_roles(args.roles)
            # 비밀번호를 묻기 전에 이름부터 확인한다.
            with database.read() as connection:
                users.check_new(connection, name)
                first = not users.enabled(connection)
            password_hash = users.hash_password(read_password())
            with database.write() as connection:
                users.add(connection, name, password_hash, roles, actor)
            if first:
                print("첫 계정입니다. 이제부터 관리자 기능을 쓰려면 로그인해야 합니다")
        elif args.action == "roles":
            with database.write() as connection:
                users.set_roles(connection, name, users.parse_roles(args.roles), actor)
        elif args.action == "password":
            password_hash = users.hash_password(read_password())
            with database.write() as connection:
                users.set_password(connection, name, password_hash, actor, None)
        else:
            with database.write() as connection:
                users.set_disabled(connection, name, args.action == "disable", actor)
        print(f"완료: {name}")
        return 0
    except ServiceError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1
    finally:
        database.close()


def audit_command(args: argparse.Namespace, db_path: Path) -> int:
    """감사 로그를 오래된 순서로 CSV로 출력한다. 날짜는 이 서버의 시간대를 따른다."""
    from .service import timestamp

    since = timestamp(args.since.astimezone(UTC)) if args.since else ""
    until = timestamp((args.until + timedelta(days=1)).astimezone(UTC)) if args.until else "9"

    def cell(value) -> str:
        # 호스트명처럼 외부에서 온 값이 엑셀에서 수식으로 실행되지 않게 한다.
        text = "" if value is None else str(value)
        return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) and text != "-" else text

    database = db.Database(db_path)
    try:
        writer = csv.writer(sys.stdout)
        writer.writerow(["번호", "시각", "작업자", "작업", "대상", "이름", "결과", "접속 IP"])
        with database.read() as connection:
            for row in connection.execute(
                    "SELECT * FROM audit_logs WHERE created_at >= ? AND created_at < ? ORDER BY id",
                    (since, until)):
                detail = json.loads(row["detail"])
                writer.writerow([cell(value) for value in (
                    row["id"],
                    datetime.fromisoformat(row["created_at"]).astimezone().isoformat(timespec="seconds"),
                    row["actor"], row["action"], row["target"], detail.get("hostname"),
                    detail.get("status"), row["source_ip"])])
        return 0
    finally:
        database.close()


def restore_command(args: argparse.Namespace, config) -> int:
    source = args.file.resolve()
    if args.with_config:
        config = parse_config(backups.config_text(source))
    summary = backups.restore(
        source, config.resolve(config.database.path), config.resolve(config.repo.path),
        PROJECT_ROOT / "var" / "backup", f"os:{os_user()}",
        config_file() if args.with_config else None)
    print(f"복구했습니다: {source.name}")
    print(f"- 끝나지 않았던 작업 {summary['jobs']}건을 정리하고, 실행 중이던 일괄 배포 "
          f"{summary['campaigns']}건을 일시 중단했습니다")
    if summary["saved"]:
        print(f"- 이전 파일을 보관했습니다: {summary['saved']}")
    if summary["missing_snapshots"]:
        print("- repo/에 RPM이 없는 스냅샷이 있습니다. repo/를 되돌리거나 다시 반입하십시오: "
              + ", ".join(summary["missing_snapshots"]))
    print("- 백업 이후에 폐기한 서버와 사용 중지한 계정은 이전 상태로 돌아왔을 수 있으니 확인하십시오")
    return 0


def repo_command(args: argparse.Namespace, config, db_path: Path) -> int:
    from . import snapshots
    from .repository import Repository, RepositoryError, find_repos

    database = db.Database(db_path)
    actor = os_user()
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


def positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise ValueError
    return value


def day(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="ospatch_server")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "migrate", "health", "check-config"):
        commands.add_parser(name)
    backup = commands.add_parser("backup", prog="server-backup.sh")
    backup.add_argument("--dir", type=Path, default=PROJECT_ROOT / "var" / "backup",
                        help="저장할 디렉터리 (기본값: var/backup)")
    backup.add_argument("--keep", type=positive, metavar="N", help="최근 N개만 남기고 오래된 백업을 삭제")
    restore = commands.add_parser("restore", prog="server-restore.sh")
    restore.add_argument("file", type=Path, help="server-backup.sh로 만든 파일")
    restore.add_argument("--with-config", action="store_true", help="config.yaml도 백업한 내용으로 바꾼다")
    audit = commands.add_parser("audit", prog="server-audit.sh")
    audit.add_argument("--since", type=day, metavar="YYYY-MM-DD", help="이 날짜부터")
    audit.add_argument("--until", type=day, metavar="YYYY-MM-DD", help="이 날짜까지(포함)")
    accounts = commands.add_parser("user", prog="server-user.sh").add_subparsers(
        dest="action", required=True)
    accounts.add_parser("list", help="계정 목록")
    roles_help = "쉼표로 구분: viewer(조회), operator(작업 생성), approver(승인과 실행), admin(서버 관리)"
    for name, text in (("add", "계정 추가"), ("roles", "역할 변경"), ("password", "비밀번호 재설정"),
                       ("disable", "사용 중지"), ("enable", "다시 사용")):
        action = accounts.add_parser(name, help=text)
        action.add_argument("name", help="계정 이름")
        if name in ("add", "roles"):
            action.add_argument("--roles", required=True, help=roles_help)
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
            print(backups.create(db_path, config_file(), args.dir.resolve(), args.keep))
            return 0
        if command == "restore":
            return restore_command(args, config)
        if command == "user":
            return user_command(args, db_path)
        if command == "audit":
            return audit_command(args, db_path)
        if command == "repo":
            return repo_command(args, config, db_path)

        import uvicorn

        from .app import create_app

        logging_config = log_config(
            PROJECT_ROOT / "log", config.server.log_level, config.log.max_size_mb, config.log.backup_count
        )
        app = create_app(config, db.Database(db_path))
    except (OSError, ValueError, sqlite3.Error, db.DatabaseError, backups.BackupError) as exc:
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
