from enum import StrEnum


class ProfileInvocationSchema(StrEnum):
    STRICT_INVOCATIONV1 = "strict-invocation/v1"

    def __str__(self) -> str:
        return str(self.value)
