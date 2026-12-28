#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Smart-card signing (app/sign.py): atomic output writes that never delete
existing .p7m files on failure, skipping expired Non-Repudiation certs, and
not opening a PKCS#11 session for an empty file list."""

import shutil
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import _setup

sign = _setup.shared("app.sign")


class _FakeCMS:
    def __init__(self, data: bytes):
        self._data = data

    def dump(self) -> bytes:
        return self._data


class _FakeSigner:
    def __init__(self, result: bytes = b"signed", error: Exception | None = None):
        self._result = result
        self._error = error

    def sign_general_data(self, payload, *, digest_algorithm, detached, use_cades):
        if self._error is not None:
            raise self._error
        return _FakeCMS(self._result)


class _FakeSession:
    def __init__(self, objects=None):
        self.objects = objects or []
        self.closed = False

    def get_objects(self, _template):
        return self.objects

    def close(self):
        self.closed = True


def _fake_pkcs11_module():
    mod = types.ModuleType("pkcs11")

    class Attribute:
        CLASS = "class"
        VALUE = "value"
        ID = "id"

    class ObjectClass:
        CERTIFICATE = "certificate"

    mod.Attribute = Attribute
    mod.ObjectClass = ObjectClass
    return mod


def _fake_asn1crypto_module(certs_by_bytes):
    asn1 = types.ModuleType("asn1crypto")
    x509 = types.ModuleType("asn1crypto.x509")

    class Certificate:
        @staticmethod
        def load(raw):
            return certs_by_bytes[raw]

    x509.Certificate = Certificate
    asn1.x509 = x509
    return asn1, x509


def _make_cert(cn: str, ku: set[str], not_before: datetime, not_after: datetime):
    return types.SimpleNamespace(
        key_usage_value=types.SimpleNamespace(native=ku),
        not_valid_before=not_before,
        not_valid_after=not_after,
        subject=types.SimpleNamespace(native={"common_name": cn}),
    )


class SignTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.src = self.dir / "doc.pdf"
        self.src.write_bytes(b"hello world")
        self.dest = self.dir / "doc.pdf.p7m"

    def test_empty_input_skips_opening_pkcs11_session(self):
        with mock.patch.object(sign, "_open_signer") as open_signer:
            cn, outcomes = sign.sign_files([], "1234", "/nonexistent.so")
        self.assertEqual((cn, outcomes), ("", []))
        open_signer.assert_not_called()

    def test_failed_overwrite_preserves_existing_p7m_and_leaves_no_temp(self):
        self.dest.write_bytes(b"previous-good-signature")
        session = _FakeSession()
        signer = _FakeSigner(error=RuntimeError("card removed"))

        with mock.patch.object(sign, "_open_signer", return_value=(session, signer, "Alice")):
            cn, outcomes = sign.sign_files([self.src], "1234", "/fake.so", overwrite=True)

        self.assertEqual(cn, "Alice")
        self.assertTrue(session.closed)
        self.assertEqual(len(outcomes), 1)
        self.assertIsNone(outcomes[0].output_path)
        self.assertIn("card removed", outcomes[0].error)
        self.assertEqual(self.dest.read_bytes(), b"previous-good-signature")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["doc.pdf", "doc.pdf.p7m"])

    def test_sign_one_writes_output_atomically(self):
        signer = _FakeSigner(result=b"new-signature")
        sign._sign_one(signer, self.src, self.dest)
        self.assertEqual(self.dest.read_bytes(), b"new-signature")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["doc.pdf", "doc.pdf.p7m"])

    def test_pick_signing_cert_skips_expired_and_picks_valid(self):
        now = datetime(2026, 6, 1, tzinfo=timezone.utc)
        certs = {
            b"expired": _make_cert("Old Cert", {"non_repudiation"}, now - timedelta(days=400), now - timedelta(days=10)),
            b"valid": _make_cert("Current Cert", {"non_repudiation"}, now - timedelta(days=10), now + timedelta(days=300)),
        }
        session = _FakeSession([
            {"id": b"1", "value": b"expired"},
            {"id": b"2", "value": b"valid"},
        ])
        pkcs11_mod = _fake_pkcs11_module()
        asn1_mod, x509_mod = _fake_asn1crypto_module(certs)

        with mock.patch.dict(sys.modules, {"pkcs11": pkcs11_mod, "asn1crypto": asn1_mod, "asn1crypto.x509": x509_mod}):
            cert_id, cn = sign._pick_signing_cert(session, now=now)

        self.assertEqual(cert_id, b"2")
        self.assertEqual(cn, "Current Cert")

    def test_pick_signing_cert_reports_expired_only(self):
        now = datetime(2026, 6, 1, tzinfo=timezone.utc)
        certs = {
            b"expired": _make_cert("Old Cert", {"non_repudiation"}, now - timedelta(days=400), now - timedelta(days=10)),
        }
        session = _FakeSession([{"id": b"1", "value": b"expired"}])
        pkcs11_mod = _fake_pkcs11_module()
        asn1_mod, x509_mod = _fake_asn1crypto_module(certs)

        with mock.patch.dict(sys.modules, {"pkcs11": pkcs11_mod, "asn1crypto": asn1_mod, "asn1crypto.x509": x509_mod}):
            with self.assertRaisesRegex(RuntimeError, "expired or not yet valid"):
                sign._pick_signing_cert(session, now=now)

    def test_empty_exception_message_uses_type_name(self):
        class PinIncorrect(Exception):
            pass

        session = _FakeSession()
        signer = _FakeSigner(error=PinIncorrect())
        with mock.patch.object(sign, "_open_signer", return_value=(session, signer, "Alice")):
            _cn, outcomes = sign.sign_files([self.src], "1234", "/fake.so", overwrite=True)

        self.assertEqual(outcomes[0].error, "PinIncorrect")
        self.assertEqual(sign.format_error(RuntimeError("boom")), "boom")


if __name__ == "__main__":
    unittest.main()
