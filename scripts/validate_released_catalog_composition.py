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


EXPECTED_TOTAL = 164
EXPECTED_REVISION = "2b500c7f081e580f91e1925fe4e813aa865ae5f3796f99467eb6ab70c84b3d42"
EXPECTED_DOMAIN_COUNTS = {"work": 138, "audit": 5, "knowledge": 21}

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
    "work.archive.export-v1": "0539f1e8083c40fb6f95a6e73a287a12215be3d916df7bf450e674857212ca07",
    "work.archive.restore-v1": "e6ac75da4498724f7962ed3ee547f272f227b83dfbc0e384e2238b5936c82606",
    "work.archive.restored-source-v1": "e63dc5b5601da0babfa59c4c93813733262fb28cc0e4470065e02ed19a461efe",
}


class WorkStub:
    # Registration-only synthetic fixture. The real PostgreSQL migration and
    # compatibility handshake are exercised by the schema35 conformance gate.
    store = SimpleNamespace(remote_schema_version=35)

    @staticmethod
    def maintenance_resource_schema_available() -> bool:
        return True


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
    additions = {
        entry["name"]: guard.digest(entry)
        for entry in catalog["operations"] if entry["name"] in REVIEWED_ADDITIONS
    }
    assert additions == REVIEWED_ADDITIONS, additions
    legacy_catalog = {
        **catalog,
        "operations": deepcopy([
            entry for entry in catalog["operations"] if entry["name"] not in REVIEWED_ADDITIONS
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
    guard.validate(legacy_catalog, baseline, review)
    assert guard.falsify_actual_catalog(legacy_catalog, baseline, review) == 9
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
