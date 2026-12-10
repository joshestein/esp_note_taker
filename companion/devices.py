"""Device registry: one bearer token per device (ADR 0013).

devices.json maps a device id to its record:

    {"josh": {"token_sha256": "<hex>", "keywords": true}}

The file holds the SHA-256 of each token, never a usable token; the device
holds the token itself (wifi_secrets.h). `keywords` lets that device's
Transcripts trigger Keywords (ADR 0012). Keywords write to the Operator's own
apps, so only the Operator's device sets it: a friend's "to do" must never land
in the Operator's Tasks. Add a device:

    python devices.py add <device-id> [--keywords]

That prints a new token once. Copy it into the device's wifi_secrets.h.
"""

import hashlib
import hmac
import json
import re
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path

# A device id becomes a directory name under data/.
DEVICE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


@dataclass(frozen=True)
class Device:
    token_sha256: str
    keywords: bool = False


def token_hash(token: str) -> str:
    # Tokens are 256-bit random values, so a plain hash is enough: there is
    # nothing to brute-force, unlike a password.
    return hashlib.sha256(token.encode()).hexdigest()


def load(path: Path) -> dict[str, Device]:
    """Device id -> record. Raises if the file is missing, empty, or bad."""
    raw = json.loads(path.read_text())
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"{path}: expected a non-empty object of device id -> record")
    devices = {}
    for device, record in raw.items():
        if not DEVICE_ID.match(device):
            raise ValueError(f"{path}: bad device id {device!r}")
        try:
            devices[device] = Device(**record)
        except TypeError as e:
            raise ValueError(f"{path}: bad record for {device!r}: {e}") from None
        if not isinstance(devices[device].keywords, bool):
            raise ValueError(f"{path}: keywords must be a boolean for {device!r}")
        digest = devices[device].token_sha256
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"{path}: bad token hash for {device!r}")
    return devices


def authenticate(devices: dict[str, Device], token: str) -> str | None:
    """The device id that owns this token, or None."""
    presented = token_hash(token)
    match = None
    # Compare against every entry, with no early exit, so the time taken does
    # not depend on which entry matched.
    for device, record in devices.items():
        if hmac.compare_digest(presented, record.token_sha256):
            match = device
    return match


def add(path: Path, device: str, keywords: bool = False) -> str:
    """Register a device with a new token. Returns the token."""
    if not DEVICE_ID.match(device):
        raise ValueError("device id: lowercase letters, digits and '-', max 32")
    raw = json.loads(path.read_text()) if path.exists() else {}
    if device in raw:
        raise ValueError(f"{device} already exists in {path}")
    token = secrets.token_urlsafe(32)
    raw[device] = {"token_sha256": token_hash(token), "keywords": keywords}
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(raw, indent=2) + "\n")
    tmp.replace(path)
    return token


if __name__ == "__main__":
    args = sys.argv[1:]
    keywords = "--keywords" in args
    args = [a for a in args if a != "--keywords"]
    if len(args) != 2 or args[0] != "add":
        sys.exit("usage: python devices.py add <device-id> [--keywords]")
    from config import DEVICES_FILE

    print(add(DEVICES_FILE, args[1], keywords))
