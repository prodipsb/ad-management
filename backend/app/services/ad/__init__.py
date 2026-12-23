from contextlib import contextmanager

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import decrypt
from app.models import AdSettings
from app.services.ad.base import Directory, DirectoryError


def load_ad_settings(db: Session, domain_id: int | None = None) -> AdSettings:
    """A specific domain, or the default one. Callers that act for a user must go through core.domains."""
    if domain_id is not None:
        s = db.get(AdSettings, domain_id)
    else:
        s = db.scalar(select(AdSettings).order_by(AdSettings.is_default.desc(), AdSettings.id).limit(1))
    if not s:
        raise DirectoryError("AD settings are not initialised.")
    return s


def open_directory(s: AdSettings) -> Directory:
    if s.mode == "mock":
        from app.services.ad.mock import MockDirectory

        return MockDirectory(s.base_dn, s.upn_suffix)
    from app.services.ad.ldap import LdapDirectory

    reader = LdapDirectory(s, decrypt(s.bind_password_enc), settings.ad_ca_cert_file)
    if getattr(s, "write_mode", "ldap") == "worker":
        from app.services.ad.worker_dir import WorkerDirectory

        return WorkerDirectory(s.id, reader)
    return reader


@contextmanager
def directory_for(db: Session, s: AdSettings | None = None):
    d = open_directory(s or load_ad_settings(db))
    try:
        yield d
    finally:
        d.close()
