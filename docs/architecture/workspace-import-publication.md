---
doc_id: vuoro-workspace-import-publication
title: Workspace portable import publication invariants
purpose: explanation
lifecycle: draft
effective: 2026-10-17
subjects: [knowledge-workspace]
related: [vuoro-knowledge-workspace-phase0]
---

# Portable import and publication

The workspace owner preserves publication state when importing format-v1 bundles.
An approved revision pointer must name an approved revision in that item; an
approved artifact pointer must name a ready, approved version in that artifact.
A supplied pointer cannot promote a draft or unreviewed object. Markdown revision
bytes must decode as UTF-8 as well as match their checksum. These checks happen
before import starts database or object-store writes.

Approved search checks both the pointer and referenced state. This also excludes
drafts from reader results when a legacy inconsistent pointer is already stored.
Contributor working search retains draft visibility.

A version whose bytes were missing at export is imported as the ready version it
was, with its checksum, review and approved pointer, and no stored object.
Download answers `object-missing`, reconcile lists it, and the next export
repeats the `missing` entry. Restoring bytes that match the checksum makes it
downloadable again. Its media type is normalized, and types outside the
allow-list are stored as `application/octet-stream`. Restored bytes that
contradict the recorded type are served as `application/octet-stream`.

The PostgreSQL regressions are in
`packages/vuoro-workspace/tests/test_workspace_hardening.py`; the test context is
`verification/contexts/workspace-import-publication.json`. They establish bounded
preflight refusal and reader projection behavior. They do not establish deployed
migration, concurrent bundle-directory mutation safety, recovery on arbitrary
object stores, or a completed independent-user workflow. Import remains
administrator-only and does not grant effect authority or settle work.
