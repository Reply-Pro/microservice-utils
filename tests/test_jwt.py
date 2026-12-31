"""Tests for microservice_utils.jwt (ML-DSA, JWKS keyset parsing, and verification)."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json

from cryptography.hazmat.backends.openssl.backend import backend as openssl_backend
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa
import jwt
from jwt.exceptions import (
    DecodeError,
    ExpiredSignatureError,
    InvalidAlgorithmError,
    InvalidAudienceError,
    InvalidIssuerError,
    InvalidKeyError,
    InvalidSignatureError,
    InvalidTokenError,
    MissingRequiredClaimError,
)
import pytest

from microservice_utils.jwt import (
    AKP_KEY_TYPE,
    AccessKey,
    KeysetError,
    MLDSAAlgorithm,
    NotAnAccessTokenError,
    PARAMETER_SETS,
    UnknownKeyError,
    UnreadableTokenHeaderError,
    UnsupportedTokenAlgorithmError,
    VerifiedToken,
    cached_keyset,
    parse_keyset,
    public_key_from_jwk,
    register_algorithms,
    unverified_header,
    verify_access_token,
)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _ed25519_pair(kid: str = "ed-1"):
    private_key = ed25519.Ed25519PrivateKey.generate()
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    jwk = {
        "kty": "OKP",
        "crv": "Ed25519",
        "alg": "EdDSA",
        "use": "sig",
        "kid": kid,
        "x": _b64url(pub_bytes),
    }
    return private_key, pub_bytes, jwk


def _mldsa_pair(algorithm: str, kid: str = "pq-1"):
    params = PARAMETER_SETS[algorithm]
    private_key = params.private_class.generate()
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    jwk = {
        "kty": AKP_KEY_TYPE,
        "alg": algorithm,
        "use": "sig",
        "kid": kid,
        "pub": _b64url(pub_bytes),
    }
    return private_key, pub_bytes, jwk


def _jwks(*keys: dict) -> str:
    return json.dumps({"keys": list(keys)})


def _forge_hs256(header: dict, payload: dict, secret: bytes) -> str:
    h = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h}.{p}".encode("ascii")
    sig = hmac.new(secret, signing_input, hashlib.sha256).digest()
    return f"{h}.{p}.{_b64url(sig)}"


# ---------------------------------------------------------------------------
# ML-DSA algorithm & RFC 9964 AKP JWK tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("algorithm", ["ML-DSA-44", "ML-DSA-65", "ML-DSA-87"])
def test_mldsa_sign_and_verify_round_trip(algorithm: str):
    register_algorithms()
    private_key, _pub_bytes, jwk = _mldsa_pair(algorithm)
    public_key = public_key_from_jwk(jwk, algorithm)

    token = jwt.encode(
        {"sub": "user-1", "token_type": "access"},
        private_key,
        algorithm=algorithm,
        headers={"kid": jwk["kid"]},
    )
    decoded = jwt.decode(token, public_key, algorithms=[algorithm])
    assert decoded == {"sub": "user-1", "token_type": "access"}


@pytest.mark.parametrize("algorithm", ["ML-DSA-44", "ML-DSA-65", "ML-DSA-87"])
def test_mldsa_rejects_tampered_signature(algorithm: str):
    register_algorithms()
    private_key, _pub_bytes, jwk = _mldsa_pair(algorithm)
    public_key = public_key_from_jwk(jwk, algorithm)

    token = jwt.encode({"sub": "user-1"}, private_key, algorithm=algorithm)
    header_b64, payload_b64, sig_b64 = token.split(".")
    sig = bytearray(base64.urlsafe_b64decode(sig_b64 + "=" * (-len(sig_b64) % 4)))
    sig[0] ^= 0xFF
    tampered = f"{header_b64}.{payload_b64}.{_b64url(bytes(sig))}"

    with pytest.raises(InvalidSignatureError):
        jwt.decode(tampered, public_key, algorithms=[algorithm])


def test_mldsa_algorithm_rejects_wrong_parameter_set_and_raw_bytes():
    priv44, pub44_bytes, _ = _mldsa_pair("ML-DSA-44")
    priv65, _pub65_bytes, _ = _mldsa_pair("ML-DSA-65")
    alg44 = MLDSAAlgorithm("ML-DSA-44")

    with pytest.raises(InvalidKeyError):
        alg44.prepare_key(priv65)
    with pytest.raises(InvalidKeyError):
        alg44.prepare_key(priv65.public_key())
    with pytest.raises(InvalidKeyError):
        alg44.prepare_key(pub44_bytes)
    with pytest.raises(InvalidKeyError):
        alg44.prepare_key("-----BEGIN PUBLIC KEY-----\n...")
    with pytest.raises(InvalidKeyError):
        alg44.sign(b"msg", priv44.public_key())


def test_public_key_from_jwk_enforces_canonical_base64url_and_lengths():
    _, pub_bytes, jwk = _mldsa_pair("ML-DSA-44")

    # Padded base64url is rejected.
    padded = dict(jwk, pub=jwk["pub"] + "=")
    with pytest.raises(InvalidKeyError, match="not base64url"):
        public_key_from_jwk(padded, "ML-DSA-44")

    # Standard base64 ('+' or '/') is rejected.
    std_b64 = base64.b64encode(b"\xfb\xff\xfe" + pub_bytes[3:]).rstrip(b"=").decode()
    assert "+" in std_b64 or "/" in std_b64
    with pytest.raises(InvalidKeyError, match="not base64url"):
        public_key_from_jwk(dict(jwk, pub=std_b64), "ML-DSA-44")

    # Non-canonical trailing bits in last base64url char (1312 % 3 == 1).
    encoded = jwk["pub"]
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    last_idx = alphabet.index(encoded[-1])
    non_canonical = encoded[:-1] + alphabet[last_idx ^ 1]
    with pytest.raises(InvalidKeyError, match="not base64url"):
        public_key_from_jwk(dict(jwk, pub=non_canonical), "ML-DSA-44")

    # Wrong key length (e.g., ML-DSA-65 pub bytes under ML-DSA-44).
    _, pub65_bytes, _ = _mldsa_pair("ML-DSA-65")
    with pytest.raises(InvalidKeyError, match="1312 bytes"):
        public_key_from_jwk(dict(jwk, pub=_b64url(pub65_bytes)), "ML-DSA-44")

    # Wrong kty, wrong alg, or unknown algorithm.
    with pytest.raises(InvalidKeyError):
        public_key_from_jwk(dict(jwk, kty="OKP"), "ML-DSA-44")
    with pytest.raises(InvalidKeyError):
        public_key_from_jwk(dict(jwk, alg="ML-DSA-65"), "ML-DSA-44")
    with pytest.raises(InvalidKeyError):
        public_key_from_jwk(jwk, "RS256")


def test_mldsa_unsupported_backend_raises_invalid_key_and_keyset_error(monkeypatch):
    _, _, jwk = _mldsa_pair("ML-DSA-44", "pq-unsupported")
    raw_jwks = _jwks(jwk)
    cached_keyset.cache_clear()
    monkeypatch.setattr(openssl_backend, "mldsa_supported", lambda: False)

    with pytest.raises(InvalidKeyError, match="not supported"):
        public_key_from_jwk(jwk, "ML-DSA-44")

    with pytest.raises(KeysetError) as parse_exc:
        parse_keyset(raw_jwks)
    assert parse_exc.value.__cause__ is None

    with pytest.raises(KeysetError) as cached_exc:
        cached_keyset(raw_jwks)
    assert cached_exc.value.__cause__ is None


# ---------------------------------------------------------------------------
# Keyset parsing tests
# ---------------------------------------------------------------------------


def test_parse_keyset_accepts_eddsa_and_mldsa_keys():
    _, _, ed_jwk = _ed25519_pair("ed-1")
    _, _, pq44_jwk = _mldsa_pair("ML-DSA-44", "pq-44")
    _, _, pq65_jwk = _mldsa_pair("ML-DSA-65", "pq-65")

    keyset = parse_keyset(_jwks(ed_jwk, pq44_jwk, pq65_jwk))
    assert set(keyset) == {"ed-1", "pq-44", "pq-65"}
    assert keyset["ed-1"].algorithm == "EdDSA"
    assert keyset["pq-44"].algorithm == "ML-DSA-44"
    assert keyset["pq-65"].algorithm == "ML-DSA-65"
    assert isinstance(keyset["ed-1"], AccessKey)
    assert isinstance(keyset["pq-44"].public_key, mldsa.MLDSA44PublicKey)
    assert isinstance(keyset["pq-65"].public_key, mldsa.MLDSA65PublicKey)


@pytest.mark.parametrize("member", ["d", "p", "q", "dp", "dq", "qi", "k", "priv"])
def test_parse_keyset_rejects_private_key_members(member: str):
    _, _, ed_jwk = _ed25519_pair("ed-priv")
    secret_marker = "SUPER_SECRET_MATERIAL_DO_NOT_LEAK"
    ed_jwk[member] = secret_marker

    with pytest.raises(KeysetError, match="private key material") as exc_info:
        parse_keyset(_jwks(ed_jwk))
    assert exc_info.value.__cause__ is None
    assert secret_marker not in str(exc_info.value)


@pytest.mark.parametrize("bad_alg", ["HS256", "RS256", "ES256", "ML-DSA-87", "none"])
def test_parse_keyset_rejects_unsupported_algorithms(bad_alg: str):
    _, _, jwk = _ed25519_pair("k-bad-alg")
    jwk["alg"] = bad_alg
    with pytest.raises(KeysetError, match="supported"):
        parse_keyset(_jwks(jwk))


def test_parse_keyset_rejects_malformed_documents_without_chaining():
    _, _, ed_jwk = _ed25519_pair("dup")
    cases = [
        "",
        "not json at all",
        "{}",
        json.dumps({"keys": []}),
        json.dumps({"keys": ["not-an-object"]}),
        _jwks({k: v for k, v in ed_jwk.items() if k != "kid"}),
        _jwks(dict(ed_jwk, kid=123)),
        _jwks(dict(ed_jwk, use="enc")),
        _jwks(ed_jwk, ed_jwk),
        _jwks(dict(ed_jwk, crv="Ed448")),
    ]
    for raw in cases:
        with pytest.raises(KeysetError) as exc_info:
            parse_keyset(raw)
        assert exc_info.value.__cause__ is None


def test_cached_keyset_returns_empty_mapping_when_empty():
    assert cached_keyset("") == {}


# ---------------------------------------------------------------------------
# Token verification tests
# ---------------------------------------------------------------------------


def test_exception_hierarchy_preserves_pyjwt_bases():
    assert issubclass(UnreadableTokenHeaderError, DecodeError)
    assert issubclass(UnreadableTokenHeaderError, InvalidTokenError)
    assert issubclass(UnknownKeyError, InvalidTokenError)
    assert issubclass(UnsupportedTokenAlgorithmError, InvalidAlgorithmError)
    assert issubclass(UnsupportedTokenAlgorithmError, InvalidTokenError)
    assert issubclass(NotAnAccessTokenError, InvalidTokenError)


def test_unverified_header_returns_dict_or_raises_unreadable():
    priv, _, jwk = _ed25519_pair("ed-h")
    token = jwt.encode(
        {"token_type": "access"}, priv, algorithm="EdDSA", headers={"kid": "ed-h"}
    )
    assert unverified_header(token) == {"alg": "EdDSA", "typ": "JWT", "kid": "ed-h"}

    for bad in ("not-a-jwt", "a.b.c", "", "!!!.!!!.!!!"):
        with pytest.raises(UnreadableTokenHeaderError):
            unverified_header(bad)


@pytest.mark.parametrize("algorithm", ["EdDSA", "ML-DSA-44", "ML-DSA-65"])
def test_verify_access_token_succeeds_for_supported_algorithms(algorithm: str):
    if algorithm == "EdDSA":
        priv, _, jwk = _ed25519_pair("k-1")
    else:
        priv, _, jwk = _mldsa_pair(algorithm, "k-1")
    keyset = parse_keyset(_jwks(jwk))
    exp = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
    token = jwt.encode(
        {"sub": "u-1", "token_type": "access", "exp": exp},
        priv,
        algorithm=algorithm,
        headers={"kid": "k-1"},
    )

    verified = verify_access_token(token, keyset, require_claims=("exp",))
    assert verified == VerifiedToken(
        payload={"sub": "u-1", "token_type": "access", "exp": exp},
        kid="k-1",
        algorithm=algorithm,
    )


def test_verify_access_token_rejects_hs256_public_key_confusion():
    _, ed_pub_bytes, ed_jwk = _ed25519_pair("ed-1")
    _, pq_pub_bytes, pq_jwk = _mldsa_pair("ML-DSA-44", "pq-1")
    keyset = parse_keyset(_jwks(ed_jwk, pq_jwk))

    for kid, secret in (("ed-1", ed_pub_bytes), ("pq-1", pq_pub_bytes)):
        forged = _forge_hs256(
            {"alg": "HS256", "typ": "JWT", "kid": kid},
            {"sub": "attacker", "token_type": "access"},
            secret,
        )
        with pytest.raises(UnsupportedTokenAlgorithmError):
            verify_access_token(forged, keyset)


def test_verify_access_token_rejects_cross_algorithm_mismatch():
    ed_priv, _, ed_jwk = _ed25519_pair("ed-1")
    _, _, pq_jwk = _mldsa_pair("ML-DSA-44", "pq-1")
    keyset = parse_keyset(_jwks(ed_jwk, pq_jwk))

    # Signed with EdDSA, but claims the ML-DSA-44 kid.
    token = jwt.encode(
        {"sub": "u-1", "token_type": "access"},
        ed_priv,
        algorithm="EdDSA",
        headers={"kid": "pq-1"},
    )
    with pytest.raises(UnsupportedTokenAlgorithmError):
        verify_access_token(token, keyset)


@pytest.mark.parametrize("bad_kid", [123, ["ed-1"], {"kid": "ed-1"}, True])
def test_verify_access_token_rejects_non_string_kid(bad_kid):
    _, _, ed_jwk = _ed25519_pair("ed-1")
    keyset = parse_keyset(_jwks(ed_jwk))
    token = _forge_hs256(
        {"alg": "EdDSA", "typ": "JWT", "kid": bad_kid},
        {"sub": "u-1", "token_type": "access"},
        b"unused",
    )
    with pytest.raises(UnreadableTokenHeaderError):
        verify_access_token(token, keyset)


def test_verify_access_token_rejects_empty_keyset_missing_kid_and_unknown_kid():
    ed_priv, _, ed_jwk = _ed25519_pair("ed-1")
    keyset = parse_keyset(_jwks(ed_jwk))

    valid_token = jwt.encode(
        {"sub": "u-1", "token_type": "access"},
        ed_priv,
        algorithm="EdDSA",
        headers={"kid": "ed-1"},
    )
    with pytest.raises(UnknownKeyError):
        verify_access_token(valid_token, {})

    no_kid = jwt.encode(
        {"sub": "u-1", "token_type": "access"}, ed_priv, algorithm="EdDSA"
    )
    with pytest.raises(UnknownKeyError):
        verify_access_token(no_kid, keyset)

    unknown_kid = jwt.encode(
        {"sub": "u-1", "token_type": "access"},
        ed_priv,
        algorithm="EdDSA",
        headers={"kid": "ed-missing"},
    )
    with pytest.raises(UnknownKeyError):
        verify_access_token(unknown_kid, keyset)


@pytest.mark.parametrize("token_type", ["refresh", "", None, 123])
def test_verify_access_token_rejects_non_access_token_type(token_type):
    ed_priv, _, ed_jwk = _ed25519_pair("ed-1")
    keyset = parse_keyset(_jwks(ed_jwk))
    exp = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
    payload = {"sub": "u-1", "exp": exp}
    if token_type is not None:
        payload["token_type"] = token_type
    token = jwt.encode(payload, ed_priv, algorithm="EdDSA", headers={"kid": "ed-1"})

    with pytest.raises(NotAnAccessTokenError):
        verify_access_token(token, keyset)


def test_verify_access_token_enforces_require_claims_and_expiry():
    ed_priv, _, ed_jwk = _ed25519_pair("ed-1")
    keyset = parse_keyset(_jwks(ed_jwk))

    no_exp = jwt.encode(
        {"sub": "u-1", "token_type": "access"},
        ed_priv,
        algorithm="EdDSA",
        headers={"kid": "ed-1"},
    )
    # exp is required by default; callers opt out explicitly with require_claims=().
    with pytest.raises(MissingRequiredClaimError):
        verify_access_token(no_exp, keyset)
    assert (
        verify_access_token(no_exp, keyset, require_claims=()).payload["sub"] == "u-1"
    )

    expired = jwt.encode(
        {
            "sub": "u-1",
            "token_type": "access",
            "exp": int((datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp()),
        },
        ed_priv,
        algorithm="EdDSA",
        headers={"kid": "ed-1"},
    )
    with pytest.raises(ExpiredSignatureError):
        verify_access_token(expired, keyset)


def test_verify_access_token_validates_audience():
    ed_priv, _, ed_jwk = _ed25519_pair("ed-1")
    keyset = parse_keyset(_jwks(ed_jwk))
    exp = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())

    token = jwt.encode(
        {"sub": "u-1", "token_type": "access", "aud": "api-v1", "exp": exp},
        ed_priv,
        algorithm="EdDSA",
        headers={"kid": "ed-1"},
    )
    verified = verify_access_token(token, keyset, audience="api-v1")
    assert verified.payload["aud"] == "api-v1"
    assert (
        verify_access_token(token, keyset, audience=["api-v1", "api-v2"]).kid == "ed-1"
    )

    with pytest.raises(InvalidAudienceError):
        verify_access_token(token, keyset, audience="other-api")
    with pytest.raises(InvalidAudienceError):
        verify_access_token(token, keyset)


def test_verify_access_token_validates_issuer():
    ed_priv, _, ed_jwk = _ed25519_pair("ed-1")
    keyset = parse_keyset(_jwks(ed_jwk))
    exp = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())

    token = jwt.encode(
        {"sub": "u-1", "token_type": "access", "iss": "auth.replypro.io", "exp": exp},
        ed_priv,
        algorithm="EdDSA",
        headers={"kid": "ed-1"},
    )
    verified = verify_access_token(token, keyset, issuer="auth.replypro.io")
    assert verified.payload["iss"] == "auth.replypro.io"
    assert (
        verify_access_token(
            token, keyset, issuer=["auth.replypro.io", "legacy.replypro.io"]
        ).kid
        == "ed-1"
    )

    with pytest.raises(InvalidIssuerError):
        verify_access_token(token, keyset, issuer="other.example.com")
