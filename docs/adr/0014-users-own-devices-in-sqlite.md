# Users Own Devices, in a SQLite Registry

> **Status: accepted.** Decided 2026-12-15. The code is written. Deployment and the migration from `devices.json` are pending (see `companion/README.md`). Extends ADR 0013, which filed Captures under a Device with no owner. Supersedes ADR 0012.

Categories, sign-in and Google Tasks all need to know who owns a Transcript. The Companion therefore records a **User** for each **Device**, in `COMPANION_DATA/companion.sqlite3`. The Operator registers both with one command, and the only personal detail collected is an email address.

## Decisions

- **One Device per User, for life.** A Device never moves to another User. Lending it changes only the Wearer, so the User still owns the Captures. A unique index on the owner enforces this, and can be dropped later without rebuilding the table. One transaction creates both rows.
- **The Device ID still scopes Sync and names the directory.** Capture names are unique for one Device only. Records refer to the User ID, so an email change does not affect ownership.
- **Replacement hardware keeps the Device ID.** `rotate-token` covers a lost token, a leaked token and a replaced recorder. The User keeps their history, and the existing `409` rename handles Capture names that a fresh SD card reuses.
- **A registry fault returns `503`, never `401`.** The firmware treats `401` as permanent until reflash, and `503` as a reason to try again on the next Sync.
- **Only registration creates the database.** The app opens it with `mode=rw` and refuses to start without a registered Device. Otherwise a wrong path would create an empty registry that rejects every Device.
- **The Keyword handoff is removed.** It wrote to a folder on the Operator's Mac, so it never worked on the hosted Companion. Its replacement is in `docs/gtasks_plan.md`.

## Considered Options

- **A directory for each User**: existing files must move, and the Device directories already isolate Users. Rejected.
- **An allowlist that keeps the Keyword handoff for the Operator's Device**: preserves a route that does not work on the server. Rejected.
- **Verify the email at registration**: needs an email service, and the address has no use before browser sign-in. Deferred.
- **Several Devices for each User**: no current need. Outside v1.

## Consequences

- Registration, token rotation and email changes take effect without a restart.
- A mistyped email would later send sign-in codes to a stranger. Confirm every address with its User before sign-in goes live.
- The database holds email addresses and token hashes beside the Transcripts. The data directory must be readable only by the service account, and registry commands must run as that account.
- Losing the database stops every Device from syncing until its User is registered again. Back it up with the Transcripts.
