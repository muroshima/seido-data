"""seido trial / regress: 候補の試し取りと採否、取り込み方を変えたときの新旧比較。"""

import json
import urllib.error
from datetime import date
from types import SimpleNamespace

import pytest
from test_update import rec

from builder import cli, http, trial
from builder.sources import Fetched


def row(sid, fmt="html", status="取込予定", note="", provider="lg:1"):
    return {
        "source_id": sid,
        "provider": provider,
        "format": fmt,
        "url": f"https://example.invalid/{sid}/",
        "status": status,
        "checked": "",
        "note": note,
    }


@pytest.mark.parametrize(
    ("title", "program"),
    [("児童手当の支給", True), ("審議会の開催", False), ("成年後見制度", True), ("組織", False)],
)
def test_is_program(title, program):
    assert trial.is_program(title) is program


def test_verdict():
    ok = trial.Result("a", ["児童手当", "医療費の助成", "おむつの支給"])
    check = trial.Result("b", ["児童手当", "医療費の助成", "お知らせ", "組織"])
    ng = trial.Result("c", ["お知らせ", "組織", "児童手当"])
    assert (ok.verdict("html"), check.verdict("html"), ng.verdict("html")) == ("OK", "CHECK", "NG")
    assert trial.Result("d", error="404").verdict("html") == "NG"
    # 1 ページだけの行は、題名に制度らしい語が無くても取れれば取り込む
    assert trial.Result("e", ["思いやり駐車場"]).verdict("html-page") == "OK"


def test_apply_adopts_and_replaces_previous_trial_note():
    registry_rows = [row("a", note="一覧 / 2026-11-21 の試行で5ページ・制度らしい題名20%")]
    registry_rows.append(row("bad"))
    tried = [row("a"), row("new"), row("bad")]
    results = [
        trial.Result("a", ["児童手当", "医療費の助成"]),
        trial.Result("new", ["お知らせ"]),
        trial.Result("bad", error="HTTPError: 404"),
    ]
    out = {
        r["source_id"]: r for r in trial.apply(registry_rows, tried, results, date(2026, 11, 27))
    }
    assert out["a"]["status"] == "取込中"
    assert out["a"]["note"] == "一覧 / 2026-11-27 の試行で2ページ・制度らしい題名100%"
    assert "new" not in out  # 対応表に無い行は、取り込めるものだけ足す
    assert out["bad"]["note"] == "2026-11-27 の試行で失敗（HTTPError: 404）"


def page_loader(title, text):
    """一覧としては 0 ページ、html-page としては 1 ページを返す loader。"""

    def fetch(r):
        if r["format"] != "html-page":
            return Fetched(date(2026, 1, 1), {"011002": []})
        record = rec("011002", "p")
        record.seido.title, record.source_text = title, text
        return Fetched(date(2026, 1, 1), {"011002": [record]})

    return SimpleNamespace(fetch=fetch)


@pytest.mark.parametrize(
    ("title", "text", "verdict", "reason"),
    [
        ("子ども医療費の助成", "あ" * 100, "OK", None),
        ("子ども医療費の助成", "あ" * 9, "NG", "本文 9 字"),
        ("お問い合わせ", "あ" * 300, "NG", "制度らしくない"),
    ],
)
def test_listing_with_no_pages_is_retried_as_a_program_page(
    monkeypatch, title, text, verdict, reason
):
    monkeypatch.setattr(trial, "loader_for", lambda r: page_loader(title, text))
    monkeypatch.setattr(trial, "count_links", lambda url: 2)
    res = trial.try_row(row("kutchan-d1"))
    assert res.verdict("html") == verdict
    if reason:
        assert reason in res.error
    else:
        assert (res.titles, res.format) == ([title], "html-page")


@pytest.mark.parametrize(
    ("title", "length", "links", "listing"),
    [
        ("手当・助成", 669, 27, True),  # いわき市。配下に無い一覧へのリンクだけを並べた一覧
        ("徳島県 助成・融資", 257, 3, True),  # 団体名を除くと分類の語だけ
        ("各種補助金等", 2000, 0, True),
        ("ひとり親支援", 123, 5, True),  # 本文が短く、リンクが並ぶ
        ("児童手当", 2317, 1, False),
        ("和水町 妊婦のための支援給付について", 2687, 94, False),  # メニューのリンクが多い
        ("医療費自己負担額", 294, 4, False),
        ("障害者医療費助成制度", 1500, 0, False),  # 対象を表す語を含む制度名
        ("福祉医療費助成", 2389, 11, False),
        ("医療費助成", 335, 16, True),  # いわき市。本文が短く、リンクが並ぶ
    ],
)
def test_looks_like_listing(title, length, links, listing):
    assert trial.looks_like_listing(title, length, links) is listing


def test_retried_page_that_looks_like_a_listing_is_not_adopted(monkeypatch):
    monkeypatch.setattr(trial, "loader_for", lambda r: page_loader("手当・助成", "あ" * 669))
    monkeypatch.setattr(trial, "count_links", lambda url: 27)
    res = trial.try_row(row("iwaki-d3"))
    assert res.verdict("html") == "NG"
    assert "一覧らしい" in res.error


def test_failure_while_counting_links_does_not_stop_the_trial(monkeypatch):
    def broken(url):
        raise urllib.error.URLError("reset")

    monkeypatch.setattr(trial, "loader_for", lambda r: page_loader("児童手当", "あ" * 500))
    monkeypatch.setattr(trial, "count_links", broken)
    res = trial.try_row(row("a"))
    assert res.verdict("html") == "NG"
    assert "URLError" in res.error


def test_rows_other_than_empty_html_listings_are_not_retried(monkeypatch):
    calls = []

    def fetch(r):
        calls.append(r["format"])
        if r["source_id"] == "err":
            raise urllib.error.URLError("reset")
        return Fetched(date(2026, 1, 1), {"011002": []})

    monkeypatch.setattr(trial, "loader_for", lambda r: SimpleNamespace(fetch=fetch))
    assert trial.try_row(row("pdf", fmt="pdf")).error is None  # html 以外は取り直さない
    assert "URLError" in trial.try_row(row("err")).error  # 取れなかった一覧は取り直さない
    assert calls == ["pdf", "html"]


def test_apply_keeps_the_format_of_an_ingested_listing():
    """取込中の一覧が 0 ページになっても html-page にしない（改装で一時的なことがある）"""
    registry_rows = [row("a", status="取込中")]
    results = [trial.Result("a", ["子育て支援"], format="html-page")]
    (out,) = trial.apply(registry_rows, [row("a")], results, date(2026, 12, 20))
    assert (out["format"], out["status"]) == ("html", "取込中")
    assert "format は変えていない" in out["note"]


def test_apply_switches_a_retried_row_to_html_page():
    tried = [row("kutchan-d1")]
    results = [trial.Result("kutchan-d1", ["子ども医療費の助成"], format="html-page")]
    (out,) = trial.apply([], tried, results, date(2026, 12, 18))
    assert (out["format"], out["status"]) == ("html-page", "取込中")
    assert out["note"] == "2026-12-18 の試行で一覧から0ページ、html-page として1ページ"
    assert tried[0]["format"] == "html"  # 候補の行そのものは書き換えない


def test_apply_refuses_to_overwrite_another_provider():
    registry_rows = [row("otsuki-d1", provider="lg:192066")]
    tried = [row("otsuki-d1", provider="lg:394246")]
    with pytest.raises(ValueError, match="otsuki-d1"):
        trial.apply(registry_rows, tried, [trial.Result("otsuki-d1", ["児童手当"])], date.today())
    assert registry_rows[0]["provider"] == "lg:192066"


def test_trial_command_does_not_write(tmp_path, monkeypatch, capsys):
    root = tmp_path
    (root / "registry").mkdir()
    sources = cli.Path(__file__).resolve().parents[1] / "registry"
    for name in ("sources.csv", "entities.csv"):
        (root / "registry" / name).write_text((sources / name).read_text())
    fetched = Fetched(date(2026, 1, 1), {"132101": [rec("132101", "teate")]})
    fetched.units["132101"][0].seido.title = "児童手当"
    monkeypatch.setattr(trial, "loader_for", lambda r: SimpleNamespace(fetch=lambda r: fetched))
    before = (root / "registry/sources.csv").read_text()
    assert cli.main(["--root", str(root), "trial", "tokyo-ods-support-132101"]) == 0
    assert "OK\ttokyo-ods-support-132101\tn=1" in capsys.readouterr().out
    assert (root / "registry/sources.csv").read_text() == before
    assert not (root / "seido").exists()


def test_cache_http_reads_the_same_bytes_twice(tmp_path, monkeypatch):
    calls = []

    def real_get(url, params=None, retries=3):
        calls.append(url)
        if url.endswith("gone"):
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
        return b"page"

    monkeypatch.setattr(http, "get", real_get)
    trial.cache_http(tmp_path)
    for _ in range(2):
        assert http.get("https://example.invalid/a") == b"page"
        with pytest.raises(urllib.error.HTTPError):
            http.get("https://example.invalid/gone")
    assert calls == ["https://example.invalid/a", "https://example.invalid/gone"]


def test_compare():
    old = {
        "a": {"pages": {"x": ["児童手当", "h1"], "y": ["医療", "h2"]}},
        "b": {"pages": {"x": ["t", "h"]}},
        "c": {"error": "HTTPError: 404"},
    }
    new = {
        "a": {"pages": {"x": ["児童手当の支給", "h1"], "z": ["医療", "h3"]}},
        "b": {"pages": {"x": ["t", "h"]}},
        "c": {"pages": {}},
    }
    lines = trial.compare(old, new)
    assert len(lines) == 2
    assert lines[0].startswith("a: 追加 1 ['z'] / 削除 1 ['y'] / 題名 1")
    assert lines[1] == "c: 旧 HTTPError: 404 / 新 ok"


def test_regress_command_writes_fingerprints(tmp_path, monkeypatch):
    fetched = Fetched(date(2026, 1, 1), {"132101": [rec("132101", "a")]})
    fetched.units["132101"][0].raw.update(title="児童手当", content_sha256="h")
    monkeypatch.setattr(trial, "loader_for", lambda r: SimpleNamespace(fetch=lambda r: fetched))
    monkeypatch.setattr(trial, "cache_http", lambda d: None)
    out = tmp_path / "new.json"
    root = cli.Path(__file__).resolve().parents[1]
    args = ["--root", str(root), "regress", "tokyo-ods-support-132101"]
    assert cli.main([*args, "--cache", str(tmp_path / "c"), "--out", str(out)]) == 0
    assert json.loads(out.read_text()) == {
        "tokyo-ods-support-132101": {"pages": {"a": ["児童手当", "h"]}}
    }
