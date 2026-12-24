from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.domain_compatibility_state import DomainCompatibilityState

T = TypeVar("T", bound="DomainCompatibility")


@_attrs_define
class DomainCompatibility:
    """
    Attributes:
        api_version (str):
        schema_version (str):
        state (DomainCompatibilityState):
        reason (None | str):
    """

    api_version: str
    schema_version: str
    state: DomainCompatibilityState
    reason: None | str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        api_version = self.api_version

        schema_version = self.schema_version

        state = self.state.value

        reason: None | str
        reason = self.reason

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "api_version": api_version,
                "schema_version": schema_version,
                "state": state,
                "reason": reason,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        api_version = d.pop("api_version")

        schema_version = d.pop("schema_version")

        state = DomainCompatibilityState(d.pop("state"))

        def _parse_reason(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        reason = _parse_reason(d.pop("reason"))

        domain_compatibility = cls(
            api_version=api_version,
            schema_version=schema_version,
            state=state,
            reason=reason,
        )

        domain_compatibility.additional_properties = d
        return domain_compatibility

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
