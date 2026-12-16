import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import keywords
import mac_keywords


class MacKeywordsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.handled = root / "transcripts"
        self.handled.mkdir()
        (self.handled / "old.txt").write_text("To do, an old memo.")
        self.services = root / "services"
        for service in ("gtasks-sync", "keep-sync"):
            for folder in ("inbox", "queue"):
                (self.services / service / folder).mkdir(parents=True)
        self.server = {}
        for patcher in (
            patch.object(mac_keywords, "HANDLED", self.handled),
            patch.object(mac_keywords, "SERVICES", self.services),
            patch.object(mac_keywords, "fetch", self.fetch),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def fetch(self, path, token):
        if path == "/transcripts":
            return json.dumps(list(self.server))
        return self.server[path.removeprefix("/transcripts/")]

    def run_script(self):
        with contextlib.redirect_stdout(io.StringIO()):
            mac_keywords.run("token")

    def inbox(self, service):
        return {p.name: json.loads(p.read_text()) for p in (self.services / service / "inbox").iterdir()}

    def saved(self):
        return sorted(p.name for p in self.handled.iterdir() if p.name != "old.txt")

    def test_routes_each_keyword(self):
        self.server = {
            "a.txt": "To do, buy milk.\n",
            "b.txt": "Note, call the vet.\n",
            "c.txt": "Project, voice diary.\n",
            "d.txt": "Just a thought.\n",
            "e.txt": "\n",
        }
        self.run_script()
        self.assertEqual(self.inbox("gtasks-sync"), {"a.json": {"text": "buy milk", "capture": "a"}})
        self.assertEqual(
            self.inbox("keep-sync"),
            {
                "b.json": {"text": "call the vet.", "capture": "b"},
                "c.json": {"text": "voice diary", "capture": "c", "append_to": keywords.PROJECTS_NOTE},
            },
        )
        self.assertTrue((self.services / "gtasks-sync/queue/sync-now").exists())
        self.assertEqual(self.saved(), sorted(self.server))

    def test_sends_once(self):
        self.server = {"a.txt": "To do, buy milk.", "old.txt": "To do, an old memo."}
        self.run_script()
        self.assertEqual(list(self.inbox("gtasks-sync")), ["a.json"])
        (self.services / "gtasks-sync/inbox/a.json").unlink()  # the service took it
        self.run_script()
        self.assertEqual(self.inbox("gtasks-sync"), {})

    def test_missing_inbox_waits_and_does_not_block_others(self):
        inbox = self.services / "gtasks-sync/inbox"
        inbox.rmdir()
        self.server = {"a.txt": "To do, buy milk.", "b.txt": "Note, call the vet."}
        self.run_script()
        self.assertEqual(self.saved(), ["b.txt"])
        inbox.mkdir()
        self.run_script()
        self.assertEqual(list(self.inbox("gtasks-sync")), ["a.json"])
        self.assertEqual(self.saved(), ["a.txt", "b.txt"])

    def test_lost_record_sends_nothing(self):
        self.server = {"a.txt": "To do, buy milk."}
        (self.handled / "old.txt").unlink()
        for state in ("empty", "missing"):
            with self.subTest(state), self.assertRaises(FileNotFoundError):
                self.run_script()
            if state == "empty":
                self.handled.rmdir()
        self.assertEqual(self.inbox("gtasks-sync"), {})

    def test_ignores_names_with_a_path(self):
        self.server = {"../a.txt": "To do, buy milk."}
        self.run_script()
        self.assertEqual(self.saved(), [])


if __name__ == "__main__":
    unittest.main()
