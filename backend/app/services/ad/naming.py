"""DisplayName and logon-name suggestion.

Reproduces users_suggest_script_Version-02.ps1 exactly (same suggestions, same Status values),
with three differences:
  * AD lookups use one prefix search per name instead of one query per candidate.
  * A directory error is raised (fail closed) instead of being treated as "does not exist".
  * A name that yields an empty username is reported as Invalid Input instead of producing "genex.".
"""

import copy
import re
from dataclasses import dataclass, replace

from app.services.ad.base import AdUser, Directory

_NON_ALNUM = re.compile(r"[^a-zA-Z0-9]")
SAM_MAX_LEN = 20  # AD limit for sAMAccountName, prefix included
ENTERPRISE_PREFIX = "ent."  # goes before the domain's login prefix for the Enterprise skill

STATUS_AVAILABLE = "Available"
STATUS_SUGGESTED = "Suggested"
STATUS_INVALID = "Invalid Input"
STATUS_NO_DISPLAY = "No Available Display Name"
STATUS_NO_LOGON = "No Available LogOn"

RESULT_COLUMNS = [
    "FirstName",
    "LastName",
    "DisplayName",
    "SuggestedDisplayName",
    "RequestedLogin",
    "SuggestedLogin",
    "Status",
    "DisplayNameExists",
    "LogOnExists",
]


@dataclass
class NamingRules:
    login_prefix: str = "genex."
    max_len: int = 12
    min_len: int = 8
    enforce_min_len: bool = False
    separator: str = ""
    display_max_suffix: int = 9999
    login_max_suffix: int = 999

    @classmethod
    def from_settings(cls, s) -> "NamingRules":
        return cls(
            login_prefix=s.login_prefix,
            max_len=s.username_max_len,
            min_len=s.username_min_len,
            enforce_min_len=s.enforce_min_len,
            separator=s.display_separator,
            display_max_suffix=s.display_max_suffix,
            login_max_suffix=s.login_max_suffix,
        )


def clean(value: str) -> str:
    return _NON_ALNUM.sub("", value or "").lower()


def base_username(first: str, last: str, max_len: int) -> str:
    """FirstName+LastName; if too long FirstInitial+LastName; if still too long truncate."""
    f, l = clean(first), clean(last)
    username = f + l
    if len(username) > max_len and f:
        username = f[0] + l
    if len(username) > max_len:
        username = username[:max_len]
    return username


class NameResolver:
    """Suggests unique names. One instance per batch: values it suggests are reserved for later rows."""

    def __init__(self, directory: Directory, rules: NamingRules):
        self.d = directory
        self.r = rules
        self.reserved_display: set[str] = set()
        self.reserved_login: set[str] = set()
        self._display_cache: dict[str, list[AdUser]] = {}
        self._login_cache: dict[str, set[str]] = {}

    def with_extra_prefix(self, extra: str) -> "NameResolver":
        """The same resolver with a longer username prefix. Reserved names and caches stay shared."""
        prefix = extra + self.r.login_prefix
        other = copy.copy(self)  # shallow on purpose
        other.r = replace(self.r, login_prefix=prefix, max_len=max(1, min(self.r.max_len, SAM_MAX_LEN - len(prefix))))
        return other

    # ---------- AD lookups (cached per prefix) ----------
    def ad_display_matches(self, name: str) -> list[AdUser]:
        key = name.lower()
        if key not in self._display_cache:
            self._display_cache[key] = self.d.users_with_display_prefix(name)
        return self._display_cache[key]

    def _ad_displays(self, name: str) -> set[str]:
        return {u.display_name.lower() for u in self.ad_display_matches(name)}

    def _ad_logins(self, base: str) -> set[str]:
        # Every candidate starts with prefix + base[:max_len - digits(max_suffix)]
        stem_len = max(1, self.r.max_len - len(str(self.r.login_max_suffix)))
        key = (self.r.login_prefix + base[:stem_len]).lower()
        if key not in self._login_cache:
            self._login_cache[key] = {s.lower() for s in self.d.sams_with_prefix(key)}
        return self._login_cache[key]

    def invalidate(self) -> None:
        self._display_cache.clear()
        self._login_cache.clear()

    # ---------- DisplayName ----------
    def display_exists_in_ad(self, name: str) -> bool:
        return name.lower() in self._ad_displays(name)

    def unique_display(self, name: str) -> str | None:
        taken = self._ad_displays(name)

        def free(candidate: str) -> bool:
            c = candidate.lower()
            return c not in taken and c not in self.reserved_display

        if free(name):
            return name
        for i in range(1, self.r.display_max_suffix + 1):
            candidate = f"{name}{self.r.separator}{i}"
            if free(candidate):
                return candidate
        return None

    # ---------- Logon name ----------
    def login_exists_in_ad(self, login: str, base: str) -> bool:
        return login.lower() in self._ad_logins(base)

    def unique_login(self, base: str) -> str | None:
        taken = self._ad_logins(base)

        def free(candidate: str) -> bool:
            c = candidate.lower()
            return c not in taken and c not in self.reserved_login

        candidate = self.r.login_prefix + base
        if free(candidate):
            return candidate
        for i in range(1, self.r.login_max_suffix + 1):
            suffix = str(i)
            available = max(1, self.r.max_len - len(suffix))
            candidate = self.r.login_prefix + base[:available] + suffix
            if free(candidate):
                return candidate
        return None

    # ---------- DisplayName and logon name with the same number ----------
    def unique_pair(self, display: str, base: str) -> tuple[str, str] | None:
        """First number (none, 1, 2, ...) that is free for both the display name and the logon name."""
        taken_display, taken_login = self._ad_displays(display), self._ad_logins(base)
        for i in range(min(self.r.display_max_suffix, self.r.login_max_suffix) + 1):
            suffix = str(i) if i else ""
            name = f"{display}{self.r.separator}{suffix}" if i else display
            login = self.r.login_prefix + base[: max(1, self.r.max_len - len(suffix))] + suffix
            if (name.lower() not in taken_display and name.lower() not in self.reserved_display
                    and login.lower() not in taken_login and login.lower() not in self.reserved_login):
                return name, login
        return None

    # ---------- One row, same output as the script unless paired ----------
    def check(self, first: str, last: str, display: str, reserve: bool = True,
              paired: bool = False) -> tuple[dict, list[str]]:
        first, last, display = (first or "").strip(), (last or "").strip(), (display or "").strip()
        res = {
            "FirstName": first,
            "LastName": last,
            "DisplayName": display,
            "SuggestedDisplayName": "",
            "RequestedLogin": "",
            "SuggestedLogin": "",
            "Status": STATUS_INVALID,
            "DisplayNameExists": "N/A",
            "LogOnExists": "N/A",
        }
        if not first or not last or not display:
            return res, ["FirstName, LastName or DisplayName is empty."]

        base = base_username(first, last, self.r.max_len)
        if not base:
            return res, ["Cannot build a username: the name has no letters A-Z or digits."]
        if self.r.enforce_min_len and len(base) < self.r.min_len:
            return res, [f"Username '{base}' is shorter than {self.r.min_len} characters."]

        display_exists = self.display_exists_in_ad(display)
        res["DisplayNameExists"] = "Yes" if display_exists else "No"
        pair = self.unique_pair(display, base) if paired else None
        if paired:
            suggested_display = pair[0] if pair else display
        else:
            suggested_display = self.unique_display(display)
        if suggested_display is None:
            res["Status"] = STATUS_NO_DISPLAY
            return res, ["No free display name up to the maximum suffix."]
        res["SuggestedDisplayName"] = suggested_display
        messages: list[str] = []
        if suggested_display != display:
            why = "Display name already exists" if display_exists else "Numbered to match the username"
            messages.append(f"{why}; suggested '{suggested_display}'.")

        requested = self.r.login_prefix + base
        res["RequestedLogin"] = requested
        requested_taken = self.login_exists_in_ad(requested, base) or requested.lower() in self.reserved_login
        res["LogOnExists"] = "Yes" if requested_taken else "No"

        if paired:
            suggested_login = pair[1] if pair else None
        else:
            suggested_login = self.unique_login(base)
        if suggested_login is None:
            res["Status"] = STATUS_NO_LOGON
            return res, messages + ["No free username up to the maximum suffix."]

        if reserve:
            self.reserved_display.add(suggested_display.lower())
            self.reserved_login.add(suggested_login.lower())

        res["SuggestedLogin"] = suggested_login
        if suggested_login == requested:
            res["Status"] = STATUS_AVAILABLE
        else:
            res["Status"] = STATUS_SUGGESTED
            why = "Username already exists" if requested_taken else "Numbered to match the display name"
            messages.append(f"{why}; suggested '{suggested_login}'.")
        return res, messages


def row_state(result: dict) -> str:
    status = result.get("Status")
    if status not in (STATUS_AVAILABLE, STATUS_SUGGESTED):
        return "error"
    if status == STATUS_SUGGESTED or result.get("SuggestedDisplayName") != result.get("DisplayName"):
        return "warn"
    return "ok"
