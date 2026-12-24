from enum import StrEnum


class DomainCompatibilityState(StrEnum):
    COMPATIBLE = "compatible"
    INCOMPATIBLE = "incompatible"
    UNAVAILABLE = "unavailable"

    def __str__(self) -> str:
        return str(self.value)
