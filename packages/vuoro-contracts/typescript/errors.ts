// Same rules as vuoro_contracts.failures. Pass the parsed formats/error-codes.json.

export interface ErrorCodeTable {
  categories: Record<string, string[]>;
  effect_none: string[];
  effect_unknown: string[];
  retry_later: string[];
  no_owner_code: string[];
}

export interface ErrorClassification {
  code: string | null;
  http_status: number | null;
  category: string;
  effect: "none" | "unknown";
  retry: "do-not-retry" | "refresh-first" | "retry-later" | "resend-same-key" | "reconcile-first";
}

export interface CallFacts {
  /** From the catalog's execution_semantics. */
  readOnly: boolean;
  idempotencyKey?: boolean;
  /** false only when the request certainly never left the caller. */
  sent?: boolean;
}

function fromStatus(status: number | null): string {
  if (status === 501) return "unsupported";
  if (status === null || status >= 500 || status < 400) return "unavailable";
  const known: Record<number, string> = {
    401: "denied", 403: "denied", 404: "not-found", 408: "unavailable", 409: "conflict",
    410: "conflict", 412: "stale-revision", 413: "limit", 426: "unsupported", 429: "limit",
  };
  return known[status] ?? "validation";
}

export function classifyError(
  table: ErrorCodeTable, ownerCode: string | null, status: number | null, call: CallFacts,
): ErrorClassification {
  const code = ownerCode !== null && table.no_owner_code.includes(ownerCode) ? null : ownerCode;
  const known = code === null ? undefined
    : Object.entries(table.categories).find(([, codes]) => codes.includes(code))?.[0];
  let category = known ?? fromStatus(status);
  if (code === null && category === "not-found") category = "unavailable";

  let effect: ErrorClassification["effect"];
  if (call.readOnly || call.sent === false || (code !== null && table.effect_none.includes(code))) effect = "none";
  else if (status === 408 || (code !== null && table.effect_unknown.includes(code))) effect = "unknown";
  else if (code === null) effect = status !== null && [401, 403, 413, 426, 429].includes(status) ? "none" : "unknown";
  else effect = status !== null && status >= 400 && status < 500 ? "none" : "unknown";

  if (effect === "unknown") {
    return { code, http_status: status, category: "unknown-effect", effect,
             retry: call.idempotencyKey ? "resend-same-key" : "reconcile-first" };
  }
  let retry: ErrorClassification["retry"] = "do-not-retry";
  if (category === "stale-revision") retry = "refresh-first";
  else if (category === "unavailable") retry = "retry-later";
  else if (category === "limit" && ((code !== null && table.retry_later.includes(code)) || (!known && status === 429))) retry = "retry-later";
  return { code, http_status: status, category, effect, retry };
}
