"""The one Gemini model every AI call uses.

Google retires model versions (gemini-2.0-flash was shut down on 2026-06-01, and with it every AI step that named it
failed quietly). The model is therefore a setting, GEMINI_MODEL, not a name written into each service. The default is
Google's "latest Flash" alias, which moves to the current Flash model instead of being shut down.
"""
import os

DEFAULT_GEMINI_MODEL = "gemini-flash-latest"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def gemini_model() -> str:
    """The model name: GEMINI_MODEL when set, else the latest-Flash alias."""
    return (os.getenv("GEMINI_MODEL") or "").strip() or DEFAULT_GEMINI_MODEL


def gemini_model_url() -> str:
    """The generateContent URL of that model (the API key is added by the caller)."""
    return f"{GEMINI_API_BASE}/{gemini_model()}:generateContent"


def gemini_headers(api_key: str) -> dict:
    """The API key travels in Google's x-goog-api-key header, never in the URL: requests puts the URL (query and all)
    into its connection and timeout errors, and those reach the logs and prompt_execution_log (#650 ai-check found
    the key stored there)."""
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set")
    return {"x-goog-api-key": api_key, "Content-Type": "application/json"}


def raise_for_gemini(resp) -> None:
    """Raise on a failed Gemini call without requests' own error, whose text holds the URL and so the API key
    (it would end up in the logs and in prompt_execution_logs)."""
    if not resp.ok:
        raise RuntimeError(f"Gemini model {gemini_model()} answered HTTP {resp.status_code}: {resp.text[:200]}")
