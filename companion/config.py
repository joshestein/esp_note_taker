"""Settings from the environment (.env is loaded if present)."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE = Path(__file__).resolve().parent

# Per-device folders live here: data/<device>/{captures,transcripts,broken}.
DATA = Path(os.environ.get("COMPANION_DATA", BASE / "data"))

# Device id -> token hash (see devices.py).
DEVICES_FILE = Path(os.environ.get("COMPANION_DEVICES", BASE / "devices.json"))

# Speech-to-text threads. Half the cores by default: the server also runs
# other apps, and transcription is not urgent (Transcripts arrive on a later
# Sync anyway).
STT_THREADS = int(os.environ.get("STT_THREADS", max(1, (os.cpu_count() or 2) // 2)))
