"""Idempotent start-up seed: permission catalogue, default roles, first admin, AD settings, mock directory."""

import logging
import uuid

from sqlalchemy import func, select

from app.core.config import settings
from app.core.permissions import ADMIN_ROLE, DEFAULT_ROLES, PERMISSIONS
from app.core.security import encrypt, hash_password
from app.db import SessionLocal
from app.models import AdSettings, AppUser, MockAdUser, Permission, Role
from app.services.ad.mock import mock_groups, mock_ous

log = logging.getLogger("seed")
logging.basicConfig(level=logging.INFO)


def seed_permissions(db) -> dict[str, Permission]:
    existing = {p.code: p for p in db.scalars(select(Permission))}
    for code, group, desc in PERMISSIONS:
        p = existing.get(code)
        if not p:
            p = Permission(code=code)
            db.add(p)
            existing[code] = p
        p.group_name, p.description = group, desc
    db.flush()
    return existing


def seed_roles(db, perms: dict[str, Permission]) -> None:
    for name, (desc, codes) in DEFAULT_ROLES.items():
        role = db.scalar(select(Role).where(Role.name == name))
        if role is None:
            role = Role(name=name, description=desc, is_system=name == ADMIN_ROLE,
                        permissions=[perms[c] for c in codes])
            db.add(role)
            log.info("Created role %s", name)
        elif name == ADMIN_ROLE:
            role.is_system = True
            role.permissions = list(perms.values())  # Admin always gets new permissions
    db.flush()


def seed_admin(db) -> None:
    if db.scalar(select(func.count()).select_from(AppUser)):
        return
    if not settings.admin_password:
        raise SystemExit("ADMIN_PASSWORD must be set for the first start.")
    admin_role = db.scalar(select(Role).where(Role.name == ADMIN_ROLE))
    db.add(AppUser(username=settings.admin_username, email=settings.admin_email or None, full_name="Administrator",
                   password_hash=hash_password(settings.admin_password), must_change_password=True,
                   roles=[admin_role]))
    log.info("Created first admin user '%s' (must change password at first login)", settings.admin_username)


def seed_ad_settings(db) -> None:
    if db.scalar(select(AdSettings)):
        return
    base = settings.ad_base_dn
    db.add(AdSettings(
        mode=settings.ad_mode if settings.ad_mode in ("mock", "ldap") else "mock",
        hosts=settings.ad_hosts,
        port=settings.ad_port,
        base_dn=base,
        bind_dn=settings.ad_bind_dn,
        bind_password_enc=encrypt(settings.ad_bind_password) if settings.ad_bind_password else None,
        upn_suffix=settings.ad_upn_suffix,
        default_ou=settings.ad_default_ou or f"OU=Users,OU=Genex,{base}",
        groups_ou=settings.ad_groups_ou or f"OU=Groups,OU=Genex,{base}",
    ))
    log.info("Created AD settings (mode=%s)", settings.ad_mode)


# Test directory content: reproduces the situations in AD-Login-Result.csv
MOCK_USERS = [
    # display name, sam, first, last, ou name, enabled, locked
    ("Papri Mondal", "genex.pmondal", "Papri", "Mondal", "Finance", True, False),
    ("Sharif Hossain", "genex.shossain", "Sharif", "Hossain", "IT", True, False),
    ("Md. Arif Hossian", "genex.mhossian", "Md. Arif", "Hossian", "Dhaka", True, False),
    ("Md. Arif Hossian1", "genex.mhossian1", "Md. Arif", "Hossian", "Chattogram", True, False),
    ("Md. Arif Hossian3", "genex.arifh3", "Md. Arif", "Hossian", "Dhaka", False, False),
    ("Rahim Uddin", "genex.rahimuddin", "Rahim", "Uddin", "Dhaka", True, True),
    ("Karim Ahmed", "genex.karimahmed", "Karim", "Ahmed", "Disabled Users", False, False),
]


def seed_mock_directory(db, base_dn: str, upn_suffix: str) -> None:
    if db.scalar(select(func.count()).select_from(MockAdUser)):
        return
    ous = {o["name"]: o["dn"] for o in mock_ous(base_dn)}
    groups = mock_groups(base_dn)
    pw = hash_password("Mock-Passw0rd!")
    for display, sam, first, last, ou, enabled, locked in MOCK_USERS:
        db.add(MockAdUser(
            object_guid=str(uuid.uuid4()), sam=sam, display_name=display, cn=display, given_name=first, sn=last,
            upn=f"{sam}@{upn_suffix}", mail=f"{sam.split('.', 1)[-1]}@{upn_suffix}", dn=f"CN={display},{ous[ou]}",
            enabled=enabled, locked=locked, password_hash=pw, groups=[groups[0]["dn"]],
            attributes={"department": ou, "company": "Genex"},
        ))
    log.info("Seeded mock directory with %d users", len(MOCK_USERS))


def grant_default_permissions(db, dry_run: bool = True) -> list[tuple[str, str]]:
    """Adds permissions that the built-in roles have by default but an upgraded install lacks.

    Purely additive and never touches Admin or custom roles. It cannot tell "never had it" from "an administrator
    removed it on purpose", so it is a command someone runs and reviews (default: dry run), not part of start-up."""
    perms = {p.code: p for p in db.scalars(select(Permission))}
    granted: list[tuple[str, str]] = []
    for name, (_desc, codes) in DEFAULT_ROLES.items():
        if name == ADMIN_ROLE:
            continue
        role = db.scalar(select(Role).where(Role.name == name))
        if role is None:
            continue
        have = {p.code for p in role.permissions}
        for code in codes:
            if code not in have and code in perms:
                granted.append((name, code))
                if not dry_run:
                    role.permissions.append(perms[code])
    if not dry_run:
        db.commit()
    return granted


def main() -> None:
    import sys

    if "--grant-default-permissions" in sys.argv:
        db = SessionLocal()
        try:
            apply = "--apply" in sys.argv
            seed_permissions(db)
            db.commit()
            changes = grant_default_permissions(db, dry_run=not apply)
            for role, code in changes:
                print(f"{'granted' if apply else 'would grant'}: {code} -> {role}")
            print(f"{len(changes)} change(s)." + ("" if apply else " Dry run; add --apply to make them."))
        finally:
            db.close()
        return
    db = SessionLocal()
    try:
        perms = seed_permissions(db)
        seed_roles(db, perms)
        seed_admin(db)
        seed_ad_settings(db)
        db.flush()
        s = db.scalar(select(AdSettings))
        seed_mock_directory(db, s.base_dn, s.upn_suffix)
        db.commit()
    finally:
        db.close()


if __name__ == "__main__":
    main()
