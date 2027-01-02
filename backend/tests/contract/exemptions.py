"""What runs without contract tests, and why.

An exempt interface also exempts its future implementations, so prefer writing a contract.
Remove the entry when one is added: `test_registration.py` fails for an outdated one.
"""

from __future__ import annotations

from app.core.config import SystemConfigCollection
from app.domain.processing import ColumnSelectionStrategy, TabularAnswerer
from app.domain.processing.pipeline import BaseProcessingPipeline
from app.domain.safety import PipelineHandler
from app.domain.safety.intent import IntentClassifier
from app.domain.safety.prompt_injection import InjectionDetector
from app.domain.safety.routing import IntentHandler
from app.domain.users.auth_service import _TokenBlacklistPort
from app.infrastructure.llm.openai_compatible import OpenAICompatibleProvider

EXEMPT_INTERFACES: dict[type, str] = {
    PipelineHandler: (
        "Every handler checks something else, and all of them run one after the other. "
        "None replaces another, so there is no behavior to share beyond the signature."
    ),
    IntentHandler: "Every handler answers another intent, so none replaces another.",
    IntentClassifier: (
        "The classifiers are asked in turn, and each may recognize other intents or none."
    ),
    InjectionDetector: "What counts as an injection is the detector's own choice. There is one.",
    ColumnSelectionStrategy: (
        "The strategies may choose differently or not at all. Their choices are checked by "
        "the golden cases in tests/unit/domain/processing/test_column_selection_golden.py."
    ),
    TabularAnswerer: (
        "Each answers another `AnswerMode`, one by computing and one by searching, so "
        "neither replaces the other."
    ),
    BaseProcessingPipeline: (
        "A template method. What all pipelines have in common is the code of the base class, "
        "tested in tests/unit/domain/processing/test_pipeline.py."
    ),
    _TokenBlacklistPort: (
        "A Protocol private to `AuthService`, with Redis as its only implementation, tested "
        "in tests/integration/auth/."
    ),
    SystemConfigCollection: "The part of Motor's own collection class that `ConfigService` uses.",
}

EXEMPT_IMPLEMENTATIONS: dict[type, str] = {
    OpenAICompatibleProvider: (
        "The common base of `OpenAIProvider` and `AzureOpenAIProvider`, which are both tested. "
        "Never used by itself."
    ),
}
