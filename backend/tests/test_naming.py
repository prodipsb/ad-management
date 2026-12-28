"""Naming rules must give the same answers as users_suggest_script_Version-02.ps1."""

import pytest

from app.services.ad.base import AdUser, DirectoryError, dn_in_scope, parent_dn
from app.services.ad.naming import NameResolver, NamingRules, base_username, row_state


class FakeDirectory:
    def __init__(self, displays=(), sams=(), fail=False):
        self.displays = list(displays)
        self.sams = list(sams)
        self.fail = fail
        self.queries = 0

    def users_with_display_prefix(self, prefix):
        self.queries += 1
        if self.fail:
            raise DirectoryError("down")
        return [AdUser(guid="", sam="", display_name=d, dn="") for d in self.displays
                if d.lower().startswith(prefix.lower())]

    def sams_with_prefix(self, prefix):
        self.queries += 1
        if self.fail:
            raise DirectoryError("down")
        return [s for s in self.sams if s.lower().startswith(prefix.lower())]


def resolver(displays=(), sams=(), **rules):
    return NameResolver(FakeDirectory(displays, sams), NamingRules(**rules))


@pytest.mark.parametrize("first,last,expected", [
    ("Papri", "Mondal", "paprimondal"),          # 11 chars: first+last
    ("Shohan", "Hossain", "shossain"),            # 13 > 12: initial + last
    ("Md. Arif", "Hossian", "mhossian"),          # dots and spaces removed first
    ("A", "Verylonglastnamehere", "averylonglas"),  # still too long: truncate to 12
    ("José", "Núñez", "josnez"),                  # non-ASCII letters dropped, as in the script
])
def test_base_username(first, last, expected):
    assert base_username(first, last, 12) == expected


def test_sample_file_rows():
    r = resolver(displays=["Papri Mondal"], sams=["genex.shossain"])
    row1, _ = r.check("Papri", "Mondal", "Papri Mondal")
    assert (row1["SuggestedDisplayName"], row1["SuggestedLogin"], row1["Status"],
            row1["DisplayNameExists"], row1["LogOnExists"]) == (
        "Papri Mondal1", "genex.paprimondal", "Available", "Yes", "No")

    row2, _ = r.check("Udoy", "Datta", "Udoy Datta")
    assert (row2["SuggestedDisplayName"], row2["RequestedLogin"], row2["Status"]) == (
        "Udoy Datta", "genex.udoydatta", "Available")

    row3, _ = r.check("Shohan", "Hossain", "Shohan Hossain")
    assert (row3["SuggestedDisplayName"], row3["RequestedLogin"], row3["SuggestedLogin"], row3["Status"],
            row3["DisplayNameExists"], row3["LogOnExists"]) == (
        "Shohan Hossain", "genex.shossain", "genex.shossain1", "Suggested", "No", "Yes")


def test_first_free_number_fills_gaps():
    r = resolver(displays=["Md. Arif Hossian", "Md. Arif Hossian1", "Md. Arif Hossian3"])
    assert r.unique_display("Md. Arif Hossian") == "Md. Arif Hossian2"


def test_unrelated_longer_name_does_not_count():
    r = resolver(displays=["Md. Arif Hossian Khan"])
    assert r.unique_display("Md. Arif Hossian") == "Md. Arif Hossian"


def test_case_insensitive():
    r = resolver(displays=["papri mondal"], sams=["GENEX.PAPRIMONDAL"])
    res, _ = r.check("Papri", "Mondal", "Papri Mondal")
    assert res["SuggestedDisplayName"] == "Papri Mondal1"
    assert res["SuggestedLogin"] == "genex.paprimondal1"


def test_batch_reservation():
    r = resolver(displays=["Papri Mondal"])
    a, _ = r.check("Papri", "Mondal", "Papri Mondal")
    b, _ = r.check("Papri", "Mondal", "Papri Mondal")
    assert (a["SuggestedDisplayName"], b["SuggestedDisplayName"]) == ("Papri Mondal1", "Papri Mondal2")
    assert (a["SuggestedLogin"], b["SuggestedLogin"]) == ("genex.paprimondal", "genex.paprimondal1")
    assert b["LogOnExists"] == "Yes"  # taken earlier in the same file counts, as in the script


def test_login_suffix_keeps_twelve_chars():
    base = "averylonglas"  # 12
    r = resolver(sams=["genex.averylonglas"] + [f"genex.averylongla{i}" for i in range(1, 10)])
    assert r.unique_login(base) == "genex.averylongl10"
    assert len(r.unique_login(base)) - len("genex.") == 12


def test_space_separator_setting():
    r = resolver(displays=["Md. Arif Hossian"], separator=" ")
    assert r.unique_display("Md. Arif Hossian") == "Md. Arif Hossian 1"


def test_invalid_inputs():
    r = resolver()
    assert r.check("", "Mondal", "X")[0]["Status"] == "Invalid Input"
    res, msgs = r.check("পাপড়ি", "মণ্ডল", "পাপড়ি মণ্ডল")
    assert res["Status"] == "Invalid Input" and "username" in msgs[0].lower()


def test_min_length_enforced_only_when_enabled():
    assert resolver().check("Al", "Ali", "Al Ali")[0]["Status"] == "Available"
    assert resolver(enforce_min_len=True).check("Al", "Ali", "Al Ali")[0]["Status"] == "Invalid Input"


def test_directory_error_fails_closed():
    r = NameResolver(FakeDirectory(fail=True), NamingRules())
    with pytest.raises(DirectoryError):
        r.check("Papri", "Mondal", "Papri Mondal")


def test_one_query_per_name_not_per_candidate():
    d = FakeDirectory(displays=["Papri Mondal"] + [f"Papri Mondal{i}" for i in range(1, 50)])
    r = NameResolver(d, NamingRules())
    res, _ = r.check("Papri", "Mondal", "Papri Mondal")
    assert res["SuggestedDisplayName"] == "Papri Mondal50"
    assert d.queries == 2  # one display search + one login search


def test_row_state():
    assert row_state({"Status": "Available", "DisplayName": "A", "SuggestedDisplayName": "A"}) == "ok"
    assert row_state({"Status": "Available", "DisplayName": "A", "SuggestedDisplayName": "A1"}) == "warn"
    assert row_state({"Status": "Suggested", "DisplayName": "A", "SuggestedDisplayName": "A"}) == "warn"
    assert row_state({"Status": "Invalid Input"}) == "error"


def test_scope_and_parent_dn():
    ou = "OU=Dhaka,OU=Users,DC=x,DC=com"
    assert dn_in_scope("CN=A,OU=Dhaka,OU=Users,DC=x,DC=com", [ou])
    assert not dn_in_scope("CN=A,OU=NotDhaka,OU=Users,DC=x,DC=com", ["OU=Dhaka,OU=Users,DC=x,DC=com".replace("OU=Dhaka,", "Dhaka,")])
    assert dn_in_scope("anything", None)
    assert not dn_in_scope("CN=A,DC=x", [])
    assert parent_dn(r"CN=Hossain\, Md,OU=IT,DC=x") == "OU=IT,DC=x"
