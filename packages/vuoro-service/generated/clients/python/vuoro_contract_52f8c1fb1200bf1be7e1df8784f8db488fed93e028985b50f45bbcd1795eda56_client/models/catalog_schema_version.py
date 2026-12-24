from enum import StrEnum


class CatalogSchemaVersion(StrEnum):
    STRICT_CATALOGV1 = "strict-catalog/v1"

    def __str__(self) -> str:
        return str(self.value)
