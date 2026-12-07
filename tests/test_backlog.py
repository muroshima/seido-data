"""seido fill: 巡回はせず、抽出を見送ったページだけを取り直して LLM に回す。"""

import contextlib
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_extract import GOOD, PAGE, FakeLLM

from builder import backlog, cli, extract, registry
from builder.model import Record, Seido
from builder.sources import source_info
from builder.store import read_front, write_units

ROOT = Path(__file__).resolve().parents[1]
SID = "chiyoda-teate-josei"
MD = f"seido/13/131016/{SID}/a.md"


def git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path):
    """前回の巡回で GPU が空かず、項目を取り出していないページが 1 件ある状態。"""
    shutil.copytree(ROOT / "registry", tmp_path / "registry")
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "config", "user.email", "t@example.invalid")
    add_pending(tmp_path, SID, "131016", "千代田区")
    git(tmp_path, "add", "--all")
    git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def add_pending(root, sid, lg_code, lg_name):
    entities, sources = registry.load(root)
    row = next(s for s in sources if s["source_id"] == sid)
    raw = {
        "url": f"https://example.invalid/{sid}.html",
        "title": "児童手当",
        "content_sha256": hashlib.sha256(PAGE.encode()).hexdigest(),
        "content_length": len(PAGE),
    }
    seido = Seido(title="児童手当", support=None, url=raw["url"], source_updated=None)
    record = Record(lg_code=lg_code, lg_name=lg_name, record_id="a", raw=raw, seido=seido)
    write_units(root, source_info(row, entities), {lg_code: [record]})


@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLM(GOOD)

    @contextlib.contextmanager
    def session():
        yield fake

    monkeypatch.setattr(extract, "session", session)
    return fake


def test_fills_page_whose_text_is_unchanged(repo, llm, monkeypatch):
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: PAGE)
    raw_before = (repo / f"raw/{SID}/131016/a.json").read_text()
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    front = read_front(repo / MD)
    assert front["facts_sha256"] == front["content_sha256"]
    assert "## 対象者" in (repo / MD).read_text()
    assert (repo / f"raw/{SID}/131016/a.json").read_text() == raw_before  # 観測は書き換えない
    assert git(repo, "status", "--porcelain") == ""
    assert "制度の情報を取り出す" in git(repo, "log", "-1", "--format=%s")
    assert llm.calls == [""]  # 支援内容に数字があるので、聞き直さない


def test_page_with_numbers_is_not_asked_again(repo, llm, monkeypatch):
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: PAGE)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert not (repo / f"raw/{SID}/{backlog.ASKED}").exists()  # 数字で外れるので記録しない
    assert backlog.lacking_numbers(repo, SID) == []


def test_skips_page_whose_text_changed_since_crawl(repo, llm, monkeypatch):
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: PAGE + "（改定）")
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert read_front(repo / MD)["facts_sha256"] is None
    assert llm.calls == []
    assert len(git(repo, "log", "--format=%h").split()) == 1


def test_does_nothing_when_gpu_is_busy(repo, monkeypatch, tmp_path_factory):
    import fcntl

    lock = tmp_path_factory.mktemp("lock") / "gpu.lock"
    monkeypatch.setattr(extract, "GPU_LOCK", str(lock))
    fetched = []
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: fetched.append(url) or PAGE)
    with open(lock, "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)  # Kaggle のジョブが使っている
        assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert fetched == []  # GPU が空いていなければ、ページも取りに行かない
    assert read_front(repo / MD)["facts_sha256"] is None


def test_gives_gpu_back_between_chunks(repo, monkeypatch):
    """CHUNK を過ぎたらロックを手放し、その間に取られていたら残りは次に回す。"""
    entered = []

    @contextlib.contextmanager
    def session():
        if entered:
            raise extract.GPUBusy("Kaggle のジョブが取った")
        entered.append(1)
        yield FakeLLM(GOOD)

    monkeypatch.setattr(extract, "session", session)
    monkeypatch.setattr(backlog, "CHUNK", 0)
    monkeypatch.setattr(backlog, "YIELD_SECONDS", 0)
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: PAGE)
    with backlog.chunked_session() as llm:
        assert llm() is not None
        assert llm() is None
    assert json.loads((repo / f"raw/{SID}/131016/a.json").read_text())["title"] == "児童手当"


def test_unreachable_page_is_left_for_the_next_crawl(repo, llm, monkeypatch):
    def gone(url, fmt):
        raise OSError("404")

    monkeypatch.setattr(backlog, "page_text", gone)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert read_front(repo / MD)["facts_sha256"] is None


def test_from_end_takes_sources_in_reverse(repo, llm, monkeypatch):
    """2 台目の機械は待ちの後ろから回し、1 台目と同じ取得元を取り合わない。"""
    add_pending(repo, "chuo-kosodate-teate", "131024", "中央区")
    order = {}
    fetched = []
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: fetched.append(url) or PAGE)
    for flag in ("", "--from-end"):
        fetched.clear()
        llm.answers = [GOOD] * 2
        assert cli.main(["--root", str(repo), "fill", *filter(None, [flag])]) == 0
        order[flag] = [u.rsplit("/", 1)[1].removesuffix(".html") for u in fetched]
        git(repo, "checkout", "-q", "--", "seido")
        git(repo, "clean", "-qfd", "--", "seido")
        add_pending(repo, "chuo-kosodate-teate", "131024", "中央区")
    assert order[""] == [SID, "chuo-kosodate-teate"]
    assert order["--from-end"] == [SID, "chuo-kosodate-teate"][::-1]


def test_sync_skips_source_filled_by_another_machine(repo, llm, monkeypatch):
    """定期の取り込みで、ほかの機械が先に取り出した取得元は飛ばす。"""
    add_pending(repo, "chuo-kosodate-teate", "131024", "中央区")
    md = repo / "seido/13/131024/chuo-kosodate-teate/a.md"
    synced = []

    def other_machine_filled(root, prefer):
        synced.append(prefer)
        front = read_front(md)
        md.write_text(
            md.read_text().replace("facts_sha256: null", f"facts_sha256: {front['content_sha256']}")
        )
        asked = root / "raw/chuo-kosodate-teate" / backlog.ASKED
        asked.write_text(json.dumps({"131024/a": front["content_sha256"]}))
        return 0

    monkeypatch.setattr(backlog.gitsync, "sync", other_machine_filled)
    fetched = []
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: fetched.append(url) or PAGE)
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", "chuo")
    assert cli.main(["--root", str(repo), "fill", "--commit", "--sync-every", "0"]) == 0
    # 1 つ目の取得元の前の取り込みで、2 つ目はほかの機械が取り出し済みになり、取り込まずに飛ばす
    assert synced == ["upstream"]  # fill 同士は先に push された方を残す
    assert fetched == [f"https://example.invalid/{SID}.html"]


def test_failing_page_does_not_block_the_rest(repo, llm, monkeypatch):
    """毎回失敗するページがあっても、同じ取得元の後ろのページは取り出す。"""
    entities, sources = registry.load(repo)
    row = next(s for s in sources if s["source_id"] == SID)
    records = []
    for rid in ("a", "b"):
        raw = {
            "url": f"https://example.invalid/{rid}.html",
            "title": rid,
            "content_sha256": hashlib.sha256(PAGE.encode()).hexdigest(),
            "content_length": len(PAGE),
        }
        seido = Seido(title=rid, support=None, url=raw["url"], source_updated=None)
        records.append(Record("131016", "千代田区", rid, raw, seido))
    write_units(repo, source_info(row, entities), {"131016": records})
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", "b")
    real = extract.extract

    def broken_on_a(llm_, title, text):
        if title == "a":
            raise ValueError("JSON として読めない")
        return real(llm_, title, text)

    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: PAGE)
    monkeypatch.setattr(extract, "extract", broken_on_a)
    for _ in range(2):
        assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert backlog.pending(repo, SID) == [repo / MD]
    b = read_front(repo / f"seido/13/131016/{SID}/b.md")
    assert b["facts_sha256"] == b["content_sha256"]
    assert git(repo, "status", "--porcelain") == ""


def test_pending_is_taken_again_for_each_source(repo, llm, monkeypatch):
    """起動したあとにほかの機械が取り出した取得元は、同期を待たずに飛ばす。"""
    add_pending(repo, "chuo-kosodate-teate", "131024", "中央区")
    md = repo / "seido/13/131024/chuo-kosodate-teate/a.md"
    fetched = []

    def page(url, fmt):
        fetched.append(url)
        if "facts_sha256: null" in md.read_text():  # 1 件目を取っている間に、ほかの機械が取り出した
            front = read_front(md)
            md.write_text(
                md.read_text().replace(
                    "facts_sha256: null", f"facts_sha256: {front['content_sha256']}"
                )
            )
            asked = repo / "raw/chuo-kosodate-teate" / backlog.ASKED
            asked.write_text(json.dumps({"131024/a": front["content_sha256"]}))
        return PAGE

    monkeypatch.setattr(backlog, "page_text", page)
    assert cli.main(["--root", str(repo), "fill"]) == 0
    assert fetched == [f"https://example.invalid/{SID}.html"]


def test_written_pages_are_committed_when_llm_fails_to_start(repo, monkeypatch):
    """取得元の途中で LLM の起動に失敗しても、それまでに書いたページはコミットしてから抜ける。"""
    entities, sources = registry.load(repo)
    row = next(s for s in sources if s["source_id"] == SID)
    records = []
    for rid in ("a", "b"):
        raw = {
            "url": f"https://example.invalid/{rid}.html",
            "title": rid,
            "content_sha256": hashlib.sha256(PAGE.encode()).hexdigest(),
            "content_length": len(PAGE),
        }
        seido = Seido(title=rid, support=None, url=raw["url"], source_updated=None)
        records.append(Record("131016", "千代田区", rid, raw, seido))
    write_units(repo, source_info(row, entities), {"131016": records})
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", "b")
    entered = []

    @contextlib.contextmanager
    def session():
        if len(entered) == 2:  # 取得元の始めと 1 ページ目は動き、2 ページ目の前で落ちる
            raise TimeoutError("Ollama が起動しない")
        entered.append(1)
        yield FakeLLM(GOOD)

    monkeypatch.setattr(extract, "session", session)
    monkeypatch.setattr(backlog, "CHUNK", 0)
    monkeypatch.setattr(backlog, "YIELD_SECONDS", 0)
    monkeypatch.setattr(backlog, "PAGES_PER_STEP", 1)
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: PAGE)
    with pytest.raises(TimeoutError):
        cli.main(["--root", str(repo), "fill", "--commit"])
    assert not git(repo, "status", "--porcelain", "--", "seido").strip()
    assert "前回の巡回で取った本文から" in git(repo, "log", "-1", "--format=%s")
    a = read_front(repo / f"seido/13/131016/{SID}/a.md")
    assert a["facts_sha256"] == a["content_sha256"]


# 取り出し済みで、支援内容に数字が無いページ（#228）
VAGUE = {**GOOD, "支援内容": "児童手当を支給"}
NUMBERS = {"対象者": "中学生までの子どもを育てる人", "支援内容": "月額10,000円から15,000円"}


@pytest.fixture
def filled_vague(repo, monkeypatch):
    """前回までに取り出し済みで、支援内容に金額が抜けている状態。"""
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: PAGE)
    fake = FakeLLM(VAGUE, VAGUE)  # 取り出しの聞き直しも金額を落とした

    @contextlib.contextmanager
    def session():
        yield fake

    monkeypatch.setattr(extract, "session", session)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert "児童手当を支給" in (repo / MD).read_text()
    # 聞き直しの記録が無かったころ（#228 より前）に取り出したページにする
    git(repo, "rm", "-q", f"raw/{SID}/{backlog.ASKED}")
    git(repo, "commit", "-qm", "記録の無いころ")
    return repo


def use_llm(monkeypatch, *answers):
    fake = FakeLLM(*answers)

    @contextlib.contextmanager
    def session():
        yield fake

    monkeypatch.setattr(extract, "session", session)
    return fake


def test_asks_numbers_again_for_filled_page(filled_vague, monkeypatch):
    repo = filled_vague
    before = read_front(repo / MD)
    fake = use_llm(monkeypatch, NUMBERS)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert heads(fake.calls) == [extract.ASK_NUMBERS]
    assert "「児童手当を支給」" in fake.calls[0]  # 前の説明を残すよう頼む（#230）
    text = (repo / MD).read_text()
    assert "児童手当を支給。月額10,000円から15,000円" in text
    assert text.index("## 対象者") < text.index("## 支援内容") < text.index("## 利用方法")
    assert read_front(repo / MD)["facts_sha256"] == before["facts_sha256"]
    assert not (repo / f"raw/{SID}/{backlog.ASKED}").exists()
    assert git(repo, "status", "--porcelain") == ""
    assert "金額が抜けていた項目を聞き直す" in git(repo, "log", "-1", "--format=%s")
    # 同じ本文では二度と聞かない
    fake = use_llm(monkeypatch)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert fake.calls == []


def test_records_page_even_when_answer_has_no_numbers(filled_vague, monkeypatch):
    repo = filled_vague
    fake = use_llm(monkeypatch, VAGUE)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert heads(fake.calls) == [extract.ASK_NUMBERS]
    assert "児童手当を支給" in (repo / MD).read_text()
    assert (repo / f"raw/{SID}/{backlog.ASKED}").exists()
    assert git(repo, "status", "--porcelain") == ""
    fake = use_llm(monkeypatch)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert fake.calls == []


def test_does_not_ask_when_page_has_no_money(filled_vague, monkeypatch):
    repo = filled_vague
    text = PAGE.replace("円", "")
    sha = hashlib.sha256(text.encode()).hexdigest()
    old = read_front(repo / MD)["content_sha256"]
    for path in (repo / MD, repo / f"raw/{SID}/131016/a.json"):
        path.write_text(path.read_text().replace(old, sha))
    git(repo, "commit", "-qam", "金額の無い本文")
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: text)
    fake = use_llm(monkeypatch)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert fake.calls == []
    assert json.loads((repo / f"raw/{SID}/{backlog.ASKED}").read_text()) == {"131016/a": sha}


def test_does_not_ask_when_text_changed_since_crawl(filled_vague, monkeypatch):
    repo = filled_vague
    fetched = []
    monkeypatch.setattr(
        backlog, "page_text", lambda url, fmt: fetched.append(url) or PAGE + "（改定）"
    )
    fake = use_llm(monkeypatch)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert fake.calls == []
    assert (repo / f"raw/{SID}/{backlog.ASKED}").exists()  # 取るたびに変わるページを毎回取らない
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert len(fetched) == 1


def test_asks_again_when_crawl_dropped_the_numbers(filled_vague, monkeypatch):
    """書き足した金額が巡回の書き換えとの衝突で消えたら、また聞き直す。"""
    repo = filled_vague
    vague = (repo / MD).read_text()
    use_llm(monkeypatch, NUMBERS)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    (repo / MD).write_text(vague)
    git(repo, "commit", "-qam", "巡回の版が残った")
    fake = use_llm(monkeypatch, NUMBERS)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert heads(fake.calls) == [extract.ASK_NUMBERS]


def test_unpublishable_answer_is_not_asked_again(filled_vague, monkeypatch):
    repo = filled_vague
    before = (repo / MD).read_text()

    def refuse(record, info):
        raise ValueError("書き写し")

    monkeypatch.setattr(backlog, "check_publishable", refuse)
    fake = use_llm(monkeypatch, NUMBERS)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert heads(fake.calls) == [extract.ASK_NUMBERS]
    assert (repo / MD).read_text() == before
    fake = use_llm(monkeypatch)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert fake.calls == []


def test_page_whose_numbers_failed_the_check_is_asked_later(repo, monkeypatch):
    """最初の答えの金額が検査で落ちたページは、取り出しの中で聞き直していない。"""
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: PAGE)
    ungrounded = {**GOOD, "支援内容": "年額99,999円の商品券を郵送で配布"}
    fake = use_llm(monkeypatch, ungrounded, NUMBERS)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert heads(fake.calls) == ["", extract.ASK_NUMBERS]
    assert "月額10,000円から15,000円" in (repo / MD).read_text()


def test_filled_page_is_not_asked_again_in_the_same_run(repo, monkeypatch):
    monkeypatch.setattr(backlog, "page_text", lambda url, fmt: PAGE)
    fake = use_llm(monkeypatch, VAGUE, VAGUE)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert heads(fake.calls) == ["", extract.ASK_NUMBERS]  # 取り出しの中の聞き直しだけ
    assert (repo / f"raw/{SID}/{backlog.ASKED}").exists()
    assert git(repo, "status", "--porcelain") == ""


def test_pending_pages_come_before_asking_numbers(filled_vague, monkeypatch):
    repo = filled_vague
    add_pending(repo, "chuo-kosodate-teate", "131024", "中央区")
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", "待ち")
    fake = use_llm(monkeypatch, GOOD, NUMBERS)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert heads(fake.calls) == ["", extract.ASK_NUMBERS]
    subjects = git(repo, "log", "-2", "--format=%s").splitlines()
    assert "制度の情報を取り出す" in subjects[1]
    assert "金額が抜けていた項目を聞き直す" in subjects[0]


def test_does_not_ask_numbers_when_gpu_was_given_back(filled_vague, monkeypatch):
    repo = filled_vague
    add_pending(repo, "chuo-kosodate-teate", "131024", "中央区")
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", "待ち")
    starts = []

    @contextlib.contextmanager
    def session():
        starts.append(1)
        if len(starts) == 2:  # Kaggle のジョブが取った。そのあと空いても戻らない
            raise extract.GPUBusy()
        yield FakeLLM(GOOD)

    monkeypatch.setattr(extract, "session", session)
    monkeypatch.setattr(backlog, "CHUNK", 0)
    monkeypatch.setattr(backlog, "YIELD_SECONDS", 0)
    assert cli.main(["--root", str(repo), "fill", "--commit"]) == 0
    assert "児童手当を支給" in (repo / MD).read_text()  # 聞き直していない
    assert len(starts) == 2


def heads(calls):
    """聞き直しの注意は前の答えを足すので、決まった文の部分だけで比べる。"""
    return [c[: len(extract.ASK_NUMBERS)] for c in calls]
