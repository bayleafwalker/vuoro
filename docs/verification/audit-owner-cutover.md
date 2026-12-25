# Audit consumer cutover: auditctl 0.3.1 to 0.4.0 and back

2026-12-25, auditctl#2740 (EC-07). Released wheels of both versions, the service's
own `/v1` route built from this tree, one PostgreSQL 16 database, synthetic data.
The lines came from `auditctl add` of both versions. This is not a cutover of a
running service.

Run by `packages/vuoro-service/tests/conformance/test_audit_owner_cutover.py`, in
CI too. The audit schema is created by 0.3.1 and never migrated.

| Step | Service has | Result |
| --- | --- | --- |
| Submit a line of `auditctl add`, from either version | 0.3.1 | 422 `schema-validation-failed`, nothing stored |
| Submit it without `resolved_context` | 0.3.1 | Stored |
| **Cutover.** Read the old record | 0.4.0 | The same record, member for member |
| Send the old line again, now with `resolved_context` | 0.4.0 | The original receipt, marked duplicate |
| Submit the next line as written | 0.4.0 | Stored; no `resolved_context` or local path in the row or the page |
| **Rollback.** Read both, submit the next line without `resolved_context` | 0.3.1 | Both returned, third stored, earlier rows unchanged |
| **Second cutover.** Read all, submit the next line | 0.4.0 | Three returned in order, fourth stored |

## What the way back cannot return

Tested for two records that 0.4.0 stores and the result schema of 0.3.1 refuses:

- a record of class `decision`;
- a record with an empty `detail`, as `auditctl add --detail ""` writes it.

0.3.1 answers 500 `adapter-result-invalid` for every page that holds one. Pages
before and after it work, and so does its receipt. The row does not change, and
0.4.0 returns it again. Look for both before going back:

```sql
SELECT ingest_offset, event_id FROM audit.ingest_observation
WHERE record_class = 'decision' OR payload->>'detail' = '';
```

## When the answer is lost

With the connection lost after the commit, 0.4.0 answers 503
`audit-database-unavailable` and the record is stored. The error table classifies
this as an unknown effect. The same line sent again returns the receipt.

## Not tested

A consumer other than this service, several producers at once, and a real ledger.
