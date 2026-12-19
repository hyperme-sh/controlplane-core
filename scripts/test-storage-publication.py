"""Owner publication contracts using only synthetic GitHub and registry data."""

import base64
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
WORKFLOW = (WORKFLOWS / "publish-storage-version.yml").read_text()
TEST_PUBLISHER = (ROOT / "scripts/publish-test-runtime.sh").read_text()
REVISION = "a" * 40
TAG_OBJECT = "b" * 40
DIGEST = "sha256:" + "1" * 64
VERSION = "v0.1.1"
REPOSITORY = "hyperme-sh/controlplane-core"
IMAGE = f"ghcr.io/{REPOSITORY}/storage"
SOURCE_TAG = f"sha-{REVISION}-42-2"

spec = importlib.util.spec_from_file_location(
    "storage_qualification", ROOT / "scripts/verify-storage-qualification.py"
)
qualification = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qualification)


RUN_LIST = ("actions/workflows/package.yml/runs?event=push&branch=main&status=success"
            f"&head_sha={REVISION}&per_page=2")


def fixture():
    metadata = base64.b64encode(
        b'[project]\nname = "controlplane-core"\nversion = "0.1.1"\n'
    ).decode()
    return {
        f"git/ref/tags/{VERSION}": {"ref": f"refs/tags/{VERSION}",
                                    "object": {"type": "tag", "sha": TAG_OBJECT}},
        f"git/tags/{TAG_OBJECT}": {"object": {"type": "commit", "sha": REVISION}},
        f"contents/pyproject.toml?ref={REVISION}": {"encoding": "base64", "content": metadata},
        RUN_LIST: {"total_count": 1, "workflow_runs": [{
            "id": 42, "head_sha": REVISION, "head_branch": "main", "event": "push",
            "path": ".github/workflows/package.yml", "conclusion": "success",
            "repository": {"full_name": REPOSITORY}, "head_repository": {"full_name": REPOSITORY},
        }]},
        "actions/runs/42/jobs?filter=all&per_page=100&page=1": {
            "jobs": [
                {"name": "package", "run_attempt": 1, "id": 10, "conclusion": "failure", "steps": []},
                {"name": "package", "run_attempt": 2, "id": 11, "conclusion": "success",
                 "steps": [{"name": qualification.PUBLICATION_STEP, "conclusion": "success"}]},
                {"name": f"Qualified OCI {DIGEST}", "run_attempt": 3, "id": 12, "conclusion": "success"},
            ],
        },
    }

class StorageQualification(unittest.TestCase):
    def test_receives_exact_producer_tag_after_partial_rerun(self):
        self.assertEqual(qualification.verify(VERSION, fixture().__getitem__),
                         (SOURCE_TAG, REVISION, DIGEST, "42"))

    def test_refuses_unrelated_or_unqualified_runs(self):
        for field, value in (("head_branch", "candidate"), ("head_sha", "b" * 40),
                             ("path", "elsewhere"), ("event", "workflow_dispatch"),
                             ("head_repository", {"full_name": "other/controlplane-core"}),
                             ("conclusion", "failure")):
            with self.subTest(field=field):
                data = fixture()
                data[RUN_LIST]["workflow_runs"][0][field] = value
                with self.assertRaises(ValueError):
                    qualification.verify(VERSION, data.__getitem__)

    def test_dispatch_selects_only_the_version_and_ambiguity_refuses(self):
        for workflow in ("publish-storage-version.yml", "publish-azure-runtime.yml"):
            inputs = (WORKFLOWS / workflow).read_text().split("permissions:", 1)[0]
            self.assertIn("      version:", inputs)
            self.assertNotIn("qualification_run:", inputs)
            self.assertNotIn("test_run:", inputs)
        data = fixture()
        data[RUN_LIST]["total_count"] = 2
        with self.assertRaisesRegex(ValueError, "one successful main-package run"):
            qualification.verify(VERSION, data.__getitem__)
        data = fixture()
        jobs = data["actions/runs/42/jobs?filter=all&per_page=100&page=1"]["jobs"]
        jobs.append({**jobs[-1], "run_attempt": 1, "name": "Qualified OCI sha256:" + "f" * 64})
        with self.assertRaisesRegex(ValueError, "Multiple qualified digests"):
            qualification.verify(VERSION, data.__getitem__)

    def test_refuses_stale_package_version_and_digest_records(self):
        data = fixture()
        path = f"contents/pyproject.toml?ref={REVISION}"
        data[path]["content"] = base64.b64encode(
            b'[project]\nname = "controlplane-core"\nversion = "0.1.0"\n'
        ).decode()
        with self.assertRaisesRegex(ValueError, "package version"):
            qualification.verify(VERSION, data.__getitem__)
        data = fixture()
        jobs = data["actions/runs/42/jobs?filter=all&per_page=100&page=1"]["jobs"]
        jobs[-1]["run_attempt"] = 1
        with self.assertRaisesRegex(ValueError, "digest record"):
            qualification.verify(VERSION, data.__getitem__)
        jobs[-1]["run_attempt"] = 2
        jobs[-2]["steps"] = []
        with self.assertRaisesRegex(ValueError, "did not publish"):
            qualification.verify(VERSION, data.__getitem__)


class StoragePublication(unittest.TestCase):
    def test_manual_copy_does_not_build_or_run_the_runtime(self):
        trigger, jobs = WORKFLOW.split("\njobs:\n")
        verify, publish = jobs.split("\n  publish:\n")
        self.assertIn("  workflow_dispatch:", trigger)
        self.assertNotIn("  push:", trigger)
        self.assertIn("github.ref == 'refs/heads/main'", verify)
        self.assertNotIn("packages: write", verify)
        self.assertNotIn("checkout", publish)
        self.assertNotIn("docker build ", publish)
        self.assertNotIn("docker run ", publish)
        self.assertIn('retained="$repository:sha-$GITHUB_SHA-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"', TEST_PUBLISHER)
        self.assertIn('channel="$repository:latest"', TEST_PUBLISHER)
        self.assertNotIn(':test', TEST_PUBLISHER)
        self.assertIn('--tag "$channel" "$retained"', TEST_PUBLISHER)
        self.assertFalse((WORKFLOWS / "release-admission.yml").exists())

    def test_copy_uses_the_qualified_tag_and_refuses_mismatch_or_unknown_state(self):
        script = textwrap.dedent(WORKFLOW.split("        run: |\n", 1)[1])
        fake_docker = r'''
docker() {
  case "$1 $2 $3" in
    'login ghcr.io --username') cat >/dev/null ;;
    'buildx imagetools inspect')
      if [[ "$6" == '{{json .Image}}' ]]; then
        jq -cn --arg rev "$SOURCE_REVISION" '{config:{Labels:{
          "org.opencontainers.image.revision":$rev,
          "org.opencontainers.image.source":"https://github.com/hyperme-sh/controlplane-core"
        }}}'
      elif [[ "$4" == "$image:$SOURCE_TAG" ]]; then
        if [[ "$scenario" == source-drift ]]; then printf 'sha256:%064d\n' 2; else echo "$DIGEST"; fi
      elif [[ "$4" == "$image:$VERSION_TAG" ]]; then
        if [[ -f "$calls" || "$scenario" == exact ]]; then echo "$DIGEST"
        elif [[ "$scenario" == target-drift ]]; then printf 'sha256:%064d\n' 2
        elif [[ "$scenario" == auth-error ]]; then echo unauthorized >&2; return 1
        else printf 'ERROR: %s: not found\n' "$4" >&2; return 1
        fi
      else
        return 8
      fi ;;
    'buildx imagetools create') printf '%s\n' "$*" > "$calls" ;;
    *) return 9 ;;
  esac
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            for scenario, succeed, copies in (
                ("new", True, True), ("exact", True, False), ("source-drift", False, False),
                ("target-drift", False, False), ("auth-error", False, False),
            ):
                with self.subTest(scenario=scenario):
                    calls = Path(tmp) / scenario
                    env = {**os.environ, "GH_TOKEN": "fixture", "GITHUB_ACTOR": "fixture",
                           "RUNNER_TEMP": tmp, "GITHUB_STEP_SUMMARY": str(Path(tmp) / "summary"),
                           "VERSION_TAG": VERSION, "SOURCE_TAG": SOURCE_TAG, "SOURCE_REVISION": REVISION,
                           "DIGEST": DIGEST, "image": IMAGE, "scenario": scenario, "calls": str(calls)}
                    result = subprocess.run(["bash", "-c", fake_docker + script], env=env,
                                            capture_output=True, text=True, check=False)
                    self.assertEqual(result.returncode == 0, succeed, result.stderr)
                    self.assertEqual(calls.exists(), copies)
                    if copies:
                        self.assertEqual(calls.read_text().strip(),
                                         f"buildx imagetools create --prefer-index=false --tag {IMAGE}:{VERSION} "
                                         f"{IMAGE}:{SOURCE_TAG}")


if __name__ == "__main__":
    unittest.main()
