import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import devices
import login
import page

HTTPS = {"base_url": "https://memo.example.com"}  # the cookie is Secure


class PageTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.registry = self.root / "companion.sqlite3"
        self.ann, self.ann_token = devices.add(self.registry, "ann@example.com")
        self.ben, _ = devices.add(self.registry, "ben@example.com")
        # A registry from before the page has no sign-in tables.
        with devices.registry(self.registry) as db:
            db.executescript("DROP TABLE login_codes; DROP TABLE sessions;")
        spec = importlib.util.spec_from_file_location("test_page_app", Path(__file__).with_name("app.py"))
        server = importlib.util.module_from_spec(spec)
        with (
            patch.object(config, "DATA", self.root),
            patch.object(config, "DATABASE", self.registry),
            patch("stt.load_model"),
            patch("threading.Thread.start"),
        ):
            spec.loader.exec_module(server)
        self.app = server.app
        self.client = self.app.test_client()
        self.sent = []
        self.now = 1_800_000_000
        for patcher in (
            patch.object(page, "send_code", lambda address, code: self.sent.append((address, code))),
            patch.object(page.Thread, "start", lambda thread: thread.run()),
            patch.object(login.time, "time", lambda: self.now),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def memo(self, device, stem, text):
        path = self.root / device / "transcripts" / f"{stem}.txt"
        path.write_text(text)
        return path

    def ask(self, email="ann@example.com", client=None):
        return (client or self.client).post("/sign-in", data={"email": email}, follow_redirects=True, **HTTPS)

    def enter(self, code, email="ann@example.com", client=None):
        data = {"email": email, "code": code}
        return (client or self.client).post("/sign-in/code", data=data, **HTTPS).status_code

    def sign_in(self, email="ann@example.com"):
        client = self.app.test_client()
        self.ask(email, client)
        self.assertEqual(self.enter(self.sent[-1][1], email, client), 303)
        return client

    def home(self, client):
        return client.get("/", **HTTPS).text

    def wrong(self):
        return "000000" if self.sent[-1][1] != "000000" else "000001"

    def test_user_sees_and_deletes_only_their_own(self):
        mine = self.memo(self.ann, "note_0001", "Ann's memo")
        receipt = mine.with_suffix(".sha256")
        receipt.write_text("digest")
        theirs = self.memo(self.ben, "note_0002", "Ben's memo")
        self.assertNotIn("memo</p>", self.home(self.client))
        client = self.sign_in(" Ann@Example.com ")
        self.assertIn("Ann&#39;s memo", self.home(client))
        self.assertNotIn("Ben", self.home(client))

        self.assertEqual(self.client.delete("/memos/note_0001", **HTTPS).status_code, 401)
        self.assertTrue(mine.exists())
        client.delete("/memos/note_0002", **HTTPS)
        client.delete(f"/memos/..%2F..%2F{self.ben}%2Ftranscripts%2Fnote_0002", **HTTPS)
        self.assertTrue(theirs.exists())
        self.assertEqual(client.delete("/memos/note_0001", **HTTPS).status_code, 204)
        self.assertFalse(mine.exists())
        self.assertTrue(receipt.exists())

    def test_newest_first_escaped_and_without_empty_ones(self):
        self.memo(self.ann, "note_20261201_080000", "older")
        self.memo(self.ann, "note_20261202_080000", "<script>newer</script>")
        self.memo(self.ann, "note_20261203_080000", "\n")
        os.utime(self.memo(self.ann, "note_0001", "oldest"), (1, 1))
        html = self.home(self.sign_in())
        self.assertEqual(html.count("<article"), 3)
        self.assertLess(html.index("&lt;script&gt;newer"), html.index(">older<"))
        self.assertLess(html.index(">older<"), html.index(">oldest<"))
        self.assertIn('datetime="2026-12-02T08:00:00+00:00"', html)

    def test_unknown_address_gets_the_same_reply_and_no_code(self):
        known, unknown = self.ask().text, self.ask("eve@example.com").text
        self.assertEqual(known.replace("ann@", "eve@"), unknown)
        self.assertEqual(self.ask("not an address").status_code, 200)
        self.assertEqual([address for address, _ in self.sent], ["ann@example.com"])

    def test_code_form_reloads_without_a_new_code(self):
        self.assertEqual(self.client.get("/sign-in/code", **HTTPS).location, "/")
        response = self.client.post("/sign-in", data={"email": "ann@example.com"}, **HTTPS)
        self.assertEqual((response.status_code, response.location), (303, "/sign-in/code"))
        self.now += login.RESEND_AFTER_S
        self.assertIn("ann@example.com", self.client.get("/sign-in/code", **HTTPS).text)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.enter(self.sent[-1][1]), 303)
        self.assertIsNone(self.client.get_cookie(page.EMAIL_COOKIE, domain="memo.example.com"))

    def test_code_works_once(self):
        self.ask()
        code = self.sent[-1][1]
        self.assertEqual(self.enter(code, "ben@example.com"), 400)
        self.assertEqual(self.enter(f"{code[:3]} {code[3:]}"), 303)
        self.assertEqual(self.enter(code), 400)

    def test_code_expires(self):
        self.ask()
        self.now += login.CODE_LIFETIME_S
        self.assertEqual(self.enter(self.sent[-1][1]), 400)

    def test_guesses_are_limited(self):
        self.ask()
        for _ in range(login.GUESSES):
            self.assertEqual(self.enter(self.wrong()), 400)
        self.assertEqual(self.enter(self.sent[-1][1]), 400)

    def test_sends_are_limited(self):
        self.ask()
        self.ask()  # a double tap
        self.assertEqual(len(self.sent), 1)
        for _ in range(login.CODES_PER_DAY + 5):
            self.now += login.RESEND_AFTER_S
            self.ask()
        self.assertEqual(len(self.sent), login.CODES_PER_DAY)
        self.ask("ben@example.com")  # one User's limit does not affect another
        self.assertEqual(self.sent[-1][0], "ben@example.com")
        self.now += login.DAY_S
        self.ask()
        self.assertEqual(self.sent[-1][0], "ann@example.com")

    def test_session_ends(self):
        self.memo(self.ann, "note_0001", "Ann's memo")
        cases = {
            "sign out": lambda client: client.post("/sign-out", **HTTPS),
            "operator": lambda client: devices.sign_out(self.registry, self.ann),
            "new email": lambda client: devices.set_email(self.registry, self.ann, "ann@example.com"),
            "expiry": lambda client: setattr(self, "now", self.now + login.SESSION_LIFETIME_S),
        }
        for name, end in cases.items():
            with self.subTest(name):
                client = self.sign_in()
                cookie = client.get_cookie(page.COOKIE, domain="memo.example.com").value
                self.assertIn("Ann&#39;s memo", self.home(client))
                end(client)
                client.set_cookie(page.COOKIE, cookie, domain="memo.example.com", secure=True)
                self.assertNotIn("Ann&#39;s memo", self.home(client))

    def test_tokens_and_sessions_do_not_mix(self):
        self.memo(self.ann, "note_0001", "Ann's memo")
        token = {"Authorization": f"Bearer {self.ann_token}"}
        self.assertEqual(self.client.get("/transcripts", headers=token).json, ["note_0001.txt"])
        self.assertNotIn("Ann&#39;s memo", self.client.get("/", headers=token, **HTTPS).text)
        client = self.sign_in()
        for path in ("/transcripts", "/transcripts/note_0001.txt", "/nowhere"):
            self.assertEqual(client.get(path, **HTTPS).status_code, 401)

    def test_cookie_and_headers(self):
        self.ask()
        data = {"email": "ann@example.com", "code": self.sent[-1][1]}
        cookie = self.client.post("/sign-in/code", data=data, **HTTPS).headers["Set-Cookie"]
        for attribute in ("__Host-", "Secure", "HttpOnly", "SameSite=Lax", "Path=/"):
            self.assertIn(attribute, cookie)
        response = self.client.get("/", **HTTPS)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
        with self.client.get("/static/page.css", **HTTPS) as css:
            self.assertEqual(css.status_code, 200)

    def test_email_has_the_code_as_text_and_html(self):
        with patch.object(config, "SMTP_USER", "memo@example.com"), self.app.app_context():
            message = page.code_email("ann@example.com", "012345")
        self.assertEqual((message["From"], message["To"]), ("Memos <memo@example.com>", "ann@example.com"))
        self.assertNotIn("012345", message["Subject"])  # a lock screen shows the subject
        for kind in ("plain", "html"):
            self.assertIn("012345", message.get_body((kind,)).get_content())

    def test_registry_holds_no_codes_or_tokens(self):
        client = self.sign_in()
        cookie = client.get_cookie(page.COOKIE, domain="memo.example.com").value
        with devices.registry(self.registry) as db:
            dump = "\n".join(db.iterdump())
        self.assertNotIn(cookie, dump)
        self.assertNotIn(f"'{self.sent[-1][1]}'", dump)


if __name__ == "__main__":
    unittest.main()
