// Conformance corpus only; no product type.
import "@typespec/json-schema";
import "@vuoro/contracts/primitives";
import "@vuoro/contracts/domain";
using TypeSpec.JsonSchema;
using Vuoro.Contracts;
namespace Corpus;

enum Phase { ready, waiting }
model ById { by: "id"; id: SignedInt64Decimal; }
model ByName { by: "name"; name: string; }

model Record1 {
  phase: Phase;
  selector: ById | ByName;
  count: Values.SafeInteger;
  nullable: string | null;
  note?: string | null;
  amount?: Values.Decimal;
  at?: Values.UtcTimestamp;
  body?: Values.Base64Bytes;
}

model WithDefault { limit?: int32 = 50; }
