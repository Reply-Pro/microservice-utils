"""
Strict ``kid``-pinned JWT access token verification.

Verifies JWT access tokens against a parsed JWKS mapping of ``AccessKey``
objects, pinning the verification algorithm to the key's declared algorithm
and requiring ``token_type == "access"``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import typing

import jwt
from jwt.exceptions import DecodeError, InvalidAlgorithmError, InvalidTokenError

from microservice_utils.jwt import mldsa
from microservice_utils.jwt.access_keyset import AccessKey

mldsa.register_algorithms()


class UnreadableTokenHeaderError(DecodeError):
    """The token header could not be parsed or has an invalid ``kid`` type."""


class UnknownKeyError(InvalidTokenError):
    """The keyset is empty, or the token's ``kid`` is missing or unknown."""


class UnsupportedTokenAlgorithmError(InvalidAlgorithmError):
    """The token header's ``alg`` does not match the key's pinned algorithm."""


class NotAnAccessTokenError(InvalidTokenError):
    """The token signature is valid, but ``token_type`` is not ``"access"``."""


@dataclass(frozen=True)
class VerifiedToken:
    """Result of verifying a JWT access token."""

    payload: dict[str, typing.Any]
    kid: str
    algorithm: str


def unverified_header(token: str | bytes) -> dict[str, typing.Any]:
    """Return the unverified JWS header dictionary of ``token``.

    Raises ``UnreadableTokenHeaderError`` if the header cannot be decoded.
    """
    try:
        header = jwt.get_unverified_header(token)
    except (InvalidTokenError, TypeError, ValueError):
        raise UnreadableTokenHeaderError("Token header is unreadable.") from None
    if not isinstance(header, dict):
        raise UnreadableTokenHeaderError("Token header is unreadable.")
    return header


def verify_access_token(
    token: str | bytes,
    keyset: typing.Mapping[str, AccessKey],
    *,
    require_claims: typing.Iterable[str] = ("exp",),
    audience: str | typing.Sequence[str] | None = None,
    issuer: str | typing.Sequence[str] | None = None,
    leeway: float | timedelta = 0,
) -> VerifiedToken:
    """Verify a signed JWT access token against ``keyset`` by ``kid``.

    1. Parses the unverified header (raising ``UnreadableTokenHeaderError`` if
       malformed or if ``kid`` is present and not a string).
    2. Looks up ``kid`` in ``keyset`` (raising ``UnknownKeyError`` if the
       keyset is empty, ``kid`` is missing, or ``kid`` is not found).
    3. Pins ``alg`` to ``key.algorithm`` (raising
       ``UnsupportedTokenAlgorithmError`` if the header ``alg`` differs).
    4. Verifies signature and standard claims via ``jwt.decode`` with
       ``algorithms=[key.algorithm]``, optional ``audience`` and ``issuer``,
       and ``require_claims`` (defaulting to ``("exp",)``; pass ``()`` to opt
       out explicitly).
    5. Requires ``payload.get("token_type") == "access"`` (raising
       ``NotAnAccessTokenError`` otherwise).
    """
    header = unverified_header(token)

    kid = header.get("kid")
    if kid is not None and not isinstance(kid, str):
        raise UnreadableTokenHeaderError("Token header kid must be a string.")
    if not kid or not keyset:
        raise UnknownKeyError("Unknown signing key.")
    key = keyset.get(kid)
    if key is None:
        raise UnknownKeyError("Unknown signing key.")

    alg = header.get("alg")
    if alg != key.algorithm:
        raise UnsupportedTokenAlgorithmError(
            f"Token algorithm does not match key {kid!r}."
        )

    required = list(require_claims)
    options = {"require": required} if required else None
    payload = jwt.decode(
        token,
        key.public_key,
        algorithms=[key.algorithm],
        audience=audience,
        issuer=issuer,
        options=options,
        leeway=leeway,
    )
    if not isinstance(payload, dict) or payload.get("token_type") != "access":
        raise NotAnAccessTokenError("Token is not an access token.")

    return VerifiedToken(payload=payload, kid=key.kid, algorithm=key.algorithm)
