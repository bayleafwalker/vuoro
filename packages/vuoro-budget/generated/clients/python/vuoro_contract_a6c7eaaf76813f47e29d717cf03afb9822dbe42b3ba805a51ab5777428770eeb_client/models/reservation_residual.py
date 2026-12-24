from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.beyond_reservation import BeyondReservation


T = TypeVar("T", bound="ReservationResidual")


@_attrs_define
class ReservationResidual:
    """
    Attributes:
        unbilled_hold (str):
        beyond_reservation (BeyondReservation):
    """

    unbilled_hold: str
    beyond_reservation: BeyondReservation
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        unbilled_hold = self.unbilled_hold

        beyond_reservation = self.beyond_reservation.to_dict()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "unbilled_hold": unbilled_hold,
                "beyond_reservation": beyond_reservation,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        from ..models.beyond_reservation import BeyondReservation

        d = dict(src_dict)
        unbilled_hold = d.pop("unbilled_hold")

        beyond_reservation = BeyondReservation.from_dict(d.pop("beyond_reservation"))

        reservation_residual = cls(
            unbilled_hold=unbilled_hold,
            beyond_reservation=beyond_reservation,
        )

        reservation_residual.additional_properties = d
        return reservation_residual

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
