"""Unit tests for opendeep.sse.SSEStreamParser."""

from __future__ import annotations

import json

from opendeep.sse import SSEStreamParser


def _sse(payload: dict) -> bytes:
    return f"data: {json.dumps(payload)}".encode()


def test_parse_deepseek_fragments_think_search_response_and_batch() -> None:
    parser = SSEStreamParser()

    lines = [
        b"event: ready",
        _sse({"request_message_id": 1, "response_message_id": 2}),
        _sse(
            {
                "v": {
                    "response": {
                        "message_id": 2,
                        "status": "WIP",
                        "fragments": [
                            {
                                "type": "SEARCH",
                                "results": [
                                    {
                                        "url": "https://example.com/ai",
                                        "title": "AI News",
                                        "snippet": "Latest updates",
                                        "site_name": "Example",
                                    }
                                ],
                            },
                            {"type": "THINK", "content": "Let me think"},
                        ],
                    }
                }
            }
        ),
        _sse({"p": "response/fragments/-1/content", "o": "APPEND", "v": " carefully."}),
        _sse(
            {
                "p": "response/fragments",
                "o": "APPEND",
                "v": [{"type": "RESPONSE", "content": "Hello"}],
            }
        ),
        _sse({"v": ", world!"}),
        _sse(
            {
                "p": "response",
                "o": "BATCH",
                "v": [
                    {"p": "response/fragments/-1/content", "o": "APPEND", "v": " Done."},
                    {"p": "response/status", "o": "SET", "v": "FINISHED"},
                    {"p": "response/accumulated_token_usage", "o": "SET", "v": 128},
                ],
            }
        ),
        b"data: [DONE]",
    ]

    chunks = [c for line in lines if (c := parser.feed_line(line)) is not None]

    full_text = "".join(c.text for c in chunks)
    full_thinking = "".join(c.thinking for c in chunks)
    all_sources = [s for c in chunks for s in c.search_results]

    assert full_text == "Hello, world! Done."
    assert full_thinking == "Let me think carefully."
    assert len(all_sources) == 1
    assert all_sources[0].url == "https://example.com/ai"
    assert all_sources[0].title == "AI News"
    assert parser.message_id == 2
    assert parser.status == "FINISHED"
    assert parser.token_usage == 128
    assert chunks[-1].is_done


def test_parse_openai_compatible_delta_and_malformed_json() -> None:
    parser = SSEStreamParser()

    assert parser.feed_line(b"") is None
    assert parser.feed_line(b": heartbeat comment") is None
    assert parser.feed_line(b"data: {not valid json") is None

    c1 = parser.feed_line(
        _sse({"choices": [{"delta": {"reasoning_content": "step 1", "content": "Ans"}}]})
    )
    assert c1 is not None
    assert c1.thinking == "step 1"
    assert c1.text == "Ans"

    c2 = parser.feed_line(
        _sse({"choices": [{"delta": {"content": "wer"}, "finish_reason": "stop"}]})
    )
    assert c2 is not None
    assert c2.text == "wer"
    assert c2.status == "STOP"


def test_batch_relative_status_does_not_leak_into_text() -> None:
    parser = SSEStreamParser()
    lines = [
        _sse({"v": {"response": {"message_id": 5, "fragments": [{"type": "RESPONSE", "content": "Hello."}]}}}),
        _sse(
            {
                "p": "response",
                "o": "BATCH",
                "v": [
                    {"p": "status", "v": "FINISHED"},
                    {"p": "accumulated_token_usage", "v": 77},
                    {"p": "quasi_status", "v": "FINISHED"},
                ],
            }
        ),
        _sse({"p": "status", "v": "FINISHED"}),
    ]
    chunks = [c for line in lines if (c := parser.feed_line(line)) is not None]
    assert "".join(c.text for c in chunks) == "Hello."
    assert parser.status == "FINISHED"
    assert parser.token_usage == 77


def test_unknown_metadata_paths_and_title_event_never_leak() -> None:
    parser = SSEStreamParser()
    lines = [
        b"event: title",
        _sse({"p": "title", "v": "Auto Chat Title"}),
        b"",
        b"event: update_session",
        _sse({"v": "should_be_ignored"}),
        b"",
        _sse({"v": {"response": {"message_id": 9, "fragments": [{"type": "RESPONSE", "content": "Hello"}]}}}),
        _sse({"p": "response/model", "v": "deepseek-v4-flash"}),
        _sse({"p": "response/tips", "v": "internal tip"}),
        _sse({"p": "response/fragments/0/queries/0", "v": "search query"}),
        _sse(
            {
                "p": "response",
                "o": "BATCH",
                "v": [{"p": "elapsed_secs", "v": 1.2}],
            }
        ),
        # Shorthand continuation after metadata BATCH must still append to response text
        _sse({"v": " world"}),
        _sse({"p": "response", "o": "BATCH", "v": [{"p": "status", "v": "FINISHED"}]}),
    ]
    chunks = [c for line in lines if (c := parser.feed_line(line)) is not None]
    assert "".join(c.text for c in chunks) == "Hello world"
    assert parser.status == "FINISHED"
