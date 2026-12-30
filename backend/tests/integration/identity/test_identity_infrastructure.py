"""
Integration tests for Identity Infrastructure security implementations.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta

import pytest
from identity.domain.value_objects.password_hash import PasswordHash
from identity.infrastructure.security.jwt_service import JwtService
from identity.infrastructure.security.password_hasher import PBKDF2PasswordHasher
from shared.kernel.value_objects import TenantId, UserId

SECRET = "test-key-123"
CLAIMS = {"sub": "usr-100", "tenant_id": "tenant-200", "role": "ADMIN", "type": "access"}


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def sign(header: bytes, payload: bytes, secret: str = SECRET) -> str:
    """Build a correctly signed token out of arbitrary header and payload bytes."""
    body = f"{b64(header)}.{b64(payload)}"
    return f"{body}.{b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())}"


def token(secret: str = SECRET, header: object = None, **changes: object) -> str:
    payload = {**CLAIMS, "exp": int(time.time()) + 60, **changes}
    payload = {key: value for key, value in payload.items() if value is not ...}
    return sign(
        json.dumps(header or {"alg": "HS256", "typ": "JWT"}).encode(),
        json.dumps(payload).encode(),
        secret,
    )


class TestPasswordHasher:
    hasher = PBKDF2PasswordHasher()

    def test_round_trip_uses_owasp_iterations(self) -> None:
        hashed = self.hasher.hash("my_secret_password")
        algorithm, iterations, *_ = hashed.split("$")
        assert (algorithm, int(iterations)) == ("pbkdf2_sha256", 600_000)

        stored = PasswordHash.create(hashed)
        assert stored.algorithm == "pbkdf2_sha256"
        assert self.hasher.verify("my_secret_password", stored)
        assert not self.hasher.verify("wrong_password", stored)

    def test_verifies_old_hashes_by_their_stored_iterations(self) -> None:
        salt = b"0123456789abcdef"
        digest = hashlib.pbkdf2_hmac("sha256", b"old password", salt, 100_000)
        old = f"pbkdf2_sha256$100000${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"
        assert self.hasher.verify("old password", PasswordHash(old))
        assert not self.hasher.verify("other password", PasswordHash(old))

    def test_decoy_costs_as_much_as_a_new_hash_and_never_matches(self) -> None:
        decoy = self.hasher.decoy()
        assert decoy.hash_value.split("$")[1] == str(self.hasher.ITERATIONS)
        assert not self.hasher.verify("anything", decoy)

    @pytest.mark.parametrize("stored", ["x", "a$b$c$d", "pbkdf2_sha256$x$y$z", "pbkdf2_sha256$1$é$z"])
    def test_corrupt_stored_hash_is_a_mismatch(self, stored: str) -> None:
        assert not self.hasher.verify("anything", PasswordHash(stored))


class TestJwtService:
    service = JwtService(secret_key=SECRET, access_token_expire_minutes=15)

    def test_secret_is_required(self) -> None:
        with pytest.raises(TypeError):
            JwtService()  # type: ignore[call-arg]
        with pytest.raises(ValueError):
            JwtService(secret_key="")

    def test_issue_and_verify(self) -> None:
        access, refresh, expires_in = self.service.create_token_pair(
            user_id="usr-100", tenant_id="tenant-200", role="ADMIN"
        )
        assert expires_in == 900
        assert self.service.verify_access_token(access) == CLAIMS
        assert self.service.verify_refresh_token(refresh) == {**CLAIMS, "type": "refresh"}

    def test_token_types_are_not_interchangeable(self) -> None:
        access, refresh, _ = self.service.create_token_pair("usr-100", "tenant-200", "ADMIN")
        with pytest.raises(ValueError):
            self.service.verify_access_token(refresh)
        with pytest.raises(ValueError):
            self.service.verify_refresh_token(access)

    def test_expired_token(self) -> None:
        expired = self.service.create_access_token(
            UserId("u"), TenantId("t"), "ADMIN", expires_delta=timedelta(seconds=-1)
        )
        with pytest.raises(ValueError, match="expired"):
            self.service.verify_access_token(expired)

    def test_hand_built_token_is_accepted_so_the_rejections_below_mean_something(self) -> None:
        assert self.service.verify_access_token(token()) == CLAIMS

    @pytest.mark.parametrize(
        "bad",
        [
            None,
            42,
            b"a.b.c",
            "",
            "..",
            "a.b",
            "a.b.c",
            "a.b.c.d",
            "é.é.é",
            "\ud800.\ud800.\ud800",
            "%%%.%%%.%%%",
            token(secret="another-secret"),
            token() + "=",
            token() + "!",
            token(header={"alg": "none"}),
            token(header={"alg": "HS512"}),
            token(header={"typ": "JWT"}),
            token(header=["HS256"]),
            token(exp=...),
            token(exp="soon"),
            token(exp=True),
            token(exp=None),
            token(type=...),
            token(sub=...),
            token(sub=""),
            token(sub=7),
            token(tenant_id=None),
            sign(b'{"alg":"HS256"}', b"not json"),
            sign(b'{"alg":"HS256"}', b"[]"),
            sign(b'{"alg":"HS256"}', b"null"),
            sign(b'{"alg":"HS256"}', b"\xff\xfe"),
            sign(b'{"alg":"HS256"}', b"[" * 200_000),
            sign(b"not json", b"{}"),
        ],
        ids=lambda bad: ascii(bad)[:30],
    )
    def test_anything_malformed_raises_value_error(self, bad: object) -> None:
        with pytest.raises(ValueError):
            self.service.verify_access_token(bad)  # type: ignore[arg-type]

    def test_tampered_payload(self) -> None:
        header, _, signature = token().split(".")
        forged = b64(json.dumps({**CLAIMS, "role": "OWNER", "exp": 9_999_999_999}).encode())
        with pytest.raises(ValueError, match="signature"):
            self.service.verify_access_token(f"{header}.{forged}.{signature}")
