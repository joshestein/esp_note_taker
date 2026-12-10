from pathlib import Path
from queue import Queue
from tempfile import NamedTemporaryFile
from threading import Thread
import hmac
import os
import traceback

from dotenv import load_dotenv
from flask import Flask, request, send_from_directory
from werkzeug.utils import secure_filename

import stt
from config import STT_THREADS
from inbox import is_set_up, send
from keywords import KEYWORDS, parse

load_dotenv()

BASE = Path(__file__).resolve().parent
CAPTURES = BASE / "captures"
CAPTURES.mkdir(exist_ok=True)
TRANSCRIPTS = BASE / "transcripts"
TRANSCRIPTS.mkdir(exist_ok=True)
BROKEN = CAPTURES / "broken"
BROKEN.mkdir(exist_ok=True)

app = Flask(__name__)
# Max upload size is 32 MB
app.config['MAX_CONTENT_LENGTH'] = 32 * 1000 * 1000
# Longest gap between upload chunks before the upload is treated as dead.
UPLOAD_STALL_TIMEOUT_S = 30

# Shared bearer token, hardcoded on both sides (device in wifi_secrets.h).
# Fail closed: no default -- refuse to start rather than run with a public secret.
_token = os.environ.get("COMPANION_TOKEN")
if not _token:
    raise RuntimeError(
        "COMPANION_TOKEN env var must be set (shared bearer secret, no default)"
    )
COMPANION_TOKEN: str = _token

for _service in sorted({k.service for k in KEYWORDS}):
    if not is_set_up(_service):
        print(f"{_service} is not set up: its Keywords are off", flush=True)

JOBS = Queue()


@app.before_request
def require_bearer_token():
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme != "Bearer" or not hmac.compare_digest(token, COMPANION_TOKEN):
        return "", 401  # contract: empty body


@app.route("/transcripts", methods=["GET"])
def transcripts():
    return [f.name for f in TRANSCRIPTS.glob("*.txt")]


@app.route("/transcripts/<string:name>", methods=["GET"])
def transcript(name):
    if not name.endswith(".txt"):
        return "", 404
    return send_from_directory(TRANSCRIPTS, name)


def quarantine(capture):
    # Reason first, then the WAV: a crash in between leaves the WAV in
    # captures/ to retry, and a later success clears the stale .err.
    (BROKEN / f"{capture}.err").write_text(traceback.format_exc())
    (CAPTURES / f"{capture}.wav").replace(BROKEN / f"{capture}.wav")


def send_keyword(capture, text):
    # The Transcript is already committed, so a failure here only logs: it
    # never makes a Broken Capture and is not retried (ADR 0012).
    match = parse(text)
    if match is None:
        return
    keyword = match.keyword
    try:
        if send(keyword.service, capture, {"text": match.text, **keyword.fields}):
            print(f"{keyword.name} from {capture}: {match.text}", flush=True)
        else:
            print(
                f"{keyword.name} in {capture} skipped: {keyword.service} is not set up",
                flush=True,
            )
    except Exception as e:
        print(f"{keyword.name} in {capture} failed: {e}", flush=True)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def transcribe_worker(model):
    while True:
        capture = JOBS.get()
        try:
            audio_path = CAPTURES / f"{capture}.wav"
            final = TRANSCRIPTS / f"{capture}.txt"
            tmp = final.with_name(final.name + ".part")
            text = stt.transcribe(model, audio_path)
            with tmp.open("w") as file:
                file.write(text + "\n")
                file.flush()
                os.fsync(file.fileno())
            tmp.replace(final)  # atomic: GET /transcripts lists it only when complete
            sync_directory(final.parent)
            # A re-upload that transcribes clears its old quarantined copy.
            (BROKEN / f"{capture}.wav").unlink(missing_ok=True)
            (BROKEN / f"{capture}.err").unlink(missing_ok=True)
        except Exception as e:
            # The full text goes to the .err file.
            reason = (str(e).strip().splitlines() or [type(e).__name__])[-1]
            print(f"Broken Capture {capture}, quarantined: {reason}", flush=True)
            try:
                quarantine(capture)
            except Exception as q:
                print(f"Could not quarantine {capture}: {q}", flush=True)
        else:
            send_keyword(capture, text)
        finally:
            JOBS.task_done()


def enqueue_pending():
    # State-driven recovery: any committed WAV without a .txt is pending.
    # Runs at startup so crashes / failed jobs get retried idempotently.
    for part in CAPTURES.glob("*.part"):
        part.unlink()
    for wav in CAPTURES.glob("*.wav"):
        if not (TRANSCRIPTS / f"{wav.stem}.txt").exists():
            JOBS.put(wav.stem)


# Load the model before accepting uploads.
_model = stt.load_model(STT_THREADS)
Thread(target=transcribe_worker, args=(_model,), daemon=True).start()
enqueue_pending()


@app.route("/captures/<string:capture>.wav", methods=["POST"])
def upload_capture(capture):
    if not capture or capture != secure_filename(capture):
        return {"error": "invalid capture name"}, 400
    final_name = CAPTURES / f"{capture}.wav"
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
        with NamedTemporaryFile(dir=CAPTURES, suffix=".part", delete=False) as file:
            tmp_name = Path(file.name)
            while chunk := request.stream.read(8192):
                file.write(chunk)
                size += len(chunk)
            if request.content_length is not None and size != request.content_length:
                raise ValueError("incomplete upload")
            file.flush()
            os.fsync(file.fileno())
        tmp_name.replace(final_name)
        sync_directory(final_name.parent)
    except Exception:
        # Dropped upload / write error: never leave a stray .part or commit a
        # partial file. Device leaves it unsynced and retries next sync.
        return {"error": "upload failed"}, 500
    finally:
        if tmp_name is not None:
            tmp_name.unlink(missing_ok=True)

    JOBS.put(capture)
    return {"stored": final_name.name, "size": size}, 200
