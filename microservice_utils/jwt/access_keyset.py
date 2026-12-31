"""
JWKS public keyset parsing and validation for JWT access token verification.

Supports EdDSA (OKP/Ed25519) and post-quantum ML-DSA-44 / ML-DSA-65
(RFC 9964 AKP) public keys, rejecting private JWK members, unsupported
algorithms, duplicate key IDs, and malformed key material.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
import typing

import jwt

from microservice_utils.jwt import mldsa

#: Supported JWS algorithms and the JWK members each requires.
SUPPORTED_KEY_TYPES: dict[str, dict[str, str]] = {
    "EdDSA": {"kty": "OKP", "crv": "Ed25519"},
    "ML-DSA-44": {"kty": mldsa.AKP_KEY_TYPE},
    "ML-DSA-65": {"kty": mldsa.AKP_KEY_TYPE},
}

# Ensure PyJWT knows ML-DSA algorithms before the first decode call.
mldsa.register_algorithms()

#: JWK members that hold private key material for any key type.
_PRIVATE_MEMBERS = frozenset({"d", "p", "q", "dp", "dq", "qi", "k", "priv"})


class KeysetError(ValueError):
    """Raised when a JWKS document is malformed or violates keyset policy."""


@dataclass(frozen=True)
class AccessKey:
    kid: str
    algorithm: str
    public_key: typing.Any


class _Refused(Exception):
    """Internal sentinel so KeysetError is raised with no chained exception."""


def _refuse(message: str) -> typing.NoReturn:
    raise _Refused(f"JWKS keyset error: {message}")


def _parse_key(entry: typing.Any, index: int) -> AccessKey:
    if not isinstance(entry, dict):
        _refuse(f"keys[{index}] is not a JSON object.")
    kid = entry.get("kid")
    if not isinstance(kid, str) or not kid:
        _refuse(f"keys[{index}] has no kid.")
    if _PRIVATE_MEMBERS.intersection(entry):
        _refuse(
            f"key {kid!r} holds private key material. The keyset is public: "
            "publish only the public half."
        )
    algorithm = entry.get("alg")
    if not isinstance(algorithm, str) or not algorithm:
        _refuse(f"key {kid!r} has no alg; each key must name its algorithm.")
    required = SUPPORTED_KEY_TYPES.get(algorithm)
    if required is None:
        _refuse(
            f"key {kid!r} names alg {algorithm!r}; supported: "
            f"{', '.join(sorted(SUPPORTED_KEY_TYPES))}."
        )
    for member, value in required.items():
        if entry.get(member) != value:
            _refuse(f"key {kid!r} is {algorithm}, so its {member} must be {value!r}.")
    if entry.get("use", "sig") != "sig":
        _refuse(f"key {kid!r} has use {entry.get('use')!r}; it must be 'sig'.")
    try:
        if algorithm in mldsa.PARAMETER_SETS:
            public_key = mldsa.public_key_from_jwk(entry, algorithm)
        else:
            public_key = jwt.PyJWK(entry, algorithm).key
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        _refuse(
            f"key {kid!r} is not a valid {algorithm} public key ({type(exc).__name__})."
        )
    return AccessKey(kid=kid, algorithm=algorithm, public_key=public_key)


def _parse(raw: str) -> dict[str, AccessKey]:
    try:
        decoded = json.loads(raw)
    except (ValueError, TypeError):
        _refuse('it is not valid JSON. It must be a JWKS document: {"keys": [...]}.')
    entries = decoded.get("keys") if isinstance(decoded, dict) else None
    if not isinstance(entries, list) or not entries:
        _refuse('it must be a JWKS document with a non-empty "keys" list.')

    keys: dict[str, AccessKey] = {}
    for index, entry in enumerate(entries):
        key = _parse_key(entry, index)
        if key.kid in keys:
            _refuse(f"kid {key.kid!r} appears twice.")
        keys[key.kid] = key
    return keys


def parse_keyset(raw: str) -> dict[str, AccessKey]:
    """Parse a JWKS JSON document of public signing keys indexed by ``kid``.

    Raises ``KeysetError`` with no chained exception on any validation failure
    so raw JSON or key material never appears in chained tracebacks.
    """
    try:
        return _parse(raw)
    except _Refused as refused:
        message = str(refused)
    raise KeysetError(message) from None


@lru_cache(maxsize=4)
def cached_keyset(raw: str) -> typing.Mapping[str, AccessKey]:
    """Return a cached keyset mapping for ``raw``, or ``{}`` when empty."""
    return parse_keyset(raw) if raw else {}
