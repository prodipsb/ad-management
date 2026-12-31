from app.models import ImportJob, ImportRow
from app.services import imports as svc
from app.services.ad.naming import NameResolver, NamingRules
from tests.conftest import DOM, make_user

HEADER = "FirstName,LastName,DisplayName,EMP ID,Employee Cell,Skill,Site\n"


class Fake:
    """A directory that only knows the given display names and usernames."""

    def __init__(self, displays=(), sams=()):
        self.displays, self.sams = list(displays), list(sams)

    def users_with_display_prefix(self, name):
        return [type("U", (), {"display_name": d})() for d in self.displays if d.lower().startswith(name.lower())]

    def sams_with_prefix(self, prefix):
        return [s for s in self.sams if s.lower().startswith(prefix.lower())]


def test_sample_headers_are_read():
    rows = svc.parse_upload((HEADER + "A,Roy,A Roy,42,8801790095785,Enterprise,CTG\n").encode(), "a.csv")
    assert rows[0]["EmployeeID"] == "42" and rows[0]["Mobile"] == "8801790095785"
    assert rows[0]["Skill"] == "Enterprise" and rows[0]["Site"] == "CTG"


def test_display_name_takes_the_username_number():
    r = NameResolver(Fake(sams=["genex.aroy"]), NamingRules())
    res, _ = r.check("A", "Roy", "A Roy", paired=True)
    assert (res["SuggestedDisplayName"], res["SuggestedLogin"]) == ("A Roy1", "genex.aroy1")


def test_number_must_be_free_for_both():
    r = NameResolver(Fake(displays=["A Roy", "A Roy1"], sams=["genex.aroy2"]), NamingRules())
    res, _ = r.check("A", "Roy", "A Roy", paired=True)
    assert (res["SuggestedDisplayName"], res["SuggestedLogin"]) == ("A Roy3", "genex.aroy3")


def test_enterprise_username_stays_within_the_ad_limit():
    ent = NameResolver(Fake(), NamingRules()).with_extra_prefix("ent.")
    res, _ = ent.check("Christopher", "Montgomery", "Christopher Montgomery", paired=True)
    assert res["SuggestedLogin"] == "ent.genex.cmontgomer"
    assert len(res["SuggestedLogin"]) == 20
    again, _ = ent.check("Christopher", "Montgomery", "Christopher Montgomery", paired=True)
    assert again["SuggestedLogin"] == "ent.genex.cmontgome1" and again["SuggestedDisplayName"].endswith("1")


def test_job_applies_skill_rules(db, ad, settings_row, monkeypatch):
    admin = make_user(db, "adm", ["ad.import.create", "ad.user.create_direct"])
    settings_row.default_ou = ad.OU
    raws = svc.parse_upload((HEADER + "Alice,Roy,Alice Roy,1,8801790095785,enterprise,dhk\n"
                             "Bina,Roy,Bina Roy,x1,01790095785,Sales,SYL\n").encode(), "a.csv")
    job = ImportJob(domain_id=DOM, mode="create", uploaded_by=admin.id, uploaded_by_name="adm", file_name="a.csv",
                    file_hash="x", status="queued", total=len(raws))
    db.add(job)
    db.flush()
    rows = [ImportRow(job_id=job.id, row_no=i, raw=raw) for i, raw in enumerate(raws, start=1)]
    db.add_all(rows)
    db.commit()
    ad.close = lambda: None
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(svc, "SessionLocal", lambda: db)
    monkeypatch.setattr(svc, "open_directory", lambda s: ad)

    svc.validate_job(job.id)
    good, bad = rows
    assert good.state == "ok", good.messages
    assert good.result["SuggestedLogin"] == "ent.genex.aliceroy"
    assert bad.state == "error" and len(bad.messages) == 4

    inp = svc._input_from_raw(good.raw, "Alice Roy", "ent.genex.aliceroy", {})
    assert (inp.department, inp.office, inp.employee_id) == ("Enterprise", "DHK", "1")
    cols, data = svc.result_table(job, rows)
    assert data[0][cols.index("EMP ID")] == "1" and data[0][cols.index("Skill")] == "enterprise"

    cols, data = svc.excel_table(rows)
    assert cols == ["Display Name", "Suggested Display Name", "Requested Username", "Suggested Username", "Status",
                    "Display Name Exists", "Username Exists", "Skill", "Site"]
    assert data[0] == ["Alice Roy", "Alice Roy", "ent.genex.aliceroy", "ent.genex.aliceroy", "Available",
                       "No", "No", "enterprise", "dhk"]
