"""raw/ と seido/ への書き出し。

取得に成功した自治体の分だけを置き換える。取得に失敗した自治体のファイルは触らない
（失敗を「全件廃止」と取り違えないため）。
"""

import csv
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .model import Record, SourceInfo, check_publishable, front_name, is_gov, render


@dataclass
class Stats:
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    # 消した制度ファイル（.md）の frontmatter。removed.csv に題名などを残すため
    removed_front: dict[str, dict] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not (self.added or self.changed or self.removed)


def raw_dir(root: Path, source: str, lg_code: str) -> Path:
    return root / "raw" / source / lg_code


GOV = "gov"  # 国の機関の制度を置くディレクトリ（seido/gov/<法人番号>/）


def seido_dir(root: Path, source: str, lg_code: str) -> Path:
    return root / "seido" / (GOV if is_gov(lg_code) else lg_code[:2]) / lg_code / source


def with_gov_keys(columns: tuple[str, ...], pref: str) -> tuple[str, ...]:
    """国の機関の一覧では、lg_code・lg_name の列を gov_code・gov_name にする。"""
    if pref != GOV:
        return columns
    names = {"lg_code": "gov_code", "lg_name": "gov_name"}
    return tuple(names.get(c, c) for c in columns)


# libyaml があれば C の safe な読み込みを使う（約 5 万ファイルを読む index が数倍速い・#185）
SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def read_front(path: Path) -> dict:
    """render() が書いた Markdown の frontmatter。"""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return {}
    return yaml.load(text[4:].split("\n---\n", 1)[0], Loader=SAFE_LOADER) or {}


INDEX_COLUMNS = (
    "path",
    "lg_code",
    "lg_name",
    "title",
    "support",
    "source",
    "source_id",
    "url",
    "license",
    "attribution",
)


# index.csv の行（パスを除く）。巡回は取得元を 1 つコミットするたびに一覧を作り直すので、
# 前回から変わっていないファイル（更新時刻と大きさが同じ）は読み直さない
_index_rows: dict[Path, tuple[tuple[int, int], list]] = {}


def index_csv(root: Path, pref: str) -> str:
    """seido/<pref>/index.csv の中身。制度 1 件 1 行で、frontmatter の主な項目を並べる。"""
    columns = with_gov_keys(INDEX_COLUMNS, pref)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(columns)
    paths = sorted((root / "seido" / pref).glob("*/*/*.md"))
    keys = {}
    for path in paths:
        st = path.stat()
        keys[path] = (st.st_mtime_ns, st.st_size)
    stale = [p for p in paths if (_index_rows.get(p) or (None,))[0] != keys[p]]
    # 読み込みはファイルを開く待ちが大半なので、並べて読む（#185）
    with ThreadPoolExecutor(max_workers=8) as pool:
        for path, front in zip(stale, pool.map(read_front, stale), strict=True):
            row = ["" if front.get(c) is None else front[c] for c in columns[1:]]
            _index_rows[path] = (keys[path], row)
    for path in paths:
        writer.writerow([path.relative_to(root).as_posix(), *_index_rows[path][1]])
    return out.getvalue()


REMOVED_COLUMNS = ("removed_on", "path", "lg_code", "lg_name", "title", "source", "reason")
# 制度ファイルを削除した理由（#187）
REMOVED_REASONS = {
    "listing": "取得元の一覧から消えた",
    "page-gone": "制度ページが 404・410 で続けて見つからなかった",
    "allowed-drop": "大きな減少を人が確かめて許可した",
    "not-support": "ページは残っているが本文がほとんど無く、制度として扱わなくなった",
}


def append_removed(root: Path, removed_on: str, source: str, rows: dict[str, str], fronts) -> None:
    """消した制度ファイルを seido/<都道府県>/removed.csv に足す。rows はパス → 理由。"""
    by_pref: dict[str, list[list[str]]] = {}
    for path, reason in sorted(rows.items()):
        assert reason in REMOVED_REASONS, reason
        front = fronts.get(path, {})
        lg_code = path.split("/")[2]
        row = [removed_on, path, lg_code, front_name(front) or "", front.get("title") or ""]
        by_pref.setdefault(path.split("/")[1], []).append([*row, source, reason])
    for pref, new in by_pref.items():
        target = root / "seido" / pref / "removed.csv"
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        if not target.exists():
            writer.writerow(with_gov_keys(REMOVED_COLUMNS, pref))
        writer.writerows(new)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as f:
            f.write(out.getvalue())


OBSERVATIONS = Path("seido") / "observations.csv"
OBSERVATION_COLUMNS = (
    "source_id",
    "last_attempted",
    "last_result",
    "last_error",
    "last_observed",
    "last_changed",
)


def write_observations(root: Path, day: str, results: dict[str, tuple[str, str, bool]]) -> None:
    """取得元ごとの巡回の記録を seido/observations.csv に書く（#219）。

    results は source_id → (結果 ok/failed, 失敗の種類, 書き換えたか)。この回に見に行かなかった
    取得元（時間切れで次に回したものなど）の行は、前のまま残す。
    """
    path = root / OBSERVATIONS
    rows: dict[str, dict[str, str]] = {}
    if path.exists():
        with path.open(encoding="utf-8", newline="") as f:
            rows = {r["source_id"]: r for r in csv.DictReader(f)}
    for sid, (result, error, changed) in results.items():
        row = rows.setdefault(sid, {c: "" for c in OBSERVATION_COLUMNS} | {"source_id": sid})
        row.update(last_attempted=day, last_result=result, last_error=error)
        if result == "ok":
            row["last_observed"] = day
            if changed:
                row["last_changed"] = day
    out = io.StringIO()
    writer = csv.DictWriter(out, OBSERVATION_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows[sid] for sid in sorted(rows))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(out.getvalue(), encoding="utf-8")


def index_prefs(root: Path) -> list[str]:
    """制度ファイルのある都道府県のコード（国の機関の制度があれば gov も）。"""
    return sorted({p.parent.parent.parent.name for p in (root / "seido").glob("*/*/*/*.md")})


def write_index(root: Path) -> None:
    """都道府県ごとの一覧を作り直す。制度ファイルが無くなった都道府県の一覧は消す。"""
    prefs = index_prefs(root)
    for old in (root / "seido").glob("*/index.csv"):
        if old.parent.name not in prefs:
            old.unlink()
    (root / "seido" / "index.csv").unlink(missing_ok=True)  # 2026-11-28 までの全国の一覧
    for pref in prefs:
        path = root / "seido" / pref / "index.csv"
        text = index_csv(root, pref)
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")


def read_sections(path: Path) -> dict[str, str]:
    """render() が書いた Markdown から、`## 見出し` ごとの本文を読み戻す。"""
    sections: dict[str, str] = {}
    heading = None
    lines: list[str] = []
    body = path.read_text(encoding="utf-8").split("\n---\n", 1)[-1]
    for line in body.split("\n"):
        if line.startswith("## "):
            if heading:
                sections[heading] = "\n".join(lines).strip()
            heading, lines = line[3:].strip(), []
        elif heading:
            lines.append(line)
    if heading:
        sections[heading] = "\n".join(lines).strip()
    return sections


def write_units(
    root: Path, source: SourceInfo, units: dict[str, list[Record]]
) -> tuple[Stats, Stats]:
    """自治体ごとに raw/ と seido/ を置き換え、(raw の増減, seido の増減) を返す。

    重複の検査と書き出す内容の組み立てを全自治体分済ませてから書く。途中で失敗して
    一部の自治体だけ書き換わった状態を作らないため。
    """
    planned = []
    for lg_code, records in sorted(units.items()):
        for r in records:
            check_publishable(r, source)
        ids = [r.record_id for r in records]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ValueError(f"{source.name} {lg_code}: record_id が重複 {sorted(dup)[:5]}")
        raw_files = {
            f"{r.record_id}.json": json.dumps(r.raw, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n"
            for r in records
        }
        seido_files = {
            f"{r.record_id}.md": render(r, source) for r in records if r.seido is not None
        }
        planned.append((lg_code, raw_files, seido_files))

    raw_stats, seido_stats = Stats(), Stats()
    for lg_code, raw_files, seido_files in planned:
        _sync(raw_dir(root, source.name, lg_code), raw_files, raw_stats, root)
        _sync(seido_dir(root, source.name, lg_code), seido_files, seido_stats, root)
    return raw_stats, seido_stats


# 取得元のページに埋め込まれた Google の API キー。公開データには書き出さない（#174）。
# 変化の検出は取得した本文の content_sha256 で行うので、伏せても毎回の変化にはならない
API_KEY = re.compile(r"AIza[0-9A-Za-z_-]{35}")
API_KEY_MASK = "AIza（伏せた）"


def mask_secrets(text: str) -> str:
    return API_KEY.sub(API_KEY_MASK, text)


def _sync(directory: Path, files: dict[str, str], stats: Stats, root: Path) -> None:
    files = {name: mask_secrets(content) for name, content in files.items()}
    existing = {p.name for p in directory.glob("*")} if directory.exists() else set()
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        path = directory / name
        rel = str(path.relative_to(root))
        if name not in existing:
            stats.added.append(rel)
        elif path.read_text(encoding="utf-8") != content:
            stats.changed.append(rel)
        else:
            continue
        path.write_text(content, encoding="utf-8")
    for name in sorted(existing - files.keys()):
        path = directory / name
        stats.removed.append(str(path.relative_to(root)))
        if name.endswith(".md"):
            stats.removed_front[str(path.relative_to(root))] = read_front(path)
        path.unlink()
    if not any(directory.iterdir()):
        directory.rmdir()
