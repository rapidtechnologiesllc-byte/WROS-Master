"""Flash's language models (CEO 2026-10-15: hybrid).

- LargeBrain: Claude through the official `anthropic` SDK -- planning and tool use (a manual
  tool-use loop: strict tools, all tool results of a round in one user message, errors returned
  as is_error) and JSON extraction (output_config.format json_schema).
- GeminiBrain: Google Gemini, used for both when no Claude key is set (#689: production has only a Gemini key).
  It retries a 503, 429 or timeout with backoff, then tries the fallback model (GEMINI_FALLBACK_MODEL) before it
  raises BrainUnavailable.
- SmallBrain: a self-hosted Ollama-compatible model (POST {base}/api/chat with a JSON-schema
  `format`) -- parsing and classification.

Either may be missing; `Brains.status()` says which tier Flash runs at ("full", "large_only",
"small_only", "rules") and `offline_note()` names what is offline and which setting turns it on.
A model that fails during a call raises BrainUnavailable and the caller degrades to the next tier.

Data rule: everything sent to a model -- the user's words, earlier turns, tool results -- passes
through flash_brain.redaction inside these classes, so no caller can send contact details, pay,
documents or finance figures. Every call (success or failure) writes one PromptExecutionLog row
through its own session (never the caller's).
"""
import json
import logging
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Sequence

import jsonschema
import requests

from app.core.config import settings
from app.services.flash_brain.redaction import redact_payload, redact_text

logger = logging.getLogger(__name__)

# Server-side refusal fallback ("default" picks the fallback model by refusal category)
FALLBACK_BETA = "server-side-fallback-2026-07-01"
PREVIEW_CHARS = 200


class BrainUnavailable(RuntimeError):
    """The model could not give a usable answer (offline, timeout, refusal, bad output)."""


@dataclass(frozen=True)
class ToolDefinition:
    """What the large model is told about a tool (FlashTool carries the same three fields)."""
    name: str
    description: str
    input_schema: dict


@dataclass
class ToolLoopResult:
    text: str = ""
    trace: List[Dict[str, Any]] = field(default_factory=list)  # {"name", "args", "result" | "error"}
    refused: bool = False
    stop_reason: Optional[str] = None
    rounds: int = 0


def log_llm_call(*, tenant_id, prompt_type: str, model: str, input_tokens: Optional[int],
                 output_tokens: Optional[int], latency_ms: int, preview: Optional[str], success: bool,
                 error: Optional[str] = None, writer: Optional[Callable] = None) -> None:
    """One PromptExecutionLog row per model call, written through its own session (default) so it
    never commits the caller's work. Tests pass `writer` to keep the row in their transaction."""
    from app.models.prompt_execution_log import PromptExecutionLog
    from app.services.prompt_framework_service import _write_log

    (writer or _write_log)(PromptExecutionLog(
        tenant_id=str(tenant_id), candidate_id=None, prompt_type=prompt_type, template_version="flash-v1",
        input_tokens=input_tokens, output_tokens=output_tokens, latency_ms=latency_ms,
        response_preview=(redact_text(preview)[:PREVIEW_CHARS] if preview else None), model=model,
        success=success, error_message=error))


def _check_required(data: Any, schema: dict, who: str) -> dict:
    if not isinstance(data, dict):
        raise BrainUnavailable(f"{who} returned {type(data).__name__}, not a JSON object")
    try:
        jsonschema.validate(data, schema)
    except jsonschema.ValidationError as exc:
        raise BrainUnavailable(f"{who} returned JSON that does not match the schema: {exc.message}") from exc
    return data


class SmallBrain:
    """Ollama-compatible chat model used for parsing and classification."""

    def __init__(self, *, base_url: str, model: str, timeout_s: float, log_writer: Optional[Callable] = None,
                 post: Callable = requests.post):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self.log_writer = log_writer
        self._post = post

    def extract_json(self, *, purpose: str, system: str, user: str, schema: dict, tenant_id) -> dict:
        body = {"model": self.model, "stream": False, "format": schema, "options": {"temperature": 0},
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": redact_text(user)}]}
        start = time.monotonic()
        content, error = None, None
        try:
            response = self._post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout_s)
            if response.status_code != 200:
                raise BrainUnavailable(f"small model answered HTTP {response.status_code}")
            content = (response.json().get("message") or {}).get("content")
            if not content:
                raise BrainUnavailable("small model returned no content")
            try:
                data = json.loads(content)
            except ValueError as exc:
                raise BrainUnavailable(f"small model returned invalid JSON: {exc}") from exc
            return _check_required(data, schema, "small model")
        except requests.RequestException as exc:
            error = f"small model unreachable: {exc}"
            raise BrainUnavailable(error) from exc
        except BrainUnavailable as exc:
            error = str(exc)
            raise
        finally:
            log_llm_call(tenant_id=tenant_id, prompt_type=f"flash_{purpose}", model=self.model,
                         input_tokens=None, output_tokens=None,
                         latency_ms=int((time.monotonic() - start) * 1000), preview=content,
                         success=error is None, error=error, writer=self.log_writer)


class LargeBrain:
    """Claude via the official `anthropic` SDK (Messages API)."""

    def __init__(self, *, client, model: str, effort: str, max_tokens: int, max_tool_rounds: int,
                 fallbacks: bool, log_writer: Optional[Callable] = None):
        self.client = client
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.max_tool_rounds = max_tool_rounds
        self.fallbacks = fallbacks
        self.log_writer = log_writer

    # ------------------------------------------------------------------ one request
    def _create(self, *, purpose: str, tenant_id, system: str, messages: list, tools: Optional[list] = None,
                output_format: Optional[dict] = None, tool_choice: Optional[dict] = None):
        import anthropic

        output_config: Dict[str, Any] = {"effort": self.effort}
        if output_format is not None:
            output_config["format"] = output_format
        params: Dict[str, Any] = dict(
            model=self.model, max_tokens=self.max_tokens, messages=messages, output_config=output_config,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}])
        if tools:
            params["tools"] = tools
        if tool_choice is not None:
            params["tool_choice"] = tool_choice
        start = time.monotonic()
        response, error = None, None
        try:
            if self.fallbacks:
                response = self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **params)
            else:
                response = self.client.messages.create(**params)
            return response
        except anthropic.BadRequestError as exc:
            error = f"Claude rejected the request (400): {exc.message}"
            logger.error(f"[FlashBrain] {error}", exc_info=True)
            raise BrainUnavailable(error) from exc
        except anthropic.RateLimitError as exc:
            error = "Claude is rate limited"
            raise BrainUnavailable(error) from exc
        except anthropic.APIStatusError as exc:
            error = f"Claude answered HTTP {exc.status_code}"
            if exc.status_code < 500:
                logger.error(f"[FlashBrain] {error}: {exc.message}", exc_info=True)
            raise BrainUnavailable(error) from exc
        except anthropic.APITimeoutError as exc:
            error = "Claude timed out"
            raise BrainUnavailable(error) from exc
        except anthropic.APIConnectionError as exc:
            error = "Claude is unreachable"
            raise BrainUnavailable(error) from exc
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            usage = getattr(response, "usage", None)
            stop = getattr(response, "stop_reason", None)
            if error is None and stop in ("refusal", "max_tokens"):
                error = f"stop_reason={stop}"
            log_llm_call(tenant_id=tenant_id, prompt_type=f"flash_{purpose}", model=self.model,
                         input_tokens=getattr(usage, "input_tokens", None),
                         output_tokens=getattr(usage, "output_tokens", None),
                         latency_ms=int((time.monotonic() - start) * 1000),
                         preview=_text_of(response) if response is not None else None,
                         success=error is None, error=error, writer=self.log_writer)

    # ------------------------------------------------------------------ JSON extraction
    def extract_json(self, *, purpose: str, system: str, user: str, schema: dict, tenant_id) -> dict:
        response = self._create(purpose=purpose, tenant_id=tenant_id, system=system,
                                messages=[{"role": "user", "content": redact_text(user)}],
                                output_format={"type": "json_schema", "schema": schema})
        if response.stop_reason != "end_turn":
            raise BrainUnavailable(f"Claude stopped with {response.stop_reason}")
        try:
            data = json.loads(_text_of(response))
        except ValueError as exc:
            raise BrainUnavailable(f"Claude returned invalid JSON: {exc}") from exc
        return _check_required(data, schema, "Claude")

    # ------------------------------------------------------------------ tool loop
    def run_tools(self, *, system: str, history: Sequence[dict], user_message: str, tools: Sequence,
                  execute: Callable[[str, dict], dict], tenant_id, purpose: str = "agent") -> ToolLoopResult:
        """Manual tool-use loop. `history` is plain text turns ({"role": "user"|"assistant",
        "content": str}) -- stored tool and thinking blocks are never replayed, so history stays
        append-only. Within this turn the full assistant content (thinking included) is sent back.
        A refusal or max_tokens returns ToolLoopResult(refused=True): the caller falls back to rules."""
        definitions = [{"name": t.name, "description": t.description, "input_schema": t.input_schema, "strict": True}
                       for t in tools]
        schemas = {t.name: t.input_schema for t in tools}
        messages: List[dict] = [{"role": turn["role"], "content": redact_text(turn["content"])}
                                for turn in history if turn.get("content") and turn.get("role") in ("user", "assistant")]
        messages.append({"role": "user", "content": redact_text(user_message)})
        result = ToolLoopResult()
        while True:
            last_round = result.rounds >= self.max_tool_rounds
            response = self._create(purpose=purpose, tenant_id=tenant_id, system=system, messages=messages,
                                    tools=definitions or None,
                                    tool_choice={"type": "none"} if (last_round and definitions) else None)
            result.stop_reason = response.stop_reason
            if response.stop_reason in ("refusal", "max_tokens"):
                result.refused = True
                return result
            if response.stop_reason not in ("tool_use", "pause_turn"):
                result.text = _text_of(response)
                return result
            if last_round:  # the model was told to stop calling tools and did not
                result.refused = True
                return result
            result.rounds += 1
            if response.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                continue
            messages.append({"role": "assistant", "content": response.content})
            tool_results = [self._run_one(block, schemas, execute, result)
                            for block in response.content if block.type == "tool_use"]
            messages.append({"role": "user", "content": tool_results})

    @staticmethod
    def _run_one(block, schemas: dict, execute: Callable, result: ToolLoopResult) -> dict:
        args = block.input
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = None
        try:
            if block.name not in schemas:
                raise ValueError(f"unknown tool {block.name}")
            if not isinstance(args, dict):
                raise ValueError("tool input is not a JSON object")
            jsonschema.validate(args, schemas[block.name])
        except (ValueError, jsonschema.ValidationError) as exc:
            message = getattr(exc, "message", None) or str(exc)
            result.trace.append({"name": block.name, "args": args, "error": message})
            return {"type": "tool_result", "tool_use_id": block.id, "is_error": True, "content": f"Invalid input: {message}"}
        outcome = execute(block.name, args)
        if not isinstance(outcome, dict):
            raise TypeError(f"tool {block.name} returned {type(outcome).__name__}, not a dict")
        result.trace.append({"name": block.name, "args": args, **({"error": outcome["error"]} if "error" in outcome
                                                                     else {"result": outcome})})
        visible = json.dumps(redact_payload(outcome), default=str)
        return {"type": "tool_result", "tool_use_id": block.id, "content": visible,
                **({"is_error": True} if "error" in outcome else {})}


class GeminiBrain:
    """Gemini through its REST API (generateContent): JSON output with responseJsonSchema, and the same manual
    tool-use loop as LargeBrain with functionDeclarations (parametersJsonSchema). Same redaction and logging."""

    provider = "Gemini"
    RETRY_STATUSES = (429, 500, 503, 504)

    def __init__(self, *, api_key: str, models: Sequence[str], timeout_s: float, max_tool_rounds: int,
                 attempts: int = 2, backoff_s: float = 2.0, log_writer: Optional[Callable] = None,
                 post: Callable = requests.post, sleep: Callable = time.sleep):
        self.api_key = api_key
        self.models = [m for m in models if m]
        self.model = self.models[0] if self.models else ""
        self.timeout_s = timeout_s
        self.max_tool_rounds = max_tool_rounds
        self.attempts = max(1, attempts)
        self.backoff_s = backoff_s
        self.log_writer = log_writer
        self._post = post
        self._sleep = sleep

    def _once(self, model: str, body: dict, purpose: str, tenant_id) -> dict:
        from app.core.gemini_model import GEMINI_API_BASE, gemini_headers

        start = time.monotonic()
        error, preview, usage = None, None, {}
        try:
            response = self._post(f"{GEMINI_API_BASE}/{model}:generateContent", headers=gemini_headers(self.api_key),
                                  json=body, timeout=self.timeout_s)
            if response.status_code != 200:
                error = f"Gemini {model} answered HTTP {response.status_code}: {str(response.text)[:200]}"
                raise _Retryable(error) if response.status_code in self.RETRY_STATUSES else BrainUnavailable(error)
            data = response.json()
            usage = data.get("usageMetadata") or {}
            candidate = (data.get("candidates") or [{}])[0]
            preview = "".join(p.get("text", "") for p in (candidate.get("content") or {}).get("parts") or [])
            return candidate
        except requests.RequestException as exc:  # no URL in the message: it is safe, the key is in a header
            error = f"Gemini {model} unreachable: {type(exc).__name__}"
            raise _Retryable(error) from exc
        finally:
            log_llm_call(tenant_id=tenant_id, prompt_type=f"flash_{purpose}", model=model,
                         input_tokens=usage.get("promptTokenCount"), output_tokens=usage.get("candidatesTokenCount"),
                         latency_ms=int((time.monotonic() - start) * 1000), preview=preview,
                         success=error is None, error=error, writer=self.log_writer)

    def _generate(self, body: dict, purpose: str, tenant_id) -> dict:
        """The first model that answers, each tried `attempts` times with backoff on a busy or slow answer."""
        if not self.models:
            raise BrainUnavailable("No Gemini model is configured (GEMINI_MODEL)")
        reasons = []
        for model in self.models:
            for attempt in range(self.attempts):
                try:
                    candidate = self._once(model, body, purpose, tenant_id)
                    self.model = model
                    return candidate
                except _Retryable as exc:
                    reasons.append(str(exc))
                    if attempt + 1 < self.attempts:
                        self._sleep(self.backoff_s * (attempt + 1))
        raise BrainUnavailable("Gemini did not answer: " + "; ".join(reasons))

    @staticmethod
    def _text(candidate: dict) -> str:
        return "".join(p.get("text", "") for p in (candidate.get("content") or {}).get("parts") or []
                       if not p.get("thought")).strip()

    def extract_json(self, *, purpose: str, system: str, user: str, schema: dict, tenant_id) -> dict:
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": redact_text(user)}]}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                     "responseJsonSchema": schema}}
        candidate = self._generate(body, purpose, tenant_id)
        if candidate.get("finishReason") not in (None, "STOP"):
            raise BrainUnavailable(f"Gemini stopped with {candidate.get('finishReason')}")
        try:
            data = json.loads(self._text(candidate))
        except ValueError as exc:
            raise BrainUnavailable(f"Gemini returned invalid JSON: {exc}") from exc
        return _check_required(data, schema, "Gemini")

    def run_tools(self, *, system: str, history: Sequence[dict], user_message: str, tools: Sequence,
                  execute: Callable[[str, dict], dict], tenant_id, purpose: str = "agent") -> ToolLoopResult:
        """LargeBrain.run_tools on Gemini: the model's own content (thought signatures included) is sent back
        within the turn; a safety stop or max tokens returns refused=True so the caller falls back to rules."""
        declarations = [{"name": t.name, "description": t.description, "parametersJsonSchema": t.input_schema}
                        for t in tools]
        schemas = {t.name: t.input_schema for t in tools}
        contents: List[dict] = [{"role": "model" if turn["role"] == "assistant" else "user",
                                 "parts": [{"text": redact_text(turn["content"])}]}
                                for turn in history if turn.get("content") and turn.get("role") in ("user", "assistant")]
        contents.append({"role": "user", "parts": [{"text": redact_text(user_message)}]})
        result = ToolLoopResult()
        while True:
            last_round = result.rounds >= self.max_tool_rounds
            body: Dict[str, Any] = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                                    "generationConfig": {"temperature": 0}}
            if declarations:
                body["tools"] = [{"functionDeclarations": declarations}]
                body["toolConfig"] = {"functionCallingConfig": {"mode": "NONE" if last_round else "AUTO"}}
            candidate = self._generate(body, purpose, tenant_id)
            reason = candidate.get("finishReason")
            result.stop_reason = reason
            parts = (candidate.get("content") or {}).get("parts") or []
            calls = [p["functionCall"] for p in parts if p.get("functionCall")]
            if reason not in (None, "STOP") and not calls:
                result.refused = True
                return result
            if not calls:
                result.text = self._text(candidate)
                return result
            if last_round:
                result.refused = True
                return result
            result.rounds += 1
            contents.append({"role": "model", "parts": parts})
            contents.append({"role": "user", "parts": [self._run_one(call, schemas, execute, result) for call in calls]})

    @staticmethod
    def _run_one(call: dict, schemas: dict, execute: Callable, result: ToolLoopResult) -> dict:
        name, args = call.get("name"), call.get("args")
        if args is None:
            args = {}
        try:
            if name not in schemas:
                raise ValueError(f"unknown tool {name}")
            if not isinstance(args, dict):
                raise ValueError("tool input is not a JSON object")
            jsonschema.validate(args, schemas[name])
        except (ValueError, jsonschema.ValidationError) as exc:
            message = getattr(exc, "message", None) or str(exc)
            result.trace.append({"name": name, "args": args, "error": message})
            return {"functionResponse": {"name": name or "unknown", "response": {"error": f"Invalid input: {message}"}}}
        outcome = execute(name, args)
        if not isinstance(outcome, dict):
            raise TypeError(f"tool {name} returned {type(outcome).__name__}, not a dict")
        result.trace.append({"name": name, "args": args, **({"error": outcome["error"]} if "error" in outcome
                                                            else {"result": outcome})})
        return {"functionResponse": {"name": name, "response": json.loads(json.dumps(redact_payload(outcome),
                                                                                     default=str))}}


class _Retryable(BrainUnavailable):
    """Busy (429/5xx) or slow: worth another try, or the fallback model."""


def _text_of(response) -> str:
    return "".join(getattr(block, "text", "") for block in (getattr(response, "content", None) or [])
                   if getattr(block, "type", None) == "text").strip()


# ---------------------------------------------------------------------- tiers

@dataclass
class TieredJsonBrain:
    """JSON extraction on the in-house model first (#818). The external model answers only when the in-house
    one raises BrainUnavailable. `last_provider` names which one answered the last call ("in_house_slm" or
    "gemini"). Build a new instance per use: it holds that per-call state."""

    IN_HOUSE, EXTERNAL = "in_house_slm", "gemini"

    first: object
    fallback: object
    last_provider: Optional[str] = field(default=None, init=False)

    def extract_json(self, *, purpose: str, system: str, user: str, schema: dict, tenant_id) -> dict:
        kwargs = dict(purpose=purpose, system=system, user=user, schema=schema, tenant_id=tenant_id)
        if self.first is not None:
            try:
                data = self.first.extract_json(**kwargs)
                self.last_provider = self.IN_HOUSE
                return data
            except BrainUnavailable as exc:
                if self.fallback is None:
                    raise
                logger.warning(f"[FlashBrain] in-house model failed for {purpose}, using Gemini: {exc}")
        if self.fallback is None:
            raise BrainUnavailable("no model is configured")
        data = self.fallback.extract_json(**kwargs)
        self.last_provider = self.EXTERNAL
        return data


@dataclass(frozen=True)
class Brains:
    small: Optional[SmallBrain] = None
    large: Optional[LargeBrain] = None
    small_offline_reason: Optional[str] = None  # why `small` is None, naming the setting
    large_offline_reason: Optional[str] = None

    def status(self) -> str:
        if self.small and self.large:
            return "full"
        if self.large:
            return "large_only"
        if self.small:
            return "small_only"
        return "rules"

    def offline_note(self) -> Optional[str]:
        parts = []
        if self.large is None:
            parts.append(f"my planning brain is offline because {self.large_offline_reason or 'it is not configured'}")
        if self.small is None:
            parts.append(f"my parsing model is offline because {self.small_offline_reason or 'it is not configured'}")
        if not parts:
            return None
        tail = " I'll ask for each detail explicitly." if self.large is None else ""
        return "Heads-up: " + "; ".join(parts) + "." + tail

    def without(self, which: str, reason: str) -> "Brains":
        """The same tiers with one brain taken offline for the rest of the turn (it just failed)."""
        if which == "large":
            return replace(self, large=None, large_offline_reason=reason)
        return replace(self, small=None, small_offline_reason=reason)


_clients: Dict[tuple, Any] = {}


def _anthropic_client(api_key: str, timeout_s: float):
    import anthropic

    key = (api_key, timeout_s)
    if key not in _clients:
        _clients[key] = anthropic.Anthropic(api_key=api_key, timeout=timeout_s, max_retries=1)
    return _clients[key]


def get_brains() -> Brains:
    """The configured tiers (FastAPI dependency and the default for services; tests override)."""
    if not settings.FLASH_AGENT_ENABLED:
        reason = "FLASH_AGENT_ENABLED is false"
        return Brains(small_offline_reason=reason, large_offline_reason=reason)
    large, large_reason = None, None
    gemini = _gemini_brain()  # any provider (#689): Gemini plans and parses when Claude is not configured
    # #739: try every connected model before reporting one offline. A Claude key without a model name falls back to Gemini.
    if not settings.ANTHROPIC_API_KEY or not settings.FLASH_LARGE_LLM_MODEL:
        large = gemini
        if gemini is None:
            large_reason = ("neither ANTHROPIC_API_KEY nor GEMINI_API_KEY is set"
                            if not settings.ANTHROPIC_API_KEY else "FLASH_LARGE_LLM_MODEL is not set")
    else:
        large = LargeBrain(client=_anthropic_client(settings.ANTHROPIC_API_KEY, settings.FLASH_LARGE_LLM_TIMEOUT_S),
                           model=settings.FLASH_LARGE_LLM_MODEL, effort=settings.FLASH_LARGE_LLM_EFFORT,
                           max_tokens=settings.FLASH_LARGE_LLM_MAX_TOKENS,
                           max_tool_rounds=settings.FLASH_LARGE_LLM_MAX_TOOL_ROUNDS,
                           fallbacks=settings.FLASH_LARGE_LLM_FALLBACKS_ENABLED)
    small, small_reason = small_tier(gemini)
    return Brains(small=small, large=large, small_offline_reason=small_reason, large_offline_reason=large_reason)


def small_tier(gemini: Optional["GeminiBrain"]) -> tuple:
    """The small tier (#818): the in-house model first, and the external model only when the in-house one is
    not configured or fails. Returns (brain, offline reason). With no in-house model, the external model alone
    (#739) is the small tier, as before."""
    if not settings.FLASH_SMALL_LLM_BASE_URL:
        in_house, reason = None, "FLASH_SMALL_LLM_BASE_URL is not set"
    elif not settings.FLASH_SMALL_LLM_MODEL:
        in_house, reason = None, "FLASH_SMALL_LLM_MODEL is not set"
    else:
        in_house, reason = SmallBrain(base_url=settings.FLASH_SMALL_LLM_BASE_URL, model=settings.FLASH_SMALL_LLM_MODEL,
                                      timeout_s=settings.FLASH_SMALL_LLM_TIMEOUT_S), None
    if in_house is None:
        return (gemini, None) if gemini is not None else (None, reason)
    return TieredJsonBrain(in_house, gemini), None


def _gemini_brain() -> Optional["GeminiBrain"]:
    import os

    from app.core.gemini_model import gemini_model

    if not gemini_configured():
        return None
    fallback = (os.getenv("GEMINI_FALLBACK_MODEL") or "gemini-flash-lite-latest").strip()
    models = [gemini_model()] + ([fallback] if fallback and fallback != gemini_model() else [])
    return GeminiBrain(api_key=os.getenv("GEMINI_API_KEY", "").strip(), models=models,
                       timeout_s=float(os.getenv("FLASH_GEMINI_TIMEOUT_S", "45")),
                       max_tool_rounds=settings.FLASH_LARGE_LLM_MAX_TOOL_ROUNDS,
                       attempts=int(os.getenv("FLASH_GEMINI_ATTEMPTS", "2")))


TEXT_SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"],
               "additionalProperties": False}


def claude_text(*, purpose: str, prompt: str, tenant_id) -> str:
    """One answer from Claude for callers built around a "prompt in, text out" model (the desire
    intelligence narrative and signals were written for Gemini). Raises BrainUnavailable when no
    Claude is configured or it gives no usable answer; input is redacted like every LargeBrain call."""
    large = get_brains().large
    if large is None:
        raise BrainUnavailable("No AI model is configured (ANTHROPIC_API_KEY or GEMINI_API_KEY)")
    data = large.extract_json(purpose=purpose, system="Answer the request. Put your whole answer in the text field.",
                              user=prompt, schema=TEXT_SCHEMA, tenant_id=tenant_id)
    return data["text"].strip()


def gemini_configured() -> bool:
    import os
    key = os.getenv("GEMINI_API_KEY", "").strip()
    return bool(key) and not key.lower().startswith(("your_", "changeme"))
