// Budget SDK Ruff configuration sha256: 284503cd777290507a2fb18b6437f35bc43c2cfb5005293de27edbf29e1740b8
// Budget SDK native bindings: operation-ID lexicographic order v1
import "@typespec/http";
import "@typespec/json-schema";
import "@vuoro/contracts";
using TypeSpec.Http;
using TypeSpec.JsonSchema;
using Vuoro.Contracts;
using Vuoro.Contracts.Http;

@service(#{ title: "Commitment budget owner operations" })
@jsonSchema
namespace Budget {
  @pattern("^(?:0|[1-9][0-9]{0,17})(?:\\.[0-9]{1,12})?$(?![\\s\\S])")
  @maxLength(31)
  scalar Amount extends string;
  @pattern("^(?:0|[1-9][0-9]{0,79})(?:\\.[0-9]{1,12})?$(?![\\s\\S])")
  @maxLength(93)
  scalar Money extends string;
  @pattern("^-?(?:0|[1-9][0-9]{0,79})(?:\\.[0-9]{1,12})?$(?![\\s\\S])")
  @maxLength(94)
  scalar SignedMoney extends string;
  @pattern("^(?:att|attempt)_[0-9A-HJKMNP-TV-Z]{26}$(?![\\s\\S])") scalar AttemptId extends string;
  @pattern("^run_[0-9A-HJKMNP-TV-Z]{26}$(?![\\s\\S])") scalar RunId extends string;
  @pattern("^[A-Z]{3}$(?![\\s\\S])") scalar Currency extends string;
  @minLength(1) scalar NonemptyText extends string;
  @pattern("^(?:[1-9]|[1-9][0-9]{1,17}|[1-8][0-9]{18}|9[01][0-9]{17}|92[0-1][0-9]{16}|922[0-2][0-9]{15}|9223[0-2][0-9]{14}|92233[0-6][0-9]{13}|922337[0-1][0-9]{12}|92233720[0-2][0-9]{10}|922337203[0-5][0-9]{9}|9223372036[0-7][0-9]{8}|92233720368[0-4][0-9]{7}|922337203685[0-3][0-9]{6}|9223372036854[0-6][0-9]{5}|92233720368547[0-6][0-9]{4}|922337203685477[0-4][0-9]{3}|9223372036854775[0-7][0-9]{2}|922337203685477580[0-7])$(?![\\s\\S])")
  @maxLength(19)
  scalar PositiveInt64Decimal extends string;

  model ErrorResult { code: NonemptyText; message: NonemptyText; }
  model WriteResult { budget_id: NonemptyText; revision: NonnegativeInt64Decimal; replayed: boolean; }
  model ReserveResult { reservation_id: NonemptyText; expires_at: NonemptyText; available_after: Amount; replayed: boolean; }
  model PhaseResult { phase: NonemptyText; replayed: boolean; }
  model CostResult { budget_id: NonemptyText; report_ref: NonemptyText; revision: safeint; duplicate: boolean; replayed: boolean; }
  // Decimal strings preserve every positive PostgreSQL BIGINT across JS clients.
  model Scope { repo_id: NonemptyText; work_item_id: PositiveInt64Decimal; }
  model KnownTotals { ...Record<Money>; }
  model CreateInput { repo_id: NonemptyText; work_item_id: PositiveInt64Decimal; currency: Currency; limit: Amount; }
  model SetLimitInput { budget_id: NonemptyText; repo_id: NonemptyText; work_item_id: PositiveInt64Decimal; limit: Amount; expected_revision: PositiveInt64Decimal; }
  model ReserveInput { budget_id: NonemptyText; repo_id: NonemptyText; work_item_id: PositiveInt64Decimal; attempt_id: AttemptId; run_id: RunId; provider: NonemptyText; route: NonemptyText; amount: Amount; @minValue(1) @maxValue(86400) hold_seconds?: int32; }
  model ReservationInput { reservation_id: NonemptyText; repo_id: NonemptyText; work_item_id: PositiveInt64Decimal; attempt_id: AttemptId; run_id: RunId; }
  model FinishInput { reservation_id: NonemptyText; repo_id: NonemptyText; work_item_id: PositiveInt64Decimal; attempt_id: AttemptId; run_id: RunId; provider_end: "completed" | "failed" | "cancelled"; }
  model CostInput { budget_id: NonemptyText; repo_id: NonemptyText; work_item_id: PositiveInt64Decimal; attempt_id?: AttemptId | null; provider: NonemptyText; report_ref: NonemptyText; basis: NonemptyText; amount?: Amount | null; currency?: Currency | null; final: boolean; evidence_ref: NonemptyText; @minValue(1) revision: int32; reservation_id?: NonemptyText | null; }
  model StatusInput { budget_id: NonemptyText; repo_id: NonemptyText; work_item_id: PositiveInt64Decimal; }
  @pattern("^(?!vk1:)[A-Za-z0-9._:-]{8,128}$(?![\\s\\S])")
  @minLength(8) @maxLength(128) scalar DirectOperationKey extends string;
  model OperationReceiptInput { operation: "reserve" | "mark-dispatched"; operation_key: DirectOperationKey;
    budget_id: NonemptyText; repo_id: NonemptyText; work_item_id: PositiveInt64Decimal;
    attempt_id: AttemptId; run_id: RunId; reservation_id?: NonemptyText; }
  model OperationReceiptResult { state: "confirmed"; operation: "reserve" | "mark-dispatched"; reservation_id: NonemptyText;
    current_phase: "held" | "dispatched" | "finished" | "released" | "expired"; cancel_requested: boolean; }

  model Commitment { repo_id: NonemptyText; work_item_id: PositiveInt64Decimal; }
  model BilledCost {
    known_totals: KnownTotals;
    @minValue(0) known_reservations: safeint; @minValue(0) unknown_reservations: safeint; @minValue(0) not_incurred_reservations: safeint;
    @minValue(0) unknown_unreserved_reports: safeint; @minValue(0) unsettled_unreserved_reports: safeint;
  }
  model ResidualSummary { unbilled_holds: Money; beyond_reservations_known: Money; @minValue(0) beyond_reservations_unknown: safeint; @minValue(0) overdue_bills: safeint; }
  model AttemptSummary { attempt_id: AttemptId; committed: Money; known_cost: Money | null; currency: NonemptyText | null; }
  model Control { type: NonemptyText; scope: NonemptyText; label: NonemptyText; enforced_limit: Money | null; enforcement_delay_seconds: safeint | null; reporting_delay_seconds: safeint | null; }
  model BeyondReservation { status: "none" | "unknown" | "bounded"; amount: Money | null; reason: NonemptyText; }
  model ReservationResidual { unbilled_hold: Money; beyond_reservation: BeyondReservation; }
  model Cancellation { state: "none" | "before_dispatch" | "in_flight" | "in_flight_ended" | "after_completion" | "contradicted" | "settled"; work_in_flight: "possible" | "no"; hold_retained: boolean; explanation: string; }
  model ReservationSummary {
    reservation_id: NonemptyText; attempt_id: AttemptId; run_id: RunId | null; provider: NonemptyText; route: NonemptyText;
    phase: "held" | "dispatched" | "finished" | "released" | "expired";
    reserved: Money; committed: Money; billed: Money | null; estimated: Money | null;
    cost_state: "known" | "not-incurred" | "partial" | "estimated" | "unknown"; bill_overdue: boolean | null;
    control: Control; residual_exposure: ReservationResidual; cancellation: Cancellation; expires_at: string;
  }
  model StatusResult {
    budget_id: NonemptyText; commitment: Commitment; admission: NonemptyText; currency: Currency; limit: Amount;
    revision: NonnegativeInt64Decimal; available: SignedMoney; over_limit: Money; committed: Money;
    billed_cost: BilledCost; residual_exposure: ResidualSummary; attempts: AttemptSummary[]; reservations: ReservationSummary[];
  }

  @error model BadRequest is JsonResponse<400, ErrorResult>;
  @error model Forbidden is JsonResponse<403, ErrorResult>;
  @error model NotFound is JsonResponse<404, ErrorResult>;
  @error model Unprocessable is JsonResponse<422, ErrorResult>;
  @error model Conflict is JsonResponse<409, ErrorResult>;
  // 400 describes generic invocation decoding/validation; 403,404,409,422 are emitted by the budget owner adapter.
  @route("/budget/commitment/create") @post op create(@body input: CreateInput): JsonResponse<200, WriteResult> | BadRequest | Forbidden | NotFound | Conflict | Unprocessable;
  @route("/budget/commitment/set-limit") @post op setLimit(@body input: SetLimitInput): JsonResponse<200, WriteResult> | BadRequest | Forbidden | NotFound | Conflict | Unprocessable;
  @route("/budget/reservation/reserve") @post op reserve(@body input: ReserveInput): JsonResponse<200, ReserveResult> | BadRequest | Forbidden | NotFound | Conflict | Unprocessable;
  @route("/budget/reservation/mark-dispatched") @post op markDispatched(@body input: ReservationInput): JsonResponse<200, PhaseResult> | BadRequest | Forbidden | NotFound | Conflict | Unprocessable;
  @route("/budget/reservation/mark-finished") @post op markFinished(@body input: FinishInput): JsonResponse<200, PhaseResult> | BadRequest | Forbidden | NotFound | Conflict | Unprocessable;
  @route("/budget/reservation/cancel") @post op cancel(@body input: ReservationInput): JsonResponse<200, PhaseResult> | BadRequest | Forbidden | NotFound | Conflict | Unprocessable;
  @route("/budget/cost/record-cost") @post op recordCost(@body input: CostInput): JsonResponse<200, CostResult> | BadRequest | Forbidden | NotFound | Conflict | Unprocessable;
  @route("/budget/commitment/status") @post op status(@body input: StatusInput): JsonResponse<200, StatusResult> | BadRequest | Forbidden | NotFound | Conflict | Unprocessable;
  @route("/budget/reservation/operation-receipt") @post op operationReceipt(@body input: OperationReceiptInput): JsonResponse<200, OperationReceiptResult> | BadRequest | Forbidden | NotFound | Conflict | Unprocessable;
}
