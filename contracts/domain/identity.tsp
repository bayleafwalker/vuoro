import "@typespec/json-schema";
import "./values.tsp";
using TypeSpec.JsonSchema;
// Identifier formats are the ones owners issue; this package issues none.
// Every reference names its kind and its scope, so two equal local ids in
// different tenants or repositories are different references.
@jsonSchema
namespace Vuoro.Contracts.Identity;

/** Issued by Vuoro Cloud; checked by the service's gateway identity. */
@pattern("^[0-9A-HJKMNP-TV-Z]{26}(?![\\s\\S])")
scalar WorkspaceId extends string;

/** Permanent repository identity issued by the deployment operator. */
@pattern("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![\\s\\S])")
scalar RepositoryAuthorityId extends string;

/** Sprintctl operator request. */
@pattern("^req_[0-9A-HJKMNP-TV-Z]{26}(?![\\s\\S])")
scalar OperatorRequestId extends string;

/** Sprintctl run: one attempt at a work item by one agent session. */
@pattern("^run_[0-9A-HJKMNP-TV-Z]{26}(?![\\s\\S])")
scalar RunId extends string;

/** Service invocation, as signed by the gateway. */
@pattern("^inv_[0-9A-HJKMNP-TV-Z]{26}(?![\\s\\S])")
scalar InvocationId extends string;

/** One delivery attempt of an invocation. */
@pattern("^att_[0-9A-HJKMNP-TV-Z]{26}(?![\\s\\S])")
scalar InvocationAttemptId extends string;

/** Sprintctl or audit event. */
@pattern("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![\\s\\S])")
scalar EventId extends string;

/** Content address of an immutable artifact. */
@pattern("^artifact:sha256:[0-9a-f]{64}(?![\\s\\S])")
scalar ArtifactId extends string;

/** workspace_id is null only where the deployment has no workspaces. Names route; they are not identity. */
model Scope {
  workspace_id: WorkspaceId | null;
  authority_repo_uuid: RepositoryAuthorityId;
}

model WorkItemRef {
  kind: "work-item";
  scope: Scope;
  @minValue(1)
  @maxValue(9007199254740991)
  work_item_id: safeint;
}

model OperatorRequestRef {
  kind: "operator-request";
  scope: Scope;
  request_id: OperatorRequestId;
}

model RunRef {
  kind: "run";
  scope: Scope;
  run_id: RunId;
}

model EventRef {
  kind: "event";
  scope: Scope;
  event_id: EventId;
}

model ArtifactRef {
  kind: "artifact";
  scope: Scope;
  artifact_id: ArtifactId;
}

/** The stable part of resource-reference/v1. The provider defines the reference text. */
model ProviderRef {
  kind: "provider-reference";
  scope: Scope;
  @minLength(1)
  @maxLength(128)
  owner: string;
  @pattern("^[a-z][a-z0-9-]*[.][a-z][a-z0-9-]*(?:[.][a-z][a-z0-9-]*)*(?![\\s\\S])")
  resource_kind: string;
  @minLength(1)
  @maxLength(512)
  reference: string;
}

union AnyRef {
  workItem: WorkItemRef,
  operatorRequest: OperatorRequestRef,
  run: RunRef,
  event: EventRef,
  artifact: ArtifactRef,
  provider: ProviderRef,
}

/** One attempt at one work item. A continuation keeps work and names the run it continues. */
model WorkAttempt {
  work: WorkItemRef;
  run: RunRef;
  /** The harness that ran it, as registered with the run. */
  @minLength(1)
  @maxLength(256)
  harness_id: string;
  predecessor: RunRef | null;
}
