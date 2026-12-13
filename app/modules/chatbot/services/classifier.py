import re
import logging
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.chatbot.repositories.chitchat_pattern_repository import ChitchatPatternRepository


logger = logging.getLogger(__name__)


class ChitchatClassifier:
    """Classify messages as casual chitchat (skip RAG) or knowledge-seeking (run RAG).

    Patterns are loaded from the database at runtime and cached in memory.
    Call :meth:`load_patterns` before first use, or :meth:`refresh` to reload.
    """

    def __init__(self):
        self._regex: Optional[re.Pattern] = None
        self._domain_keywords: set = set()
        self._question_words: set = set()
        self._loaded: bool = False

    async def load_patterns(self, db: AsyncSession) -> None:
        """Load active patterns from the database into memory.

        Idempotent — subsequent calls are no-ops until :meth:`refresh` is called.
        """
        if self._loaded:
            return

        repo = ChitchatPatternRepository(db)
        patterns = await repo.get_active_patterns()

        regex_parts = []
        domain_keywords = set()
        question_words = set()

        for p in patterns:
            if p.pattern_type == "question_word":
                question_words.add(p.pattern_text.lower())
            elif p.pattern_type == "domain_keyword":
                domain_keywords.add(p.pattern_text.lower())
            elif p.is_regex:
                regex_parts.append(f"({p.pattern_text})")

        if regex_parts:
            pattern_str = "|".join(regex_parts)
            self._regex = re.compile(pattern_str, re.IGNORECASE)

        self._domain_keywords = domain_keywords
        self._question_words = question_words
        self._loaded = True

        logger.info(
            "ChitchatClassifier loaded: regex_patterns=%d domain_keywords=%d question_words=%d",
            len(regex_parts), len(domain_keywords), len(question_words),
        )

    async def refresh(self, db: AsyncSession) -> None:
        """Force a reload of patterns from the database."""
        self._loaded = False
        await self.load_patterns(db)

    def is_chitchat(self, message: str) -> bool:
        """Classify a message as chitchat (True) or knowledge-seeking (False).

        Multi-signal approach:
        1. If CHITCHAT_ENABLED=False, always return False (kill switch)
        2. If message exceeds CHITCHAT_MAX_LENGTH chars, return False (safety cap)
        3. If regex matches, return True (strong signal)
        4. If short AND no domain keywords AND no question words AND no trailing '?',
           return True (combined heuristic)
        5. Otherwise return False (default to retrieval for safety)
        """
        if not settings.CHITCHAT_ENABLED:
            return False

        q = message.strip()

        if not q:
            return False

        if len(q) > settings.CHITCHAT_MAX_LENGTH:
            logger.debug(
                "chitchat_reject: msg_length=%d (>%d chars)",
                len(q), settings.CHITCHAT_MAX_LENGTH,
            )
            return False

        if q.rstrip().endswith("?"):
            logger.debug(
                "chitchat_reject: trailing_qmark msg='%s'", q[:60],
            )
            return False

        if self._regex is not None and self._regex.match(q):
            logger.debug("chitchat_accept: regex_match msg='%s'", q[:60])
            return True

        words = q.split()
        word_count = len(words)

        is_short = word_count <= settings.CHITCHAT_MAX_WORDS
        has_no_keywords = not self._has_domain_keywords(q)
        has_no_questions = (
            not self._has_question_words(q)
            and not q.rstrip().endswith("?")
        )

        if is_short and has_no_keywords and has_no_questions:
            logger.debug(
                "chitchat_accept: heuristic_match msg='%s' words=%d",
                q[:60], word_count,
            )
            return True

        reason = []
        if not is_short:
            reason.append(f"too_long({word_count}words)")
        if not has_no_keywords:
            reason.append("has_domain_keywords")
        if not has_no_questions:
            reason.append("has_question_words_or_qmark")

        logger.debug(
            "chitchat_reject: heuristic_mismatch msg='%s' reason=%s",
            q[:60], ",".join(reason),
        )
        return False

    def _has_domain_keywords(self, message: str) -> bool:
        tokens = set(re.findall(r'\b\w+\b', message.lower()))
        return bool(tokens & self._domain_keywords)

    def _has_question_words(self, message: str) -> bool:
        tokens = set(re.findall(r'\b\w+\b', message.lower()))
        return bool(tokens & self._question_words)


_classifier_instance: Optional[ChitchatClassifier] = None


def get_chitchat_classifier() -> ChitchatClassifier:
    """Get or create the singleton ChitchatClassifier."""
    global _classifier_instance
    if _classifier_instance is None:
        _classifier_instance = ChitchatClassifier()
        logger.info("ChitchatClassifier initialized (singleton)")
    return _classifier_instance