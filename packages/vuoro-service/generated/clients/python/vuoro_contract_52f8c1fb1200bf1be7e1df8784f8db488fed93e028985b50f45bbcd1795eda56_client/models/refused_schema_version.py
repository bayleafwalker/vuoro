from enum import StrEnum


class RefusedSchemaVersion(StrEnum):
    STRICT_INVOCATION_RESULTV1 = "strict-invocation-result/v1"

    def __str__(self) -> str:
        return str(self.value)
