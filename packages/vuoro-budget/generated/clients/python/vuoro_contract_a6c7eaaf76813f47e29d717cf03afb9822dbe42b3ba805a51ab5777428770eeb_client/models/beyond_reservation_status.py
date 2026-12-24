from enum import StrEnum


class BeyondReservationStatus(StrEnum):
    BOUNDED = "bounded"
    NONE = "none"
    UNKNOWN = "unknown"

    def __str__(self) -> str:
        return str(self.value)
