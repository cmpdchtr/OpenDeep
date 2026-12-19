"""Command-line interface for OpenDeep."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from . import __version__
from .config import configure
from .exceptions import OpenDeepError
from .models import GenerativeModel
from .types import DEFAULT_MODEL, MODELS


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="opendeep",
        description="OpenDeep — Unofficial CLI & Python client for DeepSeek.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"opendeep {__version__}")
    parser.add_argument(
        "-t",
        "--token",
        default=None,
        help="DeepSeek userToken (defaults to DEEPSEEK_TOKEN / OPENDEEP_API_KEY env var).",
    )
    parser.add_argument(
        "-m",
        "--model",
        default=DEFAULT_MODEL,
        help=f"Model name (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--think",
        dest="thinking",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable or disable DeepThink reasoning.",
    )
    parser.add_argument(
        "--search",
        action="store_true",
        default=False,
        help="Enable web search.",
    )
    parser.add_argument(
        "--no-stream",
        action="store_true",
        default=False,
        help="Wait for the complete response instead of streaming.",
    )
    parser.add_argument(
        "--system",
        default=None,
        help="Optional system instruction prepended to the first turn.",
    )
    parser.add_argument(
        "--session",
        default=None,
        help="Resume an existing chat session ID.",
    )

    subparsers = parser.add_subparsers(dest="command")

    ask_parser = subparsers.add_parser("ask", help="Send a single prompt.")
    ask_parser.add_argument("prompt", nargs="+", help="Prompt text to send.")

    subparsers.add_parser("chat", help="Start an interactive multi-turn chat REPL.")
    subparsers.add_parser("models", help="List supported models and defaults.")

    sessions_parser = subparsers.add_parser("sessions", help="List or delete chat sessions.")
    sessions_parser.add_argument("-n", "--count", type=int, default=20, help="Number of sessions to list.")
    sessions_parser.add_argument("--delete", metavar="SESSION_ID", default=None, help="Delete a session by ID.")
    sessions_parser.add_argument(
        "--delete-all", action="store_true", default=False, help="Delete all chat sessions."
    )

    return parser


def _cmd_models() -> int:
    print(f"{'MODEL':<20} {'TYPE':<10} {'DEFAULT THINK':<14} DESCRIPTION")
    print("-" * 80)
    for info in MODELS.values():
        think = "yes" if info.default_thinking else "no"
        print(f"{info.name:<20} {info.model_type:<10} {think:<14} {info.description}")
    return 0


def _cmd_sessions(args: argparse.Namespace) -> int:
    with GenerativeModel(args.model, api_key=args.token) as model:
        if args.delete_all:
            model.delete_all_sessions()
            print("Deleted all chat sessions.")
            return 0
        if args.delete:
            model.delete_session(args.delete)
            print(f"Deleted session: {args.delete}")
            return 0

        sessions = model.list_sessions(count=args.count)
        if not sessions:
            print("No chat sessions found.")
            return 0
        for s in sessions:
            title = s.title or "(untitled)"
            print(f"{s.id}  {title}")
    return 0


def _cmd_ask(args: argparse.Namespace) -> int:
    prompt = " ".join(args.prompt).strip()
    if not prompt:
        print("Error: prompt cannot be empty.", file=sys.stderr)
        return 2

    with GenerativeModel(
        args.model,
        api_key=args.token,
        system_instruction=args.system,
    ) as model:
        chat = model.start_chat(
            thinking_enabled=args.thinking,
            search_enabled=args.search,
            session_id=args.session,
        )
        response = chat.send_message(prompt, stream=not args.no_stream)
        if args.no_stream:
            if response.thinking:
                print(f"\033[90m{response.thinking}\033[0m")
            print(response.text)
        if response.search_results:
            print("\nSources:")
            for idx, src in enumerate(response.search_results, 1):
                label = src.title or src.url
                print(f"  [{idx}] {label} — {src.url}")
    return 0


def _cmd_chat(args: argparse.Namespace) -> int:
    print(f"OpenDeep {__version__} Interactive Chat ({args.model})")
    print("Commands: /think, /search, /session, /clear, /exit\n")

    with GenerativeModel(
        args.model,
        api_key=args.token,
        system_instruction=args.system,
    ) as model:
        chat = model.start_chat(
            thinking_enabled=args.thinking,
            search_enabled=args.search,
            session_id=args.session,
        )

        while True:
            try:
                user_input = input("\nYou> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nBye!")
                return 0

            if not user_input:
                continue
            if user_input in ("/exit", "/quit"):
                print("Bye!")
                return 0
            if user_input == "/think":
                chat.thinking_enabled = not chat.thinking_enabled
                print(f"DeepThink: {'ON' if chat.thinking_enabled else 'OFF'}")
                continue
            if user_input == "/search":
                chat.search_enabled = not chat.search_enabled
                print(f"Web Search: {'ON' if chat.search_enabled else 'OFF'}")
                continue
            if user_input == "/session":
                print(f"Session ID: {chat.chat_session_id}")
                continue
            if user_input == "/clear":
                chat = model.start_chat(
                    thinking_enabled=chat.thinking_enabled,
                    search_enabled=chat.search_enabled,
                )
                print(f"Started new session: {chat.chat_session_id}")
                continue

            print("\nDeepSeek> ", end="", flush=True)
            response = chat.send_message(user_input, stream=not args.no_stream)
            if args.no_stream:
                if response.thinking:
                    print(f"\033[90m{response.thinking}\033[0m")
                print(response.text)
            if response.search_results:
                print("Sources:")
                for idx, src in enumerate(response.search_results, 1):
                    print(f"  [{idx}] {src.title or src.url} — {src.url}")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for ``opendeep``."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.token:
        configure(api_key=args.token)

    try:
        if args.command == "models":
            return _cmd_models()
        if args.command == "sessions":
            return _cmd_sessions(args)
        if args.command == "ask":
            return _cmd_ask(args)
        if args.command == "chat":
            return _cmd_chat(args)
        parser.print_help()
        return 0
    except OpenDeepError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
