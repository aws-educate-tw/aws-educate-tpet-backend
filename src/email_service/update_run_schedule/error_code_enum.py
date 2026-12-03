from enum import Enum


class ValidationErrorCode(str, Enum):
    """Enumeration of validation error codes."""

    # General validation errors
    VALIDATION_ERROR = "VALIDATION_ERROR"
    VALIDATION_ERRORS = "VALIDATION_ERRORS"

    # Request body errors
    INVALID_PATCH_BODY = "INVALID_PATCH_BODY"
    UNSUPPORTED_STATUS_TRANSITION = "UNSUPPORTED_STATUS_TRANSITION"

    # Scheduled run errors
    INVALID_SCHEDULED_AT = "INVALID_SCHEDULED_AT"
    SCHEDULED_AT_PASSED = "SCHEDULED_AT_PASSED"
    SCHEDULED_AT_TOO_SOON = "SCHEDULED_AT_TOO_SOON"
    SCHEDULED_AT_AFTER_REGISTRATION_DEADLINE = (
        "SCHEDULED_AT_AFTER_REGISTRATION_DEADLINE"
    )
    SCHEDULED_AT_NOT_ALLOWED_FOR_WEBHOOK = "SCHEDULED_AT_NOT_ALLOWED_FOR_WEBHOOK"

    # Run errors, returned as 404 or 409
    RUN_NOT_FOUND = "RUN_NOT_FOUND"
    RUN_NOT_SCHEDULED = "RUN_NOT_SCHEDULED"
    SCHEDULE_NOT_READY = "SCHEDULE_NOT_READY"


class SystemErrorCode(str, Enum):
    """Enumeration of system-level error codes."""

    # AWS service errors
    SCHEDULER_ERROR = "SCHEDULER_ERROR"

    # Internal errors
    INTERNAL_SERVER_ERROR = "INTERNAL_SERVER_ERROR"
