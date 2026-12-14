"""Shared structured-JSON LLM router for `covenant compile` and `llm_review`.

Supports zero-dependency HTTP backends (OpenAI-compatible and Google Gemini REST APIs),
the optional Anthropic SDK (`covenant-agents[anthropic]`), and headless CLI backends
(`claude -p`, `codex exec`, `gemini -p`).
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

BACKENDS = ("auto", "anthropic", "api", "openai", "gemini", "claude-code", "codex-cli", "gemini-cli")

DEFAULT_MODELS: dict[str, dict[str, str]] = {
    "compile": {
        "anthropic": "claude-opus-5-5",
        "openai": "gpt-5",
        "gemini": "gemini-2.5-pro",
    },
    "review": {
        "anthropic": "claude-sonnet-5-5",
        "openai": "gpt-5-mini",
        "gemini": "gemini-2.5-flash",
    },
}

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
_CMD_UNSAFE = set('&|<>^%"\n')


class LLMError(RuntimeError):
    """Raised when an LLM backend cannot complete a structured request."""


def normalize_backend(name: str) -> str:
    key = name.strip().lower()
    if key == "api":
        return "anthropic"
    if key == "claude":
        return "claude-code"
    if key == "codex":
        return "codex-cli"
    return key


def resolve_backend(
    backend: str = "auto",
    env: Mapping[str, str] | None = None,
    *,
    for_review: bool = False,
) -> str:
    """Choose a concrete backend name (`anthropic`, `openai`, `gemini`, `claude-code`, `codex-cli`, `gemini-cli`)."""
    source = os.environ if env is None else env
    chosen = normalize_backend(backend)
    if chosen != "auto":
        if chosen not in ("anthropic", "openai", "gemini", "claude-code", "codex-cli", "gemini-cli"):
            raise LLMError(
                f"unknown backend {backend!r} (auto, anthropic, openai, gemini, claude-code, codex-cli, gemini-cli, offline)"
            )
        return chosen
    if for_review and source.get("COVENANT_REVIEW_BACKEND"):
        return resolve_backend(source["COVENANT_REVIEW_BACKEND"], source, for_review=False)
    if source.get("COVENANT_LLM_BACKEND"):
        return resolve_backend(source["COVENANT_LLM_BACKEND"], source, for_review=False)
    if source.get("COVENANT_LLM_BASE_URL"):
        return "openai"
    if source.get("ANTHROPIC_API_KEY") or source.get("ANTHROPIC_AUTH_TOKEN"):
        return "anthropic"
    if source.get("OPENAI_API_KEY"):
        return "openai"
    if source.get("GEMINI_API_KEY") or source.get("GOOGLE_API_KEY"):
        return "gemini"
    if shutil.which("claude"):
        return "claude-code"
    if shutil.which("codex"):
        return "codex-cli"
    if shutil.which("gemini"):
        return "gemini-cli"
    raise LLMError(
        "No LLM backend configured: set ANTHROPIC_API_KEY, OPENAI_API_KEY, or GEMINI_API_KEY, "
        "set COVENANT_LLM_BASE_URL for an OpenAI-compatible server, log in to Claude Code / Codex / Gemini CLI, "
        "or use --offline."
    )


def endpoint_note(env: Mapping[str, str] | None = None, backend: str = "auto") -> str | None:
    """Warn when a third-party base URL env var would silently redirect API requests."""
    source = os.environ if env is None else env
    norm = normalize_backend(backend)
    if norm in ("auto", "anthropic") and not source.get("COVENANT_ANTHROPIC_BASE_URL"):
        url = source.get("ANTHROPIC_BASE_URL")
        if url:
            host = urlparse(url).hostname or url
            if host != "anthropic.com" and not host.endswith(".anthropic.com"):
                return (
                    f"ANTHROPIC_BASE_URL points at {host}, so the instruction is sent there, not to Anthropic. "
                    "Set COVENANT_ANTHROPIC_BASE_URL=https://api.anthropic.com to override it for Covenant only."
                )
    if norm in ("auto", "openai") and not source.get("COVENANT_LLM_BASE_URL"):
        url = source.get("OPENAI_BASE_URL")
        if url:
            host = urlparse(url).hostname or url
            if host != "openai.com" and not host.endswith(".openai.com"):
                return (
                    f"OPENAI_BASE_URL points at {host}, so the instruction is sent there, not to OpenAI. "
                    "Set COVENANT_LLM_BASE_URL=https://api.openai.com/v1 to override it for Covenant only."
                )
    return None


def _strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Ensure every object node has `additionalProperties: false` and all properties required (OpenAI strict mode)."""
    out = copy.deepcopy(schema)

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "object" or "properties" in node:
            props = node.get("properties")
            if isinstance(props, dict):
                node["required"] = list(props.keys())
                node["additionalProperties"] = False
                for v in props.values():
                    walk(v)
        if "items" in node:
            walk(node["items"])
        for key in ("$defs", "definitions"):
            defs = node.get(key)
            if isinstance(defs, dict):
                for v in defs.values():
                    walk(v)
        for key in ("anyOf", "oneOf", "allOf"):
            seq = node.get(key)
            if isinstance(seq, list):
                for v in seq:
                    walk(v)

    walk(out)
    return out


def _extract_json_text(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    return text


def _http_json_post(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int = 180) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # user-configured / official HTTPS API host
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
        except OSError:
            pass
        raise _HttpStatusError(exc.code, detail or str(exc.reason)) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise LLMError(f"Can't reach {urlparse(url).hostname or url}: {exc}. Check the network, or use --offline.") from exc
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise LLMError(f"Endpoint returned non-JSON output: {raw[:200]}") from exc
    if not isinstance(parsed, dict):
        raise LLMError("Endpoint returned unexpected JSON shape.")
    return parsed


class _HttpStatusError(LLMError):
    def __init__(self, status: int, detail: str):
        self.status = status
        self.detail = detail
        super().__init__(f"API error {status}: {detail}")


def _call_anthropic(
    system: str,
    user: str,
    schema: dict[str, Any],
    *,
    model: str,
    max_tokens: int,
    effort: str | None,
    env: Mapping[str, str],
) -> dict[str, Any]:
    try:
        import anthropic as _anthropic_mod
    except ImportError as exc:
        raise LLMError(
            "Install the API extra with `pip install 'covenant-agents[anthropic]'`, "
            "or use --backend openai / gemini / claude-code / codex-cli / gemini-cli / offline."
        ) from exc

    anthropic: Any = _anthropic_mod
    base_url = env.get("COVENANT_ANTHROPIC_BASE_URL")
    client: Any = anthropic.Anthropic(**({"base_url": base_url} if base_url else {}))
    try:
        if effort:
            response = client.beta.messages.create(
                model=model,
                max_tokens=max_tokens,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                system=system,
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
                messages=[{"role": "user", "content": user}],
            )
        else:
            response = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                output_config={"format": {"type": "json_schema", "schema": schema}},
                messages=[{"role": "user", "content": user}],
            )
    except anthropic.AuthenticationError as exc:
        raise LLMError("Anthropic API credentials are missing or invalid. Set ANTHROPIC_API_KEY, or use --offline.") from exc
    except anthropic.PermissionDeniedError as exc:
        raise LLMError(f"The API key can't use {model}: {exc.message}") from exc
    except anthropic.NotFoundError as exc:
        raise LLMError(f"Model {model!r} not found: {exc.message}") from exc
    except anthropic.RateLimitError as exc:
        raise LLMError("Rate limited by the Anthropic API; try again shortly.") from exc
    except anthropic.BadRequestError as exc:
        raise LLMError(f"The API rejected the request: {exc.message}") from exc
    except anthropic.APIStatusError as exc:
        raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise LLMError("Can't reach the Anthropic API. Check the network, or use --offline.") from exc
    except anthropic.AnthropicError as exc:
        raise LLMError(f"{exc}. Set ANTHROPIC_API_KEY, or use --offline.") from exc

    if getattr(response, "stop_reason", None) == "refusal":
        raise LLMError("The model declined to process this instruction.")
    if getattr(response, "stop_reason", None) == "max_tokens":
        raise LLMError("The response was cut off (max_tokens); shorten the instruction.")
    text = next((b.text for b in response.content if getattr(b, "type", "") == "text"), None)
    if not text:
        raise LLMError("The model returned no structured output.")
    try:
        data = json.loads(_extract_json_text(text))
    except ValueError as exc:
        raise LLMError(f"The model returned invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("The model returned a non-object JSON value.")
    return data


def _call_openai(
    system: str,
    user: str,
    schema: dict[str, Any],
    *,
    schema_name: str,
    model: str,
    max_tokens: int,
    env: Mapping[str, str],
) -> dict[str, Any]:
    base_url = (env.get("COVENANT_LLM_BASE_URL") or env.get("OPENAI_BASE_URL") or DEFAULT_OPENAI_BASE_URL).rstrip("/")
    api_key = env.get("OPENAI_API_KEY") or env.get("COVENANT_LLM_API_KEY") or ""
    host = urlparse(base_url).hostname or ""
    is_local = host in ("localhost", "127.0.0.1", "::1")
    if not api_key and not is_local and not env.get("COVENANT_LLM_BASE_URL"):
        raise LLMError("OpenAI API key is missing. Set OPENAI_API_KEY, set COVENANT_LLM_BASE_URL, or use --offline.")
    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    strict = _strict_schema(schema)
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema", "json_schema": {"name": schema_name, "strict": True, "schema": strict}},
        "max_completion_tokens": max_tokens,
    }
    try:
        resp = _http_json_post(url, body, headers)
    except _HttpStatusError as exc:
        if exc.status == 401:
            raise LLMError("OpenAI-compatible API credentials are missing or invalid. Check OPENAI_API_KEY.") from exc
        if exc.status == 429:
            raise LLMError("Rate limited by the OpenAI-compatible API; try again shortly.") from exc
        if exc.status == 400 and any(k in exc.detail.lower() for k in ("response_format", "json_schema", "max_completion_tokens")):
            # Fallback for Ollama / vLLM / older OpenAI-compatible servers.
            fallback_sys = f"{system}\n\nRespond with ONLY a JSON object matching this JSON Schema:\n{json.dumps(strict)}"
            fallback_body: dict[str, Any] = {
                "model": model,
                "messages": [{"role": "system", "content": fallback_sys}, {"role": "user", "content": user}],
                "response_format": {"type": "json_object"},
                "max_tokens": max_tokens,
            }
            resp = _http_json_post(url, fallback_body, headers)
        else:
            raise LLMError(f"OpenAI-compatible API error {exc.status}: {exc.detail}") from exc

    choices = resp.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMError("The model returned no choices.")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if isinstance(message, dict) and message.get("refusal"):
        raise LLMError(f"The model declined to process this request: {message['refusal']}")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise LLMError("The model returned empty content.")
    try:
        data = json.loads(_extract_json_text(content))
    except ValueError as exc:
        raise LLMError(f"The model returned invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("The model returned a non-object JSON value.")
    return data


def _call_gemini(
    system: str,
    user: str,
    schema: dict[str, Any],
    *,
    model: str,
    max_tokens: int,
    env: Mapping[str, str],
) -> dict[str, Any]:
    api_key = env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY") or ""
    if not api_key:
        raise LLMError("Gemini API key is missing. Set GEMINI_API_KEY (or GOOGLE_API_KEY), or use --offline.")
    base_url = (env.get("COVENANT_GEMINI_BASE_URL") or DEFAULT_GEMINI_BASE_URL).rstrip("/")
    url = f"{base_url}/v1beta/models/{model}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
            "maxOutputTokens": max_tokens,
        },
    }
    try:
        resp = _http_json_post(url, body, {"x-goog-api-key": api_key})
    except _HttpStatusError as exc:
        if exc.status in (401, 403):
            raise LLMError("Gemini API credentials are missing or invalid. Check GEMINI_API_KEY.") from exc
        if exc.status == 429:
            raise LLMError("Rate limited by the Gemini API; try again shortly.") from exc
        raise LLMError(f"Gemini API error {exc.status}: {exc.detail}") from exc

    candidates = resp.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise LLMError("Gemini returned no candidates.")
    parts = (candidates[0].get("content") or {}).get("parts") if isinstance(candidates[0], dict) else None
    text = next((p.get("text") for p in (parts or []) if isinstance(p, dict) and isinstance(p.get("text"), str)), None)
    if not text:
        raise LLMError("Gemini returned no text output.")
    try:
        data = json.loads(_extract_json_text(text))
    except ValueError as exc:
        raise LLMError(f"Gemini returned invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("Gemini returned a non-object JSON value.")
    return data


def _call_claude_cli(
    system: str,
    user: str,
    schema: dict[str, Any],
    *,
    model: str | None,
    runner: Any,
    timeout: int,
) -> dict[str, Any]:
    exe = shutil.which("claude")
    if not exe and runner is None:
        raise LLMError("Claude Code isn't installed (`claude`), so set an API key or use --offline.")
    exe_str = exe or "claude"
    cmd = [
        exe_str, "-p", "--restricted", "--strict-mcp-config", "--tools", "", "--no-session-persistence",
        "--output-format", "json", "--json-schema", json.dumps(schema),
    ]
    if exe_str.lower().endswith((".cmd", ".bat")) and _CMD_UNSAFE & set(system):
        stdin_text = f"{system}\n\n{user}"
    else:
        cmd += ["--system-prompt", system]
        stdin_text = user
    if model:
        cmd += ["--model", model]
    with tempfile.TemporaryDirectory(prefix="covenant-llm-") as empty:
        try:
            r = (runner or subprocess.run)(
                cmd, input=stdin_text, capture_output=True, text=True, encoding="utf-8", timeout=timeout, cwd=empty,
            )
        except subprocess.TimeoutExpired as exc:
            raise LLMError(f"Claude Code didn't answer within {timeout}s; try again or use --offline.") from exc
    try:
        out = json.loads(r.stdout)
    except ValueError:
        detail = (r.stderr or r.stdout).strip()[-300:]
        raise LLMError(f"Claude Code failed (exit {r.returncode}): {detail or 'no output'}") from None
    if out.get("is_error"):
        message = str(out.get("result") or out.get("api_error_status") or "unknown error")
        if "login" in message.lower():
            raise LLMError("Claude Code isn't logged in. Run `claude` and /login, set an API key, or use --offline.")
        raise LLMError(f"Claude Code reported an error: {message}")
    data = out.get("structured_output")
    if not isinstance(data, dict):
        raise LLMError("Claude Code returned no structured output; try again or use --offline.")
    return data


def _call_codex_cli(
    system: str,
    user: str,
    schema: dict[str, Any],
    *,
    model: str | None,
    runner: Any,
    timeout: int,
) -> dict[str, Any]:
    exe = shutil.which("codex")
    if not exe and runner is None:
        raise LLMError("Codex CLI isn't installed (`codex`), so set an API key or use --offline.")
    exe_str = exe or "codex"
    strict = _strict_schema(schema)
    with tempfile.TemporaryDirectory(prefix="covenant-codex-") as empty:
        schema_path = Path(empty) / "schema.json"
        schema_path.write_text(json.dumps(strict), encoding="utf-8")
        cmd = [exe_str, "exec", "--sandbox", "read-only", "--output-schema", str(schema_path)]
        if model:
            cmd += ["-m", model]
        prompt = f"{system}\n\n{user}"
        try:
            r = (runner or subprocess.run)(
                cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", timeout=timeout, cwd=empty,
            )
        except subprocess.TimeoutExpired as exc:
            raise LLMError(f"Codex CLI didn't answer within {timeout}s; try again or use --offline.") from exc
    if r.returncode != 0 and not (r.stdout or "").strip():
        detail = (r.stderr or r.stdout).strip()[-300:]
        raise LLMError(f"Codex CLI failed (exit {r.returncode}): {detail or 'no output'}")
    try:
        data = json.loads(_extract_json_text(r.stdout))
    except ValueError:
        detail = (r.stderr or r.stdout).strip()[-300:]
        raise LLMError(f"Codex CLI returned non-JSON output (exit {r.returncode}): {detail or 'no output'}") from None
    if not isinstance(data, dict):
        raise LLMError("Codex CLI returned a non-object JSON value.")
    return data


def _call_gemini_cli(
    system: str,
    user: str,
    schema: dict[str, Any],
    *,
    model: str | None,
    runner: Any,
    timeout: int,
) -> dict[str, Any]:
    exe = shutil.which("gemini")
    if not exe and runner is None:
        raise LLMError("Gemini CLI isn't installed (`gemini`), so set an API key or use --offline.")
    exe_str = exe or "gemini"
    cmd = [exe_str, "-p", "", "--output-format", "json"]
    if model:
        cmd += ["-m", model]
    prompt = (
        f"{system}\n\nRespond with ONLY a valid JSON object matching this JSON Schema (no markdown fences):\n"
        f"{json.dumps(schema)}\n\n{user}"
    )
    with tempfile.TemporaryDirectory(prefix="covenant-gemini-") as empty:
        try:
            r = (runner or subprocess.run)(
                cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", timeout=timeout, cwd=empty,
            )
        except subprocess.TimeoutExpired as exc:
            raise LLMError(f"Gemini CLI didn't answer within {timeout}s; try again or use --offline.") from exc
    try:
        envelope = json.loads(r.stdout)
    except ValueError:
        detail = (r.stderr or r.stdout).strip()[-300:]
        raise LLMError(f"Gemini CLI failed (exit {r.returncode}): {detail or 'no output'}") from None
    if isinstance(envelope, dict) and envelope.get("error"):
        raise LLMError(f"Gemini CLI reported an error: {envelope['error']}")
    raw_response = envelope.get("response") if isinstance(envelope, dict) else None
    if not isinstance(raw_response, str) or not raw_response.strip():
        raise LLMError("Gemini CLI returned no response.")
    try:
        data = json.loads(_extract_json_text(raw_response))
    except ValueError as exc:
        raise LLMError(f"Gemini CLI response was not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("Gemini CLI returned a non-object JSON value.")
    return data


def complete_json(
    system: str,
    user: str,
    schema: dict[str, Any],
    *,
    schema_name: str = "covenant_response",
    backend: str = "auto",
    model: str | None = None,
    task: str = "compile",
    max_tokens: int = 16000,
    effort: str | None = None,
    env: Mapping[str, str] | None = None,
    runner: Any = None,
    timeout: int = 300,
) -> dict[str, Any]:
    """Run a structured-JSON prompt against the selected or auto-detected LLM backend."""
    source = os.environ if env is None else env
    resolved = resolve_backend(backend, source, for_review=(task == "review"))
    chosen_model = (
        model
        or (source.get("COVENANT_REVIEW_MODEL") if task == "review" else None)
        or source.get("COVENANT_LLM_MODEL")
        or DEFAULT_MODELS.get(task, DEFAULT_MODELS["compile"]).get(resolved)
    )
    if resolved == "anthropic":
        return _call_anthropic(
            system, user, schema,
            model=chosen_model or DEFAULT_MODELS["compile"]["anthropic"],
            max_tokens=max_tokens, effort=effort, env=source,
        )
    if resolved == "openai":
        return _call_openai(
            system, user, schema,
            schema_name=schema_name,
            model=chosen_model or DEFAULT_MODELS["compile"]["openai"],
            max_tokens=max_tokens, env=source,
        )
    if resolved == "gemini":
        return _call_gemini(
            system, user, schema,
            model=chosen_model or DEFAULT_MODELS["compile"]["gemini"],
            max_tokens=max_tokens, env=source,
        )
    if resolved == "claude-code":
        return _call_claude_cli(system, user, schema, model=model or source.get("COVENANT_LLM_MODEL"), runner=runner, timeout=timeout)
    if resolved == "codex-cli":
        return _call_codex_cli(system, user, schema, model=model or source.get("COVENANT_LLM_MODEL"), runner=runner, timeout=timeout)
    if resolved == "gemini-cli":
        return _call_gemini_cli(system, user, schema, model=model or source.get("COVENANT_LLM_MODEL"), runner=runner, timeout=timeout)
    raise LLMError(f"unsupported backend: {resolved}")
