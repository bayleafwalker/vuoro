# Vuoro Evolution Spec: Exact-Diff Capability Minting, Threshold Quorum & Digest-Enforcing Protected Horizon

Target Repo: `bayleafwalker/vuoro`  
Recommended Target Path: `docs/plans/2026-12-25-causal-authz-estate-evolution.md`  
Status: **Draft PR Spec** · Builds on: `docs/direction/2026-10-15-product-direction.md`, `docs/architecture/grant-and-identity-enforcement.md`, `docs/architecture/run-scoped-delegation.md`, `docs/architecture/effect-attempt-composition.md`, `docs/plans/2026-10-03-resource-authority-contract.md`  
Companion: [Estate master architecture](../direction/2026-12-25-causal-authz-master-architecture.md)

---

## 1. Architectural Decision Record (ADR)

### Context
`docs/direction/2026-10-15-product-direction.md` establishes **Coordination without custody** and provisions Authentik OIDC, OpenBao, Cedar/OPA, and WIMSE while reserving `EffectGrant`, `Decision`, and the digest-bound **Protected Horizon Executor** as Vuoro-owned contracts. `docs/architecture/grant-and-identity-enforcement.md` (VU-K06 / VU-K07) already enforces that a public proposal cannot authorize its own effect and that a run's principal cannot approve itself under any epoch.

However, `docs/architecture/run-scoped-delegation.md` still hands delegated run credentials to a session launcher. If an agent session reads untrusted external data and suffers indirect prompt injection, a valid run-scoped credential lets the hijacked session execute unauthorized writes that pass RBAC, OIDC, and audit checks.

### Decision
Vuoro evolves its authority contract (`EffectGrant`, `Decision`) and Protected Horizon Executor to enforce **four invariants**:
1. **Zero-Write Run Authority**: `work.run.register-v1` no longer issues ambient write credentials to sessions. Harnesses emit `UnsignedEffectProposal` envelopes anchored to a `CausalNode` DAG.
2. **One-Shot Exact-Diff Capability Minting**: A stateless **Capability Minter** evaluates the concrete proposed diff and taint lineage against current `EffectGrant` policy and mints a single-use, <=30s `DigestBoundTicket` bound to `exact_payload_sha256`.
3. **Brokerless Threshold-Signed Effects**: High-impact effects require a `ThresholdWitnessQuorum` (2-of-2 standard, 2-of-3 elevated, 3-of-3 critical) across non-colluding witnesses, eliminating any central credential-broker god-box.
4. **Epoch-Anchored Instant Revocation**: Every ticket binds to `min_epoch` from Vuoro's existing `issuer:subject:epoch` principal contract (`docs/plans/2026-10-03-resource-authority-contract.md`). Bumping the epoch immediately invalidates all in-flight proposals and tickets without a central revocation list lookup.

---

## 2. Component Design inside `vuoro`

### 2.1 Stateless Causal Policy Witness & Capability Minter
Replaces long-lived run-scoped write delegations with a pure verification pipeline:
1. **DAG Integrity Check**: Verify `proposal.causal_head_cid` reaches a human-signed `intent_root` node with valid Ed25519/ES256 signatures on every edge.
2. **Separation-of-Duties Check (VU-K06)**: Reject if `proposal.proposer_principal` matches any `Decision` approver or witness principal under any epoch.
3. **Control-Plane Taint Gate**: Inspect `proposal.control_plane_taints`. If any entry has `tainted: true` without a valid `declassification_cid` whose `clean_value_sha256` matches the exact `control_plane_params` value at `field_path`, **fail closed** with `ERR_TAINTED_CONTROL_PLANE` and emit a durable refusal `Decision`.
4. **EffectGrant Scope Check**: Verify `target_edge`, `operation`, and `exact_payload_sha256` fall inside an active, non-inhibited `EffectGrant` at current `epoch`.
5. **Mint Ticket**: Emit `DigestBoundTicket` (`expires_at <= issued_at + 30s`, single-use UUIDv7 `ticket_id`).

### 2.2 Brokerless Threshold Witness Quorum (`ThresholdWitnessQuorum`)
| Policy Tier | Required Quorum | Participating Witnesses | Use Case |
|---|---|---|---|
| `standard_2of2` | 2-of-2 | `harness_taint_attestor` + `causal_policy_witness` | Routine clean-taint repo writes, low-blast-radius API calls |
| `elevated_2of3` | 2-of-3 | Above + (`human_cosigner` OR `shadow_verifier`) | Tainted-to-declassified writes, schema/infra changes |
| `critical_3of3` | 3-of-3 | `harness_taint_attestor` + `causal_policy_witness` + `human_cosigner` (passkey/YubiKey) | Production deployments, irreversible migrations, external financial/DNS writes |

*Phase 2* implements multi-signature verification over canonical `(proposal_cid || exact_payload_sha256 || epoch)`. *Phase 4* upgrades witness signing to FROST/MPC threshold key shares so legacy secrets or target signing keys never assemble in any single process's memory.

### 2.3 Digest-Enforcing Edge Proxy (Legacy Bearer-Token Adapter)
Because external SaaS APIs (GitHub, Gridle/Elisa, cloud APIs) only accept static bearer tokens or OAuth2 access tokens:
- Lives strictly inside the **Protected Horizon** (customer-controlled LAN/enclave; no public-initiated ingress).
- Holds an ephemeral single-use ticket nonce cache (30s sliding window) and live `min_epoch` watermark.
- On incoming `(UnsignedEffectProposal, DigestBoundTicket)`:
  1. Recomputes `SHA-256(canonical_json(outbound_request))` independently from the bytes it is about to send.
  2. Verifies `recomputed == ticket.exact_payload_sha256`, `now <= ticket.expires_at`, `ticket.min_epoch >= current_epoch`, `ticket_id` unseen, and `ticket.quorum` valid.
  3. Only then unseals the legacy bearer credential (from local OpenBao / enclave / Phase 4 MPC unsealer), injects the `Authorization` header, forwards the exact bytes, and emits a signed `effect_receipt` `CausalNode`.
- **1-Bit Mutation Guarantee**: If any intermediary alters a single byte of URL, header, recipient, or body, the edge proxy drops the call and records an `ERR_DIGEST_MISMATCH` refusal receipt.

---

## 3. Concrete Repo Touchpoints

- `docs/direction/2026-10-15-product-direction.md`: Add narrow amendment clarifying that OpenBao is restricted to Protected Horizon edge unsealing and never backs a session-facing cred-broker.
- `docs/architecture/run-scoped-delegation.md`: Deprecate ambient write tokens in `work.run.register-v1`; specify read-only run identity + `UnsignedEffectProposal` submission.
- `docs/architecture/grant-and-identity-enforcement.md`: Add error codes `ERR_TAINTED_CONTROL_PLANE`, `ERR_QUORUM_INCOMPLETE`, `ERR_DIGEST_MISMATCH`, `ERR_TICKET_EXPIRED`, `ERR_TICKET_REPLAYED`, `ERR_EPOCH_REVOKED`.
- `packages/vuoro-service/`: Add stateless `causal_minter` module, `edge_proxy` verifier, and conformance tests under `packages/vuoro-service/tests/conformance/test_causal_ticket_enforcement.py`.

---

## 4. Acceptance & Conformance Tests
1. **Confused-Deputy Block**: Valid session + valid `EffectGrant` + tainted `control_plane_params.branch` without `DeclassificationWitness` => rejected with `ERR_TAINTED_CONTROL_PLANE`.
2. **1-Bit Payload Tamper**: Valid `DigestBoundTicket` with 1-character change in request body => edge proxy rejects with `ERR_DIGEST_MISMATCH`.
3. **Replay & Expiry**: Re-submitting a redeemed `ticket_id` => `ERR_TICKET_REPLAYED`; submitting at `issued_at + 31s` => `ERR_TICKET_EXPIRED`.
4. **Instant Epoch Kill**: Bumping `issuer:subject:epoch` from `N` to `N+1` immediately rejects all previously minted tickets at epoch `N` with `ERR_EPOCH_REVOKED`.
5. **VU-K06 Self-Approval Guard**: Proposer signing its own witness attestation => `ERR_SELF_WITNESS_FORBIDDEN`.
