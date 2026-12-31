"""JWT access token verification and JWKS keyset utilities (EdDSA & ML-DSA)."""

from microservice_utils.jwt.access_keyset import (
    SUPPORTED_KEY_TYPES,
    AccessKey,
    KeysetError,
    cached_keyset,
    parse_keyset,
)
from microservice_utils.jwt.mldsa import (
    AKP_KEY_TYPE,
    PARAMETER_SETS,
    MLDSAAlgorithm,
    ParameterSet,
    public_key_from_jwk,
    register_algorithms,
)
from microservice_utils.jwt.verifier import (
    NotAnAccessTokenError,
    UnknownKeyError,
    UnreadableTokenHeaderError,
    UnsupportedTokenAlgorithmError,
    VerifiedToken,
    unverified_header,
    verify_access_token,
)

__all__ = [
    "AKP_KEY_TYPE",
    "AccessKey",
    "KeysetError",
    "MLDSAAlgorithm",
    "NotAnAccessTokenError",
    "PARAMETER_SETS",
    "ParameterSet",
    "SUPPORTED_KEY_TYPES",
    "UnknownKeyError",
    "UnreadableTokenHeaderError",
    "UnsupportedTokenAlgorithmError",
    "VerifiedToken",
    "cached_keyset",
    "parse_keyset",
    "public_key_from_jwk",
    "register_algorithms",
    "unverified_header",
    "verify_access_token",
]
