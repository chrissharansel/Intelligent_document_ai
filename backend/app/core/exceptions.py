class CopilotError(Exception):
    status_code = 500

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class NotFoundError(CopilotError):
    status_code = 404


class PermissionDeniedError(CopilotError):
    status_code = 403


class ReadOnlyViolationError(CopilotError):
    """Raised whenever anything other than a SELECT is attempted on the source database."""
    status_code = 500


class SourceDatabaseError(CopilotError):
    status_code = 502


class LLMError(CopilotError):
    status_code = 503


class LLMRateLimitError(LLMError):
    status_code = 429


class LLMConfigurationError(LLMError):
    status_code = 503


class IngestionBusyError(CopilotError):
    status_code = 409
