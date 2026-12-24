from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.finish_input_provider_end import FinishInputProviderEnd

T = TypeVar("T", bound="FinishInput")


@_attrs_define
class FinishInput:
    """
    Attributes:
        reservation_id (str):
        repo_id (str):
        work_item_id (str):
        attempt_id (str):
        run_id (str):
        provider_end (FinishInputProviderEnd):
    """

    reservation_id: str
    repo_id: str
    work_item_id: str
    attempt_id: str
    run_id: str
    provider_end: FinishInputProviderEnd
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        reservation_id = self.reservation_id

        repo_id = self.repo_id

        work_item_id = self.work_item_id

        attempt_id = self.attempt_id

        run_id = self.run_id

        provider_end = self.provider_end.value

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "reservation_id": reservation_id,
                "repo_id": repo_id,
                "work_item_id": work_item_id,
                "attempt_id": attempt_id,
                "run_id": run_id,
                "provider_end": provider_end,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        d = dict(src_dict)
        reservation_id = d.pop("reservation_id")

        repo_id = d.pop("repo_id")

        work_item_id = d.pop("work_item_id")

        attempt_id = d.pop("attempt_id")

        run_id = d.pop("run_id")

        provider_end = FinishInputProviderEnd(d.pop("provider_end"))

        finish_input = cls(
            reservation_id=reservation_id,
            repo_id=repo_id,
            work_item_id=work_item_id,
            attempt_id=attempt_id,
            run_id=run_id,
            provider_end=provider_end,
        )

        finish_input.additional_properties = d
        return finish_input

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
