import json
import tempfile
import unittest
from pathlib import Path

import devices


class DevicesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "devices.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_add_then_authenticate(self):
        token = devices.add(self.path, "josh")
        registry = devices.load(self.path)
        self.assertEqual(devices.authenticate(registry, token), "josh")

    def test_file_holds_hash_not_token(self):
        token = devices.add(self.path, "josh")
        self.assertNotIn(token, self.path.read_text())

    def test_each_device_gets_its_own_token(self):
        a = devices.add(self.path, "josh")
        b = devices.add(self.path, "friend-1")
        registry = devices.load(self.path)
        self.assertEqual(devices.authenticate(registry, a), "josh")
        self.assertEqual(devices.authenticate(registry, b), "friend-1")

    def test_wrong_or_empty_token_is_refused(self):
        devices.add(self.path, "josh")
        registry = devices.load(self.path)
        self.assertIsNone(devices.authenticate(registry, "wrong"))
        self.assertIsNone(devices.authenticate(registry, ""))

    def test_duplicate_device_is_refused(self):
        devices.add(self.path, "josh")
        with self.assertRaises(ValueError):
            devices.add(self.path, "josh")

    def test_bad_device_id_is_refused(self):
        for bad in ["", "Josh", "../etc", "a/b", "-x", "x" * 33]:
            with self.assertRaises(ValueError, msg=bad):
                devices.add(self.path, bad)

    def test_keywords_off_unless_asked(self):
        devices.add(self.path, "josh", keywords=True)
        devices.add(self.path, "friend-1")
        registry = devices.load(self.path)
        self.assertTrue(registry["josh"].keywords)
        self.assertFalse(registry["friend-1"].keywords)

    def test_load_refuses_empty_or_malformed(self):
        good = {"token_sha256": "0" * 64}
        for content in [
            {},
            [],
            {"josh": "0" * 64},
            {"josh": {"token_sha256": "not-a-hash"}},
            {"josh": {"token_sha256": 5}},
            {"josh": {**good, "extra": 1}},
            {"josh": {**good, "keywords": "false"}},
            {"../x": good},
        ]:
            self.path.write_text(json.dumps(content))
            with self.assertRaises(ValueError, msg=content):
                devices.load(self.path)

    def test_load_refuses_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            devices.load(self.path)


if __name__ == "__main__":
    unittest.main()
