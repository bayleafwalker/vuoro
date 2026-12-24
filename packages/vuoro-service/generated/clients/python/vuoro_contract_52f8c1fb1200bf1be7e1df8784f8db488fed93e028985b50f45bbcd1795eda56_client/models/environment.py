from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.environment_environment_class import EnvironmentEnvironmentClass

T = TypeVar("T", bound="Environment")


@_attrs_define
class Environment:
    """
    Attributes:
        name (str):
        environment_class (EnvironmentEnvironmentClass):
        constraints (list[str]):
        runbook_refs (list[str]):
    """

    name: str
    environment_class: EnvironmentEnvironmentClass
    constraints: list[str]
    runbook_refs: list[str]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        name = self.name

        environment_class = self.environment_class.value

        constraints = self.constraints

        runbook_refs = self.runbook_refs

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "name": name,
                "environment_class": environment_class,
                "constraints": constraints,
                "runbook_refs": runbook_refs,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        name = d.pop("name")

        environment_class = EnvironmentEnvironmentClass(d.pop("environment_class"))

        constraints = cast(list[str], d.pop("constraints"))

        runbook_refs = cast(list[str], d.pop("runbook_refs"))

        environment = cls(
            name=name,
            environment_class=environment_class,
            constraints=constraints,
            runbook_refs=runbook_refs,
        )

        environment.additional_properties = d
        return environment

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
