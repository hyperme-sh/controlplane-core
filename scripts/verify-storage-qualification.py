"""Resolve the retained image tag for an authorized stable version."""

import base64
import json
import os
import re
import sys
import tomllib
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


REPOSITORY = "hyperme-sh/controlplane-core"
VERSION = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
SHA = re.compile(r"[a-f0-9]{40}")
POSITIVE = re.compile(r"[1-9][0-9]{0,19}")
DIGEST_JOB = re.compile(r"Qualified OCI (sha256:[a-f0-9]{64})")
PUBLICATION_STEP = "Advance moving TEST from qualified current main"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def github(path):
    request = Request(
        f"https://api.github.com/repos/{REPOSITORY}/{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "core-storage-publisher"},
    )
    request.add_unredirected_header("Authorization", f"Bearer {os.environ['GH_TOKEN']}")
    limit = 8 * 1024 * 1024
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("GitHub response is too large")
    return json.loads(data)


def source_revision(tag, fetch):
    reference = fetch(f"git/ref/tags/{tag}")
    if reference["ref"] != f"refs/tags/{tag}":
        raise ValueError("The authorized version must be an existing Git tag")
    target = reference["object"]
    for _ in range(8):
        revision = target["sha"]
        if not SHA.fullmatch(revision):
            break
        if target["type"] == "commit":
            return revision
        if target["type"] != "tag":
            break
        target = fetch(f"git/tags/{revision}")["object"]
    raise ValueError("The source tag must resolve to a commit")


def job_history(run_id, fetch):
    for page in range(1, 101):
        jobs = fetch(f"actions/runs/{run_id}/jobs?filter=all&per_page=100&page={page}")["jobs"]
        if not isinstance(jobs, list) or len(jobs) > 100:
            raise ValueError("Invalid qualification job inventory")
        yield from jobs
        if len(jobs) < 100:
            return
    raise ValueError("Qualification job inventory exceeds the verification limit")


def job_order(job):
    attempt = job["run_attempt"]
    job_id = job["id"]
    if type(attempt) is not int or attempt < 1 or type(job_id) is not int or job_id < 1:
        raise ValueError("Invalid qualification job identity")
    return attempt, job_id


def verify(tag, fetch=github):
    if not VERSION.fullmatch(tag):
        raise ValueError("An existing stable version tag is required")
    revision = source_revision(tag, fetch)
    metadata = fetch(f"contents/pyproject.toml?ref={revision}")
    if metadata["encoding"] != "base64":
        raise ValueError("Invalid source version metadata")
    project = tomllib.loads(base64.b64decode(metadata["content"]).decode())["project"]
    if project["name"] != "controlplane-core" or project["version"] != tag[1:]:
        raise ValueError("Source package version differs from the authorized tag")

    listing = fetch("actions/workflows/package.yml/runs?event=push&branch=main&status=success"
                    f"&head_sha={revision}&per_page=2")
    if listing["total_count"] != 1 or len(listing["workflow_runs"]) != 1:
        raise ValueError("Expected one successful main-package run for the tagged revision")
    run, = listing["workflow_runs"]
    run_id = str(run["id"])
    if not (POSITIVE.fullmatch(run_id) and run["head_sha"] == revision
            and run["head_branch"] == "main" and run["event"] == "push"
            and run["path"] == ".github/workflows/package.yml" and run["conclusion"] == "success"
            and run["head_repository"]["full_name"] == REPOSITORY
            and run["repository"]["full_name"] == REPOSITORY):
        raise ValueError("Expected successful owner main-package qualification for the tagged revision")

    jobs = list(job_history(run_id, fetch))
    producer = max((job for job in jobs if job["name"] == "package"), key=job_order, default=None)
    if producer is None or producer["conclusion"] != "success" or not any(
        step["name"] == PUBLICATION_STEP and step["conclusion"] == "success" for step in producer["steps"]
    ):
        raise ValueError("The qualifying job did not publish its image")
    attempt, _ = job_order(producer)
    qualifying = [job for job in jobs
                  if DIGEST_JOB.fullmatch(job["name"]) and job_order(job)[0] >= attempt]
    latest = max((job_order(job)[0] for job in qualifying), default=None)
    records = [job for job in qualifying if job_order(job)[0] == latest]
    if len(records) != 1 or records[0]["conclusion"] != "success":
        raise ValueError("Expected one successful digest record for the selected publication attempt")
    digest = DIGEST_JOB.fullmatch(records[0]["name"])[1]
    successful_records = {job["name"] for job in jobs
                          if job["conclusion"] == "success" and DIGEST_JOB.fullmatch(job["name"])}
    if successful_records != {records[0]["name"]}:
        raise ValueError("Multiple qualified digests for the tagged revision")
    return f"sha-{revision}-{run_id}-{attempt}", revision, digest, run_id


if __name__ == "__main__":
    try:
        version, = sys.argv[1:]
        tag, revision, digest, run_id = verify(version)
    except (ValueError, KeyError, URLError) as error:
        raise SystemExit(f"Storage qualification refused: {error}") from error
    print(f"image-tag={tag}\nsource-revision={revision}\nimage-digest={digest}\nqualification-run={run_id}")
