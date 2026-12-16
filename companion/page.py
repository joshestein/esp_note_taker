"""The Transcript page: a User reads, copies, shares and deletes their own Transcripts."""

import re
import smtplib
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from threading import Thread

from flask import Blueprint, Flask, current_app, redirect, render_template, request

import config
import login

blueprint = Blueprint("page", __name__, template_folder="templates", static_folder="static", static_url_path="/static")

# __Host-: the browser accepts it only over HTTPS and only for this host.
COOKIE = "__Host-session"
# The address that asked for a code, so that the code form survives a reload.
EMAIL_COOKIE = "__Host-email"

# Nothing loads from another site, and no other site can frame the page.
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)


@dataclass(frozen=True)
class Memo:
    stem: str
    text: str
    recorded: datetime


def recorded_at(path: Path) -> datetime:
    """From the Capture name (UTC). One without a clock time uses the time of the Transcript."""
    try:
        return datetime.strptime(path.stem, "note_%Y%m%d_%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC)


def transcripts(device_id: str) -> Path:
    return current_app.config["DATA"] / device_id / "transcripts"


def load_memos(device_id: str) -> list[Memo]:
    memos = []
    for path in transcripts(device_id).glob("*.txt"):
        if text := path.read_text().strip():  # a Silent Capture has nothing to show
            memos.append(Memo(path.stem, text, recorded_at(path)))
    return sorted(memos, key=lambda memo: (memo.recorded, memo.stem), reverse=True)


def current_device():
    token = request.cookies.get(COOKIE)
    return login.session_device(current_app.config["DATABASE"], token) if token else None


def code_email(address: str, code: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = "Your code to open your memos"
    message["From"] = formataddr(("Memos", config.SMTP_USER))
    message["To"] = address
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain=config.SMTP_USER.partition("@")[2])
    message.set_content(
        "Hello!\n\n"
        "Your memos are ready for you. Enter this code to open them:\n\n"
        f"{code}\n\n"
        "Did you not ask for this? You can ignore this email. "
        "Nobody can open your memos without the code.\n"
    )
    message.add_alternative(render_template("email.html", code=code), subtype="html")
    return message


def send_code(address: str, code: str):
    if config.PRINT_LOGIN_CODES:
        print(f"Sign-in code for {address}: {code}", flush=True)
        return
    with smtplib.SMTP(config.SMTP_HOST, 587, timeout=20) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
        smtp.send_message(code_email(address, code))


def send_code_logged(app: Flask, address: str, code: str):
    with app.app_context():  # a thread has none, and the email is a template
        try:
            send_code(address, code)
        except Exception:
            app.logger.exception("Could not send a sign-in code")


@blueprint.after_request
def add_headers(response):
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    if request.endpoint != "page.static":
        response.headers["Cache-Control"] = "no-store"
    return response


@blueprint.get("/")
def home():
    if (device := current_device()) is None:
        return render_template("sign_in.html")
    return render_template("memos.html", memos=load_memos(device.id))


@blueprint.post("/sign-in")
def request_code():
    email = request.form.get("email", "").strip()
    if created := login.create_code(current_app.config["DATABASE"], email):
        # In the background: waiting for the mail server would show that the address is registered.
        app = current_app._get_current_object()  # the real app, not this request's proxy
        Thread(target=send_code_logged, args=(app, *created), daemon=True).start()
    # A redirect, so that a reload does not ask for a new code and cancel this one.
    response = redirect("/sign-in/code", 303)
    response.set_cookie(
        EMAIL_COOKIE, email, max_age=login.CODE_LIFETIME_S, path="/", secure=True, httponly=True, samesite="Lax"
    )
    return response


@blueprint.get("/sign-in/code")
def code_form():
    if not (email := request.cookies.get(EMAIL_COOKIE)):
        return redirect("/", 303)
    return render_template("code.html", email=email)


@blueprint.post("/sign-in/code")
def enter_code():
    email = request.form.get("email", "")
    code = re.sub(r"\s", "", request.form.get("code", ""))
    token = login.sign_in(current_app.config["DATABASE"], email, code)
    if token is None:
        return render_template("code.html", email=email, failed=True), 400
    response = redirect("/", 303)
    response.set_cookie(
        COOKIE, token, max_age=login.SESSION_LIFETIME_S, path="/", secure=True, httponly=True, samesite="Lax"
    )
    response.delete_cookie(EMAIL_COOKIE, path="/", secure=True, httponly=True, samesite="Lax")
    return response


@blueprint.post("/sign-out")
def sign_out():
    if token := request.cookies.get(COOKIE):
        login.end_session(current_app.config["DATABASE"], token)
    response = redirect("/", 303)
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="Lax")
    return response


@blueprint.delete("/memos/<string:stem>")
def delete_memo(stem):
    if (device := current_device()) is None:
        return "", 401
    if not re.fullmatch(r"[\w-]+", stem):
        return "", 404
    # The .sha256 stays: it stops another recording from taking the name.
    (transcripts(device.id) / f"{stem}.txt").unlink(missing_ok=True)
    return "", 204
