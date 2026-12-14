"""Tests for the shared multi-provider LLM router (`covenant.llm`), extractors, and `llm_review`."""

from __future__ import annotations

import json
import shutil
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from covenant import llm
from covenant.compiler.extract import (
    ClaudeCodeExtractor,
    CompileError,
    HeuristicExtractor,
    LLMExtractor,
    StructuredLLMExtractor,
    choose_extractor,
)
from covenant.compiler.ground import ground
from covenant.compiler.schema import Intent
from covenant.ir import Clause, ClauseKind, OnViolation
from covenant.verifiers import llm_review

EXTRACTION_DATA = {
    "goal_action": "update_dependencies",
    "goal_span": "Update dependencies",
    "clauses": [
        {
            "source_span": "don't change public APIs",
            "intent": "public_api_unchanged",
            "paths": [],
            "reading": "keep exported signatures unchanged",
        }
    ],
    "no_constraint_spans": [],
}


def _mock_server(handler_fn):
    requests: list[tuple[str, dict[str, str], dict]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            headers = {k.lower(): v for k, v in self.headers.items()}
            requests.append((self.path, headers, body))
            status, reply = handler_fn(self.path, headers, body, len(requests))
            raw = json.dumps(reply).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}", requests


def test_resolve_backend_precedence(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert llm.resolve_backend("auto", {"COVENANT_LLM_BACKEND": "gemini"}) == "gemini"
    assert llm.resolve_backend("auto", {"COVENANT_REVIEW_BACKEND": "openai", "COVENANT_LLM_BACKEND": "gemini"}, for_review=True) == "openai"
    assert llm.resolve_backend("auto", {"COVENANT_LLM_BASE_URL": "http://127.0.0.1:11434/v1"}) == "openai"
    assert llm.resolve_backend("auto", {"ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o"}) == "anthropic"
    assert llm.resolve_backend("auto", {"OPENAI_API_KEY": "o", "GEMINI_API_KEY": "g"}) == "openai"
    assert llm.resolve_backend("auto", {"GEMINI_API_KEY": "g"}) == "gemini"
    assert llm.resolve_backend("auto", {"GOOGLE_API_KEY": "g"}) == "gemini"

    monkeypatch.setattr(shutil, "which", lambda name: "/bin/codex" if name == "codex" else None)
    assert llm.resolve_backend("auto", {}) == "codex-cli"
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/gemini" if name == "gemini" else None)
    assert llm.resolve_backend("auto", {}) == "gemini-cli"
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(llm.LLMError, match="--offline"):
        llm.resolve_backend("auto", {})


def test_choose_extractor_returns_expected_types(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert isinstance(choose_extractor("offline", env={}), HeuristicExtractor)
    assert isinstance(choose_extractor("anthropic", env={}), LLMExtractor)
    assert isinstance(choose_extractor("api", env={}), LLMExtractor)
    assert isinstance(choose_extractor("claude-code", env={}), ClaudeCodeExtractor)
    for backend in ("openai", "gemini", "codex-cli", "gemini-cli"):
        ex = choose_extractor(backend, env={})
        assert isinstance(ex, StructuredLLMExtractor) and ex.backend == backend
    with pytest.raises(CompileError, match="unknown backend"):
        choose_extractor("bogus", env={})


def test_endpoint_note_for_openai_and_anthropic():
    note = llm.endpoint_note({"OPENAI_BASE_URL": "https://openrouter.ai/api/v1"}, backend="openai")
    assert note is not None and "openrouter.ai" in note and "COVENANT_LLM_BASE_URL" in note
    assert llm.endpoint_note({"OPENAI_BASE_URL": "https://api.openai.com/v1"}, backend="openai") is None
    assert llm.endpoint_note(
        {"OPENAI_BASE_URL": "https://openrouter.ai/api/v1", "COVENANT_LLM_BASE_URL": "https://api.openai.com/v1"},
        backend="openai",
    ) is None


def test_openai_backend_strict_schema_and_ollama_fallback(mylib_repo, monkeypatch):
    def handle(path, headers, body, attempt):
        if attempt == 1:
            assert path == "/v1/chat/completions"
            assert headers.get("authorization") == "Bearer test-key"
            assert body["response_format"]["type"] == "json_schema"
            assert body["response_format"]["json_schema"]["strict"] is True
            return HTTPStatus.OK, {"choices": [{"message": {"content": json.dumps(EXTRACTION_DATA)}}]}
        if attempt == 2:
            return HTTPStatus.BAD_REQUEST, {"error": "json_schema response_format not supported"}
        assert body["response_format"]["type"] == "json_object"
        return HTTPStatus.OK, {"choices": [{"message": {"content": json.dumps(EXTRACTION_DATA)}}]}

    srv, base, reqs = _mock_server(handle)
    try:
        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        monkeypatch.setenv("COVENANT_LLM_BASE_URL", f"{base}/v1")
        ex = StructuredLLMExtractor(backend="openai", model="gpt-5")
        result = ex("Update dependencies, don't change public APIs", ground(mylib_repo))
        assert result.clauses[0].intent is Intent.PUBLIC_API_UNCHANGED

        # Second call hits HTTP 400 and falls back to json_object
        result2 = ex("Update dependencies, don't change public APIs", ground(mylib_repo))
        assert result2.clauses[0].intent is Intent.PUBLIC_API_UNCHANGED
        assert len(reqs) == 3
    finally:
        srv.shutdown()
        srv.server_close()


def test_gemini_rest_backend_extract_and_review(mylib_repo, tmp_path, monkeypatch):
    def handle(path, headers, body, attempt):
        assert headers.get("x-goog-api-key") == "gem-key"
        assert body["generationConfig"]["responseMimeType"] == "application/json"
        if "compile" in path or "pro" in path:
            payload = EXTRACTION_DATA
        else:
            payload = {"verdicts": [{"rule_id": "C1", "follows": False, "explanation": "Unclear naming", "file": "mylib/core.py", "line": 1}]}
        return HTTPStatus.OK, {"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]}

    srv, base, reqs = _mock_server(handle)
    try:
        monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
        monkeypatch.setenv("COVENANT_GEMINI_BASE_URL", base)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("COVENANT_LLM_BASE_URL", raising=False)

        ex = StructuredLLMExtractor(backend="gemini", model="gemini-2.5-pro")
        out = ex("Update dependencies, don't change public APIs", ground(mylib_repo))
        assert out.clauses[0].intent is Intent.PUBLIC_API_UNCHANGED

        # Advisory llm_review routes to Gemini automatically too
        (mylib_repo / "mylib" / "core.py").write_text("# changed\n", encoding="utf-8")
        clause = Clause(
            id="C1", kind=ClauseKind.SEMANTIC_INVARIANT, source_span="Keep names clear",
            checker="llm_review", on_violation=OnViolation.WARN,
        )
        reports = llm_review.review([clause], mylib_repo, {"C1": "HEAD"}, tmp_path / "state")
        assert len(reports) == 1 and reports[0].evidence["explanation"] == "Unclear naming"
        assert any("gemini-2.5-flash:generateContent" in p for p, _, _ in reqs)
    finally:
        srv.shutdown()
        srv.server_close()


def test_codex_and_gemini_cli_extractors(mylib_repo):
    codex_calls: list[list[str]] = []

    def fake_codex(cmd, **kwargs):
        codex_calls.append(cmd)
        schema_file = cmd[cmd.index("--output-schema") + 1]
        schema = json.loads(Path(schema_file).read_text(encoding="utf-8"))
        assert schema["additionalProperties"] is False
        return SimpleNamespace(returncode=0, stdout=json.dumps(EXTRACTION_DATA), stderr="")

    ex = StructuredLLMExtractor(backend="codex-cli", model="gpt-5", runner=fake_codex)
    res = ex("Update dependencies, don't change public APIs", ground(mylib_repo))
    assert res.clauses[0].intent is Intent.PUBLIC_API_UNCHANGED
    assert "--sandbox" in codex_calls[0] and "read-only" in codex_calls[0]

    gemini_calls: list[list[str]] = []

    def fake_gemini(cmd, **kwargs):
        gemini_calls.append(cmd)
        fenced = f"```json\n{json.dumps(EXTRACTION_DATA)}\n```"
        return SimpleNamespace(returncode=0, stdout=json.dumps({"response": fenced}), stderr="")

    ex2 = StructuredLLMExtractor(backend="gemini-cli", model="gemini-2.5-pro", runner=fake_gemini)
    res2 = ex2("Update dependencies, don't change public APIs", ground(mylib_repo))
    assert res2.clauses[0].intent is Intent.PUBLIC_API_UNCHANGED
    assert "--output-format" in gemini_calls[0] and "json" in gemini_calls[0]
