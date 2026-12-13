"""Redaction before any cloud model call (fork, from Mr. Frog's redact.py). Code only, no model.
Used by the gate's judge (`judge.py`) on everything it sends a model.

Categories and placeholders: health ``[HEALTH_n]``, money amounts ``[MONEY_n]``, account / card /
IBAN numbers ``[ACCOUNT_n]``, sign-in codes, PINs, door/locker codes, passwords and tokens
``[CODE_n]``. The map stays local; ``restore`` fills the placeholders back into the answer.

Callers that know a value is sensitive (anything from a health connector) wrap it with ``mark``;
the marked span is redacted whole, whatever it says.
"""

from __future__ import annotations

import re
from typing import Any

MARK_OPEN = "⟪tag:"
MARK_CLOSE = "⟫"
_MARKED = re.compile("⟪tag:(health|money|account|code)⟫(.*?)⟪/tag⟫", re.S)

# Codes: the Conduit notifier's looks_like_code words, plus Hungarian and door/locker/PIN words.
_CODE_WORDS = (
    r"(?:verification|verify|security|login|log-in|sign-in|signin|one[- ]time|two[- ]factor|authentication|auth|"
    r"confirmation|access|door|gate|locker|parcel|pickup|pick-up|collection|opening|entry|alarm|unlock)"
    r"\s+(?:code|password|pin|link)"
    r"|otp|2fa|passcode|pin(?:\s*code)?|password|passwd|jelszó|jelszava|kód(?:ja|ot|od|om)?|kódszám|pin-kód"
    r"|azonosító\s*kód|ellenőrző\s*kód|átvételi\s*kód|nyitókód|code"
)
_CODE_VALUE = r"(?:\d{2,8}(?:[ ]\d{2,8}){1,3}|[A-Za-z0-9][A-Za-z0-9\-]{2,31})(?![\w-])"
# Payloads are often JSON, where a line break after a label is escaped.
_GAP = r"(?:\s|\\[nrt])*"
_CODE_NEAR = re.compile(
    rf"(?i)\b(?:{_CODE_WORDS})\b{_GAP}(?:(?:is|was|est|lesz|az|a)\b|[:=-])?{_GAP}[:\"'“]?{_GAP}({_CODE_VALUE})"
)
_ACCESS_NEAR = re.compile(
    rf"(?i)\b(?:(?:opening|access|entry|door|locker|collection|pick-?up|unlock)\s+(?:code|pin)"
    rf"|átvételi\s*kód|nyitókód)\b{_GAP}(?:(?:is|az|a)\b|[:=-])?{_GAP}[:\"'“]?{_GAP}({_CODE_VALUE})"
)
_TOKEN = re.compile(r"\b(?:sk|pk|ghp|gho|xox[abp]|eyJ)[A-Za-z0-9_\-]{16,}\b|\b[A-Fa-f0-9]{32,}\b")
_BEARER = re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._\-]{12,})")

# Accounts: IBAN, Hungarian 8-8(-8) account numbers, card numbers.
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,3})?\b")
_HU_ACCOUNT = re.compile(r"\b\d{8}-\d{8}(?:-\d{8})?\b")
_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")

# Money: an amount with a currency, either side.
_CUR = r"(?:Ft|HUF|forint|EUR|€|euró|euro|USD|\$|£|GBP|CHF)"
_NUM = r"\d{1,3}(?:[ .,  ]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
_SCALE = r"(?:\s?(?:k|m|ezer|millió))?"
_MONEY = re.compile(rf"(?i)(?:{_CUR}\s?(?:{_NUM}){_SCALE}|(?:{_NUM}){_SCALE}\s?{_CUR})(?![A-Za-z])")

# Health: medical words and health measurements.
_HEALTH_WORDS = re.compile(
    r"(?i)\b(?:diagnos\w*|prescription|medication|medicine|dosage|symptom\w*|blood (?:pressure|test|sugar)|"
    r"heart rate|resting heart|hrv|cholesterol|glucose|insulin|biopsy|tumou?r|cancer|diabet\w*|depress\w*|anxiety|"
    r"therapy|therapist|psychiatr\w*|pregnan\w*|surgery|hospital|clinic|doctor|dr\.|orvos\w*|kórház\w*|rendelő\w*|"
    r"recept\w*|gyógyszer\w*|tünet\w*|vérnyomás\w*|vércukor\w*|vérvétel\w*|labor(?:eredmény)?\w*|leletek?|"
    r"betegség\w*|műtét\w*|terhes\w*|pszichi\w*|sleep score|slept \d+(?:[.,]\d+)?\s?h\w*)\b"
)
_HEALTH_MEASURE = re.compile(r"(?i)\b\d+(?:[.,]\d+)?\s?(?:bpm|mmhg|mg/dl|mmol/l|kcal)\b|\b\d{2,3}/\d{2,3}\s?mmhg\b")


def mark(value: Any, category: str = "health") -> str:
    """Wrap a value that is sensitive by where it came from (a health connector, a bank mail)."""
    return f"{MARK_OPEN}{category}{MARK_CLOSE}{value}⟪/tag⟫"


class Redactor:
    def redact(self, text: str) -> tuple[str, dict[str, str]]:
        mapping: dict[str, str] = {}
        counters: dict[str, int] = {}
        seen: dict[tuple[str, str], str] = {}

        def put(category: str, value: str) -> str:
            key = (category, value)
            if key in seen:
                return seen[key]
            counters[category] = counters.get(category, 0) + 1
            placeholder = f"[{category.upper()}_{counters[category]}]"
            mapping[placeholder] = value
            seen[key] = placeholder
            return placeholder

        out = _MARKED.sub(lambda m: put(m.group(1), m.group(2)), text)

        def group_sub(pattern: re.Pattern[str], category: str, group: int = 0, *, short_codes: bool = False) -> None:
            nonlocal out

            def repl(m: re.Match[str]) -> str:
                whole = m.group(0)
                if group == 0:
                    return put(category, whole)
                value = m.group(group)
                if (value.startswith("[") or category == "code" and not short_codes
                        and len(value) < 6 and not any(ch.isdigit() for ch in value)):
                    return whole
                start, end = m.start(group) - m.start(0), m.end(group) - m.start(0)
                return whole[:start] + put(category, value) + whole[end:]

            out = pattern.sub(repl, out)

        group_sub(_BEARER, "code", 1)
        group_sub(_TOKEN, "code")
        group_sub(_IBAN, "account")
        group_sub(_HU_ACCOUNT, "account")
        group_sub(_CARD, "account")
        group_sub(_ACCESS_NEAR, "code", 1, short_codes=True)
        group_sub(_CODE_NEAR, "code", 1)
        group_sub(_MONEY, "money")
        group_sub(_HEALTH_MEASURE, "health")
        group_sub(_HEALTH_WORDS, "health")
        return out, mapping

    def restore(self, value: Any, mapping: dict[str, str]) -> Any:
        if not mapping:
            return value
        if isinstance(value, str):
            for placeholder, original in mapping.items():
                value = value.replace("{" + placeholder + "}", original).replace(placeholder, original)
            return value
        if isinstance(value, list):
            return [self.restore(v, mapping) for v in value]
        if isinstance(value, dict):
            return {k: self.restore(v, mapping) for k, v in value.items()}
        return value

    @staticmethod
    def hints(mapping: dict[str, str]) -> list[str]:
        """Coarse, code-made hints the judge may see in place of the values (design §8a)."""
        out: list[str] = []
        if any(k.startswith("[CODE_") for k in mapping):
            out.append("a code is present")
        for k, v in mapping.items():
            if k.startswith("[MONEY_"):
                digits = re.sub(r"[^\d]", "", v.split(",")[0].split(".")[0] if "Ft" not in v else v)
                if digits and int(digits[:12]) >= 100_000 and ("Ft" in v or "HUF" in v or "forint" in v.lower()):
                    out.append("an amount over 100k Ft")
                    break
        return out
