from base64 import urlsafe_b64encode
from datetime import timedelta
from typing import final

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


@final
class DecryptionError(Exception):
    """Report a value that is forged, too old, or encrypted with an unknown key."""


@final
class Cipher:
    """Encrypt text with the first key and decrypt it with any of them."""

    def __init__(self, purpose: str, *keys: str) -> None:
        # Separate derived keys: a login cookie is never accepted as stored tokens.
        def derive(key: str) -> Fernet:
            hkdf = HKDF(SHA256(), length=32, salt=None, info=purpose.encode())
            return Fernet(urlsafe_b64encode(hkdf.derive(bytes.fromhex(key))))

        self._fernet = MultiFernet([derive(key) for key in keys])

    def encrypt(self, text: str) -> str:
        """Return an authenticated ciphertext."""
        return self._fernet.encrypt(text.encode()).decode()

    def decrypt(self, token: str, max_age: timedelta | None = None) -> str:
        """Return the text of a ciphertext that is not older than `max_age`."""
        ttl = None if max_age is None else int(max_age.total_seconds())
        try:
            return self._fernet.decrypt(token.encode(), ttl).decode()
        except InvalidToken as exc:
            raise DecryptionError from exc
