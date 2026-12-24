from enum import StrEnum


class HandshakeSchemaVersion(StrEnum):
    STRICT_HANDSHAKEV1 = "strict-handshake/v1"

    def __str__(self) -> str:
        return str(self.value)
