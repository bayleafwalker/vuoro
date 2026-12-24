from enum import StrEnum


class ReservationSummaryCostState(StrEnum):
    ESTIMATED = "estimated"
    KNOWN = "known"
    NOT_INCURRED = "not-incurred"
    PARTIAL = "partial"
    UNKNOWN = "unknown"

    def __str__(self) -> str:
        return str(self.value)
