"""Offline tests for the Exness request signing (exness_client.py).

Uses the documented RFC 8032 test vector from the Exness API portal
(code-examples page): the same inputs must always produce the same
EXN-DATA and EXN-SIGN because Ed25519 signatures are deterministic.

Run:  python -m pytest test_signing.py -v
  or: python test_signing.py
"""
import sys

sys.path.insert(0, ".")
from exness_client import (EMPTY_BODY_HASH, build_signed_headers,
                           load_signing_key, new_idempotency_key)

# Documented test vector (synthetic key, NOT a credential).
TEST_KEY_HEX = (
    "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
    "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
)
EXPECTED_DATA = (
    "eyJhcGlfa2V5IjoiZXhuc2stc3ludGhldGljLWV4YW1wbGUiLCJpZGVtcG90ZW5j"
    "eV9rZXkiOiIiLCJ0aW1lc3RhbXAiOjE3NzM2NTYwNzAxMjMsInNpZ25fdmVyc2l"
    "vbiI6MSwibWV0aG9kIjoiR0VUIiwicGF0aCI6Ii92MS90cmFkaW5nL2FjY2Vzcy"
    "1wb2ludD9hY2NvdW50X2lkPTEyMzQ1NiIsImJvZHlfaGFzaCI6IjQ3REVRcGo4S"
    "EJTYS1fVEltVy01SkNldVFlUmttNU5NcEpXWkczaFN1RlUifQ"
)
# NOTE: the portal page prints this EXN-DATA with a typo
# ("idempotence_key"), but its expected EXN-SIGN below was computed
# over the correct payload, and our signature matches it exactly.
EXPECTED_SIGN = (
    "l-H_Acia8YoTjKFMg-3fon3NOEX8TalNVA7c01DQ9dHb7pVBJC4y06qC-DbpE"
    "Tzh1KToiOprqEV6uzN3t69ICQ"
)


def test_signing_test_vector():
    key = load_signing_key(TEST_KEY_HEX)
    headers = build_signed_headers(
        "exnsk-synthetic-example", key, "GET",
        "/v1/trading/access-point?account_id=123456",
        body=b"", idempotency_key="",
        timestamp_ms=1773656070123)
    assert headers["EXN-API-KEY"] == "exnsk-synthetic-example"
    assert headers["EXN-IDEMPOTENCY-KEY"] == ""
    assert headers["EXN-TIMESTAMP"] == "1773656070123"
    assert headers["EXN-SIGN-VERSION"] == "1"
    assert headers["EXN-DATA"] == EXPECTED_DATA, "payload mismatch"
    assert headers["EXN-SIGN"] == EXPECTED_SIGN, "signature mismatch"
    print("PASS signing test vector (RFC 8032)")


def test_empty_body_hash():
    assert EMPTY_BODY_HASH == "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"
    print("PASS empty body hash")


def test_bad_key_rejected():
    for bad in ("", "abcd", "zz" * 64, "00" * 64):
        try:
            load_signing_key(bad)
        except ValueError:
            continue
        raise AssertionError(f"bad key accepted: {bad!r}")
    print("PASS bad keys rejected")


def test_pem_key_roundtrip():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
    )
    fresh = Ed25519PrivateKey.generate()
    pem = fresh.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()
    loaded = load_signing_key(pem)
    assert loaded.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption()) == fresh.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption())
    print("PASS PEM key roundtrip")


def test_idempotency_key_format():
    import re
    k = new_idempotency_key("open-position")
    assert 5 <= len(k) <= 128
    assert re.fullmatch(r"[A-Za-z0-9._~-]+", k)
    assert new_idempotency_key("open-position") != k
    print("PASS idempotency key format")


TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} signing tests passed.")
