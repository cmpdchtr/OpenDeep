"""Stateful Server-Sent Events (SSE) parser for DeepSeek's streaming protocol."""

from __future__ import annotations

import json
import re
from typing import Any

from .types import SearchResult, StreamChunk

_FRAGMENT_CONTENT_RE = re.compile(r"^response/fragments/(-?\d+)/content$")
_FRAGMENT_RESULTS_RE = re.compile(r"^response/fragments/(-?\d+)/results$")

# SSE event names whose payloads carry session metadata rather than assistant text.
_NON_CONTENT_EVENTS = frozenset({"title", "update_session", "finish", "close", "error"})

# Explicit whitelist of patch paths that carry assistant or reasoning text.
_CONTENT_PATHS = frozenset(
    {
        "response/content",
        "content",
        "response/thinking_content",
        "thinking_content",
    }
)


def _is_content_path(path: str) -> bool:
    return path in _CONTENT_PATHS or bool(_FRAGMENT_CONTENT_RE.match(path))


def _parse_search_results(raw_results: Any) -> list[SearchResult]:
    """Convert raw DeepSeek search citation dicts into ``SearchResult`` objects."""
    if not isinstance(raw_results, list):
        return []
    parsed: list[SearchResult] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        url = item.get("url") or item.get("link") or ""
        if not url:
            continue
        parsed.append(
            SearchResult(
                url=str(url),
                title=str(item.get("title") or ""),
                snippet=str(item.get("snippet") or item.get("summary") or ""),
                site_name=str(item.get("site_name") or item.get("source") or ""),
                published_at=item.get("published_at"),
            )
        )
    return parsed


class SSEStreamParser:
    """Parses DeepSeek's incremental JSON-patch SSE stream into :class:`StreamChunk` objects.

    Supports:
    - DeepSeek v0 JSON-patch frames (``p`` path, ``o`` operation: ``SET``/``APPEND``/``BATCH``,
      ``v`` value) including relative paths inside ``BATCH`` arrays
    - Fragment lists (``THINK``, ``RESPONSE``, ``SEARCH`` with web citations)
    - Shorthand continuation frames where ``p`` is omitted
    - OpenAI-compatible ``choices[0].delta`` frames
    - ``response_message_id`` and ``accumulated_token_usage`` tracking
    """

    def __init__(self) -> None:
        self.current_event: str | None = None
        self.current_patch_target: str = "response/content"
        self.current_fragment_type: str = "RESPONSE"
        self.fragment_types: list[str] = []
        self.message_id: int | None = None
        self.status: str | None = None
        self.token_usage: int | None = None

    def feed_line(self, raw_line: bytes | str) -> StreamChunk | None:
        """Consume one raw SSE line and return a :class:`StreamChunk` if it carries data."""
        line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else raw_line
        line = line.strip()
        if not line:
            # Per the SSE spec, a blank line dispatches and resets the current event type.
            self.current_event = None
            return None

        if line.startswith("event:"):
            self.current_event = line[6:].strip()
            if self.current_event == "close":
                self.status = self.status or "FINISHED"
            return None

        if not line.startswith("data:"):
            return None

        event_name = self.current_event
        self.current_event = None

        raw_data = line[5:].strip()
        if not raw_data:
            return None
        if raw_data == "[DONE]":
            self.status = self.status or "FINISHED"
            return StreamChunk(status="DONE", message_id=self.message_id)

        try:
            data = json.loads(raw_data)
        except json.JSONDecodeError:
            return None

        if not isinstance(data, dict):
            return None

        if event_name in _NON_CONTENT_EVENTS:
            if "response_message_id" in data and data["response_message_id"] is not None:
                self.message_id = int(data["response_message_id"])
            return None

        return self._process_payload(data)

    def _process_payload(self, data: dict[str, Any]) -> StreamChunk | None:
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        search_results: list[SearchResult] = []
        chunk_status: str | None = None
        chunk_tokens: int | None = None

        # Top-level message ID (sent in ready / initial frames)
        if "response_message_id" in data and data["response_message_id"] is not None:
            self.message_id = int(data["response_message_id"])

        # OpenAI-compatible delta fallback
        if "choices" in data and isinstance(data["choices"], list) and data["choices"]:
            choice0 = data["choices"][0]
            if isinstance(choice0, dict):
                delta = choice0.get("delta") or {}
                if isinstance(delta, dict):
                    if delta.get("content"):
                        text_parts.append(str(delta["content"]))
                    if delta.get("reasoning_content"):
                        thinking_parts.append(str(delta["reasoning_content"]))
                finish_reason = choice0.get("finish_reason")
                if finish_reason:
                    chunk_status = str(finish_reason).upper()
                    self.status = chunk_status

        elif "v" in data:
            self._apply_patch(
                path=data.get("p"),
                op=data.get("o"),
                val=data["v"],
                text_parts=text_parts,
                thinking_parts=thinking_parts,
                search_results=search_results,
            )
            chunk_status = self.status
            chunk_tokens = self.token_usage

        text = "".join(text_parts)
        thinking = "".join(thinking_parts)
        if not (text or thinking or search_results or chunk_status in ("FINISHED", "CONTENT_FILTER")):
            return None

        return StreamChunk(
            text=text,
            thinking=thinking,
            search_results=search_results,
            message_id=self.message_id,
            status=chunk_status,
            token_usage=chunk_tokens,
            raw=data,
        )

    def _fragment_type_for_index(self, idx: int) -> str:
        if self.fragment_types and -len(self.fragment_types) <= idx < len(self.fragment_types):
            return self.fragment_types[idx]
        return self.current_fragment_type

    def _consume_fragment(
        self,
        frag: dict[str, Any],
        text_parts: list[str],
        thinking_parts: list[str],
        search_results: list[SearchResult],
    ) -> None:
        frag_type = str(frag.get("type") or "RESPONSE").upper()
        self.current_fragment_type = frag_type
        self.fragment_types.append(frag_type)

        if frag_type == "SEARCH":
            search_results.extend(_parse_search_results(frag.get("results")))
            return

        content = frag.get("content")
        if isinstance(content, str) and content:
            if frag_type == "THINK":
                thinking_parts.append(content)
            else:
                text_parts.append(content)

    def _apply_patch(
        self,
        *,
        path: str | None,
        op: str | None,
        val: Any,
        text_parts: list[str],
        thinking_parts: list[str],
        search_results: list[SearchResult],
    ) -> None:
        effective_path = path if path is not None else self.current_patch_target

        # Only update the sticky continuation target for content/fragment paths so
        # metadata patches (e.g. status, elapsed_secs) never clobber subsequent
        # shorthand continuation frames where ``p`` is omitted.
        if path is not None and (_is_content_path(path) or path == "response/fragments"):
            self.current_patch_target = path

        # BATCH operation: val is a list of nested patch dicts
        if op == "BATCH" and isinstance(val, list):
            parent_path = effective_path.rstrip("/")
            for item in val:
                if isinstance(item, dict) and "v" in item:
                    child_path = item.get("p")
                    if (
                        isinstance(child_path, str)
                        and parent_path
                        and not child_path.startswith("response/")
                        and child_path != "response"
                    ):
                        resolved_path: str | None = f"{parent_path}/{child_path.lstrip('/')}"
                    else:
                        resolved_path = child_path
                    self._apply_patch(
                        path=resolved_path,
                        op=item.get("o"),
                        val=item["v"],
                        text_parts=text_parts,
                        thinking_parts=thinking_parts,
                        search_results=search_results,
                    )
            return

        # Full response bootstrap object
        if isinstance(val, dict) and "response" in val and isinstance(val["response"], dict):
            resp = val["response"]
            if resp.get("message_id") is not None:
                self.message_id = int(resp["message_id"])
            if resp.get("status"):
                self.status = str(resp["status"])
            if resp.get("accumulated_token_usage") is not None:
                self.token_usage = int(resp["accumulated_token_usage"])
            fragments = resp.get("fragments")
            if isinstance(fragments, list):
                for frag in fragments:
                    if isinstance(frag, dict):
                        self._consume_fragment(frag, text_parts, thinking_parts, search_results)
            return

        # Fragment list append/set
        if isinstance(val, list) and effective_path in ("response/fragments", "fragments"):
            for frag in val:
                if isinstance(frag, dict):
                    self._consume_fragment(frag, text_parts, thinking_parts, search_results)
            return

        # Search results patch: response/fragments/<idx>/results
        if _FRAGMENT_RESULTS_RE.match(effective_path):
            search_results.extend(_parse_search_results(val))
            return

        # Status & token usage patches (both absolute and relative paths)
        if effective_path in ("response/status", "status"):
            if isinstance(val, str):
                self.status = val
            return

        if effective_path in ("response/accumulated_token_usage", "accumulated_token_usage"):
            if isinstance(val, (int, float)):
                self.token_usage = int(val)
            return

        # Indexed fragment content patch: response/fragments/<idx>/content
        frag_match = _FRAGMENT_CONTENT_RE.match(effective_path)
        if frag_match and isinstance(val, str):
            idx = int(frag_match.group(1))
            frag_type = self._fragment_type_for_index(idx)
            if frag_type == "THINK":
                thinking_parts.append(val)
            elif frag_type != "SEARCH":
                text_parts.append(val)
            return

        # Plain string content patch — whitelisted so unknown metadata fields never leak.
        if isinstance(val, str):
            is_shorthand = path is None and self.current_patch_target in (
                *_CONTENT_PATHS,
                "response/fragments",
            )
            if not (is_shorthand or effective_path in _CONTENT_PATHS):
                return
            if self.current_fragment_type == "SEARCH":
                return
            if self.current_fragment_type == "THINK" or "thinking" in effective_path:
                thinking_parts.append(val)
            else:
                text_parts.append(val)
