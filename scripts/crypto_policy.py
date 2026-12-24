#!/usr/bin/env python3
"""Centralized crypto-agility & Post-Quantum Cryptography (PQC) drop-in policy registry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

CryptoProfile = Literal["classical_modern", "pqc_hybrid", "pqc_strict"]


@dataclass(frozen=True)
class CryptoPolicy:
    """Resolved cryptographic parameters for TLS, backups, OIDC JWS, and audit hashes."""

    profile: CryptoProfile
    min_tls_protocol: str
    tls_curves: tuple[str, ...]
    backup_cipher_backend: Literal["gpg", "age", "kms"]
    oidc_jws_algs: tuple[str, ...]
    audit_hash_algorithm: Literal["sha256", "sha384"]


# Centralized cryptographic posture presets supporting seamless PQC drop-in upgrades:
# - `classical_modern`: Broad enterprise compatibility (TLS 1.2+, GPG, SHA-256) with hybrid curve preference.
# - `pqc_hybrid`: Enforces TLS 1.3 + FIPS 203 `X25519MLKEM768` hybrid key exchange, `age` backups, and SHA-384.
# - `pqc_strict`: Restricts TLS curves to ML-KEM hybrid and prioritizes FIPS 204 `ML-DSA-65` JWS signatures.
_POLICIES: dict[CryptoProfile, CryptoPolicy] = {
    "classical_modern": CryptoPolicy(
        profile="classical_modern",
        min_tls_protocol="tls1.2",
        tls_curves=("x25519", "X25519MLKEM768", "secp256r1"),
        backup_cipher_backend="gpg",
        oidc_jws_algs=("RS256", "ES256", "EdDSA"),
        audit_hash_algorithm="sha256",
    ),
    "pqc_hybrid": CryptoPolicy(
        profile="pqc_hybrid",
        min_tls_protocol="tls1.3",
        tls_curves=("X25519MLKEM768", "x25519"),
        backup_cipher_backend="age",
        oidc_jws_algs=("ES256", "EdDSA", "RS256"),
        audit_hash_algorithm="sha384",
    ),
    "pqc_strict": CryptoPolicy(
        profile="pqc_strict",
        min_tls_protocol="tls1.3",
        tls_curves=("X25519MLKEM768",),
        backup_cipher_backend="age",
        oidc_jws_algs=("ML-DSA-65", "EdDSA", "ES256"),
        audit_hash_algorithm="sha384",
    ),
}


def resolve_crypto_policy(profile: str = "classical_modern") -> CryptoPolicy:
    """Resolve a ``CryptoProfile`` into centralized TLS, backup, OIDC, and hash defaults.

    Args:
        profile: Cryptographic posture selector (``"classical_modern"``,
            ``"pqc_hybrid"`` enabling FIPS 203 ``X25519MLKEM768``, or
            ``"pqc_strict"``).

    Returns:
        Immutable ``CryptoPolicy`` dataclass consumed by Caddy/TLS & audit scripts.

    Raises:
        ValueError: If ``profile`` is not a recognized crypto profile name.
    """
    # Match normalized profile name against immutable policy presets.
    key = profile.strip().lower()
    for candidate, policy in _POLICIES.items():
        if candidate == key:
            return policy
    # Fail fast with supported profile names when an unknown key is passed.
    raise ValueError(f"Unsupported crypto_profile {profile!r}; expected one of {tuple(_POLICIES)}.")
