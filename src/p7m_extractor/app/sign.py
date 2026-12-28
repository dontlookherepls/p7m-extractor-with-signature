"""Digital signature creation (CAdES-BES .p7m) via a PKCS#11 smart card."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from importlib.machinery import PathFinder

from pathlib import Path

from p7m_extractor.app.settings import Settings


@dataclass(frozen=True)
class SignOutcome:
    input_path: Path
    output_path: Path | None
    error: str | None = None  # None = signed, "exists" = skipped, else error message


def _module_exists(dotted_name: str) -> bool:
    """True if dotted_name can be found without executing its __init__.py files."""
    parts = dotted_name.split(".")
    search_path = None
    for idx, part in enumerate(parts):
        full = ".".join(parts[: idx + 1])
        if full in sys.modules:
            mod = sys.modules[full]
            if mod is None:
                return False
            if idx == len(parts) - 1:
                return True
            search_path = getattr(mod, "__path__", None)
            if not search_path:
                return False
            continue
        spec = PathFinder.find_spec(part, search_path)
        if spec is None:
            return False
        if idx < len(parts) - 1:
            search_path = spec.submodule_search_locations
            if not search_path:
                return False
    return True


@lru_cache(maxsize=1)
def available() -> bool:
    """True when python-pkcs11 and pyHanko are installed in this environment."""
    return _module_exists("pkcs11") and _module_exists("pyhanko.sign.pkcs11")


def format_error(exc: BaseException) -> str:
    """Return a non-empty error string (python-pkcs11 errors often have empty str())."""
    text = str(exc).strip()
    return text if text else type(exc).__name__


def resolve_module(settings: Settings) -> str:
    """Return the configured PKCS#11 .so path, falling back to P7M_PKCS11_MODULE."""
    configured = settings.get("pkcs11_module").strip()
    if configured:
        return configured
    return os.environ.get("P7M_PKCS11_MODULE", "").strip()


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _pick_signing_cert(session, *, now: datetime | None = None):
    """Return (cert_id, common_name) for a currently valid Non-Repudiation cert."""
    from asn1crypto import x509
    from pkcs11 import Attribute, ObjectClass

    check_time = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    found_inactive = False

    for obj in session.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE}):
        cert = x509.Certificate.load(obj[Attribute.VALUE])
        ku = cert.key_usage_value.native if cert.key_usage_value else set()
        if "non_repudiation" not in ku:
            continue
        not_before = _as_utc(cert.not_valid_before)
        not_after = _as_utc(cert.not_valid_after)
        if not (not_before <= check_time <= not_after):
            found_inactive = True
            continue
        return obj[Attribute.ID], cert.subject.native.get("common_name", "Signer")

    if found_inactive:
        raise RuntimeError(
            "Found a qualified signature (Non-Repudiation) certificate on card, "
            "but it is expired or not yet valid."
        )
    raise RuntimeError("No qualified signature (Non-Repudiation) certificate found on card.")


def _open_signer(pin: str, module_path: str):
    """Open a PKCS#11 session once and return (session, PKCS11Signer, signer_cn)."""
    import pkcs11
    from pkcs11 import TokenFlag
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
        signing_cert_id, signer_cn = _pick_signing_cert(session)

        signer = PKCS11Signer(
            pkcs11_session=session,
            cert_id=signing_cert_id,
            use_raw_mechanism=False,
        )
        return session, signer, signer_cn
    except Exception:
        session.close()
        raise


def _sign_one(signer, input_path: Path, output_path: Path) -> None:
    payload = input_path.read_bytes()
    signed_cms = signer.sign_general_data(
        payload,
        digest_algorithm="sha256",
        detached=False,
        use_cades=True,
    )
    data = signed_cms.dump()
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        dir=output_path.parent,
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, output_path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def sign_file(
    input_path: str | Path,
    output_path: str | Path,
    pin: str,
    module_path: str,
    *,
    overwrite: bool = True,
) -> str:
    """Sign input_path into a CAdES-BES .p7m envelope at output_path.
    Returns the signer's Common Name (CN). Safe to run on a worker thread."""
    src = Path(input_path)
    dest = Path(output_path)
    if not overwrite and dest.exists():
        raise FileExistsError(str(dest))

    session, signer, signer_cn = _open_signer(pin, module_path)
    try:
        _sign_one(signer, src, dest)
        return signer_cn
    finally:
        session.close()


def sign_files(
    input_paths: Sequence[str | Path],
    pin: str,
    module_path: str,
    *,
    output_dir: str | Path | None = None,
    overwrite: bool = False,
    cancel_event: threading.Event | None = None,
    on_item_start: Callable[[int, Path], None] | None = None,
    on_item_done: Callable[[int, SignOutcome], None] | None = None,
) -> tuple[str, list[SignOutcome]]:
    """Open one PKCS#11 session and sign all input_paths sequentially into .p7m files.
    Returns (signer_cn, outcomes). Safe to run on a worker thread."""
    if not input_paths:
        return "", []

    session, signer, signer_cn = _open_signer(pin, module_path)
    outcomes: list[SignOutcome] = []
    out_base = Path(output_dir) if output_dir is not None else None

    try:
        for idx, raw_path in enumerate(input_paths):
            src = Path(raw_path)
            if cancel_event is not None and cancel_event.is_set():
                outcome = SignOutcome(src, None, "Cancelled")
                outcomes.append(outcome)
                if on_item_done is not None:
                    on_item_done(idx, outcome)
                continue

            if on_item_start is not None:
                on_item_start(idx, src)

            target_dir = out_base if out_base is not None else src.parent
            dest = target_dir / f"{src.name}.p7m"

            if not overwrite and dest.exists():
                outcome = SignOutcome(src, None, "exists")
            else:
                try:
                    _sign_one(signer, src, dest)
                    outcome = SignOutcome(src, dest, None)
                except Exception as exc:
                    outcome = SignOutcome(src, None, format_error(exc))

            outcomes.append(outcome)
            if on_item_done is not None:
                on_item_done(idx, outcome)

        return signer_cn, outcomes
    finally:
        session.close()
