"""積んだコミットを main に載せ直して push する（seido sync）。

巡回（update）と取り出し（fill）は、自宅 PC と Mac の別々の機械から main に push する。
同じページを両方が書き換えていると `git pull --rebase` がぶつかるので、データ（seido/・raw/）に
限って機械で解く。

- `upstream`: 先に push された方を残す。fill 同士がぶつかったとき（同じ本文からの取り出しなので、
  どちらでもよい）
- `mine`: 自分の方を残す。巡回がぶつかったとき（新しい本文の観測が正で、取り出しはやり直せる）

コードや対応表がぶつかったときは解かずに止める。
"""

import subprocess
import time
from pathlib import Path

DATA = ("seido/", "raw/")
PREFER = ("upstream", "mine")


class SyncError(Exception):
    pass


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)


def rebasing(root: Path) -> bool:
    path = run(root, "rev-parse", "--git-path", "rebase-merge").stdout.strip()
    return (root / path).exists()


def rebase(root: Path, prefer: str, remote: str = "origin", branch: str = "main") -> int:
    """remote の branch の上に載せ直す。データのぶつかりを解いた数を返す。"""
    # rebase の途中では、ours が取り込み先（先に push された方）、theirs が載せ直す自分のコミット
    side = "--ours" if prefer == "upstream" else "--theirs"
    if rebasing(root):
        # 前のジョブが載せ直しの途中で止まり、作業ディレクトリに残した（自宅 PC の runner・#209）
        run(root, "rebase", "--abort")
    result = run(root, "pull", "--rebase", remote, branch)
    resolved = 0
    while result.returncode != 0:
        if not rebasing(root):
            raise SyncError(f"git pull に失敗した: {result.stderr.strip()}")
        conflicted = run(root, "diff", "--name-only", "--diff-filter=U").stdout.split()
        if not conflicted:
            # ぶつかり以外の理由（hook など）で止まった。--continue を繰り返しても進まない（#196）
            run(root, "rebase", "--abort")
            raise SyncError(f"ぶつかり以外の理由で載せ直しが止まった: {result.stderr.strip()}")
        if any(not p.startswith(DATA) for p in conflicted):
            run(root, "rebase", "--abort")
            raise SyncError(f"データ以外がぶつかった: {conflicted}")
        for path in conflicted:
            # 残す側で消えていたら消す
            if run(root, "checkout", side, "--", path).returncode == 0:
                run(root, "add", "--", path)
            else:
                run(root, "rm", "--quiet", "--", path)
            resolved += 1
        staged = run(root, "diff", "--cached", "--quiet").returncode != 0
        if not staged:  # 解いた結果、このコミットに変更が残らなかった
            result = run(root, "rebase", "--skip")
        else:
            result = run(root, "-c", "core.editor=true", "rebase", "--continue")
    return resolved


def sync(root: Path, prefer: str, attempts: int = 3, remote: str = "origin") -> int:
    """載せ直して push する。push が先を越されたら、載せ直しからやり直す。"""
    for i in range(attempts):
        resolved = rebase(root, prefer, remote)
        push = run(root, "push", remote, "HEAD:main")
        if push.returncode == 0:
            return resolved
        if i + 1 < attempts:
            time.sleep(10 * (i + 1))
    raise SyncError(f"push できなかった: {push.stderr.strip()}")
