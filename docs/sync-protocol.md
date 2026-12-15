# Sync Protocol Contract

The interface between the **device** (ESP32-S3 firmware, `main/` + `components/`) and the **Companion** (Python + local speech-to-text, the `companion/` subtree). Same monorepo, two runtimes. This is the shared source of truth for both sides. Reasoning lives in `docs/adr/0003-sync-to-paired-computer.md`, `docs/adr/0006-sync-wire-protocol.md` and `docs/adr/0013-hosted-companion-for-all-devices.md` (hosted Companion, which replaces the discovery, auth and 1:1 parts of the first two); domain terms in `CONTEXT.md`.

## Roles

- The **device is always the HTTP/1.1 client.** The Companion never initiates a connection; the ESP32 never runs a server.
- The **Companion is an HTTPS server** on the public internet (ADR 0013). Caddy terminates TLS and proxies to the Companion on `127.0.0.1`. One Companion serves many devices.

## Address

- The device holds one base URL, `COMPANION_URL` in its gitignored `wifi_secrets.h`, e.g. `https://memo.example.com` (no trailing slash).
- At the start of each sync the device resolves the URL's host by DNS. A failure is the session-level error "no companion".
- Development: `http://<name>.local:<port>` reaches a Companion on the LAN. lwIP sends a `.local` lookup as an mDNS query. Plain `http://` is for the LAN only.

## Auth

- Every request carries `Authorization: Bearer <token>`. **Each device has its own token.**
- The Companion looks up the SHA-256 token hash in SQLite on every request. Each Device belongs to one User. Register both with `python devices.py add <email>`. Rotating a token takes effect on the next request.
- If the registry is unavailable, return `503` with an empty body so the device can retry on the next Sync.
- The Companion **must** reject any request with a missing or unknown token: `401 Unauthorized`, empty body.
- Every endpoint acts on the authenticated device's files only. Capture names are unique for one device only, so the Companion files everything under `data/<device>/`. One device cannot list or read another device's Transcripts.

## TLS

- The device checks the server certificate against the ESP-IDF root bundle. It does not check the certificate dates: the clock can be unset before the first sync, and the sync sets it.
- `esp_http_client_open()` makes a new connection for each request (IDF v6.0), so each request is a TLS handshake. The client keeps the TLS session ticket from the first handshake, and each later handshake resumes that session.

## Endpoints

### `POST /captures/<name>.wav` — upload one Capture

- `<name>.wav` is the filename, e.g. `note_0007.wav`.
- Headers: `Authorization`, `Content-Length` (exact WAV byte count), `Content-Type: audio/wav`.
- Body: the raw WAV bytes (no multipart). The device streams from SD; the Companion should stream to disk.
- The Companion **must** write to a temp path, `fsync`, then rename to the final path **before** responding 200 — so a `200` guarantees the file is fully committed and safe for transcription to pick up.
- Response `200 OK`, JSON: `{"stored": "note_0007.wav", "size": 918044}`.
- A name is reserved for one SHA-256 digest per device. Repeating the same upload returns 200 and a pending or completed job runs only once. A different WAV under that name, or a pre-upgrade Transcript with no digest, returns 409. The firmware renames the unsynced WAV to a fresh `retry_<16 hex digits>.wav` on the SD card and retries once. Later syncs reuse the saved name.
- The Companion **deletes the audio** after it commits the Transcript (ADR 0013). It keeps the Transcript. The device is the only archive for audio (`/sdcard/synced/`). Audio that fails transcription stays in `data/<device>/broken/` (Broken Capture).

Device behavior: only on `200` does the device `rename()` the local Capture into `/sdcard/synced/`. Any timeout, non-200, or dropped connection leaves it unsynced for retry.

### `GET /transcripts` — list ready transcripts

- Headers: `Authorization`.
- Response `200 OK`, JSON: a **bare array of transcript filenames** that are ready, e.g. `["note_0003.txt","note_0005.txt"]`. The device fetches each listed name verbatim (see next endpoint) and diffs against its local `/sdcard/transcripts/*.txt`.
- The list holds the authenticated device's Transcripts only. Apart from that, the Companion is **stateless about the device**: it returns everything ready for that device and lets the device compute what it lacks. No cursor: a name is ~20 bytes, and the device streams the list.

### `GET /transcripts/<name>.txt` — fetch one transcript

- `<name>.txt`, e.g. `note_0003.txt`.
- Headers: `Authorization`.
- Response `200 OK`, `Content-Type: text/plain; charset=utf-8`, body = the plain-text transcript. `404` if not ready, or if the name belongs to another device.

Device behavior: streams the body to `<name>.txt.part`, renames to `<name>.txt` only after a clean 200-to-EOF (atomic, guards against truncated files).

## Time

- The device reads the standard `Date` response header off any sync response to set its RTC. No dedicated time endpoint, no SNTP.
- The Companion just needs to emit a correct `Date` header (default for most HTTP server libs, including Python's `http.server`).

## Session shape (device side)

1. Wi-Fi connect (bounded timeout) -> resolve the `COMPANION_URL` host. Any failure: radio off, error, done.
2. **Upload phase:** enumerate unsynced Captures (top-level `*.wav`, skipping `/synced/`), POST oldest-first. Each 200 -> local `rename` into `/synced/`.
3. **Download phase:** `GET /transcripts`, diff against local `/sdcard/transcripts/*.txt`, `GET` each missing stem (atomic temp-then-rename).
4. Wi-Fi stop.

Single HTTP client handle reused across all requests (the socket itself is not kept alive between requests -- each request reconnects, and over https resumes the TLS session). The session is not atomic: independent per-file commits, resumable next sync, idempotent by filename.

## Status code summary

| Code | Meaning | Device action |
|---|---|---|
| `200` | success (upload committed / body follows) | commit locally (rename) |
| `401` | missing/unknown device token | abort sync, error |
| `503` | registry temporarily unavailable | retry on next sync |
| `404` | transcript not ready | skip, retry next sync |
| `409` | capture name conflict | rename local WAV and retry |
| timeout / conn drop / other non-2xx | transient | leave item unsynced, retry next sync |
