from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.operation_receipt_input_operation import OperationReceiptInputOperation
from ..types import UNSET, Unset

T = TypeVar("T", bound="OperationReceiptInput")


@_attrs_define
class OperationReceiptInput:
    """
    Attributes:
        operation (OperationReceiptInputOperation):
        operation_key (str):
        budget_id (str):
        repo_id (str):
        work_item_id (str):
        attempt_id (str):
        run_id (str):
        reservation_id (str | Unset):
    """

    operation: OperationReceiptInputOperation
    operation_key: str
    budget_id: str
    repo_id: str
    work_item_id: str
    attempt_id: str
    run_id: str
    reservation_id: str | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        operation = self.operation.value

        operation_key = self.operation_key

        budget_id = self.budget_id

        repo_id = self.repo_id

        work_item_id = self.work_item_id

        attempt_id = self.attempt_id

        run_id = self.run_id

        reservation_id = self.reservation_id

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "operation": operation,
                "operation_key": operation_key,
                "budget_id": budget_id,
                "repo_id": repo_id,
                "work_item_id": work_item_id,
                "attempt_id": attempt_id,
                "run_id": run_id,
            }
        )
        if reservation_id is not UNSET:
            field_dict["reservation_id"] = reservation_id

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        operation = OperationReceiptInputOperation(d.pop("operation"))

        operation_key = d.pop("operation_key")

        budget_id = d.pop("budget_id")

        repo_id = d.pop("repo_id")

        work_item_id = d.pop("work_item_id")

        attempt_id = d.pop("attempt_id")

        run_id = d.pop("run_id")

        reservation_id = d.pop("reservation_id", UNSET)

        operation_receipt_input = cls(
            operation=operation,
            operation_key=operation_key,
            budget_id=budget_id,
            repo_id=repo_id,
            work_item_id=work_item_id,
            attempt_id=attempt_id,
            run_id=run_id,
            reservation_id=reservation_id,
        )

        operation_receipt_input.additional_properties = d
        return operation_receipt_input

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
