# AD Control Center worker configuration. Copy to config.psd1 and edit.
# Everything below is enforced BY THE WORKER, whatever the backend asks for.
@{
    # Public HTTPS address of the web app (the nginx front door, never the backend container port).
    ServerUrl            = 'https://admgr.example.com'

    # File holding the worker token shown once in Admin > AD workers. Readable by the service account only.
    TokenFile            = 'C:\ProgramData\AdWorker\token.txt'
    LogFile              = 'C:\ProgramData\AdWorker\worker.log'

    # Pin a domain controller (recommended: the same DC or site the backend reads from, avoids replication lag).
    Server               = 'dc01.corp.example.com'

    # Accounts may only be created in, and only managed below, these OUs.
    AllowedOuRoots       = @('OU=Agents,DC=corp,DC=example,DC=com')
    # Group membership may only be changed for groups below these containers.
    AllowedGroupRoots    = @('OU=Groups,DC=corp,DC=example,DC=com')

    # Accounts are created with New-ADObject -Type <class>. Keep inetOrgPerson to match the existing environment.
    AllowedObjectClasses = @('inetOrgPerson')

    # sAMAccountName rules (the AD limit is 20 characters).
    RequiredSamPrefix    = @('genex.', 'ent.genex.')  # ent. is for the Enterprise skill
    MaxSamLength         = 20

    # Extra groups that must never be changed (the built-in administrative groups are always protected).
    PrivilegedGroups     = @()

    # Windows security events (lockouts, failed logons, account and group changes) for the Alerts page.
    # Off by default. Also needs "Collect Windows security events" switched on for the domain in the web app.
    # The service account must be able to read the Security log: add it to 'Event Log Readers' on each DC listed.
    CollectEvents        = $false
    EventSources         = @()          # DCs to read, e.g. @('dc01.corp.example.com','dc02.corp.example.com'); empty = this machine
    EventPollSec         = 60
    EventBatchSize       = 200

    PollTimeoutSec       = 35
    HeartbeatSec         = 60

    # Lab only. Never true in production.
    AllowInsecureHttp    = $false
}
