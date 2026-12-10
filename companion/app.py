from pathlib import Path
from queue import Queue
from tempfile import NamedTemporaryFile
from threading import Lock, Thread
import hashlib
import os
import traceback
from uuid import uuid4

from flask import Flask, g, request, send_from_directory
from werkzeug.utils import secure_filename

import devices
import stt
from config import DATA, DEVICES_FILE, STT_THREADS
from inbox import is_set_up, send
from keywords import KEYWORDS, parse

app = Flask(__name__)
# Max upload size is 32 MB
app.config['MAX_CONTENT_LENGTH'] = 32 * 1000 * 1000
# Longest gap between upload chunks before the upload is treated as dead.
UPLOAD_STALL_TIMEOUT_S = 30

# One token per device (ADR 0013). Fail closed: no devices file, no server.
DEVICES = devices.load(DEVICES_FILE)

if any(d.keywords for d in DEVICES.values()):
    for _service in sorted({k.service for k in KEYWORDS}):
        if not is_set_up(_service):
            print(f"{_service} is not set up: its Keywords are off", flush=True)

UPLOAD_COMMIT = Lock()  # One Gunicorn process, multiple upload threads.
JOBS = Queue()  # (device, capture stem)

KINDS = ("captures", "transcripts", "broken")


def device_dir(device: str, kind: str) -> Path:
    """data/<device>/<kind>: captures, transcripts or broken.

    Capture names are unique for one device only, so every file is filed under
    the device that sent it. The folders are made at startup.
    """
    return DATA / device / kind


for _device in DEVICES:
    for _kind in KINDS:
        device_dir(_device, _kind).mkdir(parents=True, exist_ok=True)


@app.before_request
def require_device_token():
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    device = devices.authenticate(DEVICES, token) if scheme == "Bearer" else None
    if device is None:
        return "", 401  # contract: empty body
    g.device = device


@app.route("/transcripts", methods=["GET"])
def transcripts():
    return [f.name for f in device_dir(g.device, "transcripts").glob("*.txt")]


@app.route("/transcripts/<string:name>", methods=["GET"])
def transcript(name):
    if not name.endswith(".txt"):
        return "", 404
    return send_from_directory(device_dir(g.device, "transcripts"), name)


def quarantine(device, capture):
    # Reason first, then the WAV: a crash in between leaves the WAV in
    # captures/ to retry, and a later success clears the stale .err.
    broken = device_dir(device, "broken")
    # Startup makes it only for registered devices; this may be a removed one.
    broken.mkdir(parents=True, exist_ok=True)
    (broken / f"{capture}.err").write_text(traceback.format_exc())
    (device_dir(device, "captures") / f"{capture}.wav").replace(broken / f"{capture}.wav")


def send_keyword(device, capture, text):
    # The Transcript is already committed, so a failure here only logs: it
    # never makes a Broken Capture and is not retried (ADR 0012).
    record = DEVICES.get(device)
    if record is None or not record.keywords:
        return
    match = parse(text)
    if match is None:
        return
    keyword = match.keyword
    try:
        if send(keyword.service, capture, {"text": match.text, **keyword.fields}):
            print(f"{keyword.name} from {device}/{capture}: {match.text}", flush=True)
        else:
            print(
                f"{keyword.name} in {device}/{capture} skipped: "
                f"{keyword.service} is not set up",
                flush=True,
            )
    except Exception as e:
        print(f"{keyword.name} in {device}/{capture} failed: {e}", flush=True)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def wav_digest(path):
    with path.open("rb") as wav:
        return hashlib.file_digest(wav, "sha256").hexdigest()


def store_digest(path, digest):
    tmp = path.with_suffix(".sha256.part")
    with tmp.open("w") as file:
        file.write(digest)
        file.flush()
        os.fsync(file.fileno())
    tmp.replace(path)
    sync_directory(path.parent)


def transcribe_capture(model, device, capture):
    try:
        audio_path = device_dir(device, "captures") / f"{capture}.wav"
        final = device_dir(device, "transcripts") / f"{capture}.txt"
        tmp = final.with_name(final.name + ".part")
        text = stt.transcribe(model, audio_path)
        with tmp.open("w") as file:
            file.write(text + "\n")
            file.flush()
            os.fsync(file.fileno())
        tmp.replace(final)  # atomic: GET /transcripts lists it only when complete
        # Audio is deleted once its Transcript is committed (ADR 0013): the
        # Companion keeps text only, and the device keeps the audio.
        sync_directory(final.parent)
        audio_path.unlink()
        # A re-upload that transcribes clears its old quarantined copy.
        broken = device_dir(device, "broken")
        (broken / f"{capture}.wav").unlink(missing_ok=True)
        (broken / f"{capture}.err").unlink(missing_ok=True)
    except Exception as e:
        reason = (str(e).strip().splitlines() or [type(e).__name__])[-1]
        print(f"Broken Capture {device}/{capture}, quarantined: {reason}", flush=True)
        try:
            quarantine(device, capture)
        except Exception as q:
            print(f"Could not quarantine {device}/{capture}: {q}", flush=True)
    else:
        # An ambiguous pre-upgrade WAV may already have triggered its Keyword.
        if not capture.startswith("recovered_"):
            send_keyword(device, capture, text)


def transcribe_worker(model):
    while True:
        device, capture = JOBS.get()
        try:
            transcribe_capture(model, device, capture)
        finally:
            JOBS.task_done()


def enqueue_pending():
    for captures in DATA.glob("*/captures"):
        device = captures.parent.name
        transcripts = captures.parent / "transcripts"
        for part in captures.glob("*.part"):
            part.unlink()
        for wav in list(captures.glob("*.wav")):
            receipt = transcripts / f"{wav.stem}.sha256"
            digest = wav_digest(wav)
            ready = (transcripts / f"{wav.stem}.txt").exists()
            if (receipt.exists() and receipt.read_text() != digest) or (
                ready and not receipt.exists()
            ):
                # Old releases could replace the WAV after transcription.
                # Preserve the old transcript and transcribe these bytes separately.
                stem = "recovered_" + uuid4().hex[:16]
                new_wav = captures / f"{stem}.wav"
                if (new_wav.exists() or (transcripts / f"{stem}.txt").exists()
                        or (transcripts / f"{stem}.sha256").exists()
                        or (captures.parent / "broken" / new_wav.name).exists()):
                    raise FileExistsError(new_wav)
                app.logger.warning("Recovering conflicting capture %s as %s", wav, new_wav.name)
                wav.rename(new_wav)
                sync_directory(captures)
                wav = new_wav
                receipt = transcripts / f"{stem}.sha256"
                ready = False
            if ready:
                sync_directory(transcripts)
                wav.unlink()
            else:
                if not receipt.exists():
                    store_digest(receipt, digest)
                JOBS.put((device, wav.stem))


# Fail closed: load the model before serving, rather than serve 200s with no
# transcriber behind them.
_model = stt.load_model(STT_THREADS)
enqueue_pending()
Thread(target=transcribe_worker, args=(_model,), daemon=True).start()


@app.route("/captures/<string:capture>.wav", methods=["POST"])
def upload_capture(capture):
    if not capture or capture != secure_filename(capture):
        return {"error": "invalid capture name"}, 400
    captures = device_dir(g.device, "captures")
    final_name = captures / f"{capture}.wav"
    transcripts = device_dir(g.device, "transcripts")
    receipt = transcripts / f"{capture}.sha256"
    digest = hashlib.sha256()
    tmp_name = None
    size = 0

    # A device that drops mid-upload (reset, out of range) never closes the TCP
    # connection, so without a timeout this read blocks forever, holding the
    # thread and the .part. A stall this long is a dead upload: the device's
    # own HTTP timeout is shorter.
    sock = request.environ.get("gunicorn.socket") or request.environ.get("werkzeug.socket")
    if sock is not None:
        sock.settimeout(UPLOAD_STALL_TIMEOUT_S)

    try:
        with NamedTemporaryFile(dir=captures, suffix=".part", delete=False) as file:
            tmp_name = Path(file.name)
            while chunk := request.stream.read(8192):
                file.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            if request.content_length is not None and size != request.content_length:
                raise ValueError("incomplete upload")
            file.flush()
            os.fsync(file.fileno())
        fingerprint = digest.hexdigest()
        with UPLOAD_COMMIT:
            if receipt.exists():
                if receipt.read_text() != fingerprint:
                    return {"error": "capture name already used"}, 409
            elif (transcripts / f"{capture}.txt").exists():
                # A pre-upgrade transcript has no record of its source bytes.
                return {"error": "unverified legacy transcript"}, 409
            else:
                broken = device_dir(g.device, "broken") / final_name.name
                if broken.exists() and wav_digest(broken) != fingerprint:
                    return {"error": "capture name already used"}, 409
                store_digest(receipt, fingerprint)

            # Receipt is durable first. A crash before the WAV commit leaves a
            # reservation that a retry with the same bytes can finish.
            if not final_name.exists() and not (transcripts / f"{capture}.txt").exists():
                tmp_name.replace(final_name)
                try:
                    sync_directory(captures)
                except OSError:
                    final_name.unlink()
                    raise
                JOBS.put((g.device, capture))
    except Exception:
        app.logger.exception("Upload failed for %s", final_name)
        return {"error": "upload failed"}, 500
    finally:
        if tmp_name is not None:
            tmp_name.unlink(missing_ok=True)

    return {"stored": final_name.name, "size": size}, 200
