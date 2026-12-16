# The Mac Pulls Transcripts and Handles Keywords

> **Status: accepted.** Decided 2026-12-16. Not built yet. Uses the inbox format from ADR 0012 again, with a new program that writes it.

The hosted Companion cannot write to the inboxes on the Operator's Mac, so Keywords stopped working when it moved to the server. A script on the Mac will download new Transcripts from `GET /transcripts`, find the Keyword, and write to the `gtasks-sync` or `keep-sync` inbox. The server does not know about Keywords or the services behind them. The build plan is in `docs/gtasks_simplified_plan.md`.

Only the Operator sends memos to other apps. Friends read theirs on a web page and use the phone's share menu.

## Decisions

- **The script remembers by file.** It keeps a copy of each Transcript that it has handled, and a missing file means new work. This is how the Device already tracks its downloads, and it also gives the Operator a backup.
- **It uses the Operator's Device token.** The token is already on that Mac for flashing, and the server needs no change.
- **It parses with the Companion's `keywords.py`.** There is one set of Keyword rules, and it runs only on the Mac.

## Considered Options

- **A delivery queue on the server, with per-User Keywords, routes, Connections and a Mac agent** (`docs/gtasks_plan.md`): four tables, a settings command and an agent API, for one person who sends memos anywhere. Rejected.
- **Google Tasks directly from the server**: tasks arrive while the Mac is asleep, but the server needs Google credentials, and Keep still needs the Mac. Deferred until late tasks cause a problem.
- **The server finds the Keyword, and the Mac only delivers**: splits the Keyword rules between two places with no present benefit. Deferred until friends need Keywords.
- **A separate read-only token**: limits a leak to reading, but needs a new kind of token on the server. Deferred until a computer that is not the Operator's needs access.

## Consequences

- Tasks and notes wait until the Mac is awake.
- The server cannot show if a memo reached another app.
- `rotate-token` stops the script until its copy in Keychain is updated.
- A crash between the inbox write and the file save makes a duplicate. The services already accept this risk.
