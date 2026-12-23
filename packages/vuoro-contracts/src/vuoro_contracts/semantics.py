"""Versioned, domain-separated digests of JSON meaning.

digest = SHA-256(domain UTF-8 || 0x00 || RFC 8785 JSON). Numbers are safe
integers only: 1.0 and 1e2 are refused, because languages disagree on them.
typescript/semantics.ts implements the same rules; vectors/semantics.json pins both.
"""
from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from hashlib import sha256
import hmac
import json
from typing import Any

from .errors import ContractError
from .references import check_domain_value
from .validation import _MAX_SAFE_JSON_INTEGER, parse_json

BINDING_SCHEMA = "vuoro-semantic-binding/v1"
_MAX_BYTES = 4 * 1024 * 1024


def _canonical(value: Any, depth: int = 0) -> str:
    if depth > 64:
        raise ContractError("json")
    if value is None or type(value) is bool:
        return {None: "null", True: "true", False: "false"}[value]
    if type(value) is int:
        if abs(value) > _MAX_SAFE_JSON_INTEGER:
            raise ContractError("json")
        return str(value)
    if type(value) is str:
        if any(0xD800 <= ord(character) <= 0xDFFF for character in value):
            raise ContractError("json")
        return json.dumps(value, ensure_ascii=False)
    if type(value) is list:
        return "[" + ",".join(_canonical(item, depth + 1) for item in value) + "]"
    if type(value) is dict and all(type(key) is str for key in value):
        # RFC 8785 orders names by UTF-16 code unit, not by code point.
        names = {_canonical(key): key for key in value}
        ordered = sorted(names, key=lambda name: names[name].encode("utf-16-be"))
        return "{" + ",".join(name + ":" + _canonical(value[names[name]], depth + 1)
                              for name in ordered) + "}"
    raise ContractError("json")


def canonical_json(value: Any) -> bytes:
    """RFC 8785 bytes of a JSON value restricted to safe integers."""
    return _canonical(value).encode("utf-8")


def semantic_sha256(domain: str, value: Any) -> str:
    """Lowercase hex digest of ``value`` under a versioned domain."""
    check_domain_value("SemanticDomain", domain)
    return sha256(domain.encode("utf-8") + b"\x00" + canonical_json(value)).hexdigest()


def bind_semantics(domain: str, original: bytes) -> dict[str, str]:
    """Digest the meaning of received JSON and keep the exact bytes beside it."""
    return {
        "schema": BINDING_SCHEMA,
        "domain": domain,
        "semantic_sha256": semantic_sha256(domain, parse_json(original, max_bytes=_MAX_BYTES)),
        "original_sha256": sha256(original).hexdigest(),
        "original": base64.b64encode(original).decode("ascii"),
    }


def verify_binding(binding: Mapping[str, Any], *, domain: str) -> bytes:
    """Return the original bytes, or refuse. ``domain`` is the one the caller expects."""
    check_domain_value("SemanticBinding", binding)
    try:
        original = base64.b64decode(binding["original"], validate=True)
    except (binascii.Error, ValueError):
        raise ContractError("binding") from None
    expected = bind_semantics(domain, original)
    if not all(hmac.compare_digest(expected[name], binding[name]) for name in expected):
        raise ContractError("binding")
    return original
