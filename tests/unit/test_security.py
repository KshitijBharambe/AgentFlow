from __future__ import annotations

from app.security.api_keys import API_KEY_PREFIX, generate_key, hash_key


def test_generate_key_is_prefixed_and_hashable() -> None:
    issued = generate_key()
    assert issued.plaintext.startswith(API_KEY_PREFIX)
    assert issued.key_hash == hash_key(issued.plaintext)
    assert len(issued.key_hash) == 64


def test_hash_is_deterministic() -> None:
    assert hash_key("same") == hash_key("same")
    assert hash_key("a") != hash_key("b")
