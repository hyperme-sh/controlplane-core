#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
unset PYTHONPATH UV_NO_SYNC
python3 scripts/check_open_boundary.py src pyproject.toml
sync_options=()
run_options=()
export_options=()
fixture_wheels=()
contract_only=0
for option in "$@"; do
case "$option" in
  --fixtures)
    fixture_paths=$(python3 scripts/verify_dependency_fixtures.py "$PWD")
    mapfile -t fixture_wheels <<< "$fixture_paths"
    run_options=(--no-sync)
    sync_options+=(--no-install-package controlplane-api)
    export_options+=(--no-emit-package controlplane-api)
    sync_options+=(--no-install-package controlplane-tenancy)
    export_options+=(--no-emit-package controlplane-tenancy)
    sync_options+=(--no-install-package controlplane-identity)
    export_options+=(--no-emit-package controlplane-identity)
    sync_options+=(--no-install-package controlplane-db)
    export_options+=(--no-emit-package controlplane-db)
    sync_options+=(--no-install-package controlplane-events)
    export_options+=(--no-emit-package controlplane-events)
    ;;
  --contracts) contract_only=1 ;;
  *) echo 'Usage: bash scripts/check-package.sh [--fixtures] [--contracts]' >&2; exit 2 ;;
esac
done
if (( ${#fixture_wheels[@]} == 0 )); then uv lock --check; fi
sync_environment() {
  uv sync --frozen --python 3.13 "${sync_options[@]}"
  if (( ${#fixture_wheels[@]} )); then
    uv --no-config pip install --python .venv/bin/python --no-deps --no-build --reinstall "${fixture_wheels[@]}"
  fi
}
pytest_options=()
if (( contract_only )); then
  pytest_options+=(--ignore=tests/test_oidc_platform_subject.py
    --ignore=tests/test_storage_provider_database.py)
else
  : "${TEST_DATABASE_URL:?Disposable PostgreSQL is required}"
fi
sync_environment
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
uv run --frozen "${run_options[@]}" pytest "${pytest_options[@]}" --junitxml="$scratch/source.xml"
uv build --out-dir "$scratch/dist"
uv run --frozen "${run_options[@]}" python scripts/verify_wheel.py "$scratch/dist"
uv run --frozen "${run_options[@]}" pytest -q tests_tools
python3 scripts/prepare-storage-schema.py . "$scratch/storage-schema"
uv export --frozen "${export_options[@]}" --no-emit-project --format requirements-txt --output-file "$scratch/requirements.txt" >/dev/null
uv venv --python 3.13 "$scratch/venv"
uv pip sync --python "$scratch/venv/bin/python" "$scratch/requirements.txt"
if (( ${#fixture_wheels[@]} )); then
  uv --no-config pip install --python "$scratch/venv/bin/python" --no-deps "${fixture_wheels[@]}" "$scratch"/dist/*.whl
else
sed -n '/^controlplane-db @ git+/p' "$scratch/requirements.txt" > "$scratch/db-override.txt"
test -s "$scratch/db-override.txt"
uv pip uninstall --python "$scratch/venv/bin/python" controlplane-api controlplane-tenancy controlplane-identity controlplane-db controlplane-events
uv --no-config pip install --python "$scratch/venv/bin/python" --constraint "$scratch/requirements.txt" --overrides "$scratch/db-override.txt" "$scratch"/dist/*.whl
fi
cp -R tests "$scratch/"
(cd "$scratch" && "$scratch/venv/bin/python" -I -m pytest -c /dev/null --rootdir="$scratch" tests "${pytest_options[@]}" --junitxml="$scratch/wheel.xml")
# Rebuild from the sdist; a checkout must not supply omitted package files.
uv run --frozen "${run_options[@]}" python - "$scratch" <<'PY'
import pathlib, sys, tarfile
root = pathlib.Path(sys.argv[1])
with tarfile.open(next((root / 'dist').glob('*.tar.gz'))) as archive:
    archive.extractall(root / 'sdist', filter='data')
PY
uv build --wheel "$scratch"/sdist/* --out-dir "$scratch/rebuilt"
uv run --frozen "${run_options[@]}" python scripts/verify_wheel.py "$scratch/rebuilt"
python3 - "$scratch"/dist/*.whl "$scratch"/rebuilt/*.whl <<'CHECK'
from sys import argv
from zipfile import ZipFile

with ZipFile(argv[1]) as fresh, ZipFile(argv[2]) as rebuilt:
    def payload(archive):
        return [name for name in sorted(archive.namelist()) if ".dist-info/" not in name]

    names = payload(fresh)
    if names != payload(rebuilt) or any(fresh.read(name) != rebuilt.read(name) for name in names):
        raise SystemExit("The rebuilt wheel differs from the fresh wheel")
CHECK
if (( ${#fixture_wheels[@]} )); then
  uv --no-config pip install --python "$scratch/venv/bin/python" --no-deps --reinstall "$scratch"/rebuilt/*.whl
else
  uv --no-config pip install --python "$scratch/venv/bin/python" --constraint "$scratch/requirements.txt" --overrides "$scratch/db-override.txt" --reinstall "$scratch"/rebuilt/*.whl
  uv pip check --python "$scratch/venv/bin/python"
fi
(cd "$scratch" && "$scratch/venv/bin/python" -I -m pytest -c /dev/null --rootdir="$scratch" tests "${pytest_options[@]}" --junitxml="$scratch/sdist.xml")

# Retain the exact validated bytes for the release channel; never rebuild them.
if [[ -n "${RELEASE_ARTIFACT_DIR:-}" ]]; then
  mkdir -p "$RELEASE_ARTIFACT_DIR"
  cp "$scratch/dist"/* "$RELEASE_ARTIFACT_DIR/"
fi

python3 scripts/verify-test-results.py "$scratch/source.xml" "$scratch/wheel.xml" "$scratch/sdist.xml"
if [[ -n "${TEST_EVIDENCE_DIR:-}" ]]; then
  mkdir -p "$TEST_EVIDENCE_DIR"
  cp "$scratch"/*.xml "$TEST_EVIDENCE_DIR/"
fi
