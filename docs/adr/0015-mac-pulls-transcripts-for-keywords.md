# The Mac Pulls Transcripts and Handles Keywords

> **Status: accepted.** Decided and live since 2026-12-16. Uses the inbox format from ADR 0012.

The hosted Companion cannot write to the inboxes on the Operator's Mac, so Keywords stopped working when it moved to the server. Now `mac_keywords.py` on the Mac downloads new Transcripts, finds the Keyword, and writes to the `gtasks-sync` or `keep-sync` inbox. The server knows nothing about Keywords. Only the Operator has them: friends will share from the Transcript page.

- **A saved Transcript is a handled one.** The script looks for names it does not have, as the Device does. The files are also a backup.
- **It uses the Operator's Device token**, which that Mac already holds for flashing. The server needs no change.

## Considered Options

- **A delivery queue on the server, with per-User Keywords, routes and a Mac agent** (`docs/gtasks_plan.md`): four tables, a settings command and an agent API, for one person. Rejected.
- **Google Tasks directly from the server**: works while the Mac is asleep, but puts Google credentials on the server, and Keep still needs the Mac. Deferred until late tasks cause a problem.
- **Keywords found on the server, delivered by the Mac**: splits the rules between two places. Deferred until friends need Keywords.
- **A separate read-only token**: limits a leak to reading, but is a new kind of token. Deferred until a computer that is not the Operator's needs access.

## Consequences

- Items wait until the Mac is awake.
- The server cannot show if a memo reached another app.
- `rotate-token` stops the script until Keychain has the new token.
- If `companion/transcripts/` is missing or empty, the script stops, because it would send every old memo again. Losing only some files is not detected.
- A crash between the inbox write and the save makes a duplicate. The services already accept this.
