// Strict transport SDK Ruff configuration sha256: 284503cd777290507a2fb18b6437f35bc43c2cfb5005293de27edbf29e1740b8
import "@typespec/http";
import "@typespec/json-schema";
import "@vuoro/contracts";
using TypeSpec.Http;
using TypeSpec.JsonSchema;
using Vuoro.Contracts.Http;

// Discovery and invocation with a mandatory catalog revision.
// docs/architecture/strict-transport.md explains the names and the refusal order.
// The catalog, not this contract, defines each operation and its argument schema.
@service(#{ title: "Vuoro strict transport" })
@jsonSchema
namespace StrictTransport {
  // Protocol 1 belongs to the /v1 routes; their service refuses 2 and this one refuses 1.
  @pattern("^2$(?![\\s\\S])") scalar ClientProtocol extends string;
  // SHA-256 of the strict catalog, lowercase. No other spelling is accepted.
  @pattern("^[0-9a-f]{64}$(?![\\s\\S])") scalar CatalogRevision extends string;
  @minLength(1) @maxLength(256) scalar BoundedText extends string;
  // It is also sent as a header, so it is limited to visible ASCII.
  @pattern("^[!-~]{1,256}$(?![\\s\\S])") scalar RequestId extends string;
  @minLength(1) scalar NonemptyText extends string;
  // A bearer credential. The service, not this contract, decides what it is worth.
  @minLength(1) @maxLength(16384) scalar Authorization extends string;

  // Operation schemas, arguments and error details belong to the operation's owner.
  model JsonObject { ...Record<unknown>; }

  // Everything a client selects with this profile. It is part of the revision.
  model Profile {
    name: "strict-transport/v1";
    contract_id: "vuoro-service/strict-transport/v1";
    contract_version: NonemptyText;
    @minValue(2) @maxValue(2) client_protocol: int32;
    invocation_schema: "strict-invocation/v1";
    result_schema: "strict-invocation-result/v1";
  }

  model Environment {
    ...Record<unknown>;
    name: NonemptyText;
    environment_class: "local" | "development" | "production" | "recovery";
    constraints: string[];
    runbook_refs: string[];
  }
  model DomainCompatibility {
    ...Record<unknown>;
    api_version: NonemptyText;
    schema_version: NonemptyText;
    state: "compatible" | "incompatible" | "unavailable";
    reason: string | null;
  }
  model Domains { ...Record<DomainCompatibility>; }
  model Compatibility {
    ...Record<unknown>;
    state: "compatible" | "degraded" | "incompatible";
    domains: Domains;
  }
  model ServiceRelease { distribution: "vuoro-service"; version: NonemptyText; }
  model Handshake {
    ...Record<unknown>;
    schema_version: "strict-handshake/v1";
    profile: Profile;
    environment: Environment;
    service_release: ServiceRelease;
    catalog_revision: CatalogRevision;
    compatibility: Compatibility;
  }

  // Open: an owner may describe an operation further. A client ignores what it does not know.
  model Operation {
    ...Record<unknown>;
    name: NonemptyText;
    owning_domain: NonemptyText;
    input_schema: JsonObject;
    result_schema: JsonObject;
    required_authority: string | null;
    execution_semantics: "read" | "write" | "enqueue" | "admin";
    idempotency: "not-allowed" | "optional" | "required";
    repo_scoped: boolean;
    required_client_schema_features: string[];
  }
  // The revision covers every member except schema_version and revision.
  model Catalog {
    ...Record<unknown>;
    schema_version: "strict-catalog/v1";
    revision: CatalogRevision;
    profile: Profile;
    operations: Operation[];
    resource_kinds: JsonObject[];
    observation_transports: JsonObject[];
  }

  // Null means the same as absent for the optional members.
  model Invocation {
    schema_version: "strict-invocation/v1";
    request_id: RequestId;
    operation: NonemptyText;
    arguments: JsonObject;
    catalog_revision: CatalogRevision;
    basis_revision?: BoundedText | null;
    idempotency_key?: BoundedText | null;
    repo_id?: BoundedText | null;
  }
  model Accepted {
    schema_version: "strict-invocation-result/v1";
    request_id: RequestId;
    operation: NonemptyText;
    catalog_revision: CatalogRevision;
    status: "accepted";
    result: unknown;
  }
  // vuoro-contracts maps `code`, with the HTTP status, to category, effect and retry guidance.
  model Failure { code: NonemptyText; message: string; details?: JsonObject; }
  // request_id and operation are null when the service could not read them, or must
  // not repeat them. catalog_revision is information; it is no permission to resend.
  model Refused {
    schema_version: "strict-invocation-result/v1";
    request_id: RequestId | null;
    operation: NonemptyText | null;
    catalog_revision: CatalogRevision | null;
    status: "rejected" | "error";
    error: Failure;
  }

  alias Common = {
    @header("x-vuoro-client-protocol") clientProtocol: ClientProtocol;
    @header("authorization") authorization?: Authorization;
  };
  @error model BadRequest is JsonResponse<400, Refused>;
  @error model Unauthenticated is JsonResponse<401, Refused>;
  @error model Forbidden is JsonResponse<403, Refused>;
  @error model NotFound is JsonResponse<404, Refused>;
  @error model Conflict is JsonResponse<409, Refused>;
  @error model Gone is JsonResponse<410, Refused>;
  @error model TooLarge is JsonResponse<413, Refused>;
  @error model Unprocessable is JsonResponse<422, Refused>;
  @error model TooManyRequests is JsonResponse<429, Refused>;
  @error model Failed is JsonResponse<500, Refused>;
  @error model Unsupported is JsonResponse<501, Refused>;
  @error model Unavailable is JsonResponse<503, Refused>;

  @route("/api/strict/v1/handshake") @get op handshake(...Common): JsonResponse<200, Handshake> | BadRequest;
  @route("/api/strict/v1/catalog") @get op catalog(...Common): JsonResponse<200, Catalog> | BadRequest;
  @route("/api/strict/v1/invoke") @post
  op invoke(...Common, @header("x-request-id") requestId?: RequestId, @body invocation: Invocation):
    JsonResponse<200, Accepted> | BadRequest | Unauthenticated | Forbidden | NotFound | Conflict | Gone
    | TooLarge | Unprocessable | TooManyRequests | Failed | Unsupported | Unavailable;
}
