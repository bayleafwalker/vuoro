from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.attempt_summary import AttemptSummary
    from ..models.billed_cost import BilledCost
    from ..models.commitment import Commitment
    from ..models.reservation_summary import ReservationSummary
    from ..models.residual_summary import ResidualSummary


T = TypeVar("T", bound="StatusResult")


@_attrs_define
class StatusResult:
    """
    Attributes:
        budget_id (str):
        commitment (Commitment):
        admission (str):
        currency (str):
        limit (str):
        revision (str):
        available (str):
        over_limit (str):
        committed (str):
        billed_cost (BilledCost):
        residual_exposure (ResidualSummary):
        attempts (list[AttemptSummary]):
        reservations (list[ReservationSummary]):
    """

    budget_id: str
    commitment: Commitment
    admission: str
    currency: str
    limit: str
    revision: str
    available: str
    over_limit: str
    committed: str
    billed_cost: BilledCost
    residual_exposure: ResidualSummary
    attempts: list[AttemptSummary]
    reservations: list[ReservationSummary]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        budget_id = self.budget_id

        commitment = self.commitment.to_dict()

        admission = self.admission

        currency = self.currency

        limit = self.limit

        revision = self.revision

        available = self.available

        over_limit = self.over_limit

        committed = self.committed

        billed_cost = self.billed_cost.to_dict()

        residual_exposure = self.residual_exposure.to_dict()

        attempts = []
        for attempts_item_data in self.attempts:
            attempts_item = attempts_item_data.to_dict()
            attempts.append(attempts_item)

        reservations = []
        for reservations_item_data in self.reservations:
            reservations_item = reservations_item_data.to_dict()
            reservations.append(reservations_item)

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "budget_id": budget_id,
                "commitment": commitment,
                "admission": admission,
                "currency": currency,
                "limit": limit,
                "revision": revision,
                "available": available,
                "over_limit": over_limit,
                "committed": committed,
                "billed_cost": billed_cost,
                "residual_exposure": residual_exposure,
                "attempts": attempts,
                "reservations": reservations,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        from ..models.attempt_summary import AttemptSummary
        from ..models.billed_cost import BilledCost
        from ..models.commitment import Commitment
        from ..models.reservation_summary import ReservationSummary
        from ..models.residual_summary import ResidualSummary

        d = dict(src_dict)
        budget_id = d.pop("budget_id")

        commitment = Commitment.from_dict(d.pop("commitment"))

        admission = d.pop("admission")

        currency = d.pop("currency")

        limit = d.pop("limit")

        revision = d.pop("revision")

        available = d.pop("available")

        over_limit = d.pop("over_limit")

        committed = d.pop("committed")

        billed_cost = BilledCost.from_dict(d.pop("billed_cost"))

        residual_exposure = ResidualSummary.from_dict(d.pop("residual_exposure"))

        attempts = []
        _attempts = d.pop("attempts")
        for attempts_item_data in _attempts:
            attempts_item = AttemptSummary.from_dict(attempts_item_data)

            attempts.append(attempts_item)

        reservations = []
        _reservations = d.pop("reservations")
        for reservations_item_data in _reservations:
            reservations_item = ReservationSummary.from_dict(reservations_item_data)

            reservations.append(reservations_item)

        status_result = cls(
            budget_id=budget_id,
            commitment=commitment,
            admission=admission,
            currency=currency,
            limit=limit,
            revision=revision,
            available=available,
            over_limit=over_limit,
            committed=committed,
            billed_cost=billed_cost,
            residual_exposure=residual_exposure,
            attempts=attempts,
            reservations=reservations,
        )

        status_result.additional_properties = d
        return status_result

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
