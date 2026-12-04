"""push できなかったコミットを退避して、Issue で知らせる。

update・fill・fill-mac が失敗・取り消しで終わったときに呼ぶ。main より先に進んだコミットがあれば
rescue/<ワークフロー>-<run_id> のブランチに push し、Issue を立てる。次の実行の checkout や、
Mac の使い捨てのコンテナと一緒に消えないようにするため（#200）。

退避したコミットは `git rebase` か `git cherry-pick` で main に載せ直す。データのぶつかりは
`seido sync` と同じく解ける。
"""

import os
import subprocess
import sys

from report_failures import api


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True)


def main() -> int:
    if git("fetch", "--quiet", "origin", "main").returncode != 0:
        print("main を取れなかったので、先に進んだコミットを数えずに退避する", file=sys.stderr)
        base = "HEAD@{upstream}"
    else:
        base = "FETCH_HEAD"
    ahead = git("rev-list", "--count", f"{base}..HEAD").stdout.strip()
    if not ahead or ahead == "0":
        print("退避するコミットは無い")
        return 0
    branch = f"rescue/{os.environ['WORKFLOW']}-{os.environ['RUN_ID']}"
    push = git("push", "origin", f"HEAD:refs/heads/{branch}")
    if push.returncode != 0:
        print(f"退避の push にも失敗した: {push.stderr.strip()}", file=sys.stderr)
        return 1
    text = "\n".join(
        [
            f"{os.environ['WORKFLOW']} が失敗・取り消しで終わり、main に入っていないコミットが "
            f"{ahead} 件あったので `{branch}` に退避した。",
            "",
            "main に載せ直すには:",
            "```sh",
            f"git fetch origin {branch} && git checkout -B {branch} FETCH_HEAD",
            "uv run seido sync --prefer mine   # 巡回なら mine、取り出しなら upstream",
            "```",
            "",
            f"ログ: {os.environ['RUN_URL']}",
        ]
    )
    issue = api(
        "POST",
        "/issues",
        {"title": f"push できなかったコミットを {branch} に退避した", "body": text},
    )
    print(f"{branch} に {ahead} 件を退避し、#{issue['number']} を立てた")
    return 0


if __name__ == "__main__":
    sys.exit(main())
