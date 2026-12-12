"""制度ページの本文から、制度の情報（事実）だけをローカル LLM で取り出す。

publish が「事実」の取得元で使う。取り出した項目が原文の書き写しにならないよう、
原文と長く一致した項目は 1 度だけ言い換えを頼み、それでも一致すれば空にする。

LLM は自宅 PC の Ollama。GPU は Kaggle のジョブと共有なので、GPU のロック
（/tmp/kaggle-gpu.lock）を取ってからサーバーを起動し、終わったら止める。
SEIDO_OLLAMA_BIN を空にすると、起動も停止もせず SEIDO_OLLAMA_HOST で動いている Ollama に繋ぐ
（Mac の取り出しはコンテナの中で動き、Ollama は GPU を持つ Mac 側で動く）。
"""

import contextlib
import fcntl
import json
import os
import re
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .model import FACT_MAX_CHARS, FACT_SECTIONS, VERBATIM_LIMIT, longest_common_run

MODEL = os.environ.get("SEIDO_LLM_MODEL", "qwen3:8b-q4_K_M")
OLLAMA_BIN = os.environ.get("SEIDO_OLLAMA_BIN", str(Path.home() / ".local/ollama/bin/ollama"))
OLLAMA_HOST = os.environ.get("SEIDO_OLLAMA_HOST", "127.0.0.1:11435")
GPU_LOCK = os.environ.get("SEIDO_GPU_LOCK", "/tmp/kaggle-gpu.lock")
GPU_LOCK_WAIT = int(os.environ.get("SEIDO_GPU_LOCK_WAIT", str(2 * 3600)))
# 実行を始めてから LLM で取り出してよい秒数。過ぎたら残りは次の実行に回す（ジョブの上限時間に
# 収めるため）。空なら上限なし
EXTRACT_BUDGET = int(os.environ.get("SEIDO_EXTRACT_BUDGET") or 0) or None
MAX_INPUT_CHARS = 8000
# これより本文が短いページ（外部へのリンクを置いただけのページなど）は LLM に回さない。
# 小さなモデルは、書かれていないことを一般論で埋めてしまう。
# 小さな村の制度ページは、対象者・書類・金額だけで 150 字ほどしかないことがある（高山村）
MIN_INPUT_CHARS = 100

FIELDS = {
    "対象者": "誰が対象か。年齢・所得・居住などの条件",
    "支援内容": "何がもらえるか・何が減るか。金額・割合・上限",
    "期間": "申請・受付の期間や締切。対象となる期間",
    "利用方法": "どこに・どうやって申請するか。主な必要書類",
    "問い合わせ": "担当の部署名と電話番号",
}
SYSTEM = (
    "あなたは自治体の支援制度のページから事実だけを取り出す係です。"
    "原文の文章をそのまま写さず、短い要点に言い換えてください。"
    f"各項目は {FACT_MAX_CHARS // 2} 字以内。"
    "ページに書かれていないことは必ず空文字にし、推測で補わない。"
    "「自治体に問い合わせる」「継続的」「各機関」のような、どの制度にも当てはまる一般論で埋めない。"
)
SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string", "description": v} for k, v in FIELDS.items()},
    "required": list(FIELDS),
}


class GPUBusy(Exception):
    """GPU のロックが待ち時間のうちに取れなかった。Ollama の起動失敗などとは分ける。"""


@dataclass
class Facts:
    sections: dict[str, str]
    # 金額を聞き直したか、本文に金額が無くて聞く必要が無かったか（#228）
    numbers_settled: bool = True


class Ollama:
    def __init__(self, host: str = OLLAMA_HOST, model: str = MODEL) -> None:
        self.url = f"http://{host}/api/chat"
        self.model = model

    def ask(self, title: str, text: str, note: str = "") -> dict:
        prompt = f"制度名: {title}\n\nページ本文:\n{text[:MAX_INPUT_CHARS]}"
        if note:
            prompt += f"\n\n注意: {note}"
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": prompt},
            ],
            "format": SCHEMA,
            "stream": False,
            "think": False,
            "options": {"temperature": 0},
        }
        req = urllib.request.Request(
            self.url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=600) as res:
            return json.loads(json.loads(res.read())["message"]["content"])


def extract(llm, title: str, text: str) -> Facts:
    """1 ページ分。書き写しになった項目は言い換えを頼み直し、それでもだめなら空にする。"""
    answer = llm.ask(title, text)
    copied = verbatim_fields(answer, text)
    if copied:
        retry = llm.ask(
            title,
            text,
            note=f"前の回答の {'・'.join(copied)} が原文の書き写しでした。"
            "原文と違う言葉で短く要約してください。",
        )
        answer.update({k: retry.get(k, "") for k in copied})
    asked = lacks_numbers(text, answer.get("支援内容"))
    if asked:
        answer.update(ask_numbers(llm, title, text, answer))
    sections = {}
    for key in FACT_SECTIONS:
        value = clean(answer.get(key))
        if value and usable(value, text):
            sections[key] = value
    # 最初の答えの支援内容に数字があっても、検査で落ちたら聞き直していない
    settled = asked or not lacks_numbers(text, sections.get("支援内容"))
    return Facts(sections=sections, numbers_settled=settled)


def lacks_numbers(text: str, support) -> bool:
    """本文に金額があるのに、支援内容に数字が無い。"""
    return bool(MONEY.search(text)) and not DIGIT.search(str(support or ""))


def ask_numbers(llm, title: str, text: str, before: dict) -> dict[str, str]:
    """数字を名指しで聞き直す。数字が入って検査を通った項目だけを返す。

    小さなモデルは短くまとめるときに数字を落とす（#223）。before は前の答え。元から数字の
    ある項目は書き換えず、支援内容は前の説明を残す（#230）。
    """
    old = {}
    for key in NUMERIC_FIELDS:
        value = clean(before.get(key))
        old[key] = value if value and usable(value, text) else ""
    note = ASK_NUMBERS
    if old["支援内容"]:
        note += f"支援内容は、前の回答「{old['支援内容']}」が説明している中身を残してください。"
    retry = llm.ask(title, text, note=note)
    found = {}
    for key in NUMERIC_FIELDS:
        if DIGIT.search(old[key]):
            continue
        value = clean(retry.get(key))
        if not DIGIT.search(value):
            continue
        candidates = [value]
        if key == "支援内容":
            # つないだ値が検査で落ちたら、答えだけを使う（数字まで捨てない）
            candidates.insert(0, keep_gist(old[key], value))
        for candidate in candidates:
            if usable(candidate, text):
                found[key] = candidate
                break
    return found


def term_kept(term: str, new: str) -> bool:
    """語が new に残っているか。4 字以上の語は頭と尻の 2 字ずつが残っていればよい。

    「医療費助成」が「医療費の一部を助成」と言い換えられたのを、消えたと数えない。
    """
    return term in new or (len(term) >= 4 and term[:2] in new and term[-2:] in new)


def keep_gist(old: str, new: str) -> str:
    """new に old の語が 1 つでも欠けていれば、old のあとに new をつなぐ。

    金額だけを聞くと、何を支援する制度かの説明（「児童手当を支給」）が落ちる（#230）。
    「支給」のような語だけ残って「児童手当」が消える答えもあるので、全部の語が残るかを見る。
    つなぐと長さの上限を超えるなら、切れた数字を出さないよう答えのままにする。
    """
    terms = set(GIST_TERM.findall(old))
    if all(term_kept(t, new) for t in terms):
        return new
    joined = f"{old.rstrip('。')}。{new}"
    return joined if len(joined) <= FACT_MAX_CHARS else new


def clean(value) -> str:
    # 改行は空白に畳む。「## 」で始まる行が残ると、読み戻したときに別の節になる（#211）
    return " ".join(str(value or "").split())[:FACT_MAX_CHARS]


def usable(value: str, text: str) -> bool:
    """原文の書き写しでなく、原文に根拠がある項目か。"""
    return longest_common_run(value, text) < VERBATIM_LIMIT and grounded(value, text)


# 本文に金額があるか（「30万円」「15,000円」）と、項目に数字があるか
MONEY = re.compile(r"[0-9０-９][0-9０-９,，]*\s*[万千]?円")
DIGIT = re.compile(r"[0-9０-９]")
NUMERIC_FIELDS = ("対象者", "支援内容")
ASK_NUMBERS = (
    "前の回答の支援内容に、ページに書かれた数字がありませんでした。"
    "支援内容には金額・割合・上限額・回数を、対象者には年齢・所得などの条件を、"
    "ページの数字のまま入れて短く書き直してください。"
)

TERM = re.compile(r"[一-龥々ァ-ヶー]{2,}|[0-9０-９][0-9０-９,，.]*")
# 説明が残っているかを見る語。数字は聞き直しで変わるので数えない
GIST_TERM = re.compile(r"[一-龥々ァ-ヶー]{2,}")


def grounded(value: str, text: str) -> bool:
    """項目に含まれる語の半分以上が原文に出てくるか。

    小さなモデルは、ページに書かれていない一般論（「継続的」「自治体に問い合わせる」など）で
    項目を埋めることがある。原文に根拠の無い項目は捨てる。
    """
    terms = TERM.findall(value)
    if not terms:
        return False
    found = sum(1 for t in terms if t.replace(",", "").replace("，", "") in text.replace(",", ""))
    return found * 2 >= len(terms)


def verbatim_fields(answer: dict, text: str) -> list[str]:
    return [
        k
        for k in FACT_SECTIONS
        if longest_common_run(str(answer.get(k) or ""), text) >= VERBATIM_LIMIT
    ]


@contextlib.contextmanager
def session():
    """GPU のロックを取り、Ollama を起動して Ollama クライアントを渡す。抜けるときに止める。

    OLLAMA_BIN が空なら、外で動いている Ollama に繋ぐだけにする。ロックも取らない。
    """
    if not OLLAMA_BIN:
        wait_ready(f"http://{OLLAMA_HOST}/api/version")
        yield Ollama()
        return
    with open(GPU_LOCK, "a") as lock:
        deadline = time.monotonic() + GPU_LOCK_WAIT
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise GPUBusy(f"GPU が {GPU_LOCK_WAIT} 秒空かなかった（{GPU_LOCK}）") from None
                time.sleep(30)
        server = subprocess.Popen(
            [OLLAMA_BIN, "serve"],
            env={**os.environ, "OLLAMA_HOST": OLLAMA_HOST},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            wait_ready(f"http://{OLLAMA_HOST}/api/version")
            yield Ollama()
        finally:
            server.terminate()
            server.wait(timeout=60)


def wait_ready(url: str, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=5).close()
            return
        except OSError:
            time.sleep(1)
    raise TimeoutError(f"Ollama が起動しない（{url}）")


def fill(
    root: Path, source_name: str, records: list, llm_session=session, deadline: float | None = None
) -> int:
    """事実だけの取得元のレコードに、制度の情報を埋める。LLM に回した件数を返す。

    項目をどの本文から取り出したかを facts_sha256 に持つ。今の本文と同じなら前回の項目を使い、
    新しいページ・本文が変わったページ・まだ取り出していないページだけを LLM に回す。
    llm_session が None なら LLM は呼ばず、前回の項目と facts_sha256 をそのまま残す
    （項目は古いままだが消えない。次に LLM を使うときに取り出し直す）。
    deadline（time.monotonic() の値）を過ぎたら、残りのページは同じく前回のまま残す。
    一覧ページからリンクされたページは制度の案内として扱う。本文がほとんど無いページだけは
    seido を None にする（raw/ にだけ残る）。
    """
    from .store import read_front, read_sections, seido_dir

    todo = []
    for r in records:
        if r.seido is None:
            continue
        if len(r.source_text or "") < MIN_INPUT_CHARS:
            r.seido = None  # 本文がほとんど無い。制度の案内として扱わない
            continue
        md_path = seido_dir(root, source_name, r.lg_code) / f"{r.record_id}.md"
        if md_path.exists():
            r.seido.sections = read_sections(md_path)
            r.seido.facts_sha256 = read_front(md_path).get("facts_sha256")
        # 項目が 1 つも取れなかったページも、同じ本文なら取り出し直さない（毎回 GPU を待たない）
        if r.seido.facts_sha256 == r.raw["content_sha256"]:
            continue
        todo.append(r)
    if not todo or llm_session is None:
        return 0
    done = 0
    with llm_session() as llm:
        for r in todo:
            if deadline is not None and time.monotonic() > deadline:
                break
            r.seido.sections = extract(llm, r.raw["title"], r.source_text or "").sections
            r.seido.facts_sha256 = r.raw["content_sha256"]
            done += 1
    return done
