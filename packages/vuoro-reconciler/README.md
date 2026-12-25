# vuoro-reconciler

The trusted-side executor for E3 (agentops#2467) effect intents. It is the
only thing in the E2/E3 design that applies a diff, signs a commit or opens
a pull request: `packages/vuoro-mcp-edge`'s `propose_effect` only records a
proposal and has no credential and no route to this package (see
`vuoro_mcp_edge.effect_tools`'s module docstring and
`docs/plans/2026-09-26-e2-e3-shared-contract.md` section 7).

## Acceptance (TS-16)

A cloud caller never applies an effect; it only queues one. `propose_effect`
records an intent in state `proposed`, and `proposed -> accepted` is done
only on the trusted side, by an actor that is never the proposing principal
and never reachable through any edge/MCP tool:

- **Operator (default).** `vuoro-reconciler accept <intent_id> --operator
  <subject> --intent-source module:factory` shows the intent and its diff,
  asks for confirmation, and records `{kind: "operator", subject}`.
  `vuoro-reconciler reject <intent_id> ... --reason <text>` records a
  rejection. Accepting as the proposer is refused, also after the
  proposer's principal was reissued under a new epoch.
- **Auto-accept policy (opt-in, off by default).** `AutoAcceptConfig(path)`
  reads a trusted-side JSON file passed explicitly -- never the environment,
  never a cloud-callable tool:
  `{version, policies: [{id, enabled, workspace_id, repository?,
  effect_kinds: [...], path_globs?}]}`. A missing or empty file means off.
  `Reconciler(auto_accept=...)` re-reads the file and evaluates it at the
  start of each `run_once`, and re-reads it before acting on a policy
  acceptance, so withdrawing a policy needs no restart. While the file is
  missing, empty or not valid, nothing is auto-accepted and policy
  acceptances are `deferred` (`policy-config-unreadable`). This has no time
  limit: `max_lookup_deferral_seconds` covers forge lookups only, so alert on
  repeated `deferred` outcomes. To withdraw a policy for good, disable or
  remove it in a valid file; `{"version": 4, "policies": []}` withdraws them
  all, while `{}` is not valid. Deleting the file only suspends its acceptances,
  and restoring the same bytes makes them usable again. It records `{kind: "policy", policy_id,
  version, scope, config_digest}` as the acceptor.

### Trust assumption

Acceptance authority is **whoever holds the `IntentSource` credentials on
the trusted side**. `--operator` is a self-asserted subject: it is recorded
for attribution (`Vuoro-Accepted-By: operator:<subject>`) and compared
against `proposer_principal` so a proposer cannot accept its own intent
under its own name, but nothing in this package authenticates it. Keep the
`IntentSource` credentials (and the auto-accept config file) where only
operators can reach them.

The CLI shows every proposer-supplied field with non-printable characters
escaped visibly (`\x1b`, `\x0d`, `\u202e`, ...), so ESC/CR sequences or
bidi overrides cannot hide or reorder diff lines; the edge also refuses
them in `title` and `rationale`.

A `PolicyAcceptor` is honoured only if it still matches the config the
reconciler is running with: the policy exists and is enabled, and the
recorded version, config digest and scope are current. Each policy must
name a `repository` or `path_globs` (or both).

## Git isolation

Every git command runs through `gitenv.run_git`: `GIT_CONFIG_GLOBAL=/dev/null`,
`GIT_CONFIG_NOSYSTEM=1`, `GIT_ATTR_NOSYSTEM=1`, a fresh empty `HOME` and
`XDG_CONFIG_HOME`, and no inherited `GIT_*`, `GNUPGHOME` or `SSH_AUTH_SOCK`.
Signing configuration reaches git only through the explicit `SigningKey`
(its `env` carries e.g. `GNUPGHOME`, and may not set `GIT_*`). Ambient
filter drivers, hooks, attribute files, aliases and credential helpers
therefore never apply to a proposer's diff. Git control files
(`.gitattributes`, `.gitmodules`, `.mailmap`, `.gitignore`, any other
`.git*` name, `info/attributes`-style paths) are refused before the diff is
applied and again on the staged result, whatever the path allowlist says.

Binary content is refused three times over, because a `GIT binary patch`
literal is base85 (no NUL) and a base-commit attribute such as `*.md diff`
makes git's own binary detection say "text":

1. before applying, any NUL byte or binary-patch line (`GIT binary patch`,
   `literal `, `delta `, `Binary files `) in the patch text;
2. before applying, any hunk that `git apply --numstat`, parsing the patch
   outside the checkout, reports as binary (git apply has no switch to
   turn binary support off, so a binary hunk simply never reaches it);
3. after applying, any staged blob containing NUL, a C0/C1 control
   character other than tab, LF and the CR of a CRLF line ending, DEL, or
   invalid UTF-8. Blobs are read by their staged object id through one
   `git cat-file --batch`, never by path; a missing object is a refusal.

Paths git could read as something other than a file name are refused
before and after applying: any `:` (revision or pathspec syntax --
`:0:docs/readme.md` is stage 0 of another file) and a leading `-`. Every
other proposer value that reaches git's argv is a validated object id
(`base_commit`), a ref-safe intent id, a file (the commit message), or
comes after `--` / `--end-of-options`.

The accept/reject view frames proposer text: a header and footer line,
every rationale line prefixed `| `, every diff line prefixed `> `, and
single-line fields with newlines escaped, so proposer text cannot produce a
frame line. Backslashes are shown as `\\`, so the text `\x1b` cannot pass
for an escaped ESC.

## What it does

1. Applies auto-accept (if configured) to `poll_proposed()`, then polls
   accepted intents through the `IntentSource` protocol. An accepted intent
   without an acceptor, or accepted by its own proposer, is refused.
2. Clones the intent's repository (with `core.hooksPath=/dev/null`) at a
   clean checkout of `base_commit` and applies `unified_diff`. A diff that
   does not apply cleanly is refused before anything is committed.
3. Re-validates what the diff actually changed against the reconciler's
   own `DiffPolicy` (binary, mode changes including new executable files,
   symlinks, submodules, deletes outside the path allowlist, CI workflow
   and protected paths), and a policy acceptor's recorded scope -- it does
   not trust the edge's validation.
4. Commits the result, signed by the reconciler's own key and committer
   identity (SSH or GPG, injected at runtime -- this package never mints or
   stores one), with trailers `Vuoro-Run: <run_id>`, `Vuoro-Intent:
   <intent_id>` and `Vuoro-Accepted-By: operator:<subject>` or
   `policy:<id>@<version>`.
5. Pushes a new branch and opens a pull request through the `ProviderClient`
   protocol, restricted to a repository allowlist. It never merges and
   never pushes a protected or default branch. A re-run that finds
   `vuoro-effect/<intent_id>` already carrying the same change is success.
   Crash recovery (M2-3): the forge's branch and its PR (any state) are
   the recovery key, adopted only once verified as this intent's own: the
   branch tip must be signed by the reconciler's key and record the same
   tree, parents, message and trailers; a PR must target the default
   branch with that commit as head. So a restart after the push, after the
   PR, or before `applied` was recorded yields one branch, one PR and one
   `applied`; a PR merged meanwhile is `applied` (after a squash or rebase
   merge with the branch deleted, the PR head is fetched from the forge's
   PR head ref and verified; with the branch kept, the recorded commit is
   the branch commit, not the squash commit), one closed unmerged is
   `failed: pull-request-closed`, and
   anything else found is `branch-exists-with-different-change` or
   `pull-request-mismatch`. The push is atomic create-only: a consumer
   that loses the branch or PR race records nothing and returns
   `duplicate`. A revoked forge credential fails the intent with
   `provider-credential-rejected` (default branch untouched, other intents
   continue); any other lookup failure returns `deferred`
   (`provider-lookup-failed`) without recording, with a warning naming the
   intent and exception type, so the next poll retries. It is recorded
   `failed: provider-lookup-failed` only after `max_lookup_deferral_seconds`
   (default 30 min) since its first deferral AND when another intent on the
   same repository looked up fine in the same poll, so a forge-wide outage
   only defers. Deployment shape: one long-lived process polling
   repeatedly (the first-deferral time is in memory); a process restarted
   for every poll never reaches the bound, so its caller must alert on
   repeated `deferred` outcomes. A PR is only ever looked up from the
   repository's own branches (never a fork's), and a closed PR counts as
   `pull-request-closed` only if its head is the reconciler's own commit.
   Signatures are tied to the configured key: the OpenPGP signer
   fingerprint/key id (a long key id or full fingerprint is required), or
   the SSH key fingerprint plus signer principal (`committer_email`).
   `report_applied` must be idempotent for the same sha and PR URL.
   Work whose current Release needs independent checks is refused before each push
   and pull request (`independent-checks-unsupported`). What an earlier run already
   pushed or opened stays, and needs closing by hand.
6. Reports the outcome (`applied` with its acceptor, or `failed`) back
   through `IntentSource`. One intent's failure (checkout, apply, policy,
   commit, push, PR) is recorded and the others continue.

## Location independence

Where this package runs (a pod in a new `vuoro-effects` namespace, per the
pending trusted-service-boundary design) is not decided here. This package
takes its `IntentSource`, `ProviderClient` and signing key as constructor
arguments and makes no assumption about its deployment: no Kubernetes
manifest, no credential material and no network call to a real provider
lives in this repository.

### Protected check execution and native capture

`verify` uses the same artifact checks as the trusted reconciler, without
signing, publication or acceptance. Supply a trusted runtime factory with the
repository mapping and local diff policy, and a native source authenticated as
the separately scoped verifier. Register its native run first. These checks
establish patch safety/application, not project test success.

```bash
vuoro-reconciler verify "$intent_id" \
  --intent-source trusted_config:verifier_source \
  --validation-runtime trusted_config:validation_runtime \
  --run-id "$verifier_run_id" --receipt-id "$receipt_id" > protected-capture.json
```

A successful command emits `request` and `run_binding`. Preserve that exact
packet, extract each object into its own JSON file, then use the existing native
producer with the verifier's profile:

```bash
sprintctl authority evidence-queue --request request.json --run-binding run-binding.json
sprintctl authority evidence-sync
```

After confirmed delivery, the operator may use the existing `accept` command
with `--verification-run-id` and `--verification-item-id`. Verification and
evidence delivery grant no acceptance. Retry the captured request after unknown
delivery; regenerating a timestamp or chain position is a different request.
An explicit confirmed chain conflict uses the producer's existing correction
procedure. The owner rechecks the current Release at acceptance; a stale capture
can remain evidence while being ineligible to authorize the changed work.

## Q4 protected copy data (source only)

`protected_copy_codec` independently decodes the closed private readout formats
into immutable `ProtectedEffectData` and `AcceptedPageData` values. It checks
canonical bytes, namespace and repository, every frozen envelope and native
receipt, the original challenge/operator/requester joins, and the fixed receipt.
The evidence reference kind is `protected-artifact-verification`; the copied
actual document schema is `protected-effect-evidence-binding/v1`.

These values describe validated **data**. They authenticate no caller, signature,
or source, and confer no approval or execution grant. A future executor must
obtain a fresh independently authenticated private broker read for every effect
and recovery cycle. Public MCP results, files, caller-built dataclasses and
matching hashes cannot replace that transport boundary.

`protected_currentness` accepts only the closed `sprintctl-effect-basis/v1`
RESULT JSON bytes, with strict duplicate/type checks, a 4 MiB raw bound and
a 2 MiB canonical bound. Ordinary key order and whitespace are accepted and
the DTO stores canonical bytes. Protected signed copies and documents retain
exact canonical byte checks. Evidence identity is the native run ID plus item ID;
chain positions are unique within each native run. It compares current full work revision and the selected Release's
own revision independently with the frozen copy. Public proposed, accepted,
rejected and applied states are data. Matching pending/active work returns
`READY` data; blocked defers; done refuses new execution. A missing or changed
basis refuses. The decoder reads no current evidence and never replaces frozen
references. Malformed bytes or inconsistent constructed values produce fixed
metadata refusals with no upstream error detail.

This addition has no transport, credentials, Git, signing, checks, journal,
CLI, runtime activation, or legacy acceptance integration. Discovery cursors
carry ordering positions only: timestamp pagination is not a complete stream;
future readers must restart and deduplicate permanent acceptance IDs.

The copy fixture comes from the qualified D1 PostgreSQL 18 native export →
protected approval → private read-copy route. Fixture provenance is recorded in
`tests/test_protected_copy_codec.py`; hashes validate data integrity, not a fresh
authenticated read or signature attestation. Listed metadata, when supplied,
binds the permanent receipt ID; absent metadata cannot attest that ID.

## Q4 installed protected runtime

The protected runtime composes the private broker reader, native currentness
reader, permanent journal, contained Git/signing authority and protected
provider executor. The preceding copy-data section describes the original
decoder addition; the runtime adds the authenticated transport and execution
boundary. It has a separate fixed entrypoint:

```bash
python -I -B -m vuoro_reconciler.protected_runtime_cli list-accepted PROFILE_ID
python -I -B -m vuoro_reconciler.protected_runtime_cli execute PROFILE_ID ACCEPTANCE_ID
python -I -B -m vuoro_reconciler.protected_runtime_cli install-journal PROFILE_ID
python -I -B -m vuoro_reconciler.protected_runtime_cli rebind-empty-journal PROFILE_ID --expected-old-registry-sha256 OLD_SHA --expected-profile-sha256 PROFILE_SHA --expected-host-id HOST_SHA --operation-id OPERATION_ID
python -I -B -m vuoro_reconciler.protected_runtime_cli journal-rebind-receipt PROFILE_ID OPERATION_ID --expected-profile-sha256 PROFILE_SHA --expected-host-id HOST_SHA
```

Only an installed profile ID selects authority. There are no caller-selected
factories, credential paths or executable overrides. Installation requires
immutable admitted Python/package/tool origins, a nonroot process with zero
capabilities, private regular owner files on an admitted local filesystem,
and an existing delegated empty cgroup root. Registry and runtime profile
digests bind the journal and every contained operation. Journal installation
is explicit and exclusive; startup never repairs, migrates or resets state.
`rebind-empty-journal` is a separate offline maintenance operation for an
already-installed registry/profile update. The protected service must be
stopped and independently verified stopped first. The operation takes the
profile operation lock and journal lock without waiting, refuses an active
marker or any nonzero effect-table count, checks the exact old registry digest,
host ID and current provider-profile digest, and atomically records exact old
and new registry bytes in an immutable receipt while updating journal metadata.
It upgrades an exact v1 catalog or appends to a valid v2 rebind history; it
never rewrites a nonempty journal. The new registry/profile must already be
installed and admitted; this operation does not install them or change the
runtime profile. Supply and record a unique 32-hex operation ID before running
it. If the command result is ambiguous, use `journal-rebind-receipt` with that
ID to resolve the committed result; do not retry with a new ID or reinstall the
journal. Receipt lookup requires the current installed registry to match the
journal. If the registry is already updated but the transaction did not commit,
the old v1 journal will refuse open and lookup will return `UNAVAILABLE`, not
`NOT_FOUND`. That result does not prove the transition absent or authorize a
retry; keep the service stopped and resolve it through a fresh owner review.

Private credential reads and local Git/signing operations start only after
durable active state and containment are established. The signer uses an
existing OpenPGP agent without generating keys, starting an agent, prompting
for a PIN or unlocking a key. Uncertain cleanup retains active state for owner
inspection. The original approved artifact and publication attempt remain
permanently bound; an uncertain transmission is never automatically resent.

`APPLIED` records the original branch and pull-request publication. Merge,
deployment and work completion have their own owners. `UNAVAILABLE` conveys
no publication conclusion; recovery requires the journal and fresh protected
observations. Accepted-page cursors are discovery positions: restart and
deduplicate permanent acceptance IDs rather than treating a page as a complete
stream.

Source and disposable fixtures qualify these contracts. Production profile
installation, broker grants, immutable host packaging and hardware-backed
approval/signing require separate deployment qualification.
