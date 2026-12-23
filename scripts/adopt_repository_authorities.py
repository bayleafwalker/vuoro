"""Propose a repository authority map from UUIDs that repositories assert.

Every ``<name>.dispatch.json`` carries a UUID that nobody issued. This collects
them into a ``vuoro-repository-authorities/v1`` document for the deployment's
issuer to review and mount. Mounting it is what issues the authorities; running
this grants nothing. With ``--issued`` it instead reports manifests that disagree
with a map already in force, and changes neither side.

Usage: adopt_repository_authorities.py --environment NAME [--issued MAP] MANIFEST...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from vuoro_service.repository_authority import (
    SCHEMA_VERSION,
    RepositoryAuthorities,
    RepositoryAuthorityError,
)

_SUFFIX = ".dispatch.json"


def asserted_authority(path: Path) -> tuple[str, str | None]:
    """Return the owner storage key and the UUID one manifest asserts, if any."""

    if not path.name.endswith(_SUFFIX):
        raise RepositoryAuthorityError(f"{path} is not a dispatch manifest")
    name = path.name.removesuffix(_SUFFIX)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") not in (1, 2):
        raise RepositoryAuthorityError(f"{path} has an unsupported schema_version")
    repo_id, asserted = manifest.get("repo_id"), manifest.get("authority_repo_uuid")
    # Version 2 manifests come in two forms: a name beside authority_repo_uuid,
    # or the UUID itself in repo_id.
    if manifest["schema_version"] == 2 and asserted is None and repo_id != name:
        asserted = repo_id
    elif repo_id != name:
        raise RepositoryAuthorityError(f"{path} repo_id does not match its file name")
    if asserted is not None and not isinstance(asserted, str):
        raise RepositoryAuthorityError(f"{path} authority UUID is not a string")
    return name, asserted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Propose a repository authority map.")
    parser.add_argument("--environment", required=True)
    parser.add_argument("--issued", type=Path)
    parser.add_argument("manifests", nargs="+", type=Path)
    options = parser.parse_args(argv)
    try:
        # Two worktrees of one repository assert the same pair and collapse here.
        found = {asserted_authority(path) for path in options.manifests}
        asserted = sorted((name, uuid) for name, uuid in found if uuid is not None)
        for name in sorted({name for name, uuid in found if uuid is None}):
            print(f"{name}: a manifest asserts no authority UUID; not proposed from it", file=sys.stderr)
        proposal = {
            "schema_version": SCHEMA_VERSION,
            "environment": options.environment,
            "repositories": [
                {"authority_repo_uuid": uuid, "owner_repo_id": name, "names": [name]}
                for name, uuid in asserted
            ],
        }
        if options.issued is None:
            # One name with two UUIDs, or one UUID on two repositories, is refused
            # here. Against an issued map the same disagreement is drift to report.
            RepositoryAuthorities.from_dict(proposal, environment=options.environment)
            json.dump(proposal, sys.stdout, indent=2)
            print()
            return 0
        issued = RepositoryAuthorities.from_dict(
            json.loads(options.issued.read_text(encoding="utf-8")),
            environment=options.environment,
        )
    except (OSError, ValueError, AttributeError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    drift = 0
    for name, uuid in asserted:
        authority = issued.route(name)
        if authority is None:
            print(f"{name}: not an issued name (manifest asserts {uuid})")
        elif authority.authority_repo_uuid != uuid:
            print(f"{name}: issued {authority.authority_repo_uuid}, manifest asserts {uuid}")
        else:
            continue
        drift += 1
    return 2 if drift else 0


if __name__ == "__main__":
    raise SystemExit(main())
