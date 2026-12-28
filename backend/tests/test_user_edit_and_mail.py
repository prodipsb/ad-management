from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import ad as api
from app.api import misc
from app.models import MailSettings
from app.services import mailer
from app.services.ad.base import NewUser
from tests.conftest import FakeAd, make_user

REQ = SimpleNamespace(client=None, headers={})


@pytest.fixture()
def env(db, ad, settings_row, monkeypatch):
    sent, audits = [], []
    ad.create_user(NewUser(ou_dn=FakeAd.OU, cn="a", sam="genex.a", upn="a@example.test", display_name="A One",
                           given_name="A", sn="One", password="Old-Passw0rd!"))
    guid = ad.find_by_sam("genex.a").guid
    for mod in (api, misc):
        monkeypatch.setattr(mod, "audit", lambda *a, **k: audits.append((a, k)))
    monkeypatch.setattr(api, "directory_for", lambda db, s: _Ctx(ad))
    monkeypatch.setattr(mailer, "enabled", lambda: True)
    monkeypatch.setattr(mailer, "send", lambda *a: sent.append(a))
    admin = make_user(db, "root", ["ad.user.edit", "ad.user.reset_password", "domain.manage", "settings.manage"])
    return SimpleNamespace(sent=sent, audits=audits, guid=guid, admin=admin)


class _Ctx:
    def __init__(self, d):
        self.d = d

    def __enter__(self):
        return self.d

    def __exit__(self, *exc):
        return False


def reset(db, env):
    return api.reset_password(env.guid, api.ResetPasswordIn(), REQ, None, db, env.admin)


def set_mail(ad, value):
    ad.users["genex.a"]["mail"] = value


def test_reset_returns_credentials_and_mails_the_account(db, ad, env):
    set_mail(ad, "a.one@example.test")
    out = reset(db, env)
    assert out["username"] == "genex.a" and out["password"] and out["mail"]["status"] == "sent"
    to, _, body = env.sent[0]
    assert to == "a.one@example.test" and out["password"] in body and "genex.a" in body
    assert out["password"] not in str(env.audits)


def test_reset_without_address_warns_and_sends_nothing(db, ad, env):
    set_mail(ad, "")
    out = reset(db, env)
    assert out["password"] and out["mail"]["status"] == "no_address" and env.sent == []


def test_reset_keeps_password_when_mail_fails(db, ad, env, monkeypatch):
    set_mail(ad, "a.one@example.test")

    def boom(*a):
        raise mailer.MailError("down")

    monkeypatch.setattr(mailer, "send", boom)
    out = reset(db, env)
    assert out["password"] and out["mail"] == {"to": "a.one@example.test", "status": "failed", "error": "down"}


def test_edit_rejects_bad_mail(db, ad, env):
    with pytest.raises(HTTPException) as e:
        api.update_user(env.guid, api.UpdateUserIn(mail="not-an-address"), REQ, None, db, env.admin)
    assert e.value.status_code == 422


def test_stored_smtp_password_is_not_reused_for_another_server(db, env, monkeypatch):
    monkeypatch.setattr(misc, "_mail_out", lambda: {})
    body = misc.MailSettingsIn(host="mail.a", username="u", password="p", sender="x@a.test")
    misc.put_mail_settings(body, REQ, db, env.admin)
    assert db.query(MailSettings).one().password_enc != "p"
    with pytest.raises(HTTPException) as e:
        misc.put_mail_settings(misc.MailSettingsIn(host="evil", username="u", sender="x@a.test"), REQ, db, env.admin)
    assert e.value.status_code == 422
