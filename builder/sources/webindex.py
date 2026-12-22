"""自治体の支援制度の一覧ページを巡回し、制度ページごとに 1 件のレコードを作る。

対応表の 1 行が 1 自治体の 1 つの一覧ページに当たる（kind=web, format=html）。
一覧ページの無い小さな村などは、制度ページそのものを 1 行にする（format=html-page）。
制度の説明が PDF にしか無いときは、その PDF を 1 行にする（format=pdf）。
制度ページの URL がクエリ付きで / で終わるサイトは format=html-query にする（新温泉町の
/page/?mode=detail&page_id=…）。クエリ付きのリンクを一覧ではなく制度ページとして扱う。
全体の規則にしないのは、ほかのサイトでは問い合わせフォーム（/contact/?section_id=…）なども
制度ページとして拾ってしまうため

- 一覧ページの本文領域から、同じサイトの HTML ページへのリンクを集める
- 一覧ページが index.html や / で終わる索引なら、その配下の下位の一覧を 1 階層だけ辿る。
  辿った先に制度ページへのリンクが無ければ、それ自体を制度ページとして扱う
- 配下にない一覧ページへのリンク（サイトのカテゴリメニュー）は辿らない
- /docs/<番号>/ のような記事ページは、/ で終わっても一覧ではなく制度ページとして扱う
- 制度ページは本文のハッシュだけを raw/ に置き、本文は照合用に Record.source_text に持つ

制度の情報（対象者・金額など）はここでは埋めない。別の段階（LLM の抽出）で埋める。
"""

import hashlib
import re
import urllib.error
import urllib.parse
import urllib.robotparser
from functools import cache

from .. import http, webpage
from ..model import Record, Seido
from . import Fetched, today

# 1 つの団体。地方公共団体は団体コード、国の機関は法人番号
LG = re.compile(r"^(?:lg:(\d{6})|gov:(\d{13}))$")
NOT_HTML = re.compile(r"\.(pdf|docx?|xlsx?|csv|zip|jpe?g|png|gif|txt|pptx?)$", re.IGNORECASE)
NOT_PAGE = re.compile(r"/cgi-bin/|/cgi-\w+/|/search/|/form/|/rss", re.IGNORECASE)
MAX_PAGES = 300
GONE = (404, 410)
SINGLE_PAGE = "html-page"  # 一覧ではなく制度ページそのもの。リンクは辿らない
PDF = "pdf"  # 制度の説明の PDF そのもの。題名は対応表の名前
QUERY_PAGES = "html-query"  # クエリ付きのリンクは / で終わっても制度ページ
# / で終わっても一覧ではない記事ページ。記事に番号を振る CMS（小樽市の /docs/2020120700879/）と、
# 投稿日を URL に入れる WordPress（坂町の /2024/12/24/児童手当-2/）。日付だけの月別・日別の
# 一覧（/2024/12/）は、最後が数字だけになるので含めない
ARTICLE = re.compile(
    r"/(?:docs?|documents?|articles?)/\d{8,}/$"
    r"|/(?:19|20)\d\d/\d\d/(?:\d\d/)?[^/]*[^/\d][^/]*/$"
)


def fetch(row: dict[str, str]) -> Fetched:
    m = LG.match(row["covers"])
    if not m:
        raise ValueError(
            f"covers は 1 団体（lg:<団体コード> か gov:<法人番号>）: {row['covers']!r}"
        )
    lg_code = m.group(1) or m.group(2)
    index_url = row["url"]
    if not allowed(index_url):
        # 一覧ページ自体が robots.txt で禁止されている。既存のレコードは残す
        raise PermissionError(f"robots.txt で禁止されている: {index_url}")
    if row["format"] == PDF:
        record = to_record(lg_code, index_url, row["name"], webpage.pdf_text(http.get(index_url)))
        return Fetched(observed=today(), units={lg_code: [record]})
    index = webpage.fetch(index_url)
    if row["format"] == SINGLE_PAGE:
        record = to_record(
            lg_code, index_url, index.title or row["name"], index.text, index.updated
        )
        return Fetched(observed=today(), units={lg_code: [record]})

    def listing(url: str) -> bool:
        return is_listing(url) and not (
            row["format"] == QUERY_PAGES and urllib.parse.urlsplit(url).query
        )

    pages: dict[str, str] = {}  # 制度ページの URL → リンク文
    for url, text in candidates(index_url, index.links):
        if listing(url):
            # 下位の一覧は、一覧ページ自体がディレクトリの索引（index.html・/）のときだけ辿る。
            # 普通のページ（台東区の /benri/teate-josei.html など）の配下には無関係な一覧がある
            if url != index_url and is_listing(index_url) and under(url, index_url):
                try:
                    sub = webpage.fetch(url)
                except urllib.error.HTTPError as e:
                    if e.code in GONE:
                        continue  # 下位の一覧へのリンク切れ
                    raise
                found = [(u, t) for u, t in candidates(url, sub.links) if not listing(u)]
                if not found:
                    # 制度ページへのリンクが無い。/ で終わる URL の制度ページ（八丈町の WordPress）
                    pages.setdefault(url, text)
                for u, t in found:
                    pages.setdefault(u, t)
        else:
            pages.setdefault(url, text)
    if len(pages) > MAX_PAGES:
        raise RuntimeError(f"制度ページの候補が {len(pages)} 件と多すぎる（一覧の判定を見直す）")

    records = []
    seen: set[str] = set()
    # https を先に見る。同じページへの、http と https だけが違うリンク（南足柄市）は 1 件にする
    for url, link_text in sorted(pages.items(), key=lambda p: (p[0].startswith("http:"), p[0])):
        if (rid := record_id(url)) in seen:
            continue
        seen.add(rid)
        try:
            page = webpage.fetch(url)
        except urllib.error.HTTPError as e:
            if e.code in GONE:
                continue  # 一覧からのリンク切れ。制度ページは存在しない
            raise
        records.append(
            to_record(
                lg_code, url, page.title or link_text or page.doc_title, page.text, page.updated
            )
        )
    return Fetched(observed=today(), units={lg_code: records})


def candidates(base_url: str, links: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """同じサイトの HTML ページへのリンク（重複と自分自身を除く）。

    同じ URL へのリンクが画像と文字の 2 つ並ぶとき（東吉野村）は、文字のあるほうのリンク文を使う。
    """
    host = urllib.parse.urlsplit(base_url).netloc
    seen, found = {base_url}, []
    for url, text in links:
        if url in seen and text:
            found = [(u, t or text) if u == url else (u, t) for u, t in found]
            continue
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or parts.netloc != host:
            continue
        if NOT_HTML.search(parts.path) or NOT_PAGE.search(parts.path) or url in seen:
            continue
        if not allowed(url):
            continue
        seen.add(url)
        found.append((url, text))
    return found


@cache
def robots(origin: str) -> urllib.robotparser.RobotFileParser | None:
    """サイトの robots.txt。取れなければ None（制限なしとして扱う）。

    リダイレクトが続く robots.txt は無いものとして扱う（RFC 9309 2.3.1.2）。岐阜県内の
    自治体サイトは、robots.txt に自分自身への 301 を 1 分ほど返すことがある
    """
    parser = urllib.robotparser.RobotFileParser()
    try:
        parser.parse(http.get(f"{origin}/robots.txt").decode("utf-8", "replace").splitlines())
    except urllib.error.HTTPError as e:
        if e.code in GONE or e.code == 403 or 300 <= e.code < 400:
            return None
        raise
    return parser


def allowed(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    parser = robots(f"{parts.scheme}://{parts.netloc}")
    return parser is None or parser.can_fetch(http.USER_AGENT, url)


def is_listing(url: str) -> bool:
    path = urllib.parse.urlsplit(url).path
    if ARTICLE.search(path):
        return False
    return path.endswith("/") or path.endswith("/index.html") or path.endswith("/index.htm")


def under(url: str, index_url: str) -> bool:
    """url が一覧ページのディレクトリの配下にあるか。"""
    base = urllib.parse.urlsplit(index_url).path.rsplit("/", 1)[0] + "/"
    return urllib.parse.urlsplit(url).path.startswith(base)


def record_id(url: str) -> str:
    """URL のパスとクエリから作る、変わらない ID（読めるように末尾の名前を残す）。"""
    parts = urllib.parse.urlsplit(url)
    name = re.sub(r"\.\w+$", "", parts.path.rstrip("/").rsplit("/", 1)[-1]) or "index"
    # ?id=1 と ?id=2 のように、クエリで制度を分けるサイトがある
    key = parts.path + (f"?{parts.query}" if parts.query else "")
    return f"{name[:40]}-{hashlib.sha1(key.encode()).hexdigest()[:8]}"


def to_record(lg_code: str, url: str, title: str, text: str, updated: str | None = None) -> Record:
    body = text.encode()
    return Record(
        lg_code=lg_code,
        lg_name="",
        record_id=record_id(url),
        raw={
            "url": url,
            "title": title,
            "content_sha256": hashlib.sha256(body).hexdigest(),
            "content_length": len(text),
        },
        seido=Seido(
            title=title,
            support=None,
            url=url,
            # ページの「更新日」（#221）。本文の領域を先に見て、無ければページ全体から
            source_updated=webpage.updated_date(text) or updated,
            sections={},
        ),
        source_text=text,
    )
