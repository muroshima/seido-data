"""push できなかったコミットは rescue/ のブランチに退避して、Issue で知らせる。"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("rescue_commits", SCRIPTS / "rescue_commits.py")
rescue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rescue)


def git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def clone(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    root = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(remote), str(root))
    git(root, "config", "user.name", "t")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "checkout", "-q", "-B", "main")
    git(root, "commit", "-q", "--allow-empty", "-m", "init")
    git(root, "push", "-q", "origin", "main")
    monkeypatch.chdir(root)
    for k, v in {"WORKFLOW": "update", "RUN_ID": "42", "RUN_URL": "u"}.items():
        monkeypatch.setenv(k, v)
    issues = []
    monkeypatch.setattr(
        rescue, "api", lambda method, path, data: issues.append(data) or {"number": 9}
    )
    return root, remote, issues


def test_commits_not_on_main_are_pushed_to_a_rescue_branch(clone):
    root, remote, issues = clone
    git(root, "commit", "-q", "--allow-empty", "-m", "巡回の結果")
    assert rescue.main() == 0
    assert git(remote, "log", "-1", "--format=%s", "rescue/update-42").strip() == "巡回の結果"
    assert len(issues) == 1 and "rescue/update-42" in issues[0]["title"]


def test_nothing_to_rescue_when_everything_is_on_main(clone):
    root, remote, issues = clone
    assert rescue.main() == 0
    assert "rescue/" not in git(remote, "branch", "--list")
    assert issues == []
