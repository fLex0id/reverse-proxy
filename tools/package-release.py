#!/usr/bin/env python3
"""Package the exact committed candidate without publishing it."""
import argparse
import json
from pathlib import Path
import subprocess

from build import ROOT, assemble, digest, verify_bootstrap


def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args], text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--output', type=Path)
    mode.add_argument('--verify', type=Path, help='verify the embedded hash against a downloaded package')
    args = parser.parse_args()
    if args.verify:
        archive = verify_bootstrap(args.verify)
        print(f'PASS: SHA-256 embedded in rp.sh matches {archive.name}')
        return
    if git('status', '--porcelain'):
        raise SystemExit('Commit the reviewed changes before packaging.')
    args.output.mkdir(parents=True, exist_ok=False)
    assemble(args.output)
    launcher = (args.output / 'rp.sh').read_bytes()
    verify_bootstrap(args.output)
    build = args.output / 'BUILD.json'
    build.write_text(json.dumps(dict(schema=2, source_commit=git('rev-parse', 'HEAD'),
                                     bootstrap_sha256=digest(launcher)), indent=2) + '\n')
    with (args.output / 'SHA256SUMS').open('a') as sums:
        sums.write(f'{digest(build.read_bytes())}  {build.name}\n')


if __name__ == '__main__':
    main()
