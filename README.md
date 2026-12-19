<div align="center">

# OpenDeep `v1.0`

### Modern Unofficial Python Client & CLI for DeepSeek

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Version](https://img.shields.io/badge/Version-1.0.0-orange.svg)](https://github.com/cmpdchtr/OpenDeep)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Code Style](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)

[![Install Violentmonkey Script](https://img.shields.io/badge/Violentmonkey-Install%20Token%20Helper-4F8CFF?style=for-the-badge&logo=javascript&logoColor=white)](https://raw.githubusercontent.com/cmpdchtr/OpenDeep/main/userscript/opendeep-helper.user.js)

**Access DeepSeek's models with a clean, typed, sync & async Python API and built-in CLI — no paid API key required.**

[What's New](#-whats-new-in-v10) • [Violentmonkey Helper](#-violentmonkey-token-helper) • [Installation](#-installation) • [Quick Start](#-quick-start) • [Documentation](#-documentation) • [CLI](#-cli-usage)

</div>

---

## What's New in v1.0

OpenDeep `v1.0.0` is a ground-up overhaul fixing major v0.9 bugs and adding modern features:

- **True Streaming Iterators** — `model.stream_content()` and `chat.send_message_stream()` yield structured `StreamChunk` objects (both sync & async) instead of only printing to stdout
- **Full Response Metadata** — `GenerateContentResponse` now exposes `.text`, `.thinking` (DeepThink reasoning), `.search_results` (web search citations), `.message_id`, `.session_id`, and `.token_usage`
- **Fixed DeepSeek SSE Protocol Parser** — Proper handling of `BATCH` JSON-patch frames, `THINK` / `RESPONSE` / `SEARCH` fragments, indexed fragment patches, and `biz_code` error envelopes
- **Fast Cached WASM PoW (No NumPy!)** — Compiled WASM module is cached across calls (no recompiling on every message), runs off the event loop in async mode via `asyncio.to_thread()`, and drops the heavy `numpy` dependency completely
- **Smart Token Normalization** — Automatically unwraps JSON-formatted `localStorage` values (`{"value": "...", "__version": "0"}`), strips `Bearer ` prefixes, and reads `DEEPSEEK_TOKEN` / `OPENDEEP_API_KEY` env vars automatically
- **Session Management & Web Chat Resume** — List, fetch history, rename, delete, and resume any `chat.deepseek.com` conversation by `session_id`
- **Built-in CLI** — Run `opendeep ask "..."`, `opendeep chat`, `opendeep models`, and `opendeep sessions` straight from your terminal
- **Typed Exceptions & Retries** — Structured error hierarchy (`AuthenticationError`, `RateLimitError`, `PoWError`, `SessionError`, `StreamError`, `APIError`) with automatic exponential backoff
- **Violentmonkey Userscript** — One-click token, `.env`, Python snippet, and session ID copier right inside `chat.deepseek.com`

---

## Violentmonkey Token Helper

Skip digging through browser DevTools every time your token refreshes! Install the official **OpenDeep Token & Session Helper** userscript for [Violentmonkey](https://violentmonkey.github.io/) (also compatible with Tampermonkey):

<div align="center">

[![Install with Violentmonkey](https://img.shields.io/badge/⚡%20Install%20Userscript-Violentmonkey%20%2F%20Tampermonkey-4F8CFF?style=for-the-badge)](https://raw.githubusercontent.com/cmpdchtr/OpenDeep/main/userscript/opendeep-helper.user.js)

</div>

**What it adds to `chat.deepseek.com`:**
- **Floating collapsible widget** (auto-adapts to DeepSeek's dark/light theme, isolated via Shadow DOM)
- **One-click Copy Token** — automatically unwraps `userToken` from `localStorage`
- **One-click Copy `.env`** — copies `export DEEPSEEK_TOKEN="..."`
- **One-click Copy Python** — copies a ready-to-run `opendeep` snippet (with `session_id` if inside a chat)
- **One-click Copy Session ID** — grab the active chat UUID to resume it in Python or CLI
- **Keyboard shortcut** (`Alt+Shift+D`) and **Violentmonkey menu commands**

> **Source:** [`userscript/opendeep-helper.user.js`](userscript/opendeep-helper.user.js)

---

## Supported Models

All models support optional **DeepThink** reasoning and **Web Search** (`thinking_enabled` and `search_enabled` can be used together).

| Model | Backend Type | Default Thinking | Best For |
|-------|--------------|------------------|----------|
| `deepseek-v4-pro` | `default` | Enabled | Complex reasoning, coding, analysis |
| `deepseek-instant` | `default` | Disabled | Fast default responses & web search |
| `deepseek-v4-flash` | `default` | Disabled | Lightweight, quick completions |
| `deepseek-chat` | `default` | Disabled | General everyday conversations |
| `deepseek-reasoner` | `default` | Enabled | Math, logic, step-by-step problems |
| `deepseek-expert` | `expert` | Enabled | Specialized expert mode |
| `deepseek-vision` | `vision` | Disabled | Vision-capable mode |

---

## Installation

### From PyPI

```bash
pip install opendeep
```

With Cloudflare TLS fingerprinting (`curl_cffi`, included by default):

```bash
pip install "opendeep[cf]"
```

### From Source

```bash
git clone https://github.com/cmpdchtr/OpenDeep.git
cd OpenDeep
pip install -e ".[dev]"
```

### Requirements

- Python `3.10+`
- `curl_cffi>=0.7.0`
- `wasmtime>=18.0.0`

---

## Quick Start

### 1. Get Your Token

- **Fastest:** Click the [**Install Userscript**](https://raw.githubusercontent.com/cmpdchtr/OpenDeep/main/userscript/opendeep-helper.user.js) button above, open [chat.deepseek.com](https://chat.deepseek.com), and click **OpenDeep → Copy Token**.
- **Manual:** Open [chat.deepseek.com](https://chat.deepseek.com) → DevTools (`F12`) → **Application** → **Local Storage** → `https://chat.deepseek.com` → copy `userToken` (OpenDeep automatically unwraps `{"value": "..."}` JSON if copied verbatim).

### 2. Run Your First Completion

```python
import opendeep
from opendeep import GenerativeModel

# Or set DEEPSEEK_TOKEN in your environment and skip configure()
opendeep.configure(api_key="your_token_here")

with GenerativeModel("deepseek-v4-pro") as model:
    response = model.generate_content("Explain quantum tunneling in 3 sentences.")
    print("Thinking:", response.thinking)
    print("Answer:", response.text)
```

---

## Documentation

### Configuration

```python
import opendeep

opendeep.configure(
    api_key="your_token",          # Raw token, "Bearer ...", or localStorage JSON
    base_url="https://chat.deepseek.com/api/v0",
    timeout=120.0,
    max_retries=2,
    retry_delay=1.0,
    proxy=None,                    # Optional HTTP/SOCKS proxy URL
    impersonate="chrome",          # curl_cffi TLS fingerprint
)
```

You can also pass `api_key`, `timeout`, `proxy`, or `system_instruction` directly to `GenerativeModel(...)` or `AsyncGenerativeModel(...)`, or simply set the `DEEPSEEK_TOKEN` environment variable.

### Streaming Iterators (Sync & Async)

```python
from opendeep import GenerativeModel

with GenerativeModel("deepseek-v4-pro") as model:
    for chunk in model.stream_content("Write a haiku about Rust", thinking_enabled=True):
        if chunk.thinking:
            print(f"\033[90m{chunk.thinking}\033[0m", end="", flush=True)
        if chunk.text:
            print(chunk.text, end="", flush=True)
```

Console-streaming shorthand (`stream=True`) is still supported for full backwards compatibility:

```python
response = model.generate_content("Hello!", stream=True)
```

### Multi-turn Chat & Resuming Web Sessions

```python
from opendeep import GenerativeModel

with GenerativeModel("deepseek-v4-pro", system_instruction="Answer concisely.") as model:
    chat = model.start_chat(thinking_enabled=True)

    r1 = chat.send_message("What is Python?")
    r2 = chat.send_message("Show a 3-line example.")

    print(chat.chat_session_id)
    print(len(chat.history))  # 4 messages (2 user + 2 assistant)

    # Resume any existing chat from chat.deepseek.com by its session ID
    resumed = model.start_chat(session_id="your-session-uuid")
    print(resumed.send_message("Summarize our conversation.").text)
```

### Web Search & Citations

```python
from opendeep import GenerativeModel

with GenerativeModel("deepseek-instant") as model:
    response = model.generate_content(
        "What are the latest Python release highlights?",
        search_enabled=True,
    )
    print(response.text)
    for src in response.search_results:
        print(f"- {src.title}: {src.url}")
```

### Asynchronous API

```python
import asyncio
from opendeep import AsyncGenerativeModel

async def main():
    async with AsyncGenerativeModel("deepseek-v4-pro") as model:
        # True async streaming (PoW runs in a worker thread, never blocks the loop)
        async for chunk in model.stream_content("Explain asyncio in one paragraph."):
            if chunk.text:
                print(chunk.text, end="", flush=True)
        print()

        # Concurrent requests
        results = await asyncio.gather(
            model.generate_content("Question 1"),
            model.generate_content("Question 2"),
        )
        for r in results:
            print(r.text)

asyncio.run(main())
```

### Session Management

```python
with GenerativeModel("deepseek-instant") as model:
    for s in model.list_sessions(count=10):
        print(s.id, s.title)

    history = model.get_session_history("session-id")
    model.rename_session("session-id", "My Research Notes")
    model.delete_session("session-id")
```

### Error Handling

```python
from opendeep import (
    AuthenticationError,
    GenerativeModel,
    PoWError,
    RateLimitError,
    OpenDeepError,
)

try:
    with GenerativeModel("deepseek-v4-pro") as model:
        print(model.generate_content("Hello").text)
except AuthenticationError:
    print("Token expired — grab a fresh one with the Violentmonkey helper!")
except RateLimitError:
    print("Rate limited — back off and retry later.")
except PoWError as exc:
    print(f"PoW challenge failed: {exc}")
except OpenDeepError as exc:
    print(f"OpenDeep error: {exc}")
```

---

## CLI Usage

Once installed, the `opendeep` command is available in your terminal:

```bash
export DEEPSEEK_TOKEN="your_token_here"

# Single-turn prompt (streams by default)
opendeep ask "Explain the CAP theorem"

# With DeepThink & Web Search enabled
opendeep --think --search -m deepseek-instant ask "Latest Linux kernel release"

# Interactive multi-turn chat REPL (/think, /search, /session, /clear, /exit)
opendeep chat

# List supported models
opendeep models

# List or delete DeepSeek chat sessions
opendeep sessions
opendeep sessions --delete <session-id>
```

---

## Development

```bash
# Lint & format
ruff check opendeep/ tests/
ruff format opendeep/ tests/

# Run unit tests
pytest tests/ -v
```

---

## Disclaimer & License

This is an **unofficial** library not affiliated with, endorsed by, or supported by DeepSeek. Use responsibly and in accordance with DeepSeek's terms of service.

Licensed under the [MIT License](LICENSE).

<div align="center">

**made with hate to corps by @cmpdchtr**

[Report Bug](https://github.com/cmpdchtr/OpenDeep/issues) • [Request Feature](https://github.com/cmpdchtr/OpenDeep/issues) • [Install Userscript](https://raw.githubusercontent.com/cmpdchtr/OpenDeep/main/userscript/opendeep-helper.user.js)

</div>
