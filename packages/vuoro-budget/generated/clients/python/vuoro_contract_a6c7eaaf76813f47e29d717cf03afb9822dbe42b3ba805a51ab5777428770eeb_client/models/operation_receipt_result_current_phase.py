from enum import StrEnum


class OperationReceiptResultCurrentPhase(StrEnum):
    DISPATCHED = "dispatched"
    EXPIRED = "expired"
    FINISHED = "finished"
    HELD = "held"
    RELEASED = "released"

    def __str__(self) -> str:
        return str(self.value)
