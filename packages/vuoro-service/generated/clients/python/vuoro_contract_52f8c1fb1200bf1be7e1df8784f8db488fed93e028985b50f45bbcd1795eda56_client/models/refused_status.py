from enum import StrEnum


class RefusedStatus(StrEnum):
    ERROR = "error"
    REJECTED = "rejected"

    def __str__(self) -> str:
        return str(self.value)
