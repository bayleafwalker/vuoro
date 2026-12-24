"""Qualify and publish the optional budget image from a released service tag."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import tomllib

from publish_lane_image import publish


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('repository', 'digest', 'source-sha', 'ref', 'publisher-sha', 'publisher-ref', 'source-root', 'receipt'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args()
    root = Path(args.source_root).resolve(strict=True)
    source_commit = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
    clean = subprocess.check_output(['git', '-C', str(root), 'status', '--porcelain'], text=True)
    source_version = tomllib.loads((root / 'packages/vuoro-service/pyproject.toml').read_text())['project']['version']
    if source_commit != args.source_sha or clean or args.ref != 'vuoro-service-v' + source_version:
        raise ValueError('image build context is not the exact clean released service source')
    publish(args.repository, args.digest, args.source_sha, args.ref, args.receipt,
            variant='budget', publisher_sha=args.publisher_sha, publisher_ref=args.publisher_ref,
            source_root=root)


if __name__ == '__main__':
    main()
