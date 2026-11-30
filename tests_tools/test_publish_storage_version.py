from pathlib import Path

WORKFLOW = (Path(__file__).resolve().parents[1] / '.github/workflows/publish-storage-version.yml').read_text()
_PUBLISH = WORKFLOW.split('\n  publish:\n', 1)[1]


def test_publish_job_does_not_check_out_or_run_repository_scripts():
    assert 'uses: actions/checkout' not in _PUBLISH
    assert 'scripts/' not in _PUBLISH