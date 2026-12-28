"""Directory whose writes are executed by a Windows PowerShell worker.

Reads go straight to LDAP (read-only account). Every write becomes a job the worker claims, runs with the
ActiveDirectory module (New-ADObject -Type inetOrgPerson for accounts) and reports back on.
"""

import time
from collections.abc import Callable

from app.db import SessionLocal
from app.models import AdJob
from app.services import worker_queue as q
from app.services.ad.base import AdUser, Directory, DirectoryError, NewUser, check_group_name

DEFAULT_TIMEOUT = 90.0
POLL = 0.5


class WorkerDirectory:
    def __init__(self, domain_id: int, reader: Directory, *, timeout: float = DEFAULT_TIMEOUT,
                 session_factory: Callable = SessionLocal, wait: Callable[[float], None] = time.sleep):
        self.domain_id = domain_id
        self._reader = reader
        self._timeout = timeout
        self._sf = session_factory
        self._wait = wait
        self._created: dict[str, tuple[NewUser, dict]] = {}  # sam -> what the worker reported (replication lag)

    def __getattr__(self, name):  # every read method
        return getattr(self._reader, name)

    def close(self) -> None:
        self._reader.close()

    # ---- job plumbing
    def _run(self, op: str, payload: dict, secret: str | None = None) -> dict:
        with self._sf() as db:
            if not q.worker_online(db, self.domain_id):
                raise DirectoryError("No AD worker is online for this domain, so the change was not attempted.")
            job_id = q.enqueue(db, self.domain_id, op, payload, secret)
        waited = 0.0
        while True:
            with self._sf() as db:
                job = db.get(AdJob, job_id)
                db.refresh(job)
                if job.status == "done":
                    return job.result or {}
                if job.status == "failed":
                    raise DirectoryError(job.error or "The AD worker reported a failure.")
                if job.status == "expired":
                    raise DirectoryError(job.error or "The job expired.")
            if waited >= self._timeout:
                with self._sf() as db:
                    if q.expire_if_unclaimed(db, job_id):
                        raise DirectoryError("The AD worker did not pick the job up in time; nothing was changed.")
                raise DirectoryError("The AD worker started the job but did not report back in time. The outcome is "
                                     "unknown: check the directory before retrying.")
            self._wait(POLL)
            waited += POLL

    # ---- writes
    def create_user(self, u: NewUser) -> str:
        fields = {k: v for k, v in vars(u).items() if k != "password"}
        res = self._run("create_user", fields, secret=u.password)
        if not res.get("dn"):
            raise DirectoryError("The AD worker did not return the new account's DN.")
        self._created[u.sam.lower()] = (u, res)
        return res["dn"]

    def update_user(self, guid: str, changes: dict[str, str]) -> None:
        # The PowerShell worker has no such operation yet; never fall through to the LDAP reader for a write.
        raise DirectoryError("Editing users is not supported for domains that write through an AD worker.")

    def set_enabled(self, guid: str, enabled: bool) -> None:
        self._run("set_enabled", {"guid": guid, "enabled": bool(enabled)})

    def unlock(self, guid: str) -> None:
        self._run("unlock", {"guid": guid})

    def reset_password(self, guid: str, password: str, must_change: bool) -> None:
        self._run("reset_password", {"guid": guid, "must_change": bool(must_change)}, secret=password)

    def add_to_group(self, guid: str, group_dn: str) -> None:
        self._run("add_to_group", {"guid": guid, "group_dn": group_dn})

    def remove_from_group(self, guid: str, group_dn: str) -> None:
        self._run("remove_from_group", {"guid": guid, "group_dn": group_dn})

    def create_group(self, name: str, description: str = "", scope: str = "global", category: str = "security") -> str:
        name = check_group_name(name)
        ou = getattr(self._reader, "groups_base", "")
        if not ou or ou.lower() == getattr(self._reader, "base_dn", "").lower():
            raise DirectoryError("Set a groups OU for this domain (Admin > Domains) before creating groups.")
        res = self._run("create_group", {"name": name, "ou_dn": ou, "description": description or "",
                                         "scope": scope, "category": category})
        if not res.get("dn"):
            raise DirectoryError("The AD worker did not return the new group's DN.")
        return res["dn"]

    def update_group(self, group_dn: str, name: str | None = None, description: str | None = None) -> str:
        payload: dict = {"group_dn": group_dn}
        if name is not None:
            payload["name"] = check_group_name(name)
        if description is not None:
            payload["description"] = description
        return self._run("update_group", payload).get("dn") or group_dn

    def delete_group(self, group_dn: str, force: bool = False) -> None:
        self._run("delete_group", {"group_dn": group_dn, "force": bool(force)})

    # ---- reads that may lag behind a write the worker just made on another DC
    def find_by_sam(self, sam: str) -> AdUser | None:
        found = self._reader.find_by_sam(sam)
        hit = self._created.get(sam.lower())
        if found or not hit:
            return found
        u, res = hit
        return AdUser(guid=res.get("guid", ""), sam=u.sam, display_name=u.display_name, dn=res["dn"], upn=u.upn,
                      enabled=True)

    def inspect_user(self, sam: str) -> dict | None:
        found = self._reader.inspect_user(sam)
        hit = self._created.get(sam.lower())
        if found or not hit:
            return found
        return (hit[1] or {}).get("inspection")
