# Estate Evolution Master Spec: Causal AuthZ & Brokerless Effect Architecture

Status: **Cross-Repo Draft Evolution Spec** · Date: 2026-12-25 · Owner: @Juha Huotari  
Target Repos: `bayleafwalker/vuoro`, `bayleafwalker/sovite`, `bayleafwalker/hostproto-semantics`, `bayleafwalker/auditctl`  
Companion: [Vuoro evolution spec](../plans/2026-12-25-causal-authz-estate-evolution.md)

---

## 1. Executive Thesis

This package specifies a coordinated four-repo evolution that replaces session-scoped RBAC, central credential brokers, and multi-topic authority message queues with four orthogonal, cryptographically enforced mechanisms:

1. **Causal Taint-Carrying Capabilities (Data-Flow AuthZ)**: Authority attaches to a provenance-verified dataflow graph, never to a conversational session. Every untrusted read carries an immutable cryptographic taint lineage; write edges reject any call whose *control plane* is tainted unless cleared by a signed `DeclassificationWitness`.
2. **Brokerless Threshold-Signed Effects**: Eliminates the central cred-broker god-box. Execution authorization (or legacy secret unsealing at the Protected Horizon) requires a *t-of-n* cryptographic quorum (`ThresholdWitnessQuorum`) over the exact canonical effect digest—realizing Vuoro's *"Coordination without custody"* at the cryptographic layer.
3. **Content-Addressed Causal Merkle DAG Bus**: Eliminates mutable multi-topic authority MQs and decouples audit from ex-post logging. Cross-harness handoffs pass a single content-addressed `CausalNode` CID; an effect is executable *if and only if* it carries an unbroken proof path back to a human-signed `intent_root`.
4. **Zero-Authority Harnesses + One-Shot Exact-Diff Capability Minting**: Native harnesses (Claude, Codex, local Ollama) execute with **zero write authority**. They emit `UnsignedEffectProposal` envelopes; stateless witnesses mint single-use, <=30s `DigestBoundTicket` objects bound to `SHA-256(exact_payload)` and the live `issuer:subject:epoch`.

### Explicit Non-Goals (Exclusion Fence)
- Do **not** build an OIDC/OAuth/WIMSE identity provider (keep provisioning Authentik / WIMSE per `vuoro/docs/direction/2026-10-15-product-direction.md`).
- Do **not** build a central RBAC/ABAC/Cedar/OPA policy server or session-role database.
- Do **not** build a central token-injecting credential broker (CB4A/Boundary/OpenBao proxy).
- Do **not** build a multi-topic NATS/Kafka session message queue carrying authority metadata (preserving the retirement of `actionq` execution daemons).

---

## 2. Shared Canonical Wire & Cryptographic Contracts

All four repositories MUST serialize canonical JSON using the exact Unicode code-point key-sorting and compact UTF-8 rules already frozen in `auditctl/docs/contracts/canonical-digests.md`. Every `cid` and `*_sha256` below is `sha256:<64-lowercase-hex>` over canonical UTF-8 bytes.

### 2.1 `TaintLabel`
```typescript
export type TaintPlane = "control_plane" | "data_plane";
export type OriginClass =
  | "human_signed_intent"   // Root operator instruction signed by human key
  | "repo_verified_canon"   // Content from a verified local/pinned commit digest
  | "untrusted_external"    // Web, email, GitHub issue/PR body, external API response
  | "peer_harness_output";  // Output emitted by another agent harness

export interface TaintLabel {
  schema_version: "causal.taint/v1";
  origin_class: OriginClass;
  plane: TaintPlane;
  source_cid: string;             // CID of the CausalNode that introduced this data
  tainted: boolean;               // true for untrusted_external | peer_harness_output unless declassified
  declassification_cid?: string;  // Present iff a DeclassificationWitness cleared control_plane taint
}
```

### 2.2 `CausalNode` (Merkle DAG Envelope)
```typescript
export type CausalNodeKind =
  | "intent_root"
  | "observation"
  | "plan_step"
  | "declassification"
  | "effect_proposal"
  | "witness_attestation"
  | "effect_receipt";

export interface CausalNode {
  schema_version: "causal.node/v1";
  cid: string;                    // sha256(canonical_json(node without cid & producer_sig))
  kind: CausalNodeKind;
  parent_cids: string[];          // Empty ONLY for intent_root
  principal: string;              // Vuoro immutable format: "issuer:subject:epoch"
  created_at: string;             // RFC 3339 UTC timestamp
  payload_sha256: string;         // sha256(canonical_json(payload))
  taint_summary: TaintLabel[];    // Propagated union of parent taints + own origin taint
  producer_sig: {
    alg: "ed25519" | "es256";
    key_id: string;
    sig_b64url: string;
  };
}
```

### 2.3 `DeclassificationWitness`
```typescript
export type DeclassifierKind =
  | "deterministic_schema_confiner" // Allowlisted enum, regex, or typed JSON schema projection
  | "human_diff_signature";         // Operator signs exact tainted->clean parameter diff

export interface DeclassificationWitness {
  schema_version: "causal.declassify/v1";
  declassification_cid: string;
  tainted_source_cid: string;
  declassifier_kind: DeclassifierKind;
  rule_id?: string;                 // Required for deterministic_schema_confiner
  field_path: string;               // JSON Pointer to target control_plane field (e.g. "/params/branch")
  clean_value_sha256: string;       // sha256(canonical_json(clean_value))
  signer_principal: string;         // "issuer:subject:epoch"
  signed_at: string;
  signature_b64url: string;
}
```

### 2.4 `UnsignedEffectProposal`
```typescript
export interface UnsignedEffectProposal {
  schema_version: "causal.effect_proposal/v1";
  proposal_cid: string;
  causal_head_cid: string;          // Head of CausalNode DAG proving path to intent_root
  intent_ref: string;               // HostProto action_id or Vuoro WorkRelease ref
  target_edge: string;              // Protected Horizon target identifier (e.g. "github:bayleafwalker/vuoro")
  operation: string;                // Closed adapter operation name (e.g. "git.push_branch", "http.post")
  control_plane_params: Record<string, unknown>; // URL, repo, branch, recipient, command, SQL predicate
  data_plane_params: Record<string, unknown>;    // Prose body, diff hunks, file contents
  exact_payload_sha256: string;     // sha256(canonical_json({target_edge, operation, control_plane_params, data_plane_params}))
  control_plane_taints: TaintLabel[];
  data_plane_taints: TaintLabel[];
  proposer_principal: string;       // "issuer:subject:epoch" (cannot self-approve per VU-K06)
}
```

### 2.5 `ThresholdWitnessQuorum` & `DigestBoundTicket`
```typescript
export interface WitnessAttestation {
  witness_role: "harness_taint_attestor" | "causal_policy_witness" | "human_cosigner" | "shadow_verifier";
  witness_principal: string;        // "issuer:subject:epoch"
  proposal_cid: string;
  exact_payload_sha256: string;
  epoch_checked: number;
  attested_at: string;
  sig_b64url: string;               // Ed25519 / FROST partial signature over (proposal_cid || exact_payload_sha256 || epoch)
}

export interface ThresholdWitnessQuorum {
  schema_version: "causal.quorum/v1";
  policy_tier: "standard_2of2" | "elevated_2of3" | "critical_3of3";
  required_roles: WitnessAttestation["witness_role"][];
  attestations: WitnessAttestation[];
  aggregated_sig_b64url?: string;   // Present when FROST/MPC threshold signature is assembled
}

export interface DigestBoundTicket {
  schema_version: "causal.ticket/v1";
  ticket_id: string;                // Single-use UUIDv7 nonce (replay-rejected at edge)
  proposal_cid: string;
  exact_payload_sha256: string;     // Edge proxy MUST recompute and reject on 1-bit mismatch
  issuer_principal: string;         // "issuer:subject:epoch"
  min_epoch: number;                // Bumping epoch instantly revokes all in-flight tickets
  issued_at: string;
  expires_at: string;               // Hard cap: issued_at + <=30 seconds
  quorum: ThresholdWitnessQuorum;
}
```

---

## 3. Cross-Repo Boundary Matrix

| Repo / Component | Owns in Target Architecture | Explicitly Does NOT Own | Consumed By |
|---|---|---|---|
| **`bayleafwalker/vuoro`** | `EffectGrant` / `Decision` causal policy rules, Stateless Capability Minter, `ThresholdWitnessQuorum` verification, `DigestBoundTicket` minting, Digest-Enforcing Edge Proxy at Protected Horizon, monotonic `issuer:subject:epoch` revocation | Harness tool loops, LLM context storage, central secret vaulting (OpenBao remains provisioned for legacy edge unsealing only) | `vuoro-cloud`, `sovite`, `lanectl`, `sprintctl` |
| **`bayleafwalker/sovite`** | Zero-Authority Harness runtime posture, transparent MCP tool-boundary taint shim, opaque untrusted-read handles, `UnsignedEffectProposal` emission, Phase 0 MCP shim experiment | Policy quorum decisions, final credential unsealing, cross-org identity federation | Native harnesses (Codex, Claude, Ollama), operator console |
| **`bayleafwalker/hostproto-semantics`** | Canonical JSON Schemas for `CausalNode`, `TaintLabel`, `DeclassificationWitness`, `UnsignedEffectProposal`; MCP & A2A wire carriage extensions; CID handoff semantics | Runtime policy enforcement, cryptographic key custody, durable storage | `vuoro`, `sovite`, `auditctl`, MCP/A2A adapters |
| **`bayleafwalker/auditctl`** | Offline-verifiable Causal DAG Proof Index (SQLite + NDJSON), cryptographic proof-path verifier (`auditctl verify-proof`), witness receipt ingestion | Live execution gating, ticket minting, secret custody | Operators, CI qualification gates, `vuoro` EvidenceSet |
| **`vuoro-cloud` / `lanectl` / `sprintctl`** | Consume `CausalNode` CIDs and `DigestBoundTicket` receipts over existing MCP/A2A contracts; **zero new repo-specific authz layer needed** | Separate session RBAC or credential proxies | Estate workflows |

---

## 4. Phased Migration Plan

| Phase | Horizon | Scope | Exit / Kill Gate |
|---|---|---|---|
| **Phase 0: MCP Shim Experiment** | Weeks 1–2 | Build ~300-line MCP Causal-Taint & Digest-Ticket Shim in `sovite` + `hostproto-semantics` schemas + stateless witness in `vuoro`. Test 20 real two-harness tasks (10 benign, 10 indirect prompt-injection confused-deputy attacks). | **Pass**: 10/10 attacks blocked, <=2/10 benign manual declassifications, <150 ms median write overhead. **Kill/Pivot**: >=1 injected write executes or >40% benign taint stalls. |
| **Phase 1: Causal Wire Freeze** | Weeks 3–4 | Land draft-2020-12 JSON Schemas in `hostproto-semantics/schemas/causal/`; extend `intent.schema.json`, `observation.schema.json`, `receipt.schema.json` with optional `causal_cid` and `taint_labels`. | Conformance vectors pass across Python, Go, and TypeScript validators. |
| **Phase 2: Digest-Enforcing Edge & Zero-Auth Harnesses** | Weeks 5–8 | Deploy stateless `DigestBoundTicket` minter + Digest-Enforcing Edge Proxy in `vuoro` Protected Horizon; flip `sovite` harnesses to zero ambient write credentials; wire `issuer:subject:epoch` instant revocation. | All VU-K06/VU-K07 acceptance tests pass + 1-bit payload mutation test fails closed 100%. |
| **Phase 3: Offline Proof Index** | Weeks 9–10 | Extend `auditctl` SQLite/NDJSON with `causal_nodes` and `witness_receipts` tables + `auditctl verify-proof <effect_cid>` offline verifier. | Fresh machine with only NDJSON shards + public keys verifies full causal chain in <50 ms. |
| **Phase 4: Brokerless Threshold Quorum (MPC/FROST)** | Weeks 11–16 | Replace single-box edge unsealing with 2-of-3 / 3-of-3 `ThresholdWitnessQuorum` (harness attestor + stateless policy witness + hardware/passkey or shadow verifier). | Single-node compromise drill yields zero usable credentials or forged tickets. |
