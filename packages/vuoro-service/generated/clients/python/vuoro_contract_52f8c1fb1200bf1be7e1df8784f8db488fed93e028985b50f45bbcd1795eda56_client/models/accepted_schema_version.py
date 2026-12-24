from enum import StrEnum


class AcceptedSchemaVersion(StrEnum):
    STRICT_INVOCATION_RESULTV1 = "strict-invocation-result/v1"

    def __str__(self) -> str:
        return str(self.value)
