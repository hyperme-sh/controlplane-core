"""Prepare the storage migrations from the DB owner's published version tag."""
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import tomllib


FILES = frozenset({'001_storage.sql', 'migrate.py', 'README.md', '002_media_objects.sql', 'media_migrate.py', 'MEDIA.md', '003_media_locations.sql', 'media_location_migrate.py', '004_group_objects.sql', 'group_migrate.py', 'GROUPS.md', '005_group_locations.sql', 'group_location_migrate.py', '006_stream_sessions.sql', 'stream_migrate.py', 'STREAMING.md'})
# This source distribution also carries the wire-budget migration, owned by
# another consumer. Its files are deliberately excluded from the Core image.
OTHER_OWNER_FILES = {'007_wire_budget.sql', 'WIRE.md', 'wire_migrate.py'}
MAX_ARCHIVE = 16 * 1024 * 1024
MAX_FILE = 128 * 1024


DB_REPOSITORY = 'https://github.com/hyperme-sh/controlplane-db.git'


def tagged_archive(tag, directory):
    """Fetch the tag namespace explicitly. A branch with the same name is ineligible."""
    ref = f'refs/tags/{tag}'
    objects = directory / 'source.git'
    subprocess.run(['git', 'init', '--quiet', '--bare', str(objects)], check=True)
    git = ['git', '-C', str(objects)]
    subprocess.run(git + ['-c', 'fetch.fsckObjects=true', 'fetch', '--quiet', '--no-tags',
                          '--depth=1', DB_REPOSITORY, f'{ref}:{ref}'], check=True)
    commit = subprocess.check_output(git + ['rev-parse', '--verify', ref + '^{commit}'], text=True).strip()
    archive = directory / 'storage.tar.gz'
    subprocess.run(git + ['archive', '--format=tar.gz', f'--output={archive}', commit, 'storage-schema'], check=True)
    if archive.stat().st_size > MAX_ARCHIVE:
        raise ValueError('Invalid storage schema archive size')
    return commit, archive.read_bytes()


def db_dependency(project):
    requirements = tomllib.loads((project / 'pyproject.toml').read_text())['project']['dependencies']
    prefix = f'controlplane-db @ git+{DB_REPOSITORY}@'
    tags = [requirement[len(prefix):] for requirement in requirements if requirement.startswith(prefix)]
    if len(tags) != 1 or not re.fullmatch(r'v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)', tags[0]):
        raise ValueError('Invalid storage schema version tag')
    lock = tomllib.loads((project / 'uv.lock').read_text())
    packages = [pkg for pkg in lock['package'] if pkg['name'] == 'controlplane-db']
    if len(packages) != 1 or packages[0]['version'] != tags[0][1:]:
        raise ValueError('DB version differs from the package lock')
    source, _, commit = packages[0]['source'].get('git', '').partition('#')
    if source != f'{DB_REPOSITORY}?rev={tags[0]}' or not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('DB source differs from the package lock')
    return tags[0], commit


def prepare(directory, output):
    directory, output = Path(directory), Path(output)
    tag, locked_commit = db_dependency(directory)
    with tempfile.TemporaryDirectory() as work:
        commit, data = tagged_archive(tag, Path(work))
    if commit != locked_commit:
        raise ValueError('DB tag differs from the package lock')
    record = {'repository': 'hyperme-sh/controlplane-db', 'tag': tag, 'revision': commit,
              'sha256': hashlib.sha256(data).hexdigest()}
    prefix = 'storage-schema/'
    selected = {}
    expanded = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as source:
        for count, member in enumerate(source, 1):
            expanded += member.size
            if count > 10000 or expanded > 64 * 1024 * 1024:
                raise ValueError('Storage schema archive exceeds extraction limits')
            if not member.name.startswith(prefix):
                continue
            name = member.name[len(prefix):]
            if name in OTHER_OWNER_FILES:
                continue
            if not name and member.isdir():
                continue
            if (name not in FILES or name in selected or not member.isfile()
                    or not 0 < member.size <= MAX_FILE):
                raise ValueError('Invalid storage schema member')
            stream = source.extractfile(member)
            selected[name] = stream.read(MAX_FILE + 1)
            if len(selected[name]) != member.size:
                raise ValueError('Invalid storage schema member size')
    if selected.keys() != FILES:
        raise ValueError('Incomplete storage schema bundle')
    output.mkdir(mode=0o755, parents=True, exist_ok=False)  # NOSONAR: operator/CI tooling; paths are the caller's own arguments
    # Public migration source must remain readable after root-owned Docker COPY
    # into an image that executes as uid 65532, even with a restrictive umask.
    output.chmod(0o755)
    for name, content in selected.items():
        (output / name).write_bytes(content)
        (output / name).chmod(0o644)
    (output / 'source.json').write_text(json.dumps(record, sort_keys=True, indent=2) + '\n')  # NOSONAR: operator/CI tooling; paths are the caller's own arguments
    (output / 'source.json').chmod(0o644)


if __name__ == '__main__':
    import sys
    prepare(sys.argv[1], sys.argv[2])
