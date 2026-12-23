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


def peek(key: str) -> str | None:
    """Reads without consuming (a claim that is not yet acknowledged must be able to be handed out again)."""
    value = get_redis().get(f"secret:{key}")
    return decrypt(value) if value else None


def discard(key: str) -> None:
    get_redis().delete(f"secret:{key}")
