from enum import StrEnum


class EnvironmentEnvironmentClass(StrEnum):
    DEVELOPMENT = "development"
    LOCAL = "local"
    PRODUCTION = "production"
    RECOVERY = "recovery"

    def __str__(self) -> str:
        return str(self.value)
