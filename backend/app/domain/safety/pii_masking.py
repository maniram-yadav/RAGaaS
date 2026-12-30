"""Masks personal data and secrets in the text of a message (STORY-038).

Detection uses Presidio's recognizers directly instead of its `AnalyzerEngine`, because the
engine downloads a language model if it is missing and logs words around a match at debug
level. No language model (NER) is needed: everything detected here has a recognizable form
or a label in front of it.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Sequence

from presidio_analyzer import Pattern, PatternRecognizer, RecognizerResult
from presidio_analyzer.nlp_engine import NlpArtifacts
from presidio_analyzer.predefined_recognizers import CreditCardRecognizer, PhoneRecognizer

from app.domain.safety.pipeline import MessageContext, PipelineHandler

MASK = "***MASKED***"

# The patterns are for the `regex` package, which Presidio uses: `\K` keeps what is before it
# out of the match, and `++` doesn't backtrack, so that a long text can't make a search slow.
# Presidio ignores case.


def _recognizer(category: str, *patterns: str) -> PatternRecognizer:
    return PatternRecognizer(
        supported_entity=category,
        name=f"{category}_recognizer",
        patterns=[Pattern(f"{category}_{i}", regex, 1.0) for i, regex in enumerate(patterns)],
    )


# --- Passwords

_PASSWORD = r"(?:password|passwd|pwd|passphrase|passcode)"

# What follows "password is" when it isn't the password.
_NOT_A_PASSWORD = (
    r"(?:a|an|the|my|your|not|no|too|very|so|in|on|at|by|for|from|to|it|this|that|what|where|how|"
    r"when|why|who|never|always|only|now|still|also|already|being|required|mandatory|optional|"
    r"needed|necessary|incorrect|wrong|invalid|valid|correct|expired|expiring|missing|empty|blank|"
    r"weak|strong|short|long|case|case-sensitive|stored|hashed|encrypted|saved|sent|set|reset|"
    r"changed|used|shared|visible|hidden|shown|lost|forgotten|compromised|secure|safe|asked|"
    r"rejected|accepted|working|different|unknown|known|protected)(?=[\s.,;:!?)]|$)"
)

# A quoted value can contain spaces. Otherwise it ends at the next space, and includes any
# punctuation, which could be part of the password.
_VALUE = r"""(?:"\K[^"\n]++(?=")|'\K[^'\n]++(?=')|`\K[^`\n]++(?=`)|“\K[^”\n]++(?=”)|\K\S++)"""

_password_recognizer = _recognizer(
    "password",
    rf"""(?:{_PASSWORD}|(?<![a-z])pass)["'`]?\s*+(?:is\s*+)?[:=]\s*+{_VALUE}""",
    rf"{_PASSWORD}\s++(?:(?:for|to|of|on)\s++(?:\S++\s++){{1,4}}?)?is\s++(?!{_NOT_A_PASSWORD})"
    rf"{_VALUE}",
    # Without ":" or "is" the next word is usually not a password, unless it looks like one.
    rf"{_PASSWORD}\s++(?:(?:to|as)\s++)?(?!(?:sha|md|oauth|argon|pbkdf|base)[-_]?\d)"
    r"\K(?=\S*\d)(?=\S*[^\W\d_])\S{6,}+",
    # In a URL: scheme://user:password@host
    r"://[^\s/:@]*+:\K[^\s/]+(?=@)",
)


# --- API keys and tokens

# These say which kind of key it is and nothing about its value, so they stay readable.
_KEY_PREFIX = (
    r"(?:sk-(?:live|test|proj|ant|svcacct|admin)-|[rsp]k_(?:live|test)_|whsec_|gh[oprsu]_|"
    r"github_pat_|glpat-|xox[a-z]-|xapp-|hf_|npm_|AIza|ya29\.|SG\.)"
)
_AWS_PREFIX = r"(?:AKIA|ASIA)"
_KNOWN_PREFIX = re.compile(rf"{_KEY_PREFIX}|{_AWS_PREFIX}|sk-", re.IGNORECASE)

_KEY_LABEL = (
    r"(?:(?:api|access|secret|private|client|auth|refresh|session|bearer)[ _-]?"
    r"(?:access[ _-]?)?(?:key|token|secret)|(?<![a-z])token|(?<![a-z])secret)"
)

_api_key_recognizer = _recognizer(
    "api_key",
    rf"(?<![a-z0-9]){_KEY_PREFIX}[\w.-]{{8,}}+",
    rf"(?<![a-z0-9]){_AWS_PREFIX}[a-z0-9]{{16}}(?![a-z0-9])",
    r"(?<![a-z0-9])sk-(?=[\w-]*\d)[\w-]{16,}+",
    # JSON Web Token
    r"(?<![\w-])eyJ[\w-]++\.[\w-]++(?:\.[\w-]*+)?",
    r"(?<![a-z])bearer\s++\K[\w.~+/=-]{16,}+",
    rf"""{_KEY_LABEL}["'`]?\s*+(?:is\s*+)?[:=]\s*+["'`]?\K[^\s"'`]{{8,}}+""",
    rf"""{_KEY_LABEL}\s++is\s++["'`]?\K(?:(?=[^\s"'`]*\d)[^\s"'`]{{8,}}+|[^\s"'`]{{20,}}+)""",
    # Also without its end, because the text can be cut off.
    r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----.*?(?:-----END (?:[A-Z]+ )*PRIVATE KEY-----|\Z)",
)


# --- Card numbers

_CARD_SEPARATORS = " .-\u00a0\u2010\u2011\u2013"
_SEP = f"[{re.escape(_CARD_SEPARATORS)}]?"

# By brand, with the lengths and groups in use, so that few other numbers fit. Presidio then
# checks the Luhn checksum.
_card_recognizer = CreditCardRecognizer(
    supported_entity="card_number",
    patterns=[
        Pattern(name, rf"(?<!\d){regex}(?!\d)", 0.5)
        for name, regex in {
            "16_digits": rf"(?:4\d|5[0-8]|2[2-7]|35|6\d)\d\d(?:{_SEP}\d{{4}}){{3}}",
            "amex": rf"3[47]\d\d{_SEP}\d{{6}}{_SEP}\d{{5}}",
            "diners": rf"3[0689]\d\d{_SEP}\d{{6}}{_SEP}\d{{4}}",
            "visa_13_or_19_digits": r"4\d{12}(?:\d{6})?",
        }.items()
    ],
    replacement_pairs=[(separator, "") for separator in _CARD_SEPARATORS],
)


# --- Email addresses

# Presidio's own recognizer downloads the list of public domain suffixes to check the domain.
_LOCAL_PART = r"\w.!#$%&*+^~'-"
_email_recognizer = _recognizer(
    "email",
    # The last label starts with a letter, unlike in "react@18.2.0".
    rf"(?<![{_LOCAL_PART}])[{_LOCAL_PART}]++@\w[\w-]*+(?:\.[\w-]++)*\.[^\W\d_][\w-]*[^\W_]",
)


# --- Phone numbers


class _PhoneRecognizer(PhoneRecognizer):
    """Drops matches that are more likely an order number, an amount or another plain number."""

    # A number of another country is found if it is written with its "+" prefix.
    REGIONS = ("US", "GB", "DE", "IN", "BR")
    MIN_DIGITS = 10
    DATE = re.compile(r"\d{1,2}[. -]\d{1,2}[. -](?:19|20)\d\d\b")
    LABEL = re.compile(
        r"\b(?:tele|cell)?(?:phone|mobile|cell|tel|fax|whatsapp|sms|call|text|ring|dial)\b\D{0,30}$",
        re.IGNORECASE,
    )

    def __init__(self) -> None:
        super().__init__(supported_regions=self.REGIONS)

    def get_supported_entities(self) -> list[str]:
        return ["phone"]

    def analyze(
        self, text: str, entities: list[str], nlp_artifacts: NlpArtifacts | None = None
    ) -> list[RecognizerResult]:
        results = super().analyze(text, entities)
        return [result for result in results if self._is_likely(text, result)]

    def _is_likely(self, text: str, result: RecognizerResult) -> bool:
        number = text[result.start : result.end]
        if number.startswith("+") or self.LABEL.search(text[: result.start][-50:]):
            return True
        if number.isdigit() or self.DATE.match(number):
            return False
        return sum(map(str.isdigit, number)) >= self.MIN_DIGITS


# By category. If matches overlap, the first category here is the one that is recorded.
_RECOGNIZERS: dict[str, PatternRecognizer | PhoneRecognizer] = {
    "password": _password_recognizer,
    "api_key": _api_key_recognizer,
    "card_number": _card_recognizer,
    "email": _email_recognizer,
    "phone": _PhoneRecognizer(),
}


class PiiMaskingError(Exception):
    """Masking failed. The message never quotes the text."""


class PiiMaskingHandler(PipelineHandler):
    """Masks emails, phone and card numbers, API keys, tokens and passwords.

    `masked_entities` gets the number of masked values per category, such as
    `[{"category": "email", "count": 1}]`, or an empty list if nothing was found.
    """

    async def handle(self, context: MessageContext) -> MessageContext:
        """Replace the text with the masked one. Never rejects a message."""
        try:
            # In a thread, because the search is CPU-bound.
            text, categories = await asyncio.to_thread(_mask, context.text)
        except Exception as exc:
            # The original error could quote the text.
            raise PiiMaskingError(f"PII masking failed: {type(exc).__name__}") from None
        context.text = text
        context.masked_entities = [
            {"category": category, "count": count} for category, count in categories.items()
        ]
        return context


def _mask(text: str) -> tuple[str, Counter[str]]:
    """Return the masked text and how many values of each category were masked."""
    parts: list[str] = []
    categories: Counter[str] = Counter()
    position = 0
    for start, end, category in _merge(_find(text)):
        prefix = _KNOWN_PREFIX.match(text, start, end) if category == "api_key" else None
        parts += [text[position:start], prefix.group() if prefix else "", MASK]
        categories[category] += 1
        position = end
    return "".join([*parts, text[position:]]), categories


def _find(text: str) -> list[tuple[int, int, str]]:
    return [
        (result.start, result.end, category)
        for category, recognizer in _RECOGNIZERS.items()
        for result in recognizer.analyze(text, [category])
    ]


def _merge(matches: Sequence[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """Join overlapping matches, so that no part of any of them stays in the text."""
    priority = list(_RECOGNIZERS)
    merged: list[tuple[int, int, str]] = []
    for start, end, category in sorted(matches):
        if merged and start < merged[-1][1]:
            last_start, last_end, last_category = merged.pop()
            start, end = last_start, max(last_end, end)
            category = min(last_category, category, key=priority.index)
        merged.append((start, end, category))
    return merged
