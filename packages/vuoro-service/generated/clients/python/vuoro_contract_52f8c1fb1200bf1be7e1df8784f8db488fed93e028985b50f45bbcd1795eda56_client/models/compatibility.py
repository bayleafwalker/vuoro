from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.compatibility_state import CompatibilityState

if TYPE_CHECKING:
    from ..models.domains import Domains


T = TypeVar("T", bound="Compatibility")


@_attrs_define
class Compatibility:
    """
    Attributes:
        state (CompatibilityState):
        domains (Domains):
    """

    state: CompatibilityState
    domains: Domains
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        state = self.state.value

        domains = self.domains.to_dict()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "state": state,
                "domains": domains,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        from ..models.domains import Domains

        d = dict(src_dict)
        state = CompatibilityState(d.pop("state"))

        domains = Domains.from_dict(d.pop("domains"))

        compatibility = cls(
            state=state,
            domains=domains,
        )

        compatibility.additional_properties = d
        return compatibility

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
