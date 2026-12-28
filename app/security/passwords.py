"""Password hashing with scrypt from the standard library."""
import base64
import hashlib
import hmac
import secrets

_N, _R, _P = 2**14, 8, 1  # 16 MB of memory per attempt


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _derive(password, salt, _N, _R, _P)
    encoded = [base64.urlsafe_b64encode(v).decode() for v in (salt, digest)]
    return f"scrypt:{_N}:{_R}:{_P}:{encoded[0]}:{encoded[1]}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split(":")
        if scheme != "scrypt":
            return False
        actual = _derive(password, base64.urlsafe_b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(actual, base64.urlsafe_b64decode(digest))
    except ValueError:
        return False
