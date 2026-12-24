from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.refused_schema_version import RefusedSchemaVersion
from ..models.refused_status import RefusedStatus

if TYPE_CHECKING:
    from ..models.failure import Failure


T = TypeVar("T", bound="Refused")


@_attrs_define
class Refused:
    """
    Attributes:
        schema_version (RefusedSchemaVersion):
        request_id (str):
        operation (str):
        catalog_revision (str):
        status (RefusedStatus):
        error (Failure):
    """

    schema_version: RefusedSchemaVersion
    request_id: str
    operation: str
    catalog_revision: str
    status: RefusedStatus
    error: Failure
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        schema_version = self.schema_version.value

        request_id = self.request_id

        operation = self.operation

        catalog_revision = self.catalog_revision

        status = self.status.value

        error = self.error.to_dict()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "schema_version": schema_version,
                "request_id": request_id,
                "operation": operation,
                "catalog_revision": catalog_revision,
                "status": status,
                "error": error,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        from ..models.failure import Failure

        d = dict(src_dict)
        schema_version = RefusedSchemaVersion(d.pop("schema_version"))

        request_id = d.pop("request_id")

        operation = d.pop("operation")

        catalog_revision = d.pop("catalog_revision")

        status = RefusedStatus(d.pop("status"))

        error = Failure.from_dict(d.pop("error"))

        refused = cls(
            schema_version=schema_version,
            request_id=request_id,
            operation=operation,
            catalog_revision=catalog_revision,
            status=status,
            error=error,
        )

        refused.additional_properties = d
        return refused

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
