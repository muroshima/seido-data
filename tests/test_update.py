"""seido update: 対応表の取得元を回し、書き出してコミットする流れ。"""

import json
import shutil
import subprocess
import urllib.error
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from builder import cli, registry
from builder.model import Record, Seido
from builder.sources import Fetched

ROOT = Path(__file__).resolve().parents[1]


def rec(lg: str, rid: str) -> Record:
    s = Seido(title=rid, support="金銭", url=None, source_updated=None, sections={"概要": rid})
    return Record(lg_code=lg, lg_name="", record_id=rid, raw={"t": rid}, seido=s)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """registry/ だけを持つ git リポジトリ。取得元は 2 つで、片方は失敗する。"""
    shutil.copytree(ROOT / "registry", tmp_path / "registry")
    run = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("config", "user.name", "t")
    run("config", "user.email", "t@example.invalid")
    run("add", "registry")
    run("commit", "-qm", "init")

    def fetch_ok(row):
        return Fetched(date(2026, 1, 1), {"132101": [rec("132101", "a")]})

    def fetch_ng(row):
        raise OSError("timeout")

    def fetch_outside(row):
        return Fetched(date(2026, 1, 1), {"131016": [rec("131016", "z")]})  # covers は 131148

    loaders = {
        "tokyo-ods-support-132101": SimpleNamespace(fetch=fetch_ok),
        "tokyo-ods-support-132136": SimpleNamespace(fetch=fetch_ng),
        "tokyo-ods-support-131148": SimpleNamespace(fetch=fetch_outside),
    }
    monkeypatch.setattr(cli, "loader_for", lambda row: loaders.get(row["source_id"]))
    return tmp_path, run


def test_one_failure_does_not_stop_others(repo):
    root, run = repo
    ids = ["tokyo-ods-support-132136", "tokyo-ods-support-131148", "tokyo-ods-support-132101"]
    assert cli.main(["--root", str(root), "update", *ids, "--commit"]) == 2
    log = subprocess.run(
        ["git", "log", "-1", "--format=%ad%n%B", "--date=iso", "--", "raw"],
        cwd=root,
        capture_output=True,
        text=True,
    ).stdout
    assert log.startswith("2026-01-01 00:00:00 +0900")
    assert "Source: tokyo-ods-support-132101" in log
    md = (root / "seido/13/132101/tokyo-ods-support-132101/a.md").read_text(encoding="utf-8")
    assert "lg_name: 小金井市" in md  # 自治体名は対応表から入れる
    # covers の範囲外を返した取得元は何も書かない
    assert not (root / "seido/13/131016/tokyo-ods-support-131148").exists()


def test_refuses_dirty_index(repo):
    root, run = repo
    (root / "README.md").write_text("x")
    run("add", "README.md")
    assert cli.main(["--root", str(root), "update", "tokyo-ods-support-132101", "--commit"]) == 1
    assert not (root / "seido").exists()


def test_unknown_source_is_rejected(repo):
    root, _ = repo
    assert cli.main(["--root", str(root), "update", "no-such-source"]) == 1


def test_daily_skips_stopped_and_not_ingesting():
    """--daily は「取込中」かつ更新が止まっていない取得元だけを回す。"""
    _, sources = registry.load(ROOT)
    daily = cli.daily_sources(sources)
    assert "tokyo-kosodate-registry" not in daily  # 取込中だが更新停止
    assert "tokyo-hojokin-search" not in daily  # 取込予定
    assert "tokyo-ods-support-131148" not in daily  # 取込中だが更新停止
    assert {"fussa-opendata-kyufu", "taito-teate-josei"} <= set(daily)
    by_id = {s["source_id"]: s for s in sources}
    assert all(by_id[i]["status"] == "取込中" and not cli.stopped_at(by_id[i]) for i in daily)


def test_stopped_source_commits_at_stopped_date(repo, monkeypatch):
    """更新が止まった取得元は、ローダーの観測日ではなく止まった日でコミットする。"""
    root, _ = repo
    stopped = SimpleNamespace(
        fetch=lambda row: Fetched(date(2026, 1, 1), {"131148": [rec("131148", "a")]})
    )
    monkeypatch.setattr(
        cli, "loader_for", lambda row: {"tokyo-ods-support-131148": stopped}.get(row["source_id"])
    )
    assert cli.main(["--root", str(root), "update", "tokyo-ods-support-131148", "--commit"]) == 0
    log = subprocess.run(
        ["git", "log", "-1", "--format=%ad", "--date=short", "--", "raw"],
        cwd=root,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert log == "2025-03-31"


def test_web_sources_are_extracted_regardless_of_publish(repo, monkeypatch):
    """千代田区のように本文の利用が自由な取得元でも、巡回したなら事実を取り出す。"""
    root, _ = repo
    calls = []

    def fill(root_, sid, records, llm_session, deadline=None):
        calls.append(sid)
        return 0

    with_text = rec("131016", "a")
    with_text.source_text = "本文"
    monkeypatch.setattr(cli.extract, "fill", fill)
    monkeypatch.setattr(
        cli,
        "loader_for",
        lambda row: SimpleNamespace(
            fetch=lambda r: (
                Fetched(date(2026, 1, 1), {"131016": [with_text]})
                if r["source_id"] == "chiyoda-teate-josei"
                else Fetched(date(2026, 1, 1), {"132101": [rec("132101", "b")]})
            )
        ),
    )
    ids = ["chiyoda-teate-josei", "tokyo-ods-support-132101"]
    assert cli.main(["--root", str(root), "update", *ids]) == 0
    assert calls == ["chiyoda-teate-josei"]  # 本文を持たない CSV の取り込みは対象外


def test_busy_gpu_writes_crawl_results_and_stops_waiting(repo, monkeypatch):
    """GPU が空かない日は巡回の結果だけを書き、同じ実行のほかの取得元では GPU を待たない。"""
    root, _ = repo
    sessions = []

    def fill(root_, sid, records, llm_session, deadline=None):
        sessions.append((sid, llm_session))
        if llm_session is not None:
            raise cli.extract.GPUBusy("GPU が 3600 秒空かなかった")
        return 0

    def web(lg):
        r = rec(lg, "a")
        r.raw = {"url": "u", "title": "a", "content_sha256": "0", "content_length": 2}
        r.seido.sections = {}
        r.source_text = "本文"
        return Fetched(date(2026, 1, 1), {lg: [r]})

    monkeypatch.setattr(cli.extract, "fill", fill)
    monkeypatch.setattr(
        cli,
        "loader_for",
        lambda row: SimpleNamespace(
            fetch=lambda r: web({"chiyoda-teate-josei": "131016"}.get(r["source_id"], "131024"))
        ),
    )
    ids = ["chiyoda-teate-josei", "chuo-kosodate-teate"]
    assert cli.main(["--root", str(root), "update", *ids, "--extract"]) == 0
    assert [(sid, s is None) for sid, s in sessions] == [
        ("chiyoda-teate-josei", False),  # GPU を待って空かなかった
        ("chiyoda-teate-josei", True),  # 巡回の結果だけを書く
        ("chuo-kosodate-teate", True),  # もう待たない
    ]
    assert (root / "seido/13/131016/chiyoda-teate-josei/a.md").exists()
    assert (root / "seido/13/131024/chuo-kosodate-teate/a.md").exists()


def test_ollama_failure_is_not_treated_as_busy_gpu(repo, monkeypatch):
    """GPU は取れたが Ollama が起動しないなどの失敗は、その取得元の失敗として扱う。"""
    root, _ = repo

    def fill(root_, sid, records, llm_session, deadline=None):
        if llm_session is not None:
            raise TimeoutError("Ollama が起動しない")
        return 0

    r = rec("131016", "a")
    r.source_text = "本文"
    monkeypatch.setattr(cli.extract, "fill", fill)
    monkeypatch.setattr(
        cli,
        "loader_for",
        lambda row: SimpleNamespace(fetch=lambda _: Fetched(date(2026, 1, 1), {"131016": [r]})),
    )
    assert cli.main(["--root", str(root), "update", "chiyoda-teate-josei", "--extract"]) == 2
    assert not list((root / "seido").glob("*/*/*/*.md"))


def test_index_is_committed_with_the_source(repo):
    """制度の一覧（seido/<都道府県>/index.csv）は、制度ファイルと同じコミットで更新する。"""
    root, run = repo
    assert cli.main(["--root", str(root), "update", "tokyo-ods-support-132101", "--commit"]) == 0
    files = subprocess.run(
        [
            "git",
            "show",
            "--name-only",
            "--format=",
            "HEAD~1",
        ],  # HEAD は巡回の記録（observations.csv）
        cwd=root,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert "seido/13/index.csv" in files
    assert not (root / "seido/index.csv").exists()
    lines = (root / "seido/13/index.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("path,lg_code,lg_name,title,")
    assert lines[1].startswith(
        "seido/13/132101/tokyo-ods-support-132101/a.md,132101,小金井市,a,金銭,"
    )


def test_repository_index_is_fresh():
    """コミットされている seido/<都道府県>/index.csv が制度ファイルと一致すること。"""
    from builder.store import index_csv, index_prefs

    prefs = index_prefs(ROOT)
    assert sorted(p.parent.name for p in (ROOT / "seido").glob("*/index.csv")) == prefs
    assert not (ROOT / "seido" / "index.csv").exists()
    for pref in prefs:
        actual = (ROOT / "seido" / pref / "index.csv").read_text(encoding="utf-8")
        assert actual == index_csv(ROOT, pref), "uv run seido index で作り直す"


def test_removed_files_are_logged_with_reason(repo, monkeypatch):
    """巡回で消した制度ファイルは、理由とともに removed.csv に残り、同じコミットに入る。"""
    root, run = repo
    sid = "tokyo-ods-support-132101"
    two = Fetched(date(2026, 1, 1), {"132101": [rec("132101", "a"), rec("132101", "b")]})
    one = Fetched(date(2026, 1, 2), {"132101": [rec("132101", "a")]})
    fetched = iter([two, one])
    monkeypatch.setattr(
        cli, "loader_for", lambda row: SimpleNamespace(fetch=lambda row: next(fetched))
    )
    args = ["--root", str(root), "update", sid, "--commit"]
    assert cli.main(args) == 0
    assert not (root / "seido/13/removed.csv").exists()
    # 急減でない削除は、--allow-drop を付けた回でも一覧から消えたものとして残す
    assert cli.main([*args, "--allow-drop", sid]) == 0
    lines = (root / "seido/13/removed.csv").read_text(encoding="utf-8").splitlines()
    assert lines == [
        "removed_on,path,lg_code,lg_name,title,source,reason",
        f"2026-01-02,seido/13/132101/{sid}/b.md,132101,小金井市,b,{sid},listing",
    ]
    last = run("log", "-1", "--format=%H", "--", "raw").stdout.decode().strip()
    files = run("show", "--name-only", "--format=", last).stdout.decode().split()
    assert "seido/13/removed.csv" in files
    assert not run("status", "--porcelain").stdout


def test_sources_are_submitted_round_robin_by_host():
    by_id = {
        "a1": {"url": "https://a.example/1"},
        "a2": {"url": "https://a.example/2"},
        "a3": {"url": "https://a.example/3"},
        "b1": {"url": "https://b.example/1"},
        "c1": {"url": "https://c.example/1"},
    }
    assert cli.by_host_round_robin(list(by_id), by_id) == ["a1", "b1", "c1", "a2", "a3"]


def test_sources_not_fetched_in_time_are_left_for_next_run(repo, monkeypatch):
    """実行の上限時間を過ぎたら、取れていない取得元も、取れた取得元も書き換えずに次の実行に回す。"""
    import threading

    root, run = repo
    release = threading.Event()

    def slow(row):
        release.wait(5)
        return Fetched(date(2026, 1, 1), {"132136": [rec("132136", "s")]})

    def quick(code):
        return SimpleNamespace(
            fetch=lambda row: Fetched(date(2026, 1, 1), {code: [rec(code, "a")]})
        )

    loaders = {
        "tokyo-ods-support-132101": quick("132101"),
        "tokyo-ods-support-132136": SimpleNamespace(fetch=slow),
        "tokyo-ods-support-131148": quick("131148"),
    }
    monkeypatch.setattr(cli, "loader_for", lambda row: loaders.get(row["source_id"]))
    monkeypatch.setattr(cli, "RUN_BUDGET", 0.5)
    try:
        ids = list(loaders)
        assert cli.main(["--root", str(root), "update", *ids, "--commit"]) == 0
        assert cli.http.STOP.is_set()
    finally:
        release.set()
        cli.http.STOP.clear()
    assert (root / "seido/13/132101/tokyo-ods-support-132101/a.md").exists()
    assert not (root / "seido/13/132136").exists()
    # 上限より前に取れていても、順番が上限の後なら書かない
    assert not (root / "seido/13/131148").exists()


@pytest.mark.parametrize(
    ("before", "after", "drop"),
    [(0, 0, False), (1, 0, True), (3, 1, False), (6, 3, False), (6, 2, True), (49, 0, True)],
)
def test_sharp_drop(before, after, drop):
    assert cli.sharp_drop(before, after) is drop


def test_sharp_drop_stops_writing_and_is_reported(repo, monkeypatch, tmp_path_factory):
    """作り替えたサイトが空の一覧を返しても、前回の制度をまとめて削除しない。"""
    root, run = repo
    sid = "tokyo-ods-support-132101"
    many = Fetched(date(2026, 1, 1), {"132101": [rec("132101", c) for c in "abcdef"]})
    empty = Fetched(date(2026, 1, 2), {"132101": []})
    fetched = iter([many, empty, empty])
    monkeypatch.setattr(
        cli, "loader_for", lambda row: SimpleNamespace(fetch=lambda row: next(fetched))
    )
    failed_file = tmp_path_factory.mktemp("out") / "failed.tsv"
    monkeypatch.setattr(cli, "FAILED_FILE", str(failed_file))
    assert cli.main(["--root", str(root), "update", sid, "--commit"]) == 0
    assert cli.main(["--root", str(root), "update", sid, "--commit"]) == 2
    assert len(list((root / "seido/13/132101" / sid).glob("*.md"))) == 6
    assert failed_file.read_text(encoding="utf-8").startswith(
        f"{sid}\tSharpDrop: 制度ページが前回 6 件から 0 件"
    )
    # 意図した減少なら書き込める
    args = ["--root", str(root), "update", sid, "--commit", "--allow-drop", sid]
    assert cli.main(args) == 0
    assert not list((root / "seido/13/132101" / sid).glob("*.md"))


def test_daily_order_rotates_by_day():
    """並びは日ごとに変わり、同じ日なら同じ。後ろに来る取得元が毎日同じにならない。"""
    ids = [f"s{i}" for i in range(50)]
    day1, day2 = date(2026, 11, 27), date(2026, 11, 28)
    assert sorted(cli.rotate(ids, day1)) == sorted(ids)
    assert cli.rotate(ids, day1) == cli.rotate(ids, day1)
    assert set(cli.rotate(ids, day1)[-10:]) != set(cli.rotate(ids, day2)[-10:])


def test_single_page_gone_for_days_is_removed(repo, monkeypatch, tmp_path_factory):
    """制度ページそのものを登録した行は、ページが 3 日続けて見つからなければ削除する。"""
    root, run = repo
    sid = "ojiya-d5"  # format が html-page の行
    # 事実だけを置く行なので、raw は題名だけ・節は空にする
    seido = Seido(title="p", support="金銭", url=None, source_updated=None, sections={})
    record = Record(lg_code="152081", lg_name="", record_id="p", raw={"title": "p"}, seido=seido)
    page = Fetched(date(2026, 1, 1), {"152081": [record]})

    def gone(row):
        raise urllib.error.HTTPError(row["url"], 404, "Not Found", {}, None)

    fetch = SimpleNamespace(fetch=lambda row: page)
    monkeypatch.setattr(cli, "loader_for", lambda row: fetch)
    failed_file = tmp_path_factory.mktemp("out") / "failed.tsv"
    monkeypatch.setattr(cli, "FAILED_FILE", str(failed_file))
    args = ["--root", str(root), "update", sid, "--commit"]
    md = root / "seido/15/152081" / sid / "p.md"
    marker = root / "raw" / sid / "gone.json"

    assert cli.main(args) == 0 and md.exists()
    fetch.fetch = gone
    for day in (1, 2):
        monkeypatch.setattr(cli, "today", lambda day=day: date(2026, 1, day))
        assert cli.main(args) == 2
        assert md.exists()
        assert (
            f"PageGone: 制度ページが HTTP 404（2026-01-01 から {day} 日）"
            in failed_file.read_text()
        )
    assert json.loads(marker.read_text())["since"] == "2026-01-01"
    monkeypatch.setattr(cli, "today", lambda: date(2026, 1, 3))
    assert cli.main(args) == 0
    assert not md.exists()
    removed = (root / "seido/15/removed.csv").read_text(encoding="utf-8").splitlines()
    path = f"seido/15/152081/{sid}/p.md"
    assert removed[1:] == [f"2026-01-03,{path},152081,小千谷市,p,{sid},page-gone"]
    assert cli.main(args) == 0  # 削除したあとは失敗として知らせない
    assert not run("status", "--porcelain").stdout

    # ページが戻ったら取り込み直し、印を消す
    fetch.fetch = lambda row: page
    assert cli.main(args) == 0
    assert md.exists() and not marker.exists()
    assert not run("status", "--porcelain").stdout


def test_listing_gone_for_days_is_removed(repo, monkeypatch, tmp_path_factory):
    """一覧ページそのものが 3 日続けて見つからなければ、辿っていた制度ページも削除する。"""
    root, run = repo
    sid = "kagawa-pref-d4"  # format が html の行（香川県は 2026-12-22 に転送なしで一覧を消した）
    seido = Seido(title="p", support="金銭", url=None, source_updated=None, sections={})
    record = Record(lg_code="370002", lg_name="", record_id="p", raw={"title": "p"}, seido=seido)
    page = Fetched(date(2026, 1, 1), {"370002": [record]})

    def gone(row):
        raise urllib.error.HTTPError(row["url"], 404, "Not Found", {}, None)

    fetch = SimpleNamespace(fetch=lambda row: page)
    monkeypatch.setattr(cli, "loader_for", lambda row: fetch)
    failed_file = tmp_path_factory.mktemp("out") / "failed.tsv"
    monkeypatch.setattr(cli, "FAILED_FILE", str(failed_file))
    args = ["--root", str(root), "update", sid, "--commit"]
    md = root / "seido/37/370002" / sid / "p.md"

    assert cli.main(args) == 0 and md.exists()
    fetch.fetch = gone
    for day in (1, 2):
        monkeypatch.setattr(cli, "today", lambda day=day: date(2026, 1, day))
        assert cli.main(args) == 2
        assert md.exists()
        assert f"PageGone: 一覧ページが HTTP 404（2026-01-01 から {day} 日）" in (
            failed_file.read_text()
        )
    monkeypatch.setattr(cli, "today", lambda: date(2026, 1, 3))
    assert cli.main(args) == 0
    assert not md.exists()
    assert not run("status", "--porcelain").stdout


def test_gone_is_only_for_web_pages(repo, monkeypatch, tmp_path_factory):
    """オープンデータなど Web の一覧ではない取得元の 404 は、消失として数えずに失敗で知らせる。"""
    root, _ = repo
    sid = "fussa-opendata-kyufu"

    def gone(row):
        raise urllib.error.HTTPError(row["url"], 404, "Not Found", {}, None)

    monkeypatch.setattr(cli, "loader_for", lambda row: SimpleNamespace(fetch=gone))
    failed_file = tmp_path_factory.mktemp("out") / "failed.tsv"
    monkeypatch.setattr(cli, "FAILED_FILE", str(failed_file))
    assert cli.main(["--root", str(root), "update", sid, "--commit"]) == 2
    assert "HTTPError: HTTP Error 404" in failed_file.read_text()
    assert not (root / "raw" / sid / "gone.json").exists()


def test_gone_counts_days_seen_not_calendar_days(repo, monkeypatch):
    """巡回が飛んだ日は数えない。同じ日に何度見ても 1 日と数える。"""
    root, run = repo
    sid = "ojiya-d5"
    seido = Seido(title="p", support="金銭", url=None, source_updated=None, sections={})
    record = Record(lg_code="152081", lg_name="", record_id="p", raw={"title": "p"}, seido=seido)
    page = Fetched(date(2026, 1, 1), {"152081": [record]})

    def gone(row):
        raise urllib.error.HTTPError(row["url"], 404, "Not Found", {}, None)

    fetch = SimpleNamespace(fetch=lambda row: page)
    monkeypatch.setattr(cli, "loader_for", lambda row: fetch)
    args = ["--root", str(root), "update", sid, "--commit"]
    md = root / "seido/15/152081" / sid / "p.md"
    assert cli.main(args) == 0
    fetch.fetch = gone
    for day in (1, 1, 5):  # 2〜4 日は巡回が無かった
        monkeypatch.setattr(cli, "today", lambda day=day: date(2026, 1, day))
        assert cli.main(args) == 2
        assert md.exists()
    marker = json.loads((root / "raw" / sid / "gone.json").read_text())
    assert marker["seen"] == ["2026-01-01", "2026-01-05"]
    assert not run("status", "--porcelain").stdout
    monkeypatch.setattr(cli, "today", lambda: date(2026, 1, 6))
    assert cli.main(args) == 0
    assert not md.exists()
    # 削除したあとは、印に日を書き足さず、コミットも作らない
    head = run("log", "-1", "--format=%H", "--", "raw", "seido/1*").stdout
    monkeypatch.setattr(cli, "today", lambda: date(2026, 1, 7))
    assert cli.main(args) == 0
    assert run("log", "-1", "--format=%H", "--", "raw", "seido/1*").stdout == head


def test_gone_count_restarts_when_url_is_fixed(repo, monkeypatch):
    """対応表の URL を直したら、直した先が 404 でも前の URL の日数を引き継がない。"""
    root, run = repo
    sid = "ojiya-d5"
    seido = Seido(title="p", support="金銭", url=None, source_updated=None, sections={})
    record = Record(lg_code="152081", lg_name="", record_id="p", raw={"title": "p"}, seido=seido)
    page = Fetched(date(2026, 1, 1), {"152081": [record]})

    def gone(row):
        raise urllib.error.HTTPError(row["url"], 404, "Not Found", {}, None)

    fetch = SimpleNamespace(fetch=lambda row: page)
    monkeypatch.setattr(cli, "loader_for", lambda row: fetch)
    args = ["--root", str(root), "update", sid, "--commit"]
    md = root / "seido/15/152081" / sid / "p.md"
    assert cli.main(args) == 0
    fetch.fetch = gone
    for day in (1, 2):
        monkeypatch.setattr(cli, "today", lambda day=day: date(2026, 1, day))
        assert cli.main(args) == 2
    marker = root / "raw" / sid / "gone.json"
    state = json.loads(marker.read_text())
    marker.write_text(json.dumps({**state, "url": "https://example.invalid/old"}) + "\n")
    run("commit", "-qam", "URL を直した（前の URL の印）")
    monkeypatch.setattr(cli, "today", lambda: date(2026, 1, 3))
    assert cli.main(args) == 2  # 直した先で 1 日目
    assert md.exists()
    assert json.loads(marker.read_text())["seen"] == ["2026-01-03"]


def test_listing_404_is_still_a_failure(repo, monkeypatch):
    """一覧ページ（html）の 404 は URL の変更とみなし、削除しない。"""
    root, run = repo
    sid = "tokyo-ods-support-132101"

    def gone(row):
        raise urllib.error.HTTPError(row["url"], 404, "Not Found", {}, None)

    monkeypatch.setattr(cli, "loader_for", lambda row: SimpleNamespace(fetch=gone))
    monkeypatch.setattr(cli, "today", lambda: date(2026, 1, 9))
    assert cli.main(["--root", str(root), "update", sid, "--commit"]) == 2
    assert not (root / "raw" / sid / "gone.json").exists()


def test_page_back_before_removal_clears_marker(repo, monkeypatch):
    """削除する前にページが戻ったら、本文が同じでも見つからなかった印を消してコミットする。"""
    root, run = repo
    sid = "ojiya-d5"
    seido = Seido(title="p", support="金銭", url=None, source_updated=None, sections={})
    record = Record(lg_code="152081", lg_name="", record_id="p", raw={"title": "p"}, seido=seido)
    page = Fetched(date(2026, 1, 1), {"152081": [record]})

    def gone(row):
        raise urllib.error.HTTPError(row["url"], 404, "Not Found", {}, None)

    fetch = SimpleNamespace(fetch=lambda row: page)
    monkeypatch.setattr(cli, "loader_for", lambda row: fetch)
    monkeypatch.setattr(cli, "today", lambda: date(2026, 1, 2))
    args = ["--root", str(root), "update", sid, "--commit"]
    assert cli.main(args) == 0
    fetch.fetch = gone
    assert cli.main(args) == 2
    fetch.fetch = lambda row: page
    assert cli.main(args) == 0
    assert not (root / "raw" / sid / "gone.json").exists()
    assert not run("status", "--porcelain").stdout


def test_failed_source_leaves_no_changes(repo, monkeypatch):
    """失敗した取得元は作業ツリーに何も残さず、ほかの取得元のコミットにも混ざらない。"""
    root, run = repo
    sid = "ojiya-d5"
    seido = Seido(title="p", support="金銭", url=None, source_updated=None, sections={})
    record = Record(lg_code="152081", lg_name="", record_id="p", raw={"title": "p"}, seido=seido)
    page = Fetched(date(2026, 1, 1), {"152081": [record]})
    outside = Fetched(date(2026, 1, 2), {"131016": [record]})  # covers の範囲外の自治体

    def gone(row):
        raise urllib.error.HTTPError(row["url"], 404, "Not Found", {}, None)

    fetch = SimpleNamespace(fetch=lambda row: page)
    monkeypatch.setattr(cli, "loader_for", lambda row: fetch)
    monkeypatch.setattr(cli, "today", lambda: date(2026, 1, 2))
    args = ["--root", str(root), "update", sid, "--commit"]
    assert cli.main(args) == 0
    fetch.fetch = gone
    assert cli.main(args) == 2  # 見つからなかった印をコミットする
    head = run("log", "-1", "--format=%H", "--", "raw", "seido/1*").stdout
    fetch.fetch = lambda row: outside  # ページは戻ったが、取り込みは失敗する
    assert cli.main(args) == 2
    assert (root / "raw" / sid / "gone.json").exists()
    assert not run("status", "--porcelain").stdout
    assert run("log", "-1", "--format=%H", "--", "raw", "seido/1*").stdout == head


def test_error_outside_a_source_stops_remaining_fetches(repo, monkeypatch):
    """コミットの失敗などで update が例外で抜けたら、まだ始まっていない取得元は取りに行かない。"""
    import threading
    import time

    root, run = repo
    release = threading.Event()
    called = []

    def quick(row):
        return Fetched(date(2026, 1, 1), {"132101": [rec("132101", "a")]})

    def slow(row):
        release.wait(5)
        return Fetched(date(2026, 1, 1), {"132136": [rec("132136", "s")]})

    def late(row):
        called.append(row["source_id"])
        return Fetched(date(2026, 1, 1), {"131148": [rec("131148", "b")]})

    def broken_commit(*args):
        raise subprocess.CalledProcessError(1, "git commit")

    loaders = {
        "tokyo-ods-support-132101": SimpleNamespace(fetch=quick),
        "tokyo-ods-support-132136": SimpleNamespace(fetch=slow),
        "tokyo-ods-support-131148": SimpleNamespace(fetch=late),
    }
    monkeypatch.setattr(cli, "loader_for", lambda row: loaders.get(row["source_id"]))
    monkeypatch.setattr(cli, "FETCH_WORKERS", 1)
    monkeypatch.setattr(cli, "commit", broken_commit)
    try:
        with pytest.raises(subprocess.CalledProcessError):
            cli.main(["--root", str(root), "update", *loaders, "--commit"])
        assert cli.http.STOP.is_set()
    finally:
        release.set()
        cli.http.STOP.clear()
    time.sleep(0.2)
    assert called == []


def test_pages_turning_blank_do_not_remove_seido_files(repo, monkeypatch):
    """ページ数は同じでも、本文がほとんど無くなって制度ファイルがまとめて消えるなら止める。"""
    root, _ = repo
    sid = "chiyoda-teate-josei"
    text = {"value": "制度の案内。" * 50}

    def page(rid):
        r = rec("131016", rid)
        r.raw = {"url": "u", "title": rid, "content_sha256": "0", "content_length": 2}
        r.seido.sections = {}
        r.source_text = text["value"]
        return r

    monkeypatch.setattr(
        cli,
        "loader_for",
        lambda row: SimpleNamespace(
            fetch=lambda _: Fetched(date(2026, 1, 1), {"131016": [page(c) for c in "abcdef"]})
        ),
    )
    args = ["--root", str(root), "update", sid]
    assert cli.main(args) == 0
    files = root / "seido/13/131016" / sid
    assert len(list(files.glob("*.md"))) == 6
    text["value"] = "ただいまメンテナンス中です"
    assert cli.main(args) == 2
    assert len(list(files.glob("*.md"))) == 6
    assert cli.main([*args, "--allow-drop", sid]) == 0
    assert not list(files.glob("*.md"))
    removed = (root / "seido/13/removed.csv").read_text(encoding="utf-8").splitlines()
    assert len(removed) == 7 and all(r.endswith(f",{sid},not-support") for r in removed[1:])


def test_failure_after_writing_is_a_source_failure(repo, monkeypatch):
    """書き出したあとで失敗しても、その取得元の失敗にとどめ、書き換えと一覧を戻して次へ進む。"""
    root, run = repo
    ids = ["tokyo-ods-support-132101", "chiyoda-teate-josei"]
    lgs = {"tokyo-ods-support-132101": "132101", "chiyoda-teate-josei": "131016"}
    monkeypatch.setattr(
        cli,
        "loader_for",
        lambda row: SimpleNamespace(
            fetch=lambda r: Fetched(
                date(2026, 1, 1), {lgs[r["source_id"]]: [rec(lgs[r["source_id"]], "a")]}
            )
        ),
    )
    real = cli.write_index
    calls = []

    def broken_once(root_):
        calls.append(1)
        real(root_)  # 一覧を書いたあとで失敗する
        if len(calls) == 2:  # 最後の取得元（あとに書き直す取得元が無い）
            raise ValueError("壊れた frontmatter")

    monkeypatch.setattr(cli, "write_index", broken_once)
    assert cli.main(["--root", str(root), "update", *ids, "--commit"]) == 2
    assert not run("status", "--porcelain").stdout
    assert len(calls) == 2
    committed = run("log", "--format=%s", "--", "raw").stdout.decode()
    assert committed.count("観測") == 1


def test_observations_record_each_source(repo, monkeypatch):
    """取得元ごとに、見に行った日・結果・取り込めた日・変化した日を残す。見に行かなかった行は前のまま。"""
    root, run = repo
    ids = ["tokyo-ods-support-132101", "tokyo-ods-support-132136"]
    monkeypatch.setattr(cli, "today", lambda: date(2026, 1, 1))
    assert cli.main(["--root", str(root), "update", *ids, "--commit"]) == 2
    monkeypatch.setattr(cli, "today", lambda: date(2026, 1, 2))
    assert cli.main(["--root", str(root), "update", ids[0], "--commit"]) == 0  # 変化なし
    rows = (root / "seido/observations.csv").read_text(encoding="utf-8").splitlines()
    assert rows == [
        "source_id,last_attempted,last_result,last_error,last_observed,last_changed",
        "tokyo-ods-support-132101,2026-01-02,ok,,2026-01-02,2026-01-01",
        "tokyo-ods-support-132136,2026-01-01,failed,OSError,,",
    ]
    assert run("log", "-1", "--format=%s").stdout.decode().startswith("巡回の記録（2026-01-02")
    assert not run("status", "--porcelain").stdout


def test_national_agency_source_is_written_under_seido_gov(repo, monkeypatch):
    """国の機関の取得元（内閣府）は seido/gov/<法人番号>/ に書き、一覧に機関名を入れる。"""
    root, run = repo
    cao = "2000012010019"
    # 事実だけの取得元なので、raw は URL と題名だけ
    r = Record(
        lg_code=cao,
        lg_name="",
        record_id="a",
        raw={"url": "https://www.bousai.go.jp/a.html", "title": "a"},
        seido=Seido(title="a", support="金銭", url=None, source_updated=None),
    )
    fetched = Fetched(date(2026, 1, 1), {cao: [r]})
    monkeypatch.setattr(cli, "loader_for", lambda row: SimpleNamespace(fetch=lambda row: fetched))
    sid = "cao-bousai-kakusyuseido"
    assert cli.main(["--root", str(root), "update", sid, "--commit"]) == 0
    files = run("show", "--name-only", "--format=", "HEAD~1").stdout.decode().split()
    assert f"seido/gov/{cao}/{sid}/a.md" in files
    assert "seido/gov/index.csv" in files
    lines = (root / "seido/gov/index.csv").read_text(encoding="utf-8").splitlines()
    assert lines[1].startswith(f"seido/gov/{cao}/{sid}/a.md,{cao},内閣府,a,")


@pytest.mark.parametrize(
    ("sid", "unit"),
    [
        ("cao-bousai-kakusyuseido", "8000012010038"),  # 内閣府の取得元にデジタル庁の制度
        ("tokyo-ods-support-132101", "2000012010019"),  # 小金井市の取得元に内閣府の制度
    ],
)
def test_unit_outside_covers_is_refused(repo, monkeypatch, sid, unit):
    """取得元の covers に無い団体・機関の制度は書かない（国の機関と自治体を取り違えない）。"""
    root, _ = repo
    fetched = Fetched(date(2026, 1, 1), {unit: [rec(unit, "a")]})
    monkeypatch.setattr(cli, "loader_for", lambda row: SimpleNamespace(fetch=lambda row: fetched))
    assert cli.main(["--root", str(root), "update", sid]) == 2  # 取り込み失敗
    assert not (root / "seido").exists() or not list((root / "seido").glob("*/*/*/*.md"))
