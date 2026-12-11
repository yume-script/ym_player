"""신문·RSS 소스 (news.py) - 피드 읽기(RSS 2.0·Atom·RDF), 설정 검사, 서버 API(라이브러리·목록·기사·사용자별 범위)."""
import asyncio
import os

import pytest
from aiohttp import web

from ym_player import auth, config_store, news

pytest.importorskip("aiohttp")

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel>
  <title>테스트 일보</title>
  <link>https://news.example/</link>
  <item>
    <title><![CDATA[첫 기사 &amp; 제목]]></title>
    <link>https://news.example/a/1</link>
    <guid>a-1</guid>
    <pubDate>Fri, 11 Dec 2026 08:00:00 +0900</pubDate>
    <dc:creator>홍길동 기자</dc:creator>
    <description><![CDATA[<p>첫 문단 <b>굵게</b>.</p><p>둘째 문단<script>alert(1)</script></p>]]></description>
    <media:content url="https://img.example/1.jpg" medium="image"/>
  </item>
  <item>
    <title>둘째 기사</title>
    <link>https://news.example/a/2</link>
    <pubDate>Fri, 11 Dec 2026 09:30:00 +0900</pubDate>
    <description>&lt;img src="//img.example/2.jpg"&gt; 본문</description>
  </item>
  <item>
    <title>위험한 링크</title>
    <link>javascript:alert(1)</link>
    <guid>a-3</guid>
    <pubDate>Thu, 10 Dec 2026 09:30:00 +0900</pubDate>
  </item>
</channel></rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>내 블로그</title>
  <link rel="alternate" href="https://blog.example/"/>
  <entry>
    <title>블로그 글</title>
    <id>tag:blog,1</id>
    <link rel="alternate" href="https://blog.example/p/1"/>
    <updated>2026-12-11T10:00:00Z</updated>
    <author><name>글쓴이</name></author>
    <content type="html">&lt;p&gt;안녕&lt;/p&gt;</content>
  </entry>
</feed>"""

RDF = """<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel><title>RDF 피드</title><link>https://rdf.example/</link></channel>
  <item><title>RDF 글</title><link>https://rdf.example/1</link><dc:date>2026-12-11T07:00:00+09:00</dc:date></item>
</rdf:RDF>"""


def test_parse_rss():
    f = news.parse_feed(RSS.encode(), 1797000000)
    assert f["title"] == "테스트 일보"
    a, b, c = f["items"]                       # 최신순
    assert a["title"] == "둘째 기사" and a["image"] == "https://img.example/2.jpg" and a["summary"] == "본문"
    assert b["title"] == "첫 기사 & 제목" and b["image"] == "https://img.example/1.jpg" and b["author"] == "홍길동 기자"
    assert b["summary"] == "첫 문단 굵게.\n\n둘째 문단" and "alert" not in b["summary"]
    assert c["link"] == ""                       # http(s)가 아닌 링크는 버린다
    assert b["date"] == 1796943600


def test_parse_atom_and_rdf():
    f = news.parse_feed(ATOM.encode(), 1797000000)
    it = f["items"][0]
    assert f["title"] == "내 블로그" and it["link"] == "https://blog.example/p/1" and it["author"] == "글쓴이"
    assert it["summary"] == "안녕" and it["date"] == 1796983200
    f = news.parse_feed(RDF.encode(), 1797000000)
    assert f["items"][0]["title"] == "RDF 글" and f["items"][0]["link"] == "https://rdf.example/1"
    with pytest.raises(ValueError):
        news.parse_feed(b"<html><body>nope</body></html>")


def test_clean_settings():
    s = news.clean_settings("news", {})
    assert s["outlets"] == news.DEFAULT_OUTLETS and s["cats"][0] == "all" and s["feeds"] == []
    assert all(o in news.OUTLETS for o in news.DEFAULT_OUTLETS)
    assert {o["group"] for o in news.OUTLETS.values()} == set(news.GROUP_NAMES)
    s = news.clean_settings("news", {"outlets": ["donga", "evil"], "cats": ["sports", "x"],
                                     "feeds": "https://a.example/rss | 에이\nfile:///etc/passwd\nhttps://a.example/rss"})
    assert s["outlets"] == ["donga"] and s["cats"] == ["all", "sports"]
    assert [(f["url"], f["title"]) for f in s["feeds"]] == [("https://a.example/rss", "에이")]
    with pytest.raises(ValueError):
        news.clean_settings("news", {"outlets": [], "feeds": []})
    assert news.clean_settings("rss", {"feeds": []}) == {"feeds": [], "logos": []}   # RSS는 비워 두고 저장해도 된다


def test_custom_feed_groups():
    s = news.clean_settings("news", {"outlets": ["ohmynews"], "feeds": "\n".join([
        "http://www.ddanzi.com/rss/s/news | 인텃넷시사 | 딴지일보",      # 예전 분류 이름에 오타 -> 통신·인터넷
        "https://a.example/rss | 경제 지 | 에이경제",                     # 띄어쓰기 -> 경제
        "https://b.example/rss | 블로그 | 비",                            # 없던 분류 -> 새로
        "https://c.example/rss | 블로그 | 씨",
        "https://d.example/rss | 디"])})                                   # 분류 없음 -> 기타
    assert s["feeds"][0] == {"id": news.feed_id("http://www.ddanzi.com/rss/s/news"), "url": "http://www.ddanzi.com/rss/s/news",
                             "title": "딴지일보", "group": "인텃넷시사"}
    assert "group" not in s["feeds"][4] and s["feeds"][4]["title"] == "디"
    assert news.resolve_group("통신 · 인터넷") == ("online", "통신·인터넷") and news.resolve_group("broadcast") == ("broadcast", "방송")
    assert news.resolve_group("종합일간지")[0] == "general" and news.resolve_group("IT 과학")[0] == "it"
    assert news.resolve_group("")[1] == "기타" and news.resolve_group("블로그")[0].startswith("c-")
    libs = {x["title"]: x for x in news.group_libs(s)}
    assert list(libs) == ["경제", "통신·인터넷", "블로그", "기타"]          # 정해진 분류 순서 다음에 새 분류
    online = libs["통신·인터넷"]
    assert [c[1] for c in online["cats"]] == ["전체", "오마이뉴스", "딴지일보"] and len(online["mix"]) == 2
    assert libs["경제"]["cats"] == [] and libs["경제"]["mix"] == [f"f-{news.feed_id('https://a.example/rss')}"]   # 하나뿐이면 단추 없음
    assert [c[1] for c in libs["블로그"]["cats"]] == ["전체", "비", "씨"]
    assert libs["블로그"]["id"] == news.resolve_group("블로그")[0]


def test_group_libs():
    libs = news.group_libs({"outlets": ["chosun", "yna", "jtbc"], "cats": ["all", "sports"]})
    assert [x["id"] for x in libs] == ["g-general", "g-broadcast"]        # 분류 순서대로, 고른 언론사가 있는 분류만
    gen, bc = libs
    assert gen["title"] == "종합" and [c[0] for c in gen["cats"]] == ["@all", "chosun", "chosun:sports", "yna"]   # 고른 분야만 "언론사 · 분야"로
    assert gen["cats"][2][1] == "조선일보 · 스포츠" and gen["feeds"]["chosun:sports"][1].endswith("/category/sports/?outputType=xml")
    assert gen["mix"] == ["chosun", "yna"]
    assert bc["title"] == "방송" and bc["cats"] == [] and bc["mix"] == ["jtbc"]   # 언론사 하나에 분야도 없으면 단추 없음
    assert len(news.OUTLETS) == 43 and set(news.DEFAULT_OUTLETS) <= set(news.OUTLETS)
    assert all(o["site"].startswith("http") and o["feeds"]["all"].startswith("http") for o in news.OUTLETS.values())


@pytest.fixture
def data(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MP_USER", raising=False)
    monkeypatch.delenv("MP_PASSWORD", raising=False)
    monkeypatch.setenv("MP_UPDATE_CHECK", "0")
    auth._fails.clear()
    auth.create_user("boss", "secret1", "admin")
    auth.create_user("kid", "secret2", "user")
    return tmp_path


def test_news_api(data, monkeypatch):
    from aiohttp import CookieJar
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server
    hits = {}

    async def feed(request):
        name = request.match_info["name"]
        hits[name] = hits.get(name, 0) + 1
        if name == "broken":
            return web.Response(status=500, text="x")
        if name == "fresh":   # 지금 기준 30분·5시간·30시간 전 기사 (작성 시간대 거르기)
            import email.utils
            import time as _t
            items = "".join(f"<item><title>{h}시간 전</title><guid>fresh-{h}</guid><pubDate>{email.utils.formatdate(_t.time() - h * 3600)}</pubDate></item>"
                            for h in (0.5, 5, 30))
            return web.Response(text=f'<rss version="2.0"><channel><title>fresh</title>{items}</channel></rss>', content_type="application/xml")
        body = ATOM if name == "atom" else RSS.replace("테스트 일보", name).replace("/a/", f"/{name}/").replace("a-", f"{name}-")
        return web.Response(text=body, content_type="application/xml")

    async def home(request):   # 언론사 홈페이지: apple-touch-icon이 있다
        return web.Response(text='<html><head><link rel="apple-touch-icon" href="/touch.png"></head></html>', content_type="text/html")

    async def touch(request):
        hits["touch"] = hits.get("touch", 0) + 1
        return web.Response(body=b"\x89PNG\r\n\x1a\n" + b"\x00" * 100, content_type="image/png")

    async def main():
        up = web.Application()
        up.router.add_get("/{name}.xml", feed)
        up.router.add_get("/", home)
        up.router.add_get("/touch.png", touch)
        upstream = TestServer(up)
        await upstream.start_server()
        base = f"http://127.0.0.1:{upstream.port}"
        monkeypatch.setitem(news.OUTLETS, "yna", {"group": "general", "name": "연합뉴스", "site": f"{base}/", "feeds": {"all": f"{base}/yna.xml"}})
        monkeypatch.setitem(news.OUTLETS, "donga", {"group": "econ", "name": "동아일보", "feeds": {"all": f"{base}/donga.xml", "sports": f"{base}/dsports.xml"}})
        monkeypatch.setitem(news.OUTLETS, "hani", {"group": "econ", "name": "한겨레", "feeds": {"all": f"{base}/hani.xml"}})
        cfg = config_store.load()
        cfg["sources"] = [
            config_store._clean_source({"id": "np", "type": "news", "outlets": ["yna", "donga", "hani"], "cats": ["sports"],
                                        "feeds": f"{base}/atom.xml | 블로그 | 내 블로그",
                                        "logos": "동아일보 | https://img.ex/donga.png\n없는 곳 | https://img.ex/x.png\n나쁨 | javascript:x"}, None),
            config_store._clean_source({"id": "rs", "type": "rss", "feeds": [f"{base}/atom.xml", f"{base}/broken.xml"]}, None),
            config_store._clean_source({"id": "fr", "type": "rss", "feeds": [f"{base}/fresh.xml"]}, None),
        ]
        config_store.save(cfg)
        c = TestClient(TestServer(server.create_app(require_auth=True)), cookie_jar=CookieJar(unsafe=True))
        await c.start_server()
        try:
            await c.post("/api/auth/login", json={"username": "boss", "password": "secret1"})
            libs = (await (await c.get("/api/news/np/libs")).json())["libs"]
            assert [x["id"] for x in libs][:3] == ["@latest", "g-general", "g-econ"] and "targets" not in libs[1]
            assert len(libs) == 4 and libs[3]["id"].startswith("c-") and libs[3]["title"] == "블로그"   # 없던 분류는 새로
            assert libs[2]["cats"] == [["@all", "전체"], ["donga", "동아일보"], ["donga:sports", "동아일보 · 스포츠"], ["hani", "한겨레"]]
            d = await (await c.get("/api/news/np/items?lib=@latest")).json()
            assert d["total"] == 10 and {x["origin"] for x in d["items"]} == {"연합뉴스", "동아일보", "한겨레", "내 블로그"}   # 언론사·직접 넣은 RSS를 섞어 최신순
            d = await (await c.get("/api/news/np/items?lib=g-econ")).json()
            assert d["total"] == 6 and {x["origin"] for x in d["items"]} == {"동아일보", "한겨레"}   # 분류의 [전체]
            d = await (await c.get("/api/news/np/items?lib=g-econ&cat=hani")).json()
            assert {x["origin"] for x in d["items"]} == {"한겨레"}
            d = await (await c.get("/api/news/np/items?lib=g-econ&cat=donga:sports&size=1")).json()
            assert d["total"] == 3 and len(d["items"]) == 1 and hits.get("dsports") == 1
            # 직접 넣는 RSS: 적은 분류의 라이브러리에서 (scope=rss로 따로 보는 것은 없어졌다)
            d = await (await c.get(f"/api/news/np/items?lib={libs[3]['id']}")).json()
            assert d["total"] == 1 and d["items"][0]["origin"] == "내 블로그"
            libs2 = (await (await c.get("/api/news/np/libs?scope=rss")).json())["libs"]
            assert [x["id"] for x in libs2] == [x["id"] for x in libs]
            # 로고: 그림 없는 기사에는 그 언론사·RSS의 로고 주소 (설정에서 넣은 그림이 먼저)
            d = await (await c.get("/api/news/np/items?lib=@latest")).json()
            by = {x["origin"]: x for x in d["items"]}
            assert by["연합뉴스"]["logo"].startswith("/api/news/np/logo/yna?v=") and by["동아일보"]["logo"].startswith("/api/news/np/logo/donga?v=")
            assert by["내 블로그"]["logo"].startswith("/api/news/np/logo/f-")
            r = await c.get(by["연합뉴스"]["logo"])
            body = await r.text()
            assert r.status == 200 and r.content_type == "image/svg+xml" and "data:image/png;base64," in body and "연합뉴스" in body
            await c.get(by["연합뉴스"]["logo"])
            assert hits["touch"] == 1                                          # 한 번 찾은 로고는 받아 둔다
            assert os.path.exists(data / "news_logos.json")
            r = await c.get(by["동아일보"]["logo"], allow_redirects=False)
            assert r.status == 302 and r.headers["Location"] == "https://img.ex/donga.png"
            r = await c.get(by["한겨레"]["logo"])
            assert r.status == 200 and "한겨레" in await r.text()               # 로고를 못 찾으면 이름만
            assert (await c.get("/api/news/np/logo/nope")).status == 404
            assert (await c.get("/api/news/np/logo/..%2Fx")).status == 404
            cfg_np = next(x for x in config_store.load()["sources"] if x["id"] == "np")
            assert [x["name"] for x in cfg_np["logos"]] == ["동아일보", "없는 곳"]
            # 기사 하나: 본문 전체 + 앞뒤
            items = (await (await c.get("/api/news/np/items?lib=g-general")).json())["items"]
            it = await (await c.get(f"/api/news/np/item?lib=g-general&id={items[1]['id']}")).json()
            assert it["item"]["summary"].startswith("첫 문단") and it["newer"]["id"] == items[0]["id"] and it["older"]["id"] == items[2]["id"]
            assert (await c.get("/api/news/np/item?lib=g-general&id=nope")).status == 404
            assert (await c.get("/api/news/np/items?lib=g-it")).status == 404
            # RSS 소스: 받기 실패한 피드는 오류로 알려 주고 나머지는 보인다
            d = await (await c.get("/api/news/rs/items?lib=@latest")).json()
            assert d["total"] == 1 and d["errors"] and "HTTP 500" in d["errors"][0]
            # 작성 시간대: 최근 N시간 안의 기사만
            for hours, want in (("", 3), ("1", 1), ("6", 2), ("24", 2), ("48", 3)):
                d = await (await c.get(f"/api/news/fr/items?lib=@latest&hours={hours}")).json()
                assert d["total"] == want, (hours, d["total"])
            assert (await c.get("/api/news/fr/items?lib=@latest&hours=x")).status == 400
            # 캐시: 다시 물어도 피드를 또 받지 않는다
            n = hits["yna"]
            await c.get("/api/news/np/items?lib=g-general")
            assert hits["yna"] == n
            outlets = await (await c.get("/api/admin/news/outlets")).json()
            assert any(o["id"] == "donga" and o["group"] == "econ" for o in outlets["outlets"]) and outlets["groups"][0] == ["general", "종합"]
            st = await (await c.get("/api/admin/status")).json()
            np_status = next(s for s in st["sources"] if s["id"] == "np")
            assert np_status["ok"] and "기사" in np_status["detail"]

            # 일반 사용자: 피드 주소는 안 보이고, 허락된 라이브러리만
            await c.post("/api/auth/logout")
            await c.post("/api/auth/login", json={"username": "kid", "password": "secret2"})
            assert (await c.get("/api/admin/news/outlets")).status == 403
            cfgv = await (await c.get("/api/config")).json()
            npv = next(s for s in cfgv["sources"] if s["id"] == "np")
            assert npv["feeds"] and "url" not in npv["feeds"][0]
            auth.update_user("kid", access={"sources": ["np"], "libraries": {"np": ["g-econ"]}})
            libs = (await (await c.get("/api/news/np/libs")).json())["libs"]
            assert [x["id"] for x in libs] == ["@latest", "g-econ"]
            d = await (await c.get("/api/news/np/items?lib=@latest")).json()
            assert {x["origin"] for x in d["items"]} == {"동아일보", "한겨레"}       # 최신도 허락된 분류만
            assert (await c.get("/api/news/np/items?lib=g-general")).status == 404
            assert (await c.get("/api/news/rs/libs")).status == 404
            cfgv = await (await c.get("/api/config")).json()
            assert [s["id"] for s in cfgv["sources"]] == ["np"] and cfgv["sources"][0]["feeds"] == []
        finally:
            await c.close()
            await upstream.close()

    asyncio.run(main())


def test_missing_or_future_date_uses_fetch_time():
    now = 1796950000                                    # 2026-12-11 09:46 KST
    body = """<rss version="2.0"><channel><title>t</title>
      <item><title>정상</title><guid>ok</guid><pubDate><![CDATA[ 11 Dec 2026 00:07:08 GMT ]]></pubDate></item>
      <item><title>미래</title><guid>future</guid><pubDate> 11 Dec 2026 13:58:00 GMT </pubDate></item>
      <item><title>날짜 없음</title><guid>none</guid></item>
      <item><title>엉터리</title><guid>bad</guid><pubDate>어제쯤</pubDate></item>
      <item><title>조금 미래</title><guid>soon</guid><pubDate>11 Dec 2026 00:51:00 GMT</pubDate></item>
    </channel></rss>""".encode()
    f = news.parse_feed(body, now)
    by = {it["title"]: it for it in f["items"]}
    assert by["정상"]["date"] == 1796947628 and not by["정상"]["guessed"]
    assert by["조금 미래"]["date"] == 1796950260 and not by["조금 미래"]["guessed"]   # 10분 안쪽은 시계 차이로 보고 그대로
    for t in ("미래", "날짜 없음", "엉터리"):
        assert by[t]["date"] == now and by[t]["guessed"]
    # 다시 받을 때: 짐작한 기사는 처음 정한 시각 그대로 (맨 위로 다시 올라오지 않게)
    seen = {it["id"]: it["date"] for it in f["items"] if it["guessed"]}
    f2 = news.parse_feed(body, now + 600, seen)
    assert {it["title"]: it["date"] for it in f2["items"]}["미래"] == now


def test_escaped_html_summary():
    body = "&lt;center&gt; &lt;img src=&quot;https://ex.com/p.jpg&quot;&gt; &lt;/center&gt;&lt;br&gt;본문 첫 줄 &amp;lt;인용&amp;gt;"
    feed = (f'<rss version="2.0"><channel><title>k</title><item><title>t</title><link>https://ex.com/1</link>'
            f'<description>{body}</description></item></channel></rss>').encode()
    it = news.parse_feed(feed)["items"][0]
    assert it["summary"] == "본문 첫 줄 <인용>"
    assert it["image"] == "https://ex.com/p.jpg"
    assert news.to_text("a &lt; b") == "a < b"


def test_logo_helpers():
    assert news.clean_logos("연합뉴스 | https://a.ex/y.png\n연합 뉴스 | https://b.ex/y.png\n이름|만\n | https://c.ex/z.png") == \
        [{"name": "연합뉴스", "url": "https://a.ex/y.png"}]
    page = ('<link rel="icon" href="/f16.png" sizes="16x16"><link rel="apple-touch-icon" href="//cdn.ex/t.png">'
            '<link rel="mask-icon" href="/m.svg"><meta property="og:image" content="/og.jpg">')
    assert news.icon_candidates(page, "https://n.ex/a/") == ["https://cdn.ex/t.png", "https://n.ex/f16.png", "https://n.ex/favicon.ico", "https://n.ex/og.jpg"]
    assert news.sniff_image(b"\x89PNG\r\n\x1a\n...") == "image/png" and news.sniff_image(b"<html>") == ""
    svg = news.logo_svg('A&B "뉴스"', "yna", "data:image/png;base64,AAAA")
    assert svg.startswith("<svg") and "A&amp;B &quot;뉴스&quot;" in svg and 'href="data:image/png;base64,AAAA"' in svg
    assert "<image" not in news.logo_svg("한겨레", "hani")
    src = {"type": "news", "outlets": ["yna"], "feeds": news.clean_feeds("https://blog.ex/rss | 블로그 | 내 블로그"),
           "logos": news.clean_logos("내블로그 | https://img.ex/me.png\nyna | https://img.ex/y.png")}
    fkey = "f-" + src["feeds"][0]["id"]
    assert news.custom_logo(src, fkey) == "https://img.ex/me.png" and news.custom_logo(src, "yna") == "https://img.ex/y.png"
    assert news.url_keys(src)["https://blog.ex/rss"] == fkey
    assert news.logo_sources(src, {"https://blog.ex/rss": "https://blog.ex/home"})[fkey]["site"] == "https://blog.ex/home"
