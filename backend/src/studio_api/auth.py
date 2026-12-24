"""Sign-in of PtahCAD Studio: accounts added by hand, JSON Web Tokens.

There is no public sign-up. An administrator adds each account on the server with
``ptahcad-studio-users add <name>``; the accounts live in one JSON file
(``PTAHCAD_USERS_FILE``, by default ``~/.ptahcad/users.json``) with scrypt password
hashes. ``POST /api/auth/login`` trades a name and a password for a signed token
(HS256), which the studio sends as ``Authorization: Bearer <token>`` on every call.

A token names the account and the account's token version: removing the account or
changing its password ends every token already given out, without waiting for expiry.

``PTAHCAD_AUTH=off`` turns the sign-in off, for a studio that only listens on this
computer; the server refuses to listen on another address that way (see ``main.run``).
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt

ROLES = ("admin", "user")
ALGORITHM = "HS256"
# scrypt cost: 2^15 x 8 x 1 needs 32 MiB and about 50 ms, the usual interactive setting.
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**15, 8, 1
_SCRYPT_MAXMEM = 64 * 1024 * 1024
# Throttle: so many failed sign-ins for one name from one address, then a pause.
MAX_FAILURES = 5
FAILURE_WINDOW_S = 15 * 60


class AuthError(Exception):
    """A missing, expired or revoked token, or a wrong name or password."""


# ---- passwords -------------------------------------------------------------------


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, maxmem=_SCRYPT_MAXMEM
    )
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(
            password.encode(),
            salt=base64.b64decode(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            maxmem=_SCRYPT_MAXMEM,
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# A hash that never matches, checked when the name is unknown so that a wrong name and a
# wrong password take the same time.
_DUMMY_HASH = hash_password(secrets.token_hex(16))


# ---- the accounts file -----------------------------------------------------------


@dataclass
class User:
    name: str
    role: str
    password: str
    token_version: int = 1
    created: str = ""

    def public(self) -> dict[str, Any]:
        return {"name": self.name, "role": self.role}


class UserStore:
    """The accounts file, read again whenever it changes on disk."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._users: dict[str, User] = {}

    def _load(self) -> dict[str, User]:
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime
            except FileNotFoundError:
                self._mtime, self._users = None, {}
                return self._users
            if mtime != self._mtime:
                raw = json.loads(self.path.read_text(encoding="utf-8") or "{}")
                self._users = {
                    name: User(name=name, **fields) for name, fields in raw.get("users", {}).items()
                }
                self._mtime = mtime
            return self._users

    def get(self, name: str) -> User | None:
        return self._load().get(name)

    def all(self) -> list[User]:
        return sorted(self._load().values(), key=lambda u: u.name)

    def _write(self, users: dict[str, User]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "users": {
                u.name: {
                    "role": u.role,
                    "password": u.password,
                    "token_version": u.token_version,
                    "created": u.created,
                }
                for u in sorted(users.values(), key=lambda u: u.name)
            }
        }
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, self.path)
        with self._lock:
            self._mtime = None  # read it again next time

    def add(self, name: str, password: str, role: str = "user") -> User:
        _check_name(name)
        _check_password(password)
        if role not in ROLES:
            raise ValueError(f"rôle inconnu « {role} » (rôles : {', '.join(ROLES)})")
        users = dict(self._load())
        if name in users:
            raise ValueError(f"le compte « {name} » existe déjà")
        users[name] = User(
            name=name,
            role=role,
            password=hash_password(password),
            created=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        self._write(users)
        return users[name]

    def set_password(self, name: str, password: str) -> None:
        _check_password(password)
        users = dict(self._load())
        user = users.get(name)
        if user is None:
            raise KeyError(name)
        users[name] = User(
            name=name,
            role=user.role,
            password=hash_password(password),
            token_version=user.token_version + 1,
            created=user.created,
        )
        self._write(users)

    def remove(self, name: str) -> None:
        users = dict(self._load())
        if users.pop(name, None) is None:
            raise KeyError(name)
        self._write(users)


def _check_name(name: str) -> None:
    if not (1 <= len(name) <= 64) or not all(c.isalnum() or c in "._-@" for c in name):
        raise ValueError("nom de compte : 1 à 64 lettres, chiffres ou « . _ - @ »")


def _check_password(password: str) -> None:
    if len(password) < 10:
        raise ValueError("mot de passe trop court : 10 caractères au moins")


# ---- settings and tokens ---------------------------------------------------------


def _default_dir() -> Path:
    return Path(os.environ.get("PTAHCAD_AUTH_DIR", Path.home() / ".ptahcad"))


def _secret_from_file(path: Path) -> str:
    """The signing key kept beside the accounts, made on first use."""
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(48)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # another process made it first
        return path.read_text(encoding="utf-8").strip()
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(key + "\n")
    return key


@dataclass
class Settings:
    enabled: bool
    users_file: Path = field(default_factory=lambda: _default_dir() / "users.json")
    secret: str | None = None  # None: read or make <auth dir>/jwt-secret
    ttl: timedelta = timedelta(hours=12)

    @classmethod
    def from_env(cls) -> Settings:
        flag = os.environ.get("PTAHCAD_AUTH", "on").strip().lower()
        if flag not in {"on", "off", "1", "0", "true", "false"}:
            raise ValueError("PTAHCAD_AUTH vaut on ou off")
        users = os.environ.get("PTAHCAD_USERS_FILE")
        return cls(
            enabled=flag in {"on", "1", "true"},
            users_file=Path(users) if users else _default_dir() / "users.json",
            secret=os.environ.get("PTAHCAD_JWT_SECRET") or None,
            ttl=timedelta(hours=float(os.environ.get("PTAHCAD_JWT_TTL_HOURS", "12"))),
        )


class Authenticator:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.users = UserStore(settings.users_file)
        self._secret = settings.secret
        self._failures: dict[tuple[str, str], list[float]] = {}
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    def bootstrap_admin(self) -> str | None:
        """Make the first admin from PTAHCAD_ADMIN_NAME and PTAHCAD_ADMIN_PASSWORD.

        For a server set up from its environment (a container): only when that account
        does not exist yet, so a password changed later with the command line stays.
        """
        name = os.environ.get("PTAHCAD_ADMIN_NAME", "").strip()
        password = os.environ.get("PTAHCAD_ADMIN_PASSWORD", "")
        if not (self.enabled and name and password) or self.users.get(name):
            return None
        self.users.add(name, password, role="admin")
        return name

    @property
    def secret(self) -> str:
        if self._secret is None:
            self._secret = _secret_from_file(self.settings.users_file.parent / "jwt-secret")
        return self._secret

    # -- sign-in --

    def login(self, name: str, password: str, client: str = "") -> dict[str, Any]:
        key = (client, name)
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._failures.get(key, []) if now - t < FAILURE_WINDOW_S]
            self._failures[key] = recent
            if len(recent) >= MAX_FAILURES:
                wait = int(FAILURE_WINDOW_S - (now - recent[0])) + 1
                raise PermissionError(wait)
        user = self.users.get(name)
        if not verify_password(password, user.password if user else _DUMMY_HASH) or not user:
            with self._lock:
                self._failures.setdefault(key, []).append(now)
            raise AuthError("nom ou mot de passe incorrect")
        with self._lock:
            self._failures.pop(key, None)
        return {
            "token": self.issue(user),
            "token_type": "bearer",
            "expires_in": int(self.settings.ttl.total_seconds()),
            "user": user.public(),
        }

    def issue(self, user: User) -> str:
        now = datetime.now(UTC)
        claims = {
            "sub": user.name,
            "role": user.role,
            "ver": user.token_version,
            "iat": now,
            "exp": now + self.settings.ttl,
        }
        return jwt.encode(claims, self.secret, algorithm=ALGORITHM)

    def verify(self, token: str) -> User:
        try:
            claims = jwt.decode(
                token, self.secret, algorithms=[ALGORITHM], options={"require": ["exp", "sub"]}
            )
        except jwt.ExpiredSignatureError:
            raise AuthError("session expirée : reconnectez-vous") from None
        except jwt.InvalidTokenError:
            raise AuthError("jeton invalide") from None
        user = self.users.get(str(claims["sub"]))
        if user is None or claims.get("ver") != user.token_version:
            raise AuthError("session révoquée : reconnectez-vous")
        return user


def bearer(header: str | None) -> str | None:
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


# ---- command line: accounts are added by hand ------------------------------------


def _read_password(args: argparse.Namespace) -> str:
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Mot de passe : ")
    if getpass.getpass("Encore une fois : ") != first:
        raise ValueError("les deux mots de passe diffèrent")
    return first


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ptahcad-studio-users",
        description="Comptes du studio PtahCAD (pas d'inscription : on les ajoute ici).",
    )
    parser.add_argument(
        "--file", type=Path, help="fichier des comptes (défaut : PTAHCAD_USERS_FILE)"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="ajouter un compte")
    add.add_argument("name")
    add.add_argument("--role", choices=ROLES, default="user")
    add.add_argument("--password-stdin", action="store_true", help="lire le mot de passe")
    pw = sub.add_parser("passwd", help="changer un mot de passe (déconnecte ce compte)")
    pw.add_argument("name")
    pw.add_argument("--password-stdin", action="store_true")
    rm = sub.add_parser("remove", help="supprimer un compte (le déconnecte)")
    rm.add_argument("name")
    sub.add_parser("list", help="lister les comptes")
    args = parser.parse_args(argv)

    store = UserStore(args.file or Settings.from_env().users_file)
    try:
        if args.command == "add":
            user = store.add(args.name, _read_password(args), args.role)
            print(f"Compte « {user.name} » ({user.role}) ajouté dans {store.path}")
        elif args.command == "passwd":
            store.set_password(args.name, _read_password(args))
            print(f"Mot de passe de « {args.name} » changé ; ses sessions sont fermées.")
        elif args.command == "remove":
            store.remove(args.name)
            print(f"Compte « {args.name} » supprimé.")
        else:
            users = store.all()
            if not users:
                print(f"Aucun compte dans {store.path}")
            for u in users:
                print(f"{u.name}\t{u.role}\t{u.created}")
    except KeyError as exc:
        print(f"Pas de compte « {exc.args[0]} ».", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Refusé : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
