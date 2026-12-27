# vuoro-mcp-edge

The vuoro MCP protocol server. It serves governed tools to hosted runtimes
(claude.ai, Cowork, Routines, cloud sessions) behind the vuoro.cloud gateway,
and reads the sprintctl public-work contract through the runtime shell on
localhost.

Run it from the service image:

```
vuoro-service mcp-serve --port 8081 [--host 0.0.0.0]
```

`mcp-serve` needs this package installed beside `vuoro-service` (the image
installs both). `vuoro-service` does not depend on this package: this package
depends on `vuoro-service`, so the CLI names the app factory as a string for
uvicorn and never imports it itself.

## Request path

```
client --OAuth--> vuoro.cloud gateway --X-Vuoro-Identity + X-Request-Id--> POST /mcp (this server, :8081)
                                                                  |
             same headers + a one-use X-Vuoro-Edge-Proof per call v
                                            POST http://127.0.0.1:8080/api/invoke/v1 (runtime shell)
                                                                  |
                                                                  v
                                                sprintctl work.public.list-v1 / item-v1
```

- **Inbound auth is the gateway assertion and nothing else.** The Ed25519 JWT
  in `X-Vuoro-Identity` is verified with the runtime shell's own verifier and
  trust configuration: issuer, audience, key id, expiry, workspace,
  environment, repository binding and request-id correlation. Its
  authorities must be exactly what the scope table uses (today only
  `work:read`); a broader assertion is refused, not narrowed. A missing or
  invalid assertion gets HTTP 401 with JSON-RPC error `-32001`. The gateway
  owns the OAuth challenge, so this server sends no `WWW-Authenticate`.
- **Each assertion is accepted once.** This server is the assertion's first
  verifier and consumes its `jti` (agentops#2519): the same assertion again
  gets HTTP 401 with JSON-RPC error `-32003`, and a full replay cache refuses
  new assertions with HTTP 503 and `-32004`. The gateway mints a fresh
  assertion per request. While this server's audience is the shell's, it
  also requires the `client_id` and `grant_id` that only the gateway's OAuth
  path mints, so a REST assertion cannot be replayed here. See `docs/architecture/gateway-identity.md`
  ("Replay protection").
- **No credential in this process.** No workspace token, no DSN, no signing
  key. The server refuses to start if any environment variable ends in `_DSN`
  or holds a `vuo_pat_` token.
- **Upstream** is the shell's invoke API with the same assertion and request
  id, a fresh `X-Vuoro-Edge-Proof` on every call (an HMAC under the pod-local
  key over a nonce, the method, path, assertion and exact body; the shell
  accepts each proof once, so one tool call can make several shell calls
  with one assertion while a captured call cannot be replayed),
  `X-Vuoro-Client-Protocol: 1`, the invocation `request_id` set to that
  request id, and `repo_id` set to one repository in the assertion. The
  `list_ready_work`, `describe_work`, `create_task`, `claim_work`, `heartbeat`,
  `report_outcome`, `register_run`, `append_evidence`, `write_session_note`,
  `read_predecessor_context`, `preview_acceptance`, `preview_effect`,
  `read_work_delta`, `make_work_link`, `read_work_link`, `inspect_work_link`,
  `explain_acceptance`, `propose_effect` and `get_effect` tools accept `repo_id`
  in their arguments, as every listed tool does. Omitting it
  selects the only authorized repository, while multiple
  authorized repositories require an explicit selection (`repo-id-required`).
  An unbound assertion is `workspace-unbound`; a selected repository outside
  the assertion is `repo-not-authorized`. All are tool errors before an
  upstream call. The catalog is checked once per process and refetched
  once on `stale-catalog`. Results are never cached, because authorization is
  per caller.

## Tools

| tool | scope | authority | operation | returns |
|---|---|---|---|---|
| `list_ready_work` `{limit?: 1..50 = 50}` | read | `work:read` | `work.public.list-v1` | items with `status == "pending"` and `blocked == false` (sprintctl's ready rule), owner order, each exactly `work_id, title, priority, status, blocked, updated_at`, plus `sprint` (see below) |
| `describe_work` `{work_id: integer >= 1}` | read | `work:read` | `work.public.item-v1` | the item whose `work_id` matches the request (a different one is `upstream-mismatch`), in any status, exactly the six list fields plus `created_at, resolution, blocked_by` (and `sprint`, see below); `blocked_by` names blockers of the same repository, so an item held only by another repository has `blocked` true and an empty `blocked_by` |
| `explain_acceptance` `{intent_id: bounded identifier, repo_id?}` | effect-read and read | `work.effect.get` and `work:read` | effect, Release, Decision and lease owner reads | redacted P1 link explanation, explicit unavailable sources and missing links; authorizes no effect |
| `preview_acceptance` `{intent_id, revision, canonical_intent_digest, artifact_sha256, verification_ref?, repo_id?}` | effect-read and read | `work.effect.get` and `work:read` | `work.effect.acceptance-snapshot-v1` | bounded exact-artifact owner snapshot; authorizes no effect |
| `preview_effect` `{intent_id, repo_id?}` | effect-read and read | `work.effect.get` and `work:read` | `work.effect.preview-v1` | static declared-change counts and receipt indicators; paths and repository string are withheld; authorizes no effect |
| `read_work_delta` `{run_id, item_id, repo_id?, checkpoint?, limit?, cursor?, after_note_id?, after_chain_seq?}` | read | `work:read` | `work.run.continuation-delta-v1` | bounded current owner facts for the explicitly named owned run and item; authorizes no action |
| `make_work_link` `{run_id, item_id, repo_id?}` | read | `work:read` | `work.run.continuation-delta-v1` | canonical `vuoro-work://link/v1/` locator with the selected item, predecessor run and optional owner checkpoint |
| `read_work_link` `{run_id, work_link, repo_id?}` | read | `work:read` | `work.run.continuation-delta-v1` | unchanged continuation delta for the current caller's own successor run; parses locally and never fetches the locator |
| `inspect_work_link` `{work_link, repo_id?}` | read | `work:read` | local canonical decode | predecessor run and item identifiers for successor setup, with owner facts marked `UNKNOWN`; authorizes no action |
| `create_task` `{track_name, title, idempotency_key, sprint_id?, description?, priority?, require_review?, repo_id?}` | task-create | `work:task.create` (and `work:read` without `sprint_id`) | `work.item.create-v1` | `item_id`; `sprint` when `sprint_id` was omitted; `review_release_digest` with `require_review` |

`sprint` is `{id, name}` of the item's sprint, joined from `work.read.items` or
`work.read.item` and `work.read.sprints`. It is omitted if those reads are
unavailable; the rest of the answer is unaffected.

Without `sprint_id`, `create_task` uses the repository's one active sprint:
status `active` and kind `active_sprint`, as sprintctl defines it. Start and end
dates are not consulted. With none or several, nothing is created and the error
(`sprint-id-required`) lists ids and names to choose from. `track_name` takes
any text; the owner creates a missing track.

A retry with the same `idempotency_key` returns the first task. If the active
sprint has changed since, the owner answers `idempotency-conflict` (it names
neither task nor sprint), and the edge then tries other sprints for the stored
result, which cannot create anything for a committed key. The shell accepts 7
calls per assertion, so 5 further sprints are tried: active ones, then closed
ones by latest end date, then the rest. If the task is not among them the answer
is `idempotency-conflict`: the key has already been used, either with other
content or in another sprint. Look for the task first, and do not create it
again with a new key.

The two owner-read tools require a fresh Sprintctl catalog and composition that
advertise these exact operations. An older owner fails closed as unavailable;
the edge does not synthesize snapshots from legacy reads or substitute a local
fallback. These request schemas intentionally require the exact artifact digest
for previews and an explicit item plus the new complete checkpoint shape for
deltas. Existing clients using earlier request shapes must be requalified
against the new catalog and owner composition before use.

For `read_work_delta`, include `repo_id` when the grant covers multiple
repositories. The edge checks it against the current grant and forwards it in
the owner invocation envelope.

`explain_acceptance` appears only when all four required owner operations are
advertised as reads. It uses the caller's assertion for each read, refuses a
stale-catalog retry if the operation becomes a write, and consumes the pinned
`operator-projection` 0.2.5 wheel. Its `status` describes P1 link consistency;
owner authentication, currentness and current authorization remain unknown.
A complete explanation can still report an unavailable Decision-list source
when frozen protected evidence establishes that link. Private intent bytes,
principals, contracts, histories and upstream error messages are redacted.
See [the transport contract](../../docs/plans/acceptance-explanation-v1.md).

The scope table (`TOOL_SCOPES`, `SCOPE_AUTHORITIES` in `server.py`) is the
list of what can be called. A tool without a row is neither listed nor
callable. Adding a tool (E2) means adding a row, a definition and a handler.

**Strict emission.** Every upstream record's key set must equal the
contract's field set exactly. An extra key (for example a leaked
`description`) or a missing one fails the call with `contract-violation`, and
the record does not reach the client. Values are checked too: priority 1..9
or null, the four-value status (a `done` record in the list is a contract
violation), title <= 160 and other strings <= 256 characters. Rejections (`postgres-runtime-unavailable`,
`item-not-found`, `authority-required`, ...), a non-`ok` state, transport
failures and catalog mismatches are all tool errors (`isError: true`,
`structuredContent.error.{code,message}`). None of them is ever reported as an
empty list, so an empty `items` means there is no ready work. Upstream error
text never reaches the client: known codes get messages written in this
package, and any other code becomes `upstream-rejected` with only the code
(<= 64 characters) in `error.upstream_code`. Bad arguments and unknown tools
are tool errors too (`invalid-params`, `unknown-tool`).

## Protocol

One stateless endpoint, `POST /mcp`, answering plain JSON. JSON-RPC errors
(`-32700`, `-32600` for a missing/wrong `jsonrpc` or a batch, `-32601`)
are HTTP 200 with an error body; `ping` returns `{"resultType": "complete"}`.
An error answered before the request `id` is known (or when it is not a
string or integer) omits `id` rather than sending `null`, as the 2026-07-28
schema requires. A request without an `id`
is a notification and a body with no `method` is a client response: both get
202 with no body. HTTP status is used only for 401 (assertion), 400
(unsupported `MCP-Protocol-Version` header: `-32022` with `data.requested`
and `data.supported`; header/body mismatch: `-32020`), 413 (body over
64 KiB), 415 (Content-Type not JSON) and 405 (`GET`, `DELETE`). There is no SSE and no
`Mcp-Session-Id`. Tools carry a `title` and read-only `annotations`. Both
protocol eras work: `initialize` (echoing 2024-11-05, 2025-03-26, 2025-06-18
or 2025-11-25, otherwise
2026-07-28) followed by `notifications/initialized` (202), or `server/discover`
and `tools/call` with no handshake per the 2026-07-28 revision. Mismatches
between `MCP-Protocol-Version`, `Mcp-Method` or `Mcp-Name` and the body are
`-32020`. Every result carries `resultType`, `ttlMs` and `cacheScope`.
`GET /health/live` is an unauthenticated liveness probe.

## Environment

The gateway trust variables are the runtime shell's own, read the same way
(`vuoro_service.composition.load_gateway_assertion_resolver`), so both
processes trust exactly the same things.

| variable | required | meaning |
|---|---|---|
| `VUORO_ENVIRONMENT_NAME` | yes | deployment environment; must match the hosted project binding |
| `VUORO_WORKSPACE_ID` | yes | the workspace ULID the assertion must carry |
| `VUORO_GATEWAY_PUBLIC_KEY_FILE` | yes | the gateway's Ed25519 public key, at the approved mount `/etc/vuoro/identity/gateway-public.pem` |
| `VUORO_GATEWAY_ASSERTION_ISSUER` | yes | expected `iss` |
| `VUORO_GATEWAY_ASSERTION_AUDIENCE` | no, default `vuoro-service` | the shell's expected `aud` |
| `VUORO_EDGE_GATEWAY_ASSERTION_AUDIENCE` | no, default the shell's audience | this server's expected `aud`; set it (in both containers) once the gateway mints a separate MCP audience |
| `VUORO_EDGE_PROOF_KEY_FILE` | yes | must be `/run/vuoro/edge-proof/key`, on a memory-backed `emptyDir` mounted into both this container and the shell's (same UID); set it in both. The first process to start creates the 32-byte key |
| `VUORO_GATEWAY_ASSERTION_KEY_ID` | no, default `gateway-2026-01` | expected `kid` |
| `VUORO_PROJECT_BINDINGS_FILE` | yes in Cloud | must name the approved mount `/etc/vuoro/bindings/bindings.json`; the image's embedded default is not a hosted binding and is refused |
| `VUORO_MCP_UPSTREAM_URL` | no, default `http://127.0.0.1:8080` | runtime shell base URL |
| `VUORO_MCP_UPSTREAM_TIMEOUT_SECONDS` | no, default `5` | upstream request timeout, in (0, 30] |

## Tests

```
uv run --package vuoro-mcp-edge --extra test pytest packages/vuoro-mcp-edge/tests
```

`test_edge_end_to_end.py` runs the edge against the unmodified runtime shell
(`vuoro_service.app.create_app`) over ASGI, so the forwarded assertion goes
through the shell's own verification.
