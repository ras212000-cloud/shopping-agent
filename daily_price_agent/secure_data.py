"""Shared AES-256-GCM envelope (WebCrypto-compatible) for the shopping data.

Used by:
  - build_shopping_page.py   (encrypts the snapshot embedded in the public page)
  - secure_watchlist.py      (encrypts the watchlist committed to a public repo)

Envelope:
  {"v":1,"kdf":"PBKDF2-SHA256","iter":200000,"salt":<b64>,"iv":<b64>,"ct":<b64>}
The browser derives the same key with PBKDF2 and decrypts with AES-GCM.
"""
from __future__ import annotations

import base64
import os

KDF_ITERATIONS = 200_000
MIN_PASSPHRASE = 8


def _require_crypto():
    try:
        from cryptography.hazmat.primitives import hashes  # noqa: F401
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC  # noqa: F401
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "The 'cryptography' package is required for encryption. "
            "Run: pip install -r requirements.txt"
        ) from exc


def b64e(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def encrypt_bytes(plain: bytes, passphrase: str, iterations: int = KDF_ITERATIONS) -> dict:
    """Encrypt bytes; returns the JSON-serialisable envelope."""
    _require_crypto()
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    if not passphrase:
        raise ValueError("passphrase is empty")
    salt, iv = os.urandom(16), os.urandom(12)
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    key = kdf.derive(passphrase.encode("utf-8"))
    ciphertext = AESGCM(key).encrypt(iv, plain, None)
    return {
        "v": 1,
        "kdf": "PBKDF2-SHA256",
        "iter": iterations,
        "salt": b64e(salt),
        "iv": b64e(iv),
        "ct": b64e(ciphertext),
    }


def decrypt_bytes(blob: dict, passphrase: str) -> bytes:
    """Decrypt an envelope; raises ValueError on a wrong passphrase/corrupt data."""
    _require_crypto()
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from cryptography.exceptions import InvalidTag

    if blob.get("v") != 1 or blob.get("kdf") != "PBKDF2-SHA256":
        raise ValueError("unsupported encrypted file format")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32,
        salt=b64d(blob["salt"]), iterations=int(blob["iter"]),
    )
    key = kdf.derive(passphrase.encode("utf-8"))
    try:
        return AESGCM(key).decrypt(b64d(blob["iv"]), b64d(blob["ct"]), None)
    except InvalidTag as exc:
        raise ValueError("wrong passphrase (or corrupt file)") from exc
