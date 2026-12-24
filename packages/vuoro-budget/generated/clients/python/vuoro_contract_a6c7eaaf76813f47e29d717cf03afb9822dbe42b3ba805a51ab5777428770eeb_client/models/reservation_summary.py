from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.reservation_summary_cost_state import ReservationSummaryCostState
from ..models.reservation_summary_phase import ReservationSummaryPhase

if TYPE_CHECKING:
    from ..models.cancellation import Cancellation
    from ..models.control import Control
    from ..models.reservation_residual import ReservationResidual


T = TypeVar("T", bound="ReservationSummary")


@_attrs_define
class ReservationSummary:
    """
    Attributes:
        reservation_id (str):
        attempt_id (str):
        run_id (str):
        provider (str):
        route (str):
        phase (ReservationSummaryPhase):
        reserved (str):
        committed (str):
        billed (str):
        estimated (str):
        cost_state (ReservationSummaryCostState):
        bill_overdue (bool | None):
        control (Control):
        residual_exposure (ReservationResidual):
        cancellation (Cancellation):
        expires_at (str):
    """

    reservation_id: str
    attempt_id: str
    run_id: str
    provider: str
    route: str
    phase: ReservationSummaryPhase
    reserved: str
    committed: str
    billed: str
    estimated: str
    cost_state: ReservationSummaryCostState
    bill_overdue: bool | None
    control: Control
    residual_exposure: ReservationResidual
    cancellation: Cancellation
    expires_at: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        reservation_id = self.reservation_id

        attempt_id = self.attempt_id

        run_id = self.run_id

        provider = self.provider

        route = self.route

        phase = self.phase.value

        reserved = self.reserved

        committed = self.committed

        billed = self.billed

        estimated = self.estimated

        cost_state = self.cost_state.value

        bill_overdue: bool | None
        bill_overdue = self.bill_overdue

        control = self.control.to_dict()

        residual_exposure = self.residual_exposure.to_dict()

        cancellation = self.cancellation.to_dict()

        expires_at = self.expires_at

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "reservation_id": reservation_id,
                "attempt_id": attempt_id,
                "run_id": run_id,
                "provider": provider,
                "route": route,
                "phase": phase,
                "reserved": reserved,
                "committed": committed,
                "billed": billed,
                "estimated": estimated,
                "cost_state": cost_state,
                "bill_overdue": bill_overdue,
                "control": control,
                "residual_exposure": residual_exposure,
                "cancellation": cancellation,
                "expires_at": expires_at,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls, src_dict: Mapping[str, Any]) -> Self:
        from ..models.cancellation import Cancellation
        from ..models.control import Control
        from ..models.reservation_residual import ReservationResidual

        d = dict(src_dict)
        reservation_id = d.pop("reservation_id")

        attempt_id = d.pop("attempt_id")

        run_id = d.pop("run_id")

        provider = d.pop("provider")

        route = d.pop("route")

        phase = ReservationSummaryPhase(d.pop("phase"))

        reserved = d.pop("reserved")

        committed = d.pop("committed")

        billed = d.pop("billed")

        estimated = d.pop("estimated")

        cost_state = ReservationSummaryCostState(d.pop("cost_state"))

        def _parse_bill_overdue(data: object) -> bool | None:
            if data is None:
                return data
            return cast(bool | None, data)

        bill_overdue = _parse_bill_overdue(d.pop("bill_overdue"))

        control = Control.from_dict(d.pop("control"))

        residual_exposure = ReservationResidual.from_dict(d.pop("residual_exposure"))

        cancellation = Cancellation.from_dict(d.pop("cancellation"))

        expires_at = d.pop("expires_at")

        reservation_summary = cls(
            reservation_id=reservation_id,
            attempt_id=attempt_id,
            run_id=run_id,
            provider=provider,
            route=route,
            phase=phase,
            reserved=reserved,
            committed=committed,
            billed=billed,
            estimated=estimated,
            cost_state=cost_state,
            bill_overdue=bill_overdue,
            control=control,
            residual_exposure=residual_exposure,
            cancellation=cancellation,
            expires_at=expires_at,
        )

        reservation_summary.additional_properties = d
        return reservation_summary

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
