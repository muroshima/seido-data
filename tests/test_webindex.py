import urllib.error

import pytest

from builder import webpage
from builder.sources import webindex

SITE = "https://www.city.example.lg.jp"
ROW = {"covers": "lg:131016", "format": "html", "url": f"{SITE}/kosodate/teate/index.html"}


def page(title: str, text: str = "", links: list[tuple[str, str]] = ()) -> webpage.Page:
    return webpage.Page(title=title, text=text or f"{title}の本文", links=list(links))


@pytest.fixture
def site(monkeypatch):
    """URL → Page（例外なら取得失敗）のサイトを差し替える。robots.txt は /secret/ を禁止。"""

    def setup(pages: dict):
        def fetch(url):
            if isinstance(pages[url], Exception):
                raise pages[url]
            return pages[url]

        monkeypatch.setattr(webindex.webpage, "fetch", fetch)
        monkeypatch.setattr(
            webindex.http, "get", lambda url, params=None: b"User-agent: *\nDisallow: /secret/\n"
        )
        webindex.robots.cache_clear()

    return setup


def gone(url):
    return urllib.error.HTTPError(url, 404, "Not Found", {}, None)


def test_collects_program_pages_and_skips_menus(site):
    site(
        {
            ROW["url"]: page(
                "子育ての手当",
                links=[
                    (f"{SITE}/a0020/kosodate/jidouteate.html", "児童手当"),
                    (f"{SITE}/kosodate/teate/iryo/index.html", "医療費の助成"),  # 配下の一覧
                    (f"{SITE}/kurashi/index.html", "くらし"),  # サイトのメニュー
                    (f"{SITE}/kosodate/teate/form.pdf", "申請書"),
                    (f"{SITE}/cgi-bin/inquiry.php", "問い合わせ"),
                    (f"{SITE}/secret/x.html", "robots で禁止"),
                    ("https://other.example.jp/x.html", "外部サイト"),
                    (f"{SITE}/kosodate/teate/old.html", "リンク切れ"),
                ],
            ),
            f"{SITE}/kosodate/teate/iryo/index.html": page(
                "医療費の助成", links=[(f"{SITE}/kosodate/teate/iryo/kodomo.html", "子ども医療費")]
            ),
            f"{SITE}/a0020/kosodate/jidouteate.html": page("児童手当"),
            f"{SITE}/kosodate/teate/iryo/kodomo.html": page("子ども医療費助成"),
            f"{SITE}/kosodate/teate/old.html": gone(f"{SITE}/kosodate/teate/old.html"),
        }
    )
    records = webindex.fetch(ROW).units["131016"]
    assert sorted(r.raw["title"] for r in records) == ["児童手当", "子ども医療費助成"]
    r = next(r for r in records if r.raw["title"] == "児童手当")
    assert set(r.raw) == {"url", "title", "content_sha256", "content_length"}
    assert r.source_text == "児童手当の本文" and r.seido.sections == {}


def test_plain_index_page_does_not_follow_sub_listings(site):
    """一覧ページが普通のページ（台東区 /benri/teate-josei.html）なら、配下の一覧を辿らない。"""
    row = {**ROW, "url": f"{SITE}/benri/teate-josei.html"}
    site(
        {
            row["url"]: page(
                "手当・助成",
                links=[
                    (f"{SITE}/benri/faq/index.html", "よくある質問"),
                    (f"{SITE}/kosodate/jidouteate.html", "児童手当"),
                ],
            ),
            f"{SITE}/kosodate/jidouteate.html": page("児童手当"),
        }
    )
    assert [r.raw["title"] for r in webindex.fetch(row).units["131016"]] == ["児童手当"]


def test_other_errors_fail_the_source(site):
    site(
        {
            ROW["url"]: page("一覧", links=[(f"{SITE}/kosodate/jidouteate.html", "児童手当")]),
            f"{SITE}/kosodate/jidouteate.html": OSError("timeout"),
        }
    )
    with pytest.raises(OSError):
        webindex.fetch(ROW)


def test_record_id_is_stable_and_readable():
    a = webindex.record_id(f"{SITE}/kosodate/jidouteate.html")
    assert a.startswith("jidouteate-") and a == webindex.record_id(
        f"{SITE}/kosodate/jidouteate.html"
    )
    assert a != webindex.record_id(f"{SITE}/other/jidouteate.html")


def test_query_pages_get_distinct_ids():
    a = webindex.record_id(f"{SITE}/detail.php?id=1")
    b = webindex.record_id(f"{SITE}/detail.php?id=2")
    assert a != b and a.startswith("detail-")


def test_index_disallowed_by_robots_fails(site):
    site({})
    with pytest.raises(PermissionError):
        webindex.fetch({**ROW, "url": f"{SITE}/secret/index.html"})


def test_gone_sub_listing_is_skipped(site):
    site(
        {
            ROW["url"]: page(
                "一覧",
                links=[
                    (f"{SITE}/kosodate/teate/old/index.html", "消えた下位の一覧"),
                    (f"{SITE}/kosodate/jidouteate.html", "児童手当"),
                ],
            ),
            f"{SITE}/kosodate/teate/old/index.html": gone(f"{SITE}/kosodate/teate/old/index.html"),
            f"{SITE}/kosodate/jidouteate.html": page("児童手当"),
        }
    )
    assert [r.raw["title"] for r in webindex.fetch(ROW).units["131016"]] == ["児童手当"]


def test_sub_listing_without_program_links_is_a_program_page(site):
    """/ で終わる制度ページ（八丈町の WordPress）は、リンクが無ければ制度ページとして扱う。"""
    row = {**ROW, "url": f"{SITE}/kosodate/josei-teate/"}
    site(
        {
            row["url"]: page(
                "助成・手当",
                links=[
                    (f"{SITE}/kosodate/josei-teate/jidoteate/", "児童手当のご案内"),
                    (f"{SITE}/kosodate/", "妊娠・出産・子育て"),  # 配下にない分類
                ],
            ),
            f"{SITE}/kosodate/josei-teate/jidoteate/": page(
                "児童手当のご案内", links=[(f"{SITE}/kosodate/", "妊娠・出産・子育て")]
            ),
        }
    )
    assert [r.raw["title"] for r in webindex.fetch(row).units["131016"]] == ["児童手当のご案内"]


def test_single_page_source_is_one_program_page(site):
    """一覧の無い村は、制度ページそのものを 1 件として取り込み、リンクは辿らない。"""
    row = {**ROW, "url": f"{SITE}/life/welfare.html", "format": "html-page"}
    site(
        {
            row["url"]: page(
                "福祉", "乳幼児医療助成と補聴器購入助成", [(f"{SITE}/life/other.html", "別ページ")]
            )
        }
    )
    records = webindex.fetch(row).units["131016"]
    assert [(r.raw["url"], r.raw["title"]) for r in records] == [(row["url"], "福祉")]
    assert records[0].source_text == "乳幼児医療助成と補聴器購入助成"


def test_single_page_without_heading_uses_source_name(site):
    row = {**ROW, "url": f"{SITE}/life/welfare.html", "format": "html-page", "name": "福祉"}
    site({row["url"]: page("", "乳幼児医療助成")})
    assert [r.raw["title"] for r in webindex.fetch(row).units["131016"]] == ["福祉"]


def test_pdf_source_is_one_program_page_named_by_source(site, monkeypatch):
    """制度の説明が PDF にしか無いときは、PDF の文字を本文として 1 件にする。"""
    row = {**ROW, "url": f"{SITE}/data/hojo/gaiyou.pdf", "format": "pdf", "name": "起業支援"}
    site({})
    monkeypatch.setattr(webindex.webpage, "pdf_text", lambda data: "起業する方に上限300万円")
    records = webindex.fetch(row).units["131016"]
    assert [(r.raw["url"], r.raw["title"]) for r in records] == [(row["url"], "起業支援")]
    assert records[0].source_text == "起業する方に上限300万円"


def test_same_page_linked_with_http_and_https_is_one_record(site):
    links = [
        (f"{SITE}/kosodate/teate/a.html", "児童手当"),
        (f"{SITE.replace('https', 'http')}/kosodate/teate/a.html", "児童手当"),
    ]
    site({ROW["url"]: page("手当", links=links), links[0][0]: page("児童手当")})
    assert [r.raw["title"] for r in webindex.fetch(ROW).units["131016"]] == ["児童手当"]


def test_image_link_then_text_link_keeps_text(monkeypatch):
    """東吉野村: 同じ URL に画像のリンク（文字なし）と文字のリンクが並ぶ。"""
    monkeypatch.setattr(webindex, "allowed", lambda url: True)
    links = [("https://example.jp/a.html", ""), ("https://example.jp/a.html", "給食費の半額助成")]
    assert webindex.candidates("https://example.jp/list/", links) == [
        ("https://example.jp/a.html", "給食費の半額助成")
    ]


def test_query_pages_format_takes_query_links_as_pages(site):
    """新温泉町: /page/?mode=detail&page_id=… は / で終わっても制度ページ（format=html-query）。"""
    index = f"{SITE}/p/list/C0603/"
    detail = f"{SITE}/page/?mode=detail&page_id=1"
    site({index: page("児童福祉", links=[(detail, "児童手当")]), detail: page("児童手当")})
    row = {**ROW, "url": index}
    assert webindex.fetch(row).units["131016"] == []  # html では一覧とみなして辿らない
    records = webindex.fetch({**row, "format": "html-query"}).units["131016"]
    assert [r.raw["title"] for r in records] == ["児童手当"]


def test_numbered_article_page_is_a_program_page_not_a_listing(site):
    """小樽市: 一覧から記事 /docs/<番号>/ へリンクする。/ で終わっても制度ページ。"""
    index = f"{SITE}/categories/bunya/kosodate/kodomo_iryo/"
    article = f"{SITE}/docs/2024062400026/"
    site(
        {
            index: page(
                "こどもの医療",
                links=[
                    (article, "こども医療費助成制度"),
                    (f"{SITE}/categories/kubun/madoguti/", "窓口"),
                ],
            ),
            article: page("こども医療費助成制度"),
        }
    )
    records = webindex.fetch({**ROW, "url": index}).units["131016"]
    assert [r.raw["title"] for r in records] == ["こども医療費助成制度"]


def test_wordpress_dated_post_is_a_program_page_not_a_listing(site):
    """坂町（WordPress）: 一覧から投稿 /2024/12/24/<名前>/ へリンクする。これも制度ページ。"""
    index = f"{SITE}/category/kosodate/jidouteate/"
    post = f"{SITE}/2024/12/24/%e5%85%90%e7%ab%a5%e6%89%8b%e5%bd%93-2/"
    site({index: page("児童手当", links=[(post, "児童手当")]), post: page("児童手当")})
    records = webindex.fetch({**ROW, "url": index}).units["131016"]
    assert [r.raw["title"] for r in records] == ["児童手当"]


@pytest.mark.parametrize(
    "path",
    ["/2024/12/", "/2024/12/24/", "/2024/12/page/2/", "/category/2024/"],
)
def test_date_archives_are_still_listings(path):
    assert webindex.is_listing(f"{SITE}{path}")


def test_long_numbered_directory_is_still_a_listing():
    """矢巾町の /soshiki/jyumin/kurashi/17123198613702/ は一覧。番号だけでは記事にしない。"""
    assert webindex.is_listing(f"{SITE}/soshiki/jyumin/kurashi/17123198613702/")
    assert not webindex.is_listing(f"{SITE}/life/docs/2025052900014/")


def test_source_updated_comes_from_the_page(site):
    """制度ページの更新日を source_updated に入れる。本文に無ければページ全体から読む。"""
    a, b = f"{SITE}/kosodate/teate/a.html", f"{SITE}/kosodate/teate/b.html"
    site(
        {
            ROW["url"]: page("子育ての手当", links=[(a, "児童手当"), (b, "医療費")]),
            a: page("児童手当", text="児童手当の本文\n更新日：令和8年4月1日"),
            b: webpage.Page(title="医療費", text="医療費の本文", updated="2025-03-01"),
        }
    )
    fetched = webindex.fetch(ROW)
    got = {r.seido.title: r.seido.source_updated for r in fetched.units["131016"]}
    assert got == {"児童手当": "2026-04-01", "医療費": "2025-03-01"}


def test_robots_redirect_loop_is_treated_as_no_robots(monkeypatch):
    """robots.txt が自分自身への 301 を返し続けても、取得元の失敗にしない（岐阜県内）。"""

    def loop(url, params=None):
        raise urllib.error.HTTPError(url, 301, "redirect loop", {}, None)

    monkeypatch.setattr(webindex.http, "get", loop)
    webindex.robots.cache_clear()
    assert webindex.allowed(f"{SITE}/kosodate/teate/index.html")
    webindex.robots.cache_clear()


def test_robots_server_error_still_fails(monkeypatch):
    def down(url, params=None):
        raise urllib.error.HTTPError(url, 503, "unavailable", {}, None)

    monkeypatch.setattr(webindex.http, "get", down)
    webindex.robots.cache_clear()
    with pytest.raises(urllib.error.HTTPError):
        webindex.allowed(f"{SITE}/kosodate/teate/index.html")
    webindex.robots.cache_clear()


@pytest.mark.parametrize("covers", ["gov:2000012010019", "lg:*", "gov:*", "lg:131016;lg:131024"])
def test_covers_is_one_local_government_or_one_national_agency(site, covers):
    """国の機関の取得元（内閣府）は、法人番号の団体として取り込む。複数の団体はとれない。"""
    row = {**ROW, "covers": covers, "format": "html-page"}
    site({row["url"]: page("被災者生活再建支援制度", "住宅が全壊した世帯に最大300万円")})
    if covers.startswith("gov:2"):
        assert list(webindex.fetch(row).units) == ["2000012010019"]
    else:
        with pytest.raises(ValueError, match="1 団体"):
            webindex.fetch(row)
