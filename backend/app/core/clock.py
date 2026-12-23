from datetime import datetime, timezone


def utcnow() -> datetime:
    """Naive UTC 'now', the form every DateTime column in this app stores (datetime.utcnow is deprecated)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
