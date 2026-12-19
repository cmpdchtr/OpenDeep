"""Synchronous and asynchronous DeepSeek clients, chat sessions, and session management."""

from __future__ import annotations

import asyncio
import sys
import time
import warnings
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

from .config import config, resolve_api_key
from .exceptions import (
    APIError,
    AuthenticationError,
    PoWError,
    RateLimitError,
    SessionError,
    StreamError,
)
from .pow import get_pow_solver
from .sse import SSEStreamParser
from .types import (
    DEFAULT_MODEL,
    ChatMessage,
    ChatSessionInfo,
    GenerateContentResponse,
    ModelInfo,
    SearchResult,
    StreamChunk,
    resolve_model,
)

try:
    from curl_cffi import requests as _http_requests
    from curl_cffi.requests import AsyncSession as _CurlAsyncSession

    HAS_CURL_CFFI = True
except ImportError:
    import requests as _http_requests  # type: ignore[no-redef]

    _CurlAsyncSession = None  # type: ignore[assignment,misc]
    HAS_CURL_CFFI = False
    warnings.warn(
        "The 'curl_cffi' package is recommended to bypass Cloudflare protection. "
        "Install it via: pip install opendeep[cf]",
        ImportWarning,
        stacklevel=2,
    )

_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_AUTH_BIZ_CODES = frozenset({40001, 40002, 40003, 40100, 40101})
_RATELIMIT_BIZ_CODES = frozenset({40029, 42900, 42901})


def _print_chunk(chunk: StreamChunk) -> None:
    """Default console printer when ``stream=True`` is passed to ``generate_content``."""
    if chunk.thinking:
        sys.stdout.write(f"\033[90m{chunk.thinking}\033[0m")
        sys.stdout.flush()
    if chunk.text:
        sys.stdout.write(chunk.text)
        sys.stdout.flush()


class _BaseModel:
    """Shared configuration, header construction, payload building, and error handling."""

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        retry_delay: float | None = None,
        proxy: str | None = None,
        impersonate: str | None = None,
        system_instruction: str | None = None,
    ) -> None:
        self.model_name = model_name
        self.model_info: ModelInfo = resolve_model(model_name)
        self._api_key = api_key
        self._base_url = base_url.rstrip("/") if base_url else None
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._proxy = proxy
        self._impersonate = impersonate
        self.system_instruction = system_instruction

    @property
    def base_url(self) -> str:
        return self._base_url or config.base_url

    @property
    def timeout(self) -> float:
        return self._timeout if self._timeout is not None else config.timeout

    @property
    def max_retries(self) -> int:
        return self._max_retries if self._max_retries is not None else config.max_retries

    @property
    def retry_delay(self) -> float:
        return self._retry_delay if self._retry_delay is not None else config.retry_delay

    @property
    def proxy(self) -> str | None:
        return self._proxy if self._proxy is not None else config.proxy

    @property
    def impersonate(self) -> str:
        return self._impersonate or config.impersonate

    def _get_headers(self, *, include_model_headers: bool = True) -> dict[str, str]:
        """Construct HTTP headers for DeepSeek API requests."""
        token = resolve_api_key(self._api_key)
        headers: dict[str, str] = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": config.user_agent,
            "Referer": "https://chat.deepseek.com/",
            "Origin": "https://chat.deepseek.com",
            "x-client-locale": config.client_locale,
            "x-client-timezone-offset": config.timezone_offset,
            "x-app-version": config.app_version,
            "x-client-platform": "web",
        }
        if include_model_headers and self.model_info.model_type == "expert":
            headers["x-client-version"] = "2.0.0"
        return headers

    def _build_completion_payload(
        self,
        *,
        chat_session_id: str,
        parent_message_id: int | None,
        prompt: str,
        thinking_enabled: bool,
        search_enabled: bool,
        ref_file_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "chat_session_id": chat_session_id,
            "parent_message_id": parent_message_id,
            "prompt": prompt,
            "ref_file_ids": ref_file_ids or [],
            "thinking_enabled": thinking_enabled,
            "search_enabled": search_enabled,
            "action": None,
            "preempt": False,
            "model_type": self.model_info.model_type,
        }

    @staticmethod
    def _raise_for_http_status(status_code: int, body: str, context: str = "API request") -> None:
        if 200 <= status_code < 300:
            return
        snippet = body[:500]
        if status_code in (401, 403):
            raise AuthenticationError(
                f"{context} failed with HTTP {status_code}: {snippet}",
                status_code=status_code,
                response_body=body,
            )
        if status_code == 429:
            raise RateLimitError(
                f"{context} rate-limited (HTTP 429): {snippet}",
                status_code=status_code,
                response_body=body,
            )
        raise APIError(
            f"{context} failed with HTTP {status_code}: {snippet}",
            status_code=status_code,
            response_body=body,
        )

    @staticmethod
    def _safe_json(
        response: Any,
        *,
        context: str = "API request",
        error_cls: type[APIError] = APIError,
    ) -> dict[str, Any]:
        try:
            parsed = response.json()
        except Exception as exc:
            body = getattr(response, "text", "") or ""
            raise error_cls(
                f"{context} returned invalid JSON: {body[:300]}",
                status_code=getattr(response, "status_code", None),
                response_body=body,
            ) from exc
        if not isinstance(parsed, dict):
            body = getattr(response, "text", "") or ""
            raise error_cls(
                f"{context} returned unexpected JSON payload: {body[:300]}",
                status_code=getattr(response, "status_code", None),
                response_body=body,
            )
        return parsed

    @staticmethod
    def _unwrap_biz_data(
        payload: dict[str, Any],
        *,
        context: str = "API request",
        error_cls: type[APIError] = APIError,
    ) -> Any:
        code = payload.get("code", 0)
        if code != 0:
            msg = payload.get("msg") or "Unknown API error"
            if code in _AUTH_BIZ_CODES:
                raise AuthenticationError(f"{context} authentication failed ({code}): {msg}", biz_code=code)
            if code in _RATELIMIT_BIZ_CODES:
                raise RateLimitError(f"{context} rate-limited ({code}): {msg}", biz_code=code)
            raise error_cls(f"{context} failed (code={code}): {msg}", biz_code=code)

        data = payload.get("data")
        if not isinstance(data, dict):
            return data

        biz_code = data.get("biz_code", 0)
        if biz_code not in (0, None):
            biz_msg = data.get("biz_msg") or "Unknown business error"
            if biz_code in _AUTH_BIZ_CODES:
                raise AuthenticationError(
                    f"{context} authentication failed (biz_code={biz_code}): {biz_msg}",
                    biz_code=biz_code,
                )
            if biz_code in _RATELIMIT_BIZ_CODES:
                raise RateLimitError(
                    f"{context} rate-limited (biz_code={biz_code}): {biz_msg}",
                    biz_code=biz_code,
                )
            raise error_cls(
                f"{context} failed (biz_code={biz_code}): {biz_msg}",
                biz_code=biz_code,
            )

        return data.get("biz_data")

    @staticmethod
    def _extract_session_id(biz_data: Any, raw_text: str) -> str:
        if isinstance(biz_data, dict):
            session_id = biz_data.get("id")
            if not session_id and isinstance(biz_data.get("chat_session"), dict):
                session_id = biz_data["chat_session"].get("id")
            if isinstance(session_id, str) and session_id:
                return session_id
        raise SessionError(
            f"Failed to extract chat session ID from response: {raw_text[:300]}",
            response_body=raw_text,
        )

    @staticmethod
    def _parse_session_list(biz_data: Any) -> list[ChatSessionInfo]:
        if not isinstance(biz_data, dict):
            return []
        raw_sessions = biz_data.get("chat_sessions") or biz_data.get("sessions") or []
        sessions: list[ChatSessionInfo] = []
        for item in raw_sessions:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            sessions.append(
                ChatSessionInfo(
                    id=str(item["id"]),
                    title=str(item.get("title") or ""),
                    inserted_at=item.get("inserted_at"),
                    updated_at=item.get("updated_at"),
                    model_type=item.get("model_type"),
                )
            )
        return sessions

    @staticmethod
    def _parse_history_messages(biz_data: Any) -> list[ChatMessage]:
        if not isinstance(biz_data, dict):
            return []
        raw_messages = biz_data.get("chat_messages") or biz_data.get("messages") or []
        messages: list[ChatMessage] = []
        for item in raw_messages:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "assistant").lower()
            content = str(item.get("content") or "")
            thinking = str(item.get("thinking_content") or "")
            if not content and isinstance(item.get("fragments"), list):
                text_parts: list[str] = []
                think_parts: list[str] = []
                for frag in item["fragments"]:
                    if not isinstance(frag, dict):
                        continue
                    ftype = str(frag.get("type") or "RESPONSE").upper()
                    fcontent = str(frag.get("content") or "")
                    if ftype == "THINK":
                        think_parts.append(fcontent)
                    elif ftype != "SEARCH":
                        text_parts.append(fcontent)
                content = "".join(text_parts)
                if not thinking:
                    thinking = "".join(think_parts)
            messages.append(
                ChatMessage(
                    role=role,
                    content=content,
                    thinking=thinking,
                    message_id=item.get("message_id"),
                )
            )
        return messages


class GenerativeModel(_BaseModel):
    """Synchronous interface for interacting with DeepSeek generative models.

    Supports ``deepseek-v4-pro``, ``deepseek-v4-flash``, ``deepseek-instant``,
    ``deepseek-chat``, ``deepseek-reasoner``, ``deepseek-expert``, and ``deepseek-vision``.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        retry_delay: float | None = None,
        proxy: str | None = None,
        impersonate: str | None = None,
        system_instruction: str | None = None,
    ) -> None:
        super().__init__(
            model_name,
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            retry_delay=retry_delay,
            proxy=proxy,
            impersonate=impersonate,
            system_instruction=system_instruction,
        )
        session_kwargs: dict[str, Any] = {}
        if HAS_CURL_CFFI:
            session_kwargs["impersonate"] = self.impersonate
        self.session: Any = _http_requests.Session(**session_kwargs)
        if self.proxy:
            self.session.proxies = {"http": self.proxy, "https": self.proxy}

    def close(self) -> None:
        """Close the underlying HTTP session."""
        if hasattr(self.session, "close"):
            self.session.close()

    def __enter__(self) -> GenerativeModel:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _request_with_retry(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        stream: bool = False,
        context: str = "API request",
    ) -> Any:
        attempts = max(1, self.max_retries + 1)
        last_exc: Exception | None = None

        for attempt in range(attempts):
            try:
                response = self.session.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                    params=params,
                    stream=stream,
                    timeout=self.timeout,
                )
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    time.sleep(self.retry_delay * (2**attempt))
                    continue
                raise APIError(f"{context} network error: {exc}") from exc

            status = response.status_code
            if status in _RETRYABLE_STATUS_CODES and attempt + 1 < attempts:
                if hasattr(response, "close"):
                    response.close()
                time.sleep(self.retry_delay * (2**attempt))
                continue

            if not (200 <= status < 300):
                body = getattr(response, "text", "") or ""
                if hasattr(response, "close"):
                    response.close()
                self._raise_for_http_status(status, body, context=context)

            return response

        raise APIError(f"{context} failed after {attempts} attempts: {last_exc}")

    def _create_session(self) -> str:
        """Initialize a new chat session on DeepSeek servers."""
        url = f"{self.base_url}/chat_session/create"
        response = self._request_with_retry(
            "POST",
            url,
            headers=self._get_headers(include_model_headers=False),
            json_body={"character_id": None},
            context="Create chat session",
        )
        payload = self._safe_json(response, context="Create chat session", error_cls=SessionError)
        biz_data = self._unwrap_biz_data(
            payload, context="Create chat session", error_cls=SessionError
        )
        return self._extract_session_id(biz_data, response.text)

    def _solve_pow(self, headers: dict[str, str], target_path: str = "/api/v0/chat/completion") -> str:
        """Request and solve a DeepSeek PoW challenge."""
        pow_resp = self._request_with_retry(
            "POST",
            f"{self.base_url}/chat/create_pow_challenge",
            headers=headers,
            json_body={"target_path": target_path},
            context="Create PoW challenge",
        )
        payload = self._safe_json(pow_resp, context="Create PoW challenge")
        biz_data = self._unwrap_biz_data(payload, context="Create PoW challenge")
        challenge = biz_data.get("challenge") if isinstance(biz_data, dict) else None
        if not isinstance(challenge, dict):
            raise PoWError(f"Invalid PoW challenge response: {pow_resp.text[:300]}")
        solver = get_pow_solver()
        return solver.solve_challenge(challenge)

    def list_sessions(self, count: int = 20) -> list[ChatSessionInfo]:
        """List recent chat sessions for the authenticated account."""
        url = f"{self.base_url}/chat_session/fetch_page"
        response = self._request_with_retry(
            "GET",
            url,
            headers=self._get_headers(include_model_headers=False),
            params={"count": count},
            context="List chat sessions",
        )
        payload = self._safe_json(response, context="List chat sessions", error_cls=SessionError)
        biz_data = self._unwrap_biz_data(
            payload, context="List chat sessions", error_cls=SessionError
        )
        return self._parse_session_list(biz_data)

    def delete_session(self, session_id: str) -> None:
        """Delete a single chat session by ID."""
        url = f"{self.base_url}/chat_session/delete"
        response = self._request_with_retry(
            "POST",
            url,
            headers=self._get_headers(include_model_headers=False),
            json_body={"chat_session_id": session_id},
            context="Delete chat session",
        )
        payload = self._safe_json(response, context="Delete chat session", error_cls=SessionError)
        self._unwrap_biz_data(
            payload, context="Delete chat session", error_cls=SessionError
        )

    def delete_all_sessions(self) -> None:
        """Delete all chat sessions for the authenticated account."""
        url = f"{self.base_url}/chat_session/delete_all"
        response = self._request_with_retry(
            "POST",
            url,
            headers=self._get_headers(include_model_headers=False),
            json_body={},
            context="Delete all chat sessions",
        )
        payload = self._safe_json(response, context="Delete all chat sessions", error_cls=SessionError)
        self._unwrap_biz_data(
            payload, context="Delete all chat sessions", error_cls=SessionError
        )

    def rename_session(self, session_id: str, title: str) -> None:
        """Rename an existing chat session."""
        url = f"{self.base_url}/chat_session/update_title"
        response = self._request_with_retry(
            "POST",
            url,
            headers=self._get_headers(include_model_headers=False),
            json_body={"chat_session_id": session_id, "title": title},
            context="Rename chat session",
        )
        payload = self._safe_json(response, context="Rename chat session", error_cls=SessionError)
        self._unwrap_biz_data(
            payload, context="Rename chat session", error_cls=SessionError
        )

    def get_session_history(self, session_id: str) -> list[ChatMessage]:
        """Fetch stored messages for an existing chat session."""
        url = f"{self.base_url}/chat/history_messages"
        response = self._request_with_retry(
            "GET",
            url,
            headers=self._get_headers(include_model_headers=False),
            params={"chat_session_id": session_id},
            context="Fetch session history",
        )
        payload = self._safe_json(response, context="Fetch session history", error_cls=SessionError)
        biz_data = self._unwrap_biz_data(
            payload, context="Fetch session history", error_cls=SessionError
        )
        return self._parse_history_messages(biz_data)

    def start_chat(
        self,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
        *,
        session_id: str | None = None,
        parent_message_id: int | None = None,
        system_instruction: str | None = None,
    ) -> ChatSession:
        """Start a new multi-turn chat session or resume an existing one by ``session_id``."""
        return ChatSession(
            self,
            thinking_enabled=thinking_enabled,
            search_enabled=search_enabled,
            session_id=session_id,
            parent_message_id=parent_message_id,
            system_instruction=system_instruction if system_instruction is not None else self.system_instruction,
        )

    def generate_content(
        self,
        prompt: str,
        stream: bool = False,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
        *,
        on_chunk: Callable[[StreamChunk], None] | None = None,
    ) -> GenerateContentResponse:
        """Generate a single-turn response for ``prompt``."""
        chat = self.start_chat(thinking_enabled=thinking_enabled, search_enabled=search_enabled)
        return chat.send_message(prompt, stream=stream, on_chunk=on_chunk)

    def stream_content(
        self,
        prompt: str,
        *,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
    ) -> Iterator[StreamChunk]:
        """Yield incremental :class:`StreamChunk` objects for a single-turn prompt."""
        chat = self.start_chat(thinking_enabled=thinking_enabled, search_enabled=search_enabled)
        yield from chat.send_message_stream(prompt)


class ChatSession:
    """Synchronous multi-turn conversation session."""

    def __init__(
        self,
        model: GenerativeModel,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
        *,
        session_id: str | None = None,
        parent_message_id: int | None = None,
        system_instruction: str | None = None,
    ) -> None:
        self.model = model
        self.chat_session_id: str = session_id or self.model._create_session()
        self.parent_message_id: int | None = parent_message_id
        self.thinking_enabled: bool = (
            model.model_info.default_thinking if thinking_enabled is None else thinking_enabled
        )
        self.search_enabled: bool = bool(search_enabled) if search_enabled is not None else False
        self.system_instruction = system_instruction
        self._system_sent = bool(session_id)
        self.history: list[ChatMessage] = []

    def _prepare_prompt(self, prompt: str) -> tuple[str, bool]:
        if self.system_instruction and not self._system_sent:
            return f"{self.system_instruction}\n\n{prompt}", True
        return prompt, False

    def send_message_stream(
        self,
        prompt: str,
        *,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
    ) -> Iterator[StreamChunk]:
        """Send a message and yield incremental :class:`StreamChunk` objects."""
        effective_prompt, included_system = self._prepare_prompt(prompt)
        use_thinking = self.thinking_enabled if thinking_enabled is None else thinking_enabled
        use_search = self.search_enabled if search_enabled is None else search_enabled

        headers = self.model._get_headers(include_model_headers=True)
        headers["x-ds-pow-response"] = self.model._solve_pow(headers)

        payload = self.model._build_completion_payload(
            chat_session_id=self.chat_session_id,
            parent_message_id=self.parent_message_id,
            prompt=effective_prompt,
            thinking_enabled=use_thinking,
            search_enabled=use_search,
        )

        response = self.model._request_with_retry(
            "POST",
            f"{self.model.base_url}/chat/completion",
            headers=headers,
            json_body=payload,
            stream=True,
            context="Chat completion",
        )

        content_type = response.headers.get("Content-Type", "")
        if "text/event-stream" not in content_type:
            try:
                try:
                    error_body = response.content.decode("utf-8", errors="replace")
                except Exception:
                    error_body = "\n".join(
                        line.decode("utf-8", errors="replace") if isinstance(line, bytes) else str(line)
                        for line in response.iter_lines()
                    )
                raise StreamError(
                    f"Unexpected Content-Type received: {content_type!r}. Body: {error_body[:500]}"
                )
            finally:
                if hasattr(response, "close"):
                    response.close()

        if included_system:
            self._system_sent = True

        self.history.append(ChatMessage(role="user", content=prompt))

        parser = SSEStreamParser()
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        all_search_results: list[SearchResult] = []
        failed = False

        try:
            for line in response.iter_lines():
                chunk = parser.feed_line(line)
                if chunk is None:
                    continue
                if chunk.message_id is not None:
                    self.parent_message_id = chunk.message_id
                if chunk.text:
                    text_parts.append(chunk.text)
                if chunk.thinking:
                    thinking_parts.append(chunk.thinking)
                if chunk.search_results:
                    all_search_results.extend(chunk.search_results)
                yield chunk
        except BaseException:
            failed = True
            raise
        finally:
            if hasattr(response, "close"):
                response.close()
            if parser.message_id is not None:
                self.parent_message_id = parser.message_id
            if not failed or text_parts or thinking_parts:
                self.history.append(
                    ChatMessage(
                        role="assistant",
                        content="".join(text_parts),
                        thinking="".join(thinking_parts),
                        message_id=self.parent_message_id,
                        search_results=all_search_results,
                    )
                )
            elif self.history and self.history[-1].role == "user":
                self.history.pop()

    def send_message(
        self,
        prompt: str,
        stream: bool = False,
        *,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
        on_chunk: Callable[[StreamChunk], None] | None = None,
    ) -> GenerateContentResponse:
        """Send a message and return the complete :class:`GenerateContentResponse`."""
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        search_results: list[SearchResult] = []
        last_status: str | None = None
        last_tokens: int | None = None

        for chunk in self.send_message_stream(
            prompt,
            thinking_enabled=thinking_enabled,
            search_enabled=search_enabled,
        ):
            if chunk.text:
                text_parts.append(chunk.text)
            if chunk.thinking:
                thinking_parts.append(chunk.thinking)
            if chunk.search_results:
                search_results.extend(chunk.search_results)
            if chunk.status is not None:
                last_status = chunk.status
            if chunk.token_usage is not None:
                last_tokens = chunk.token_usage

            if on_chunk is not None:
                on_chunk(chunk)
            elif stream:
                _print_chunk(chunk)

        if stream and on_chunk is None:
            sys.stdout.write("\n")
            sys.stdout.flush()

        return GenerateContentResponse(
            text="".join(text_parts),
            thinking="".join(thinking_parts),
            search_results=search_results,
            message_id=self.parent_message_id,
            session_id=self.chat_session_id,
            model=self.model.model_name,
            token_usage=last_tokens,
            status=last_status,
        )

    def stop_generation(self) -> None:
        """Request DeepSeek to stop the currently active generation in this session."""
        if self.parent_message_id is None:
            return
        url = f"{self.model.base_url}/chat/stop_generation"
        self.model._request_with_retry(
            "POST",
            url,
            headers=self.model._get_headers(include_model_headers=False),
            json_body={
                "chat_session_id": self.chat_session_id,
                "message_id": self.parent_message_id,
            },
            context="Stop generation",
        )

    def rename(self, title: str) -> None:
        """Rename this chat session."""
        self.model.rename_session(self.chat_session_id, title)

    def delete(self) -> None:
        """Delete this chat session from DeepSeek servers."""
        self.model.delete_session(self.chat_session_id)


class AsyncGenerativeModel(_BaseModel):
    """Asynchronous interface for interacting with DeepSeek generative models."""

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        retry_delay: float | None = None,
        proxy: str | None = None,
        impersonate: str | None = None,
        system_instruction: str | None = None,
    ) -> None:
        super().__init__(
            model_name,
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            retry_delay=retry_delay,
            proxy=proxy,
            impersonate=impersonate,
            system_instruction=system_instruction,
        )
        if not HAS_CURL_CFFI or _CurlAsyncSession is None:
            raise ImportError(
                "curl_cffi is required for AsyncGenerativeModel. Install it via: pip install opendeep[cf]"
            )
        self.session: Any = _CurlAsyncSession(impersonate=self.impersonate)
        if self.proxy:
            self.session.proxies = {"http": self.proxy, "https": self.proxy}

    async def aclose(self) -> None:
        """Close the underlying async HTTP session."""
        if hasattr(self.session, "close"):
            result = self.session.close()
            if asyncio.iscoroutine(result):
                await result

    async def __aenter__(self) -> AsyncGenerativeModel:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def _request_with_retry(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        stream: bool = False,
        context: str = "API request",
    ) -> Any:
        attempts = max(1, self.max_retries + 1)
        last_exc: Exception | None = None

        for attempt in range(attempts):
            try:
                response = await self.session.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                    params=params,
                    stream=stream,
                    timeout=self.timeout,
                )
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(self.retry_delay * (2**attempt))
                    continue
                raise APIError(f"{context} network error: {exc}") from exc

            status = response.status_code
            if status in _RETRYABLE_STATUS_CODES and attempt + 1 < attempts:
                if hasattr(response, "aclose"):
                    await response.aclose()
                await asyncio.sleep(self.retry_delay * (2**attempt))
                continue

            if not (200 <= status < 300):
                body = ""
                if stream and hasattr(response, "atext"):
                    try:
                        body = await response.atext()
                    except Exception:
                        body = getattr(response, "text", "") or ""
                else:
                    body = getattr(response, "text", "") or ""
                if hasattr(response, "aclose"):
                    await response.aclose()
                elif hasattr(response, "close"):
                    response.close()
                self._raise_for_http_status(status, body, context=context)

            return response

        raise APIError(f"{context} failed after {attempts} attempts: {last_exc}")

    async def _create_session(self) -> str:
        url = f"{self.base_url}/chat_session/create"
        response = await self._request_with_retry(
            "POST",
            url,
            headers=self._get_headers(include_model_headers=False),
            json_body={"character_id": None},
            context="Create chat session",
        )
        payload = self._safe_json(response, context="Create chat session", error_cls=SessionError)
        biz_data = self._unwrap_biz_data(
            payload, context="Create chat session", error_cls=SessionError
        )
        return self._extract_session_id(biz_data, response.text)

    async def _solve_pow(
        self, headers: dict[str, str], target_path: str = "/api/v0/chat/completion"
    ) -> str:
        pow_resp = await self._request_with_retry(
            "POST",
            f"{self.base_url}/chat/create_pow_challenge",
            headers=headers,
            json_body={"target_path": target_path},
            context="Create PoW challenge",
        )
        payload = self._safe_json(pow_resp, context="Create PoW challenge")
        biz_data = self._unwrap_biz_data(payload, context="Create PoW challenge")
        challenge = biz_data.get("challenge") if isinstance(biz_data, dict) else None
        if not isinstance(challenge, dict):
            raise PoWError(f"Invalid PoW challenge response: {pow_resp.text[:300]}")
        solver = get_pow_solver()
        return await solver.solve_challenge_async(challenge)

    async def list_sessions(self, count: int = 20) -> list[ChatSessionInfo]:
        """List recent chat sessions for the authenticated account."""
        url = f"{self.base_url}/chat_session/fetch_page"
        response = await self._request_with_retry(
            "GET",
            url,
            headers=self._get_headers(include_model_headers=False),
            params={"count": count},
            context="List chat sessions",
        )
        payload = self._safe_json(response, context="List chat sessions", error_cls=SessionError)
        biz_data = self._unwrap_biz_data(
            payload, context="List chat sessions", error_cls=SessionError
        )
        return self._parse_session_list(biz_data)

    async def delete_session(self, session_id: str) -> None:
        """Delete a single chat session by ID."""
        url = f"{self.base_url}/chat_session/delete"
        response = await self._request_with_retry(
            "POST",
            url,
            headers=self._get_headers(include_model_headers=False),
            json_body={"chat_session_id": session_id},
            context="Delete chat session",
        )
        payload = self._safe_json(response, context="Delete chat session", error_cls=SessionError)
        self._unwrap_biz_data(
            payload, context="Delete chat session", error_cls=SessionError
        )

    async def delete_all_sessions(self) -> None:
        """Delete all chat sessions for the authenticated account."""
        url = f"{self.base_url}/chat_session/delete_all"
        response = await self._request_with_retry(
            "POST",
            url,
            headers=self._get_headers(include_model_headers=False),
            json_body={},
            context="Delete all chat sessions",
        )
        payload = self._safe_json(response, context="Delete all chat sessions", error_cls=SessionError)
        self._unwrap_biz_data(
            payload, context="Delete all chat sessions", error_cls=SessionError
        )

    async def rename_session(self, session_id: str, title: str) -> None:
        """Rename an existing chat session."""
        url = f"{self.base_url}/chat_session/update_title"
        response = await self._request_with_retry(
            "POST",
            url,
            headers=self._get_headers(include_model_headers=False),
            json_body={"chat_session_id": session_id, "title": title},
            context="Rename chat session",
        )
        payload = self._safe_json(response, context="Rename chat session", error_cls=SessionError)
        self._unwrap_biz_data(
            payload, context="Rename chat session", error_cls=SessionError
        )

    async def get_session_history(self, session_id: str) -> list[ChatMessage]:
        """Fetch stored messages for an existing chat session."""
        url = f"{self.base_url}/chat/history_messages"
        response = await self._request_with_retry(
            "GET",
            url,
            headers=self._get_headers(include_model_headers=False),
            params={"chat_session_id": session_id},
            context="Fetch session history",
        )
        payload = self._safe_json(response, context="Fetch session history", error_cls=SessionError)
        biz_data = self._unwrap_biz_data(
            payload, context="Fetch session history", error_cls=SessionError
        )
        return self._parse_history_messages(biz_data)

    def start_chat(
        self,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
        *,
        session_id: str | None = None,
        parent_message_id: int | None = None,
        system_instruction: str | None = None,
    ) -> AsyncChatSession:
        """Start a new async multi-turn chat session or resume an existing one."""
        return AsyncChatSession(
            self,
            thinking_enabled=thinking_enabled,
            search_enabled=search_enabled,
            session_id=session_id,
            parent_message_id=parent_message_id,
            system_instruction=system_instruction if system_instruction is not None else self.system_instruction,
        )

    async def generate_content(
        self,
        prompt: str,
        stream: bool = False,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
        *,
        on_chunk: Callable[[StreamChunk], None] | None = None,
    ) -> GenerateContentResponse:
        """Generate a single-turn response asynchronously."""
        chat = self.start_chat(thinking_enabled=thinking_enabled, search_enabled=search_enabled)
        return await chat.send_message(prompt, stream=stream, on_chunk=on_chunk)

    async def stream_content(
        self,
        prompt: str,
        *,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """Yield incremental :class:`StreamChunk` objects asynchronously."""
        chat = self.start_chat(thinking_enabled=thinking_enabled, search_enabled=search_enabled)
        async for chunk in chat.send_message_stream(prompt):
            yield chunk


class AsyncChatSession:
    """Asynchronous multi-turn conversation session."""

    def __init__(
        self,
        model: AsyncGenerativeModel,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
        *,
        session_id: str | None = None,
        parent_message_id: int | None = None,
        system_instruction: str | None = None,
    ) -> None:
        self.model = model
        self.chat_session_id: str | None = session_id
        self.parent_message_id: int | None = parent_message_id
        self.thinking_enabled: bool = (
            model.model_info.default_thinking if thinking_enabled is None else thinking_enabled
        )
        self.search_enabled: bool = bool(search_enabled) if search_enabled is not None else False
        self.system_instruction = system_instruction
        self._system_sent = bool(session_id)
        self.history: list[ChatMessage] = []

    async def _init_session(self) -> str:
        if not self.chat_session_id:
            self.chat_session_id = await self.model._create_session()
        return self.chat_session_id

    def _prepare_prompt(self, prompt: str) -> tuple[str, bool]:
        if self.system_instruction and not self._system_sent:
            return f"{self.system_instruction}\n\n{prompt}", True
        return prompt, False

    async def send_message_stream(
        self,
        prompt: str,
        *,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """Send a message and yield incremental :class:`StreamChunk` objects asynchronously."""
        session_id = await self._init_session()
        effective_prompt, included_system = self._prepare_prompt(prompt)
        use_thinking = self.thinking_enabled if thinking_enabled is None else thinking_enabled
        use_search = self.search_enabled if search_enabled is None else search_enabled

        headers = self.model._get_headers(include_model_headers=True)
        headers["x-ds-pow-response"] = await self.model._solve_pow(headers)

        payload = self.model._build_completion_payload(
            chat_session_id=session_id,
            parent_message_id=self.parent_message_id,
            prompt=effective_prompt,
            thinking_enabled=use_thinking,
            search_enabled=use_search,
        )

        response = await self.model._request_with_retry(
            "POST",
            f"{self.model.base_url}/chat/completion",
            headers=headers,
            json_body=payload,
            stream=True,
            context="Chat completion",
        )

        content_type = response.headers.get("Content-Type", "")
        if "text/event-stream" not in content_type:
            try:
                try:
                    error_body = response.content.decode("utf-8", errors="replace")
                except Exception:
                    lines = [
                        line.decode("utf-8", errors="replace") if isinstance(line, bytes) else str(line)
                        async for line in response.aiter_lines()
                    ]
                    error_body = "\n".join(lines)
                raise StreamError(
                    f"Unexpected Content-Type received: {content_type!r}. Body: {error_body[:500]}"
                )
            finally:
                if hasattr(response, "aclose"):
                    await response.aclose()
                elif hasattr(response, "close"):
                    response.close()

        if included_system:
            self._system_sent = True

        self.history.append(ChatMessage(role="user", content=prompt))

        parser = SSEStreamParser()
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        all_search_results: list[SearchResult] = []
        failed = False

        try:
            async for line in response.aiter_lines():
                chunk = parser.feed_line(line)
                if chunk is None:
                    continue
                if chunk.message_id is not None:
                    self.parent_message_id = chunk.message_id
                if chunk.text:
                    text_parts.append(chunk.text)
                if chunk.thinking:
                    thinking_parts.append(chunk.thinking)
                if chunk.search_results:
                    all_search_results.extend(chunk.search_results)
                yield chunk
        except BaseException:
            failed = True
            raise
        finally:
            if hasattr(response, "aclose"):
                await response.aclose()
            elif hasattr(response, "close"):
                response.close()
            if parser.message_id is not None:
                self.parent_message_id = parser.message_id
            if not failed or text_parts or thinking_parts:
                self.history.append(
                    ChatMessage(
                        role="assistant",
                        content="".join(text_parts),
                        thinking="".join(thinking_parts),
                        message_id=self.parent_message_id,
                        search_results=all_search_results,
                    )
                )
            elif self.history and self.history[-1].role == "user":
                self.history.pop()

    async def send_message(
        self,
        prompt: str,
        stream: bool = False,
        *,
        thinking_enabled: bool | None = None,
        search_enabled: bool | None = None,
        on_chunk: Callable[[StreamChunk], None] | None = None,
    ) -> GenerateContentResponse:
        """Send a message asynchronously and return the complete :class:`GenerateContentResponse`."""
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        search_results: list[SearchResult] = []
        last_status: str | None = None
        last_tokens: int | None = None

        async for chunk in self.send_message_stream(
            prompt,
            thinking_enabled=thinking_enabled,
            search_enabled=search_enabled,
        ):
            if chunk.text:
                text_parts.append(chunk.text)
            if chunk.thinking:
                thinking_parts.append(chunk.thinking)
            if chunk.search_results:
                search_results.extend(chunk.search_results)
            if chunk.status is not None:
                last_status = chunk.status
            if chunk.token_usage is not None:
                last_tokens = chunk.token_usage

            if on_chunk is not None:
                on_chunk(chunk)
            elif stream:
                _print_chunk(chunk)

        if stream and on_chunk is None:
            sys.stdout.write("\n")
            sys.stdout.flush()

        return GenerateContentResponse(
            text="".join(text_parts),
            thinking="".join(thinking_parts),
            search_results=search_results,
            message_id=self.parent_message_id,
            session_id=self.chat_session_id,
            model=self.model.model_name,
            token_usage=last_tokens,
            status=last_status,
        )

    async def stop_generation(self) -> None:
        """Request DeepSeek to stop the currently active generation in this session."""
        if not self.chat_session_id or self.parent_message_id is None:
            return
        url = f"{self.model.base_url}/chat/stop_generation"
        await self.model._request_with_retry(
            "POST",
            url,
            headers=self.model._get_headers(include_model_headers=False),
            json_body={
                "chat_session_id": self.chat_session_id,
                "message_id": self.parent_message_id,
            },
            context="Stop generation",
        )

    async def rename(self, title: str) -> None:
        """Rename this chat session."""
        session_id = await self._init_session()
        await self.model.rename_session(session_id, title)

    async def delete(self) -> None:
        """Delete this chat session from DeepSeek servers."""
        if self.chat_session_id:
            await self.model.delete_session(self.chat_session_id)
