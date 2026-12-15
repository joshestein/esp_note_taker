import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import devices


class DevicesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "data" / "companion.sqlite3"

    def test_register_and_change_email(self):
        device_id, token = devices.add(self.path, " Josh@Example.com ")
        owner = devices.authenticate(self.path, token)
        self.assertEqual(owner.id, device_id)
        self.assertNotEqual(owner.user_id, device_id)
        self.assertNotIn(token.encode(), self.path.read_bytes())
        with self.assertRaises(sqlite3.IntegrityError):
            devices.add(self.path, "josh@example.com")
        devices.set_email(self.path, device_id, " New@Example.com ")
        self.assertEqual(devices.authenticate(self.path, token), owner)
        with devices.registry(self.path) as db:
            self.assertEqual(db.execute("SELECT email FROM users").fetchall(), [("new@example.com",)])
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone(), (1,))

    def test_user_cannot_have_a_second_device(self):
        _, token = devices.add(self.path, "josh@example.com")
        user_id = devices.authenticate(self.path, token).user_id
        with self.assertRaises(sqlite3.IntegrityError), devices.registry(self.path) as db:
            db.execute(
                "INSERT INTO devices (id, user_id, token_sha256) VALUES (?, ?, ?)",
                ("second", user_id, devices.token_hash("second")),
            )

    def test_rotation_and_invalid_tokens(self):
        device_id, old = devices.add(self.path, "one@example.com")
        owner = devices.authenticate(self.path, old)
        new = devices.rotate_token(self.path, device_id)
        self.assertEqual(devices.authenticate(self.path, new), owner)
        for invalid in (old, "", "wrong"):
            self.assertIsNone(devices.authenticate(self.path, invalid))
        with self.assertRaises(ValueError):
            devices.rotate_token(self.path, "missing")

    def test_only_registration_can_create_registry(self):
        self.path.parent.mkdir()
        with self.assertRaises(sqlite3.OperationalError):
            devices.registered_ids(self.path)
        with self.assertRaises(sqlite3.OperationalError):
            devices.rotate_token(self.path, "missing")
        self.assertFalse(self.path.exists())
        with devices.registry(self.path, create=True):
            pass
        with self.assertRaises(ValueError):
            devices.registered_ids(self.path)

    def test_reject_bad_input_before_writing(self):
        for email in ("", "no-at", "bad @example.com", "x@@example.com"):
            with self.assertRaises(ValueError):
                devices.add(self.path, email)
        for device_id in ("", "Josh", "../etc", "a/b", "x" * 33, "bad\n"):
            with self.assertRaises(ValueError):
                devices.register(self.path, "one@example.com", device_id, "0" * 64)
        self.assertFalse(self.path.exists())

    def test_legacy_registration_and_rollback(self):
        digest = devices.token_hash("original")
        devices.register(self.path, "josh@example.com", "josh", digest)
        for email in ("josh@example.com", "another@example.com"):
            with self.assertRaises(sqlite3.IntegrityError):
                devices.register(self.path, email, "josh", digest)
        self.assertEqual(devices.authenticate(self.path, "original").id, "josh")
        self.assertEqual(devices.registered_ids(self.path), ["josh"])
        with devices.registry(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone(), (1,))

    def test_concurrent_registration(self):
        def submit(email):
            try:
                return devices.add(self.path, email)
            except sqlite3.IntegrityError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, ["one@example.com", "ONE@example.com"]))
        self.assertEqual(results.count(None), 1)
        self.assertEqual(len(devices.registered_ids(self.path)), 1)
