"""Password hashing (PBKDF2-SHA256), JWT tokens and role checks."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt

PBKDF2_ITERATIONS = 310_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_b64, hash_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt_b64), int(iters))
        return hmac.compare_digest(dk, base64.b64decode(hash_b64))
    except (ValueError, TypeError):
        return False


@dataclass
class CurrentUser:
    user_id: int
    username: str
    role: str
    full_name: str | None = None
    departments: list[str] | None = None   # None = all departments

    @property
    def is_admin(self) -> bool:
        return self.role == "ADMIN"

    def can_access_department(self, department: str | None) -> bool:
        if self.is_admin or self.departments is None:
            return True
        return department is not None and department.upper() in {d.upper() for d in self.departments}


def create_access_token(user: CurrentUser, secret: str, algorithm: str, expire_minutes: int) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user.user_id), "username": user.username, "role": user.role,
               "iat": now, "exp": now + timedelta(minutes=expire_minutes)}
    return jwt.encode(payload, secret, algorithm=algorithm)


def decode_access_token(token: str, secret: str, algorithm: str) -> dict:
    return jwt.decode(token, secret, algorithms=[algorithm])
