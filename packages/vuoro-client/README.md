# Vuoro client

Transport-only Python client for Vuoro governed-work services. The project
overview and architecture documentation live in the repository root.

## Strict transport

`vuoro-client[strict]` adds `vuoro_client.strict.StrictVuoroClient`. It binds
every call to the catalog read by `discover()`, sends each call once, and
reports a failure as `StrictCallError` with a classification.

```python
async with StrictVuoroClient(load_strict_profile(path), resolve_credential) as client:
    await client.discover()
    result = await client.invoke("work.item.list-v1", {}, repo_id="example")
```

See `docs/architecture/strict-transport.md` in the repository.
