from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.beyond_reservation_status import BeyondReservationStatus

T = TypeVar("T", bound="BeyondReservation")


@_attrs_define
class BeyondReservation:
    """
    Attributes:
        status (BeyondReservationStatus):
        amount (str):
        reason (str):
    """

    status: BeyondReservationStatus
    amount: str
    reason: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        status = self.status.value

        amount = self.amount

        reason = self.reason

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "status": status,
                "amount": amount,
                "reason": reason,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        status = BeyondReservationStatus(d.pop("status"))

        amount = d.pop("amount")

        reason = d.pop("reason")

        beyond_reservation = cls(
            status=status,
            amount=amount,
            reason=reason,
        )

        beyond_reservation.additional_properties = d
        return beyond_reservation

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
