import "@typespec/json-schema";
using TypeSpec.JsonSchema;
// JSON forms for values JSON numbers and strings cannot carry safely.
@jsonSchema
namespace Vuoro.Contracts.Values;

/** JSON integer every client can hold. TypeSpec's safeint alone emits no bounds. */
@minValue(-9007199254740991)
@maxValue(9007199254740991)
scalar SafeInteger extends safeint;

/** Exact decimal: no exponent, no leading zeros, no negative zero. Scale is significant. */
@maxLength(64)
@pattern("^(?!-0(?:[.]0+)?$)-?(?:0|[1-9][0-9]*)(?:[.][0-9]+)?(?![\\s\\S])")
scalar Decimal extends string;

/** RFC 3339 instant in UTC. An offset other than Z is refused, not converted. */
@maxLength(40)
@pattern("^[0-9]{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:[.][0-9]{1,9})?Z(?![\\s\\S])")
scalar UtcTimestamp extends string;

/** Padded standard-alphabet base64 (RFC 4648 section 4). Unused bits are zero, so equal bytes have one form. */
@pattern("^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/][AQgw]==|[A-Za-z0-9+/]{2}[AEIMQUYcgkosw048]=)?(?![\\s\\S])")
scalar Base64Bytes extends string;

/** Lowercase hexadecimal SHA-256 without a prefix. */
@pattern("^[0-9a-f]{64}(?![\\s\\S])")
scalar Sha256Hex extends string;
