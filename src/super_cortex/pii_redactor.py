"""Deterministic HIPAA/GDPR PII/PHI pseudonymizer and secret scrubber for Super-Cortex v2."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field
from typing import Any

from .redaction_and_otlp import redact_secrets


def _luhn_valid(digits_str: str) -> bool:
    digits = [int(ch) for ch in digits_str if ch.isdigit()]
    if len(digits) not in (13, 14, 15, 16, 19):
        return False
    checksum = 0
    for idx, d in enumerate(reversed(digits)):
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        checksum += d
    return checksum % 10 == 0


# Ordered PII/PHI patterns (secrets are handled by redact_secrets after PHI pseudonymization
# except PEM/API keys which run first to avoid false positives inside key material).
_PHI_PATTERNS: list[tuple[str, re.Pattern[str], bool]] = [
    # (category, regex, use_group_1_for_normalization)
    ("SSN", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b"), False),
    ("MRN", re.compile(r"(?i)\bMRN[:#\s-]*([A-Z0-9]{5,12})\b"), True),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), False),
    ("PHONE", re.compile(r"(?<!\w)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b"), False),
    ("CREDIT_CARD", re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b"), False),
    ("IPV4", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b"), False),
    ("IPV6", re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}\b"), False),
    ("DOB", re.compile(r"(?i)\b(?:DOB|date of birth|born)[:\s-]*(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})\b"), True),
    (
        "STREET_ADDRESS",
        re.compile(
            r"\b\d{1,6}\s+[A-Za-z0-9.\s]{2,40}\s+"
            r"(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Boulevard|Ln|Lane|Dr|Drive|Ct|Court|Way|Pkwy|Parkway)\b\.?"
        ),
        False,
    ),
]


@dataclass(frozen=True)
class RedactionResult:
    scrubbed_text: str
    redaction_count: int
    categories: dict[str, int] = field(default_factory=dict)
    redaction_digest: str = ""


class DeterministicPiiPhiRedactor:
    """Composes secret scrubbing with namespace-salted HMAC-SHA256 PII/PHI pseudonymization.

    Identical PII/PHI values within the same namespace map to the exact same correlation
    pseudonym `[PHI:<CATEGORY>:<12-hex-hmac>]`, enabling cross-thought entity linking
    without persisting any raw PHI to SQLite, staging buffers, or logs.
    """

    def __init__(self, master_salt: bytes | str | None = None) -> None:
        if master_salt is None:
            self._master_salt = secrets.token_bytes(32)
        elif isinstance(master_salt, str):
            self._master_salt = master_salt.encode("utf-8")
        else:
            self._master_salt = bytes(master_salt)

    def _namespace_key(self, namespace: str) -> bytes:
        return hmac.new(self._master_salt, namespace.encode("utf-8"), hashlib.sha256).digest()

    def pseudonymize(self, category: str, value: str, *, namespace: str = "shared") -> str:
        norm = value.strip().lower()
        tag = hmac.new(
            self._namespace_key(namespace),
            f"{category}:{norm}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:12]
        return f"[PHI:{category}:{tag}]"

    def scrub(self, text: str, *, namespace: str = "shared") -> RedactionResult:
        if not text:
            return RedactionResult(
                scrubbed_text=text,
                redaction_count=0,
                categories={},
                redaction_digest=hashlib.sha256(b"").hexdigest(),
            )

        categories: dict[str, int] = {}
        total = 0

        # 1. Replace PII/PHI spans with deterministic salted correlation pseudonyms
        scrubbed = text
        for category, pattern, use_group_1 in _PHI_PATTERNS:
            def _repl(match: re.Match[str], cat: str = category, g1: bool = use_group_1) -> str:
                nonlocal total
                full = match.group(0)
                if cat == "CREDIT_CARD" and not _luhn_valid(full):
                    return full
                norm_val = match.group(1) if g1 and match.lastindex else full
                categories[cat] = categories.get(cat, 0) + 1
                total += 1
                return self.pseudonymize(cat, norm_val, namespace=namespace)

            scrubbed = pattern.sub(_repl, scrubbed)

        # 2. Compose existing secret scrubber (PEM keys, API keys, Bearer tokens)
        after_secrets = redact_secrets(scrubbed)
        if after_secrets != scrubbed:
            secret_hits = len(re.findall(r"\[REDACTED:[A-Z0-9_]+\]", after_secrets)) - len(
                re.findall(r"\[REDACTED:[A-Z0-9_]+\]", scrubbed)
            )
            if secret_hits > 0:
                categories["SECRET"] = categories.get("SECRET", 0) + secret_hits
                total += secret_hits
            scrubbed = after_secrets

        digest = hashlib.sha256(scrubbed.encode("utf-8")).hexdigest()
        return RedactionResult(
            scrubbed_text=scrubbed,
            redaction_count=total,
            categories=categories,
            redaction_digest=digest,
        )

    def scrub_mapping(self, mapping: dict[str, Any], *, namespace: str = "shared") -> dict[str, Any]:
        """Recursively scrub all string values inside a JSON-compatible dictionary."""
        out: dict[str, Any] = {}
        for k, v in mapping.items():
            if isinstance(v, str):
                out[k] = self.scrub(v, namespace=namespace).scrubbed_text
            elif isinstance(v, dict):
                out[k] = self.scrub_mapping(v, namespace=namespace)
            elif isinstance(v, list):
                out[k] = [
                    self.scrub(item, namespace=namespace).scrubbed_text
                    if isinstance(item, str)
                    else self.scrub_mapping(item, namespace=namespace)
                    if isinstance(item, dict)
                    else item
                    for item in v
                ]
            else:
                out[k] = v
        return out
