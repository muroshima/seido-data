import io

import pytest

from builder import webpage

HTML = """
<ul>
  <li><a href="../../../_res/p/20260801_01.csv">公共施設一覧 （CSV 28.4KB）</a></li>
  <li><a href="../../../_res/p/20260801_22.csv">支援制度（給付金）情報 （CSV 55.0KB）</a></li>
  <li><a href="/docs/shien.pdf">支援制度の案内（PDF）</a></li>
</ul>
"""
PAGE = "https://www.city.example.lg.jp/municipal/outline/opendata/1019098.html"


def test_resources_follow_link_text(monkeypatch):
    monkeypatch.setattr(webpage.http, "get", lambda url, params=None: HTML.encode())
    assert webpage.resources(PAGE, "支援制度") == [
        {
            "format": "CSV",
            "url": "https://www.city.example.lg.jp/_res/p/20260801_22.csv",
            "name": "支援制度（給付金）情報 （CSV 55.0KB）",
        }
    ]


def test_scope_ends_at_main_even_with_omitted_end_tags():
    """<li> の閉じタグが省略されていても、</main> のあとは拾わない。"""
    html = (
        "<body><nav><a href='/menu'>メニュー</a></nav>"
        "<main><h1>手当</h1><ul><li><a href='/a.html'>児童手当</a><li>医療費助成</ul></main>"
        "<aside><a href='/x.html'>関係ないリンク</a>外の文字</aside></body>"
    )
    page = webpage.parse(html, "https://www.city.example.lg.jp/")
    assert page.title == "手当"
    assert "医療費助成" in page.text and "外の文字" not in page.text
    assert page.links == [("https://www.city.example.lg.jp/a.html", "児童手当")]


def test_skip_tags_inside_main_are_ignored():
    html = "<main><nav><a href='/p.html'>パンくず</a></nav><p>本文</p><script>x=1</script></main>"
    page = webpage.parse(html, "https://www.city.example.lg.jp/")
    assert page.text == "本文" and page.links == []


def test_content_id_excludes_site_menu_outside_it():
    """<main> が無いサイト（新宿区）は、本文の id の中だけを読み、共通メニューを拾わない。"""
    html = (
        "<body><div id='gDef'><ul><li><a href='/kurashi/'>くらし</a></ul></div>"
        "<div id='primary'><h1>手当</h1><a href='/a.html'>児童手当</a></div>"
        "<div id='secondary'><a href='/gomi/'>ごみ・資源</a></div></body>"
    )
    page = webpage.parse(html, "https://www.city.example.lg.jp/")
    assert page.links == [("https://www.city.example.lg.jp/a.html", "児童手当")]


def test_empty_region_falls_back_to_next_candidate():
    """id が中身の無い目印の要素に付いていたら、次の候補（最後は <body>）を読む。"""
    html = "<body><a id='content'></a><div class='list'><a href='/a.html'>児童手当</a></div></body>"
    page = webpage.parse(html, "https://www.city.example.lg.jp/")
    assert page.links == [("https://www.city.example.lg.jp/a.html", "児童手当")]


def test_content_class_excludes_site_menu_outside_it():
    """本文の id も <main> も無いサイト（羽村市）は、本文の class の中だけを読む。"""
    html = (
        "<body><div class='g_navi'><a href='/kurashi/'>くらし</a></div>"
        "<div class='main_naka cat'><a href='/a.html'>児童手当</a></div>"
        "<div class='foot'><a href='/gomi/'>ごみ</a></div></body>"
    )
    page = webpage.parse(html, "https://www.city.example.lg.jp/")
    assert page.links == [("https://www.city.example.lg.jp/a.html", "児童手当")]


def test_skip_classes_inside_region_are_ignored():
    """本文と同じ要素の中にあるパンくず・関連リンク（練馬区）は読まない。"""
    html = (
        "<body><div id='wrap'><div class='pankuzu'><a href='/'>トップ</a></div>"
        "<p>児童手当の案内</p><div class='lobgbox losubnavi'><a href='/x.html'>他の分類</a></div>"
        "</div></body>"
    )
    page = webpage.parse(html, "https://www.city.example.lg.jp/")
    assert page.text == "児童手当の案内"
    assert page.links == []


def test_skip_link_marker_with_content_id_is_not_the_region():
    """本文の id が「ここから本文です」の目印（三鷹市）に付いていたら、本文の class を読む。"""
    html = (
        "<body><p id='contents' class='skip'>ここから本文です</p>"
        "<div class='side'><a href='/x.html'>同じ分類</a></div>"
        "<div class='main'><a href='/a.html'>児童手当</a></div></body>"
    )
    page = webpage.parse(html, "https://www.city.example.lg.jp/")
    assert page.links == [("https://www.city.example.lg.jp/a.html", "児童手当")]


def minimal_pdf(text: str) -> bytes:
    """文字を 1 行だけ持つ PDF（Helvetica・ASCII）。"""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
        b" /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    out += b"startxref\n%d\n%%%%EOF\n" % xref
    return out


def test_pdf_text_reads_text_layer():
    assert webpage.pdf_text(minimal_pdf("Subsidy up to 300000 yen")) == "Subsidy up to 300000 yen"


def test_heading_in_header_inside_main_is_the_title():
    html = (
        "<body><header><h1>サイト名</h1></header><main>"
        "<header><h1>児童手当</h1></header><p>本文</p></main></body>"
    )
    page = webpage.parse(html, "https://example.jp/a.html")
    assert (page.title, page.text) == ("児童手当", "本文")


def test_heading_in_site_header_is_not_the_title_when_region_is_body():
    page = webpage.parse(
        "<body><header><h1>サイト名</h1></header><p>本文</p></body>", "https://example.jp/"
    )
    assert page.title == ""


def test_header_inside_article_is_read():
    """SHIRASAGI の一覧（芦別市）。各記事のリンクは <article><header> の中にある。"""
    html = (
        '<body><header><h1>芦別市</h1></header><div id="main"><header><h1>医療助成</h1></header>'
        '<div class="pages"><article><header><time>2022年9月8日</time>'
        '<h2><a href="/docs/5018.html">重度障害の方</a></h2></header></article></div></div></body>'
    )
    page = webpage.parse(html, "https://www.city.ashibetsu.hokkaido.jp/fukushi/iryo/")
    assert page.title == "医療助成"
    assert page.text == "2022年9月8日\n重度障害の方"
    assert page.links == [("https://www.city.ashibetsu.hokkaido.jp/docs/5018.html", "重度障害の方")]


def test_nav_inside_article_is_read():
    """滝上町の一覧。下位のページへのリンクは <article><nav> の中にある。外の <nav> は読まない。"""
    html = (
        '<body><nav><a href="/">トップ</a></nav><main id="contents"><article id="mainContents">'
        '<h2>医療費助成について</h2><nav id="categoryNavi"><ul>'
        '<li><a href="/kurashi/iryohijosei/nyuyoji.html">子ども医療給付事業</a></li></ul></nav>'
        '</article><nav id="localNavi"><a href="/kurashi/iryohijosei/">医療費助成について</a></nav>'
        "</main></body>"
    )
    page = webpage.parse(html, "https://town.takinoue.hokkaido.jp/kurashi/iryohijosei/")
    assert page.text == "医療費助成について\n子ども医療給付事業"
    assert page.links == [
        ("https://town.takinoue.hokkaido.jp/kurashi/iryohijosei/nyuyoji.html", "子ども医療給付事業")
    ]


def test_recommended_pages_are_ignored():
    """北杜市の推薦欄も <article><header> にリンクを置く。中身が入れ替わるので読まない。"""
    html = (
        "<body><main><h1>医療費助成</h1><p>本文</p>"
        '<div class="recommend-similarity contents"><h2>このページと関連性の高いページ</h2>'
        '<article><header><h3><a href="/docs/33153.html">人間ドック</a></h3></header></article>'
        "</div></main></body>"
    )
    page = webpage.parse(html, "https://www.city.hokuto.yamanashi.jp/a.html")
    assert (page.text, page.links) == ("医療費助成\n本文", [])


def test_search_breadcrumb_and_side_menu_inside_region_are_ignored():
    html = (
        '<body><div id="content"><div class="boxKeywordSearch">検索</div>'
        '<div class="boxBreadcrumb">トップ &gt; 手当</div><div id="main"><h1>特別障害者手当</h1>'
        '<p>月額 30,450円</p></div><div id="side">障害のある方のためにの分類一覧</div></div></body>'
    )
    page = webpage.parse(html, "https://www.city.hachioji.tokyo.jp/a.html")
    assert (page.title, page.text) == ("特別障害者手当", "特別障害者手当\n月額 30,450円")


def test_aside_inside_main_is_ignored():
    """日替わりのおすすめ（aside）で本文が毎日変わって見えないようにする。"""
    html = (
        "<body><main><h1>特別児童扶養手当</h1><p>月額の手当</p>"
        '<aside class="page-bottom__item">これにも注目 障害児福祉手当</aside></main></body>'
    )
    assert webpage.parse(html, "https://www.city.machida.tokyo.jp/a.html").text == (
        "特別児童扶養手当\n月額の手当"
    )


def test_contact_aside_is_kept():
    html = (
        "<body><main><h1>手当</h1><p>月額</p>"
        '<aside class="contact" id="contact"><p>障がい福祉課 電話：042-724-2148</p></aside>'
        '<aside class="kiji_aside kakuka"><p>町民課保険年金係</p></aside>'
        '<aside class="feedback-area">役に立ちましたか</aside></main></body>'
    )
    assert webpage.parse(html, "https://example.jp/a.html").text == (
        "手当\n月額\n障がい福祉課 電話：042-724-2148\n町民課保険年金係"
    )


def test_broken_link_is_skipped():
    """全角コロンの電話番号リンク（横瀬町）で URL の解析が止まらないこと。"""
    html = (
        '<main><a href="//tel：０４９４２５０１１０">電話</a><a href="/a.html">児童手当</a></main>'
    )
    assert webpage.parse(html, "https://www.town.example.jp/").links == [
        ("https://www.town.example.jp/a.html", "児童手当")
    ]


def test_decode_reads_shift_jis_page():
    html = '<meta charset="Shift_JIS"><main><p>児童手当</p></main>'.encode("cp932")
    assert "児童手当" in webpage.decode(html)


def test_decode_falls_back_to_shift_jis_when_meta_says_utf8():
    """佐用町: meta は UTF-8 だが、中身は Shift_JIS。"""
    html = '<meta charset="utf-8"><main><p>子育て支援券</p></main>'.encode("cp932")
    assert "子育て支援券" in webpage.decode(html)


def test_decode_keeps_utf8_with_a_few_broken_bytes():
    """UTF-8 のページに壊れたバイトが 1 つ混ざっても、ページ全体を Shift_JIS で読まない。"""
    body = "児童手当の支給について。" * 20
    html = f'<meta charset="utf-8"><main><p>{body}</p></main>'.encode() + b"\xff"
    assert body in webpage.decode(html)


def test_decode_keeps_utf8():
    html = '<meta charset="Shift_JIS"><p>手当</p>'.encode()
    assert webpage.decode(html) == '<meta charset="Shift_JIS"><p>手当</p>'


def test_bare_ampersand_in_query_is_not_an_entity():
    """佐用町: `&section_id=` を `§ion_id=` と読まない。本文の `&` もそのまま。"""
    html = '<main><a href="/r.jsp?a=1&section_id=2&region=3">育児</a><p>A&B=1</p></main>'
    page = webpage.parse(html, "https://example.jp/")
    assert page.links == [("https://example.jp/r.jsp?a=1&section_id=2&region=3", "育児")]
    assert "A&B=1" in page.text


def test_title_class_is_the_title_when_no_h1():
    """曽爾村: 本文に h1 が無く、題名は div.info__title にある。他の分類のメニューは除く。"""
    html = """<body><nav>メニュー</nav><div class="main_section">
      <div class="info__title">高齢者等福祉タクシー利用助成事業</div>
      <ul class="side-menugroup__edge"><li><a href="/menu/9">道路・河川</a></li></ul>
      <p>対象者 70 歳以上</p></div></body>"""
    page = webpage.parse(html, "https://example.jp/info/1")
    assert page.title == "高齢者等福祉タクシー利用助成事業"
    assert "道路・河川" not in page.text


def test_many_h1_in_region_use_document_title():
    """佐用町: h1 を本文の小見出しに使うので、<title> の先頭の段を題名にする。"""
    html = """<title>通院にかかる交通費の助成制度｜佐用町</title>
      <main><h1>▶対象者</h1><p>町民</p><h1>▶助成対象</h1><p>交通費</p></main>"""
    assert webpage.parse(html, "https://example.jp/").title == "通院にかかる交通費の助成制度"


def test_document_title_drops_site_name():
    html = "<title>浄化槽設置整備事業補助金 | 東吉野村</title><main><h1><img alt=''></h1></main>"
    page = webpage.parse(html, "https://example.jp/")
    assert (page.title, page.doc_title) == ("", "浄化槽設置整備事業補助金")


def test_tsumagoi_region_skips_menu_and_breadcrumb():
    """嬬恋村は本文が id="content-noside"。その外のサイトのメニューと、中のパンくずを読まない。"""
    html = (
        '<body><div id="container"><ul><li><a href="/www/genre/1/index.html">くらしの情報</a>'
        '</ul><div id="content-noside"><h1>補装具費の支給</h1><p id="crumb">'
        '<a href="/www/index.html">トップ</a>&nbsp;&gt;補装具費の支給</p>'
        '<div class="ContentsArea"><p>補装具の購入費を支給します。</p></div></div></div></body>'
    )
    page = webpage.parse(html, "https://www.vill.tsumagoi.gunma.jp/www/contents/1/index.html")
    assert (page.title, page.text) == (
        "補装具費の支給",
        "補装具費の支給\n補装具の購入費を支給します。",
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("概要\n更新日令和8年4月1日水曜日\nコンテンツID022518", "2026-04-01"),
        ("最終更新日：２０２５年３月１日", "2025-03-01"),
        ("更新日: 2024/11/05", "2024-11-05"),
        ("ページ番号1001 2023年10月2日更新", "2023-10-02"),
        ("令和元年5月7日（火曜日）更新", "2019-05-07"),
        ("令和6年2月30日更新", None),  # 存在しない日
        ("申請は令和8年4月1日から受け付けます", None),  # 更新日ではない日付
        ("", None),
    ],
)
def test_updated_date(text, expected):
    assert webpage.updated_date(text) == expected


def test_pdf_text_reads_aes_encrypted_pdf():
    """内閣府の被災者支援制度の PDF: 開くのにパスワードは要らないが、AES で暗号化してある。"""
    import pypdf

    writer = pypdf.PdfWriter(
        clone_from=pypdf.PdfReader(io.BytesIO(minimal_pdf("Loan 3000000 yen")))
    )
    writer.encrypt(user_password="", owner_password="owner", algorithm="AES-128")
    out = io.BytesIO()
    writer.write(out)
    assert webpage.pdf_text(out.getvalue()) == "Loan 3000000 yen"
