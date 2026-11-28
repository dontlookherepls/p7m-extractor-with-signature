"""Digital signature creation (CAdES-BES .p7m) via a PKCS#11 smart card."""

from __future__ import annotations

import os
from pathlib import Path

from p7m_extractor.app.settings import Settings


def available() -> bool:
    """True when python-pkcs11 and pyHanko are installed in this environment."""
    try:
        import pkcs11  # noqa: F401
        from pyhanko.sign import pkcs11 as _p11  # noqa: F401
        return True
    except ImportError:
        return False


def resolve_module(settings: Settings) -> str:
    """Return the configured PKCS#11 .so path, falling back to P7M_PKCS11_MODULE."""
    configured = settings.get("pkcs11_module").strip()
    if configured:
        return configured
    return os.environ.get("P7M_PKCS11_MODULE", "").strip()


def sign_file(input_path: str | Path, output_path: str | Path, pin: str, module_path: str) -> str:
    """Sign input_path into a CAdES-BES .p7m envelope at output_path.
    Returns the signer's Common Name (CN). Safe to run on a worker thread."""
    import pkcs11
    from asn1crypto import x509
    from pkcs11 import Attribute, ObjectClass, TokenFlag
    from pyhanko.sign.pkcs11 import PKCS11Signer, open_pkcs11_session

    if not module_path or not os.path.isfile(module_path):
        raise FileNotFoundError(f"PKCS#11 driver not found: {module_path or '(none configured)'}")

    lib = pkcs11.lib(module_path)
    target_slot = None
    for idx, slot in enumerate(lib.get_slots()):
        try:
            tok = slot.get_token()
            if tok.flags & TokenFlag.USER_PIN_INITIALIZED:
                target_slot = idx
                break
        except pkcs11.PKCS11Error:
            continue

    if target_slot is None:
        raise RuntimeError("No smart card detected. Check that your reader and card are connected.")

    session = open_pkcs11_session(module_path, slot_no=target_slot, user_pin=pin)
    try:
        signing_cert_id = None
        signer_cn = "Signer"

        for obj in session.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE}):
            cert = x509.Certificate.load(obj[Attribute.VALUE])
            ku = cert.key_usage_value.native if cert.key_usage_value else set()
            if "non_repudiation" in ku:
                signing_cert_id = obj[Attribute.ID]
                signer_cn = cert.subject.native.get("common_name", "Signer")
                break

        if signing_cert_id is None:
            raise RuntimeError("No qualified signature (Non-Repudiation) certificate found on card.")

        signer = PKCS11Signer(
            pkcs11_session=session,
            cert_id=signing_cert_id,
            use_raw_mechanism=False,
        )

        payload = Path(input_path).read_bytes()
        signed_cms = signer.sign_general_data(
            payload,
            digest_algorithm="sha256",
            detached=False,
            use_cades=True,
        )
        Path(output_path).write_bytes(signed_cms.dump())
        return signer_cn
    finally:
        session.close()
