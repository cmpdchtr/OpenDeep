"""Unit tests for sync/async GenerativeModel, ChatSession, session APIs, and CLI."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest

import opendeep
from opendeep import (
    AsyncGenerativeModel,
    AuthenticationError,
    GenerativeModel,
    RateLimitError,
    StreamError,
    resolve_model,
)
from opendeep.cli import main as cli_main
from opendeep.config import reset_config


class FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        json_data: dict[str, Any] | None = None,
        lines: list[bytes] | None = None,
        content_type: str = "application/json",
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self._lines = lines or []
        self.headers = {"Content-Type": content_type}
        self.text = text or (json.dumps(json_data) if json_data is not None else "")
        self.content = self.text.encode("utf-8")
        self.closed = False

    def json(self) -> dict[str, Any]:
        assert self._json_data is not None
        return self._json_data

    def iter_lines(self):
        yield from self._lines

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    def close(self) -> None:
        self.closed = True

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _setup_config() -> None:
    reset_config()
    opendeep.configure(api_key="test_token_123", max_retries=1, retry_delay=0.0)


def _sample_sse_lines(text: str = "Hi there!", thinking: str = "Thinking...", msg_id: int = 10) -> list[bytes]:
    return [
        f"data: {json.dumps({'response_message_id': msg_id})}".encode(),
        f"data: {json.dumps({'v': {'response': {'message_id': msg_id, 'fragments': [{'type': 'THINK', 'content': thinking}]}}})}".encode(),
        f"data: {json.dumps({'p': 'response/fragments', 'o': 'APPEND', 'v': [{'type': 'RESPONSE', 'content': text}]})}".encode(),
        f"data: {json.dumps({'p': 'response/status', 'o': 'SET', 'v': 'FINISHED'})}".encode(),
        b"data: [DONE]",
    ]


def test_resolve_model() -> None:
    assert resolve_model("deepseek-v4-pro").default_thinking is True
    assert resolve_model("deepseek-v4-flash").default_thinking is False
    assert resolve_model("deepseek-instant").model_type == "default"
    assert resolve_model("deepseek-expert").model_type == "expert"
    assert resolve_model("deepseek-vision").model_type == "vision"
    assert resolve_model("deepseek-custom-v5").model_type == "default"


def test_sync_generate_content_and_multiturn(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, Any]] = []

    def fake_request(method: str, url: str, **kwargs: Any) -> FakeResponse:
        calls.append((method, url, kwargs.get("json")))
        if url.endswith("/chat_session/create"):
            return FakeResponse(json_data={"code": 0, "data": {"biz_code": 0, "biz_data": {"id": "sess-1"}}})
        if url.endswith("/chat/create_pow_challenge"):
            return FakeResponse(
                json_data={
                    "code": 0,
                    "data": {
                        "biz_code": 0,
                        "biz_data": {
                            "challenge": {
                                "algorithm": "DeepSeekHashV1",
                                "challenge": "abc",
                                "salt": "s",
                                "difficulty": 1,
                                "expire_at": 1,
                                "signature": "sig",
                                "target_path": "/api/v0/chat/completion",
                            }
                        },
                    },
                }
            )
        if url.endswith("/chat/completion"):
            msg_id = 10 if len(calls) <= 3 else 20
            return FakeResponse(
                content_type="text/event-stream",
                lines=_sample_sse_lines(text=f"Reply {msg_id}", thinking="Plan", msg_id=msg_id),
            )
        raise AssertionError(f"Unexpected URL: {url}")

    fake_solver = MagicMock()
    fake_solver.solve_challenge.return_value = "SOLVED_POW"
    monkeypatch.setattr("opendeep.models.get_pow_solver", lambda: fake_solver)

    with GenerativeModel("deepseek-v4-pro", system_instruction="Be brief.") as model:
        model.session.request = fake_request
        chat = model.start_chat()
        r1 = chat.send_message("Hello")
        assert r1.text == "Reply 10"
        assert r1.thinking == "Plan"
        assert r1.message_id == 10
        assert r1.session_id == "sess-1"
        assert str(r1) == "Reply 10"

        r2 = chat.send_message("Follow up")
        assert r2.text == "Reply 20"
        assert len(chat.history) == 4

    completion_payloads = [body for _, url, body in calls if url.endswith("/chat/completion")]
    assert completion_payloads[0]["prompt"] == "Be brief.\n\nHello"
    assert completion_payloads[0]["parent_message_id"] is None
    assert completion_payloads[1]["prompt"] == "Follow up"
    assert completion_payloads[1]["parent_message_id"] == 10


def test_sync_retry_and_error_classes(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    def flaky_request(method: str, url: str, **kwargs: Any) -> FakeResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return FakeResponse(status_code=503, text="Service Unavailable")
        return FakeResponse(json_data={"code": 0, "data": {"biz_code": 0, "biz_data": {"id": "sess-ok"}}})

    with GenerativeModel("deepseek-v4-flash") as model:
        model.session.request = flaky_request
        sid = model._create_session()
        assert sid == "sess-ok"
        assert attempts == 2

        model.session.request = lambda *a, **k: FakeResponse(status_code=401, text="Unauthorized")
        with pytest.raises(AuthenticationError):
            model._create_session()

        model.session.request = lambda *a, **k: FakeResponse(
            status_code=200,
            json_data={"code": 0, "data": {"biz_code": 42900, "biz_msg": "Too many requests"}},
        )
        with pytest.raises(RateLimitError):
            model._create_session()


def test_unexpected_content_type_raises_stream_error(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_solver = MagicMock()
    fake_solver.solve_challenge.return_value = "SOLVED_POW"
    monkeypatch.setattr("opendeep.models.get_pow_solver", lambda: fake_solver)

    def fake_request(method: str, url: str, **kwargs: Any) -> FakeResponse:
        if url.endswith("/chat_session/create"):
            return FakeResponse(json_data={"code": 0, "data": {"biz_code": 0, "biz_data": {"id": "s1"}}})
        if url.endswith("/chat/create_pow_challenge"):
            return FakeResponse(
                json_data={"code": 0, "data": {"biz_code": 0, "biz_data": {"challenge": {"a": 1}}}}
            )
        return FakeResponse(content_type="application/json", text='{"error": "blocked"}')

    with GenerativeModel("deepseek-chat") as model:
        model.session.request = fake_request
        with pytest.raises(StreamError, match="Unexpected Content-Type"):
            model.generate_content("hi")


def test_session_management_methods() -> None:
    def fake_request(method: str, url: str, **kwargs: Any) -> FakeResponse:
        if url.endswith("/chat_session/fetch_page"):
            return FakeResponse(
                json_data={
                    "code": 0,
                    "data": {
                        "biz_code": 0,
                        "biz_data": {
                            "chat_sessions": [
                                {"id": "s1", "title": "First chat"},
                                {"id": "s2", "title": "Second chat"},
                            ]
                        },
                    },
                }
            )
        if url.endswith("/chat/history_messages"):
            return FakeResponse(
                json_data={
                    "code": 0,
                    "data": {
                        "biz_code": 0,
                        "biz_data": {
                            "chat_messages": [
                                {"role": "USER", "content": "Hi", "message_id": 1},
                                {
                                    "role": "ASSISTANT",
                                    "message_id": 2,
                                    "fragments": [
                                        {"type": "THINK", "content": "hmm"},
                                        {"type": "RESPONSE", "content": "Hello!"},
                                    ],
                                },
                            ]
                        },
                    },
                }
            )
        return FakeResponse(json_data={"code": 0, "data": {"biz_code": 0, "biz_data": None}})

    with GenerativeModel("deepseek-chat") as model:
        model.session.request = fake_request
        sessions = model.list_sessions(count=10)
        assert [s.id for s in sessions] == ["s1", "s2"]
        assert sessions[0].title == "First chat"

        history = model.get_session_history("s1")
        assert len(history) == 2
        assert history[1].thinking == "hmm"
        assert history[1].content == "Hello!"

        model.rename_session("s1", "Renamed")
        model.delete_session("s1")
        model.delete_all_sessions()


@pytest.mark.asyncio
async def test_async_stream_and_generate(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_async_request(method: str, url: str, **kwargs: Any) -> FakeResponse:
        if url.endswith("/chat_session/create"):
            return FakeResponse(json_data={"code": 0, "data": {"biz_code": 0, "biz_data": {"id": "async-s1"}}})
        if url.endswith("/chat/create_pow_challenge"):
            return FakeResponse(
                json_data={"code": 0, "data": {"biz_code": 0, "biz_data": {"challenge": {"a": 1}}}}
            )
        if url.endswith("/chat/completion"):
            return FakeResponse(
                content_type="text/event-stream",
                lines=_sample_sse_lines(text="Async hello", thinking="Async think", msg_id=99),
            )
        raise AssertionError(f"Unexpected URL: {url}")

    fake_solver = MagicMock()

    async def _solve_async(c: dict[str, Any]) -> str:
        return "ASYNC_POW"

    fake_solver.solve_challenge_async = _solve_async
    monkeypatch.setattr("opendeep.models.get_pow_solver", lambda: fake_solver)

    async with AsyncGenerativeModel("deepseek-v4-pro") as model:
        model.session.request = fake_async_request
        chunks = [c async for c in model.stream_content("hello")]
        assert "".join(c.text for c in chunks) == "Async hello"
        assert "".join(c.thinking for c in chunks) == "Async think"

        resp = await model.generate_content("hello again")
        assert resp.text == "Async hello"
        assert resp.message_id == 99


def test_cli_models_command(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli_main(["models"])
    assert code == 0
    out = capsys.readouterr().out
    assert "deepseek-v4-pro" in out
    assert "deepseek-instant" in out


def test_non_json_response_raises_session_error() -> None:
    class HtmlResponse(FakeResponse):
        def json(self) -> dict[str, Any]:
            raise ValueError("Not JSON")

    with GenerativeModel("deepseek-chat") as model:
        model.session.request = lambda *a, **k: HtmlResponse(status_code=200, text="<html>Cloudflare</html>")
        with pytest.raises(opendeep.SessionError, match="invalid JSON"):
            model._create_session()


def test_system_instruction_preserved_if_first_turn_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def fake_request(method: str, url: str, **kwargs: Any) -> FakeResponse:
        nonlocal calls
        if url.endswith("/chat_session/create"):
            return FakeResponse(json_data={"code": 0, "data": {"biz_code": 0, "biz_data": {"id": "s-sys"}}})
        if url.endswith("/chat/create_pow_challenge"):
            calls += 1
            if calls == 1:
                return FakeResponse(status_code=500, text="boom")
            return FakeResponse(
                json_data={"code": 0, "data": {"biz_code": 0, "biz_data": {"challenge": {"a": 1}}}}
            )
        if url.endswith("/chat/completion"):
            assert kwargs["json"]["prompt"] == "Be concise.\n\nHi"
            return FakeResponse(content_type="text/event-stream", lines=_sample_sse_lines(text="OK"))
        raise AssertionError(url)

    fake_solver = MagicMock()
    fake_solver.solve_challenge.return_value = "POW"
    monkeypatch.setattr("opendeep.models.get_pow_solver", lambda: fake_solver)

    with GenerativeModel("deepseek-chat", system_instruction="Be concise.", max_retries=0) as model:
        model.session.request = fake_request
        chat = model.start_chat()
        with pytest.raises(opendeep.APIError):
            chat.send_message("Hi")
        assert chat.history == []

        resp = chat.send_message("Hi")
        assert resp.text == "OK"
        assert len(chat.history) == 2


def test_unexpected_content_type_closes_stream_response(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_solver = MagicMock()
    fake_solver.solve_challenge.return_value = "POW"
    monkeypatch.setattr("opendeep.models.get_pow_solver", lambda: fake_solver)

    bad_resp = FakeResponse(content_type="text/html", text="<html>Blocked</html>")

    def fake_request(method: str, url: str, **kwargs: Any) -> FakeResponse:
        if url.endswith("/chat_session/create"):
            return FakeResponse(json_data={"code": 0, "data": {"biz_code": 0, "biz_data": {"id": "s1"}}})
        if url.endswith("/chat/create_pow_challenge"):
            return FakeResponse(
                json_data={"code": 0, "data": {"biz_code": 0, "biz_data": {"challenge": {"a": 1}}}}
            )
        return bad_resp

    with GenerativeModel("deepseek-chat") as model:
        model.session.request = fake_request
        with pytest.raises(StreamError):
            model.generate_content("hi")
    assert bad_resp.closed is True
