from enum import StrEnum


class OperationReceiptResultState(StrEnum):
    CONFIRMED = "confirmed"

    def __str__(self) -> str:
        return str(self.value)
