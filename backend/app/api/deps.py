from __future__ import annotations

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.container import Container
from app.core.security import CurrentUser, decode_access_token

_bearer = HTTPBearer(auto_error=False)


def get_container(request: Request) -> Container:
    return request.app.state.container


def get_current_user(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
                     container: Container = Depends(get_container)) -> CurrentUser:
    token = creds.credentials if creds else None    # tokens are never accepted in URLs
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated", {"WWW-Authenticate": "Bearer"})
    s = container.settings
    try:
        payload = decode_access_token(token, s.jwt_secret, s.jwt_algorithm)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired, please sign in again")
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token")
    row = container.repos.users.get(int(payload["sub"]))
    if row is None or row.get("active") != "Y":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User is not active")
    depts = ([d.strip() for d in row["departments"].split(",") if d.strip()] if isinstance(row.get("departments"), str) else row.get("departments")) if row.get("departments") else None
    return CurrentUser(row["user_id"], row["username"], row["role"], row.get("full_name"), depts)


def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator role required")
    return user


def client_ip(request: Request) -> str | None:
    fwd = request.headers.get("x-forwarded-for")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else None)
