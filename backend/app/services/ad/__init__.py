from contextlib import contextmanager

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import decrypt
from app.models import AdSettings
from app.services.ad.base import Directory, DirectoryError


def load_ad_settings(db: Session) -> AdSettings:
    s = db.scalar(select(AdSettings).order_by(AdSettings.id).limit(1))
    if not s:
        raise DirectoryError("AD settings are not initialised.")
    return s


def open_directory(s: AdSettings) -> Directory:
    if s.mode == "mock":
        from app.services.ad.mock import MockDirectory

        return MockDirectory(s.base_dn, s.upn_suffix)
    from app.services.ad.ldap import LdapDirectory

    return LdapDirectory(s, decrypt(s.bind_password_enc), settings.ad_ca_cert_file)


@contextmanager
def directory_for(db: Session):
    d = open_directory(load_ad_settings(db))
    try:
        yield d
    finally:
        d.close()
