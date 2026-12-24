from enum import StrEnum


class CancellationState(StrEnum):
    AFTER_COMPLETION = "after_completion"
    BEFORE_DISPATCH = "before_dispatch"
    CONTRADICTED = "contradicted"
    IN_FLIGHT = "in_flight"
    IN_FLIGHT_ENDED = "in_flight_ended"
    NONE = "none"
    SETTLED = "settled"

    def __str__(self) -> str:
        return str(self.value)
