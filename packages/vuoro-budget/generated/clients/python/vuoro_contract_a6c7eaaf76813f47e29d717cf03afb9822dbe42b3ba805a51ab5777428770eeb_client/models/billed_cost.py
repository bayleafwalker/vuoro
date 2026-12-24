from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.known_totals import KnownTotals


T = TypeVar("T", bound="BilledCost")


@_attrs_define
class BilledCost:
    """
    Attributes:
        known_totals (KnownTotals):
        known_reservations (int):
        unknown_reservations (int):
        not_incurred_reservations (int):
        unknown_unreserved_reports (int):
        unsettled_unreserved_reports (int):
    """

    known_totals: KnownTotals
    known_reservations: int
    unknown_reservations: int
    not_incurred_reservations: int
    unknown_unreserved_reports: int
    unsettled_unreserved_reports: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        known_totals = self.known_totals.to_dict()

        known_reservations = self.known_reservations

        unknown_reservations = self.unknown_reservations

        not_incurred_reservations = self.not_incurred_reservations

        unknown_unreserved_reports = self.unknown_unreserved_reports

        unsettled_unreserved_reports = self.unsettled_unreserved_reports

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "known_totals": known_totals,
                "known_reservations": known_reservations,
                "unknown_reservations": unknown_reservations,
                "not_incurred_reservations": not_incurred_reservations,
                "unknown_unreserved_reports": unknown_unreserved_reports,
                "unsettled_unreserved_reports": unsettled_unreserved_reports,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        from ..models.known_totals import KnownTotals

        d = dict(src_dict)
        known_totals = KnownTotals.from_dict(d.pop("known_totals"))

        known_reservations = d.pop("known_reservations")

        unknown_reservations = d.pop("unknown_reservations")

        not_incurred_reservations = d.pop("not_incurred_reservations")

        unknown_unreserved_reports = d.pop("unknown_unreserved_reports")

        unsettled_unreserved_reports = d.pop("unsettled_unreserved_reports")

        billed_cost = cls(
            known_totals=known_totals,
            known_reservations=known_reservations,
            unknown_reservations=unknown_reservations,
            not_incurred_reservations=not_incurred_reservations,
            unknown_unreserved_reports=unknown_unreserved_reports,
            unsettled_unreserved_reports=unsettled_unreserved_reports,
        )

        billed_cost.additional_properties = d
        return billed_cost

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
