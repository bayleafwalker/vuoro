"""VU-K05: Git sources are selected, not swept in, and what is left out is counted.

Pilot acceptance of the Git ingestion row, and a regression check of keyword
search, for ``docs/plans/2026-12-23-knowledge-extension-decisions.md``. Exact revisions are
covered by ``test_retrieval_and_binding.py``, changed and vanished sources by
``test_required_background_change_and_disappearance_need_review``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from vuoro_knowledge.catalog import build_catalog
from vuoro_knowledge.cli import main
from vuoro_knowledge.resolve import resolve_context
from vuoro_knowledge.retrieval import get, search

from knowledge_fixtures import estate, write  # noqa: F401  (pytest fixtures)

CASES = json.loads((Path(__file__).parent / "fixtures/evaluation-cases.json").read_text())["cases"]


def test_a_repository_is_not_ingested_by_default_and_the_rest_is_counted(tmp_path, write, capsys):
    write("repo/docs/chosen.md", "---\ndoc_id: chosen\n---\n# Chosen\n\nquagga\n")
    write("repo/README.md", "# Readme\n\nwombat\n")
    write("repo/broken.md", "---\ndoc_id: [unclosed\n---\n# Broken\n\nwombat\n")
    write("repo/src/main.py", "wombat = 1\n")
    catalog = build_catalog([tmp_path / "repo"])
    assert list(catalog.documents) == ["chosen"]
    assert catalog.coverage == [{"repo": "repo", "declared": 1, "undeclared": 2, "unsupported_type": 0}]
    # The word is in two files here. The answer is empty, and says what it did not read.
    missed = search(catalog, "wombat")
    assert (missed["total"], missed["coverage"]) == (0, catalog.coverage)
    with pytest.raises(KeyError):
        get(catalog, "README.md")
    write("repo/knowledge.toml", 'schema = "vuoro-knowledge-repo/v1"\ninclude = ["docs/**"]\n')
    write("repo/docs/deck.pptx", "not read")
    assert build_catalog([tmp_path / "repo"]).coverage == [
        {"repo": "repo", "declared": 1, "undeclared": 0, "unsupported_type": 1}]
    assert main(["validate", "--root", str(tmp_path / "repo")]) == 0
    assert json.loads(capsys.readouterr().out)["coverage"][0]["unsupported_type"] == 1


def test_coverage_does_not_change_the_catalog_digest(tmp_path, write):
    write("repo/chosen.md", "---\ndoc_id: chosen\n---\n# Chosen\n")
    before = build_catalog([tmp_path / "repo"])
    write("repo/other.md", "# Other\n")
    after = build_catalog([tmp_path / "repo"])
    assert before.coverage != after.coverage and before.digest() == after.digest()


def test_the_git_host_does_not_matter_and_access_is_the_checkout(tmp_path, write):
    write("origin/knowledge.toml", 'schema = "vuoro-knowledge-repo/v1"\nrepo = "source"\n')
    write("origin/a.md", "---\ndoc_id: a\n---\n# A\n\nquagga\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "-C"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "one"]):
        subprocess.run([*git, str(tmp_path / "origin"), *args], check=True)
    for host in ("github.example", "forgejo.example"):
        subprocess.run(["git", "clone", "-q", str(tmp_path / "origin"), str(tmp_path / host)], check=True)
        subprocess.run(["git", "-C", str(tmp_path / host), "remote", "set-url", "origin", f"https://{host}/o/r.git"], check=True)
    one, two = (build_catalog([tmp_path / host]) for host in ("github.example", "forgejo.example"))
    assert one.digest() == two.digest() and one.documents["a"].revision
    # Without the checkout there is no answer from memory.
    assert resolve_context(build_catalog([]), {"required_sources": ["a"]})["consumption"]["status"] == "blocked"


@pytest.mark.parametrize("query", ["disposition register", "disposition-register", "disposition_register"])
def test_an_identifier_is_found_however_its_words_are_joined(estate, query):
    catalog = build_catalog([estate["vuoro"], estate["kctl"], estate["agentops"]])
    assert search(catalog, query)["results"][0]["doc_id"] == "vuoro-disposition-register"


def test_joined_words_do_not_widen_what_the_resolver_selects(estate):
    catalog = build_catalog([estate["vuoro"], estate["kctl"], estate["agentops"]])
    result = resolve_context(catalog, {"topic": "disposition register", "as_of": "2026-10-05"})
    assert "vuoro-disposition-register" not in {s["doc_id"] for s in result["sources"]}


def test_keyword_search_on_the_six_cases_is_unchanged(estate):
    """A regression check, not a measure of quality or a bar for a semantic index.

    Five results picked at random from these six documents would do as well on average.

    The one miss is not a paraphrase: the register is related to the question
    by a declared delegation, which the resolver follows.
    """
    catalog = build_catalog([estate["vuoro"], estate["kctl"], estate["agentops"]])
    expected, missed = 0, []
    for case in CASES:
        expect = case["expect"]
        wanted = {d for bucket in ("governing", "proposals", "observations", "excluded") for d in expect.get(bucket, [])}
        wanted |= set(expect.get("authorities", {}).values())
        top = {r["doc_id"] for r in search(catalog, case["question"], limit=5)["results"]}
        expected += len(wanted)
        missed += [(case["id"], d) for d in sorted(wanted - top)]
    assert (expected, missed) == (6, [("cross-repository-context", "vuoro-disposition-register")])
    request = next(c["request"] for c in CASES if c["id"] == "cross-repository-context")
    assert "vuoro-disposition-register" in {a["source"] for a in resolve_context(catalog, request)["authorities"]}


def test_search_names_the_section_that_holds_the_match_not_the_whole_document(tmp_path, write):
    write("repo/a.md", "---\ndoc_id: a\n---\n# Title\n\nIntro quagga.\n\n## One\n\nquagga\n\n### Deep\n\nquagga wombat\n\n## Two\n\nx\n")
    catalog = build_catalog([tmp_path / "repo"])

    def section(query):
        return search(catalog, query)["results"][0]["match"].get("section")

    assert section("quagga wombat") == "deep" and section("intro") == "title"
    # Only the metadata matched: no section is named.
    write("repo/b.md", "---\ndoc_id: okapi\n---\n# T\n\nx\n")
    catalog = build_catalog([tmp_path / "repo"])
    assert section("okapi") is None
