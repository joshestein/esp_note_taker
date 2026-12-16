"""Settings from the environment (.env is loaded if present)."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE = Path(__file__).resolve().parent

# Per-device folders live here: data/<device>/{captures,transcripts,broken}.
DATA = Path(os.environ.get("COMPANION_DATA", BASE / "data"))

DATABASE = DATA / "companion.sqlite3"

# Mail account that sends the page's sign-in codes.
SMTP_HOST = os.environ.get("SMTP_HOST")
SMTP_USER = os.environ.get("SMTP_USER")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD")
# Development only: print codes to the terminal and send no mail.
PRINT_LOGIN_CODES = os.environ.get("PRINT_LOGIN_CODES") == "1"

# Speech-to-text threads. Half the cores by default: the server also runs
# other apps, and transcription is not urgent (Transcripts arrive on a later
# Sync anyway).
STT_THREADS = int(os.environ.get("STT_THREADS", max(1, (os.cpu_count() or 2) // 2)))
