#!/usr/bin/env python3
"""Zero-dependency account registration, login, session cookies, and password management."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from typing import Any

if __package__:
    from . import server
else:
    import server

USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{1,63}$")
RESERVED_USERNAMES = frozenset({"__proto__", "prototype", "constructor", "admin_system", "null", "none"})
PBKDF2_ITERATIONS = 210_000
MIN_PASSWORD_LEN = 6
MAX_PASSWORD_LEN = 128
SESSION_COOKIE_NAME = "laparo_session"
DEFAULT_SESSION_TTL_SEC = 7 * 24 * 3600
LOGIN_WINDOW_SEC = 300
LOGIN_MAX_FAILURES = 10


class AuthError(ValueError):
    """Authentication or authorization error with an HTTP status code."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _now_utc().isoformat(timespec="seconds")


def normalize_username(raw: Any) -> str:
    if not isinstance(raw, str):
        raise AuthError("账号格式无效", 400)
    cleaned = raw.strip().lower()
    if (
        not USERNAME_RE.fullmatch(cleaned)
        or ".." in cleaned
        or cleaned in RESERVED_USERNAMES
    ):
        raise AuthError("账号需为 2–64 位字母、数字、点、下划线或连字符，且以字母或数字开头（如 dr_zhang）", 400)
    return cleaned


def normalize_display_name(raw: Any, fallback: str) -> str:
    if raw is None:
        return fallback
    if not isinstance(raw, str):
        raise AuthError("显示姓名格式无效", 400)
    cleaned = raw.strip()
    if len(cleaned) > 64:
        raise AuthError("显示姓名不能超过 64 个字符", 400)
    return cleaned or fallback


def validate_password(raw: Any) -> str:
    if not isinstance(raw, str) or len(raw) < MIN_PASSWORD_LEN or len(raw) > MAX_PASSWORD_LEN:
        raise AuthError(f"密码长度需为 {MIN_PASSWORD_LEN}–{MAX_PASSWORD_LEN} 个字符", 400)
    return raw


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iter_str, salt_hex, hash_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, TypeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _public_user(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "user_id": record["user_id"],
        "display_name": record.get("display_name") or record["user_id"],
        "created_at": record.get("created_at", ""),
    }


def _save_private_json(path: Path, data: Any) -> None:
    server.save_json_atomic(path, data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class AuthStore:
    """Thread-safe local user & session store backed by atomic JSON files."""

    def __init__(
        self,
        root: Path,
        *,
        allow_register: bool = True,
        session_ttl_sec: int = DEFAULT_SESSION_TTL_SEC,
    ):
        self.root = root.resolve()
        self.allow_register = bool(allow_register)
        self.session_ttl_sec = max(60, int(session_ttl_sec))
        self.users_path = self.root / "users.json"
        self.sessions_path = self.root / "sessions.json"
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        self._users: dict[str, dict[str, Any]] = self._load_map(self.users_path)
        self._sessions: dict[str, dict[str, Any]] = self._load_map(self.sessions_path)
        self._prune_expired_locked()

    @staticmethod
    def _load_map(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Invalid auth store format: {path}")
        return data

    def _prune_expired_locked(self) -> bool:
        now_ts = time.time()
        expired = [k for k, s in self._sessions.items() if float(s.get("expires_ts", 0)) <= now_ts]
        for k in expired:
            del self._sessions[k]
        return bool(expired)

    def _persist_users_locked(self) -> None:
        _save_private_json(self.users_path, self._users)

    def _persist_sessions_locked(self) -> None:
        _save_private_json(self.sessions_path, self._sessions)

    def _check_rate_limit_locked(self, key: str) -> None:
        now_ts = time.monotonic()
        cutoff = now_ts - LOGIN_WINDOW_SEC
        recent = [t for t in self._failures.get(key, []) if t >= cutoff]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        if len(recent) >= LOGIN_MAX_FAILURES:
            raise AuthError("登录失败次数过多，请 5 分钟后再试", 429)

    def _record_failure_locked(self, key: str) -> None:
        now_ts = time.monotonic()
        cutoff = now_ts - LOGIN_WINDOW_SEC
        recent = [t for t in self._failures.get(key, []) if t >= cutoff]
        recent.append(now_ts)
        self._failures[key] = recent

    def _clear_failures_locked(self, key: str) -> None:
        self._failures.pop(key, None)

    def user_count(self) -> int:
        with self._lock:
            return len(self._users)

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            return [_public_user(u) for u in sorted(self._users.values(), key=lambda x: x["user_id"])]

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._users.get(user_id)
            return _public_user(rec) if rec else None

    def register(
        self,
        username: Any,
        password: Any,
        display_name: Any = "",
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        if not self.allow_register and not force:
            raise AuthError("当前站点已关闭自助注册，请联系管理员开通账号", 403)
        uid = normalize_username(username)
        pwd = validate_password(password)
        dname = normalize_display_name(display_name, uid)
        pw_hash = hash_password(pwd)
        now = _iso_now()
        with self._lock:
            if uid in self._users:
                raise AuthError(f"账号 {uid} 已被注册，请更换账号或直接登录", 409)
            record = {
                "user_id": uid,
                "display_name": dname,
                "password_hash": pw_hash,
                "created_at": now,
                "updated_at": now,
            }
            self._users[uid] = record
            self._persist_users_locked()
            return _public_user(record)

    def authenticate(self, username: Any, password: Any, *, client_key: str = "") -> dict[str, Any]:
        try:
            uid = normalize_username(username)
        except AuthError:
            raise AuthError("账号或密码错误", 401)
        if not isinstance(password, str) or not password or len(password) > MAX_PASSWORD_LEN:
            raise AuthError("账号或密码错误", 401)
        rate_key = f"{client_key}:{uid}"
        with self._lock:
            self._check_rate_limit_locked(rate_key)
            record = self._users.get(uid)
            stored_hash = record["password_hash"] if record else ""
        ok = bool(record) and verify_password(password, stored_hash)
        with self._lock:
            if not ok:
                self._record_failure_locked(rate_key)
                raise AuthError("账号或密码错误", 401)
            self._clear_failures_locked(rate_key)
            return _public_user(self._users[uid])

    def create_session(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        token_hash = _hash_token(token)
        now_ts = time.time()
        expires_ts = now_ts + self.session_ttl_sec
        expires_at = (_now_utc() + timedelta(seconds=self.session_ttl_sec)).isoformat(timespec="seconds")
        with self._lock:
            if user_id not in self._users:
                raise AuthError("账号不存在", 404)
            self._prune_expired_locked()
            self._sessions[token_hash] = {
                "user_id": user_id,
                "created_at": _iso_now(),
                "expires_ts": expires_ts,
                "expires_at": expires_at,
            }
            self._persist_sessions_locked()
        return token

    def get_user_by_token(self, token: str | None) -> dict[str, Any] | None:
        if not token or not isinstance(token, str):
            return None
        token_hash = _hash_token(token)
        with self._lock:
            session = self._sessions.get(token_hash)
            if not session:
                return None
            if float(session.get("expires_ts", 0)) <= time.time():
                self._sessions.pop(token_hash, None)
                self._persist_sessions_locked()
                return None
            record = self._users.get(session["user_id"])
            return _public_user(record) if record else None

    def revoke_session(self, token: str | None) -> None:
        if not token or not isinstance(token, str):
            return
        token_hash = _hash_token(token)
        with self._lock:
            if token_hash in self._sessions:
                del self._sessions[token_hash]
                self._persist_sessions_locked()

    def change_password(
        self,
        user_id: str,
        current_password: Any,
        new_password: Any,
        *,
        keep_token: str | None = None,
    ) -> None:
        if not isinstance(current_password, str) or not current_password:
            raise AuthError("请输入当前密码", 400)
        new_pwd = validate_password(new_password)
        with self._lock:
            record = self._users.get(user_id)
            if not record:
                raise AuthError("账号不存在", 404)
            stored_hash = record["password_hash"]
        if not verify_password(current_password, stored_hash):
            raise AuthError("当前密码不正确", 400)
        new_hash = hash_password(new_pwd)
        keep_hash = _hash_token(keep_token) if keep_token else None
        with self._lock:
            self._users[user_id]["password_hash"] = new_hash
            self._users[user_id]["updated_at"] = _iso_now()
            self._persist_users_locked()
            to_drop = [
                k for k, s in self._sessions.items()
                if s.get("user_id") == user_id and k != keep_hash
            ]
            if to_drop:
                for k in to_drop:
                    del self._sessions[k]
                self._persist_sessions_locked()

    def set_password_admin(self, username: str, new_password: str) -> dict[str, Any]:
        uid = normalize_username(username)
        new_pwd = validate_password(new_password)
        new_hash = hash_password(new_pwd)
        with self._lock:
            record = self._users.get(uid)
            if not record:
                raise AuthError(f"账号 {uid} 不存在", 404)
            record["password_hash"] = new_hash
            record["updated_at"] = _iso_now()
            self._persist_users_locked()
            to_drop = [k for k, s in self._sessions.items() if s.get("user_id") == uid]
            if to_drop:
                for k in to_drop:
                    del self._sessions[k]
                self._persist_sessions_locked()
            return _public_user(record)

    def update_profile(self, user_id: str, display_name: Any) -> dict[str, Any]:
        with self._lock:
            record = self._users.get(user_id)
            if not record:
                raise AuthError("账号不存在", 404)
            record["display_name"] = normalize_display_name(display_name, user_id)
            record["updated_at"] = _iso_now()
            self._persist_users_locked()
            return _public_user(record)


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="管理标注工作台专家账号与密码")
    parser.add_argument(
        "--storage-dir",
        type=Path,
        default=server.STUDIO_DIR / "guided_annotations",
        help="标注存储根目录（账号信息存放在 <storage-dir>/.auth/）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_create = sub.add_parser("create-user", help="创建专家账号")
    p_create.add_argument("--username", required=True, help="账号 ID（如 dr_zhang）")
    p_create.add_argument("--name", default="", help="显示姓名（选填）")

    p_reset = sub.add_parser("reset-password", help="重置已有账号密码")
    p_reset.add_argument("--username", required=True, help="账号 ID")

    sub.add_parser("list-users", help="列出已有账号")

    args = parser.parse_args()
    store = AuthStore(args.storage_dir / ".auth")
    if args.cmd == "list-users":
        users = store.list_users()
        if not users:
            print("暂无已注册账号。")
            return
        for u in users:
            print(f"{u['user_id']}\t{u['display_name']}\t{u['created_at']}")
        return

    pwd = getpass.getpass("请输入密码（至少 6 位）：")
    pwd2 = getpass.getpass("请再次确认密码：")
    if pwd != pwd2:
        print("两次输入的密码不一致。", file=sys.stderr)
        raise SystemExit(1)
    try:
        if args.cmd == "create-user":
            user = store.register(args.username, pwd, args.name, force=True)
            print(f"已创建账号：{user['user_id']}（{user['display_name']}）")
        else:
            user = store.set_password_admin(args.username, pwd)
            print(f"已重置密码：{user['user_id']}")
    except AuthError as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
