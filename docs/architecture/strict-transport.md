---
doc_id: vuoro-strict-transport
title: Strict transport
purpose: explanation
lifecycle: proposed
effective: 2026-12-24
subjects: [estate-enablement]
---
# Strict transport

The strict transport is a second way to call the operations of a Vuoro service.
Every invocation names the exact revision of the catalog the caller read. A call
without it, or with another one, is refused before anything else happens. The
`/v1` routes ([protocol-v1.md](protocol-v1.md)) are unchanged and stay the default.

| | |
|---|---|
| Contract | `vuoro-service/strict-transport/v1`, source in `packages/vuoro-service/contracts` |
| Routes | `GET /api/strict/v1/handshake`, `GET /api/strict/v1/catalog`, `POST /api/strict/v1/invoke` |
| Header | `X-Vuoro-Client-Protocol: 2` on all three |
| Server switch | `VUORO_STRICT_TRANSPORT_ENABLED=true`; the default is `false` |
| Client | `vuoro_client.strict.StrictVuoroClient`, extra `strict` |

**Name.** The [mandatory catalog plan](../plans/2026-10-04-mandatory-catalog-profile.md)
called this `invocation/v2`. That name and its routes were later used for
another protocol and retired, and tests keep them unused. "Strict transport"
says what differs, and its own numbering starts at 1. The client protocol number
is 2, as planned: `/v1` clients send 1.

**Off by default.** The routes offer the same operations to the same identities
as `/v1`, but a deployed service that starts to answer on new paths exposes more
than before. The switch decides only whether the routes exist. It does not
weaken the revision check, change a catalog or change `/v1`. Neither the `/v1`
handshake nor `/openapi.json` mentions the routes.

## Order of refusal

The first fault is reported.

| Fault | Status | Code |
|---|---|---|
| Body too large | 413 | `request-too-large` |
| Body is not JSON, or members outside the contract | 400 | `invalid-invocation-envelope` |
| Too many calls, if the deployment has a rate limit | 429 | `rate-limit-exceeded` |
| Wrong client protocol or envelope schema | 400 | `client-protocol-incompatible` |
| Revision missing, null or empty | 400 | `catalog-revision-required` |
| Revision is not 64 lower-case hexadecimal characters | 400 | `catalog-revision-invalid` |
| Revision of another catalog | 409 | `stale-catalog` |
| Operation not in the catalog | 404 | `unknown-operation` |

Only then come identity, one-use proof, authority, arguments, idempotency and
the owner, in the same code as for `/v1`. A credential in a refused call is not
spent. The result carries the current revision, so that the caller can see that
it changed; it is not permission to resend.

An owner can choose a status that the contract does not list. It becomes 409 if
it says that nothing happened, and otherwise, as for 408, 500. The owner's code
is kept.

The [limits](#limits) apply to a result after the owner has produced it. One that
breaks them is `adapter-result-invalid` with status 500, and a write has then
already happened. The same holds for a refusal whose code cannot be carried.
Dates, tuples and similar values become the JSON that `/v1` makes of them.

## Revision

The revision is SHA-256 over `vuoro-strict-catalog/v1`, a zero byte and the
canonical JSON (RFC 8785) of the transport profile and the sorted operations,
resource kinds and observation transports. It does not depend on load order,
process or host, and it differs from the `/v1` revision. It is fixed when the
application is created.

Numbers beyond 2^53 - 1 are refused in both directions, because many JSON
readers round them. Exact larger integers are decimal strings. A bound beyond
that range in an operation's schema (`maximum`, `minimum`, their exclusive forms,
and lengths and counts such as `maxLength`) is served as the last number in the
range, which accepts the same documents. Any other such number, for example
under `const`, stops the service at start.

## Binding to the route

An envelope of one transport is not valid on the other. An edge proof signs
the path, so a proof for one route is refused on the other and not spent.
Budget dispatch assertions are accepted only on `/v1`.

A static bearer token, or a gateway assertion used without an edge proof, names
no route. It authenticates the caller on both transports. Binding it needs a
route claim from the issuer.

## Client

- `discover()` reads the handshake and the catalog. `invoke()` before it is refused locally.
- One call sends one request. There is no retry, redirect, refresh or use of `/v1`.
- After `stale-catalog` the client forgets its catalog. The caller has to call
  `discover()` and decide again, since the new catalog can describe another operation.
- `StrictCallError.classification` holds category, effect and retry guidance from
  `vuoro-contracts`. When a write may have happened, `effect` is `unknown` and
  `retry` is `reconcile-first`, or `resend-same-key` if a key protects the call.
  This covers timeouts, lost connections, proxy pages and responses that do not
  satisfy the contract.
- The deadline ends the wait. Neither it nor cancellation undoes a sent request,
  and neither sends anything more. Cancellation raises `asyncio.CancelledError`,
  which has no classification: treat a cancelled write as an unknown effect.
- `discover()` refuses a catalog with an invalid schema, a reference that leaves
  its schema, or a schema that applies itself to the same value. Nothing is
  fetched for a reference. Operations that need schema features the client lacks
  are not checked; calling them is refused.
- Schemas are evaluated in the caller's process, outside the deadline. A service
  can send one that takes very long, so select only services you trust.
- Errors are not chained to those of the HTTP library, because these hold the
  request and with it the credential.
- A `vuoro-client-profile/v2` document with `"transport": "strict-transport/v1"`
  selects this client. Each client refuses the other's profile.

## When the caller goes away

The service does not watch the connection. A handler that has started runs to
its end when the caller disconnects, and its result is discarded. A write
therefore takes effect as if it had been answered. This is the same on `/v1`.
Only the end of the process stops a handler; what the owner has committed by then stays.

## Limits

- A body holds at most 100,000 JSON values and 64 levels of nesting. This applies
  to requests, results and the catalog. A request beyond it is refused before the
  owner; a result beyond it is found only afterwards, so an operation that can
  return more needs pages.
- Request and response bodies end at 4 MiB. Larger artifacts need `/v1` or a transfer by reference.
- Events are read through the catalog's snapshot and change operations. The
  client has no helper for them.
- Operations that exist only on the strict transport, and required authorities
  as a list, are not part of version 1.

## Changing the contract

Edit `packages/vuoro-service/contracts`, run
`scripts/contracts/generate_service.py --write` with the toolchain from
`tools/contracts/USAGE.md`, and update the reviewed digests in
`strict_transport.py` and `vuoro_client/strict.py`. CI compares the committed
output with a new generation and checks `contract-support.json`, which lists no
release yet. After the first release, record it there and remove
`--first-release` from the workflow.
