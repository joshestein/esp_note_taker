"""Sends the Operator's Keyword memos to other apps (ADR 0015). Runs on the Mac, from launchd.

Downloads each Transcript that is not in transcripts/ yet. One with a Keyword
goes to a service's inbox. The Transcript is saved last: a saved file is handled.
"""

import http.client
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

import keywords

URL = "https://memo.joshstein.io"
KEYCHAIN_ITEM = "companion-device-token"
HANDLED = Path(__file__).resolve().parent / "transcripts"
SERVICES = Path.home() / "Library" / "Application Support"

# The "Projects #programming" checklist. By id, so a rename does not break it.
PROJECTS_NOTE = "180fa389fa9.b34e92fae734d2f3"

# Keyword: (service, extra inbox fields)
ROUTES = {
    "to do": ("gtasks-sync", {}),
    "note": ("keep-sync", {}),
    "project": ("keep-sync", {"append_to": PROJECTS_NOTE}),
}


def read_token() -> str:
    command = ["security", "find-generic-password", "-s", KEYCHAIN_ITEM, "-w"]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


def fetch(path: str, token: str) -> str:
    request = urllib.request.Request(URL + path, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode()


def write_atomic(path: Path, text: str):
    part = path.with_name(path.name + ".part")
    part.write_text(text)
    part.replace(path)


def send(match: keywords.Match, capture: str) -> str:
    """Write the memo to its service's inbox (format: ADR 0012). Returns the service."""
    service, fields = ROUTES[match.keyword.name]
    inbox, queue = SERVICES / service / "inbox", SERVICES / service / "queue"
    # Both first: a failure after the inbox write would send the memo again.
    for folder in (inbox, queue):
        if not folder.is_dir():
            raise FileNotFoundError(f"{folder} is missing")
    write_atomic(inbox / f"{capture}.json", json.dumps({"text": match.text, "capture": capture, **fields}))
    (queue / "sync-now").touch()
    return service


def run(token: str):
    # Missing or empty means the record is lost: going on would send every old memo again.
    if not any(HANDLED.glob("*.txt")):
        raise FileNotFoundError(f"no Transcripts in {HANDLED}: restore them first")
    for name in sorted(json.loads(fetch("/transcripts", token))):
        # The name becomes a local path, so accept only a plain one.
        if not re.fullmatch(r"[\w-]+\.txt", name) or (HANDLED / name).exists():
            continue
        text = fetch(f"/transcripts/{name}", token)
        if match := keywords.parse(text):
            try:
                service = send(match, Path(name).stem)
            except OSError as e:
                print(f"{name}: not sent, will try again: {e}", flush=True)
                continue
            print(f"{name}: sent to {service}", flush=True)
        write_atomic(HANDLED / name, text)


if __name__ == "__main__":
    try:
        run(read_token())
    except subprocess.CalledProcessError:
        sys.exit(f"No token in Keychain: {KEYCHAIN_ITEM}")
    except (OSError, http.client.HTTPException) as e:  # URLError is an OSError
        sys.exit(f"Run stopped: {e}")
