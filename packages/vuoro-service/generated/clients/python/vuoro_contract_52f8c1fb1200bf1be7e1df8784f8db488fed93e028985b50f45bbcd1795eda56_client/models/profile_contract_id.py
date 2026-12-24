from enum import StrEnum


class ProfileContractId(StrEnum):
    VUORO_SERVICESTRICT_TRANSPORTV1 = "vuoro-service/strict-transport/v1"

    def __str__(self) -> str:
        return str(self.value)
