"""Verify the complete three-domain (work, audit, knowledge) catalog without opening a database."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace

from auditctl.vuoro_adapter import VuoroAuditAdapter
from sprintctl.vuoro_adapter import register_work_catalog
from vuoro_service.catalog import CatalogRegistry
from vuoro_workspace import FsObjectStore
from vuoro_workspace.vuoro_adapter import KnowledgeApplication, register_knowledge_catalog


EXPECTED_TOTAL = 180
EXPECTED_REVISION = "ed465aa1f84debd42cb75b49f07c56353e01c85fc2ff63e285d32c2f716799a2"
EXPECTED_DOMAIN_COUNTS = {"work": 154, "audit": 5, "knowledge": 21}

# Sprintctl 0.31.4 changed only the end anchor on these input properties.
STRICT_IDEMPOTENCY_OPERATIONS = frozenset({
    "work.request.attest-v1",
    "work.request.continuation-receipt-v1",
    "work.request.decline-v1",
    "work.request.dependent-add-v1",
    "work.request.dependent-withdraw-v1",
    "work.request.progress-v1",
    "work.request.publish-v1",
    "work.request.report-performed-v1",
    "work.request.revise-v1",
    "work.request.supersede-v1",
})
STRICT_IDEMPOTENCY_PATTERN = r"^[A-Za-z0-9._:-]{8,128}(?![\s\S])"
LEGACY_IDEMPOTENCY_PATTERN = r"^[A-Za-z0-9._:-]{8,128}$"

# vuoro-workspace 0.1.2 adds target_changed to every returned relation and
# returns the version's relations from the artifact download.
TARGET_CHANGED_SCHEMA = {"type": ["boolean", "null"]}

# vuoro-workspace 0.1.3 returns in_force with every record it reads or finds,
# and accepts an optional context declaration on both draft writes.
IN_FORCE_SHA256 = "fd5a977a7ec2d83bc5de54c6c56edbc03d12827743fca23df1e5fcf2c3fe4771"
CONTEXT_INPUT_SHA256 = "2db2254bbc89f46cb5493dfcf3fbf1a60213604073c6f200bf6da2a0d7d9c9d2"

# Sprintctl 0.35.0 adds one optional result property to each of these.
_POSITIVE_COUNT = {"type": "integer", "minimum": 1}
SPRINTCTL_035_RESULT_PROPERTIES = {
    "work.archive.export-v1": ("omitted_project_dependencies", _POSITIVE_COUNT),
    "work.archive.restore-v1": ("omitted_project_dependencies", _POSITIVE_COUNT),
    "work.completion.assess-v1": ("remote_blocker_count", _POSITIVE_COUNT),
    "work.project.next-work-explain": ("summary", {"type": "object"}),
    "work.read.next-work": (
        "waiting_on_other_repositories", {"type": "array", "items": {"type": "object"}},
    ),
}

# Sprintctl 0.36.0 ends attempt authorizations: opening one takes a lifetime,
# and every schema of an authorization may carry its expiry.
ATTEMPT_LIFETIME = {
    "type": "integer", "minimum": 1, "maximum": 86400,
    "description": "Seconds until redemption is refused. Defaults to the maximum; a longer one is refused.",
}
ATTEMPT_EXPIRY = {
    "type": "string",
    "description": "Owner-clock expiry, covered by authorization_digest. Absent on authorizations opened "
                   "before 0.36.0, which do not expire.",
}
ATTEMPT_EXPIRY_PLACES = {
    "work.effect.attempt-get-v1": 2,
    "work.effect.attempt-open-v1": 2,
    "work.effect.attempt-redeem-v1": 1,
    "work.effect.attempt-report-applied-v1": 1,
    "work.effect.attempt-seal-unused-v1": 1,
}
IDENTITY_AUTHORITIES = {"type": "array", "items": {"type": "string"}, "uniqueItems": True}

# vuoro-workspace 0.1.4 lets a repository relation name a section, and search
# returns where each hit is and how much artifact text it covers.
SECTION_INPUT_SHA256 = "730b05101245ff7896156369d158930cad5a1a2aeff3ef69460ccd0f864cb866"
ANCHOR_SHA256 = "59acdd5ed7538ea6c05fa456e3dab47ebaddb5e14c725e9913e301611fb9b292"
SECTION_OPERATIONS = (
    "knowledge.artifact.begin-v1", "knowledge.item.create-v1", "knowledge.revision.draft-v1",
)
SEARCH_COUNTS = ("artifacts_without_text", "texts_partly_indexed")

# auditctl 0.4.0 generates both schemas of its five operations from one contract.
# Reviewed field by field against 0.3.1. Inputs accept more: `resolved_context`,
# the record class `decision`, an empty `detail` and old spellings of times and ids.
# 0.3.1 cannot return a stored `decision` or a stored empty `detail`.
# `receipt.lookup` loses its oneOf, which the owner enforces. Results gain `state`
# and `missing_observations`. Name -> (descriptor before, descriptor after).
AUDITCTL_040 = {
    "audit.observation.list": (
        "4edadfdf0cda591e75a8550d2446f1021136d98dbeaa0c32f7d77a08a241a273",
        "3a8fce2cb58fc9429dee3e908b9fba3afffbcec0c554e66e1dfd09e5b274b7f0",
    ),
    "audit.observation.submit": (
        "04f002d7891776ca83afb97364a28b812a30e5e5e14c26ff0f496d32aa7a5d14",
        "0dd93ac5ebf3fcbf9d135a025353fabf86979ff810b815981da9aafa98f81615",
    ),
    "audit.receipt.lookup": (
        "6b7e1bed6b1af254c3152ad6c019dd2cc72666b3ff34e2b47aa0d2a94a03df0a",
        "fa7439197d15dd9fcbd7892a28acc9de746bd4a63212e0493d72bbc28cd4cbda",
    ),
    "audit.schema.compatibility": (
        "b43c857f2bc566e6e0b4f70f5c494ee6c1b156d9bc0bf5e3c04329241e409020",
        "3fdd969affc0820f48ffd6e8fd16e166a77291ea38e1608f343600439cf9badc",
    ),
    "audit.stream.status": (
        "5726c05868dc822a5fd12c17927868798bf7a53f3b4341306c24d33102651c53",
        "c05904494394fbc6daa65fc362cb248787b8e8ad05cbce7363a00bfddc2a1afe",
    ),
}
AUDIT_READ = ("audit.observation.read", "read", "not-allowed")
AUDIT_BOUNDARY = {name: AUDIT_READ for name in AUDITCTL_040} | {
    "audit.observation.submit": ("audit.observation.submit", "write", "required"),
}

# Sprintctl 0.37.0 adds only `work.outcome.verify-v1` and changes no other operation.
# It settles work, so its own authority and its key are checked by name as well.
VERDICT_BOUNDARY = ("work.outcome.verify", "write", "required")

# Sprintctl 0.38.0 and 0.39.0 only add operations. Those that write tasks or
# settle leases are also checked by name: authority, semantics and key.
TASK_BOUNDARY = {
    "work.item.create-v2": ("work:task.create", "write", "required"),
    "work.item.update-v1": ("work:task.update", "write", "required"),
    "work.item.comment-v1": ("work:task.update", "write", "required"),
    "work.lease.acquire-v2": ("work:claim", "write", "not-allowed"),
    "work.lease.heartbeat-v2": ("work:claim", "write", "not-allowed"),
    "work.lease.report-outcome-v3": ("work:claim", "write", "not-allowed"),
}

REVIEWED_ADDITIONS = {
    "knowledge.workspace.affected-v1": "692dcc48ba4787476ee8bed2864a1ea1a8db9171600ef0e511ec7593ddfce6b7",
    "knowledge.workspace.context-v1": "486fdb0ca7a13ecd9de213d7ba856a215ce7b30ae5b0d74d4a8890cdc87bf8f3",
    "work.request.attention-v1": "a603cef0c9f2d54f36d3a0be1265ca104ac4a072b6ffb2a343eef9fbd559f3a3",
    "work.request.defer-clear-v1": "83b4a44ed0d1ea19fb2742c317964ef6c1c93818b02adfd4bcd6812c190c7846",
    "work.request.defer-v1": "5589bd9bf67213e4f02aa53130ff4e818760d2a039074155d5ab008018d9e0a9",
    "work.request.progress-v2": "5b8acc78a46ac3ba068781c4dd4c3d8ec50c00660cf299d2f9bc307803549d65",
    "work.request.steps-v1": "643267985c1e9541904db26dc7c25989103ef93b2df9766eaf9701f7dff5b253",
    "work.item.create-v1": "a0498424a8d4380269b1d07b78a204f09aaf443a7b6aced84e2c7b710dc79954",
    "work.outcome.accept-v1": "604b3ddbff7954381a12ab875d8b1cf953c94e204b047f749a826c1d5d14a84c",
    "work.outcome.review-queue-v1": "70e992e558af39736fe9db20e4e9ac29b53a40f26494cdc0b73e814260831dcf",
    "work.outcome.review-v1": "a44310177d0af82bbba9e4982c288b7722404e9cb4363efba91bbe5aa3e5fc70",
    "work.outcome.verify-v1": "d10cf457344d5079e29a4fcced9dc05a19ae7b394fd7d6ac86c91c3475b4b425",
    "work.archive.export-v1": "0539f1e8083c40fb6f95a6e73a287a12215be3d916df7bf450e674857212ca07",
    "work.archive.restore-v1": "e6ac75da4498724f7962ed3ee547f272f227b83dfbc0e384e2238b5936c82606",
    "work.archive.restored-source-v1": "e63dc5b5601da0babfa59c4c93813733262fb28cc0e4470065e02ed19a461efe",
    "work.effect.basis-v2": "95be86524bac5c12edc83d02833c74906c3df076b97e4f04b7a7cbd16fc6ac77",
    "work.effect.export-proposal-v4": "f3c29b7c61d9ab3d882f31a92a7ef901679c33c2791262580d2711152a0a83d7",
    "work.project.dep.add-v1": "c6d48977709cb2881bba3317e59866d199f313a2fd089821a38b2d205d7ab638",
    "work.project.dep.list-v1": "2f074df9746b0639e8143211d2f3ebbebf66064a910980df642de054a767011c",
    "work.project.dep.remove-v1": "644580242094970d37757ba50dd28c3084bfa849d48e7f9add130ca28ad7d267",
    "work.effect.state-v1": "41843df29f251d32d9de2f68456c0c6a3320c830752df2d10ba0a689b3f94205",
    "work.evidence.evaluate-v2": "2d1004e8aed8090c3fca553f4f5d1d2c91453fbd56f7a264d10e31473d0a049a",
    "work.item.comment-v1": "e35b1ac20519d5c4dbb63a0fa5ea5d79d5a8606415f23c53bf531ec053592821",
    "work.item.create-v2": "8a3a2624a01a87a67d92d763505954b3a2f1ba7ab0ae32df3c31d2be1b62a624",
    "work.item.update-v1": "f4e62bd915477ec9c6acb8302a455d4fa6d573883b9ae67826dff1cc506f1e8f",
    "work.lease.acquire-v2": "855cbc043999364870bcd339fe7136ccf11e78553b10b16b47b80f0d4775d44f",
    "work.lease.heartbeat-v2": "b76dc323678344f2f3a7ad7fb28be7a777cc54ebf5bf39897f31c33e3875f6fd",
    "work.lease.report-outcome-v3": "142a9443eb0ae556741c31296f010f97f1a20400471c5bd83d0991b141a55029",
    "work.read.write-scope-overlaps": "38bf7797edd4f5050bdfbd90c36b10676584d2244b88c12029a673e9bd5b0d48",
    "work.read.repositories": "cbb7010a55bdd6df53c2d124deb591292fbe6d08c62bf688f51354cb5fc0462d",
}


class WorkStub:
    # Registration-only synthetic fixture. The real PostgreSQL migration and
    # compatibility handshake are exercised by the schema38 conformance gate.
    store = SimpleNamespace(remote_schema_version=38)

    @staticmethod
    def maintenance_resource_schema_available() -> bool:
        return True


def remove_attempt_expiry(node: object) -> int:
    """Drop the reviewed optional expiry from every authorization schema below `node`."""
    if isinstance(node, list):
        return sum(remove_attempt_expiry(value) for value in node)
    if not isinstance(node, dict):
        return 0
    removed = 0
    properties = node.get("properties")
    if isinstance(properties, dict) and properties.get("expires_at") == ATTEMPT_EXPIRY:
        assert "expires_at" not in node.get("required", ())
        del properties["expires_at"]
        removed = 1
    return removed + sum(remove_attempt_expiry(value) for value in node.values())


def main() -> int:
    registry = CatalogRegistry()
    register_work_catalog(registry, WorkStub())
    VuoroAuditAdapter(connection_factory=lambda: None).register(registry)
    with tempfile.TemporaryDirectory() as root:
        # Registration opens nothing: the factory is never called.
        register_knowledge_catalog(
            registry,
            KnowledgeApplication(lambda: None, FsObjectStore(root), runtime_role="vuoro_knowledge_runtime"),
        )
    catalog = registry.catalog().model_dump(mode="json")
    counts: dict[str, int] = {}
    for operation in catalog["operations"]:
        counts[operation["owning_domain"]] = counts.get(operation["owning_domain"], 0) + 1
    assert counts == EXPECTED_DOMAIN_COUNTS, counts
    assert len(catalog["operations"]) == EXPECTED_TOTAL
    assert registry.revision == EXPECTED_REVISION, registry.revision
    import importlib.util
    path = Path(__file__).resolve().parent / "service103_catalog_guard.py"
    spec = importlib.util.spec_from_file_location("service103_catalog_guard", path)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    # Reverse the Sprintctl 0.36.0 and 0.35.0 properties first, so that the
    # digests below still bind the earlier descriptors.
    reversed_catalog = deepcopy(catalog)
    current = {entry["name"]: entry for entry in reversed_catalog["operations"]}
    opened = current["work.effect.attempt-open-v1"]["input_schema"]
    assert opened["properties"].pop("ttl_seconds") == ATTEMPT_LIFETIME
    assert "ttl_seconds" not in opened["required"]
    places = {name: remove_attempt_expiry(current[name]["result_schema"]) for name in ATTEMPT_EXPIRY_PLACES}
    assert places == ATTEMPT_EXPIRY_PLACES, places
    identity = current["work.identity.current"]["result_schema"]
    assert identity["properties"].pop("authorities") == IDENTITY_AUTHORITIES
    assert "authorities" not in identity["required"]
    by_name = {entry["name"]: entry["result_schema"] for entry in reversed_catalog["operations"]}
    for name, (field, expected) in SPRINTCTL_035_RESULT_PROPERTIES.items():
        schema = by_name[name]
        if name == "work.completion.assess-v1":
            schema = schema["properties"]["owner_facts"]
        assert schema["properties"].pop(field) == expected, name
        assert field not in schema.get("required", ()), name
    operations = {entry["name"]: entry for entry in reversed_catalog["operations"]}
    for name in SECTION_OPERATIONS:
        relation = operations[name]["input_schema"]["properties"]["relations"]["items"]
        target = relation["properties"]["target_ref"]
        assert guard.digest(target["properties"].pop("section")) == SECTION_INPUT_SHA256, name
        assert "section" not in target.get("required", ()), name
    search = operations["knowledge.workspace.search-v1"]["result_schema"]
    for field in SEARCH_COUNTS:
        assert search["properties"].pop(field) == {"type": "integer", "minimum": 0}, field
        search["required"].remove(field)
    hit = search["properties"]["results"]["items"]
    assert guard.digest(hit["properties"].pop("anchor")) == ANCHOR_SHA256
    hit["required"].remove("anchor")
    additions = {
        entry["name"]: guard.digest(entry)
        for entry in reversed_catalog["operations"] if entry["name"] in REVIEWED_ADDITIONS
    }
    assert additions == REVIEWED_ADDITIONS, additions
    verdict = operations["work.outcome.verify-v1"]
    assert (verdict["required_authority"], verdict["execution_semantics"], verdict["idempotency"]) == VERDICT_BOUNDARY
    assert [name for name, entry in operations.items()
            if entry["required_authority"] == VERDICT_BOUNDARY[0]] == ["work.outcome.verify-v1"]
    assert {name: (operations[name]["required_authority"], operations[name]["execution_semantics"],
                   operations[name]["idempotency"]) for name in TASK_BOUNDARY} == TASK_BOUNDARY
    assert sorted(name for name, entry in operations.items()
                  if entry["required_authority"] == "work:task.update") == [
        "work.item.comment-v1", "work.item.update-v1"]
    legacy_catalog = {
        **catalog,
        "operations": deepcopy([
            entry for entry in reversed_catalog["operations"] if entry["name"] not in REVIEWED_ADDITIONS
        ]),
    }
    # Reverse only the reviewed change before checking the historical descriptors.
    normalized = set()
    for entry in legacy_catalog["operations"]:
        name = entry["name"]
        if name in STRICT_IDEMPOTENCY_OPERATIONS:
            key_schema = entry["input_schema"]["properties"]["idempotency_key"]
            assert key_schema["pattern"] == STRICT_IDEMPOTENCY_PATTERN, name
            key_schema["pattern"] = LEGACY_IDEMPOTENCY_PATTERN
            normalized.add(name)
    assert normalized == STRICT_IDEMPOTENCY_OPERATIONS
    knowledge = {entry["name"]: entry["result_schema"] for entry in legacy_catalog["operations"]
                 if entry["owning_domain"] == "knowledge"}
    item = knowledge["knowledge.item.read-v1"]
    download = knowledge["knowledge.artifact.download-v1"]
    hit = knowledge["knowledge.workspace.search-v1"]["properties"]["results"]["items"]
    for result in (item, download, hit):
        assert guard.digest(result["properties"].pop("in_force")) == IN_FORCE_SHA256
        result["required"].remove("in_force")
    for entry in legacy_catalog["operations"]:
        if entry["name"] in ("knowledge.item.create-v1", "knowledge.revision.draft-v1"):
            context = entry["input_schema"]["properties"].pop("context")
            assert guard.digest(context) == CONTEXT_INPUT_SHA256, entry["name"]
            assert "context" not in entry["input_schema"]["required"], entry["name"]
    assert download["properties"].pop("relations") == item["properties"]["relations"]
    download["required"].remove("relations")
    relation = item["properties"]["relations"]["items"]
    assert relation["properties"].pop("target_changed") == TARGET_CHANGED_SCHEMA
    relation["required"].remove("target_changed")
    baseline = json.loads(guard.BASELINE.read_text())
    review = json.loads(guard.REVIEW.read_text())
    audit = {entry["name"]: entry for entry in catalog["operations"] if entry["owning_domain"] == "audit"}
    assert {name: (entry["required_authority"], entry["execution_semantics"], entry["idempotency"])
            for name, entry in audit.items()} == AUDIT_BOUNDARY
    for name, (before, after) in AUDITCTL_040.items():
        assert guard.digest(audit[name]) == after, name
        assert baseline["operation_sha256"][name] == before, name
        baseline["operation_sha256"][name] = after
    guard.validate(legacy_catalog, baseline, review)
    assert guard.falsify_actual_catalog(legacy_catalog, baseline, review) == 9
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
