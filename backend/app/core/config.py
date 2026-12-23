from functools import lru_cache
from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    app_name: str = "AD User Manager"

    db_host: str = "mariadb"
    db_port: int = 3306
    db_name: str = "admgr"
    db_user: str = "admgr"
    db_password: str = ""

    redis_url: str = "redis://redis:6379/0"

    secret_key: str
    encryption_key: str
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    cookie_secure: bool = False

    admin_username: str = "admin"
    admin_password: str = ""
    admin_email: str = ""

    max_login_attempts: int = 5
    lockout_minutes: int = 15
    login_rate_per_minute: int = 20

    max_upload_mb: int = 5
    max_upload_rows: int = 5000

    # Separation of duties: confirmer != approver, approver != provisioner, creator != approver
    sod_enforce: bool = True
    # The old bulk-import path creates AD accounts directly, without SOC review or Production approval.
    # Off by default; the approval workflow (Requests) is the supported way to create accounts.
    allow_direct_bulk_create: bool = False

    # Exchange / SMTP (password-reset delivery). Leave smtp_host empty to disable e-mail.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_tls_mode: str = "starttls"  # starttls | ssl | none
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    reset_rate_per_hour: int = 10  # per requester
    reset_rate_per_target_hour: int = 3

    # Seed values for the AD settings row (edited in the UI afterwards)
    ad_mode: str = "mock"
    ad_hosts: str = ""
    ad_port: int = 636
    ad_base_dn: str = "DC=example,DC=com"
    ad_bind_dn: str = ""
    ad_bind_password: str = ""
    ad_upn_suffix: str = "example.com"
    ad_default_ou: str = ""
    ad_groups_ou: str = ""
    ad_ca_cert_file: str = "/etc/ssl/ad/ad-ca.pem"

    @property
    def database_url(self) -> str:
        return (
            f"mysql+pymysql://{quote_plus(self.db_user)}:{quote_plus(self.db_password)}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}?charset=utf8mb4"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
