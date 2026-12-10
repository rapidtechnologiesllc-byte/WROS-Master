"""The Gemini API key travels in a header, never in a URL: requests puts the URL into its error text, and that text
reached the logs and prompt_execution_log (found by prod-ops ai-check, 2026-12-10)."""
import pathlib

import pytest

from app.core.gemini_model import gemini_headers


def test_the_key_goes_in_googles_header():
    assert gemini_headers("abc") == {"x-goog-api-key": "abc", "Content-Type": "application/json"}


def test_a_missing_key_fails_loudly():
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY not set"):
        gemini_headers("")


def test_no_service_puts_the_key_in_a_url():
    app = pathlib.Path(__file__).resolve().parents[1] / "app"
    offenders = [str(p) for p in app.rglob("*.py") if "?key=" in p.read_text(encoding="utf-8")]
    assert offenders == []
