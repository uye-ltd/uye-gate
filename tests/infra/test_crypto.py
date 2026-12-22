from datetime import timedelta

import pytest

from app.infra.crypto import Cipher, DecryptionError

OLD, NEW = "ab" * 32, "cd" * 32


def test_values_are_encrypted_and_authenticated() -> None:
    cipher = Cipher("tokens", NEW)
    sealed = cipher.encrypt("secret")

    assert "secret" not in sealed
    assert sealed != cipher.encrypt("secret")
    assert cipher.decrypt(sealed) == "secret"
    for value in (sealed[:-8], sealed[:20] + "A" + sealed[21:], "", "ü"):
        with pytest.raises(DecryptionError):
            cipher.decrypt(value)


def test_the_previous_key_still_decrypts_during_a_rotation() -> None:
    before, during, after = (
        Cipher("tokens", OLD),
        Cipher("tokens", NEW, OLD),
        Cipher("tokens", NEW),
    )

    assert during.decrypt(before.encrypt("secret")) == "secret"
    assert after.decrypt(during.encrypt("secret")) == "secret"
    with pytest.raises(DecryptionError):
        after.decrypt(before.encrypt("secret"))


def test_purposes_are_separate() -> None:
    with pytest.raises(DecryptionError):
        Cipher("tokens", NEW).decrypt(Cipher("login", NEW).encrypt("secret"))


def test_old_values_expire(monkeypatch: pytest.MonkeyPatch) -> None:
    cipher = Cipher("login", NEW)
    with monkeypatch.context() as patch:
        patch.setattr("time.time", lambda: 1000)
        sealed = cipher.encrypt("secret")

    assert cipher.decrypt(sealed) == "secret"
    with pytest.raises(DecryptionError):
        cipher.decrypt(sealed, timedelta(minutes=30))
