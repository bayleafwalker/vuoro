from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.catalog_schema_version import CatalogSchemaVersion

if TYPE_CHECKING:
    from ..models.json_object import JsonObject
    from ..models.operation import Operation
    from ..models.profile import Profile


T = TypeVar("T", bound="Catalog")


@_attrs_define
class Catalog:
    """
    Attributes:
        schema_version (CatalogSchemaVersion):
        revision (str):
        profile (Profile):
        operations (list[Operation]):
        resource_kinds (list[JsonObject]):
        observation_transports (list[JsonObject]):
    """

    schema_version: CatalogSchemaVersion
    revision: str
    profile: Profile
    operations: list[Operation]
    resource_kinds: list[JsonObject]
    observation_transports: list[JsonObject]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        schema_version = self.schema_version.value

        revision = self.revision

        profile = self.profile.to_dict()

        operations = []
        for operations_item_data in self.operations:
            operations_item = operations_item_data.to_dict()
            operations.append(operations_item)

        resource_kinds = []
        for resource_kinds_item_data in self.resource_kinds:
            resource_kinds_item = resource_kinds_item_data.to_dict()
            resource_kinds.append(resource_kinds_item)

        observation_transports = []
        for observation_transports_item_data in self.observation_transports:
            observation_transports_item = observation_transports_item_data.to_dict()
            observation_transports.append(observation_transports_item)

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "schema_version": schema_version,
                "revision": revision,
                "profile": profile,
                "operations": operations,
                "resource_kinds": resource_kinds,
                "observation_transports": observation_transports,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        from ..models.json_object import JsonObject
        from ..models.operation import Operation
        from ..models.profile import Profile

        d = dict(src_dict)
        schema_version = CatalogSchemaVersion(d.pop("schema_version"))

        revision = d.pop("revision")

        profile = Profile.from_dict(d.pop("profile"))

        operations = []
        _operations = d.pop("operations")
        for operations_item_data in _operations:
            operations_item = Operation.from_dict(operations_item_data)

            operations.append(operations_item)

        resource_kinds = []
        _resource_kinds = d.pop("resource_kinds")
        for resource_kinds_item_data in _resource_kinds:
            resource_kinds_item = JsonObject.from_dict(resource_kinds_item_data)

            resource_kinds.append(resource_kinds_item)

        observation_transports = []
        _observation_transports = d.pop("observation_transports")
        for observation_transports_item_data in _observation_transports:
            observation_transports_item = JsonObject.from_dict(
                observation_transports_item_data
            )

            observation_transports.append(observation_transports_item)

        catalog = cls(
            schema_version=schema_version,
            revision=revision,
            profile=profile,
            operations=operations,
            resource_kinds=resource_kinds,
            observation_transports=observation_transports,
        )

        catalog.additional_properties = d
        return catalog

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
