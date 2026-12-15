import hashlib
import importlib.util
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path
from unittest.mock import patch

import config
import devices


class UploadsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.registry = root / "companion.sqlite3"
        self.device, self.token = devices.add(self.registry, "test@example.com")
        spec = importlib.util.spec_from_file_location("test_companion_app", Path(__file__).with_name("app.py"))
        self.server = importlib.util.module_from_spec(spec)
        with (
            patch.object(config, "DATA", root),
            patch.object(config, "DATABASE", self.registry),
            patch("stt.load_model"),
            patch("threading.Thread.start"),
        ):
            spec.loader.exec_module(self.server)
        self.client = self.server.app.test_client()
        self.wav = root / self.device / "captures/note_0001.wav"
        self.txt = root / self.device / "transcripts/note_0001.txt"
        self.receipt = self.txt.with_suffix(".sha256")

    def upload(self, body):
        return self.client.post(
            "/captures/note_0001.wav", data=body, headers={"Authorization": f"Bearer {self.token}"}
        ).status_code

    def test_rotation_and_registry_outage(self):
        self.txt.write_text("history")
        headers = {"Authorization": f"Bearer {self.token}"}
        new = devices.rotate_token(self.registry, self.device)
        for invalid in ({}, headers, {"Authorization": "Basic invalid"}):
            response = self.client.get("/transcripts", headers=invalid)
            self.assertEqual((response.status_code, response.data), (401, b""))
        headers = {"Authorization": f"Bearer {new}"}
        self.assertEqual(self.client.get("/transcripts", headers=headers).json, [self.txt.name])
        self.registry.unlink()
        with self.assertLogs(self.server.app.logger, "ERROR"):
            response = self.client.get("/transcripts", headers=headers)
        self.assertEqual((response.status_code, response.data), (503, b""))
        self.assertFalse(self.registry.exists())

    def test_new_device_with_same_capture_name_is_isolated(self):
        self.assertEqual(self.upload(b"first"), 200)
        _, other = devices.add(self.registry, "other@example.com")
        headers = {"Authorization": f"Bearer {other}"}
        response = self.client.post("/captures/note_0001.wav", data=b"second", headers=headers)
        self.assertEqual(response.status_code, 200)
        with patch("stt.transcribe", side_effect=["first", "second"]):
            for _ in range(2):
                self.server.transcribe_capture(None, *self.server.JOBS.get_nowait())
        self.txt.with_name("private.txt").write_text("private")
        self.assertEqual(self.client.get("/transcripts", headers=headers).json, [self.txt.name])
        self.assertEqual(self.client.get("/transcripts/private.txt", headers=headers).status_code, 404)
        for token, expected in ((self.token, b"first\n"), (other, b"second\n")):
            response = self.client.get(f"/transcripts/{self.txt.name}", headers={"Authorization": f"Bearer {token}"})
            with response:
                self.assertEqual(response.data, expected)

    def test_overlapping_uploads_keep_the_winning_body(self):
        barrier = Barrier(2)

        def submit(body):
            with self.server.app.test_client() as client:
                barrier.wait(timeout=3)
                response = client.post(
                    "/captures/note_0001.wav", data=body, headers={"Authorization": f"Bearer {self.token}"}
                )
                return response.status_code, body

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(pool.map(submit, [b"a" * 10000, b"b" * 10000]))
        self.assertEqual(set(results), {200, 409})
        self.assertEqual(self.wav.read_bytes(), results[200])
        self.assertEqual(self.receipt.read_text(), hashlib.sha256(results[200]).hexdigest())
        self.assertEqual(self.server.JOBS.qsize(), 1)
        self.assertEqual(list(self.wav.parent.glob("*.part")), [])

    def test_retry_during_and_after_transcription(self):
        self.assertEqual(self.upload(b"first"), 200)

        def recognize(model, path):
            self.assertEqual(self.upload(b"first"), 200)
            self.assertEqual(self.upload(b"second"), 409)
            self.assertEqual(path.read_bytes(), b"first")
            return "first transcript"

        job = self.server.JOBS.get_nowait()
        with patch("stt.transcribe", side_effect=recognize):
            self.server.transcribe_capture(None, *job)
        self.assertFalse(self.wav.exists())
        self.assertEqual(self.upload(b"first"), 200)
        self.assertEqual(self.upload(b"second"), 409)
        self.assertTrue(self.server.JOBS.empty())
        self.assertEqual(self.txt.read_text(), "first transcript\n")

    def test_recovery_leaves_unverified_files_in_place(self):
        self.wav.write_bytes(b"audio")
        with self.assertLogs(self.server.app.logger, "WARNING"):
            self.server.enqueue_pending()
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.upload(b"other audio"), 409)
        self.assertTrue(self.server.JOBS.empty())

        self.txt.write_text("saved transcript")
        self.receipt.write_text(hashlib.sha256(b"different audio").hexdigest())
        with self.assertLogs(self.server.app.logger, "WARNING"):
            self.server.enqueue_pending()
        self.assertEqual(self.wav.read_bytes(), b"audio")
        self.assertEqual(self.txt.read_text(), "saved transcript")
        self.assertTrue(self.server.JOBS.empty())

    def test_recovery_requeues_verified_pending_wav(self):
        self.wav.write_bytes(b"original")
        self.receipt.write_text(hashlib.sha256(b"original").hexdigest())
        self.server.enqueue_pending()
        self.assertEqual(self.server.JOBS.get_nowait(), (self.device, "note_0001"))
        self.assertTrue(self.wav.exists())

    def test_recovery_removes_verified_wav_after_transcript_commit(self):
        self.wav.write_bytes(b"original")
        self.txt.write_text("transcript")
        self.receipt.write_text(hashlib.sha256(b"original").hexdigest())
        self.server.enqueue_pending()
        self.assertFalse(self.wav.exists())
        self.assertEqual(self.upload(b"original"), 200)
        self.assertTrue(self.server.JOBS.empty())

    def test_retry_finishes_interrupted_upload_commit(self):
        self.receipt.write_text(hashlib.sha256(b"original").hexdigest())
        self.assertEqual(self.upload(b"different"), 409)
        self.assertEqual(self.upload(b"original"), 200)
        self.assertEqual(self.wav.read_bytes(), b"original")
        self.assertEqual(self.server.JOBS.qsize(), 1)
