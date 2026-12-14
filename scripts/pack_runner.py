"""Build the first-install ZIP from the Git index, with the same files as online updates."""
import argparse
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from app.services.runner_files import LAUNCHERS, PERF_FILES, SHARED_RUNTIME, include_file

RUNNER = 'tools/qalab-runner/'
RUNTIME = 'backend/app/services/playwright_runtime.mjs'
DIST = ROOT / 'frontend/dist/qalab-runner.zip'


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def build():
    # Never read machine-specific settings from the working directory.
    tree = git('write-tree').decode().strip()
    snapshot = git('archive', '--format=zip', tree, '--', RUNNER, RUNTIME)
    payload = {}
    with zipfile.ZipFile(io.BytesIO(snapshot)) as src:
        for entry in src.infolist():
            if entry.is_dir():
                continue
            if stat.S_ISLNK(entry.external_attr >> 16):
                raise RuntimeError(f'Unexpected symlink: {entry.filename}')
            if entry.filename.startswith(RUNNER):
                rel = entry.filename[len(RUNNER):]
                if include_file(rel, initial=True) and rel != SHARED_RUNTIME:
                    payload[rel] = src.read(entry)
        payload[SHARED_RUNTIME] = src.read(RUNTIME)
    missing = (PERF_FILES | LAUNCHERS | {'runner.mjs', 'perf-collect.mjs', 'self-update.mjs'}) - payload.keys()
    if missing:
        raise RuntimeError(f'Missing release files in Git index: {sorted(missing)}')
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as dest:
        for name, body in sorted(payload.items()):
            entry = zipfile.ZipInfo('qalab-runner/' + name, (2026, 1, 1, 0, 0, 0))
            entry.create_system = 3
            mode = 0o755 if name.endswith('.sh') else 0o644
            entry.external_attr = (stat.S_IFREG | mode) << 16
            if name.endswith(('.bat', '.cmd')):
                body = body.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
            if name.endswith('.sh'):
                body = body.replace(b'\r\n', b'\n')
            dest.writestr(entry, body, compress_type=zipfile.ZIP_DEFLATED)
    return data.getvalue()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if git('diff', '--name-only', '--', RUNNER, RUNTIME, 'backend/app/services/runner_files.py'):
        raise SystemExit('Stage the intended Runner changes before packing. No local configuration will be copied.')
    result = build()
    if args.check:
        if DIST.read_bytes() != result:
            raise SystemExit('Outdated qalab-runner.zip')
        print('Runner ZIP matches staged sources')
    else:
        DIST.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=DIST.parent, delete=False) as f:
            f.write(result)
        try:
            os.replace(f.name, DIST)
        finally:
            Path(f.name).unlink(missing_ok=True)
        print('Built', DIST)
