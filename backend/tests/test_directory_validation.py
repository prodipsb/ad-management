from app.services.ad.base import OBJECT_CLASS_CHAIN, validate_inspection
from app.services.ad.ldap import _sid
from tests.conftest import FakeAd


def good():
    ad = FakeAd()
    from app.services.ad.base import NewUser

    ad.create_user(NewUser(ou_dn=FakeAd.OU, cn="A B", sam="genex.ab", upn="genex.ab@example.test",
                           display_name="A B", given_name="A", sn="B", password="x"))
    return ad.inspect_user("genex.ab")


def test_inetorgperson_passes_all_checks():
    assert all(c["ok"] for c in validate_inspection(good()))


def test_plain_user_fails_inetorg_check_only():
    info = good()
    info["object_classes"] = OBJECT_CLASS_CHAIN["user"]
    failed = [c["check"] for c in validate_inspection(info) if not c["ok"]]
    assert failed == ["objectClass contains inetOrgPerson"]


def test_not_a_security_principal_is_flagged():
    info = good()
    info.update(object_classes=["top", "person", "inetOrgPerson"], sam_account_type=0, sid="")
    failed = {c["check"] for c in validate_inspection(info) if not c["ok"]}
    assert {"objectClass contains user (security principal)", "objectSid present",
            "sAMAccountType is a normal user account"} <= failed


def test_missing_account_and_pwdlastset():
    assert validate_inspection(None)[0]["ok"] is False
    info = good()
    info["pwd_last_set"] = 123
    assert [c["check"] for c in validate_inspection(info) if not c["ok"]] == ["pwdLastSet = 0 (change at next logon)"]
    assert all(c["ok"] for c in validate_inspection(info, expect_must_change=False))


def test_sid_parser():
    raw = bytes([1, 5, 0, 0, 0, 0, 0, 5]) + (21).to_bytes(4, "little") + (7).to_bytes(4, "little") \
        + (8).to_bytes(4, "little") + (9).to_bytes(4, "little") + (1105).to_bytes(4, "little")
    assert _sid(raw) == "S-1-5-21-7-8-9-1105"
