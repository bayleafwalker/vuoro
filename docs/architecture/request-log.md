# Request log

`vuoro-service serve` writes one JSON line to stdout for each request under
`/api/` and `/internal/`, on both transports, also when the request is refused.
Health probes are not logged. The access log of the HTTP server is unchanged.

```json
{"event":"vuoro.request","time":"2026-12-25T10:00:00.000+00:00","route":"/api/invoke/v1","operation":"work.item.list-v1","status":200,"identified":true,"principal":"issuer:subject:1","client":{"proven":"client-1","stated":{"name":"vuoro-client","version":"0.3.0"}}}
```

| Field | Meaning |
| --- | --- |
| `route` | The route template; `null` when no route was reached, such as for an unknown path or a body over the limit. |
| `operation` | The operation a well-formed request names, if the active catalog has it; `work.proof.read-v1` for a well-formed work-proof request. Else `null`: an unknown name is not repeated. |
| `status` | The HTTP status; 500 for an unhandled error; `null` when the request ended without a response. |
| `identified` | Whether the identity resolver accepted the caller. |
| `principal` | The opaque principal id the resolver verified; `null` when there is none. |
| `client.proven` | The OAuth client id the resolver verified; `null` for credentials without one. |
| `client.stated` | Name and version from the `User-Agent` header. **The client says this itself and nothing checks it:** it can be any text of that form, up to 64 and 32 characters. `null` when the header is missing, repeated or not in the form `name/version`. |

The service writes no credential, argument, payload, request id, repository,
actor name or network address to a line. The one text it takes from the client is
`client.stated`, so a client must not put a secret in its `User-Agent`.

The service resolves an identity only when it handles an invocation that got as
far as authorization. The handshake and the catalogs need none, and a call that is
refused earlier, for example for a stale catalog revision, has none either. These
lines have `identified: false`.

## Count callers

Every request belongs to one group. Lines with `identified: false`, or without a
stated client, are the unexplained ones.

```sh
jq -R -r 'fromjson? | select(.event? == "vuoro.request")
  | [(if .identified then .principal // "no principal id" else "unexplained" end),
     .client.proven // "-",
     (if .client.stated then "\(.client.stated.name)/\(.client.stated.version)" else "unexplained" end)]
  | @tsv' service.log | sort | uniq -c
```

A gateway in front of the service may replace the `User-Agent`. The stated client
is then the gateway, and only `client.proven` tells its callers apart.
