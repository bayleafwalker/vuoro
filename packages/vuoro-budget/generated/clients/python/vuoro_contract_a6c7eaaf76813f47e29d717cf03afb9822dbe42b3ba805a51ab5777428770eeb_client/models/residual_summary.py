from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="ResidualSummary")


@_attrs_define
class ResidualSummary:
    """
    Attributes:
        unbilled_holds (str):
        beyond_reservations_known (str):
        beyond_reservations_unknown (int):
        overdue_bills (int):
    """

    unbilled_holds: str
    beyond_reservations_known: str
    beyond_reservations_unknown: int
    overdue_bills: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        unbilled_holds = self.unbilled_holds

        beyond_reservations_known = self.beyond_reservations_known

        beyond_reservations_unknown = self.beyond_reservations_unknown

        overdue_bills = self.overdue_bills

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "unbilled_holds": unbilled_holds,
                "beyond_reservations_known": beyond_reservations_known,
                "beyond_reservations_unknown": beyond_reservations_unknown,
                "overdue_bills": overdue_bills,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        unbilled_holds = d.pop("unbilled_holds")

        beyond_reservations_known = d.pop("beyond_reservations_known")

        beyond_reservations_unknown = d.pop("beyond_reservations_unknown")

        overdue_bills = d.pop("overdue_bills")

        residual_summary = cls(
            unbilled_holds=unbilled_holds,
            beyond_reservations_known=beyond_reservations_known,
            beyond_reservations_unknown=beyond_reservations_unknown,
            overdue_bills=overdue_bills,
        )

        residual_summary.additional_properties = d
        return residual_summary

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
