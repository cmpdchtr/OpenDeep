"""OpenDeep — A lightweight, unofficial Python client for DeepSeek."""

from .config import Configuration, configure, get_config, normalize_token, reset_config
from .exceptions import (
    APIError,
    AuthenticationError,
    ConfigurationError,
    OpenDeepError,
    PoWError,
    RateLimitError,
    SessionError,
    StreamError,
)
from .models import (
    AsyncChatSession,
    AsyncGenerativeModel,
    ChatSession,
    GenerativeModel,
)
from .types import (
    DEFAULT_MODEL,
    MODELS,
    ChatMessage,
    ChatSessionInfo,
    GenerateContentResponse,
    ModelInfo,
    SearchResult,
    StreamChunk,
    resolve_model,
)

__version__ = "1.0.0"

__all__ = [
    "DEFAULT_MODEL",
    "MODELS",
    "APIError",
    "AsyncChatSession",
    "AsyncGenerativeModel",
    "AuthenticationError",
    "ChatMessage",
    "ChatSession",
    "ChatSessionInfo",
    "Configuration",
    "ConfigurationError",
    "GenerateContentResponse",
    "GenerativeModel",
    "ModelInfo",
    "OpenDeepError",
    "PoWError",
    "RateLimitError",
    "SearchResult",
    "SessionError",
    "StreamChunk",
    "StreamError",
    "__version__",
    "configure",
    "get_config",
    "normalize_token",
    "reset_config",
    "resolve_model",
]
