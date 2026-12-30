"""
JwtService implementation for Infrastructure Security layer.

Handles encoding, decoding, signing, and verification of JSON Web Tokens.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from shared.kernel.value_objects import TenantId, UserId

REFRESH_TOKEN_LIFETIME = timedelta(days=7)


class JwtService:
    """Service providing JWT encoding and decoding capabilities using HMAC SHA-256."""

    ALGORITHM: str = "HS256"

    def __init__(self, secret_key: str, access_token_expire_minutes: int = 60) -> None:
        if not secret_key or not isinstance(secret_key, str):
            raise ValueError("JWT secret_key cannot be empty")

        self._secret_key = secret_key.encode()
        self._expire_minutes = access_token_expire_minutes

    def create_access_token(
        self,
        user_id: UserId,
        tenant_id: TenantId,
        role: str,
        expires_delta: timedelta | None = None,
        token_type: str = "access",
    ) -> str:
        """Generate a signed JWT token."""
        now = datetime.now(UTC)
        delta = expires_delta if expires_delta is not None else timedelta(minutes=self._expire_minutes)
        expire = now + delta

        payload = {
            "sub": str(user_id.value),
            "tenant_id": str(tenant_id.value),
            "role": role,
            "type": token_type,
            "iat": int(now.timestamp()),
            "exp": int(expire.timestamp()),
        }

        return self._encode_token(payload)

    def create_token_pair(
        self, user_id: str, tenant_id: str, role: str
    ) -> tuple[str, str, int]:
        """Generate (access_token, refresh_token, expires_in_seconds) satisfying TokenServicePort."""
        access_token = self.create_access_token(UserId(user_id), TenantId(tenant_id), role)
        refresh_token = self.create_access_token(
            UserId(user_id),
            TenantId(tenant_id),
            role,
            expires_delta=REFRESH_TOKEN_LIFETIME,
            token_type="refresh",
        )
        return access_token, refresh_token, self._expire_minutes * 60

    def verify_refresh_token(self, token: str) -> dict[str, str]:
        """Return the claims of a valid refresh token; raise ValueError for anything else."""
        return self._verify(token, "refresh")

    def verify_access_token(self, token: str) -> dict[str, str]:
        """Return the claims of a valid access token; raise ValueError for anything else."""
        return self._verify(token, "access")

    def decode_token(self, token: str) -> dict[str, Any]:
        """Return the payload of an unexpired token signed by this service, of either type.

        Raises:
            ValueError: If the token is not valid, however malformed it is.
        """
        parts = token.split(".") if isinstance(token, str) else []
        if len(parts) != 3:
            raise ValueError("Invalid JWT token format")
        header_b64, payload_b64, signature_b64 = parts

        # Compared as text: base64 decoding ignores foreign characters, so comparing
        # decoded bytes would accept many spellings of one signature.
        expected = self._sign(f"{header_b64}.{payload_b64}")
        if not hmac.compare_digest(expected.encode(), signature_b64.encode()):
            raise ValueError("Invalid JWT signature")

        if self._decode_part(header_b64).get("alg") != self.ALGORITHM:
            raise ValueError("Unexpected JWT algorithm")

        payload = self._decode_part(payload_b64)
        expires_at = payload.get("exp")
        if type(expires_at) is not int:
            raise ValueError("JWT token has no valid expiry")
        if datetime.now(UTC).timestamp() >= expires_at:
            raise ValueError("JWT token has expired")
        return payload

    def _verify(self, token: str, expected_type: str) -> dict[str, str]:
        payload = self.decode_token(token)
        if payload.get("type") != expected_type:
            raise ValueError(f"Not a JWT {expected_type} token")

        claims = {name: payload.get(name) for name in ("sub", "tenant_id", "role", "type")}
        if not all(isinstance(value, str) and value for value in claims.values()):
            raise ValueError("JWT token is missing required claims")
        return claims  # type: ignore[return-value]

    def _encode_token(self, payload: dict[str, Any]) -> str:
        header = {"alg": self.ALGORITHM, "typ": "JWT"}
        signing_input = ".".join(
            self._base64url_encode(json.dumps(part).encode()) for part in (header, payload)
        )
        return f"{signing_input}.{self._sign(signing_input)}"

    def _sign(self, signing_input: str) -> str:
        digest = hmac.new(self._secret_key, signing_input.encode(), hashlib.sha256).digest()
        return self._base64url_encode(digest)

    @staticmethod
    def _decode_part(part: str) -> dict[str, Any]:
        padded = part + "=" * (-len(part) % 4)
        try:
            decoded = json.loads(base64.urlsafe_b64decode(padded.encode()))
        except RecursionError as err:
            raise ValueError("JWT token is nested too deeply") from err
        if not isinstance(decoded, dict):
            raise ValueError("JWT token parts must be JSON objects")
        return decoded

    @staticmethod
    def _base64url_encode(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")
