# Companion

The server half of the ESP32-S3 voice-memo device. Devices upload Captures (WAV) over HTTPS. The Companion transcribes them with Parakeet TDT 0.6B v3 (`onnx-asr`, fp32, CPU), deletes the audio, keeps the Transcript, and serves it back on a later sync. One Companion serves many devices (ADR 0013).

## Requirements

- Linux or macOS, 8 GB RAM on a shared server (the model needs ~2.3 GB, plus ~1 GB while it transcribes)
- [`uv`](https://docs.astral.sh/uv/)

## Setup

```sh
cd companion
uv venv --python 3.12 --python-preference only-managed .venv
uv pip sync --python .venv/bin/python requirements.txt
source .venv/bin/activate

python devices.py add <device-id> [--keywords]   # prints the device's token once
```

`--keywords` only for the Operator's device (see `devices.py`).

Put the token in the device's `wifi_secrets.h` (`COMPANION_TOKEN`). `devices.json` holds only a hash of each token. Restart the Companion after you add a device.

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

Settings (all optional, see `.env.example`): `COMPANION_DATA`, `COMPANION_DEVICES`, `STT_THREADS`.

## What it does

- `POST /captures/<name>.wav`: stores the raw WAV durably (temp, then `fsync`, then atomic rename). Returns `{"stored", "size"}`.
- `GET /transcripts`: lists the device's ready Transcript filenames.
- `GET /transcripts/<name>.txt`: returns one Transcript (`404` if not ready).
- Every request needs `Authorization: Bearer <device token>` or gets `401`. Every request acts on that device's files only: `data/<device>/{captures,transcripts,broken}`.

A background worker transcribes one Capture at a time, in pieces of at most 60 s cut at quiet moments. When the Transcript is committed, the worker deletes the WAV. The Companion keeps a SHA-256 digest beside each Transcript so identical retries can be acknowledged after audio deletion. At startup pending WAVs are queued again. If recovery finds a WAV and an older Transcript whose digest is missing or differs, it preserves the older Transcript and transcribes the WAV under a fresh `recovered_` name. Recovery logs the two names and skips Keyword delivery because the old recording may already have triggered it.

A Capture that fails transcription moves to `data/<device>/broken/`, with the error in `<name>.err`. To retry: move the WAV back to `data/<device>/captures/`, delete the `.err`, restart.

Keywords (ADR 0012) run only for devices added with `--keywords`. The inbox is a folder on the Operator's Mac, so on a hosted Companion Keywords do not reach their services yet.

The flat `captures/` and `transcripts/` folders are from before ADR 0013. The Companion does not read or change them.

## Tests

```sh
python -m unittest
```
