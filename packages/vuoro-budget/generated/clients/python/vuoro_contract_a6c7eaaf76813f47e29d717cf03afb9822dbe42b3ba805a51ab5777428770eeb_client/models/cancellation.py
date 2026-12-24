from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.cancellation_state import CancellationState
from ..models.cancellation_work_in_flight import CancellationWorkInFlight

T = TypeVar("T", bound="Cancellation")


@_attrs_define
class Cancellation:
    """
    Attributes:
        state (CancellationState):
        work_in_flight (CancellationWorkInFlight):
        hold_retained (bool):
        explanation (str):
    """

    state: CancellationState
    work_in_flight: CancellationWorkInFlight
    hold_retained: bool
    explanation: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        state = self.state.value

        work_in_flight = self.work_in_flight.value

        hold_retained = self.hold_retained

        explanation = self.explanation

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "state": state,
                "work_in_flight": work_in_flight,
                "hold_retained": hold_retained,
                "explanation": explanation,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        state = CancellationState(d.pop("state"))

        work_in_flight = CancellationWorkInFlight(d.pop("work_in_flight"))

        hold_retained = d.pop("hold_retained")

        explanation = d.pop("explanation")

        cancellation = cls(
            state=state,
            work_in_flight=work_in_flight,
            hold_retained=hold_retained,
            explanation=explanation,
        )

        cancellation.additional_properties = d
        return cancellation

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
