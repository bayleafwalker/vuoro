// Edge-value qualification source only, not a product API. It holds one field for
// each wire distinction that ER-005 names; edge-vectors.json holds the verdicts.
import "@typespec/http";
import "@typespec/json-schema";
import "@vuoro/contracts";
using TypeSpec.Http;
using TypeSpec.JsonSchema;
using Vuoro.Contracts;
using Vuoro.Contracts.Http;
@service(#{ title: "Edge value probe" })
@jsonSchema
namespace Edge {
  // Exact decimal text: at most 18 integer and 9 fraction digits, no exponent.
  @pattern("^-?(0|[1-9][0-9]{0,17})(\\.[0-9]{1,9})?$(?![\\s\\S])")
  scalar DecimalText extends string;
  // UTC instant. The calendar (30 February) stays an owner rule.
  @pattern("^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\\.[0-9]{1,6})?Z$(?![\\s\\S])")
  scalar UtcInstant extends string;
  // Padded, canonical RFC 4648 base64: one text for each byte string.
  @pattern("^([A-Za-z0-9+/]{4})*([A-Za-z0-9+/][AQgw]==|[A-Za-z0-9+/]{2}[AEIMQUYcgkosw048]=)?$(?![\\s\\S])")
  @maxLength(1024)
  scalar Base64Bytes extends string;
  enum Priority { low, high }
  model TextTarget { kind: "text"; text: string; }
  model CountTarget { kind: "count"; count: int32; }
  union Target { text: TextTarget, count: CountTarget }
  model Labels is Record<string>;
  model EdgeInput {
    counter: NonnegativeInt64Decimal;
    delta?: SignedInt64Decimal;
    small: int32;
    amount: DecimalText;
    at: UtcInstant;
    payload: Base64Bytes;
    priority: Priority;
    target: Target;
    labels: Labels;
    note?: string | null;
    sequence?: safeint;
    ratio?: float64;
    // Absent means "the owner chooses"; the owner reports its choice.
    limit?: int32;
  }
  model Receipt {
    ...Record<unknown>;
    state: "recorded" | "queued";
    recorded: EdgeInput;
    effectiveLimit: int32;
  }
  model Refusal { code: "refused"; }
  @error model Refused is JsonResponse<409, Refusal>;
  @route("/edge") @post
  op put(@body input: EdgeInput): JsonResponse<200, Receipt> | Refused;
}
