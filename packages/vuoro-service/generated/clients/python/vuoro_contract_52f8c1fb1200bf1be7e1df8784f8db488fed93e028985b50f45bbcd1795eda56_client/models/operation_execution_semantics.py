from enum import StrEnum


class OperationExecutionSemantics(StrEnum):
    ADMIN = "admin"
    ENQUEUE = "enqueue"
    READ = "read"
    WRITE = "write"

    def __str__(self) -> str:
        return str(self.value)
