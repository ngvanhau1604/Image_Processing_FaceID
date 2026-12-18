import hashlib

from smartdoor.passwords import hash_password, verify_password


def test_existing_door_password_hash():
    salt = "existing-local-salt"
    digest = hashlib.pbkdf2_hmac("sha256", b"demo-password", salt.encode(), 600_000).hex()
    stored = f"pbkdf2_sha256$600000${salt}${digest}"
    assert verify_password("demo-password", stored)
    assert not verify_password("wrong-password", stored)


def test_new_passwords_have_random_salt_and_verify():
    first = hash_password("demo-password")
    second = hash_password("demo-password")
    assert first != second and first.startswith("pbkdf2_sha256$")
    assert verify_password("demo-password", first)
