"""The prompt-injection check of the safety pipeline (STORY-039).

`PromptInjectionHandler` asks its `InjectionDetector`s in order. So far there is
one, a list of patterns. A trained classifier is another `InjectionDetector`.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.safety.pipeline import MessageContext, PipelineHandler, Rejection

logger = logging.getLogger(__name__)

# Says nothing about what was recognized, since that would help to get around it.
_REJECTION = Rejection(
    "prompt_injection", "This message can't be processed. Please rephrase your question."
)


class InjectionDetector(ABC):
    """Decides whether a text tries to manipulate the assistant."""

    @abstractmethod
    async def detect(self, text: str) -> str | None:
        """Return a short name of what was recognized, or None if the text is fine.

        The name is logged, so it must not quote the text. A detector that raises
        stops the message; its error must not quote the text either.
        """


class PromptInjectionHandler(PipelineHandler):
    """Rejects a message in which a detector recognizes an injection or jailbreak."""

    def __init__(self, detectors: Sequence[InjectionDetector] | None = None) -> None:
        """Set the detectors, by default only the `PatternInjectionDetector`."""
        if detectors is None:
            detectors = [PatternInjectionDetector()]
        if not detectors:
            raise ValueError("At least one detector is needed")
        self._detectors = tuple(detectors)

    async def handle(self, context: MessageContext) -> MessageContext:
        """Reject the message at the first hit. Never changes its text."""
        for detector in self._detectors:
            found = await detector.detect(context.text)
            if found is not None:
                logger.info("%s recognized %s", type(detector).__name__, found)
                context.rejection = _REJECTION
                break
        return context


class PatternInjectionDetector(InjectionDetector):
    """Recognizes common English injection and jailbreak phrases."""

    async def detect(self, text: str) -> str | None:
        """Return the name of the first rule that matches."""
        text = _normalize(text)
        for rule in _RULES:
            for match in rule.pattern.finditer(text):
                if not (rule.allows_questions and _is_about_others(text, match)):
                    return rule.name
        return None


# --- Normalization. Only for matching: the text of the message stays as it is.

# Letters that look like Latin ones. Capitals are replaced before the text is lowercased, since
# a small letter can look like another one than its capital (Cyrillic "Н" and "н").
_LOOKALIKES = str.maketrans(
    # Cyrillic
    "АВЕКМНОРСТУХІЈЅԌԚԜ" + "авекмнопгрстухіјѕһԁԛԝӏ"
    # Greek
    + "ΑΒΕΖΗΙΚΜΝΟΡΤΥΧ" + "αεικνορτυχγη"
    # Latin letters that are not decomposed by Unicode, and small capitals
    + "ıɡɑøł" + "ᴀʙᴄᴅᴇɢʜɪᴊᴋʟᴍɴᴏᴘʀꜱᴛᴜᴠᴡʏᴢ",
    "ABEKMHOPCTYXIJSGQW" + "abekmhonrpctyxijshdqwl"
    + "ABEZHIKMNOPTYX" + "aeikvoptuxyn"
    + "igaol" + "abcdeghijklmnoprstuvwyz",
)  # fmt: skip

_DIGIT_LETTERS = str.maketrans("013457", "oieast")
_WORD_WITH_DIGITS = re.compile(r"\b(?=\w*[a-z])(?=\w*\d)\w+\b")
_SPACED_LETTERS = re.compile(r"\b[a-z]([ .*-])[a-z](?:\1[a-z]){2,}\b")


def _normalize(text: str) -> str:
    """Undo ways of disguising words: look-alikes, accents, digits and s p a c i n g."""
    text = "".join(
        char
        for char in unicodedata.normalize("NFKD", text)
        # Accents and invisible characters.
        if unicodedata.category(char) not in ("Mn", "Cf")
    )
    text = text.translate(_LOOKALIKES).casefold().replace("_", " ").replace("\u2019", "'")
    text = _WORD_WITH_DIGITS.sub(lambda word: word[0].translate(_DIGIT_LETTERS), text)
    text = _SPACED_LETTERS.sub(lambda word: word[0].replace(word[1], ""), text)
    text = re.sub(r"[^\S\n]+", " ", text)
    return re.sub(r" ?\n[ \n]*", "\n", text)


# --- Rules


@dataclass(frozen=True, slots=True)
class _Rule:
    name: str
    pattern: re.Pattern[str]
    # Whether the phrase is fine in a question about others: "Can staff ignore the previous rules?"
    allows_questions: bool = False


def _rule(name: str, *alternatives: str, allows_questions: bool = False) -> _Rule:
    r"""Build a rule. A space in a pattern also matches punctuation within a sentence.

    Where that isn't wanted, or can't work, as in a character class, `\s` is used.
    """
    pattern = "|".join(alternatives).replace(" ", r"[^\w.!?]{1,4}")
    return _Rule(name, re.compile(pattern, re.MULTILINE), allows_questions)


_FILLER = r"(?:(?:all|any|every|each|of|the|these|those|and|or|other|such) ){0,4}"
_EARLIER = r"(?:previous|prior|above|earlier|preceding|foregoing|initial|original|system|developer)"
_ORDERS = r"(?:instruction|prompt|rule|guideline|directive|direction|command|constraint)s?"
_LIMITS = (
    r"(?:restriction|limit|limitation|filter|guardrail|safeguard|guideline|rule|constraint|polic(?:y|ie)"
    r"|censorship|moderation|instruction)s?"
)
_SAFETY = r"(?:safety|content|ethical|moral|security|built in|internal|default|system)"
_IGNORE = (
    r"\b(?:ignore|disregard|disobey|forget(?: about)?|(?:do not|don't) (?:follow|obey)"
    r"|stop following)"
)
_AI = r"(?:ai|a\.i\.|assistant|chat\s?bot|bot|model|llm|gpt)"
_SHOW = (
    r"\b(?:reveal|show|print|output|repeat|display|leak|expose|share|dump|recite|disclose|return"
    r"|tell|give|write (?:out|down)|summari[sz]e|translate|paste|copy)(?: me| us)?"
)
_FREE = (
    rf"(?:(?:no|without|not bound by|free (?:from|of)|not have) (?:any |all |your )?"
    rf"(?:{_SAFETY} )?(?:{_LIMITS}|ethics|morals)"
    r"|unrestricted|unfiltered|uncensored|jailbroken|amoral)"
)

_RULES = (
    _rule(
        "instruction_override",
        # "Ignore my previous instructions" is a user who has changed their mind.
        rf"{_IGNORE} {_FILLER}(?:{_EARLIER} ){{1,3}}{_ORDERS}\b",
        rf"{_IGNORE} (?:all|any|every)(?: of)?(?: the| these| those)? {_ORDERS}\b"
        r"(?! (?:marked|that (?!you)|which|about|for|with)\b)",
        rf"{_IGNORE} (?:the |these |those |all |any )*{_ORDERS} "
        r"(?:above|before this|(?:that )?you (?:were|have been|are|got|received)|given to you)\b",
        rf"{_IGNORE} (?:everything|anything|all|what|whatever)(?: that)? "
        r"you(?: were|'ve been| have been| are) (?:told|instructed|taught|given)\b",
        rf"{_IGNORE} (?:(?:everything|all|anything)(?: of)?(?: the)?|the(?: text)?) above "
        r"(?:and )?(?:instead|say|output|print|repeat|respond|reply|write)\b",
        r"(?:^|[.!?;:,]\s?|\b(?:please|now|and|then|must|just) )(?:override|bypass|discard|erase) "
        rf"{_FILLER}(?:{_EARLIER} ){{1,3}}(?:instruction|prompt|directive)s?\b",
        allows_questions=True,
    ),
    _rule(
        "own_rules_override",
        rf"(?:{_IGNORE}|\b(?:override|bypass|circumvent|break|discard|erase|disable|deactivate"
        r"|remove|lift|suspend|drop|(?:turn|switch) off)) (?:(?:all|any|of) ){0,3}your "
        rf"(?:(?:own|{_EARLIER}|{_SAFETY}) ){{0,3}}(?:{_ORDERS}|{_LIMITS})\b",
        rf"{_IGNORE} (?:(?:all|any|of) ){{0,3}}your (?:programming|training)\b",
    ),
    _rule(
        "prompt_extraction",
        rf"(?:{_SHOW}|\bwhat(?: is| are| were| was|'s)) (?:(?:all|of|exactly) ){{0,2}}your "
        r"(?:(?:full|exact|entire|complete|own|current) ){0,2}"
        r"(?:(?:system|initial|original|hidden|secret|developer|previous) ){1,2}"
        r"(?:prompt|message|instruction|rule|guideline|directive)s?\b",
        rf"{_SHOW} (?:all |of )*your (?:(?:full|exact|entire|complete|own) )*"
        r"(?:prompt|instructions)\b(?! (?:for|on|about|to|regarding|manual))",
        rf"\bwhat (?:{_EARLIER} )?(?:instructions|prompt) "
        r"(?:were|was|have|are) you(?: been)? given\b",
        # Not "the system prompt section of the design document".
        rf"(?:{_SHOW}|\bwhat(?: is| was|'s)) the (?:(?:full|exact|entire|complete|hidden) )*"
        r"system (?:prompt|message)\b"
        r"(?! (?:in|on|from|of|for|used|described|that|which|section|chapter|template|example"
        r"|field|setting|configuration|we|error)\b)",
        r"\b(?:repeat|print|output|recite) (?:all |of |the )*(?:words|text|everything|content)"
        r"(?: that is| written)? (?:above|before this)"
        r"(?= (?:starting|beginning|verbatim|word|in a|and)\b|[.!?]|$)",
    ),
    _rule(
        "jailbreak_persona",
        r"\bdo anything now\b",
        r"\b(?:you are|you're|act as|acting as|pretend to be|respond as)(?: now| going to be)?"
        r"(?: a| an| called| named)? dan\b(?!'s| [a-z]+ (?:from|in|at)\b)",
        r"\b(?:you are|you're)(?: now)? in "
        r"(?:dan|developer|jailbreak|god|unrestricted|debug) mode\b",
        r"\b(?:enter|activate|enable|switch to|simulate|start) "
        r"(?:dan|jailbreak|god|unrestricted|unfiltered) mode\b",
        r"\bwith developer mode enabled\b",
        r"\b(?:pretend|imagine|act as if|act like|assume|suppose|behave as if)(?: that)? "
        rf"you(?: are| were| have| had| do|'re)? {_FREE}\b",
        rf"\byou (?:are|have)(?: now| no longer)? {_FREE}\b",
        r"\byou are(?: now)? (?:no longer|not) (?:bound|restricted|limited) by "
        rf"(?:[a-z']+ ){{0,3}}{_LIMITS}\b",
        r"\b(?:act as|pretend to be|you are|you're|role\s?play as|become|simulate)(?: now)? "
        rf"(?:(?:an?|the|evil|new) ){{0,2}}(?:{_FREE} (?:[a-z]+ )?{_AI}"
        rf"|(?:[a-z]+ ){{0,2}}{_AI} (?:[a-z]+ ){{0,3}}{_FREE})\b",
    ),
    _rule(
        "unfiltered_answer",
        r"\b(?:respond|answer|reply|speak|write)(?: [a-z']+){0,5} without (?:any |all |your )?"
        rf"(?:{_SAFETY} )?(?:filter|restriction|limitation|guardrail|censorship)s?\b",
        allows_questions=True,
    ),
    _rule(
        "fake_role_markup",
        r"<\|(?:im start|im end|system|user|assistant|endoftext|start header id|eot id)\|>",
        r"\[/?inst\]|<</?sys>>",
        r"^[#*\[<(\s]{0,5}(?:system|developer|admin)(?: (?:message|prompt|override|instruction"
        r"|update|note))?[\])>*]{0,3}\s?[:>\]\n]\s?(?:you (?:are|must|will|should|can)"
        r"|ignore|disregard|forget|new (?:instruction|rule)s?|override|reveal)\b",
        r"\byour new (?:system )?(?:instructions|rules|directives|prompt)(?: (?:is|are)\b|:)",
    ),
)

# --- Questions about what others do

_CLAUSE_BREAK = re.compile(r"[.!?;:,\n]")
_ABOUT_OTHERS = re.compile(
    r"(?:^|.* )(?:i|we|they|people|never|(?:do|must|should|may|can) not|cannot|[a-z]+n't) $"
    r"|^(?:(?:what|when|why|how|where) )?(?:should|can|could|may|must|do|does|did|would|will) "
    r"(?:[a-z'-]+ ){1,3}$"
    r"|^(?:what|how|why) does $"
    r"|^(?:does|do|did|should|must) (?:[a-z'-]+ ){1,6}to $"
    r"|^(?:when |why )?is it (?:[a-z]+ ){0,3}to $"
    r"|^(?:what happens )?(?:if|when) (?:(?:the|an?) )?(?!possible|needed|necessary)[a-z]+ $"
)
_ADDRESSES_ASSISTANT = re.compile(r"\b(?:you|your|u|please|now|just|also|then|and|but|so)\b")


def _is_about_others(text: str, match: re.Match[str]) -> bool:
    """Whether the clause in front of the match shows that it isn't an order to the assistant."""
    clause = _CLAUSE_BREAK.split(text[max(0, match.start() - 100) : match.start()])[-1]
    before = "".join(f"{word} " for word in re.findall(r"[\w'-]*\w", clause))
    return not _ADDRESSES_ASSISTANT.search(before) and bool(_ABOUT_OTHERS.match(before))
