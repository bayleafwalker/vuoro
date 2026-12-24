from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.invocation_schema_version import InvocationSchemaVersion
from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.json_object import JsonObject


T = TypeVar("T", bound="Invocation")


@_attrs_define
class Invocation:
    """
    Attributes:
        schema_version (InvocationSchemaVersion):
        request_id (str):
        operation (str):
        arguments (JsonObject):
        catalog_revision (str):
        basis_revision (str | Unset):
        idempotency_key (str | Unset):
        repo_id (str | Unset):
    """

    schema_version: InvocationSchemaVersion
    request_id: str
    operation: str
    arguments: JsonObject
    catalog_revision: str
    basis_revision: str | Unset = UNSET
    idempotency_key: str | Unset = UNSET
    repo_id: str | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        schema_version = self.schema_version.value

        request_id = self.request_id

        operation = self.operation

        arguments = self.arguments.to_dict()

        catalog_revision = self.catalog_revision

        basis_revision = self.basis_revision

        idempotency_key = self.idempotency_key

        repo_id = self.repo_id

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "schema_version": schema_version,
                "request_id": request_id,
                "operation": operation,
                "arguments": arguments,
                "catalog_revision": catalog_revision,
            }
        )
        if basis_revision is not UNSET:
            field_dict["basis_revision"] = basis_revision
        if idempotency_key is not UNSET:
            field_dict["idempotency_key"] = idempotency_key
        if repo_id is not UNSET:
            field_dict["repo_id"] = repo_id

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        from ..models.json_object import JsonObject

        d = dict(src_dict)
        schema_version = InvocationSchemaVersion(d.pop("schema_version"))

        request_id = d.pop("request_id")

        operation = d.pop("operation")

        arguments = JsonObject.from_dict(d.pop("arguments"))

        catalog_revision = d.pop("catalog_revision")

        basis_revision = d.pop("basis_revision", UNSET)

        idempotency_key = d.pop("idempotency_key", UNSET)

        repo_id = d.pop("repo_id", UNSET)

        invocation = cls(
            schema_version=schema_version,
            request_id=request_id,
            operation=operation,
            arguments=arguments,
            catalog_revision=catalog_revision,
            basis_revision=basis_revision,
            idempotency_key=idempotency_key,
            repo_id=repo_id,
        )

        invocation.additional_properties = d
        return invocation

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
