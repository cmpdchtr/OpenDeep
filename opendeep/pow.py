"""Proof-of-Work (PoW) solver for DeepSeek's ``DeepSeekHashV1`` WASM challenge."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import threading
from pathlib import Path
from typing import Any

from .exceptions import PoWError

try:
    import wasmtime

    HAS_WASM = True
except ImportError:
    wasmtime = None  # type: ignore[assignment]
    HAS_WASM = False

WASM_PATH = str(Path(__file__).resolve().parent / "pow.wasm")

_CACHE_LOCK = threading.Lock()
_COMPILED_CACHE: dict[str, tuple[Any, Any]] = {}


def _get_compiled_module(wasm_path: str) -> tuple[Any, Any]:
    """Load and compile the WASM module once per path (thread-safe)."""
    if not HAS_WASM or wasmtime is None:
        raise PoWError(
            "PoW solver dependency 'wasmtime' is missing. Install it via: pip install wasmtime"
        )

    resolved = os.path.abspath(wasm_path)
    with _CACHE_LOCK:
        cached = _COMPILED_CACHE.get(resolved)
        if cached is not None:
            return cached

        if not os.path.isfile(resolved):
            raise PoWError(f"PoW WASM binary not found at: {resolved}")

        engine = wasmtime.Engine()
        with open(resolved, "rb") as wasm_file:
            wasm_bytes = wasm_file.read()
        module = wasmtime.Module(engine, wasm_bytes)
        _COMPILED_CACHE[resolved] = (engine, module)
        return engine, module


class DeepSeekHash:
    """Low-level interface to the WebAssembly module that solves DeepSeek PoW challenges."""

    def __init__(self) -> None:
        self.engine: Any = None
        self.module: Any = None
        self.instance: Any = None
        self.memory: Any = None
        self.store: Any = None

    def init(self, wasm_path: str = WASM_PATH) -> DeepSeekHash:
        """Load (or reuse cached) compiled WASM module and prepare for solving."""
        self.engine, self.module = _get_compiled_module(wasm_path)
        self._instantiate()
        return self

    def _instantiate(self) -> None:
        """Create a fresh WASM instance from the cached compiled module.

        Instantiation from a pre-compiled ``wasmtime.Module`` is sub-millisecond and
        guarantees a clean linear memory heap on every solve.
        """
        assert wasmtime is not None
        self.store = wasmtime.Store(self.engine)
        linker = wasmtime.Linker(self.engine)
        linker.define_wasi()
        self.instance = linker.instantiate(self.store, self.module)
        self.memory = self.instance.exports(self.store)["memory"]

    def _write_to_memory(self, text: str) -> tuple[int, int]:
        """Allocate memory in the WASM instance and copy UTF-8 bytes into it."""
        encoded = text.encode("utf-8")
        length = len(encoded)
        ptr: int = self.instance.exports(self.store)["__wbindgen_export_0"](
            self.store, length, 1
        )
        self.memory.write(self.store, encoded, ptr)
        return ptr, length

    def calculate_hash(
        self,
        algorithm: str,
        challenge: str,
        salt: str,
        difficulty: int,
        expire_at: int,
    ) -> int | None:
        """Execute the WASM solver and return the integer nonce (or ``None`` if unsolved)."""
        if self.engine is None or self.module is None:
            self.init(WASM_PATH)
        else:
            # Fresh instance from cached module prevents linear-memory growth over time.
            self._instantiate()

        if algorithm != "DeepSeekHashV1":
            raise PoWError(f"Unsupported PoW algorithm: {algorithm!r}")

        prefix = f"{salt}_{expire_at}_"
        exports = self.instance.exports(self.store)
        retptr: int = exports["__wbindgen_add_to_stack_pointer"](self.store, -16)

        try:
            challenge_ptr, challenge_len = self._write_to_memory(challenge)
            prefix_ptr, prefix_len = self._write_to_memory(prefix)

            exports["wasm_solve"](
                self.store,
                retptr,
                challenge_ptr,
                challenge_len,
                prefix_ptr,
                prefix_len,
                float(difficulty),
            )

            status_bytes = self.memory.read(self.store, retptr, retptr + 4)
            status = struct.unpack("<i", status_bytes)[0]
            if status == 0:
                return None

            value_bytes = self.memory.read(self.store, retptr + 8, retptr + 16)
            value: float = struct.unpack("<d", value_bytes)[0]
            return int(value)
        finally:
            exports["__wbindgen_add_to_stack_pointer"](self.store, 16)


class DeepSeekPOW:
    """High-level solver for DeepSeek's Proof-of-Work challenge."""

    def __init__(self, wasm_path: str = WASM_PATH) -> None:
        self.wasm_path = wasm_path
        self.hasher = DeepSeekHash().init(wasm_path)
        self._lock = threading.Lock()

    def solve_challenge(self, challenge_config: dict[str, Any]) -> str:
        """Solve a PoW challenge dict and return the Base64-encoded header payload."""
        required_keys = (
            "algorithm",
            "challenge",
            "salt",
            "difficulty",
            "expire_at",
            "signature",
            "target_path",
        )
        missing = [k for k in required_keys if k not in challenge_config]
        if missing:
            raise PoWError(f"PoW challenge payload missing required keys: {', '.join(missing)}")

        with self._lock:
            answer = self.hasher.calculate_hash(
                challenge_config["algorithm"],
                challenge_config["challenge"],
                challenge_config["salt"],
                int(challenge_config["difficulty"]),
                int(challenge_config["expire_at"]),
            )

        if answer is None:
            raise PoWError("WASM PoW solver failed to find a valid nonce for the challenge.")

        result = {
            "algorithm": challenge_config["algorithm"],
            "challenge": challenge_config["challenge"],
            "salt": challenge_config["salt"],
            "answer": answer,
            "signature": challenge_config["signature"],
            "target_path": challenge_config["target_path"],
        }
        encoded = json.dumps(result, separators=(",", ":")).encode("utf-8")
        return base64.b64encode(encoded).decode("utf-8")

    async def solve_challenge_async(self, challenge_config: dict[str, Any]) -> str:
        """Solve a PoW challenge in a background thread so asyncio loops stay responsive."""
        return await asyncio.to_thread(self.solve_challenge, challenge_config)


_DEFAULT_SOLVER: DeepSeekPOW | None = None
_SOLVER_LOCK = threading.Lock()


def get_pow_solver(wasm_path: str = WASM_PATH) -> DeepSeekPOW:
    """Return a cached thread-safe :class:`DeepSeekPOW` instance."""
    global _DEFAULT_SOLVER
    if wasm_path != WASM_PATH:
        return DeepSeekPOW(wasm_path)

    with _SOLVER_LOCK:
        if _DEFAULT_SOLVER is None:
            _DEFAULT_SOLVER = DeepSeekPOW(wasm_path)
        return _DEFAULT_SOLVER
