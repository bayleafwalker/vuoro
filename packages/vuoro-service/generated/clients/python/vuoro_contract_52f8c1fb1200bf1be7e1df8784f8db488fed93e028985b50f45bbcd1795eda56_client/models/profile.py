from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.profile_contract_id import ProfileContractId
from ..models.profile_invocation_schema import ProfileInvocationSchema
from ..models.profile_name import ProfileName
from ..models.profile_result_schema import ProfileResultSchema

T = TypeVar("T", bound="Profile")


@_attrs_define
class Profile:
    """
    Attributes:
        name (ProfileName):
        contract_id (ProfileContractId):
        contract_version (str):
        client_protocol (int):
        invocation_schema (ProfileInvocationSchema):
        result_schema (ProfileResultSchema):
    """

    name: ProfileName
    contract_id: ProfileContractId
    contract_version: str
    client_protocol: int
    invocation_schema: ProfileInvocationSchema
    result_schema: ProfileResultSchema
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        name = self.name.value

        contract_id = self.contract_id.value

        contract_version = self.contract_version

        client_protocol = self.client_protocol

        invocation_schema = self.invocation_schema.value

        result_schema = self.result_schema.value

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "name": name,
                "contract_id": contract_id,
                "contract_version": contract_version,
                "client_protocol": client_protocol,
                "invocation_schema": invocation_schema,
                "result_schema": result_schema,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        name = ProfileName(d.pop("name"))

        contract_id = ProfileContractId(d.pop("contract_id"))

        contract_version = d.pop("contract_version")

        client_protocol = d.pop("client_protocol")

        invocation_schema = ProfileInvocationSchema(d.pop("invocation_schema"))

        result_schema = ProfileResultSchema(d.pop("result_schema"))

        profile = cls(
            name=name,
            contract_id=contract_id,
            contract_version=contract_version,
            client_protocol=client_protocol,
            invocation_schema=invocation_schema,
            result_schema=result_schema,
        )

        profile.additional_properties = d
        return profile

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
