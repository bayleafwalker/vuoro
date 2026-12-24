---
doc_id: vuoro-knowledge-extension-decisions-2026-12-23
title: Knowledge workspace extension decisions
purpose: proposal
lifecycle: proposed
effective: 2026-12-23
subjects: [knowledge-workspace, knowledge-resolution]
related: [vuoro-product-delivery-plan-2026-10-17, vuoro-knowledge-workspace-composition, vuoro-knowledge-resolution]
---

# Knowledge workspace extension decisions (VU-K05)

This page decides each row of section C2 of the
[product delivery plan](2026-10-17-product-delivery-plan.md) from misses already
on record. Each row except semantic retrieval has a pilot acceptance that runs
as a test. "Not now" means no miss was found, and says what would change that.

State: implemented in source. Nothing here is released, deployed or tried by a
user.

## What the evidence can and cannot show

- **No field use was available to learn from.** That is not evidence that the
  extensions are unnecessary.
- **The 30-question retrieval set** planned in Phase 0 was not found in this
  repository. The only labelled cases are the six in
  `evaluation-cases.json`, over a six-document fixture. They cannot measure
  retrieval quality at all: five results picked at random from six documents
  contain five of the six expected sources on average.
- What remains is the code, the six cases, and the files the estate tracks in
  Git. The counts below come from those, on 2026-12-23. The file-type counts
  cover the published main branches of the estate's 36 public repositories that
  were checked out. Private repositories are not counted.

"0 recorded" below means that none was found in the notes on vuoro#2672 to
#2675, this repository's documents, or a text search of the agentops documents
and session notes. It does not mean that nobody has the need. The
[estate progress record](https://github.com/bayleafwalker/agentops/blob/main/docs/architecture/2026-10-17-estate-roadmap-source-progress.md)
of 2026-10-17 lists the same rows as waiting for a user or a sample.

## Misses found

| Miss | Count | Class | Result |
| --- | --- | --- | --- |
| Workspace search returned no location, although extraction stored headings and pages | 0 of 1 search operations returned one | anchor | fixed: `anchor` on every hit |
| `vuoro-knowledge search` named the title's section, which spans the whole document | 513 of 587 subheadings in this repository's 42 catalogued documents, each searched by its own words | anchor | fixed: 19 of 587; the right section is named for 488, before 15 |
| A `#` comment inside a code block was taken for a heading by the workspace extractor | 9 of 1,629 heading lines, in 5 of 176 Markdown files | anchor | fixed |
| A workspace citation of a Git document could not name a section; the served schema refused the field | 1 of 1 citation schemas | anchor | fixed: optional `section` |
| Search did not say which files it had never read | `vuoro-knowledge`: 122 of 1,094 tracked Markdown files in five public repositories declare a `doc_id`, and 121 of them are read (one has frontmatter that does not parse); the other 973 were omitted without a word | visibility | fixed: `coverage` |
| The same for a workspace file without text, such as a spreadsheet: `index_complete` stayed true | every type without an extractor | visibility | fixed: `artifacts_without_text` |
| The same for a long text: only the first 200,000 characters are searched, and `index_complete` stayed true | every text above the limit | visibility | fixed: `texts_partly_indexed`, and `index_complete` is false |
| An identifier was not found by its words (`evidence home` and `evidence-home`) | 29 of 29 hyphenated subject declarations in this repository | lexical | fixed in `search` |
| An expected source was missing from the top five of keyword search | 1 of 6, over six cases | declared relation, not meaning | none: `resolve` returns it |
| PDF text is not extracted by the service image, which does not install `pypdf` | 4 PDFs tracked, 0 known in a workspace | extraction | open, see below |

The heading lines were counted in vuoro at `cfcfba3`. The declared files were
counted at the commits then checked out: vuoro `339c756a27`, agentops
`7cf7fff539`, kctl `d6ef3d40cb`, sprintctl `7b6b1988bd` and
homelab-analytics `4097261ed5`. `knowledge.toml` declares eight
further files in vuoro.

## Decisions

Alternatives were compared on their documented purpose. None was installed or
measured, because no row had a miss that needed one.

| Row | Decision | Compared with | What would change it |
| --- | --- | --- | --- |
| Approved Git export | **Reuse** the export bundle, committed to any repository, for portability. An export of approved records only is **not now**: it is not supported, and 0 requests are recorded. | a Git or forge writer | A named reviewer who works in Git, and the format they need |
| GitHub source ingestion | **Reuse** `vuoro-knowledge` over a checkout, and cite commit, path and section. Fixed the anchors and the silent omissions. | GitHub App or API sync; managed connectors | A needed repository that the user cannot check out |
| Managed Forgejo adapter | **Not now.** A checkout works the same from any host. 0 requirements recorded. | Forgejo API; GitHub adapter | The same trigger, for a Forgejo-only source |
| Slide and spreadsheet extraction | **Not now.** The public repositories track 0 `.xlsx` and 0 `.pptx`, 1 `.docx` (its Markdown twin is beside it), 31 `.csv` and 3 `.tsv`. CSV and TSV are searched, and are now cited by line. | openpyxl, python-pptx, Tika, Docling, managed extraction | `artifacts_without_text` above 0 for files that people search for |
| Semantic retrieval | **Not now.** 0 of 6 cases failed on meaning. Fixed the lexical miss. | pgvector, pg_trgm, managed vector search | A labelled set on a real corpus with repeated misses that share no words with the source |
| Review reminders | **Reuse** the change feed with `workspace.affected`. No scheduler or message. 0 late reviews recorded. | a scheduler; Sprintctl messages | Affected records that stay unreviewed although a reader polls |
| Item-specific permissions | **Not now.** Use a separate workspace for a separate audience. 0 mixed audiences recorded. | PostgreSQL row security, OpenFGA, SpiceDB | One real record set that needs two audiences and cannot be split |
| Live collaborative editing | **Not now.** Use versioned proposals. 0 conflicts recorded in use. | Yjs, hosted document editors | Measured cost of repeated `stale-base` conflicts |

## Pilot acceptance

Tests without a file name are in
`packages/vuoro-workspace/tests/test_workspace_extensions.py`. "Selected" is
`packages/vuoro-knowledge/tests/test_selected_sources.py`.

| Row | Must hold | Test |
| --- | --- | --- |
| Git export | IDs, versions, states, relations and exact bytes survive a commit and clone. A bundle edited in Git is refused. | `test_a_bundle_survives_a_git_commit_and_clone` |
| GitHub ingestion | Only declared files are read. The rest are counted. A cited section is retrieved at its original commit after the source changed. Nothing is copied into the workspace. | Selected: `test_a_repository_is_not_ingested_by_default_and_the_rest_is_counted`; `test_served_a_git_source_is_cited_by_section_and_stays_exact` |
| Forgejo | The same source from two hosts gives the same catalog. Without a checkout there is no answer. | Selected: `test_the_git_host_does_not_matter_and_access_is_the_checkout` |
| Extraction | A hit names the page, or the line and heading, in the exact version. An unsupported file is counted and downloads unchanged. | `test_search_says_where_in_the_exact_version_the_match_is`, `test_a_paged_document_is_cited_by_page`, `test_unsupported_files_stay_visible_and_exact` |
| Semantic retrieval | None yet. No valid bar exists until there is a labelled set on a real corpus, and none has been made up here. The six cases only guard the current search against change. | Selected: `test_keyword_search_on_the_six_cases_is_unchanged`, which is not an acceptance |
| Reminders | A published change names the source, the affected record and the owner of its authority, once per cursor. A draft reminds nobody. Nothing is rewritten or unpublished. | `test_a_changed_source_is_reported_once_and_rewrites_nothing` |
| Item permissions | A request for one is refused, not ignored. Removal from a workspace closes every way out. | `test_served_an_item_permission_is_refused_not_ignored`; `test_s11_workspace_isolation`; `test_versioned_context_from_retrieval_to_rebuild` |
| Collaboration | The losing edit is still readable, can be merged and approved, and every version is exported with its state. | `test_the_losing_edit_is_recovered_from_the_conflict` |

## Revisions, permissions and failure

- **Git sources.** The revision is the commit and blob. The permission is
  whatever lets the caller read the checkout; Vuoro holds no Git credential and
  mirrors no repository permission. To revoke, remove the checkout: `resolve`
  then reports a required source as blocked, and `recheck` asks for a review. A
  citation in the workspace shows its repository, path and section to every
  member who can read the record, whether or not they can read the repository.
- **Workspace records.** The revision is the exact version id. Membership is
  checked on every call. `anchor` and `artifacts_without_text` use the same
  publication filter as the hits, so a reader is not told about unpublished files.
- **No location** is given as `anchor: null`, when only a title matched or the
  text cannot be placed. It is never estimated.

## Operator support

- `vuoro-knowledge validate --root <checkout>` prints `coverage`: files declared,
  files `undeclared`, and files of an `unsupported_type`. It counts files on
  disk, tracked or not. To add a document, give it a `doc_id` in its
  frontmatter or in `knowledge.toml`.
- For reminders, keep the `workspace.changes` cursor. At each session start,
  call `workspace.affected` for each changed item or artifact, show the records
  with `basis_changed: true`, then store the new cursor. The caller sets the
  frequency. The feed does not report an expiry date that passes; use
  `workspace.context` for that. A Git document never sets `basis_changed`; use
  `vuoro-knowledge get --revision`.
- An export bundle includes drafts and rejected versions, and needs an
  administrator. Do not commit it where its readers may not see those.
- A client that validates results against the old strict schema refuses the new
  fields until it reads the catalog again. Refresh clients when the release is
  deployed, and check one search from each kind of client.
- Counting partly searched texts runs on every search. On a local PostgreSQL 16 a
  whole search took 0.25 s with 200 texts of about 350,000 characters, and 0.56 s
  with 3,000 small items added. Larger workspaces are not measured.
- There is no migration and nothing to rebuild. After a rollback the new fields
  are gone from the answers; a stored `section` stays readable.

## Open

- **PDF text in the service.** Installing `pypdf` would run a parser on
  untrusted files inside the service process. The roadmap asks for isolated
  extraction before an external pilot, so this is left out until a workspace
  holds a PDF that someone searches for. Until then `index_complete` is false
  and the file is counted.
- **Large text.** Only the first 200,000 characters of a text are searched. A
  match after that is not found. Search now reports such texts; searching all of
  a text needs a migration and waits for a recorded miss.
- **CSV cells.** A hit gives the line, not the column. A quoted cell that spans
  lines makes the line number differ from the row number.
