from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="CostInput")


@_attrs_define
class CostInput:
    """
    Attributes:
        budget_id (str):
        repo_id (str):
        work_item_id (str):
        provider (str):
        report_ref (str):
        basis (str):
        final (bool):
        evidence_ref (str):
        revision (int):
        attempt_id (str | Unset):
        amount (str | Unset):
        currency (str | Unset):
        reservation_id (str | Unset):
    """

    budget_id: str
    repo_id: str
    work_item_id: str
    provider: str
    report_ref: str
    basis: str
    final: bool
    evidence_ref: str
    revision: int
    attempt_id: str | Unset = UNSET
    amount: str | Unset = UNSET
    currency: str | Unset = UNSET
    reservation_id: str | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        budget_id = self.budget_id

        repo_id = self.repo_id

        work_item_id = self.work_item_id

        provider = self.provider

        report_ref = self.report_ref

        basis = self.basis

        final = self.final

        evidence_ref = self.evidence_ref

        revision = self.revision

        attempt_id = self.attempt_id

        amount = self.amount

        currency = self.currency

        reservation_id = self.reservation_id

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "budget_id": budget_id,
                "repo_id": repo_id,
                "work_item_id": work_item_id,
                "provider": provider,
                "report_ref": report_ref,
                "basis": basis,
                "final": final,
                "evidence_ref": evidence_ref,
                "revision": revision,
            }
        )
        if attempt_id is not UNSET:
            field_dict["attempt_id"] = attempt_id
        if amount is not UNSET:
            field_dict["amount"] = amount
        if currency is not UNSET:
            field_dict["currency"] = currency
        if reservation_id is not UNSET:
            field_dict["reservation_id"] = reservation_id

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        budget_id = d.pop("budget_id")

        repo_id = d.pop("repo_id")

        work_item_id = d.pop("work_item_id")

        provider = d.pop("provider")

        report_ref = d.pop("report_ref")

        basis = d.pop("basis")

        final = d.pop("final")

        evidence_ref = d.pop("evidence_ref")

        revision = d.pop("revision")

        attempt_id = d.pop("attempt_id", UNSET)

        amount = d.pop("amount", UNSET)

        currency = d.pop("currency", UNSET)

        reservation_id = d.pop("reservation_id", UNSET)

        cost_input = cls(
            budget_id=budget_id,
            repo_id=repo_id,
            work_item_id=work_item_id,
            provider=provider,
            report_ref=report_ref,
            basis=basis,
            final=final,
            evidence_ref=evidence_ref,
            revision=revision,
            attempt_id=attempt_id,
            amount=amount,
            currency=currency,
            reservation_id=reservation_id,
        )

        cost_input.additional_properties = d
        return cost_input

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
