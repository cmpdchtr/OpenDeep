"""Unit tests for opendeep.pow."""

from __future__ import annotations

import base64
import json
from unittest.mock import MagicMock

import pytest

from opendeep.exceptions import PoWError
from opendeep.pow import DeepSeekPOW


def test_pow_solve_challenge_encodes_expected_json(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_hasher = MagicMock()
    fake_hasher.calculate_hash.return_value = 424242

    solver = DeepSeekPOW.__new__(DeepSeekPOW)
    solver.wasm_path = "dummy.wasm"
    solver.hasher = fake_hasher
    import threading

    solver._lock = threading.Lock()

    challenge = {
        "algorithm": "DeepSeekHashV1",
        "challenge": "deadbeef",
        "salt": "salty",
        "difficulty": 144000,
        "expire_at": 1700000000000,
        "signature": "sig123",
        "target_path": "/api/v0/chat/completion",
    }

    encoded = solver.solve_challenge(challenge)
    decoded = json.loads(base64.b64decode(encoded).decode("utf-8"))

    assert decoded == {
        "algorithm": "DeepSeekHashV1",
        "challenge": "deadbeef",
        "salt": "salty",
        "answer": 424242,
        "signature": "sig123",
        "target_path": "/api/v0/chat/completion",
    }


def test_pow_missing_keys_raises_error() -> None:
    solver = DeepSeekPOW.__new__(DeepSeekPOW)
    with pytest.raises(PoWError, match="missing required keys"):
        solver.solve_challenge({"algorithm": "DeepSeekHashV1"})
