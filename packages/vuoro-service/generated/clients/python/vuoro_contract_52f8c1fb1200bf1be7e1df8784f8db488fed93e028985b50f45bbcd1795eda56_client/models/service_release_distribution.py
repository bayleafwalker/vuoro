from enum import StrEnum


class ServiceReleaseDistribution(StrEnum):
    VUORO_SERVICE = "vuoro-service"

    def __str__(self) -> str:
        return str(self.value)
