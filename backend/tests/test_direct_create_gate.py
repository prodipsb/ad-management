"""Direct creation must respect the same validation gate as the approval workflow."""

from app.models import ImportJob, ImportRow
from app.services import imports as svc
from tests.conftest import DOM, make_user
from tests.test_api_rbac import as_user, client  # noqa: F401  (client is a fixture)


def _job(db, user, status):
    job = ImportJob(domain_id=DOM, mode="create", uploaded_by=user.id, uploaded_by_name=user.username,
                    file_name="a.csv", file_hash="x", status=status, total=1)
    db.add(job)
    db.flush()
    db.add(ImportRow(job_id=job.id, row_no=1, state="ok", raw={"FirstName": "A", "LastName": "Roy"},
                     result={"SuggestedDisplayName": "A Roy", "SuggestedLogin": "genex.aroy"}))
    db.commit()
    return job


def test_bulk_job_creates_nothing_when_not_validated(db, ad, settings_row, monkeypatch):
    admin = make_user(db, "adm", ["ad.import.create", "ad.user.create_direct"])
    settings_row.inetorg_validated = False
    job = _job(db, admin, "queued")
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(svc, "SessionLocal", lambda: db)
    monkeypatch.setattr(svc, "open_directory", lambda s: ad)
    before = len(ad.users)

    svc.execute_job(job.id)
    assert job.status == "failed" and "validation" in job.message
    assert len(ad.users) == before


def test_api_refuses_both_direct_paths(client,  # noqa: F811
                                       db, ad, settings_row):
    admin = make_user(db, "adm", ["ad.import.create", "ad.user.create", "ad.user.create_direct"])
    settings_row.inetorg_validated = False
    job = _job(db, admin, "validated")
    as_user(admin)

    bulk = client.post(f"/api/v1/imports/{job.id}/execute", )
    single = client.post("/api/v1/ad/users",
                         json={"first_name": "A", "last_name": "Roy", "display_name": "A Roy"})
    for res in (bulk, single):
        assert res.status_code == 409, res.text
        assert "validation" in res.json()["detail"]
