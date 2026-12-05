import os
import unittest

from codex_pool_profiles.windows_security import protect, unprotect


@unittest.skipUnless(os.name == "nt", "Windows DPAPI is required")
class WindowsSecurityTests(unittest.TestCase):
    def test_round_trip_hides_literal_secret(self):
        secret = b"synthetic DPAPI secret\x00\xff"
        encrypted = protect(secret)
        self.assertNotIn(secret, encrypted)
        self.assertEqual(unprotect(encrypted), secret)

    def test_rejects_invalid_and_altered_blobs(self):
        encrypted = protect(b"synthetic DPAPI secret")
        damaged = encrypted[:-1] + bytes([encrypted[-1] ^ 1])
        for invalid in (b"invalid DPAPI blob", encrypted[:-1], damaged):
            with self.subTest(length=len(invalid)), self.assertRaises(OSError):
                unprotect(invalid)

    def test_rejects_oversized_input(self):
        with self.assertRaises(ValueError):
            protect(b"x" * 4097)
        with self.assertRaises(ValueError):
            unprotect(b"x" * 65537)


@unittest.skipIf(os.name == "nt", "requires a non-Windows host")
class UnsupportedPlatformTests(unittest.TestCase):
    def test_operations_require_windows(self):
        with self.assertRaises(NotImplementedError):
            protect(b"synthetic secret")
        with self.assertRaises(NotImplementedError):
            unprotect(b"synthetic blob")
