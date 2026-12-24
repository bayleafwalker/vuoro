from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="ReserveInput")


@_attrs_define
class ReserveInput:
    """
    Attributes:
        budget_id (str):
        repo_id (str):
        work_item_id (str):
        attempt_id (str):
        run_id (str):
        provider (str):
        route (str):
        amount (str):
        hold_seconds (int | Unset):
    """

    budget_id: str
    repo_id: str
    work_item_id: str
    attempt_id: str
    run_id: str
    provider: str
    route: str
    amount: str
    hold_seconds: int | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        budget_id = self.budget_id

        repo_id = self.repo_id

        work_item_id = self.work_item_id

        attempt_id = self.attempt_id

        run_id = self.run_id

        provider = self.provider

        route = self.route

        amount = self.amount

        hold_seconds = self.hold_seconds

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "budget_id": budget_id,
                "repo_id": repo_id,
                "work_item_id": work_item_id,
                "attempt_id": attempt_id,
                "run_id": run_id,
                "provider": provider,
                "route": route,
                "amount": amount,
            }
        )
        if hold_seconds is not UNSET:
            field_dict["hold_seconds"] = hold_seconds

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        budget_id = d.pop("budget_id")

        repo_id = d.pop("repo_id")

        work_item_id = d.pop("work_item_id")

        attempt_id = d.pop("attempt_id")

        run_id = d.pop("run_id")

        provider = d.pop("provider")

        route = d.pop("route")

        amount = d.pop("amount")

        hold_seconds = d.pop("hold_seconds", UNSET)

        reserve_input = cls(
            budget_id=budget_id,
            repo_id=repo_id,
            work_item_id=work_item_id,
            attempt_id=attempt_id,
            run_id=run_id,
            provider=provider,
            route=route,
            amount=amount,
            hold_seconds=hold_seconds,
        )

        reserve_input.additional_properties = d
        return reserve_input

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
