from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="SetLimitInput")


@_attrs_define
class SetLimitInput:
    """
    Attributes:
        budget_id (str):
        repo_id (str):
        work_item_id (str):
        limit (str):
        expected_revision (str):
    """

    budget_id: str
    repo_id: str
    work_item_id: str
    limit: str
    expected_revision: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        budget_id = self.budget_id

        repo_id = self.repo_id

        work_item_id = self.work_item_id

        limit = self.limit

        expected_revision = self.expected_revision

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "budget_id": budget_id,
                "repo_id": repo_id,
                "work_item_id": work_item_id,
                "limit": limit,
                "expected_revision": expected_revision,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        budget_id = d.pop("budget_id")

        repo_id = d.pop("repo_id")

        work_item_id = d.pop("work_item_id")

        limit = d.pop("limit")

        expected_revision = d.pop("expected_revision")

        set_limit_input = cls(
            budget_id=budget_id,
            repo_id=repo_id,
            work_item_id=work_item_id,
            limit=limit,
            expected_revision=expected_revision,
        )

        set_limit_input.additional_properties = d
        return set_limit_input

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
