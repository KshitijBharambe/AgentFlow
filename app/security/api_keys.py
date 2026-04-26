from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

API_KEY_PREFIX = "afk_"
API_KEY_BYTES = 32
HASH_HEX_LENGTH = 64


@dataclass(frozen=True)
class IssuedKey:
    plaintext: str
    key_hash: str


def hash_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def generate_key() -> IssuedKey:
    plaintext = API_KEY_PREFIX + secrets.token_urlsafe(API_KEY_BYTES)
    return IssuedKey(plaintext=plaintext, key_hash=hash_key(plaintext))
