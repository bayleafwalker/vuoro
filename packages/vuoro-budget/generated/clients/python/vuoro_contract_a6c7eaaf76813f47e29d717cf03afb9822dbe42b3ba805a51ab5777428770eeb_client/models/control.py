from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="Control")


@_attrs_define
class Control:
    """
    Attributes:
        type_ (str):
        scope (str):
        label (str):
        enforced_limit (str):
        enforcement_delay_seconds (int | None):
        reporting_delay_seconds (int | None):
    """

    type_: str
    scope: str
    label: str
    enforced_limit: str
    enforcement_delay_seconds: int | None
    reporting_delay_seconds: int | None
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        type_ = self.type_

        scope = self.scope

        label = self.label

        enforced_limit = self.enforced_limit

        enforcement_delay_seconds: int | None
        enforcement_delay_seconds = self.enforcement_delay_seconds

        reporting_delay_seconds: int | None
        reporting_delay_seconds = self.reporting_delay_seconds

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "type": type_,
                "scope": scope,
                "label": label,
                "enforced_limit": enforced_limit,
                "enforcement_delay_seconds": enforcement_delay_seconds,
                "reporting_delay_seconds": reporting_delay_seconds,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        type_ = d.pop("type")

        scope = d.pop("scope")

        label = d.pop("label")

        enforced_limit = d.pop("enforced_limit")

        def _parse_enforcement_delay_seconds(data: object) -> int | None:
            if data is None:
                return data
            return cast(int | None, data)

        enforcement_delay_seconds = _parse_enforcement_delay_seconds(
            d.pop("enforcement_delay_seconds")
        )

        def _parse_reporting_delay_seconds(data: object) -> int | None:
            if data is None:
                return data
            return cast(int | None, data)

        reporting_delay_seconds = _parse_reporting_delay_seconds(
            d.pop("reporting_delay_seconds")
        )

        control = cls(
            type_=type_,
            scope=scope,
            label=label,
            enforced_limit=enforced_limit,
            enforcement_delay_seconds=enforcement_delay_seconds,
            reporting_delay_seconds=reporting_delay_seconds,
        )

        control.additional_properties = d
        return control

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
