from enum import StrEnum


class OperationIdempotency(StrEnum):
    NOT_ALLOWED = "not-allowed"
    OPTIONAL = "optional"
    REQUIRED = "required"

    def __str__(self) -> str:
        return str(self.value)
