from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="ReserveResult")


@_attrs_define
class ReserveResult:
    """
    Attributes:
        reservation_id (str):
        expires_at (str):
        available_after (str):
        replayed (bool):
    """

    reservation_id: str
    expires_at: str
    available_after: str
    replayed: bool
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        reservation_id = self.reservation_id

        expires_at = self.expires_at

        available_after = self.available_after

        replayed = self.replayed

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "reservation_id": reservation_id,
                "expires_at": expires_at,
                "available_after": available_after,
                "replayed": replayed,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        reservation_id = d.pop("reservation_id")

        expires_at = d.pop("expires_at")

        available_after = d.pop("available_after")

        replayed = d.pop("replayed")

        reserve_result = cls(
            reservation_id=reservation_id,
            expires_at=expires_at,
            available_after=available_after,
            replayed=replayed,
        )

        reserve_result.additional_properties = d
        return reserve_result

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
