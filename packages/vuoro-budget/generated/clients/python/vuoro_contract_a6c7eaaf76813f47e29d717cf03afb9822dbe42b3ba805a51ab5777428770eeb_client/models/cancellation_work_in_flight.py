from enum import StrEnum


class CancellationWorkInFlight(StrEnum):
    NO = "no"
    POSSIBLE = "possible"

    def __str__(self) -> str:
        return str(self.value)
