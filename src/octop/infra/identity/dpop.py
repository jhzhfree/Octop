"""Proof of possession with the enrolled RSA workload key."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import uuid
from urllib.parse import urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa


def is_eac_oa_endpoint(endpoint: str) -> bool:
    return urlsplit(endpoint).path == "/mcp/oa"


def _hash(value: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(value).digest()).rstrip(b"=").decode("ascii")


def _public_jwk(key: rsa.RSAPublicKey) -> dict[str, str]:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key))
    return {field: jwk[field] for field in ("e", "kty", "n")}


def thumbprint(key: rsa.RSAPublicKey) -> str:
    return _hash(json.dumps(_public_jwk(key), sort_keys=True, separators=(",", ":")).encode())


def make_proof(key: rsa.RSAPrivateKey, endpoint: str, access: str | None = None) -> str:
    return jwt.encode(
        {
            "htm": "POST",
            "htu": endpoint,
            "iat": int(time.time()),
            "jti": uuid.uuid4().hex,
            **({"ath": _hash(access.encode("ascii"))} if access is not None else {}),
        },
        key,
        algorithm="RS256",
        headers={"typ": "dpop+jwt", "jwk": _public_jwk(key.public_key())},
    )


def token_proof_id(proof: str, key: rsa.RSAPublicKey, endpoint: str, now: int) -> str:
    if len(proof) > 4096:
        raise ValueError("Invalid workload proof")
    try:
        header = jwt.get_unverified_header(proof)
        claims = jwt.decode(proof, key, algorithms=["RS256"], options={"verify_iat": False})
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError) as exc:
        raise ValueError("Invalid workload proof") from exc
    jti, issued = claims.get("jti"), claims.get("iat")
    if (
        header.get("typ") != "dpop+jwt"
        or header.get("jwk") != _public_jwk(key)
        or set(claims) != {"htm", "htu", "iat", "jti"}
        or claims["htm"] != "POST"
        or claims["htu"] != endpoint
        or type(issued) is not int
        or not now - 60 <= issued <= now + 5
        or not isinstance(jti, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", jti)
    ):
        raise ValueError("Invalid workload proof")
    return jti
