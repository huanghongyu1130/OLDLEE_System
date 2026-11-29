import hashlib
import hmac
import os

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.db import get_db
from app.models import User

ITER = 260_000


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, ITER)
    return f"pbkdf2${ITER}${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, it, salt, h = stored.split("$")
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(it))
    return hmac.compare_digest(dk.hex(), h)


class LoginRequired(Exception):
    pass


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if not user or not user.active:
        raise LoginRequired()
    from app.services import monitor
    monitor.seen(user.id)
    return user


def ensure_admin(db: Session) -> None:
    if not config.ADMIN_PASSWORD:
        return
    if db.scalar(select(User).where(User.username == config.ADMIN_USERNAME)):
        return
    db.add(User(username=config.ADMIN_USERNAME, display_name="管理員",
                password_hash=hash_password(config.ADMIN_PASSWORD)))
    db.commit()
