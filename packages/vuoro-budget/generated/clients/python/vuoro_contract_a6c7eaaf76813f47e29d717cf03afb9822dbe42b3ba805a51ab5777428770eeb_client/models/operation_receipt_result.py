from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.operation_receipt_result_current_phase import (
    OperationReceiptResultCurrentPhase,
)
from ..models.operation_receipt_result_operation import OperationReceiptResultOperation
from ..models.operation_receipt_result_state import OperationReceiptResultState

T = TypeVar("T", bound="OperationReceiptResult")


@_attrs_define
class OperationReceiptResult:
    """
    Attributes:
        state (OperationReceiptResultState):
        operation (OperationReceiptResultOperation):
        reservation_id (str):
        current_phase (OperationReceiptResultCurrentPhase):
        cancel_requested (bool):
    """

    state: OperationReceiptResultState
    operation: OperationReceiptResultOperation
    reservation_id: str
    current_phase: OperationReceiptResultCurrentPhase
    cancel_requested: bool
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        state = self.state.value

        operation = self.operation.value

        reservation_id = self.reservation_id

        current_phase = self.current_phase.value

        cancel_requested = self.cancel_requested

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "state": state,
                "operation": operation,
                "reservation_id": reservation_id,
                "current_phase": current_phase,
                "cancel_requested": cancel_requested,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        state = OperationReceiptResultState(d.pop("state"))

        operation = OperationReceiptResultOperation(d.pop("operation"))

        reservation_id = d.pop("reservation_id")

        current_phase = OperationReceiptResultCurrentPhase(d.pop("current_phase"))

        cancel_requested = d.pop("cancel_requested")

        operation_receipt_result = cls(
            state=state,
            operation=operation,
            reservation_id=reservation_id,
            current_phase=current_phase,
            cancel_requested=cancel_requested,
        )

        operation_receipt_result.additional_properties = d
        return operation_receipt_result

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
