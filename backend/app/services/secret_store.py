"""Short-lived, single-use hand-over of a generated password. Never touches the database or logs."""

from app.core.redis import get_redis
from app.core.security import decrypt, encrypt

TTL_SECONDS = 3600


def put(key: str, secret: str, ttl: int = TTL_SECONDS) -> None:
    get_redis().set(f"secret:{key}", encrypt(secret), ex=ttl)


def pop(key: str) -> str | None:
    """Returns the secret once and removes it."""
    value = get_redis().getdel(f"secret:{key}")
    return decrypt(value) if value else None
