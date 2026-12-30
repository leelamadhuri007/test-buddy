"""AI providers behind one interface, so Test Buddy is not tied to one company.

Every provider answers ask_json(system, prompt, schema) with JSON (an AIAnswer). Chosen with environment variables
only; keys are never stored, logged or sent anywhere but to the provider:

    TB_AI_PROVIDER   claude | openai | gemini | ollama | copilot | mock      (unset: AI is off)
    TB_AI_MODEL      the model; Claude defaults to claude-opus-5-5, the others need it (e.g. llama3.1 for Ollama)
    ANTHROPIC_API_KEY    Claude (or sign in once with `ant auth login`)
    OPENAI_API_KEY       OpenAI       (TB_OPENAI_URL for another OpenAI-compatible server)
    GEMINI_API_KEY       Google Gemini
    (copilot)            GitHub Copilot via the official Copilot CLI: `copilot login` once, no key here
    OLLAMA_HOST          Ollama on this computer, default http://127.0.0.1:11434 (free, no key)
    TB_AI_TIMEOUT        seconds to wait for an answer, default 180

"mock" answers without any AI, from fixed rules, and every answer says so (AIAnswer.mock is True). It exists so
the app can be developed and demonstrated without a key; it is never presented as AI.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Callable

from ..hints import python

CLAUDE_DEFAULT_MODEL = "claude-opus-5-5"
# Claude models that accept server-side refusal fallbacks (fallbacks="default").
CLAUDE_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}
# Published prices in US dollars per million tokens (input, output), for the cost estimate. Other providers' prices
# are not known to Test Buddy, so their cost is shown as unknown rather than guessed.
CLAUDE_PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
                 "claude-fable-5-2": (8.0, 40.0), "claude-opus-5": (5.0, 25.0)}
ALIASES = {"anthropic": "claude", "google": "gemini", "chatgpt": "openai", "github": "copilot", "github-copilot": "copilot"}


class AIError(Exception):
    """The provider could not give an answer (network, refused key, bad answer...)."""


class AISetupError(AIError):
    """AI is not set up, or set up incompletely."""


@dataclass
class AIAnswer:
    data: dict
    provider: str
    model: str
    mock: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    cost_usd: float | None = None

    def usage(self) -> dict:
        d = asdict(self)
        d.pop("data")
        return d


def _timeout() -> float:
    try:
        return float(os.environ.get("TB_AI_TIMEOUT") or 180)
    except ValueError:
        return 180.0


def _post_json(url: str, body: dict, headers: dict, provider: str, secret: str = "") -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "TestBuddy", **headers})
    from ..redact import mask_text
    hide = (lambda s: mask_text(s, (secret,) if secret else ()))       # the key itself, and anything key-shaped
    try:
        with urllib.request.urlopen(req, timeout=_timeout()) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        try:
            err = json.loads(text)
            err = err[0] if isinstance(err, list) and err else err
            msg = (err.get("error") or {}).get("message") if isinstance(err.get("error"), dict) else err.get("error")
        except (ValueError, AttributeError):
            msg = None
        hint = {401: " The key was refused: check it.", 403: " The key is not allowed to use this model.",
                404: " Check the model name (TB_AI_MODEL).", 429: " Too many requests or no credit left."}.get(e.code, "")
        raise AIError(hide(f"{provider} answered HTTP {e.code}: {msg or text[:200]}.{hint}")) from None
    except (urllib.error.URLError, OSError) as e:
        where = urllib.parse.urlparse(url).netloc
        raise AIError(hide(f"Could not reach {provider} at {where}: {getattr(e, 'reason', e)}")) from None
    except ValueError:
        raise AIError(f"{provider} did not answer with JSON.") from None


def extract_json(text: str) -> dict | None:
    """The JSON object in an answer: the whole text, a ```json block, or the outermost {...}. None if there is none."""
    text = (text or "").strip()
    candidates = [text]
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if m:
        candidates.append(m.group(1))
    if "{" in text and "}" in text:
        candidates.append(text[text.index("{"): text.rindex("}") + 1])
    for c in candidates:
        try:
            data = json.loads(c)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _b64(images) -> list[str]:
    import base64
    return [base64.b64encode(i).decode("ascii") for i in images or []]


def _parse(text: str, provider: str) -> dict:
    data = extract_json(text)
    if data is None:
        raise AIError(f"{provider} did not answer with a JSON object.")
    return data


class Provider:
    name = ""
    label = ""
    mock = False
    needs_model = True
    key_env = ""

    def __init__(self, model: str = ""):
        self.model = model

    def missing(self) -> list[str]:
        out = []
        if self.key_env and not os.environ.get(self.key_env):
            out.append(self.key_env)
        if self.needs_model and not self.model:
            out.append("TB_AI_MODEL")
        return out

    sees_images = True                      # can look at screenshots (images: PNG bytes)

    def ask_json(self, system: str, prompt: str, schema: dict, mock_answer: Callable[[], dict] | None = None,
                 images: list[bytes] | None = None) -> AIAnswer:
        raise NotImplementedError


class ClaudeProvider(Provider):
    name, label, needs_model, key_env = "claude", "Claude (Anthropic)", False, "ANTHROPIC_API_KEY"

    def __init__(self, model: str = ""):
        super().__init__(model or CLAUDE_DEFAULT_MODEL)

    def missing(self) -> list[str]:
        # The SDK also finds credentials from `ant auth login`, so a missing key is only a warning.
        if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_PROFILE"):
            return []
        return ["ANTHROPIC_API_KEY (or sign in with `ant auth login`)"]

    def ask_json(self, system, prompt, schema, mock_answer=None, images=None):
        try:
            import anthropic
        except ImportError:
            # never "pip install testbuddy...": that name on PyPI is not ours (requirements/README.md)
            raise AISetupError("The Claude package is not installed. In the Test Buddy folder run: "
                               f'{python()} -m pip install -e "engine[claude]"  (or only the package itself: '
                               f"{python()} -m pip install anthropic)") from None
        client = anthropic.Anthropic(timeout=_timeout(), max_retries=2)
        extra = {}
        if self.model in CLAUDE_FALLBACK_MODELS:      # if a safety check declines, the API retries on another model
            extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        start = time.monotonic()
        try:
            r = client.beta.messages.create(
                model=self.model, max_tokens=16000, system=system,
                messages=[{"role": "user", "content": [
                    *({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}}
                      for b64 in _b64(images)),
                    {"type": "text", "text": prompt}]}],
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
                **extra)
        except anthropic.AuthenticationError:
            raise AIError("Claude refused the key: check ANTHROPIC_API_KEY (or run `ant auth login`).") from None
        except anthropic.PermissionDeniedError:
            raise AIError("This Claude key may not use this model.") from None
        except anthropic.NotFoundError:
            raise AIError(f"Claude does not know the model {self.model}: check TB_AI_MODEL.") from None
        except anthropic.RateLimitError:
            raise AIError("Claude is busy or the account has no credit left. Try again later.") from None
        except anthropic.APIStatusError as e:
            if "credit balance" in str(e.message).lower():
                raise AIError("The Claude account has no credit left: add credits in the Claude Console "
                              "(Settings > Billing), or use another provider.") from None
            from ..redact import mask_text
            raise AIError(mask_text(f"Claude answered HTTP {e.status_code}: {e.message}")) from None
        except anthropic.APIConnectionError:
            raise AIError("Could not reach Claude: check the internet connection.") from None
        if r.stop_reason == "refusal":
            raise AIError("Claude declined this request.")
        if r.stop_reason == "max_tokens":
            raise AIError("Claude's answer was too long and was cut off. Try a shorter request.")
        text = next((b.text for b in r.content if b.type == "text"), "")
        usage = r.usage
        tin, tout = usage.input_tokens or 0, usage.output_tokens or 0
        price = CLAUDE_PRICES.get(r.model or self.model)
        cost = round((tin * price[0] + tout * price[1]) / 1e6, 6) if price else None
        return AIAnswer(_parse(text, "Claude"), self.name, r.model or self.model, False, tin, tout,
                        round(time.monotonic() - start, 2), cost)


class OpenAIProvider(Provider):
    name, label, key_env = "openai", "OpenAI", "OPENAI_API_KEY"

    def ask_json(self, system, prompt, schema, mock_answer=None, images=None):
        key = os.environ["OPENAI_API_KEY"]
        base = (os.environ.get("TB_OPENAI_URL") or "https://api.openai.com/v1").rstrip("/")
        start = time.monotonic()
        body = {"model": self.model, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system + "\nAnswer with one JSON object only."},
                             {"role": "user", "content": [
                                 {"type": "text", "text": prompt},
                                 *({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
                                   for b64 in _b64(images))] if images else prompt}]}
        r = _post_json(f"{base}/chat/completions", body, {"Authorization": f"Bearer {key}"}, "OpenAI", key)
        try:
            choice = r["choices"][0]
            text = choice["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise AIError("OpenAI's answer had no message.") from None
        if choice.get("finish_reason") == "length":
            raise AIError("OpenAI's answer was too long and was cut off.")
        u = r.get("usage") or {}
        return AIAnswer(_parse(text, "OpenAI"), self.name, r.get("model") or self.model, False,
                        u.get("prompt_tokens", 0), u.get("completion_tokens", 0), round(time.monotonic() - start, 2))


class GeminiProvider(Provider):
    name, label, key_env = "gemini", "Google Gemini", "GEMINI_API_KEY"

    def ask_json(self, system, prompt, schema, mock_answer=None, images=None):
        key = os.environ["GEMINI_API_KEY"]
        base = (os.environ.get("TB_GEMINI_URL") or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        start = time.monotonic()
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [
                    *({"inline_data": {"mime_type": "image/png", "data": b64}} for b64 in _b64(images)),
                    {"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json"}}
        url = f"{base}/models/{urllib.parse.quote(self.model)}:generateContent"
        r = _post_json(url, body, {"x-goog-api-key": key}, "Gemini", key)
        try:
            cand = r["candidates"][0]
            text = "".join(p.get("text", "") for p in cand["content"]["parts"])
        except (KeyError, IndexError, TypeError):
            reason = (r.get("promptFeedback") or {}).get("blockReason")
            raise AIError(f"Gemini gave no answer{f' (blocked: {reason})' if reason else ''}.") from None
        if cand.get("finishReason") == "MAX_TOKENS":
            raise AIError("Gemini's answer was too long and was cut off.")
        u = r.get("usageMetadata") or {}
        return AIAnswer(_parse(text, "Gemini"), self.name, self.model, False, u.get("promptTokenCount", 0),
                        u.get("candidatesTokenCount", 0), round(time.monotonic() - start, 2))


class OllamaProvider(Provider):
    name, label = "ollama", "Ollama (on this computer, free)"

    def host(self) -> str:
        return (os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")

    def ask_json(self, system, prompt, schema, mock_answer=None, images=None):
        start = time.monotonic()
        user = {"role": "user", "content": prompt, **({"images": _b64(images)} if images else {})}
        body = {"model": self.model, "stream": False, "format": schema,
                "messages": [{"role": "system", "content": system}, user]}
        try:
            r = _post_json(f"{self.host()}/api/chat", body, {}, "Ollama")
        except AIError as e:
            if "Could not reach" in str(e):
                raise AIError(f"{e}. Is Ollama installed and running? (https://ollama.com, then: ollama pull {self.model})") from None
            raise
        text = (r.get("message") or {}).get("content", "")
        return AIAnswer(_parse(text, "Ollama"), self.name, r.get("model") or self.model, False,
                        r.get("prompt_eval_count", 0), r.get("eval_count", 0), round(time.monotonic() - start, 2), 0.0)


class CopilotCLIProvider(Provider):
    """GitHub Copilot through GitHub's official Copilot CLI (`copilot`), with the person's own Copilot subscription.

    Locked down: the prompt goes on standard input (never on the command line, so nothing in it can act as a
    command), the CLI runs in a new empty folder, its shell, file-writing and web tools are denied, and it may not
    stop to ask questions. Without approval flags the CLI also refuses any other action that would need approval.
    It can only answer."""
    name, label, needs_model = "copilot", "GitHub Copilot (Copilot CLI)", False
    sees_images = False                     # the CLI takes text only: agents send it the screen as text
    FLAGS = ["-s", "--no-ask-user", "--deny-tool=shell", "--deny-tool=write", "--deny-tool=url"]

    def command(self) -> list[str] | None:
        exe = os.environ.get("TB_COPILOT_COMMAND") or shutil.which("copilot")
        return [exe] if exe else None

    def missing(self) -> list[str]:
        return [] if self.command() else ["the copilot command (install: npm install -g @github/copilot, then run: copilot login)"]

    def ask_json(self, system, prompt, schema, mock_answer=None, images=None):
        cmd = self.command()
        if not cmd:
            raise AISetupError("The Copilot CLI is not installed: npm install -g @github/copilot, then run: copilot login")
        if self.model and not re.fullmatch(r"[A-Za-z0-9._:/-]{1,80}", self.model):
            raise AISetupError("TB_AI_MODEL may only contain letters, digits and . _ : / -")
        args = cmd + self.FLAGS + ([f"--model={self.model}"] if self.model else [])
        text = f"{system}\n{prompt}\nAnswer with only the JSON object, no other text."
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("COPILOT_ALLOW_ALL", "COPILOT_ASSISTED_APPROVAL")}
        start = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="testbuddy-copilot-") as empty:
            try:
                r = subprocess.run(args, input=text, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", cwd=empty, env=env, timeout=_timeout())
            except subprocess.TimeoutExpired:
                raise AIError(f"Copilot did not answer within {_timeout():.0f} seconds (TB_AI_TIMEOUT).") from None
            except OSError as e:
                raise AIError(f"Could not start the copilot command: {e}") from None
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "").strip()[-400:]
            hint = " Sign in once with: copilot login" if re.search(r"(?i)log ?in|auth|token", msg) else ""
            raise AIError(f"Copilot CLI stopped (code {r.returncode}): {msg or 'no message'}.{hint}")
        return AIAnswer(_parse(r.stdout, "Copilot"), self.name, self.model or "Copilot's default model", False, 0, 0,
                        round(time.monotonic() - start, 2), None)


class MockProvider(Provider):
    name, label, mock, needs_model = "mock", "Mock (no AI: fixed rules, for trying the app)", True, False

    def __init__(self, model: str = ""):
        super().__init__("mock")

    def ask_json(self, system, prompt, schema, mock_answer=None, images=None):
        if mock_answer is None:
            raise AIError("The mock provider has no fixed answer for this task.")
        return AIAnswer(mock_answer(), self.name, "mock", True, 0, 0, 0.0, 0.0)


PROVIDERS: dict[str, type[Provider]] = {p.name: p for p in
                                        (ClaudeProvider, OpenAIProvider, GeminiProvider, OllamaProvider,
                                         CopilotCLIProvider, MockProvider)}


def chosen() -> str:
    name = (os.environ.get("TB_AI_PROVIDER") or "").strip().lower()
    return ALIASES.get(name, name)


def get_provider() -> Provider:
    """The configured provider, or AISetupError saying exactly what is missing."""
    name = chosen()
    if not name:
        raise AISetupError("AI is off: set TB_AI_PROVIDER to claude, openai, gemini, ollama or copilot "
                           "(or mock to try the app without AI).")
    if name not in PROVIDERS:
        raise AISetupError(f"Unknown TB_AI_PROVIDER '{name}': use claude, openai, gemini, ollama, copilot or mock.")
    p = PROVIDERS[name](os.environ.get("TB_AI_MODEL", "").strip())
    missing = p.missing()
    if missing and not (name == "claude" and missing[0].startswith("ANTHROPIC_API_KEY")):
        raise AISetupError(f"{p.label} is not set up: set {', '.join(missing)}.")
    return p


def status() -> dict:
    """What is set up. Never contains a key."""
    name = chosen()
    if not name:
        return {"provider": "", "label": "AI is off", "configured": False, "mock": False, "model": "",
                "missing": ["TB_AI_PROVIDER"], "note": "Set TB_AI_PROVIDER to claude, openai, gemini, ollama or copilot, "
                "or to mock to try the app without AI."}
    if name not in PROVIDERS:
        return {"provider": name, "label": "Unknown provider", "configured": False, "mock": False, "model": "",
                "missing": ["TB_AI_PROVIDER"], "note": "Use claude, openai, gemini, ollama, copilot or mock."}
    p = PROVIDERS[name](os.environ.get("TB_AI_MODEL", "").strip())
    missing = p.missing()
    note = ""
    if p.mock:
        note = "No AI is used: answers come from fixed rules and are labelled MOCK."
    elif name == "claude" and missing:
        note = "No ANTHROPIC_API_KEY is set; this works only if you signed in with `ant auth login`."
        missing = []
    elif name == "copilot":
        note = ("Uses your GitHub Copilot subscription through GitHub's Copilot CLI. Its shell, file and web "
                "tools are turned off: it can only answer.")
    elif name == "ollama":
        note = f"Ollama at {p.host()} (runs on this computer, no key, no cost)."
    return {"provider": name, "label": p.label, "configured": not missing, "mock": p.mock, "model": p.model,
            "missing": missing, "note": note}
