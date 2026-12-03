"""update.yml の予備の定期実行は、12 時間以内に別の巡回があれば何もしない。"""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "ran_recently", Path(__file__).resolve().parents[1] / "scripts" / "ran_recently.py"
)
ran_recently = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ran_recently)

NOW = datetime(2026, 11, 27, 18, 30, tzinfo=UTC)  # 03:30 JST


def run(id, created_at, conclusion=None, title="update"):
    return {"id": id, "created_at": created_at, "conclusion": conclusion, "display_title": title}


def test_skips_when_kicked_run_started_today():
    runs = [run(2, "2026-11-27T18:23:00Z"), run(1, "2026-11-27T18:23:10Z", "success")]
    assert [r["id"] for r in ran_recently.recent(runs, 2, NOW)] == [1]


def test_runs_when_last_run_was_yesterday():
    runs = [run(2, "2026-11-27T18:23:00Z"), run(1, "2026-11-26T18:23:00Z", "success")]
    assert ran_recently.recent(runs, 2, NOW) == []


def test_cancelled_run_does_not_count():
    runs = [run(2, "2026-11-27T18:23:00Z"), run(1, "2026-11-27T18:00:00Z", "cancelled")]
    assert ran_recently.recent(runs, 2, NOW) == []


def test_failed_run_counts():
    # 一部の取得元が失敗しても、取れた分はコミットしている。同じ日にもう一度は回さない
    runs = [run(2, "2026-11-27T18:23:00Z"), run(1, "2026-11-27T18:00:00Z", "failure")]
    assert [r["id"] for r in ran_recently.recent(runs, 2, NOW)] == [1]


def test_only_runs_whose_update_job_ran_count():
    """guard で見送った予備の定期実行は、巡回済みに数えない。"""
    assert ran_recently.crawled(
        [{"name": "guard", "conclusion": "success"}, {"name": "update", "conclusion": "success"}]
    )
    assert ran_recently.crawled([{"name": "update", "conclusion": None}])  # 実行中
    assert not ran_recently.crawled(
        [{"name": "guard", "conclusion": "success"}, {"name": "update", "conclusion": "skipped"}]
    )


def test_run_for_some_sources_does_not_count():
    # 日中に数件だけ取り直しても、その夜の全件の巡回は回す
    runs = [run(2, "2026-11-27T18:23:00Z"), run(1, "2026-11-27T10:00:00Z", "success", "update a b")]
    assert ran_recently.recent(runs, 2, NOW) == []
