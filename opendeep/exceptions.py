"""Custom exception hierarchy for OpenDeep."""

from __future__ import annotations


class OpenDeepError(Exception):
    """Base exception for all OpenDeep errors."""


class ConfigurationError(OpenDeepError):
    """Raised when required client configuration (such as an API token) is missing or invalid."""


class APIError(OpenDeepError):
    """Raised when the DeepSeek API returns an HTTP or business-logic error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        biz_code: int | None = None,
        response_body: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.biz_code = biz_code
        self.response_body = response_body


class AuthenticationError(APIError):
    """Raised when authentication fails (invalid, missing, or expired userToken)."""


class RateLimitError(APIError):
    """Raised when the DeepSeek API rate-limits or rejects requests due to quota."""


class PoWError(OpenDeepError):
    """Raised when fetching or solving a Proof-of-Work challenge fails."""


class SessionError(APIError):
    """Raised when creating, fetching, renaming, or deleting a chat session fails."""


class StreamError(OpenDeepError):
    """Raised when the SSE completion stream returns an unexpected response or fails."""
