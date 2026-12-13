"""Unit tests for ChitchatClassifier."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.modules.chatbot.services.classifier import ChitchatClassifier, get_chitchat_classifier
from app.core.config import settings


class TestChitchatClassifier:
    """Tests for the ChitchatClassifier class."""

    def setup_method(self):
        """Reset singleton before each test."""
        import app.modules.chatbot.services.classifier as clf_module
        clf_module._classifier_instance = None

    @pytest.fixture
    def classifier(self):
        """Create a fresh classifier instance for testing."""
        clf = ChitchatClassifier()
        # Load hardcoded fallback patterns for testing
        clf._regex = clf._compile_test_regex()
        clf._domain_keywords = clf._get_test_domain_keywords()
        clf._question_words = clf._get_test_question_words()
        clf._loaded = True
        return clf

    def _compile_test_regex(self):
        import re
        patterns = [
            r"^hi\W*$",
            r"^hello\W*$",
            r"^hey\W*$",
            r"^bye\W*$",
            r"^goodbye\W*$",
            r"^thanks?\W*$",
            r"^thank\s+you\W*$",
            r"^ok\W*$",
            r"^okay\W*$",
            r"^cool\W*$",
            r"^great\W*$",
            r"^lol\W*$",
            r"^no\W*$",
            r"^nope\W*$",
        ]
        pattern_str = "|".join(f"({p})" for p in patterns)
        return re.compile(pattern_str, re.IGNORECASE)

    def _get_test_domain_keywords(self):
        return {"vpn", "server", "network", "firewall", "password", "azure", "aws", "docker", "kubernetes", "database", "sql"}

    def _get_test_question_words(self):
        return {"who", "what", "where", "when", "how", "why", "which", "whom", "whose", "can", "could", "will", "would", "should", "does", "do", "is", "are"}

    # Attach helper methods to the class for use in tests
    ChitchatClassifier._compile_test_regex = _compile_test_regex
    ChitchatClassifier._get_test_domain_keywords = _get_test_domain_keywords
    ChitchatClassifier._get_test_question_words = _get_test_question_words

    # ==================== Regex Match Tests ====================

    def test_greeting_matches(self, classifier):
        """Test that common greetings are classified as chitchat."""
        greetings = ["hi", "hello", "hey", "hiya", "yo", "hola"]
        for msg in greetings:
            assert classifier.is_chitchat(msg) is True, f"Failed for: {msg}"

    def test_closing_matches(self, classifier):
        """Test that common closings are classified as chitchat."""
        closings = ["bye", "goodbye", "see ya", "see you", "take care"]
        for msg in closings:
            assert classifier.is_chitchat(msg) is True, f"Failed for: {msg}"

    def test_thanks_matches(self, classifier):
        """Test that thanks/acknowledgments are classified as chitchat."""
        thanks = ["thanks", "thank you", "ty", "thx", "got it", "understood"]
        for msg in thanks:
            assert classifier.is_chitchat(msg) is True, f"Failed for: {msg}"

    def test_positive_matches(self, classifier):
        """Test that positive responses are classified as chitchat."""
        positives = ["ok", "okay", "cool", "great", "nice", "awesome", "sure"]
        for msg in positives:
            assert classifier.is_chitchat(msg) is True, f"Failed for: {msg}"

    def test_exclamation_matches(self, classifier):
        """Test that short exclamations are classified as chitchat."""
        exclamations = ["lol", "haha", "hmm", "oh", "wow", "oops"]
        for msg in exclamations:
            assert classifier.is_chitchat(msg) is True, f"Failed for: {msg}"

    def test_negative_matches(self, classifier):
        """Test that short negative responses are classified as chitchat."""
        negatives = ["no", "nope", "nah"]
        for msg in negatives:
            assert classifier.is_chitchat(msg) is True, f"Failed for: {msg}"

    # ==================== Heuristic Match Tests ====================

    def test_short_no_keywords_no_questions(self, classifier):
        """Test heuristic: short message with no keywords/questions."""
        heuristic_msgs = ["cool", "sounds good", "nice one", "alright then"]
        for msg in heuristic_msgs:
            assert classifier.is_chitchat(msg) is True, f"Failed for: {msg}"

    # ==================== False Positive Prevention ====================

    def test_domain_keyword_prevents_chitchat(self, classifier):
        """Test that domain keywords prevent chitchat classification."""
        msgs_with_keywords = [
            "vpn",
            "server down",
            "network issue",
            "password reset",
            "azure deployment",
            "docker container",
            "database error",
        ]
        for msg in msgs_with_keywords:
            assert classifier.is_chitchat(msg) is False, f"Should not be chitchat: {msg}"

    def test_question_word_prevents_chitchat(self, classifier):
        """Test that question words prevent chitchat classification."""
        msgs_with_questions = [
            "what is this",
            "how do i",
            "where is it",
            "why not",
            "who knows",
            "can you help",
            "does it work",
            "is it ready",
        ]
        for msg in msgs_with_questions:
            assert classifier.is_chitchat(msg) is False, f"Should not be chitchat: {msg}"

    def test_trailing_question_mark_prevents_chitchat(self, classifier):
        """Test that trailing '?' prevents chitchat classification."""
        msgs_with_qmark = [
            "hi?",
            "thanks?",
            "cool?",
            "ok?",
        ]
        for msg in msgs_with_qmark:
            assert classifier.is_chitchat(msg) is False, f"Should not be chitchat: {msg}"

    # ==================== Hard Length Cap ====================

    def test_long_message_always_retrieves(self, classifier):
        """Test that messages over CHITCHAT_MAX_LENGTH always run retrieval."""
        long_msg = "hey, I have a question about the VPN setup — can you help me with this?"
        assert len(long_msg) > settings.CHITCHAT_MAX_LENGTH
        assert classifier.is_chitchat(long_msg) is False

    def test_exact_80_chars_boundary(self, classifier):
        """Test boundary at exactly CHITCHAT_MAX_LENGTH characters."""
        # CHITCHAT_MAX_LENGTH is 20, test at boundary
        # 20 chars exactly
        msg_20 = "a" * 20
        assert classifier.is_chitchat(msg_20) is True  # should be chitchat (short + no keywords)

        # 21 chars
        msg_21 = "a" * 21
        assert classifier.is_chitchat(msg_21) is False  # should NOT be chitchat (too long)

    # ==================== Edge Cases ====================

    def test_empty_string(self, classifier):
        """Test empty string returns False (conservative)."""
        assert classifier.is_chitchat("") is False
        assert classifier.is_chitchat("   ") is False
        assert classifier.is_chitchat("\t\n") is False

    def test_chitchat_disabled(self, classifier):
        """Test CHITCHAT_ENABLED=False kill switch."""
        original = settings.CHITCHAT_ENABLED
        settings.CHITCHAT_ENABLED = False
        try:
            assert classifier.is_chitchat("hi") is False
            assert classifier.is_chitchat("vpn issue") is False
        finally:
            settings.CHITCHAT_ENABLED = original

    def test_case_insensitive(self, classifier):
        """Test that classification is case-insensitive."""
        assert classifier.is_chitchat("HI") is True
        assert classifier.is_chitchat("Hello") is True
        assert classifier.is_chitchat("BYE") is True

    def test_punctuation_handling(self, classifier):
        """Test that trailing punctuation doesn't break matching."""
        assert classifier.is_chitchat("hi!") is True
        assert classifier.is_chitchat("thanks.") is True
        assert classifier.is_chitchat("ok?") is False  # question mark prevents chitchat

    # ==================== Helper Method Tests ====================

    def test_has_domain_keywords(self, classifier):
        """Test _has_domain_keywords helper."""
        assert classifier._has_domain_keywords("vpn is down") is True
        assert classifier._has_domain_keywords("hello world") is False
        assert classifier._has_domain_keywords("VPN") is True  # case insensitive

    def test_has_question_words(self, classifier):
        """Test _has_question_words helper."""
        assert classifier._has_question_words("what is this") is True
        assert classifier._has_question_words("hello world") is False
        assert classifier._has_question_words("HOW are you") is True

    # ==================== Integration: load_patterns ====================

    @pytest.mark.asyncio
    async def test_load_patterns(self):
        """Test loading patterns from database."""
        from app.modules.chatbot.models.chitchat_pattern import ChitchatPattern

        # Create mock DB session
        mock_db = AsyncMock()
        mock_result = AsyncMock()
        mock_patterns = [
            MagicMock(pattern_type="greeting", pattern_text=r"^hi\W*$", is_regex=True),
            MagicMock(pattern_type="domain_keyword", pattern_text="vpn", is_regex=False),
            MagicMock(pattern_type="question_word", pattern_text="how", is_regex=False),
        ]
        mock_result.scalars.return_value.all.return_value = mock_patterns
        mock_db.execute.return_value = mock_result

        clf = ChitchatClassifier()
        await clf.load_patterns(mock_db)

        assert clf._loaded is True
        assert clf._regex is not None
        assert "vpn" in clf._domain_keywords
        assert "how" in clf._question_words

    @pytest.mark.asyncio
    async def test_refresh_patterns(self):
        """Test refreshing patterns from database."""
        from app.modules.chatbot.models.chitchat_pattern import ChitchatPattern

        mock_db = AsyncMock()
        mock_result = AsyncMock()
        mock_patterns = [
            MagicMock(pattern_type="greeting", pattern_text=r"^hi\W*$", is_regex=True),
        ]
        mock_result.scalars.return_value.all.return_value = mock_patterns
        mock_db.execute.return_value = mock_result

        clf = ChitchatClassifier()
        await clf.load_patterns(mock_db)
        assert clf._loaded is True

        # Refresh with new patterns
        mock_result.scalars.return_value.all.return_value = [
            MagicMock(pattern_type="domain_keyword", pattern_text="new_keyword", is_regex=False),
        ]
        await clf.refresh(mock_db)
        assert "new_keyword" in clf._domain_keywords


class TestSingleton:
    """Tests for the singleton factory function."""

    def setup_method(self):
        import app.modules.chatbot.services.classifier as clf_module
        clf_module._classifier_instance = None

    def test_get_chitchat_classifier_returns_singleton(self):
        """Test that get_chitchat_classifier returns the same instance."""
        clf1 = get_chitchat_classifier()
        clf2 = get_chitchat_classifier()
        assert clf1 is clf2

    def test_singleton_initializes_once(self):
        """Test that the classifier is only initialized once."""
        import app.modules.chatbot.services.classifier as clf_module
        initial = clf_module._classifier_instance
        assert initial is None

        get_chitchat_classifier()
        after_first = clf_module._classifier_instance
        assert after_first is not None

        get_chitchat_classifier()
        after_second = clf_module._classifier_instance
        assert after_first is after_second