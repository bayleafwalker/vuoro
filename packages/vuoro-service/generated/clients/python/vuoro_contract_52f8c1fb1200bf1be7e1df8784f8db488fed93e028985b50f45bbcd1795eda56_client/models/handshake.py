from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.handshake_schema_version import HandshakeSchemaVersion

if TYPE_CHECKING:
    from ..models.compatibility import Compatibility
    from ..models.environment import Environment
    from ..models.profile import Profile
    from ..models.service_release import ServiceRelease


T = TypeVar("T", bound="Handshake")


@_attrs_define
class Handshake:
    """
    Attributes:
        schema_version (HandshakeSchemaVersion):
        profile (Profile):
        environment (Environment):
        service_release (ServiceRelease):
        catalog_revision (str):
        compatibility (Compatibility):
    """

    schema_version: HandshakeSchemaVersion
    profile: Profile
    environment: Environment
    service_release: ServiceRelease
    catalog_revision: str
    compatibility: Compatibility
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        schema_version = self.schema_version.value

        profile = self.profile.to_dict()

        environment = self.environment.to_dict()

        service_release = self.service_release.to_dict()

        catalog_revision = self.catalog_revision

        compatibility = self.compatibility.to_dict()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "schema_version": schema_version,
                "profile": profile,
                "environment": environment,
                "service_release": service_release,
                "catalog_revision": catalog_revision,
                "compatibility": compatibility,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        from ..models.compatibility import Compatibility
        from ..models.environment import Environment
        from ..models.profile import Profile
        from ..models.service_release import ServiceRelease

        d = dict(src_dict)
        schema_version = HandshakeSchemaVersion(d.pop("schema_version"))

        profile = Profile.from_dict(d.pop("profile"))

        environment = Environment.from_dict(d.pop("environment"))

        service_release = ServiceRelease.from_dict(d.pop("service_release"))

        catalog_revision = d.pop("catalog_revision")

        compatibility = Compatibility.from_dict(d.pop("compatibility"))

        handshake = cls(
            schema_version=schema_version,
            profile=profile,
            environment=environment,
            service_release=service_release,
            catalog_revision=catalog_revision,
            compatibility=compatibility,
        )

        handshake.additional_properties = d
        return handshake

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
