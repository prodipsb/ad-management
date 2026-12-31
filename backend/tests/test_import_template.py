import io

from openpyxl import load_workbook

from app.services import imports as svc


def _sheet(mode):
    return load_workbook(io.BytesIO(svc.template_file(mode, "xlsx")[0])).active


def test_templates_hold_only_column_names():
    for mode, first_cols in (("check", ["FirstName", "LastName", "DisplayName"]),
                             ("create", ["FirstName", "LastName", "DisplayName"]),
                             ("request", ["FirstName", "LastName", "Team"])):
        ws = _sheet(mode)
        assert ws.max_row == 1
        assert [c.value for c in ws[1]][:3] == first_cols


def test_filled_request_template_is_accepted_by_the_parser():
    content = svc.template_file("request", "xlsx")[0]
    wb = load_workbook(io.BytesIO(content))
    cols = [c.value for c in wb.active[1]]
    wb.active.append([{"FirstName": "Test", "LastName": "User"}.get(c, "") for c in cols])
    buf = io.BytesIO()
    wb.save(buf)
    rows = svc.parse_upload(buf.getvalue(), "x.xlsx", svc.WORKFLOW_REQUIRED, svc.WORKFLOW_COLUMNS)
    assert rows[0]["FirstName"] == "Test" and "Supervisor" in rows[0]


def test_create_template_columns():
    assert [c.value for c in _sheet("create")[1]] == ["FirstName", "LastName", "DisplayName", "EMP ID", "Employee Cell",
                                                  "Skill", "Site", "OU", "Groups", "Supervisor"]


def test_bulk_create_assigns_the_supervisor(db, ad, settings_row, monkeypatch):
    from app.models import ImportJob, ImportRow
    from app.services import supervision
    from tests.conftest import DOM, make_user

    sup = make_user(db, "sup1", ["password.reset.assigned"])
    admin = make_user(db, "adm", ["ad.import.create", "ad.user.create_direct"])
    settings_row.default_ou = ad.OU
    job = ImportJob(domain_id=DOM, mode="create", uploaded_by=admin.id, uploaded_by_name="adm", file_name="a.xlsx",
                    file_hash="x", status="queued", total=2)
    db.add(job)
    db.flush()
    rows = [ImportRow(job_id=job.id, row_no=i, raw={"FirstName": n, "LastName": "Roy", "DisplayName": f"{n} Roy",
                                                    "Supervisor": s})
            for i, (n, s) in enumerate([("Alice", "sup1"), ("Bina", "nobody")], start=1)]
    db.add_all(rows)
    db.commit()
    ad.close = lambda: None
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(svc, "SessionLocal", lambda: db)
    monkeypatch.setattr(svc, "open_directory", lambda s: ad)
    monkeypatch.setattr(svc, "get_redis", lambda: type("R", (), {"setex": lambda *a: None})())

    svc.validate_job(job.id)
    assert rows[0].state != "error" and rows[1].state == "error"
    assert any("not a supervisor" in m for m in rows[1].messages)
    svc.execute_job(job.id)
    assert job.status == "done" and job.created_count == 1
    assert [a.employee_sam for a in supervision.employees_of(db, sup.id, DOM)] == [rows[0].result["SuggestedLogin"]]


def test_short_ou_name_is_resolved_or_explained(db, ad, settings_row):
    from app.services.provisioning import ProvisionInput, plan_user

    def plan(ou):
        inp = ProvisionInput(first_name="A", last_name="B", display_name="A B", sam="genex.ab", ou_dn=ou,
                             password="x" * 16)
        return plan_user(ad, settings_row, inp, None, check_names=False)

    ad.list_ous = lambda: [{"name": "Agents", "dn": ad.OU}]
    user, errors, _ = plan("agents")
    assert not errors and user.ou_dn == ad.OU
    assert "no OU called 'Nope'" in plan("Nope")[1][0]
    ad.list_ous = lambda: [{"name": "Agents", "dn": ad.OU}, {"name": "Agents", "dn": "OU=Agents,DC=other"}]
    assert "Several OUs" in plan("Agents")[1][0]


def test_email_and_upn_follow_the_domain_settings(db, ad, settings_row):
    from app.services.provisioning import ProvisionInput, plan_user

    settings_row.upn_suffix, settings_row.mail_domain = "corp.test", "mail.test"

    def plan(email=""):
        inp = ProvisionInput(first_name="A", last_name="B", display_name="A B", sam="genex.ab", ou_dn=ad.OU,
                             email=email, password="x" * 16)
        return plan_user(ad, settings_row, inp, None, check_names=False)[0]

    assert (plan().upn, plan().mail) == ("genex.ab@corp.test", "genex.ab@mail.test")
    assert plan("own@x.test").mail == "own@x.test"
