import "@typespec/json-schema";
using TypeSpec.JsonSchema;
// What a caller may conclude from a failure. Owners keep their own codes;
// error-codes.json in vuoro-contracts maps the emitted ones to a category.
@jsonSchema
namespace Vuoro.Contracts.Errors;

enum ErrorCategory {
  validation,
  staleRevision: "stale-revision",
  denied,
  notFound: "not-found",
  conflict,
  unsupported,
  limit,
  /** No answer from the owner. Never evidence that something is absent. */
  unavailable,
  /** The effect may have been committed. */
  unknownEffect: "unknown-effect",
}

enum EffectCertainty {
  none,
  unknownValue: "unknown",
}

enum RetryGuidance {
  /** The same request will fail again. */
  doNotRetry: "do-not-retry",
  /** Read current state, then decide on a new request. */
  refreshFirst: "refresh-first",
  /** Nothing happened; the same request may be sent later. */
  retryLater: "retry-later",
  /** Send the identical request with the identical idempotency key, or read owner state. */
  resendSameKey: "resend-same-key",
  /** Read owner state. Sending again could repeat the effect. */
  reconcileFirst: "reconcile-first",
}

model ErrorClassification {
  code: string | null;
  http_status: int32 | null;
  category: ErrorCategory;
  effect: EffectCertainty;
  retry: RetryGuidance;
}

/** Codes by category, plus the exceptions the HTTP status does not reveal. */
model ErrorCodeTable {
  schema: "vuoro-error-codes/v1";
  sources: string[];
  categories: {
    validation: string[];
    `stale-revision`: string[];
    denied: string[];
    `not-found`: string[];
    conflict: string[];
    unsupported: string[];
    limit: string[];
    unavailable: string[];
  };
  /** Sent before any write, although the status is 5xx. */
  effect_none: string[];
  /** The write may have been committed, although the status is 4xx. */
  effect_unknown: string[];
  /** Limits that clear with time. Other limits need a smaller request. */
  retry_later: string[];
  /** Codes a client makes up when no owner envelope arrived. */
  no_owner_code: string[];
}
