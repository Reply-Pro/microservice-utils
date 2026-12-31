"""
ML-DSA for JWS (RFC 9964): the algorithm and its AKP public keys.

Provides ``ML-DSA-44``, ``ML-DSA-65``, and ``ML-DSA-87`` support for PyJWT
using RFC 9964 ``AKP`` (Algorithm Key Pair) JWKs (``kty: AKP``, ``alg``,
``pub``) backed by ``cryptography`` >= 48.

``register_algorithms`` registers each algorithm with PyJWT's global registry
unless PyJWT already provides a handler for that name. ``public_key_from_jwk``
parses RFC 9964 ``AKP`` public JWKs directly with strict canonical unpadded
base64url validation.

The signature is the raw FIPS 204 signature with an empty context, matching
RFC 9964 and ``cryptography``'s default ``sign``/``verify`` behaviour.
"""

from __future__ import annotations

import base64
import binascii
import typing

import jwt
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import mldsa
from jwt.algorithms import Algorithm
from jwt.exceptions import InvalidKeyError

AKP_KEY_TYPE = "AKP"


class ParameterSet(typing.NamedTuple):
    private_class: type
    public_class: type
    #: The public key length FIPS 204 fixes for this parameter set, in bytes.
    public_key_length: int


PARAMETER_SETS: dict[str, ParameterSet] = {
    "ML-DSA-44": ParameterSet(mldsa.MLDSA44PrivateKey, mldsa.MLDSA44PublicKey, 1312),
    "ML-DSA-65": ParameterSet(mldsa.MLDSA65PrivateKey, mldsa.MLDSA65PublicKey, 1952),
    "ML-DSA-87": ParameterSet(mldsa.MLDSA87PrivateKey, mldsa.MLDSA87PublicKey, 2592),
}


def _b64url_decode(value: str) -> bytes:
    """Strict unpadded base64url (RFC 7515 section 2): only the canonical
    spelling of the bytes it decodes to — no padding, no '+' or '/', and no
    stray bits in the final character."""
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError("not unpadded base64url") from exc
    if not raw or base64.urlsafe_b64encode(raw).rstrip(b"=").decode() != value:
        raise ValueError("not unpadded base64url")
    return raw


def public_key_from_jwk(jwk: typing.Mapping[str, typing.Any], algorithm: str):
    """Return the public key object of an AKP JWK for ``algorithm``.

    Raises ``InvalidKeyError`` unless ``jwk`` is an AKP key whose ``alg`` is
    ``algorithm`` and whose ``pub`` decodes to a public key of that parameter
    set. Error messages never include key material.
    """
    parameters = PARAMETER_SETS.get(algorithm)
    if parameters is None:
        raise InvalidKeyError(f"{algorithm!r} is not an ML-DSA algorithm.")
    if jwk.get("kty") != AKP_KEY_TYPE or jwk.get("alg") != algorithm:
        raise InvalidKeyError(f"Not an {AKP_KEY_TYPE} key for {algorithm}.")
    pub = jwk.get("pub")
    if not isinstance(pub, str):
        raise InvalidKeyError("The key has no pub.")
    try:
        raw = _b64url_decode(pub)
    except ValueError:
        raise InvalidKeyError("The key's pub is not base64url.") from None
    if len(raw) != parameters.public_key_length:
        raise InvalidKeyError(
            f"An {algorithm} public key is {parameters.public_key_length} bytes, "
            f"not {len(raw)}."
        )
    try:
        return parameters.public_class.from_public_bytes(raw)
    except UnsupportedAlgorithm:
        raise InvalidKeyError(
            f"{algorithm} is not supported by this cryptography backend."
        ) from None
    except ValueError:
        raise InvalidKeyError(f"The key is not a valid {algorithm} key.") from None


class MLDSAAlgorithm(Algorithm):
    """One ML-DSA parameter set as a PyJWT algorithm.

    Accepts only key objects of its own parameter set — never raw bytes or PEM
    strings — so a key can never be confused with another algorithm's key.
    """

    def __init__(self, name: str):
        self.name = name
        self._parameters = PARAMETER_SETS[name]

    def prepare_key(self, key: typing.Any) -> typing.Any:
        if isinstance(
            key, (self._parameters.private_class, self._parameters.public_class)
        ):
            return key
        raise InvalidKeyError(f"Expected an {self.name} key object.")

    def sign(self, msg: bytes, key: typing.Any) -> bytes:
        if not isinstance(key, self._parameters.private_class):
            raise InvalidKeyError(f"Signing with {self.name} needs its private key.")
        return key.sign(msg)

    def verify(self, msg: bytes, key: typing.Any, sig: bytes) -> bool:
        key = self.prepare_key(key)
        if isinstance(key, self._parameters.private_class):
            key = key.public_key()
        try:
            key.verify(sig, msg)
        except InvalidSignature:
            return False
        return True

    @staticmethod
    def to_jwk(key_obj: typing.Any, as_dict: bool = False) -> typing.Any:
        raise NotImplementedError("Use public_key_from_jwk for AKP JWKs.")

    @staticmethod
    def from_jwk(jwk: typing.Any) -> typing.Any:
        raise NotImplementedError("Use public_key_from_jwk for AKP JWKs.")


def register_algorithms() -> None:
    """Register ML-DSA algorithms with PyJWT unless already registered."""
    for name in PARAMETER_SETS:
        try:
            jwt.register_algorithm(name, MLDSAAlgorithm(name))
        except ValueError:
            pass
