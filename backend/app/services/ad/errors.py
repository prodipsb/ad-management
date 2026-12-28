"""Turns raw Active Directory / LDAP errors into messages an operator can act on.

The raw text is never thrown away: DirectoryError keeps it in `.raw` and it is logged. A short AD code is kept in the
message so an administrator can look it up.
"""

import re

POLICY = ("The password does not meet the domain's password rules. Use a longer password mixing upper case, lower "
          "case, numbers and symbols, without the person's name or an old password. Or leave it empty to generate one.")
NOT_ALLOWED = ("Insufficient access: the AD account used by this app is not allowed to do this. Ask your AD "
               "administrator to grant it rights on this OU or group.")
EXISTS = "An object with this name already exists in Active Directory."
MISSING = "The user, group or OU was not found in Active Directory. Check the OU and group settings, then try again."
UNREACHABLE = ("The domain controller cannot be reached. Check the server address and port (AD settings) and that "
               "the network and firewall allow the connection.")
CERTIFICATE = ("The domain controller's certificate could not be verified. Use the server name that is on the "
               "certificate and install the correct CA file, or check with your AD administrator.")

# Sign-in failures: AD puts the reason in "data xxx".
_BIND = {
    "525": "The service account was not found. Enter it as user@domain or DOMAIN\\user.",
    "52e": "Wrong user name or password for the service account. Enter it as user@domain or DOMAIN\\user.",
    "530": "The service account is not allowed to sign in at this time.",
    "531": "The service account is not allowed to sign in from this server.",
    "532": "The service account's password has expired.",
    "533": "The service account is disabled.",
    "701": "The service account has expired.",
    "773": "The service account must change its password before it can be used.",
    "775": "The service account is locked out.",
}
# Windows error codes at the start of the server's message.
_WIN32 = {
    "00000005": NOT_ALLOWED,
    "00002098": NOT_ALLOWED,
    "0000052D": POLICY,
    "00000524": "This username is already used in Active Directory.",
    "00002071": EXISTS,
    "00000562": "This user is already a member of the group.",
    "0000208D": MISSING,
    "0000202B": "Active Directory pointed to another server. Check that the Base DN belongs to this domain.",
    "000021C8": "This user principal name (UPN) is already used by another account.",
}
# Fallbacks on the wording of the LDAP library or the Windows worker.
_TEXT = [
    (("certificate verify failed", "doesn't match", "certificate_verify"), CERTIFICATE),
    (("socket connection error", "socket open error", "invalid server address", "no active server", "timed out",
      "unable to contact", "serverpool", "socket receive", "socket sending"), UNREACHABLE),
    (("password does not meet", "password rejected"), POLICY),
    (("insufficientaccessrights", "insufficient access", "access is denied"), NOT_ALLOWED),
    (("entryalreadyexists",), EXISTS),
    (("nosuchobject",), MISSING),
    (("invaliddnsyntax", "invalid dn", "attribute type not present", "invalid attribute"),
     "Active Directory did not understand an OU path or field name. Check that OUs are written as full paths "
     "(OU=...,DC=...), including the Base DN, default OU and groups OU in AD settings."),
    (("strongerauthrequired", "confidentialityrequired"), "Active Directory requires an encrypted connection. "
                                                          "Turn on 'Use LDAPS' in AD settings."),
    (("unwillingtoperform",), "Active Directory refused this change. Passwords can only be set over LDAPS, and "
                              "domain policy may block the change."),
]
_LIBRARY = re.compile(r"LDAP\w*(Result|Error|Exception)")
_STEP = re.compile(r"^Failed at step '(?P<step>[^']+)': (?P<cause>.*)\. (?P<rolled>the account was removed again|"
                   r"ROLLBACK FAILED, remove the account manually)\.$", re.S)


def _reason(raw: str) -> tuple[str, str] | None:
    """(message, AD code) for a recognised error, else None."""
    bind = re.search(r"AcceptSecurityContext.*?\bdata ([0-9a-f]{3})\b", raw, re.S | re.I)
    if bind and bind.group(1).lower() in _BIND:
        return _BIND[bind.group(1).lower()], f"data {bind.group(1).lower()}"
    for code in re.findall(r"\b([0-9A-Fa-f]{8}):", raw):
        if code.upper() in _WIN32:
            return _WIN32[code.upper()], code.upper()
    low = raw.lower()
    for needles, message in _TEXT:
        if any(n in low for n in needles):
            return message, ""
    return None


def friendly(raw: str) -> str:
    step = _STEP.match(raw)
    if step:
        name = step["step"]
        if name.startswith("add to group "):
            name = "add to group " + name.removeprefix("add to group ").split(",")[0].removeprefix("CN=")
        after = ("No account was created (the partly created one was removed)." if step["rolled"].startswith("the")
                 else "IMPORTANT: a partly created account is left in AD. Remove it manually.")
        return f"Could not {name}. {friendly(step['cause'])} {after}"
    found = _reason(raw)
    if found:
        message, code = found
        return f"{message} (AD code {code})" if code else message
    if _LIBRARY.search(raw):
        code = re.search(r"\b[0-9A-Fa-f]{8}\b", raw)
        return ("Active Directory rejected the request. Ask your administrator to check the server log."
                + (f" (AD code {code.group(0)})" if code else ""))
    return raw  # already a plain message written by this app
