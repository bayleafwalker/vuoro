from enum import StrEnum


class OperationReceiptResultOperation(StrEnum):
    MARK_DISPATCHED = "mark-dispatched"
    RESERVE = "reserve"

    def __str__(self) -> str:
        return str(self.value)
