"""巡回はせず、制度の情報をまだ取り出していないページだけを LLM に回す（seido fill）。

日次の巡回（update）は GPU が空かない日に抽出を見送る。見送ったページは seido/ に
content_sha256 と食い違う facts_sha256（または空）を持って残るので、GPU が空いた時間に
それだけを取り直して取り出す。

- 取り直したページの本文が、前回の巡回のときと同じ（content_sha256 が一致する）ときだけ取り出す。
  変わっていたら触らない。本文の変化は次の巡回で観測として記録する
- 書き換えるのは seido/ の Markdown の項目と facts_sha256 だけ。raw/ と一覧（index.csv）は
  変わらない
- 取り出し待ちが尽きて時間と GPU が残っていれば、取り出し済みで支援内容に数字が無いページに
  金額を聞き直す（#228）。本文が巡回のときと同じで、本文に金額があるときだけ。一度見た本文は
  raw/<source_id>/numbers_asked.json に残し、同じ本文では聞き直さない
- GPU は Kaggle のジョブを優先する。ロックは CHUNK 秒ごとに手放し、その間に Kaggle のジョブが
  ロックを取っていたら、そこでやめる。初めから GPU が空いていなければ何もしない
"""

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import BUILDER_VERSION, extract, gitsync, webpage
from .model import Record, Seido, SourceInfo, check_publishable, front_code, front_name, render
from .sources import source_info, stopped_at, today
from .sources.webindex import PDF
from .store import read_front, read_sections, seido_dir

# 金額を聞き直した本文（{"<lg_code>/<record_id>": content_sha256}）
ASKED = "numbers_asked.json"
# fill が書き換える場所。raw/ は聞き直しの記録（ASKED）だけ
DATA = ("seido", "raw")

# ロックを持ち続ける秒数。過ぎたら手放し、Kaggle のジョブが待っていれば譲る
CHUNK = int(os.environ.get("SEIDO_FILL_CHUNK") or 600)
# 手放してから取り直すまでの秒数。ロックを待っているジョブが先に取れるように空ける
YIELD_SECONDS = 15
# LLM を取り直す（CHUNK を過ぎていれば譲る）までに回すページ数
PAGES_PER_STEP = 20
# 1 つの取得元で続けてこの数のページが失敗したら、LLM の不調とみてその取得元をやめる
MAX_PAGE_FAILURES = 3


def pending(root: Path, source_id: str) -> list[Path]:
    """この取得元の、制度の情報がまだ今の本文から取り出されていないページ。"""
    found = []
    for path in sorted((root / "seido").glob(f"*/*/{source_id}/*.md")):
        front = read_front(path)
        if front.get("content_sha256") and front.get("facts_sha256") != front["content_sha256"]:
            found.append(path)
    return found


def page_text(url: str, fmt: str) -> str:
    """巡回（webindex）と同じやり方で取ったページの本文。"""
    if fmt == PDF:
        from . import http

        return webpage.pdf_text(http.get(url))
    return webpage.fetch(url).text


def load_record(root: Path, source_id: str, path: Path) -> Record:
    """seido/ の Markdown と raw/ の JSON から、書き出したときの Record を組み立て直す。"""
    front = read_front(path)
    raw_path = root / "raw" / source_id / front_code(front) / f"{path.stem}.json"
    return Record(
        lg_code=front_code(front),
        lg_name=front_name(front),
        record_id=path.stem,
        raw=json.loads(raw_path.read_text(encoding="utf-8")),
        seido=Seido(
            title=front["title"],
            support=front.get("support"),
            url=front.get("url"),
            source_updated=front.get("source_updated"),
            sections=read_sections(path),
            facts_sha256=front.get("facts_sha256"),
        ),
    )


def fill_source(
    root: Path, info: SourceInfo, fmt: str, paths: list[Path], llm, deadline: float
) -> tuple[int, int]:
    """1 つの取得元の待ちページを取り出す。(取り出した数, 本文が変わったか取れずに見送った数)。"""
    done = changed = failures = 0
    # 取り出しは金額の聞き直しまで済ませるので、聞き直しの記録にも残す（#228）
    asked = read_asked(root, info.name)
    try:
        for path in paths:
            if time.monotonic() > deadline:
                break
            record = load_record(root, info.name, path)
            sha = record.raw["content_sha256"]
            try:
                text = page_text(record.raw["url"], fmt)
            except Exception:  # noqa: BLE001 消えたページや一時的な失敗は、次の巡回で観測する
                changed += 1
                continue
            if hashlib.sha256(text.encode()).hexdigest() != sha:
                changed += 1
                continue
            record.source_text = text
            assert record.seido is not None
            try:
                facts = extract.extract(llm, record.raw["title"], text)
                record.seido.sections = facts.sections
                record.seido.facts_sha256 = sha
                check_publishable(record, info)
            except Exception as e:  # noqa: BLE001 1 ページの失敗で、同じ取得元の残りを止めない
                # 毎回同じページで失敗しても、後ろのページには進む。続けて失敗するなら LLM の
                # 側の不調とみて、この取得元をやめる
                failures += 1
                print(f"{info.name}: {path.name} の取り出し失敗（{e}）", file=sys.stderr)
                if failures >= MAX_PAGE_FAILURES:
                    raise
                continue
            failures = 0
            target = seido_dir(root, info.name, record.lg_code) / path.name
            target.write_text(render(record, info), encoding="utf-8")
            key = f"{record.lg_code}/{record.record_id}"
            if facts.numbers_settled and not has_numbers(facts.sections):
                asked[key] = sha  # 聞き直しても入らなかった。同じ回の後ろで聞き直さない
            done += 1
    finally:
        write_asked(root, info.name, asked)
    return done, changed


def asked_path(root: Path, source_id: str) -> Path:
    return root / "raw" / source_id / ASKED


def read_asked(root: Path, source_id: str) -> dict[str, str]:
    path = asked_path(root, source_id)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def write_asked(root: Path, source_id: str, asked: dict[str, str]) -> None:
    if not asked or asked == read_asked(root, source_id):
        return
    path = asked_path(root, source_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(dict(sorted(asked.items())), ensure_ascii=False, indent=0)
    path.write_text(text + "\n", encoding="utf-8")


def has_numbers(sections: dict[str, str]) -> bool:
    return bool(extract.DIGIT.search(sections.get("支援内容") or ""))


def lacking_numbers(root: Path, source_id: str) -> list[Path]:
    """取り出し済みで支援内容に数字が無く、今の本文ではまだ金額を聞き直していないページ。"""
    asked = read_asked(root, source_id)
    found = []
    for path in sorted((root / "seido").glob(f"*/*/{source_id}/*.md")):
        front = read_front(path)
        sha = front.get("content_sha256")
        if not sha or front.get("facts_sha256") != sha:
            continue  # 取り出し待ち。取り出すときに聞き直しが効く
        if asked.get(f"{front_code(front)}/{path.stem}") == sha:
            continue
        if has_numbers(read_sections(path)):
            continue
        found.append(path)
    return found


def ask_numbers_source(
    root: Path, info: SourceInfo, fmt: str, paths: list[Path], llm, deadline: float
) -> tuple[int, int]:
    """取り出し済みのページに金額を聞き直す。(書き換えた数, 本文が変わったか取れずに見送った数)。"""
    asked = read_asked(root, info.name)
    done = changed = failures = 0
    try:
        for path in paths:
            if time.monotonic() > deadline:
                break
            record = load_record(root, info.name, path)
            sha = record.raw["content_sha256"]
            try:
                text = page_text(record.raw["url"], fmt)
            except Exception:  # noqa: BLE001 消えたページや一時的な失敗は、次の巡回で観測する
                changed += 1
                continue
            key = f"{record.lg_code}/{record.record_id}"
            if hashlib.sha256(text.encode()).hexdigest() != sha:
                # 次の巡回で取り出し直し、そのときに聞き直しが効く。取るたびに変わるページを
                # 毎回取り直さないよう、巡回の本文では聞き直さないことにする
                asked[key] = sha
                changed += 1
                continue
            if not extract.lacks_numbers(text, None):
                asked[key] = sha  # 本文に金額が無い。聞いても入らない
                continue
            record.source_text = text
            assert record.seido is not None
            try:
                found = extract.ask_numbers(llm, record.raw["title"], text, record.seido.sections)
            except Exception as e:  # noqa: BLE001 1 ページの失敗で、同じ取得元の残りを止めない
                failures += 1
                print(f"{info.name}: {path.name} の聞き直し失敗（{e}）", file=sys.stderr)
                if failures >= MAX_PAGE_FAILURES:
                    raise
                continue
            failures = 0
            before = record.seido.sections
            merged = {**before, **found}
            order = [k for k in extract.FACT_SECTIONS if k in merged]
            record.seido.sections = {k: merged[k] for k in order}
            try:
                check_publishable(record, info)
            except ValueError as e:
                # 答えは変わらないので、聞き直し続けない。前の項目のまま残す
                print(f"{info.name}: {path.name} の聞き直しを使わない（{e}）", file=sys.stderr)
                record.seido.sections = before
                found = {}
            if not has_numbers(record.seido.sections):
                # 入らなかった。書き足せたページは支援内容の数字で外れるので記録しない
                # （巡回の書き換えで書き足した分が消えたら、また聞き直せる）
                asked[key] = sha
            if found:
                target = seido_dir(root, info.name, record.lg_code) / path.name
                target.write_text(render(record, info), encoding="utf-8")
                done += 1
    finally:
        write_asked(root, info.name, asked)
    return done, changed


@contextlib.contextmanager
def chunked_session():
    """GPU のロックを CHUNK 秒ずつ持つ。llm() が今のクライアントを返し、None なら譲ってやめる。"""
    stack = contextlib.ExitStack()
    state = {"llm": None, "since": 0.0, "first": True}

    def llm():
        if state["llm"] is not None and time.monotonic() - state["since"] < CHUNK:
            return state["llm"]
        if state["llm"] is not None:
            stack.close()  # 手放して、待っているジョブに譲る
            state["llm"] = None
            time.sleep(YIELD_SECONDS)
        try:
            state["llm"] = stack.enter_context(extract.session())
        except extract.GPUBusy:
            return None
        state["since"] = time.monotonic()
        return state["llm"]

    try:
        yield llm
    finally:
        stack.close()


def run(
    root: Path,
    sources: list[dict],
    entities: list[dict],
    budget: float,
    do_commit: bool,
    from_end: bool = False,
    sync_every: float | None = None,
) -> int:
    from .cli import uncommitted

    if do_commit and (dirty := uncommitted(root)):
        print(f"未コミットの変更があるのでコミットできない:\n{dirty}", file=sys.stderr)
        return 1
    rows = [
        s for s in sources if s["status"] == "取込中" and not stopped_at(s) and s["kind"] == "web"
    ]
    todo = [(s, p) for s in rows if (p := pending(root, s["source_id"]))]
    if from_end:  # 自宅 PC は前から、Mac は後ろから回し、待ちが尽きるまで重ならないようにする
        todo.reverse()
    print(f"取り出し待ち: {sum(len(p) for _, p in todo)} ページ / {len(todo)} 取得元")
    deadline = time.monotonic() + budget
    state = {"synced": time.monotonic(), "total": 0, "failed": []}
    extract.GPU_LOCK_WAIT = 0  # 空いていなければ待たない（Kaggle が優先）
    with chunked_session() as llm:
        stopped = drain(
            root,
            [row for row, _ in todo],
            entities,
            FILL,
            llm,
            deadline,
            do_commit,
            sync_every,
            state,
        )
        if not stopped and time.monotonic() < deadline:
            # 取り出し待ちが尽きた。残った時間で、金額の抜けたページに聞き直す（#228）
            # 取得元ごとに seido/ を探すと遅いので、ページのある取得元に先に絞る
            with_pages = {d.name for d in (root / "seido").glob("*/*/*") if d.is_dir()}
            order = [r for r in rows if r["source_id"] in with_pages]
            if from_end:
                order.reverse()
            drain(root, order, entities, NUMBERS, llm, deadline, do_commit, sync_every, state)
    print(f"合わせて {state['total']} ページを書き換えた")
    return 2 if state["failed"] else 0


@dataclass(frozen=True)
class Phase:
    select: Callable[[Path, str], list[Path]]
    step: Callable[..., tuple[int, int]]
    done: str  # 「{n} ページ{done}」
    subject: str  # コミットの件名（取得元の名前のあと）


FILL = Phase(
    pending,
    fill_source,
    "から制度の情報を取り出した",
    "前回の巡回で取った本文から制度の情報を取り出す",
)
NUMBERS = Phase(
    lacking_numbers,
    ask_numbers_source,
    "に金額を聞き直して書き足した",
    "金額が抜けていた項目を聞き直す",
)


def drain(root, rows, entities, phase, llm, deadline, do_commit, sync_every, state) -> bool:
    """取得元を順に回す。GPU を譲ってやめたら True。"""
    from .cli import git

    for row in rows:
        if time.monotonic() > deadline:
            return False
        sid = row["source_id"]
        paths = phase.select(root, sid)
        if not paths:
            continue  # 仕事の無い取得元では取り込まず、GPU も取らない
        if llm() is None:
            print("GPU が使われているので、ここでやめる")
            return True
        info = source_info(row, entities)
        gave_back = False
        try:
            # 取り込みは、書いたページをコミットしてあるときだけ
            synced_due = sync_every is not None and time.monotonic() - state["synced"] > sync_every
            if do_commit and synced_due:
                state["synced"] = time.monotonic()
                try:
                    # ほかの機械が同じ取得元を取り出していれば、ここで取り込んで飛ばす
                    gitsync.sync(root, "upstream")
                except gitsync.SyncError as e:
                    print(f"取り込みと push に失敗した（あとでやり直す）: {e}", file=sys.stderr)
                # 取り込んだ分（ほかの機械が先に取り出した分など）を除くため取り直す（#198）
                paths = phase.select(root, sid)
            # 1 取得元の途中でも CHUNK を過ぎたら譲れるよう、少しずつ回す
            for i in range(0, len(paths), PAGES_PER_STEP):
                client = llm()
                if client is None:
                    gave_back = True
                    break
                if time.monotonic() > deadline:
                    break
                try:
                    done, changed = phase.step(
                        root, info, row["format"], paths[i : i + PAGES_PER_STEP], client, deadline
                    )
                except Exception as e:  # noqa: BLE001 1 つの取得元の失敗で、ほかを止めない
                    print(f"{sid}: 取り出し失敗（{e}）", file=sys.stderr)
                    state["failed"].append(sid)
                    # 書いたページは残す（1 ページずつ検査してから書いている）
                    break
                state["total"] += done
                if done:
                    print(f"{sid}: {done} ページ{phase.done}")
                if changed:
                    print(
                        f"{sid}: {changed} ページは本文が変わったか取れなかったので次の巡回に回す"
                    )
        finally:
            # LLM の起動に失敗して抜けるときも、書いたページはコミットしておく（#198）
            if do_commit and git(root, "status", "--porcelain", "--", *DATA).strip():
                commit(root, info, phase.subject)
        if gave_back:
            print("GPU が使われているので、ここでやめる")
            return True
    return False


def commit(root: Path, info: SourceInfo, subject: str) -> None:
    message = "\n".join(
        [
            f"{info.name}: {subject}",
            "",
            f"Source: {info.name}",
            f"Source-Url: {info.url}",
            f"Extracted: {today().isoformat()}",
            f"Builder-Version: {BUILDER_VERSION}",
        ]
    )
    subprocess.run(["git", "add", "--", *DATA], cwd=root, check=True)
    subprocess.run(["git", "commit", "--quiet", "-m", message, "--", *DATA], cwd=root, check=True)
