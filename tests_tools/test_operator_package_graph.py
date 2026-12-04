"""Keep all resolved Core dependencies independent of the User and Auth repositories."""

from pathlib import Path
import re
import tomllib
from urllib.parse import unquote


def test_core_lock_has_no_user_or_auth_service_repository_dependencies():
    lock = Path(__file__).resolve().parents[1] / "uv.lock"
    denied = {"user-service", "auth-service", "operator-ban-store"}
    repo_path = re.compile(r"(?:^|[/:])(?:user|auth)[-_]service(?:\.git)?(?=$|[/@?#])", re.IGNORECASE)
    for package in tomllib.loads(lock.read_text())["package"]:
        assert package["name"] not in denied, package["name"]
        for source in package["source"].values():
            assert not repo_path.search(unquote(source)), source
