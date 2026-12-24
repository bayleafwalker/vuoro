import "@typespec/json-schema";
import "./values.tsp";
using TypeSpec.JsonSchema;
// SHA-256(domain, NUL, RFC 8785 JSON). Numbers are safe integers only.
// Sprintctl run owner records already use this form. Digests that owners compute
// in another form stay as they are; see packages/vuoro-contracts/README.md.
@jsonSchema
namespace Vuoro.Contracts.Semantics;

/** Names the meaning and its version. A changed schema needs a new version. */
@maxLength(128)
@pattern("^[a-z][a-z0-9.-]*(?:/[a-z0-9.-]+)*/v[1-9][0-9]*(?![\\s\\S])")
scalar SemanticDomain extends string;

/** A digest of the meaning, kept with the exact bytes that were signed or received. */
model SemanticBinding {
  schema: "vuoro-semantic-binding/v1";
  domain: SemanticDomain;
  semantic_sha256: Values.Sha256Hex;
  original_sha256: Values.Sha256Hex;
  original: Values.Base64Bytes;
}
