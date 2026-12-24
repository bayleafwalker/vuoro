from enum import StrEnum


class ProfileName(StrEnum):
    STRICT_TRANSPORTV1 = "strict-transport/v1"

    def __str__(self) -> str:
        return str(self.value)
