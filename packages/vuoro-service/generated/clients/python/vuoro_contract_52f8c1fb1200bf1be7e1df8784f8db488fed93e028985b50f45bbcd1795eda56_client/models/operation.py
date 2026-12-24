from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.operation_execution_semantics import OperationExecutionSemantics
from ..models.operation_idempotency import OperationIdempotency

if TYPE_CHECKING:
    from ..models.json_object import JsonObject


T = TypeVar("T", bound="Operation")


@_attrs_define
class Operation:
    """
    Attributes:
        name (str):
        owning_domain (str):
        input_schema (JsonObject):
        result_schema (JsonObject):
        required_authority (None | str):
        execution_semantics (OperationExecutionSemantics):
        idempotency (OperationIdempotency):
        repo_scoped (bool):
        required_client_schema_features (list[str]):
    """

    name: str
    owning_domain: str
    input_schema: JsonObject
    result_schema: JsonObject
    required_authority: None | str
    execution_semantics: OperationExecutionSemantics
    idempotency: OperationIdempotency
    repo_scoped: bool
    required_client_schema_features: list[str]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        name = self.name

        owning_domain = self.owning_domain

        input_schema = self.input_schema.to_dict()

        result_schema = self.result_schema.to_dict()

        required_authority: None | str
        required_authority = self.required_authority

        execution_semantics = self.execution_semantics.value

        idempotency = self.idempotency.value

        repo_scoped = self.repo_scoped

        required_client_schema_features = self.required_client_schema_features

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "name": name,
                "owning_domain": owning_domain,
                "input_schema": input_schema,
                "result_schema": result_schema,
                "required_authority": required_authority,
                "execution_semantics": execution_semantics,
                "idempotency": idempotency,
                "repo_scoped": repo_scoped,
                "required_client_schema_features": required_client_schema_features,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        from ..models.json_object import JsonObject

        d = dict(src_dict)
        name = d.pop("name")

        owning_domain = d.pop("owning_domain")

        input_schema = JsonObject.from_dict(d.pop("input_schema"))

        result_schema = JsonObject.from_dict(d.pop("result_schema"))

        def _parse_required_authority(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        required_authority = _parse_required_authority(d.pop("required_authority"))

        execution_semantics = OperationExecutionSemantics(d.pop("execution_semantics"))

        idempotency = OperationIdempotency(d.pop("idempotency"))

        repo_scoped = d.pop("repo_scoped")

        required_client_schema_features = cast(
            list[str], d.pop("required_client_schema_features")
        )

        operation = cls(
            name=name,
            owning_domain=owning_domain,
            input_schema=input_schema,
            result_schema=result_schema,
            required_authority=required_authority,
            execution_semantics=execution_semantics,
            idempotency=idempotency,
            repo_scoped=repo_scoped,
            required_client_schema_features=required_client_schema_features,
        )

        operation.additional_properties = d
        return operation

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
