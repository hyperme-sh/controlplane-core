"""Offline archive guards for the storage-only migration bundle."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile

import pytest

spec = importlib.util.spec_from_file_location('storage_context', Path(__file__).resolve().parents[1] / 'scripts/prepare-storage-schema.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
PREFIX = 'storage-schema/'


def project_files(directory, tag='v0.1.1', commit='a' * 40):
    dependency = f'controlplane-db @ git+{module.DB_REPOSITORY}@{tag}'
    (directory / 'pyproject.toml').write_text(f'[project]\ndependencies = ["{dependency}"]\n')
    source = f'{module.DB_REPOSITORY}?rev={tag}#{commit}'
    (directory / 'uv.lock').write_text(
        f'[[package]]\nname = "controlplane-db"\nversion = "0.1.1"\nsource = {{ git = "{source}" }}\n'
    )


def fixture(tmp_path, monkeypatch, extra=(), omit=None):
    archive = tmp_path / 'storage.tar.gz'
    with tarfile.open(archive, 'w:gz') as target:
        for name in sorted(module.FILES):
            if name == omit:
                continue
            item = tarfile.TarInfo(PREFIX + name)
            item.size = 4
            target.addfile(item, io.BytesIO(b'data'))
        for item in extra:
            target.addfile(item, io.BytesIO(b'x' * item.size) if item.isfile() else None)
    project_files(tmp_path)
    monkeypatch.setattr(module, 'tagged_archive', lambda tag, directory: ('a' * 40, archive.read_bytes()))
    return archive


def test_copies_only_owner_bundle_and_records_source(tmp_path, monkeypatch):
    other = tarfile.TarInfo('migrations/old.py')
    other.size = 1
    fixture(tmp_path, monkeypatch, [other])
    output = tmp_path / 'output'
    module.prepare(tmp_path, output)
    assert {p.name for p in output.iterdir()} == module.FILES | {'source.json'}
    record = json.loads((output / 'source.json').read_text())
    assert record['tag'] == 'v0.1.1'
    assert record['revision'] == 'a' * 40
    assert len(record['sha256']) == 64
    with pytest.raises(FileExistsError):
        module.prepare(tmp_path, output)


def test_schema_remains_readable_to_non_owner_under_private_umask(tmp_path, monkeypatch):
    fixture(tmp_path, monkeypatch)
    output = tmp_path / 'output'
    previous = os.umask(0o077)
    try:
        module.prepare(tmp_path, output)
    finally:
        os.umask(previous)
    assert output.stat().st_mode & 0o777 == 0o755
    assert all(path.stat().st_mode & 0o777 == 0o644 for path in output.iterdir())


@pytest.mark.parametrize('kind', ['symlink', 'hardlink', 'traversal', 'duplicate', 'unknown', 'oversize'])
def test_rejects_unsafe_members_before_writing(tmp_path, monkeypatch, kind):
    item = tarfile.TarInfo(PREFIX + {'traversal': '../escape', 'unknown': 'extra.py'}.get(kind, 'migrate.py'))
    if kind in ('symlink', 'hardlink'):
        item.type = tarfile.SYMTYPE if kind == 'symlink' else tarfile.LNKTYPE
        item.linkname = '/etc/passwd'
    if kind == 'oversize':
        item.size = module.MAX_FILE + 1
    fixture(tmp_path, monkeypatch, [item])
    output = tmp_path / 'output'
    with pytest.raises(ValueError):
        module.prepare(tmp_path, output)
    assert not output.exists()


def test_refuses_missing_member(tmp_path, monkeypatch):
    fixture(tmp_path, monkeypatch, omit='migrate.py')
    with pytest.raises(ValueError, match='Incomplete'):
        module.prepare(tmp_path, tmp_path / 'output')


@pytest.mark.parametrize('tag', ['main', 'v0.1', 'refs/heads/v0.1.1', 'v0.1.1/other'])
def test_requires_version_tag_before_fetch(tmp_path, tag):
    project_files(tmp_path, tag)
    with pytest.raises(ValueError, match='version tag'):
        module.prepare(tmp_path, tmp_path / 'output')


def test_resolves_tag_instead_of_branch_tip(tmp_path, monkeypatch):
    source = tmp_path / 'db'
    source.mkdir()
    git = ['git', '-C', str(source), '-c', 'user.name=DB fixture', '-c', 'user.email=db@example.invalid']
    subprocess.run(git + ['init', '--quiet'], check=True)
    schema = source / 'storage-schema'
    schema.mkdir()
    for name in module.FILES:
        (schema / name).write_text('tagged')
    subprocess.run(git + ['add', 'storage-schema'], check=True)
    subprocess.run(git + ['commit', '--quiet', '-m', 'schema'], check=True)
    subprocess.run(git + ['tag', 'v0.1.1'], check=True)
    commit = subprocess.check_output(git + ['rev-parse', 'HEAD'], text=True).strip()
    (schema / 'migrate.py').write_text('branch tip')
    subprocess.run(git + ['commit', '--quiet', '-am', 'later change'], check=True)
    monkeypatch.setattr(module, 'DB_REPOSITORY', source.as_uri())
    project_files(tmp_path, commit=commit)
    output = tmp_path / 'output'
    module.prepare(tmp_path, output)
    assert (output / 'migrate.py').read_text() == 'tagged'
    assert json.loads((output / 'source.json').read_text())['revision'] == commit

    project_files(tmp_path, commit='0' * 40)
    with pytest.raises(ValueError, match='tag differs'):
        module.prepare(tmp_path, tmp_path / 'changed')
