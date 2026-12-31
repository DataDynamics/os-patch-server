"""로컬 계정, 역할, 로그인 세션.

계정이 하나도 없으면 로그인 없이 모든 기능을 쓸 수 있다. 첫 계정을 만드는 순간부터 로그인이 필요하다.
"""
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from sqlite3 import Connection

from .db import Database
from .service import ServiceError, audit, hash_token, timestamp

VIEWER, OPERATOR, APPROVER, ADMIN = "viewer", "operator", "approver", "admin"
ROLES = {VIEWER: "조회", OPERATOR: "작업 생성", APPROVER: "승인과 실행", ADMIN: "서버 관리"}

# 감사 로그에서 사람이 아닌 작업자를 나타내는 이름이다.
RESERVED = ("agent", "system", "unknown")
MIN_PASSWORD, MAX_PASSWORD = 8, 128
# FIPS 모드의 EL에서도 쓸 수 있는 알고리즘이다.
ITERATIONS = 600_000

MAX_FAILURES = 5
LOCK_SECONDS = 300
HASH_SLOTS = 4


@dataclass(frozen=True)
class User:
    name: str
    roles: tuple[str, ...]
    login: bool  # False면 계정 없이 쓰는 상태이며 name은 확인되지 않은 참고값이다.

    def require(self, *roles: str) -> None:
        """나열한 역할 중 하나가 있어야 한다."""
        if self.login and not set(roles) & set(self.roles):
            names = " 또는 ".join(f"{role}({ROLES[role]})" for role in roles)
            raise ServiceError(403, f"권한이 없습니다. 필요한 역할: {names}")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    _, iterations, salt, digest = stored.split("$")
    found = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
    return hmac.compare_digest(found.hex(), digest)


# 없는 계정도 같은 시간이 걸리게 해서 계정이 있는지 알 수 없게 한다.
_DUMMY = f"pbkdf2_sha256${ITERATIONS}${'00' * 16}${'00' * 32}"


def check_password_rule(password: str) -> None:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ServiceError(422, f"비밀번호는 {MIN_PASSWORD}~{MAX_PASSWORD}자로 정하십시오")


def parse_roles(text: str) -> list[str]:
    roles = {role.strip() for role in text.split(",") if role.strip()}
    if not roles or roles - ROLES.keys():
        raise ServiceError(422, f"역할은 {', '.join(ROLES)} 중에서 쉼표로 구분해 지정하십시오")
    return [role for role in ROLES if role in roles]


def enabled(db: Connection) -> bool:
    return db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def find(db: Connection, username: str) -> dict | None:
    row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return {**dict(row), "roles": json.loads(row["roles"])} if row else None


def _get(db: Connection, username: str) -> dict:
    user = find(db, username)
    if user is None:
        raise ServiceError(404, f"계정이 없습니다: {username}")
    return user


def list_users(db: Connection) -> list[dict]:
    return [find(db, row["username"]) for row in db.execute("SELECT username FROM users ORDER BY username")]


def check_new(db: Connection, username: str) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9._-]{0,31}", username) or username in RESERVED:
        raise ServiceError(422, "계정 이름은 영문 소문자로 시작하고 소문자, 숫자, . _ - 만 쓸 수 있습니다"
                                f" (32자 이하, {', '.join(RESERVED)} 제외)")
    if find(db, username):
        raise ServiceError(409, f"이미 있는 계정입니다: {username}")


def add(db: Connection, username: str, password_hash: str, roles: list[str], actor: str) -> None:
    check_new(db, username)
    db.execute("INSERT INTO users (username, password_hash, roles, created_at) VALUES (?, ?, ?, ?)",
               (username, password_hash, json.dumps(roles), timestamp()))
    audit(db, actor, "user.add", username, None, hostname="-", status=",".join(roles))


def set_roles(db: Connection, username: str, roles: list[str], actor: str) -> None:
    before = _get(db, username)["roles"]
    db.execute("UPDATE users SET roles = ? WHERE username = ?", (json.dumps(roles), username))
    audit(db, actor, "user.roles", username, None, hostname="-",
          status=f"{','.join(before)} -> {','.join(roles)}")


def set_password(db: Connection, username: str, password_hash: str, actor: str, ip: str | None) -> None:
    _get(db, username)
    db.execute("UPDATE users SET password_hash = ? WHERE username = ?", (password_hash, username))
    audit(db, actor, "user.password", username, ip, hostname="-", status="changed")


def set_disabled(db: Connection, username: str, disabled: bool, actor: str) -> None:
    _get(db, username)
    db.execute("UPDATE users SET disabled_at = ? WHERE username = ?",
               (timestamp() if disabled else None, username))
    action = "disable" if disabled else "enable"
    audit(db, actor, f"user.{action}", username, None, hostname="-", status=action + "d")


def forbid_self_approval(user: User, requester: str) -> None:
    if user.login and user.name == requester:
        raise ServiceError(403, "본인이 요청한 작업은 승인할 수 없습니다. 다른 승인자에게 요청하거나"
                                " config.yaml의 admin.allow_self_approval을 켜십시오")


class Sessions:
    """로그인 상태. 메모리에만 두므로 Server를 다시 시작하면 모두 다시 로그인해야 한다."""

    def __init__(self, database: Database, hours: int) -> None:
        self._database = database
        self._seconds = hours * 3600
        self._lock = threading.Lock()
        self._sessions: dict[str, dict] = {}
        self._failures: dict[str, tuple[int, float]] = {}
        self._slots = threading.BoundedSemaphore(HASH_SLOTS)

    def _verify(self, username: str, password: str) -> dict | None:
        """비밀번호를 확인한다. 동시에 여러 번 시도해도 횟수 제한을 넘지 못하게 먼저 센다."""
        now = time.monotonic()
        with self._lock:
            self._failures = {name: item for name, item in self._failures.items()
                              if now - item[1] < LOCK_SECONDS}
            count = self._failures.get(username, (0, now))[0]
            if count >= MAX_FAILURES:
                raise ServiceError(429, f"로그인에 {MAX_FAILURES}번 실패했습니다."
                                        f" {LOCK_SECONDS // 60}분 뒤에 다시 시도하십시오")
            self._failures[username] = (count + 1, now)
        if not self._slots.acquire(timeout=5):
            raise ServiceError(429, "로그인 요청이 많습니다. 잠시 뒤에 다시 시도하십시오")
        try:
            with self._database.read() as db:
                user = find(db, username)
            matched = verify_password(password, user["password_hash"] if user else _DUMMY)
        finally:
            self._slots.release()
        if not matched or user is None or user["disabled_at"]:
            return None
        with self._lock:
            self._failures.pop(username, None)
        return user

    def login(self, username: str, password: str, ip: str | None) -> str:
        user = self._verify(username, password)
        with self._database.write() as db:
            # 이름 칸에 비밀번호를 잘못 넣는 일이 있어 없는 계정의 이름은 남기지 않는다.
            known = username if find(db, username) else "unknown"
            audit(db, known, "auth.login", known, ip, hostname="-",
                  status="success" if user else "failed")
        if user is None:
            raise ServiceError(401, "계정 또는 비밀번호가 맞지 않습니다")
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._sessions = {key: item for key, item in self._sessions.items() if item["until"] > now}
            self._sessions[hash_token(token)] = {
                "username": username, "password_hash": user["password_hash"],
                "until": now + self._seconds}
        return token

    def user(self, db: Connection, token: str) -> User:
        """요청할 때마다 계정을 다시 읽으므로 역할 변경, 사용 중지, 비밀번호 변경이 바로 적용된다."""
        with self._lock:
            session = self._sessions.get(hash_token(token))
        account = find(db, session["username"]) if session else None
        if (account is None or session["until"] <= time.monotonic() or account["disabled_at"]
                or account["password_hash"] != session["password_hash"]):
            self.logout(token)
            raise ServiceError(401, "로그인이 필요합니다")
        return User(account["username"], tuple(account["roles"]), True)

    def logout(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(hash_token(token), None)

    def change_password(self, user: User, token: str, current: str, new: str, ip: str | None) -> None:
        """본인 비밀번호를 바꾼다. 같은 계정으로 로그인한 다른 화면은 로그아웃된다."""
        check_password_rule(new)
        if self._verify(user.name, current) is None:
            raise ServiceError(403, "현재 비밀번호가 맞지 않습니다")
        new_hash = hash_password(new)
        with self._database.write() as db:
            set_password(db, user.name, new_hash, user.name, ip)
        with self._lock:
            if session := self._sessions.get(hash_token(token)):
                session["password_hash"] = new_hash
