"""seido sync: ほかの機械と push がぶつかったら、データに限って機械で解く。"""

import subprocess

import pytest

from builder import gitsync


def git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def clones(tmp_path):
    """同じ main を持つ 2 台（自宅 PC と Mac）。"""
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    machines = []
    for name in ("pc", "mac"):
        root = tmp_path / name
        git(tmp_path, "clone", "-q", str(remote), str(root))
        git(root, "config", "user.name", "t")
        git(root, "config", "user.email", "t@example.invalid")
        git(root, "checkout", "-q", "-B", "main")
        machines.append(root)
    pc, mac = machines
    write(pc, "seido/a.md", "前回")
    write(pc, "registry/sources.csv", "id\n")
    git(pc, "add", "--all")
    git(pc, "commit", "-qm", "init")
    git(pc, "push", "-q", "origin", "main")
    git(mac, "pull", "-q", "origin", "main")
    return pc, mac


def write(root, path, text):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


def commit(root, path, text, message):
    if text is None:
        git(root, "rm", "-q", path)
    else:
        write(root, path, text)
        git(root, "add", path)
    git(root, "commit", "-qm", message)


def remote_file(root, path):
    git(root, "fetch", "-q", "origin")
    return git(root, "show", f"origin/main:{path}")


@pytest.mark.parametrize(("prefer", "kept"), [("upstream", "Mac"), ("mine", "PC")])
def test_conflict_in_data_is_resolved(clones, prefer, kept):
    pc, mac = clones
    commit(mac, "seido/a.md", "Mac", "mac")
    gitsync.sync(mac, "upstream")
    commit(pc, "seido/a.md", "PC", "pc")
    commit(pc, "seido/b.md", "PC だけ", "pc2")
    assert gitsync.sync(pc, prefer) == 1
    assert remote_file(pc, "seido/a.md") == kept
    assert remote_file(pc, "seido/b.md") == "PC だけ"  # ぶつからなかったコミットはそのまま
    assert not gitsync.rebasing(pc)


@pytest.mark.parametrize(("prefer", "exists"), [("upstream", False), ("mine", True)])
def test_page_deleted_on_one_side(clones, prefer, exists):
    pc, mac = clones
    commit(mac, "seido/a.md", None, "巡回で消えた")
    gitsync.sync(mac, "mine")
    commit(pc, "seido/a.md", "取り出した", "pc")
    gitsync.sync(pc, prefer)
    git(pc, "fetch", "-q", "origin")
    listed = git(pc, "ls-tree", "--name-only", "-r", "origin/main")
    assert ("seido/a.md" in listed.split()) is exists


def test_conflict_outside_data_stops(clones):
    pc, mac = clones
    commit(mac, "registry/sources.csv", "id\nmac\n", "mac")
    gitsync.sync(mac, "upstream")
    commit(pc, "registry/sources.csv", "id\npc\n", "pc")
    head = git(pc, "rev-parse", "HEAD")
    with pytest.raises(gitsync.SyncError, match="データ以外"):
        gitsync.sync(pc, "mine")
    assert not gitsync.rebasing(pc)
    assert git(pc, "rev-parse", "HEAD") == head
    assert remote_file(pc, "registry/sources.csv") == "id\nmac\n"


def test_rebase_stopped_without_conflict_is_aborted(clones, monkeypatch):
    """ぶつかったファイルが無いのに --continue が失敗し続けるときは、回し続けずに止める。"""
    pc, mac = clones
    commit(mac, "seido/a.md", "Mac", "mac")
    gitsync.sync(mac, "upstream")
    commit(pc, "seido/a.md", "PC", "pc")
    real = gitsync.run
    calls = []

    def run(root, *args):
        if args[-2:] == ("rebase", "--continue"):
            calls.append(args)
            if len(calls) > 3:
                raise AssertionError("--continue を回し続けた")
            return subprocess.CompletedProcess(args, 1, "", "hook failed")
        return real(root, *args)

    monkeypatch.setattr(gitsync, "run", run)
    with pytest.raises(gitsync.SyncError, match="ぶつかり以外"):
        gitsync.sync(pc, "mine")
    assert not gitsync.rebasing(pc)


def test_rebase_left_by_a_previous_job_is_cleared(clones):
    """前のジョブが載せ直しの途中で止まっても、次の sync は片付けてから載せ直す。"""
    pc, mac = clones
    commit(mac, "seido/a.md", "Mac", "mac")
    gitsync.sync(mac, "upstream")
    commit(pc, "seido/a.md", "PC", "pc")
    subprocess.run(["git", "pull", "-q", "--rebase", "origin", "main"], cwd=pc, capture_output=True)
    assert gitsync.rebasing(pc)
    write(pc, "seido/a.md", "PC")
    git(pc, "add", "seido/a.md")  # ぶつかりは解いたが、続ける前にジョブが止まった
    assert gitsync.sync(pc, "mine") == 1
    assert remote_file(pc, "seido/a.md") == "PC"
    assert not gitsync.rebasing(pc)
