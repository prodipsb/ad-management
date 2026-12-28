import pytest

from app.services.ad.base import DirectoryError


@pytest.mark.parametrize("raw, expected", [
    ("Failed at step 'set password': LDAPUnwillingToPerformResult - 53 - unwillingToPerform - None - 0000052D: SvcErr: "
     "DSID-031A124C, problem 5003 (WILL_NOT_PERFORM), data 0  - modifyResponse - None. the account was removed again.",
     ["Could not set password.", "password rules", "No account was created", "0000052D"]),
    ("Cannot connect or bind to AD: LDAPInvalidCredentialsResult - 49 - invalidCredentials - None - 80090308: LdapErr: "
     "DSID-0C090530, comment: AcceptSecurityContext error, data 52e, v4563 - bindResponse - None",
     ["Wrong user name or password", "data 52e"]),
    ("Failed at step 'add to group CN=IPCC-Agents,OU=G,DC=x': LDAPInsufficientAccessRightsResult - 50 - 00002098: "
     "SecErr. ROLLBACK FAILED, remove the account manually.", ["add to group IPCC-Agents", "not allowed", "manually"]),
    ("AD search failed: LDAPSocketOpenError - socket connection error while opening", ["cannot be reached"]),
    ("Create failed: LDAPOtherResult - 80 - other - 0000ABCD: boom", ["rejected the request", "0000ABCD"]),
])
def test_raw_errors_become_readable(raw, expected):
    e = DirectoryError(raw)
    assert e.raw == raw
    for part in expected:
        assert part in str(e)
    assert "LDAP" not in str(e).replace("LDAPS", "")


def test_plain_messages_are_unchanged():
    assert str(DirectoryError("User not found.")) == "User not found."
