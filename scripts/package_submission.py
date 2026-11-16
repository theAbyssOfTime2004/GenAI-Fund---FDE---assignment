"""Build a source-only submission using an explicit allowlist, never the whole folder."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FILES = ['README.md', 'ARCHITECTURE.md', 'PLAN.md', 'WRITEUP.md', 'WRITEUP.pdf',
         'DEMO_SCRIPT.md', 'VALIDATION.md', '.env.example', '.gitignore', 'alembic.ini',
         'requirements.txt', 'requirements-lock.txt', 'requirements-chat.txt', 'run.py',
         'x_probe.py', 'x_chat_read.py', 'send_ledger.py', 'test_send_ledger.py']
TREES = {'app': {'.py', '.html', '.css'}, 'migrations': {'.py', '.mako'},
         'tests': {'.py'}, 'scripts': {'.py'}}


def collect_files():
    paths = [ROOT / name for name in FILES if (ROOT / name).is_file()]
    for folder, suffixes in TREES.items():
        paths.extend(path for path in (ROOT / folder).rglob('*')
                     if path.is_file() and path.suffix in suffixes and '__pycache__' not in path.parts)
    for path in paths:
        if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            raise ValueError('Submission inputs must be regular files inside the project.')
    return sorted(set(paths))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / '.local/submission/genai-outreach-source.zip')
    args = parser.parse_args()
    paths = collect_files()
    required = {'README.md', 'WRITEUP.md', 'WRITEUP.pdf', 'DEMO_SCRIPT.md', 'VALIDATION.md', 'run.py'}
    if not required.issubset({path.name for path in paths}):
        raise ValueError('Required submission documents are missing.')
    manifest = {}
    for path in paths:
        data = path.read_bytes()
        if path.suffix != '.pdf' and re.search(rb'\bsk-[A-Za-z0-9_-]{24,}\b|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----', data):
            raise ValueError('Possible credential in submission input: ' + path.relative_to(ROOT).as_posix())
        manifest[path.relative_to(ROOT).as_posix()] = hashlib.sha256(data).hexdigest()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in paths:
            archive.write(path, path.relative_to(ROOT).as_posix())
        archive.writestr('SUBMISSION_MANIFEST.json', json.dumps({'kind': 'working-tree source snapshot',
            'files_sha256': manifest, 'excluded': ['.env', '.local', '.venv', '.git', 'private screenshots/history',
                                                'assignment PDF', 'demo recording (provide separately)']}, indent=2))
    print(f'Packaged {len(paths)} source/document files: {args.output}')
    print('No runtime data, credentials, native SDK install, or Git history included.')


if __name__ == '__main__':
    main()
