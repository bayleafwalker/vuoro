from enum import StrEnum


class CompatibilityState(StrEnum):
    COMPATIBLE = "compatible"
    DEGRADED = "degraded"
    INCOMPATIBLE = "incompatible"

    def __str__(self) -> str:
        return str(self.value)
