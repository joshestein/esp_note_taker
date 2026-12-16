# Companion

The server half of the ESP32-S3 voice-memo device. Devices upload Captures (WAV) over HTTPS. The Companion transcribes them with Parakeet TDT 0.6B v3 (`onnx-asr`, fp32, CPU), deletes the audio, keeps the Transcript, and serves it back on a later sync. One Companion serves many devices (ADR 0013).

## Requirements

- Linux or macOS, 8 GB RAM on a shared server (the model needs ~2.3 GB, plus ~1 GB while it transcribes)
- [`uv`](https://docs.astral.sh/uv/)

## Setup

Register at least one Device before you start the service.

```sh
cd companion
uv venv --python 3.12 --python-preference only-managed .venv
uv pip sync --python .venv/bin/python requirements.txt
source .venv/bin/activate

python devices.py add friend@example.com
```

Registration creates one User and one Device together. Email addresses are trimmed
and lowercased. Record the printed Device ID and put the one-time token in
`wifi_secrets.h` as `COMPANION_TOKEN`. SQLite stores the token's SHA-256 hash in
`COMPANION_DATA/companion.sqlite3`. Each request checks the current token.

On the server, run registry commands as the `companion` service account with
the same data directory as the service. For example, from `/opt/companion`:

```sh
sudo -u companion env COMPANION_DATA=/opt/companion/data .venv/bin/python devices.py add friend@example.com
```

Use the printed Device ID with these commands:

```sh
python devices.py rotate-token <device-id>
python devices.py set-email <device-id> new@example.com
```

Rotation prints a fresh token for replacement hardware or a lost credential.
The previous token stops working on the next request. Changing email preserves
the User ID, token and history. Neither operation requires a restart.

`requirements.txt` is a lock made from `requirements.in`:

```sh
uv pip compile requirements.in -o requirements.txt --python-version 3.12 --universal
```

## Run

Development (Mac, LAN):

```sh
flask --app app run --host 0.0.0.0 --port 8080
```

- The device uses `COMPANION_URL "http://<mac-name>.local:8080"`.
- No `--debug`: the reloader would load the model twice.
- First start downloads the model (~2.5 GB) to `~/.cache/huggingface` (or `$HF_HOME`).

For a fresh Linux deployment, set `UV_PYTHON_INSTALL_DIR=/opt/companion/python` in the installer's environment before creating the venv. The service account needs read and execute access to this interpreter. Create the writable directories using the install commands in the unit file.

Production: `deploy/companion.service` (systemd, gunicorn) behind `deploy/Caddyfile` (TLS). Use one gunicorn worker: the model and the transcription queue live in one process.

Settings (all optional, see `.env.example`): `COMPANION_DATA`, `STT_THREADS`.

## What it does

- `POST /captures/<name>.wav`: stores the raw WAV durably (temp, then `fsync`, then atomic rename). Returns `{"stored", "size"}`.
- `GET /transcripts`: lists the device's ready Transcript filenames.
- `GET /transcripts/<name>.txt`: returns one Transcript (`404` if not ready).
- Every request needs `Authorization: Bearer <device token>`. Missing or invalid credentials get an empty `401`. Registry failures get an empty `503`. Every request acts on that device's files only: `data/<device>/{captures,transcripts,broken}`.

A background worker transcribes one Capture at a time, in pieces of at most 60 s cut at quiet moments. When the Transcript is committed, the worker deletes the WAV. The Companion keeps a SHA-256 digest beside each Transcript so identical retries can be acknowledged after audio deletion. At startup the worker requeues verified pending WAVs and finishes deleting verified WAVs that already have a Transcript. If the digest is missing or mismatched, the Companion logs the WAV path and leaves the files in place for inspection.

A Capture that fails transcription moves to `data/<device>/broken/`, with the error in `<name>.err`. To retry: move the WAV back to `data/<device>/captures/`, delete the `.err`, restart.

The hosted Companion stops at transcription. The legacy Mac Inbox handoff has been removed.

## Tests

```sh
python -m unittest
```
