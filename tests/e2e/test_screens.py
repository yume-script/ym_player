"""화면 기본 흐름 - 로그인, 홈, 설정 탭, 라디오·팟캐스트 재생, Plex -> 텔레그램 고르기 창, 휴대폰 크기.

Plex·텔레그램은 서버가 없으니 브라우저에서 그 API 응답을 흉내 낸다 (page.route). 나머지는 실제 서버 그대로.
"""
import os
import re

import pytest

from .conftest import ADMIN, js_modules, new_context, player_state, set_sources, wait_playing


def test_login_page(browser, server):
    ctx = new_context(browser)
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(server + "/")
    assert "/login" in pg.url                                   # 로그인 안 했으면 로그인 화면으로
    pg.fill("input[name=username], #username", ADMIN[0])
    pg.fill("input[type=password]", ADMIN[1])
    pg.keyboard.press("Enter")
    pg.wait_for_url(lambda u: "/login" not in u, timeout=10000)
    pg.wait_for_selector(".page.home, .empty", timeout=10000)
    ctx.close()
    assert not errors, errors


def test_settings_tabs(page, server):
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    tabs = page.locator(".tabs:not(.src-tabs):not(.item-tabs) > .tab")
    names = tabs.all_inner_texts()
    assert len(names) >= 8, names
    for i in range(len(names)):                                 # 모든 탭이 오류 없이 그려지는지
        tabs.nth(i).click()
        page.wait_for_timeout(400)
    tabs.nth(0).click()                                         # 소스 탭으로 돌아가서
    page.wait_for_timeout(300)
    for t in page.locator(".src-tabs .tab").all():              # 소스 종류 하위 탭도
        t.click()
        page.wait_for_timeout(150)


def test_radio_and_podcast(page, server, upstream):
    set_sources(page, server, [
        {"type": "radio", "name": "E2E 라디오", "enabled": True,
         "stations": [{"name": "테스트 방송", "url": f"{upstream.base}/live.wav", "subtitle": "흐르는 소리"}]},
        {"type": "podcast", "name": "E2E 팟캐스트", "enabled": True, "feeds": [{"url": f"{upstream.base}/feed.xml"}]},
    ])
    page.goto(server + "/#/home")
    # (소스 줄은 따로따로 늦게 그려진다 - 첫 카드만 기다리면 팟캐스트 줄이 아직일 수 있음)
    page.wait_for_selector(".home-slot .card:has-text('테스트 방송')", timeout=15000)
    page.wait_for_selector(".home-slot .card:has-text('E2E 팟캐스트')", timeout=15000)

    # 라디오: 채널 카드를 누르면 라이브 재생
    page.click(".card:has-text('테스트 방송')")
    st = wait_playing(page)
    assert st["src"].startswith("/api/stream")

    # 팟캐스트: 프로그램 화면 -> 다음에 들을 회 재생, 소리만이어도 재생 속도 버튼
    js_modules(page)
    page.evaluate("window._pl.stop()")
    page.goto(server + "/#/home")
    page.click(".card:has(.card-title:text-is('E2E 팟캐스트'))")   # (에피소드 카드 부제에도 프로그램 이름이 있어서 제목으로)
    page.wait_for_selector(".detail-actions .btn-accent")
    assert "에피소드 2개" in page.inner_text(".detail-info")
    page.click(".detail-actions .btn-accent")
    st = wait_playing(page)
    assert "/api/podcast/" in st["src"] and "/audio/" in st["src"]
    assert not page.locator(".rate-btn").first.evaluate("e => e.classList.contains('hidden')")
    page.evaluate("window._pl.stop()")


PLEX_META = {"MediaContainer": {"Metadata": [{
    "ratingKey": "500", "type": "movie", "title": "듄", "year": 2021, "duration": 6000,
    # (원본 그대로 틀 수 있는 형식이라고 해 두고, 받는 내용은 소리 파일 - 브라우저가 내용을 보고 연다)
    "Media": [{"container": "webm", "videoCodec": "vp9", "audioCodec": "opus",
               "Part": [{"id": 1, "key": "/library/parts/1/file.webm", "container": "webm", "Stream": []}]}]}]}}


@pytest.fixture
def plex_tg(page, server, upstream):
    """Plex 소스 + 텔레그램 소스. Plex·텔레그램 API는 흉내, 영상 대신 소리 파일"""
    set_sources(page, server, [
        {"id": "px", "type": "plex", "name": "우리집 Plex", "url": "http://127.0.0.1:9", "token": "t", "enabled": True},
        {"id": "tg", "type": "telegram", "name": "텔레", "api_id": "1", "api_hash": "h", "enabled": True,
         "channels": [{"id": 777, "title": "영화 채널"}]}])
    wav = open(upstream.wav, "rb").read()

    def route(r):
        u = r.request.url
        if "/api/plex/px/library/metadata/500" in u:
            return r.fulfill(json=PLEX_META)
        if "/api/plex-tg/px/500" in u:
            return r.fulfill(json={"success": True, "found": True, "tg": "tg", "channel": 777, "msg": 10, "title": "듄.wav", "how": "제목이 같음"})
        if "/api/tg/tg/video/777/10" in u:
            return r.fulfill(json={"success": True, "item": {"channel": 777, "msg": 10, "title": "듄.wav", "duration": 6,
                                                             "position": 0, "play": {"mode": "direct"}, "subs": [], "parts": []}})
        if "/api/tg/tg/stream/777/10" in u or "/api/plex/px/library/parts/" in u:
            return r.fulfill(body=wav, content_type="audio/wav")
        if "/api/tg/tg/progress" in u or "/api/plex/px/:/" in u or "/api/tg/tg/probe" in u:
            return r.fulfill(json={"success": True})
        return r.continue_()
    page.route("**/api/**", route)
    page.goto(server + "/#/home")
    page.wait_for_timeout(1000)
    js_modules(page)
    return page


def _play_plex(page):
    # (void: 고르기 창이 떠 있는 동안 playItem이 끝나지 않으므로 기다리지 않는다)
    page.evaluate("void window._pl.playItem(window._reg.byId('px'), '500')")


def test_plex_pick_source(plex_tg):
    page = plex_tg
    page.evaluate("localStorage.removeItem('yp_plex_tg_choice')")
    # Plex를 고르면 Plex로
    _play_plex(page)
    page.wait_for_selector(".source-ask")
    assert "텔레그램에도 있습니다" in page.inner_text(".source-ask")
    page.click(".source-pick:has-text('Plex로 재생')")
    st = wait_playing(page)
    assert "/api/plex/px/library/parts/" in st["src"]
    page.evaluate("window._pl.stop()")
    # 텔레그램 + 다음부터 묻지 않기
    _play_plex(page)
    page.wait_for_selector(".source-ask")
    page.check(".source-ask input[type=checkbox]")
    page.click(".source-pick:has-text('텔레그램으로 재생')")
    st = wait_playing(page)
    assert st["src"] == "/api/tg/tg/stream/777/10" and st["engine"].startswith("텔레그램")
    page.evaluate("window._pl.stop()")
    # 기억한 대로 창 없이 텔레그램
    _play_plex(page)
    st = wait_playing(page)
    assert st["src"] == "/api/tg/tg/stream/777/10" and page.locator(".source-ask").count() == 0
    page.evaluate("window._pl.stop()")


def test_plex_pick_cancel(plex_tg):
    page = plex_tg
    page.evaluate("localStorage.setItem('yp_plex_tg_choice', JSON.stringify('ask'))")
    _play_plex(page)
    page.wait_for_selector(".source-ask")
    page.click(".modal .icon-btn[title='닫기']")                # 창을 닫으면 재생하지 않음
    page.wait_for_timeout(1500)
    assert player_state(page)["src"] == ""


def test_phone_layout(browser, server, page):
    ctx = new_context(browser, viewport={"width": 390, "height": 844}, storage_state=page.context.storage_state())
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(server + "/#/home")
    pg.wait_for_selector(".page.home, .empty", timeout=10000)
    width = pg.evaluate("document.documentElement.scrollWidth")
    assert width <= 390 + 2, f"가로로 넘침: {width}px"            # 휴대폰 화면에서 옆으로 밀리지 않게
    ctx.close()
    assert not errors, errors


def test_iptv_chat_panel(page, server, upstream):
    """IPTV 채팅 패널: 접두어로 시작하는 채널에서 오른쪽에 채팅 페이지, 닫기 -> [채팅 열기], 다른 채널에서는 숨김"""
    set_sources(page, server, [{"id": "tv", "type": "iptv", "name": "E2E TV", "enabled": True, "m3u": f"{upstream.base}/list.m3u",
                                "chat_url": f"{upstream.base}/chat.html", "chat_prefix": "[스포츠]"}])
    page.goto(server + "/#/live/tv")
    page.wait_for_selector("text=[스포츠] 축구 중계", timeout=15000)
    js_modules(page)
    play = """(name) => { const p = window._reg.byId('tv');
        return p.loadChannels().then((chs) => { const ch = chs.find((c) => c.name === name); window._pl.playChannel(p, ch, chs.map((c) => ({provider: p, channel: c}))); }); }"""
    page.evaluate(play, "[스포츠] 축구 중계")
    page.wait_for_selector(".chat-panel:not(.hidden)", timeout=10000)
    frame = page.frame_locator(".chat-frame")
    assert frame.locator("#hello").inner_text(timeout=10000) == "채팅 페이지"
    assert page.evaluate("document.querySelector('.player').classList.contains('chat-open')")
    page.click(".chat-panel button[title='채팅 닫기']")              # 닫기 -> [채팅 열기]
    assert page.locator(".chat-panel").evaluate("e => e.classList.contains('hidden')")
    page.click(".chat-open-btn")
    assert not page.locator(".chat-panel").evaluate("e => e.classList.contains('hidden')")
    page.click(".chat-panel button[title='채팅 새로고침']")
    assert frame.locator("#hello").inner_text(timeout=10000) == "채팅 페이지"
    page.evaluate(play, "뉴스 채널")                                   # 접두어가 아닌 채널: 패널도 버튼도 없음
    page.wait_for_timeout(800)
    assert page.locator(".chat-panel").evaluate("e => e.classList.contains('hidden')")
    assert page.locator(".chat-open-btn").evaluate("e => e.classList.contains('hidden')")
    page.evaluate("window._pl.stop()")


def test_live_next_schedule(page, server, upstream):
    """라이브 TV: 영상 아래에 지금 트는 채널의 다음 편성 (지금 방송 + 시간 순서), 편성 없는 채널은 안내"""
    set_sources(page, server, [{"id": "tvs", "type": "iptv", "name": "E2E 편성", "enabled": True, "m3u": f"{upstream.base}/list.m3u",
                                "epg": f"{upstream.base}/epg.xml"}])
    page.evaluate("localStorage.setItem('yp_live_view', JSON.stringify('tv'))")
    page.goto(server + "/#/live/tvs")
    page.wait_for_selector(".ltv-ch", timeout=15000)
    assert "채널을 틀면" in page.locator(".ltv-sched").inner_text()
    page.wait_for_selector(".ltv-epg:has-text('편성표 1/1')", timeout=15000)
    page.click(".ltv-ch:has-text('뉴스 채널')")
    page.wait_for_selector(".ltv-now-title", timeout=10000)
    now = page.locator(".ltv-now").inner_text()
    assert "지금 방송" in now and "아침 뉴스" in now and "뉴스" in now
    left = re.search(r"(\d+)분 남음", now)                                    # 편성표는 서버가 받은 시각 기준 (캐시로 몇 분 늦을 수 있음)
    assert left and 30 <= int(left.group(1)) <= 40, now
    nxt = [x.strip() for x in page.locator(".ltv-next-list li .ltv-next-title").all_inner_texts()]
    assert nxt == ["날씨와 생활", "다큐 세상", "저녁 뉴스", "주말 영화"]
    assert page.locator(".ltv-next-time").count() == 4
    box_v, box_s = page.locator(".ltv-stage").bounding_box(), page.locator(".ltv-sched").bounding_box()
    assert box_s["y"] >= box_v["y"] + box_v["height"] - 1                     # 영상 바로 아래
    if os.environ.get("YP_SHOT_SCHED"):                                       # 확인용 화면 (평소엔 안 찍음)
        page.screenshot(path=os.environ["YP_SHOT_SCHED"])
    page.click(".ltv-ch:has-text('[스포츠] 축구 중계')")
    page.wait_for_selector(".ltv-sched:has-text('편성 정보가 없습니다')", timeout=10000)
    page.evaluate("window._pl && window._pl.stop()")


def test_iptv_chat_found_from_notice(page, server, upstream):
    """채팅 주소가 바뀌는 곳: 공지 채널 -> 사이트 -> 채팅 주소를 서버가 찾아 띄운다 (브라우저가 채팅을 바로 엶)"""
    set_sources(page, server, [{"id": "tv2", "type": "iptv", "name": "E2E TV2", "enabled": True, "m3u": f"{upstream.base}/list.m3u",
                                "chat_notice": f"{upstream.base}/notice", "chat_host": "127.0.0.1", "chat_prefix": "[스포츠]"}])
    page.goto(server + "/#/live/tv2")
    page.wait_for_selector("text=[스포츠] 축구 중계", timeout=15000)
    js_modules(page)
    page.evaluate("""() => { const p = window._reg.byId('tv2');
        return p.loadChannels().then((chs) => window._pl.playChannel(p, chs[0], chs.map((c) => ({provider: p, channel: c})))); }""")
    page.wait_for_selector(".chat-panel:not(.hidden)", timeout=10000)
    frame = page.frame_locator(".chat-frame")
    assert frame.locator("#hello").inner_text(timeout=10000) == "채팅 페이지"
    assert page.evaluate("document.querySelector('.chat-frame').src").endswith("/chat.html?token=abc")
    page.click(".chat-panel button[title='채팅 새로고침']")              # 다시 찾기
    assert frame.locator("#hello").inner_text(timeout=10000) == "채팅 페이지"
    page.evaluate("window._pl.stop()")


def test_chat_bookmarklet(page, server, upstream):
    """서버가 사이트를 못 열 때: 설정의 북마크 [채팅 주소 보내기]를 사이트 페이지에서 누르면 채팅 주소가 YMPlayer에 저장되고 채널에 뜬다"""
    set_sources(page, server, [{"id": "tv3", "type": "iptv", "name": "E2E TV3", "enabled": True, "m3u": f"{upstream.base}/list.m3u",
                                "chat_host": "127.0.0.1", "chat_prefix": "[스포츠]"}])
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    page.click(".src-tabs .tab:has-text('IPTV')")
    page.click(".item-tabs .tab:has-text('E2E TV3')")                   # (IPTV는 [공통] [소스…] 탭 - 소스 탭에 그 소스 설정)
    href = page.locator("a.chat-bookmarklet").first.get_attribute("href")
    assert href.startswith("javascript:")
    code = __import__("urllib.parse").parse.unquote(href[len("javascript:"):])
    site = page.context.new_page()                                     # "내 브라우저로 연 사이트 페이지"
    site.goto(upstream.base + "/")
    site.evaluate("window.open = (u) => { window.__opened = u; }")
    site.evaluate(code)
    opened = site.evaluate("window.__opened")
    assert opened.startswith(server + "/#/chat-set?sid=tv3&url=") and "chat.html%3Ftoken%3Dabc" in opened
    site.close()
    page.goto(opened)
    page.wait_for_selector(".chat-set-ok", timeout=10000)
    page.goto(server + "/#/live/tv3")
    page.wait_for_selector("text=[스포츠] 축구 중계", timeout=15000)
    js_modules(page)
    page.evaluate("""() => { const p = window._reg.byId('tv3');
        return p.loadChannels().then((chs) => window._pl.playChannel(p, chs[0], chs.map((c) => ({provider: p, channel: c})))); }""")
    page.wait_for_selector(".chat-panel:not(.hidden)", timeout=10000)
    assert page.frame_locator(".chat-frame").locator("#hello").inner_text(timeout=10000) == "채팅 페이지"
    page.evaluate("window._pl.stop()")


def test_no_mirror_tab(page, server):
    """텔레그램 자동 올리기는 따로 설치하는 tgup으로 옮겨 가 설정에 [자동 올리기] 탭이 없다 (예전 주소 ?tab=mirror도 다른 탭으로)"""
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    assert page.locator(".tabs:not(.src-tabs) > .tab:has-text('자동 올리기')").count() == 0
    assert page.evaluate("fetch('/api/admin/plex-tg').then(r => r.status)") == 404


def test_brunch_and_recipe_reader(page, server):
    """브런치 연재·만개의레시피 소스: 홈 카드 -> 글 읽기 화면 (본문, 앞 회차, 원문 링크), 레시피 재료·순서"""
    set_sources(page, server, [{"type": "brunch", "name": "브런치 연재", "enabled": True},
                               {"type": "recipe", "name": "만개의레시피", "enabled": True}])
    page.goto(server + "/#/home")
    page.wait_for_selector(".card:has-text('고양이와 살기')", timeout=15000)
    page.click(".card:has-text('고양이와 살기')")
    page.wait_for_selector(".article-reader .article-title")
    assert page.inner_text(".article-title") == "3화 첫눈"
    body = page.inner_text(".article-body")
    assert "왔다" in body and "alert" not in body and "null" not in page.inner_text(".article-page")
    assert page.locator(".article-reader script").count() == 0
    assert page.locator(".article-nav-btn:has-text('이전')").count() == 1        # 2화로
    assert page.get_attribute(".article-reader .doc-tools a", "href").endswith("/@@a1B2/17")
    page.keyboard.press("Escape")
    page.wait_for_selector(".article-reader", state="detached")
    # 레시피
    page.wait_for_selector(".card:has-text('백종원 김치찌개')")
    page.click(".card:has-text('백종원 김치찌개')")
    page.wait_for_selector(".article-reader .recipe-step")
    assert page.locator(".recipe-ing li").all_inner_texts() == ["김치 1/4포기", "돼지고기 200g"]
    assert page.locator(".recipe-step").count() == 2 and "2인분" in page.inner_text(".article-meta")
    assert "null" not in page.inner_text(".article-page")
    page.click(".article-reader .reader-bar .icon-btn")
    page.wait_for_selector(".article-reader", state="detached")
    # 라이브러리: 분류 칩 대신 [분류] 고르기
    page.goto(server + "/#/library/" + page.evaluate("fetch('/api/config').then(r => r.json()).then(c => c.sources.find(s => s.type === 'recipe').id)") + "/recipes")
    page.wait_for_selector(".page.library .card")
    page.click(".lib-filters .lib-menu-btn >> nth=0")   # Plex처럼 왼쪽 [분류 ▾] 메뉴
    assert "밑반찬" in page.inner_text(".lib-filters .view-menu:not(.hidden)")
    page.keyboard.press("Escape")
    # 검색: 멈추거나 Enter를 누르면 사이트 검색(q=)으로 다시 받고, 주소에도 남는다. 검색 중에는 분류를 쓰지 않는다
    with page.expect_request(lambda r: "/api/recipe/" in r.url and "q=%EA%B9%80%EC%B9%98" in r.url):
        page.fill(".lib-search", "김치")
        page.press(".lib-search", "Enter")
    page.wait_for_selector(".page.library .card")
    assert "q=%EA%B9%80%EC%B9%98" in page.url or "q=김치" in page.url
    assert page.locator(".lib-filters .lib-menu-box").first.evaluate("e => e.classList.contains('disabled')")
    with page.expect_request(lambda r: "/api/recipe/" in r.url and "cat=" in r.url):
        page.fill(".lib-search", "")
        page.press(".lib-search", "Enter")
    assert not page.locator(".lib-filters .lib-menu-box").first.evaluate("e => e.classList.contains('disabled')")
    # 전체 검색 화면: 제목이 한 줄로, 결과 줄이 그 아래 (위 검색창의 .search 모양을 물려받아 세로로 찌그러지던 것)
    page.goto(server + "/#/search?q=" + "김치")
    page.wait_for_selector(".search-page .card")
    head = page.locator(".search-page .page-head h1").bounding_box()
    row = page.locator(".search-page .card").first.bounding_box()
    assert head["height"] < 60 and head["width"] > 100 and row["y"] > head["y"] + head["height"] - 1


def test_single_library_source_opens_from_nav(page, server):
    """메뉴가 하나뿐인 소스(레시피·브런치·IPTV 등)는 사이드바에서 소스 이름을 한 번 누르면 바로 그 화면"""
    set_sources(page, server, [{"type": "brunch", "name": "브런치 연재", "enabled": True},
                               {"type": "recipe", "name": "만개의레시피", "enabled": True}])
    page.goto(server + "/#/home")
    page.wait_for_selector(".nav-group.nav-single .nav-single-link:has-text('만개의레시피')")
    assert page.locator(".nav-group .nav-toggle").count() == 0          # 펼치는 머리줄 없음
    page.click(".nav-single-link:has-text('만개의레시피')")
    page.wait_for_selector(".page.library h1:has-text('만개의레시피')")
    assert "/recipes" in page.url
    assert page.locator(".nav-single-link.active:has-text('만개의레시피')").count() == 1
    page.click(".nav-single-link:has-text('브런치 연재')")
    page.wait_for_selector(".page.library h1:has-text('브런치 연재')")


def test_nav_head_icons_and_library_crumb(page, server, upstream):
    """사이드바에는 소스만 한 줄씩(소스 종류 아이콘), 그 소스의 라이브러리는 화면 위쪽 칩으로.
    라이브러리 제목은 "소스 › 라이브러리" (이름이 같으면 한 번만)"""
    set_sources(page, server, [{"type": "podcast", "name": "팟캐스트", "enabled": True, "feeds": [{"url": f"{upstream.base}/feed.xml"}]},
                               {"type": "recipe", "name": "만개의레시피", "enabled": True}])
    page.goto(server + "/#/home")
    page.wait_for_selector(".nav-single-link:has-text('팟캐스트') i.fa-podcast", state="attached")
    assert page.locator(".nav-link:visible:has-text('새 에피소드')").count() == 0     # 라이브러리는 사이드바에 안 보임
    page.wait_for_function("() => /#\\/library\\/[^/]+\\/.+/.test(document.querySelector(\".nav-single-link[data-src]\").getAttribute('href'))")
    page.click(".nav-single-link:has-text('팟캐스트')")
    page.wait_for_selector(".lib-chips .lib-chip.active")
    page.click(".lib-chip:has-text('새 에피소드')")
    page.wait_for_selector(".page.library h1 .crumb-title:has-text('새 에피소드')")
    assert page.inner_text(".page.library h1").replace("\n", " ").split() == ["팟캐스트", "›", "새", "에피소드"]
    assert page.locator(".nav-single-link:has-text('팟캐스트')").get_attribute("class").count("active") == 1   # 그 소스 줄이 켜짐
    page.click(".nav-single-link:has-text('만개의레시피')")
    page.wait_for_selector(".page.library h1 .crumb-title:has-text('만개의레시피')")
    assert page.locator(".page.library h1 .crumb-src").count() == 0           # 소스 이름과 같으면 한 번만
    assert page.locator(".lib-chips").count() == 0                               # 라이브러리가 하나면 칩 없음
    # 칩이 넘치면(좁은 화면) 양옆 < > - 누르면 넘어가고, 키보드 ←/→ 로 칩을 옮겨 다닌다
    page.click(".nav-single-link:has-text('팟캐스트')")
    page.wait_for_selector(".lib-chips .lib-chip.active")
    page.add_style_tag(content=".lib-chips-wrap { width: 170px; margin-left: 0; margin-right: 0; }")   # (칩이 넘치게)
    page.evaluate("document.querySelector('.lib-chips').scrollLeft = 0")
    page.wait_for_selector(".lib-chips-wrap.can-right .lib-chips-arrow.right", state="visible")
    assert page.locator(".lib-chips-arrow.left").is_hidden()
    page.click(".lib-chips-arrow.right")
    page.wait_for_function("() => document.querySelector('.lib-chips').scrollLeft > 0")
    page.wait_for_selector(".lib-chips-arrow.left", state="visible")
    page.wait_for_timeout(400)
    page.locator(".page.library").screenshot(path="/tmp/lib_chips.png")
    page.click(".lib-chips-arrow.left")
    page.wait_for_function("() => document.querySelector('.lib-chips').scrollLeft < 3")
    first = page.locator(".lib-chip").first
    first.focus()
    page.keyboard.press("ArrowRight")
    assert page.evaluate("document.activeElement === document.querySelectorAll('.lib-chip')[1]")
    page.keyboard.press("End")
    assert page.evaluate("document.activeElement === [...document.querySelectorAll('.lib-chip')].pop()")
    page.keyboard.press("ArrowLeft")
    n = page.locator(".lib-chip").count()
    assert page.evaluate(f"document.activeElement === document.querySelectorAll('.lib-chip')[{n - 2}]")


def test_home_sources_hide_and_lazy(page, server, upstream):
    """홈에 보일 소스 고르기: 끈 소스는 홈에 줄이 없고 요청도 안 함 (사이드바에는 그대로). 다시 켜면 돌아온다"""
    set_sources(page, server, [{"type": "brunch", "name": "브런치 연재", "enabled": True},
                               {"type": "recipe", "name": "만개의레시피", "enabled": True}])
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/brunch/" in r.url else None)
    page.goto(server + "/#/home")
    page.wait_for_selector(".card:has-text('고양이와 살기')")
    page.click(".home-foot button")
    page.locator(".home-src-row:has-text('브런치 연재') input").uncheck()
    page.click(".modal button:has-text('저장')")
    page.wait_for_selector(".home-foot button:has-text('1개 숨김')")
    asked.clear()
    page.reload()
    page.wait_for_selector(".card:has-text('백종원 김치찌개')")
    page.wait_for_timeout(500)
    assert page.locator(".home-slot .card:has-text('고양이와 살기')").count() == 0 and not asked   # 요청도 안 함
    assert page.locator(".nav-single-link:has-text('브런치 연재')").count() == 1                     # 사이드바에는 그대로
    page.click(".home-foot button")
    page.locator(".home-src-row:has-text('브런치 연재') input").check()
    page.click(".modal button:has-text('저장')")
    page.wait_for_selector(".home-slot .card:has-text('고양이와 살기')")


def test_service_worker_caches_app_files(page, server):
    """앱 설치(PWA): 서비스 워커가 등록되고, 다시 열면 화면 파일(/s/…)을 기기에 저장해 둔 것으로 꺼낸다"""
    page.goto(server + "/#/home")
    page.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.controller !== undefined")
    page.evaluate("navigator.serviceWorker.ready")
    page.reload()                                            # 이제 서비스 워커가 이 페이지를 맡는다
    page.wait_for_function("!!navigator.serviceWorker.controller")
    from_sw = []
    page.on("response", lambda r: from_sw.append(r.url) if "/s/" in r.url and r.from_service_worker else None)
    page.reload()
    page.wait_for_selector(".nav-link")
    assert any(u.endswith("/js/app.js") for u in from_sw), from_sw
    assert page.evaluate("caches.keys()")[0].startswith("ymp-")


def test_data_saver_switch(page, server):
    """데이터 절약 (이 브라우저): 자동/켜기/끄기 - 켜면 Plex 기본 화질 720p, 텔레그램 서버 변환 720p, 다음 회차 미리 받기 안 함"""
    page.goto(server + "/#/home")
    page.wait_for_selector(".nav-link")
    base = page.evaluate("[...document.scripts].map(s => s.src).find(s => s.includes('/js/app.js')).replace('app.js', '')")
    get = lambda: page.evaluate(f"import('{base}util.js').then(m => m.dataSaver())")
    page.evaluate("localStorage.setItem('yp_data_saver', JSON.stringify('on'))")
    assert get() is True
    page.evaluate("localStorage.setItem('yp_data_saver', JSON.stringify('off'))")
    assert get() is False
    page.evaluate(f"import('{base}theme.js').then(m => m.openThemeDialog())")
    page.wait_for_selector(".modal select option[value='on']", state="attached")
    assert "데이터 절약" in page.inner_text(".modal")


def test_split_movie_resume_and_part_list(page, server):
    """나눠 올린 영화: [재생]은 보다 만 조각부터, 상세 화면에 "(1/3) 재생"처럼 조각마다 줄, 고른 조각은 그대로, [처음부터]는 첫 조각"""
    set_sources(page, server, [{"id": "tg", "type": "telegram", "name": "텔레", "api_id": "1", "api_hash": "h", "enabled": True,
                                "channels": [{"id": 777, "title": "영화 > 최신"}]}])
    parts = [{"msg": 10, "part": 1, "title": "쥬라기 (1/3)", "duration": 2700, "position": 0, "watched": True, "size": 1, "mime": "video/mp4"},
             {"msg": 11, "part": 2, "title": "쥬라기 (2/3)", "duration": 2700, "position": 600, "watched": False, "size": 1, "mime": "video/mp4"},
             {"msg": 12, "part": 3, "title": "쥬라기 (3/3)", "duration": 2700, "position": 0, "watched": False, "size": 1, "mime": "video/mp4"}]

    def route(r):
        u = r.request.url
        for p in parts:
            if f"/api/tg/tg/video/777/{p['msg']}" in u:
                return r.fulfill(json={"success": True, "item": {"channel": 777, "msg": p["msg"], "title": "쥬라기 월드", "duration": 2700,
                                                                 "position": p["position"], "watched": p["watched"], "file_name": f"j_{p['msg']}.mp4",
                                                                 "play": {"mode": "direct"}, "subs": [], "parts": parts, "caption": ""}})
        if "/api/tg/tg/meta/" in u:
            return r.fulfill(json={"success": True, "meta": None})
        return r.continue_()
    page.route("**/api/tg/**", route)
    page.goto(server + "/#/home")
    page.wait_for_timeout(800)
    js_modules(page)
    tg = "window._reg.byId('tg')"
    assert page.evaluate(f"{tg}.confirmPlay('777:10', {{}})") == "777:11"            # 목록 카드: 보다 만 2번째부터
    assert page.evaluate(f"{tg}.confirmPlay('777:10:p', {{}})") == "777:10"          # 조각 목록에서 고른 1번째는 그대로
    assert page.evaluate(f"{tg}.confirmPlay('777:11', {{fromStart: true}})") == "777:10"   # [처음부터]는 첫 조각
    d = page.evaluate(f"{tg}.getDetail('777:10').then(d => ({{id: d.id, off: d.viewOffset, kids: d.children.map(c => [c.id, c.raw.index, c.raw.title]), meta: d.metaLine, facts: d.extraFacts}}))")
    assert d["id"] == "777:11" and d["off"] == 600000
    assert any("(전체)" in x for x in d["meta"]) and not any(f[0] == "파일" for f in d["facts"])   # 상영 시간은 조각을 더한 값, 파일 이름은 아래 목록에만
    assert "쥬라기 (1/3)" in d["kids"][0][2]
    assert [k[1] for k in d["kids"]] == ["(1/3)", "(2/3)", "(3/3)"] and d["kids"][0][0] == "777:10:p"
    assert "다 봄" in d["kids"][0][2] and "이어 볼 곳" in d["kids"][1][2]
    # 화면: 상세에 조각 줄 3개
    page.goto(server + "/#/item/tg/777%3A10")
    page.wait_for_selector(".track-row")
    assert page.locator(".track-row").count() == 3 and "(2/3)" in page.inner_text(".track-list")


def test_telegram_list_title_and_lines(page, server):
    """텔레그램 목록: 영화 제목은 찾아 둔 작품 제목, 둘째 줄에 채널 위치 없음, 셋째 줄(격자)은 파일 이름 대신 등록일"""
    set_sources(page, server, [{"id": "tg", "type": "telegram", "name": "텔레", "api_id": "1", "api_hash": "h", "enabled": True,
                                "channels": [{"id": 777, "title": "영화 > 최신"}]}])
    items = [{"channel": 777, "msg": 10, "kind": "video", "title": "The Naked Gun (2025)", "meta_title": "총알 탄 사나이",
              "file_name": "(1/2) The Naked Gun (2025).mp4", "date": "2026-11-19T01:00:00+00:00", "duration": 5160, "size": 1,
              "parts_count": 2, "position": 0, "watched": False, "caption": "", "poster": 0},
             {"channel": 777, "msg": 9, "kind": "video", "title": "얼굴 FHD", "file_name": "face.mp4",
              "date": "2026-11-18T01:00:00+00:00", "duration": 6180, "size": 1, "position": 0, "watched": False, "caption": "", "poster": 0}]

    def route(r):
        u = r.request.url
        if "/api/tg/tg/videos" in u:
            return r.fulfill(json={"success": True, "items": items, "total": len(items)})
        return r.continue_()
    page.route("**/api/tg/**", route)
    page.goto(server + "/#/library/tg/777")
    page.wait_for_selector(".card-title")
    titles = page.locator(".card-title").all_inner_texts()
    assert titles[:2] == ["총알 탄 사나이", "얼굴 FHD"]
    subs = page.locator(".card-sub").all_inner_texts()
    assert subs[0] == "1시간 26분 · 2개 파일" and "영화 > 최신" not in " ".join(subs)
    assert page.locator(".card-file").first.inner_text() == "2026-11-19 등록"
    # Plex처럼 왼쪽 정렬 메뉴: "추가된 날짜별로" - 같은 항목을 다시 누르면 방향이 바뀌고, 오른쪽 검색은 채널 안에서 (q=)
    assert "추가된 날짜별로" in page.inner_text(".lib-filters")
    sort_btn = page.locator(".lib-filters .lib-menu-btn", has_text="추가된 날짜")
    with page.expect_request(lambda r: "/api/tg/tg/videos" in r.url and "sort=oldest" in r.url):
        sort_btn.click()
        page.locator(".lib-filters .view-menu:not(.hidden) .view-item", has_text="추가된 날짜").click()
    with page.expect_request(lambda r: "/api/tg/tg/videos" in r.url and "sort=title" in r.url):
        page.locator(".lib-filters .lib-menu-btn", has_text="추가된 날짜").click()
        page.locator(".lib-filters .view-menu:not(.hidden) .view-item", has_text="제목").click()
    with page.expect_request(lambda r: "/api/tg/tg/videos" in r.url and "channel=777" in r.url and "q=%EC%96%BC%EA%B5%B4" in r.url):
        page.fill(".lib-search", "얼굴")
        page.press(".lib-search", "Enter")


def test_telegram_music_album(page, server):
    """음악 채널: 앨범 카드(정사각형, 아티스트·곡 수) -> 앨범 상세(트랙 순 목록, 작곡·작사) -> 곡 재생은 오디오 화면, 다음 곡 이어서"""
    set_sources(page, server, [{"id": "tg", "type": "telegram", "name": "텔레", "api_id": "1", "api_hash": "h", "enabled": True,
                                "channels": [{"id": 777, "title": "음악", "kind": "music"}]}])
    cap = "🎵 {t}\n아티스트: 아이유\n앨범: Palette (2017)\n트랙: {n}/10\n작곡: 김제휘\n작사: 아이유\n앨범ID: abc"

    def track(msg, t, n):
        return {"channel": 777, "msg": msg, "kind": "audio", "title": t, "caption": cap.format(t=t, n=n), "file_name": f"{n:02d} {t}.flac",
                "date": "2026-11-19T01:00:00+00:00", "duration": 215, "size": 1, "position": 0, "watched": False, "poster": 0,
                "has_thumb": 1, "season": 1, "ep": n, "special": False}
    album = {**track(3, "셋째", 3), "series": {"key": "m:abc", "title": "Palette", "count": 3, "unwatched": 3,
                                                "album": {"artist": "아이유", "year": "2017", "genre": ""}}}
    eps = [track(2, "첫째", 1), track(1, "둘째", 2), track(3, "셋째", 3)]

    def route(r):
        u = r.request.url
        if "/api/tg/tg/videos" in u:
            return r.fulfill(json={"success": True, "items": [album], "total": 1})
        if "/api/tg/tg/series/777" in u:
            return r.fulfill(json={"success": True, "key": "m:abc", "title": "Palette", "channel": 777, "episodes": eps})
        if "/api/tg/tg/video/777/2" in u:
            return r.fulfill(json={"success": True, "item": {**eps[0], "series": {"key": "m:abc", "title": "Palette",
                                                                                     "next": {"msg": 1, "title": "둘째"}}}})
        if "/api/tg/tg/thumb/" in u:
            return r.fulfill(status=404, body="")
        return r.continue_()
    page.route("**/api/tg/**", route)
    page.goto(server + "/#/library/tg/777")
    page.wait_for_selector(".card-title")
    assert page.locator(".card-title").first.inner_text() == "Palette"
    assert page.locator(".card-sub").first.inner_text() == "아이유 · 3곡 · 2017"
    page.goto(server + "/#/item/tg/" + "series%3A777%3Am%3Aabc")
    page.wait_for_selector(".track-row")
    rows = page.locator(".track-row").all_inner_texts()
    assert len(rows) == 3 and "첫째" in rows[0] and "셋째" in rows[2] and "3:35" in rows[0]
    facts = page.inner_text(".detail-facts")
    assert "김제휘" in facts and "아이유" in facts
    js_modules(page)
    pb = page.evaluate("window._reg.byId('tg').getPlayback('777:2').then(p => "
                       "({audio: p.audioOnly, url: p.url, title: p.title, sub: p.subtitle, q: p.queue.map(x => x.id), i: p.queueIndex}))")
    assert pb == {"audio": True, "url": "/api/tg/tg/stream/777/2", "title": "첫째", "sub": "아이유 · Palette",
                  "q": ["777:2", "777:1", "777:3"], "i": 0}   # 다음 곡은 앨범 곡 목록에서 (트랙 순)


def test_music_queue_and_artist_view(page, server):
    """음악: 곡 목록의 다음 곡 고르기(반복 안 함·전체·한 곡, 섞어 듣기), 앨범 곡의 재생 목록, 아티스트 보기·상세"""
    set_sources(page, server, [{"id": "tg", "type": "telegram", "name": "텔레", "api_id": "1", "api_hash": "h", "enabled": True,
                                "channels": [{"id": 777, "title": "음악", "kind": "music"}]}])
    cap = "🎵 {t}\n아티스트: 아이유\n앨범: Palette (2017)\n트랙: {n}/3\n앨범ID: abc"

    def track(msg, t, n):
        return {"channel": 777, "msg": msg, "kind": "audio", "title": t, "caption": cap.format(t=t, n=n), "file_name": f"{n}.flac",
                "date": "2026-11-19T01:00:00+00:00", "duration": 200, "size": 1, "position": 0, "watched": False, "poster": 0,
                "has_thumb": 0, "season": 1, "ep": n, "special": False}
    eps = [track(1, "첫째", 1), track(2, "둘째", 2), track(3, "셋째", 3)]
    album = {**eps[2], "series": {"key": "m:abc", "title": "Palette", "count": 3, "unwatched": 3, "album": {"artist": "아이유", "year": "2017"}}}

    def route(r):
        u = r.request.url
        if "/api/tg/tg/artists/777?name=" in u:
            return r.fulfill(json={"success": True, "name": "아이유", "albums": [album], "tracks": eps})
        if "/api/tg/tg/artists/777" in u:
            return r.fulfill(json={"success": True, "items": [{"name": "아이유", "albums": 1, "tracks": 3, "cover": 0, "latest": ""}]})
        if "/api/tg/tg/series/777" in u:
            return r.fulfill(json={"success": True, "key": "m:abc", "title": "Palette", "channel": 777, "episodes": eps})
        if "/api/tg/tg/video/777/2" in u:
            return r.fulfill(json={"success": True, "item": {**eps[1], "series": {"key": "m:abc", "title": "Palette", "next": None}}})
        return r.continue_()
    page.route("**/api/tg/**", route)
    page.goto(server + "/#/home")
    page.wait_for_timeout(800)
    js_modules(page)
    # 앨범 곡 재생: 곡 목록은 앨범 (가운데 곡이 지금)
    pb = page.evaluate("window._reg.byId('tg').getPlayback('777:2').then(p => ({q: p.queue.map(x => x.id), i: p.queueIndex, next: p.getNext}))")
    assert pb == {"q": ["777:1", "777:2", "777:3"], "i": 1, "next": None}
    pick = page.evaluate("""Promise.resolve(window._pl).then((player) => {
        const q = ['a', 'b', 'c'].map(id => ({pid: 'tg', id, title: id}));
        const at = (i) => ({queue: q, queueIndex: i});
        const r = {};
        player.music = {shuffle: false, repeat: 'off', played: [], sig: ''};
        r.off = [player.musicPick(at(0), 1, true), player.musicPick(at(2), 1, true), player.musicPick(at(0), -1, false)];
        player.music.repeat = 'all'; r.all = player.musicPick(at(2), 1, true);
        player.music.repeat = 'one'; r.one = [player.musicPick(at(1), 1, true), player.musicPick(at(1), 1, false)];
        player.music = {shuffle: true, repeat: 'off', played: [], sig: ''};
        const seen = [0]; let cur = 0;
        for (let k = 0; k < 2; k++) { cur = player.musicPick(at(cur), 1, true); seen.push(cur); }
        r.shuffleAll = seen.slice().sort().join(',');
        r.shuffleEnd = player.musicPick(at(cur), 1, true);
        player.music.repeat = 'all'; r.shuffleRepeat = player.musicPick(at(cur), 1, true) !== cur;
        return r;
    })""")
    assert pick["off"] == [1, -1, 2] and pick["all"] == 0 and pick["one"] == [1, 2]
    assert pick["shuffleAll"] == "0,1,2" and pick["shuffleEnd"] == -1 and pick["shuffleRepeat"] is True
    # 곡을 틀면 재생기에 이전·다음 곡·섞어 듣기·반복 단추
    page.evaluate("window._pl.playItem(window._reg.byId('tg'), '777:2')")
    page.wait_for_selector(".player.is-music")
    assert page.locator(".player .music-only:visible").count() == 4
    page.evaluate("window._pl.stop()")
    # 아티스트 보기
    items = page.evaluate("window._reg.byId('tg').getLibraryItems('777', {kind: 'artist'}).then(r => r.items.map(i => [i.id, i.title, i.subtitle]))")
    assert items == [["artist:777:아이유", "아이유", "앨범 1 · 3곡"]]
    page.goto(server + "/#/item/tg/" + "artist%3A777%3A%EC%95%84%EC%9D%B4%EC%9C%A0")
    page.wait_for_selector(".detail h1")
    assert page.inner_text(".detail h1") == "아이유"
    assert page.locator("button:has-text('전체 재생')").count() == 1 and page.locator("button:has-text('섞어 듣기')").count() == 1
    assert "Palette" in page.inner_text(".page.detail")


def test_tv_remote_arrow_navigation(page, server, upstream):
    """TV 리모컨: 방향키로 카드 사이를 옮기고(초점이 크게 보이는 tv-mode), 확인(Enter)으로 열고, 뒤로 키로 돌아온다"""
    set_sources(page, server, [{"type": "recipe", "name": "만개의레시피", "enabled": True}])
    page.goto(server + "/#/home")
    page.wait_for_selector(".card:has-text('백종원 김치찌개')")
    focused = lambda: page.evaluate("() => document.activeElement.className + '|' + document.activeElement.textContent.trim().slice(0, 40)")
    for _ in range(6):                               # 본문의 첫 카드까지 내려가기 (배너 단추가 있으면 그다음)
        page.keyboard.press("ArrowDown")
        if focused().startswith("card"):
            break
    assert focused().startswith("card") and page.evaluate("document.body.classList.contains('tv-mode')")
    for _ in range(6):                               # 카드가 둘 이상인 줄로
        if page.evaluate("() => (document.activeElement.closest('.row-track') || {children: []}).children.length > 1"):
            break
        page.keyboard.press("ArrowDown")
    first = focused()
    page.keyboard.press("ArrowRight")
    assert focused().startswith("card") and focused() != first    # 같은 줄의 다음 카드
    page.keyboard.press("ArrowLeft")
    assert focused() == first
    page.keyboard.press("ArrowLeft")
    assert "nav-link" in focused() and "홈" in focused()           # 본문 왼쪽 끝에서 왼쪽 -> 사이드바의 지금 메뉴
    page.keyboard.press("ArrowRight")
    assert focused() == first                                      # 사이드바에서 오른쪽 -> 들어가기 전에 보던 카드
    page.keyboard.press("Escape")                                  # (아무 일 없음)
    while not focused().startswith("card"):
        page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")                                   # 레시피 카드: 글 보기 창이 열림
    page.wait_for_selector(".reader.article-reader")
    page.keyboard.press("Backspace")                               # 리모컨 뒤로 키 -> 창 닫기
    page.wait_for_selector(".reader.article-reader", state="detached")
    page.click(".nav-single-link:has-text('만개의레시피')")         # 다른 화면으로 갔다가
    page.wait_for_function("() => location.hash.startsWith('#/library/')")
    page.keyboard.press("Backspace")                               # 뒤로 키 -> 앞 화면으로
    page.wait_for_function("() => location.hash.startsWith('#/home')")


def test_home_hide_continue_and_recent_rows(page, server, upstream):
    """[홈에 보일 소스]에서 소스뿐 아니라 '이어보기'·'새로 올라온 것' 줄도 끄고 켠다 (끄면 그 줄도, 그 줄로 고르던 맨 위 배너도 없음)"""
    set_sources(page, server, [{"id": "tg", "type": "telegram", "name": "Telegram", "enabled": True, "api_id": "1",
                                "channels": [{"id": 1, "title": "예능"}]}])
    v = lambda i, t: {"id": i, "channel": 1, "msg": i, "title": t, "caption": t, "file_name": f"{t}.mp4", "duration": 60,
                      "date": "2026-11-26T10:00:00", "kind": "video", "has_thumb": True, "position": 10 if i == 1 else 0}
    page.route("**/api/tg/tg/home", lambda r: r.fulfill(json={"continue": [v(1, "보던 것")], "recent": [v(2, "새 것")], "channels": []}))
    page.goto(server + "/#/home")
    page.wait_for_selector(".row-head h3:has-text('새로 올라온 것')")
    assert page.locator(".row-head h3:has-text('이어보기')").count() == 1 and page.locator(".hero").count() == 1
    page.click(".home-foot button")
    page.locator(".home-src-row:has-text('이어보기') input").uncheck()
    page.locator(".home-src-row:has-text('새로 올라온 것') input").uncheck()
    page.click(".modal button:has-text('저장')")
    page.wait_for_selector(".home-foot button:has-text('2개 숨김')")
    page.reload()
    page.wait_for_selector(".home-foot button:has-text('2개 숨김')")
    page.wait_for_timeout(800)
    assert page.locator(".row-head h3:has-text('이어보기')").count() == 0
    assert page.locator(".row-head h3:has-text('새로 올라온 것')").count() == 0
    assert page.locator(".hero").count() == 0
    page.click(".home-foot button")                                   # 다시 켜면 돌아온다
    page.locator(".home-src-row:has-text('이어보기') input").check()
    page.click(".modal button:has-text('저장')")
    page.wait_for_selector(".row-head h3:has-text('이어보기')")


def test_telegram_channel_chat_id(page, server):
    """설정 > 소스 > 텔레그램: 채널 목록에 chat_id(-100…)도 보이고, 누르면 복사"""
    set_sources(page, server, [{"id": "tg", "type": "telegram", "name": "텔레", "api_id": "1", "api_hash": "h", "enabled": True,
                                "channels": [{"id": 1234567890, "title": "영화 채널"}]}])

    def route(r):
        u = r.request.url
        if u.endswith("/api/tg/tg/status"):
            return r.fulfill(json={"authorized": True, "name": "나"})
        if u.endswith("/api/tg/tg/channels"):
            return r.fulfill(json={"channels": [{"id": 1234567890, "title": "영화 채널", "kind": "channel"},
                                                {"id": 2222222222, "title": "잡담방", "kind": "group"}]})
        return r.continue_()
    page.route("**/api/tg/**", route)
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    page.click(".src-tabs .tab:has-text('텔레그램')")
    page.wait_for_selector(".lib-picker .tg-chat-id", timeout=10000)
    assert page.locator(".lib-picker .tg-chat-id").all_inner_texts() == ["-1001234567890", "-1002222222222"]
    page.locator(".lib-picker .tg-chat-id").first.click()
    assert page.evaluate("navigator.clipboard.readText()") == "-1001234567890"
    assert not page.locator(".lib-picker input[type=checkbox]").nth(1).is_checked()   # 복사를 눌러도 체크는 안 바뀜
    kind = page.locator(".lib-picker select").first
    assert "영상+mp4 주소" in kind.inner_text()
    kind.select_option("videolink")                                                    # 채널 종류 "영상+mp4 주소"
    page.click("button:has-text('저장') >> nth=0")
    page.wait_for_timeout(800)
    cfg = page.evaluate("fetch('/api/config').then(r => r.json())")
    assert [c.get("kind") for c in cfg["sources"][0]["channels"]] == ["videolink"]


def test_home_recent_split_by_source_kind(page, server, upstream):
    """'새로 올라온 것'(합친 줄)은 그대로, 그 아래 'Plex 최근 추가'·'텔레그램 새 영상' 줄도 따로 - 각각 끌 수 있음"""
    set_sources(page, server, [
        {"id": "px", "type": "plex", "name": "우리집 Plex", "url": "http://127.0.0.1:9", "token": "t", "enabled": True},
        {"id": "tg", "type": "telegram", "name": "Telegram", "enabled": True, "api_id": "1", "channels": [{"id": 1, "title": "예능"}]}])
    tg = {"id": 2, "channel": 1, "msg": 2, "title": "텔레 새 것", "caption": "", "file_name": "a.mp4", "duration": 60,
          "date": "2026-11-26T10:00:00", "kind": "video", "has_thumb": False, "position": 0}
    page.route("**/api/tg/tg/home", lambda r: r.fulfill(json={"continue": [], "recent": [tg], "channels": []}))

    def plex(r):
        u = r.request.url
        if "/hubs" in u:
            return r.fulfill(json={"MediaContainer": {"Hub": [
                {"hubIdentifier": "movie.recentlyadded", "title": "최근 추가된 영화", "type": "movie",
                 "Metadata": [{"ratingKey": "500", "key": "/library/metadata/500", "title": "플렉스 영화", "type": "movie", "addedAt": 1764200000}]},
                {"hubIdentifier": "home.music.recent.played", "title": "최근 재생한 음악", "type": "album",   # 새로 들어온 것이 아님
                 "Metadata": [{"ratingKey": "700", "key": "/library/metadata/700", "title": "들었던 앨범", "type": "album", "addedAt": 1764300000}]}]}})
        if "/library/sections/1/recentlyAdded" in u:                                             # 영화 라이브러리의 최근 추가
            return r.fulfill(json={"MediaContainer": {"Metadata": [{"ratingKey": "501", "key": "/library/metadata/501", "title": "라이브러리 영화",
                                                                    "type": "movie", "addedAt": 1764400000, "librarySectionID": 1}]}})
        if "/library/sections/3/all" in u:                                                       # 음악 라이브러리의 최근 추가 앨범
            return r.fulfill(json={"MediaContainer": {"Metadata": [{"ratingKey": "800", "key": "/library/metadata/800", "title": "새 앨범",
                                                                    "type": "album", "addedAt": 1764250000, "librarySectionID": 3}]}})
        if "/library/sections" in u:
            return r.fulfill(json={"MediaContainer": {"Directory": [{"key": "1", "title": "영화", "type": "movie"},
                                                                    {"key": "3", "title": "음악", "type": "artist"}]}})
        return r.fulfill(json={"MediaContainer": {}})
    page.route("**/api/plex/px/**", plex)
    page.goto(server + "/#/home")
    page.evaluate("fetch('/api/me/prefs', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({home_hidden: []})})")
    page.reload()                                                     # (앞 시험이 숨겨 둔 줄을 되돌리고)
    row = lambda t: page.locator(f".home-slot:has(.row-head h3:text-is('{t}'))")
    for t in ("새로 올라온 것", "Plex 최근 추가", "텔레그램 새 영상"):
        page.wait_for_selector(f".row-head h3:text-is('{t}')", timeout=20000)
    merged = row("새로 올라온 것").inner_text()
    assert "플렉스 영화" in merged and "텔레 새 것" in merged                     # 합친 줄은 그대로
    assert "플렉스 영화" in row("Plex 최근 추가").inner_text() and "텔레 새 것" not in row("Plex 최근 추가").inner_text()
    assert "텔레 새 것" in row("텔레그램 새 영상").inner_text() and "플렉스 영화" not in row("텔레그램 새 영상").inner_text()
    page.wait_for_function("() => document.body.innerText.includes('새 앨범')", timeout=10000)
    assert "새 앨범" in row("Plex 최근 추가").inner_text() and "새 앨범" not in row("새로 올라온 것").inner_text()   # 음악 최근 추가는 Plex 줄에만
    assert "들었던 앨범" not in row("Plex 최근 추가").inner_text() and "들었던 앨범" not in row("새로 올라온 것").inner_text()
    page.click(".home-foot button")
    page.locator(".home-src-row:has-text('텔레그램 새 영상 (텔레그램') input").uncheck()
    page.click(".modal button:has-text('저장')")
    page.wait_for_selector(".home-foot button:has-text('1개 숨김')")
    page.wait_for_selector(".row-head h3:text-is('Plex 최근 추가')")
    page.wait_for_timeout(500)
    assert page.locator(".row-head h3:text-is('텔레그램 새 영상')").count() == 0
    assert page.locator(".row-head h3:text-is('새로 올라온 것')").count() == 1

    # 최근 추가에 쓸 라이브러리 고르기: Plex는 '영화'만 -> 그 라이브러리의 최근 추가로 (음악 앨범은 빠짐), 텔레그램은 다 켜 두면 그대로
    page.click(".home-foot button")
    box = page.locator(".home-lib-box:has(.home-lib-name:text-is('우리집 Plex'))")
    box.locator(".home-lib-row:has-text('음악') .lib-merge").wait_for(timeout=10000)
    assert box.locator(".home-lib-row:has-text('영화') .lib-merge").is_checked()
    assert not box.locator(".home-lib-row:has-text('영화') .lib-own").is_checked()
    box.locator(".home-lib-row:has-text('음악') .lib-merge").uncheck()
    box.locator(".home-lib-row:has-text('영화') .lib-own").check()                 # 영화는 따로 한 줄로도
    page.locator(".home-lib-box:has(.home-lib-name:text-is('Telegram')) .home-lib-row:has-text('예능')").wait_for(timeout=10000)
    page.click(".modal button:has-text('저장')")
    page.wait_for_function("() => document.body.innerText.includes('라이브러리 영화')", timeout=15000)
    assert "라이브러리 영화" in row("Plex 최근 추가").inner_text() and "새 앨범" not in row("Plex 최근 추가").inner_text()
    assert "라이브러리 영화" in row("새로 올라온 것").inner_text() and "텔레 새 것" in row("새로 올라온 것").inner_text()
    saved = page.evaluate("fetch('/api/me/prefs').then(r => r.json())")
    assert saved["prefs"]["home_recent_libs"] == {"px": ["1"]} and saved["prefs"]["home_recent_rows"] == {"px": ["1"]}, saved
    own = page.locator(".home-lib-rows .home-slot:has(.row-head h3:has-text('영화 최근 추가'))")
    own.wait_for(timeout=10000)
    assert "라이브러리 영화" in own.inner_text() and "우리집 Plex" in own.inner_text()
    assert "라이브러리 영화" in row("Plex 최근 추가").inner_text()                   # 합친 줄에도 그대로

    # 따로 한 줄 순서: 창에는 따로 한 줄로 고른 것이 저장된 순서대로 먼저. 음악도 따로 켜고 위로 올리면 홈에서도 음악 줄이 먼저
    page.click(".home-foot button")
    box.locator(".home-lib-row:has-text('음악') .lib-own").wait_for(timeout=10000)
    assert "영화" in box.locator(".home-lib-row").first.inner_text()
    assert box.locator(".home-lib-row").first.locator(".lib-up").count() == 1
    music = box.locator(".home-lib-row:has-text('음악')")
    music_id = music.get_attribute("data-lib")
    music.locator(".lib-own").check()
    for _ in range(box.locator(".home-lib-row").count()):
        if "음악" in box.locator(".home-lib-row").first.inner_text():
            break
        box.locator(".home-lib-row:has-text('음악') .lib-up").click()
    assert "음악" in box.locator(".home-lib-row").first.inner_text()
    page.click(".modal button:has-text('저장')")
    page.wait_for_function("() => [...document.querySelectorAll('.home-lib-rows .row-head h3')].map(e => e.textContent).join('|').match(/음악 최근 추가.*영화 최근 추가/)", timeout=15000)
    saved = page.evaluate("fetch('/api/me/prefs').then(r => r.json())")
    assert saved["prefs"]["home_recent_rows"] == {"px": [music_id, "1"]}, saved
    page.click(".home-foot button")                                                # 아래로 내리면 다시 영화가 먼저
    box.locator(".home-lib-row:has-text('음악') .lib-down").click()
    page.click(".modal button:has-text('저장')")
    page.wait_for_function("() => [...document.querySelectorAll('.home-lib-rows .row-head h3')].map(e => e.textContent).join('|').match(/영화 최근 추가.*음악 최근 추가/)", timeout=15000)
    saved = page.evaluate("fetch('/api/me/prefs').then(r => r.json())")
    assert saved["prefs"]["home_recent_rows"] == {"px": ["1", music_id]}, saved
    page.evaluate("fetch('/api/me/prefs', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({home_hidden: [], home_recent_libs: {}, home_recent_rows: {}})})")


def test_plex_direct_fails_then_plex_transcode(page, server, upstream):
    """정보는 H.264/AAC MP4인데 브라우저가 못 여는 원본 -> 보던 자리에서 Plex 변환(HLS)으로 자동으로 (샤이니 방식)"""
    set_sources(page, server, [{"id": "px", "type": "plex", "name": "우리집 Plex", "url": "http://127.0.0.1:9", "token": "t", "enabled": True}])
    meta = {"MediaContainer": {"Metadata": [{"ratingKey": "600", "type": "movie", "title": "깨진 원본", "duration": 6000,
                                             "Media": [{"container": "mp4", "videoCodec": "h264", "audioCodec": "aac",
                                                        "Part": [{"id": 2, "key": "/library/parts/2/1/file.mp4", "container": "mp4", "Stream": []}]}]}]}}
    seen = []

    def route(r):
        u = r.request.url
        seen.append(u)
        if "/api/plex/px/library/metadata/600" in u:
            return r.fulfill(json=meta)
        if "/api/plex/px/library/parts/2/" in u:
            return r.fulfill(body=b"this is not a video" * 100, content_type="video/mp4")   # 브라우저가 못 연다
        if "start.m3u8" in u:
            return r.fulfill(status=500, body="")   # (변환 요청이 갔는지만 본다)
        if "/api/plex/px/:/" in u or "/api/plex-tg/" in u:
            return r.fulfill(json={"success": True, "found": False})
        return r.continue_()
    page.route("**/api/**", route)
    page.goto(server + "/#/home")
    page.wait_for_timeout(800)
    js_modules(page)
    page.evaluate("void window._pl.playItem(window._reg.byId('px'), '600')")
    page.wait_for_function("() => performance.getEntriesByType('resource').some((e) => e.name.includes('start.m3u8'))", timeout=20000)
    assert any("/library/parts/2/" in u for u in seen)                                    # 원본을 먼저 열어 보고
    hls = next(u for u in seen if "start.m3u8" in u)
    assert "directStream=1" in hls and "path=%2Flibrary%2Fmetadata%2F600" in hls          # 그다음 Plex 변환으로
    page.evaluate("window._pl.stop()")


def test_shyni_source(page, server):
    """Shyni 소스: 라이브러리(영화·TV만, 순서대로), 목록 정렬, 홈 줄(Shyni 홈 구성 그대로 + 이어보기), 영화·작품 상세, 검색, 재생 준비
    (응답 모양은 실제 Shyni 0.3.0-beta.14에서 받은 것을 줄인 것)"""
    set_sources(page, server, [{"id": "sh", "type": "shyni", "name": "Shyni", "url": "https://shyni.example", "username": "me",
                                "password": "pw", "enabled": True}])
    MOVIE = {"id": 3019, "library_view_id": 1, "view_item_id": 64, "title": "28년 후: 뼈의 사원", "sort_title": "28년후뼈의사원", "year": 2026,
             "thumb_url": "https://image.tmdb.org/t/p/w500/a.jpg", "added_at": "2026-09-26T05:14:51+00:00", "card_title": "28년 후: 뼈의 사원", "card_subtitle": "2026"}
    MOVIE2 = {**MOVIE, "id": 3030, "title": "가나다 영화", "sort_title": "가나다영화", "year": 2024, "added_at": "2026-10-10T18:01:45+00:00",
              "card_title": "가나다 영화", "card_subtitle": "2024"}
    EP = lambda n: {"id": 6149520 + n, "title": f"{n}화", "episode_number": n, "season_number": 1, "season_id": 6149522, "thumb_url": "https://x/e.jpg",
                    "summary": f"{n}화 줄거리", "part_id": 5497630 + n, "library_view_id": 2, "view_item_id": 66, "show_title": "푸른길",
                    "display_title": f"{n}화", "card_title": "푸른길", "card_subtitle": f"에피소드 {n}"}
    calls = []

    def shyni(r):
        u = r.request.url.split("/api/shyni/sh/", 1)[1]
        path = u.split("?")[0]
        calls.append((r.request.method, u))
        J = lambda d: r.fulfill(json=d)   # noqa: E731
        if path == "libraries":
            return J([{"id": 2, "name": "방영 한국드라마", "type": "tv", "library_view_id": 2, "sort_order": 7},
                      {"id": 1, "name": "영화 최신", "type": "movie", "library_view_id": 1, "sort_order": 2},
                      {"id": 9, "name": "책장", "type": "book", "library_view_id": 9, "sort_order": 1}])
        if path == "libraries/1/movies":
            return J([MOVIE, MOVIE2])
        if path == "libraries/2/shows":
            return J([{"id": 6149521, "library_view_id": 2, "title": "푸른길", "year": 2026, "thumb_url": "https://x/s.jpg", "added_at": "2026-11-20T08:20:02+00:00",
                       "card_title": "푸른길", "card_subtitle": "2026"}])
        if path == "libraries/1/movies/3019":
            return J({**MOVIE, "summary": "줄거리", "tagline": "공포를 숭배하라", "art_url": "https://x/art.jpg", "duration_sec": 6560.0,
                      "parts": [{"part_id": 1533, "resolution": "1920x1080"}], "content_rating_label": "19", "studio": "Columbia Pictures", "genres": ["공포", "SF"],
                      "metadata_sections": [{"key": "credits", "groups": [
                          {"id": "cast", "items": [{"title": "랄프 파인즈", "subtitle": "켈슨 박사", "image_url": "/media-assets/image?src=x"}]},
                          {"id": "crew", "items": [{"title": "니아 다코스타", "subtitle": "Director"}]}]}]})
        if path == "libraries/2/shows/6149521":
            return J({"id": 6149521, "title": "푸른길", "year": 2026, "summary": "공조 수사", "thumb_url": "https://x/s.jpg", "episode_count": 3, "season_count": 1,
                      "library_view_id": 2, "studio": "Netflix", "genres": ["드라마"], "metadata_sections": [],
                      "playback_target": {"has_watch_history": True, "episode_id": 6149522}})
        if path == "libraries/2/shows/6149521/episodes":
            return J([EP(3), EP(1), EP(2)])          # (Shyni는 최신 화가 먼저 - 화면은 1화부터)
        if path == "playback/progress":
            return J({"items": [{"metadata_item_id": 3019, "position_ms": 600000}]})
        if path == "home/sections":
            return J({"sections": [
                {"id": 4, "title": "빠른 선곡", "preset_key": "quick_picks", "items": [{"id": 77, "track_id": 77, "title": "체포하겠어", "artist": "아일릿", "album_id": 70,
                                                                                   "library_view_id": 29, "part_id": 7700, "type": "track", "item_type": "track"}]},
                {"id": 1, "title": "최근 추가된 영화", "preset_key": "recent_movies", "items": [{**MOVIE, "metadata_item_id": 3019, "type": "movie", "item_type": "movie"}]},
                {"id": 2, "title": "최근 추가된 TV", "preset_key": "recent_episodes", "items": [
                    {"metadata_item_id": 6149523, "type": "episode", "item_type": "episode", "title": "3화", "show_title": "푸른길", "show_id": 6149521,
                     "library_view_id": 2, "part_id": 5497633, "episode_number": 3, "season_number": 1, "thumb_url": "https://x/e.jpg"}]}]})
        if path == "continue-watching":
            return J({"items": []})
        if path == "search":
            return J([{"id": 3019, "title": "28년 후: 뼈의 사원", "metadata_type": 1, "library_id": 1, "library_view_id": 1, "library_name": "영화 최신",
                       "library_type": "movie", "thumb_url": "https://x/a.jpg", "card_title": "28년 후: 뼈의 사원", "card_subtitle": "영화 · 영화 최신"}])
        if path == "play":
            body = r.request.post_data_json
            return J({"success": True, "kind": "hls" if body["mode"] == "hls" else "direct", "url": f"/api/shyni/sh/stream/1533?ticket=T&m={body['mode']}",
                      "part_id": 1533, "metadata_item_id": body["item"], "library_view_id": 1, "view_item_id": 64,
                      "subtitles": [{"id": "7", "label": "한국어", "lang": "ko", "url": "/api/shyni/sh/subtitles/track/7.vtt?ticket=T"}]})
        if path.startswith("media-assets/"):
            return r.fulfill(status=404, body="")
        return r.fulfill(status=404, json={"detail": "없음"})
    page.route("**/api/shyni/sh/**", shyni)
    page.goto(server + "/#/home")
    # 홈: Shyni 홈처럼 섹션마다 한 줄, Shyni가 정한 순서 그대로 ("최근 추가" 섹션도 자기 줄로)
    page.wait_for_selector(".home-slot[data-pid='sh'] .row-head h3:has-text('최근 추가된 TV')", timeout=20000)
    page.wait_for_timeout(500)
    heads = page.locator(".home-slot[data-pid='sh'] .row-head h3").all_inner_texts()
    assert [x.split("\n")[0].strip() for x in heads] == ["빠른 선곡", "최근 추가된 영화", "최근 추가된 TV"], heads
    assert page.locator(".home-slot[data-recent-pid='sh']").count() == 0                  # (Plex 같은 계정별 합친 줄은 없음)
    tv = page.locator(".home-slot[data-pid='sh'] section.row:has(h3:has-text('최근 추가된 TV'))").inner_text()
    assert "푸른길" in tv                                                                  # 회차는 작품 카드로 (Shyni 홈처럼)
    merged = page.locator(".home-slot:has(.row-head h3:text-is('새로 올라온 것'))").inner_text()
    assert "푸른길" in merged or "3화" in merged                                         # Shyni 최근 추가는 합친 줄에도
    own = page.locator(".home-slot:has(.row-head h3:text-is('Shyni 최근 추가'))").inner_text()
    assert ("푸른길" in own or "3화" in own) and "28년 후" in own                         # Shyni 최근 추가 섹션을 합친 줄도 따로
    # 라이브러리: 영화·TV만 (책은 아직), Shyni의 순서대로
    page.goto(server + "/#/library/sh/1")
    page.wait_for_selector(".lib-chip:has-text('영화 최신')", timeout=20000)
    assert page.locator(".lib-chip").all_inner_texts() == ["영화 최신", "방영 한국드라마"]
    page.wait_for_selector(".card:has-text('가나다 영화')")
    titles = page.locator(".page.library .card .card-title").all_inner_texts()
    assert titles.index("가나다 영화") < titles.index("28년 후: 뼈의 사원")            # 최근 추가순
    # 영화 상세: 배우·감독·이어 보기 위치
    page.goto(server + "/#/item/sh/" + "m%3A1%3A3019")
    page.wait_for_selector(".detail h1:has-text('28년 후')", timeout=20000)
    txt = page.inner_text(".detail")
    assert "공포를 숭배하라" in txt and "랄프 파인즈" in txt and "Columbia Pictures" in txt
    page.screenshot(path="/tmp/shyni_movie.png")
    # 작품 상세: 회차는 1화부터, 다음 볼 것 = Shyni가 알려 준 2화
    page.goto(server + "/#/item/sh/" + "s%3A2%3A6149521")
    page.wait_for_selector(".detail h1:has-text('푸른길')", timeout=20000)
    page.wait_for_selector(".detail :text('3화')")
    eps = page.inner_text(".detail")
    assert eps.index("1화 줄거리") < eps.index("2화 줄거리") < eps.index("3화 줄거리")
    page.screenshot(path="/tmp/shyni_show.png")
    # 검색
    page.goto(server + "/#/search?q=" + "28")
    page.wait_for_selector(".row-head h3:has-text('영화 최신 · Shyni')", timeout=20000)
    # 재생 준비: 원본 먼저(안 되면 Shyni 변환), 이어 보기 위치, 한국어 자막
    js_modules(page)
    pb = page.evaluate("""(async () => { const p = window._reg.byId('sh'); const pb = await p.getPlayback('m:1:3019');
        const fb = await pb.fallback(30); return {kind: pb.kind, url: pb.url, start: pb.startTime, sub: pb.activeSubtitle, track: pb.textTrack && pb.textTrack.src,
        fbKind: fb.kind, fbOff: fb.timeOffset, fbTrack: fb.textTrack && fb.textTrack.src, title: pb.title}; })()""")
    assert pb["kind"] == "direct" and "m=direct" in pb["url"] and pb["start"] == 600 and pb["sub"] == "7" and pb["title"] == "28년 후: 뼈의 사원"
    assert pb["fbKind"] == "hls" and pb["fbOff"] == 30 and pb["fbTrack"].endswith("&start_ms=30000")
    assert len([c for c in calls if c[1] == "play"]) == 2
    ep = page.evaluate("""(async () => { const p = window._reg.byId('sh'); const pb = await p.getPlayback('e:2:6149521:6149521:5497631', {fromStart: true});
        const n = pb.getNext && await pb.getNext(); return {start: pb.startTime, next: n && n.id}; })()""")
    assert ep["start"] == 0 and ep["next"] == "e:2:6149521:6149522:5497632"


def test_cross_source_pick_plex_shyni(page, server, upstream):
    """Plex에서 고르면 Shyni의 같은 영화도 고를 곳으로, Shyni에서 고르면 Plex의 같은 영화도 (텔레그램처럼 고르기 창)"""
    set_sources(page, server, [
        {"id": "px", "type": "plex", "name": "우리집 Plex", "url": "http://127.0.0.1:9", "token": "t", "enabled": True},
        {"id": "sh", "type": "shyni", "name": "Shyni", "url": "https://shyni.example", "username": "me", "password": "pw", "enabled": True}])
    wav = open(upstream.wav, "rb").read()
    plex_meta = {"MediaContainer": {"Metadata": [{"ratingKey": "500", "type": "movie", "title": "듄", "originalTitle": "Dune", "year": 2021,
                                                  "duration": 6000, "Media": [{"container": "webm", "videoCodec": "vp9", "audioCodec": "opus",
                                                  "Part": [{"id": 1, "key": "/library/parts/1/1/file.webm", "container": "webm", "Stream": []}]}]}]}}
    sh_movie = {"id": 3019, "library_view_id": 1, "view_item_id": 64, "title": "듄", "original_title": "Dune", "year": 2021,
                "metadata_type": 1, "library_id": 1, "duration_sec": 6}
    played = []

    def route(r):
        u = r.request.url
        if "/api/plex/px/library/metadata/500" in u:
            return r.fulfill(json=plex_meta)
        if "/api/plex/px/hubs/search" in u:                                 # Shyni에서 Plex를 찾을 때
            return r.fulfill(json={"MediaContainer": {"Hub": [{"type": "movie", "Metadata": [{"ratingKey": "500", "type": "movie", "title": "듄", "year": 2021}]}]}})
        if "/api/plex/px/library/parts/" in u:
            played.append("plex")
            return r.fulfill(body=wav, content_type="audio/wav")
        if "/api/plex/px/" in u or "/api/plex-tg/" in u:
            return r.fulfill(json={"success": True, "found": False, "MediaContainer": {}})
        if "/api/copies/tg" in u:
            return r.fulfill(json={"success": True, "enabled": True, "found": False})
        if "/api/shyni/sh/" in u:
            path = u.split("/api/shyni/sh/", 1)[1].split("?")[0]
            if path == "search":
                return r.fulfill(json=[sh_movie])
            if path == "libraries/1/movies/3019":
                return r.fulfill(json={**sh_movie, "parts": [{"part_id": 1533}]})
            if path == "playback/progress" and r.request.method == "GET":
                return r.fulfill(json={"items": []})
            if path == "play":
                return r.fulfill(json={"success": True, "kind": "direct", "url": "/api/shyni/sh/stream/1533?ticket=t", "part_id": 1533, "subtitles": []})
            if path.startswith("stream/"):
                played.append("shyni")
                return r.fulfill(body=wav, content_type="audio/wav")
            return r.fulfill(json={"success": True})
        return r.continue_()
    page.route("**/api/**", route)
    page.goto(server + "/#/home")
    page.wait_for_timeout(1000)
    js_modules(page)
    page.evaluate("localStorage.removeItem('yp_plex_tg_choice')")
    # Plex 영화 -> Shyni에도 있음 -> Shyni로
    page.evaluate("void window._pl.playItem(window._reg.byId('px'), '500')")
    page.wait_for_selector(".source-ask")
    assert "Shyni에도 있습니다" in page.inner_text(".source-ask")
    page.click(".source-pick:has-text('Shyni로 재생')")
    st = wait_playing(page)
    assert "/api/shyni/sh/stream/1533" in st["src"] and st["engine"].startswith("Shyni")
    page.evaluate("window._pl.stop()")
    # Shyni 영화 -> Plex에도 있음 -> Plex로
    page.evaluate("void window._pl.playItem(window._reg.byId('sh'), 'm:1:3019')")
    page.wait_for_selector(".source-ask")
    assert "Plex에도 있습니다" in page.inner_text(".source-ask")
    page.click(".source-pick:has-text('Plex로 재생 · 듄')")
    st = wait_playing(page)
    assert "/api/plex/px/library/parts/1/" in st["src"] and st["engine"].startswith("Plex")
    page.evaluate("window._pl.stop()")
    # Shyni 영화 -> 이번엔 Shyni 그대로
    page.evaluate("void window._pl.playItem(window._reg.byId('sh'), 'm:1:3019')")
    page.wait_for_selector(".source-ask")
    page.locator(".source-pick").last.click()
    st = wait_playing(page)
    assert "/api/shyni/sh/stream/1533" in st["src"]
    page.evaluate("window._pl.stop()")


def test_cloud_direct_play(page, server, upstream):
    """Plex MP4(H.264/AAC) + 클라우드 직접 재생 켬 -> 고르기 창에 [드라이브에서 바로 재생], 고르면 prepare가 준 주소로 (실제로는 서비스 워커가 가로채는 /api/cloud-play/sw/ - 시험에선 가짜 주소).
    드라이브가 안 열리면 보던 자리에서 Plex로. 설정 > 캐시에 클라우드 직접 재생 칸"""
    set_sources(page, server, [{"id": "px", "type": "plex", "name": "우리집 Plex", "url": "http://127.0.0.1:9", "token": "t", "enabled": True}])
    wav = open(upstream.wav, "rb").read()
    meta = {"MediaContainer": {"Metadata": [{"ratingKey": "700", "type": "movie", "title": "구름", "year": 2024, "duration": 6000,
                                             "Media": [{"container": "mp4", "videoCodec": "h264", "audioCodec": "aac",
                                                        "Part": [{"id": 7, "key": "/library/parts/7/1/file.mp4", "container": "mp4", "Stream": []}]}]}]}}
    played, go_ok, where_ok = [], [True], [True]

    def route(r):
        u = r.request.url
        if "/api/plex/px/library/metadata/700" in u:
            return r.fulfill(json=meta)
        if "/api/plex/px/library/parts/" in u:
            played.append("plex")
            return r.fulfill(body=wav, content_type="audio/wav")
        if u.endswith("/api/cloud-play"):
            return r.fulfill(json={"success": True, "enabled": True})
        if "/api/cloud-play/mock/" in u:
            played.append("cloud")
            return r.fulfill(body=wav, content_type="audio/wav") if go_ok[0] else r.fulfill(status=502, json={"success": False, "error": "x"})
        if "/api/cloud-play/px" in u:
            if "\"aac\":true" in (r.request.post_data or ""):                             # 소리를 AAC로 바꾼 MP4 (처음엔 만들고 올리는 중)
                if "\"check\":true" in r.request.post_data:
                    return r.fulfill(json={"success": True, "ok": True, "ready": False})
                return r.fulfill(status=409, json={"success": False, "pending": True,
                                                   "error": "c.mkv - 소리를 AAC로 바꾼 MP4: 만드는 중이고 다 되면 내 드라이브로 올리기입니다 - 이번에는 Plex로"})
            if not where_ok[0]:
                return r.fulfill(status=400, json={"success": False, "error": "이 파일의 드라이브 위치를 모릅니다 (/x) - 경로 대응에 적어 주세요."})
            return r.fulfill(json={"success": True, "url": "/api/cloud-play/mock/0123456789abcdef0123"})
        if "/transcode/universal/start.m3u8" in u:
            played.append("plex-hls")
            return r.fulfill(status=404, body="")
        if "/api/mp4/" in u:
            return r.fulfill(json={"success": True, "mode": None})
        if "/api/plex/px/" in u or "/api/plex-tg/" in u:
            return r.fulfill(json={"success": True, "found": False, "MediaContainer": {}})
        if "/api/copies/tg" in u:
            return r.fulfill(json={"success": True, "enabled": True, "found": False})
        return r.continue_()
    page.route("**/api/**", route)
    page.goto(server + "/#/home")
    page.wait_for_timeout(1000)
    js_modules(page)
    page.evaluate("localStorage.removeItem('yp_plex_tg_choice')")
    page.evaluate("void window._pl.playItem(window._reg.byId('px'), '700')")
    page.wait_for_selector(".source-ask")
    assert "구글 드라이브에도 있습니다" in page.inner_text(".source-ask")
    page.click(".source-pick:has-text('드라이브에서 바로 재생')")
    st = wait_playing(page)
    assert "/api/cloud-play/mock/0123456789abcdef0123" in st["src"] and st["engine"].startswith("구글 드라이브"), st
    # 아이패드 Safari처럼 화면 속 화면을 거절하면 -> 보던 자리에서 Plex로 바꾸고 다시 누르라고 알린다
    page.evaluate("""(() => {
        window._origPip = HTMLVideoElement.prototype.requestPictureInPicture;
        window._origDocPip = window.documentPictureInPicture;
        try { Object.defineProperty(window, 'documentPictureInPicture', { value: undefined, configurable: true }); } catch (e) {}
        HTMLVideoElement.prototype.requestPictureInPicture = function () { return Promise.reject(Object.assign(new Error('no'), { name: 'NotSupportedError' })); };
    })()""")
    page.evaluate("void window._pl.enterPip()")
    page.wait_for_selector(".toast:has-text('보던 자리에서 Plex로 바꿨습니다')")
    st = wait_playing(page)
    assert "/api/plex/px/library/parts/7/" in st["src"], st
    page.evaluate("HTMLVideoElement.prototype.requestPictureInPicture = window._origPip; Object.defineProperty(window, 'documentPictureInPicture', { value: window._origDocPip, configurable: true })")
    page.evaluate("window._pl.stop()")
    # 드라이브가 안 열림 -> Plex 원본으로
    go_ok[0] = False
    page.evaluate("void window._pl.playItem(window._reg.byId('px'), '700')")
    page.wait_for_selector(".source-ask")
    page.click(".source-pick:has-text('드라이브에서 바로 재생')")
    st = wait_playing(page)
    assert "/api/plex/px/library/parts/7/" in st["src"], st
    page.evaluate("window._pl.stop()")
    # 크롬 계열: H.264 영상의 MKV도 드라이브에서 바로 (소리가 AC3면 브라우저가 못 내서 안 내놓음 -> 고르기 창 없이 Plex로)
    go_ok[0] = True
    meta["MediaContainer"]["Metadata"][0]["Media"][0].update(container="mkv")
    page.evaluate("void window._pl.playItem(window._reg.byId('px'), '700')")
    page.wait_for_selector(".source-pick:has-text('MKV 원본')")
    page.click(".source-pick:has-text('드라이브에서 바로 재생')")
    st = wait_playing(page)
    assert "/api/cloud-play/mock/" in st["src"], st
    page.evaluate("window._pl.stop()")
    # 소리가 AC3(이 브라우저가 못 냄): 소리를 AAC로 바꾼 MP4를 만들어 올리는 쪽을 내놓는다 - 처음엔 만들고 올리느라 이번엔 Plex(변환)로
    meta["MediaContainer"]["Metadata"][0]["Media"][0].update(audioCodec="ac3")
    page.evaluate("void window._pl.playItem(window._reg.byId('px'), '700')")
    page.wait_for_selector(".source-pick:has-text('AAC로 바꾼 MP4')")
    page.click(".source-pick:has-text('드라이브에서 바로 재생')")
    page.wait_for_selector(".toast:has-text('내 드라이브로 올리기')")
    for _ in range(50):                                                                  # (Plex 변환을 부름 - 브라우저에 따라 hls.js면 src가 blob:)
        if "plex-hls" in played:
            break
        page.wait_for_timeout(200)
    assert "plex-hls" in played                                                          # (Plex 변환으로 - 이 시험에선 재생까지는 안 봄)
    page.evaluate("window._pl.stop()")
    # 드라이브에서 바로 재생이 안 되는 이유 (재생할 곳 고르기 창 아래에 보여 줌)
    why = lambda: page.evaluate("(async () => { const p = window._reg.byId('px'); const m = (await p.req('/library/metadata/700')).Metadata[0]; return await p._cloudCheck('700', m); })()")
    assert why() == {"ok": True, "aac": True, "ready": False}
    meta["MediaContainer"]["Metadata"][0]["Media"][0].update(videoCodec="hevc", audioCodec="aac")
    assert "H.264일 때만" in why()["why"]
    meta["MediaContainer"]["Metadata"][0]["Media"][0].update(container="mp4", videoCodec="h264")
    assert why() == {"ok": True}
    where_ok[0] = False
    w = why()
    assert w["ok"] is False and "경로 대응" in w["why"], w
    # 브라우저가 EAC3를 낸다고 하면(크롬이 운영체제 디코더를 빌릴 때 등) EAC3 MKV도 드라이브에서 바로.
    # 그런데 실제로 소리가 안 나면(풀어낸 소리 0바이트) 보던 자리에서 Plex로
    where_ok[0] = True
    meta["MediaContainer"]["Metadata"][0]["Media"][0].update(container="mkv", videoCodec="h264", audioCodec="eac3")
    page.evaluate("""(() => {
        const orig = HTMLMediaElement.prototype.canPlayType;
        HTMLMediaElement.prototype.canPlayType = function (t) { return /ec-3/.test(t) ? 'probably' : orig.call(this, t); };
        Object.defineProperty(HTMLMediaElement.prototype, 'webkitAudioDecodedByteCount', { configurable: true, get() { return 0; } });
    })()""")
    js_modules(page)
    assert why() == {"ok": True}
    del played[:]
    page.evaluate("void window._pl.playItem(window._reg.byId('px'), '700')")
    page.wait_for_selector(".source-pick:has-text('MKV 원본')")
    page.click(".source-pick:has-text('드라이브에서 바로 재생')")
    for _ in range(60):
        if "plex" in played or "plex-hls" in played:
            break
        page.wait_for_timeout(250)
    assert played[0] == "cloud" and ("plex" in played or "plex-hls" in played), played
    page.wait_for_selector(".toast:has-text('EAC3 소리를 내지 못해')")
    page.evaluate("window._pl.stop()")
    page.unroute("**/api/**")
    # 설정 > 캐시: 클라우드 직접 재생 칸 (저장하면 서버에 반영)
    page.goto(server + "/#/settings?tab=cache")
    page.wait_for_selector(".cloud-card h3:has-text('클라우드 직접 재생')")
    card = page.locator(".cloud-card")
    card.locator("input[placeholder^='예: gds2']").fill("gds2:YMP_tmp")
    card.locator("label.check:has-text('켜기') input").first.check()
    card.locator("label.check:has-text('로컬 rclone 캐시') input").check()
    card.locator("button:has-text('저장')").click()
    page.wait_for_selector(".toast:has-text('클라우드 직접 재생 설정을 저장')")
    s = page.evaluate("fetch('/api/admin/cloud-play').then(r => r.json())")["settings"]
    assert s["enabled"] is True and s["temp_dir"] == "gds2:YMP_tmp" and s["warm_cache"] is True
    page.screenshot(path="/tmp/cloud_settings.png", full_page=True)
    page.evaluate("fetch('/api/admin/cloud-play', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({})})")


def test_player_phone_close_visible(page, server, upstream):
    """휴대폰(좁은 화면)에서 재생 종료(X)가 화면 안에 보인다 - 위쪽 오른쪽으로 옮김, 아래 단추들도 화면 밖으로 안 나감"""
    set_sources(page, server, [{"id": "px", "type": "plex", "name": "우리집 Plex", "url": "http://127.0.0.1:9", "token": "t", "enabled": True}])
    wav = open(upstream.wav, "rb").read()
    meta = {"MediaContainer": {"Metadata": [{"ratingKey": "800", "type": "movie", "title": "물결", "year": 2025, "duration": 6000,
                                             "Media": [{"container": "mp4", "videoCodec": "h264", "audioCodec": "aac",
                                                        "Part": [{"id": 8, "key": "/library/parts/8/1/file.mp4", "container": "mp4", "Stream": []}]}]}]}}

    def route(r):
        u = r.request.url
        if "/api/plex/px/library/metadata/800" in u:
            return r.fulfill(json=meta)
        if "/api/plex/px/library/parts/" in u:
            return r.fulfill(body=wav, content_type="audio/wav")
        if u.endswith("/api/cloud-play"):
            return r.fulfill(json={"success": True, "enabled": False})
        if "/api/mp4/" in u:
            return r.fulfill(json={"success": True, "mode": None})
        if "/api/plex/px/" in u or "/api/plex-tg/" in u:
            return r.fulfill(json={"success": True, "found": False, "MediaContainer": {}})
        if "/api/copies/tg" in u:
            return r.fulfill(json={"success": True, "enabled": True, "found": False})
        return r.continue_()
    page.route("**/api/**", route)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(server + "/#/home")
    page.wait_for_timeout(800)
    js_modules(page)
    page.evaluate("void window._pl.playItem(window._reg.byId('px'), '800')")
    wait_playing(page)
    page.evaluate("window._pl.video.pause()")                       # (멈추면 단추들이 계속 보임)
    page.wait_for_selector(".player.paused .player-top .pbtn.top-close", state="visible")
    assert page.locator(".player-bottom .pbtn.bottom-close").is_hidden()
    width = page.evaluate("window.innerWidth")
    boxes = page.evaluate("""() => [...document.querySelectorAll('.player .pbtn')].filter((b) => b.offsetParent)
        .map((b) => { const r = b.getBoundingClientRect(); return [b.title, r.left, r.right]; })""")
    assert boxes and all(l >= 0 and r <= width + 0.5 for _, l, r in boxes), boxes      # 화면 밖으로 나간 단추 없음
    page.screenshot(path="/tmp/player_phone.png")
    page.click(".player-top .pbtn.top-close")
    page.wait_for_function("() => !document.querySelector('.player').classList.contains('open') || document.querySelector('.player').classList.contains('hidden')")
    page.set_viewport_size({"width": 1280, "height": 800})


def test_auto_lower_quality(page, server):
    """서버 변환(HLS) 재생이 90초 안에 3번 끊기면 한 단계 낮은 화질로 (원본·MP4 재생이면 손대지 않음, 한 번 낮추는 중엔 더 안 부름)"""
    page.goto(server + "/#/home")
    page.wait_for_timeout(500)
    js_modules(page)
    r = page.evaluate("""(async () => {
        const pl = window._pl, v = pl.video, calls = [];
        const Q = [{ id: 'original' }, { id: '20000', res: '1920x1080' }, { id: '8000', res: '1920x1080' }, { id: '4000', res: '1280x720' },
                   { id: '2000', res: '1280x720' }, { id: '1000', res: '854x480' }];
        const mk = (transcoding) => ({ transcoding, activeQuality: 'original', qualities: Q,
            lowerQuality: async (qid, at) => { calls.push([transcoding, qid]); return { reload: null }; } });
        const stall = () => { v.dispatchEvent(new Event('playing')); v.dispatchEvent(new Event('waiting')); };
        pl.pb = mk(false);                                    // 원본 재생: 낮추지 않음
        for (let i = 0; i < 4; i++) stall();
        pl.pb = mk(true);                                     // 변환 재생: 두 번까지는 그대로, 세 번째에 낮춤
        stall(); stall();
        const before = calls.length;
        stall(); stall(); stall();
        await new Promise((r) => setTimeout(r, 50));
        pl.pb = null;
        // 원본·1080p에서는 1080p끼리 옮기지 않고 바로 720p, 그 아래는 한 단계씩
        const base = [...document.scripts].map((x) => x.src).find((x) => x.includes('/js/app.js')).replace('app.js', '');
        const { nextLowerQuality: nl } = await import(base + 'player.js');
        const steps = ['original', '20000', '8000', '4000', '2000', '1000'].map((a) => (nl(Q, a) || {}).id || null);
        return { before, calls, steps, plain: nl([{ id: 'a' }, { id: 'b' }], 'a').id };
    })()""")
    assert r["before"] == 0 and r["calls"] == [[True, "4000"]], r
    assert r["steps"] == ["4000", "4000", "4000", "2000", "1000", None] and r["plain"] == "b", r


def test_quiet_quality_swap(page, server, upstream):
    """자동 화질 낮추기는 조용히 갈아탄다: 마지막 장면을 덮어 두고("연결 중" 글·포스터 없이 작은 빙글이만), 나오면 걷고, 창 크기 그대로.
    새 변환은 미리 깨운다 (마스터 -> 화질 재생목록 -> 첫 조각, 갈아탈 주소는 화질 재생목록)"""
    def hls(route):
        u = route.request.url
        body = {"http://hls.test/v/start.m3u8": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\nsession/ab/base/index.m3u8\n",
                "http://hls.test/v/session/ab/base/index.m3u8": "#EXTM3U\n#EXTINF:6,\n00000.ts\n#EXT-X-ENDLIST\n",
                "http://hls.test/v/session/ab/base/00000.ts": "seg",
                "http://hls.test/plain.m3u8": "#EXTM3U\n#EXTINF:6,\na.ts\n"}.get(u.split("?")[0])
        route.fulfill(status=200 if body else 404, body=body or "", headers={"Access-Control-Allow-Origin": "*"})
    page.route("http://hls.test/**", hls)
    page.goto(server + "/#/home")
    page.wait_for_timeout(800)
    js_modules(page)
    warm = page.evaluate("""(async () => [await window._pl._prewarmHls('http://hls.test/v/start.m3u8?x=1', () => true),
        await window._pl._prewarmHls('http://hls.test/plain.m3u8', () => true), await window._pl._prewarmHls('http://hls.test/none.m3u8', () => true)])()""")
    assert warm == ["http://hls.test/v/session/ab/base/index.m3u8", None, None], warm

    page.evaluate(f"void window._pl.start({{url: '{upstream.base}/a.wav', kind: 'direct', live: false, title: '화질', poster: '/x.jpg'}})")
    wait_playing(page)
    r = page.evaluate("""(async () => {
        const pl = window._pl, nx = { ...pl.pb, startTime: 1 }, msg = document.querySelector('.player-msg');
        // (시험용 소리 파일이라 화면 크기가 없다 - 영상처럼 크기를 준다)
        Object.defineProperty(pl.video, 'videoWidth', { configurable: true, get: () => 320 });
        Object.defineProperty(pl.video, 'videoHeight', { configurable: true, get: () => 180 });
        const mini = pl.minimized;
        const p = pl._quietSwap(nx);
        const during = { freeze: !!document.querySelector('.player-stage .player-freeze'), spinOnly: msg.classList.contains('spin-only'),
                         art: !document.querySelector('.player-msg-art').classList.contains('hidden') };
        await p;
        await new Promise((r) => setTimeout(r, 1000));
        return { during, after: !!document.querySelector('.player-freeze'), same: pl.pb === nx, mini: pl.minimized === mini, playing: !pl.video.paused };
    })()""")
    assert r["during"] == {"freeze": True, "spinOnly": True, "art": False}, r
    assert not r["after"] and r["same"] and r["mini"] and r["playing"], r
    page.evaluate("window._pl.stop()")


def test_prev_next_episode_buttons(page, server, upstream):
    """앞뒤 회차가 있으면 재생기와 작은 막대에 [이전 화]/[다음 화] - 없는 쪽은 숨긴다"""
    set_sources(page, server, [
        {"type": "podcast", "name": "E2E 팟캐스트", "enabled": True, "feeds": [{"url": f"{upstream.base}/feed.xml"}]}])
    page.goto(server + "/#/home")
    page.wait_for_selector(".home-slot .card:has-text('E2E 팟캐스트')", timeout=15000)
    js_modules(page)
    page.click(".card:has(.card-title:text-is('E2E 팟캐스트'))")
    page.wait_for_selector(".detail-actions .btn-accent")
    page.click(".detail-actions .btn-accent")
    wait_playing(page)
    title = page.inner_text(".player-titles h2")
    first = "1화" in title
    # 1화면 다음 화만, 2화(최신)면 이전 화만
    page.wait_for_selector(".player .ep-next" if first else ".player .ep-prev", state="visible")
    assert page.locator(".player .ep-prev" if first else ".player .ep-next").is_hidden()
    page.click(".player .ep-next" if first else ".player .ep-prev")
    page.wait_for_function("(t) => document.querySelector('.player-titles h2').textContent !== t", arg=title, timeout=15000)
    wait_playing(page)
    other = page.inner_text(".player-titles h2")
    assert ("2화" in other) if first else ("1화" in other)
    page.wait_for_selector(".player .ep-prev" if first else ".player .ep-next", state="visible")
    # 작은 막대에도
    page.evaluate("window._pl.minimize()")
    page.wait_for_selector(".mini .mini-prev" if first else ".mini .mini-next", state="visible")
    assert page.locator(".mini .mini-next" if first else ".mini .mini-prev").is_hidden()
    page.click(".mini .mini-prev" if first else ".mini .mini-next")
    page.wait_for_function("(t) => document.querySelector('.mini-info b').textContent === t", arg=title, timeout=15000)
    page.evaluate("window._pl.stop()")


def test_plex_next_sibling_newest_first(page, server):
    """쇼 설정이 "최신 회차 먼저"라 Plex가 회차를 거꾸로 줘도 [이전 화]는 앞 회차, [다음 화]는 뒤 회차"""
    page.goto(server + "/#/home")
    page.wait_for_selector(".app-header, header", timeout=15000)
    r = page.evaluate("""(async () => {
        const base = [...document.scripts].map(s => s.src).find(s => s.includes('/js/app.js')).replace('app.js', '');
        const { PlexProvider } = await import(base + 'providers/plex.js');
        const fake = { id: 'px', req: async () => ({ Metadata: [3, 2, 1].map(i => ({ ratingKey: String(10 + i), index: i, title: i + '화' })) }) };
        const m = { parentRatingKey: '9', ratingKey: '12' };
        const nx = await PlexProvider.prototype.nextSibling.call(fake, m);
        const pv = await PlexProvider.prototype.nextSibling.call(fake, m, -1);
        return [nx && nx.title, pv && pv.title];
    })()""")
    assert r == ["3화", "1화"], r


def test_search_scopes(page, server, upstream):
    """위쪽 검색창: 홈에서는 모든 소스, 소스 화면에서는 그 소스만. 라이브러리 검색창은 검색을 따로 못 하는 소스에도 (받은 목록을 거름)"""
    set_sources(page, server, [
        {"type": "podcast", "name": "E2E 팟캐스트", "enabled": True, "feeds": [{"url": f"{upstream.base}/feed.xml"}]}])
    page.goto(server + "/#/home")
    page.wait_for_selector(".home-slot .card:has-text('E2E 팟캐스트')", timeout=15000)
    assert "영화, 드라마, 채널" in page.get_attribute("#search", "placeholder")
    pid = page.evaluate("fetch('/api/config').then(r => r.json()).then(c => c.sources.find(s => s.type === 'podcast').id)")
    page.goto(server + f"/#/library/{pid}/shows")
    page.wait_for_selector(".page.library .card")
    assert page.get_attribute("#search", "placeholder").startswith("E2E 팟캐스트에서 검색")
    # 라이브러리 검색창 (팟캐스트는 따로 검색이 없어 받은 목록을 제목으로 거른다)
    page.fill(".lib-search", "없는말")
    page.press(".lib-search", "Enter")
    page.wait_for_selector(".page.library .empty:has-text('없는말')")
    page.fill(".lib-search", "e2e")
    page.press(".lib-search", "Enter")
    page.wait_for_selector(".page.library .card:has-text('E2E 팟캐스트')")
    # 위쪽 검색: 이 소스에서만
    page.fill("#search", "1화")
    page.press("#search", "Enter")
    page.wait_for_selector(".search-page .page-head a:has-text('모든 소스에서 찾기')")
    assert f"src={pid}" in page.url and "E2E 팟캐스트에서" in page.inner_text(".search-page h1")
    assert page.get_attribute("#search", "placeholder").startswith("E2E 팟캐스트에서 검색")
    page.click(".search-page .page-head a:has-text('모든 소스에서 찾기')")
    page.wait_for_function("() => !location.hash.includes('src=') && document.getElementById('search').placeholder.includes('영화, 드라마, 채널')")
    page.goto(server + "/#/home")
    page.fill("#search", "1화")
    page.press("#search", "Enter")
    page.wait_for_function("() => location.hash.startsWith('#/search')")
    assert "src=" not in page.url


def test_bookoasis_library_search(page, server):
    """북오아시스 라이브러리 검색창: 검색어를 북오아시스 목록 API의 search로 넘긴다"""
    page.goto(server + "/#/home")
    page.wait_for_selector("#search")
    r = page.evaluate("""(async () => {
        const base = [...document.scripts].map(s => s.src).find(s => s.includes('/js/app.js')).replace('app.js', '');
        const { BookOasisProvider } = await import(base + 'providers/bookoasis.js');
        const seen = [];
        const fake = { _get: async (path, params) => { seen.push(params); return { series: [], has_more: false }; }, seriesItem: (x) => x };
        fake._list = BookOasisProvider.prototype._list;
        await BookOasisProvider.prototype.getLibraryItems.call(fake, 'book:all', { q: '상하이' });
        return [seen[0].search, BookOasisProvider.prototype.librarySearchHint.call(fake)];
    })()""")
    assert r[0] == "상하이" and "찾기" in r[1], r


def test_brunch_search_all_days(page, server):
    """브런치는 검색 API가 없어 모든 요일과 완결 목록에서 찾는다 (위쪽 검색·라이브러리 검색창 모두)"""
    set_sources(page, server, [{"type": "brunch", "name": "브런치 연재", "enabled": True}])
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/brunch/" in r.url and "/list" in r.url else None)
    page.goto(server + "/#/home")
    page.wait_for_selector(".card:has-text('고양이와 살기')", timeout=15000)
    pid = page.evaluate("fetch('/api/config').then(r => r.json()).then(c => c.sources.find(s => s.type === 'brunch').id)")
    page.goto(server + f"/#/library/{pid}/serial")
    page.wait_for_selector(".page.library .card")
    assert "전체에서" in page.get_attribute(".lib-search", "placeholder")
    asked.clear()
    page.fill(".lib-search", "고양이")
    page.press(".lib-search", "Enter")
    page.wait_for_selector(".page.library .card:has-text('고양이와 살기')")
    days = {u.split("day=")[1].split("&")[0] for u in asked if "day=" in u}
    assert {"MONDAY", "SUNDAY", "COMPLETE"} <= days, days
    page.fill(".lib-search", "없는연재")
    page.press(".lib-search", "Enter")
    page.wait_for_selector(".page.library .empty:has-text('없는연재')")
    page.goto(server + "/#/search?q=" + "고양이")
    page.wait_for_selector(".search-page .card:has-text('고양이와 살기')")


def test_plex_pick_double_click(plex_tg):
    """같은 영상을 찾는 동안 또 눌러도 고르기 창은 하나 - 고르면 바로 닫히고(밑에 남은 창 없음) 재생"""
    page = plex_tg
    page.evaluate("localStorage.setItem('yp_plex_tg_choice', JSON.stringify('ask'))")
    _play_plex(page)
    _play_plex(page)
    page.wait_for_selector(".source-ask")
    page.wait_for_timeout(500)
    assert page.locator(".source-ask").count() == 1
    page.click(".source-pick:has-text('Plex로 재생')")
    assert page.locator(".source-ask").count() == 0
    st = wait_playing(page)
    assert "/api/plex/px/library/parts/" in st["src"]
    page.evaluate("window._pl.stop()")


def test_ios_uses_native_hls(browser, server):
    """아이폰·아이패드: HLS는 hls.js(ManagedMediaSource)가 아니라 Safari가 직접 연다 - hls.js로 연 영상은 화면 속 화면이 거절된다"""
    ctx = new_context(browser, user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
                                          "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
                      viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    # (Chromium은 HLS를 직접 못 열어서 Safari처럼 "열 수 있음"이라고 답하게 한다)
    ctx.add_init_script("const o = HTMLMediaElement.prototype.canPlayType; HTMLMediaElement.prototype.canPlayType = "
                        "function (t) { return /mpegurl/i.test(t) ? 'maybe' : o.call(this, t); };")
    pg = ctx.new_page()
    try:
        pg.goto(server + "/login")
        assert pg.request.post(server + "/api/auth/login", data={"username": ADMIN[0], "password": ADMIN[1]}).ok
        pg.route("**/ios-test/**", lambda r: r.fulfill(status=404, body=""))
        pg.goto(server + "/#/home")
        pg.wait_for_timeout(800)
        js_modules(pg)
        pg.evaluate("void window._pl.start({url: '/ios-test/a.m3u8', kind: 'hls', live: false, title: 'iOS'})")
        pg.wait_for_function("() => (document.querySelector('.player video') || {}).src", timeout=10000)
        st = pg.evaluate("({hls: !!window._pl.hls, src: document.querySelector('.player video').src})")
        assert not st["hls"] and st["src"].endswith("/ios-test/a.m3u8"), st
        pg.evaluate("window._pl.stop()")
    finally:
        ctx.close()


def test_ios_home_screen_app_pip_message(browser, server):
    """아이폰·아이패드 홈 화면 앱: iOS가 화면 속 화면을 NotSupportedError로 거절하면 Safari에서 열라고 안내한다"""
    ctx = new_context(browser, user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
                                          "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
                      viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    ctx.add_init_script("Object.defineProperty(navigator, 'standalone', {get: () => true}); delete window.documentPictureInPicture;"
                        "HTMLVideoElement.prototype.requestPictureInPicture = function () { return Promise.reject("
                        "new DOMException('The video element does not support the Picture-in-Picture mode.', 'NotSupportedError')); };")
    pg = ctx.new_page()
    try:
        pg.goto(server + "/login")
        assert pg.request.post(server + "/api/auth/login", data={"username": ADMIN[0], "password": ADMIN[1]}).ok
        pg.route("**/ios-test/**", lambda r: r.fulfill(status=404, body=""))
        pg.goto(server + "/#/home")
        pg.wait_for_timeout(800)
        js_modules(pg)
        pg.evaluate("void window._pl.start({url: '/ios-test/a.mp4', kind: 'direct', live: false, title: 'iOS'})")
        pg.wait_for_function("() => window._pl.pb", timeout=10000)
        # (Chromium의 Document PiP는 아이폰에 없으므로 위에서 지웠다)
        msg = pg.evaluate("window._pl.enterPip().then(() => [...document.querySelectorAll('.toast-error')].map((t) => t.textContent).join(' / '))")
        assert "홈 화면 앱" in msg and "Safari" in msg, msg
        pg.evaluate("window._pl.stop()")
    finally:
        ctx.close()


def test_iptv_with_multicast_channels(page, server, upstream):
    """VLC 소스 하나에 M3U 주소 + 붙여 넣은 멀티캐스트 목록: 채널이 합쳐지고, 멀티캐스트 채널은 서버가 받는 주소(mpegts)로 연다.
    설정 화면에는 붙여 넣기 칸과 멀티캐스트 설정이 VLC 소스 안에 있고 (IPTV에는 없음), 따로 "멀티캐스트" 탭은 없다"""
    m3u = '#EXTM3U\n#EXTINF:-1 group-title="지상파",멀티캐스트 KBS\nudp://@239.192.67.100:49220\n'
    set_sources(page, server, [{"id": "tv4", "type": "iptv", "vlc": True, "name": "E2E TV4", "enabled": True, "m3u": f"{upstream.base}/list.m3u",
                                "m3u_text": m3u, "iface": "192.168.0.20"}])
    page.goto(server + "/#/live/tv4")
    page.wait_for_selector("text=멀티캐스트 KBS", timeout=15000)
    page.wait_for_selector("text=뉴스 채널", timeout=5000)        # (주소로 받은 M3U의 채널도 같이)
    js_modules(page)
    pb = page.evaluate("""() => { const p = window._reg.byId('tv4');
        return p.loadChannels().then((chs) => { const b = p.getPlayback(chs.find((c) => c.name === '멀티캐스트 KBS'));
            return {url: b.url, kind: b.kind, proxy: b.proxyUrl, raw: JSON.stringify(chs)}; }); }""")
    assert pb["url"].startswith("/api/iptv/tv4/mcast/") and pb["kind"] == "ts" and pb["proxy"] == "", pb
    assert "239.192.67.100" not in pb["raw"]                    # 멀티캐스트 주소는 브라우저로 안 보낸다

    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    assert "멀티캐스트" not in " ".join(page.locator(".src-tabs .tab").all_inner_texts())
    page.locator(".src-tabs .tab:has-text('IPTV')").click()
    assert page.locator(".item-tabs .tab:has-text('E2E TV4')").count() == 0   # 멀티캐스트는 VLC 탭으로 옮겼다
    assert page.locator("details:has(summary:has-text('멀티캐스트 채널'))").count() == 0
    page.locator(".src-tabs .tab:has-text('VLC')").click()
    page.locator(".item-tabs .tab:has-text('E2E TV4')").click()          # (소스마다 탭 - 고른 소스의 카드만)
    page.wait_for_selector("textarea:has-text('udp://@239.192.67.100:49220')", timeout=5000)
    assert page.locator("details:has(summary:has-text('멀티캐스트 채널'))").evaluate("e => e.open")
    assert page.locator("input[value='192.168.0.20']").count() == 1


def test_wavve_settings_and_drm_channel(page, server, upstream):
    """내장 라이브의 [웨이브]를 켜면 웨이브 아이디·비밀번호 칸 (비밀번호는 저장 후 다시 안 보임).
    DRM 채널은 재생기를 열지 않고 웨이브 사이트를 새 탭으로"""
    set_sources(page, server, [{"id": "wv", "type": "iptv", "name": "E2E 웨이브", "enabled": True, "m3u": f"{upstream.base}/list.m3u"}])
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    page.locator(".src-tabs .tab:has-text('IPTV')").click()
    page.locator(".item-tabs .tab:has-text('E2E 웨이브')").click()
    page.locator("details.live-builtin summary").click()
    login = page.locator(".wavve-login")
    assert not login.is_visible()
    page.locator(".live-providers label:has-text('웨이브') input").check()
    assert login.is_visible()
    login.locator(".field:has-text('웨이브 아이디') input").fill("me@example.com")
    login.locator("input[type=password]").fill("pw-e2e")
    page.click("button:has-text('저장') >> nth=0")
    page.wait_for_timeout(800)
    src = page.evaluate("fetch('/api/config').then(r => r.json())")["sources"][0]
    assert src["live"] == ["wavve"] and src["wavve_id"] == "me@example.com" and src["has_wavve_password"] and "wavve_password" not in src, src
    page.reload()
    page.wait_for_selector(".src-tabs")
    page.locator(".src-tabs .tab:has-text('IPTV')").click()
    page.locator(".item-tabs .tab:has-text('E2E 웨이브')").click()
    pw = page.locator(".wavve-login input[type=password]")
    assert pw.input_value() == "" and "저장된 비밀번호" in pw.get_attribute("placeholder")
    # DRM 채널: 재생하지 않고 웨이브 사이트로
    js_modules(page)
    opened = page.evaluate("""() => { const got = []; window.open = (u) => { got.push(u); return null; };
        const ch = {id: 'wv:live:wavve:C9999', name: 'DRM 영화', url: '/api/iptv/wv/live/wavve/C9999', kind: 'hls', relay: true,
                    drm: true, web_url: 'https://www.wavve.com/player/live?channelid=C9999'};
        return window._pl.playChannel(window._reg.byId('wv'), ch, null).then(() => ({got, pb: !!window._pl.pb})); }""")
    assert opened["got"] == ["https://www.wavve.com/player/live?channelid=C9999"] and not opened["pb"], opened
    page.wait_for_selector(".toast:has-text('웨이브에서 엽니다')", timeout=3000)
    # 티빙(편성표만) 채널도 재생기를 열지 않고 티빙 사이트로
    opened = page.evaluate("""() => { const got = []; window.open = (u) => { got.push(u); return null; };
        const ch = {id: 'wv:live:tving:C00551', name: 'tvN', group: '티빙', url: 'https://www.tving.com/live/player/C00551', kind: 'web',
                    web_only: true, web_url: 'https://www.tving.com/live/player/C00551'};
        return window._pl.playChannel(window._reg.byId('wv'), ch, null).then(() => ({got, pb: !!window._pl.pb})); }""")
    assert opened["got"] == ["https://www.tving.com/live/player/C00551"] and not opened["pb"], opened
    page.wait_for_selector(".toast:has-text('티빙에서 엽니다')", timeout=3000)
    assert page.locator(".live-providers label:has-text('티빙')").count() == 1
    page.locator(".src-tabs .tab:has-text('IPTV')").click()             # (설정 되돌리기 - 웨이브 끄기)
    set_sources(page, server, [{"id": "wv", "type": "iptv", "name": "E2E 웨이브", "enabled": True, "m3u": f"{upstream.base}/list.m3u"}])


def test_builtin_epg_panel(page, server, upstream):
    """설정 > 소스 > IPTV 위에 내장 EPG(epg2xml) 칸: 제공자를 골라 저장, IPTV 소스마다 "내장 EPG 사용" 칸"""
    set_sources(page, server, [{"id": "tv5", "type": "iptv", "name": "E2E TV5", "enabled": True, "m3u": f"{upstream.base}/list.m3u",
                                "epg_builtin": True}])
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    page.locator(".src-tabs .tab:has-text('IPTV')").click()
    card = page.locator(".epg-maker")
    card.locator("text=내장 EPG (epg2xml)").wait_for(timeout=10000)
    assert "아직 만든 편성표가 없습니다" in card.inner_text()
    card.locator(".epg-providers label:has-text('웨이브') input").check()
    card.locator(".epg-providers label:has-text('SPOTV') input").uncheck()
    card.locator("button:has-text('저장')").click()
    page.wait_for_selector(".toast:has-text('내장 EPG 설정을 저장했습니다')", timeout=5000)
    st = page.request.get(server + "/api/admin/epg-maker").json()["settings"]
    assert "WAVVE" in st["providers"] and "SPOTV" not in st["providers"], st
    # 만들 때: crontab (하루 여러 번), 잘못 넣으면 저장 안 되고 이유를 보여 줌
    cron = card.locator("input[list='epg-cron-presets']")
    assert cron.input_value() == "0 4 * * *"
    cron.fill("0 4,16 * * *")
    card.locator("button:has-text('저장')").click()
    page.wait_for_function("() => fetch('/api/admin/epg-maker').then((r) => r.json()).then((d) => d.settings.cron === '0 4,16 * * *')",
                           timeout=5000)
    cron.fill("0 25 * * *")
    card.locator("button:has-text('저장')").click()
    page.wait_for_selector(".toast:has-text('crontab의 시 칸이 잘못됐습니다')", timeout=5000)
    assert page.request.get(server + "/api/admin/epg-maker").json()["settings"]["cron"] == "0 4,16 * * *"
    # IPTV 탭 줄: [공통] [E2E TV5] - 공통에는 내장 EPG만, 소스 탭에는 그 소스 카드만
    tabs = page.locator(".item-tabs .tab")
    assert [t.strip() for t in tabs.all_inner_texts()] == ["공통", "E2E TV5"]
    assert page.locator(".src-card:has(.src-name)").count() == 0
    page.locator(".item-tabs .tab:has-text('E2E TV5')").click()
    assert not card.is_visible() and page.locator(".src-card:has(.src-name)").count() == 1
    assert page.locator("label:has-text('내장 EPG 사용') input").is_checked()
    page.locator(".src-card .src-name").fill("새 이름")                  # 이름을 바꾸면 탭 이름도
    page.wait_for_function("() => document.querySelector('.item-tabs .tab.active').textContent.trim() === '새 이름'", timeout=3000)
    page.locator(".src-tabs .tab:has-text('Plex')").click()           # 다른 종류에서는 안 보임
    assert not card.is_visible()


def test_settings_radio_group_and_single_tabs(page, server):
    """라디오·공중파 라디오는 설정에서 한 [라디오] 탭 - 항목마다 탭. Plex·텔레그램은 하나여도 항목 탭"""
    set_sources(page, server, [
        {"id": "px1", "type": "plex", "name": "E2E Plex", "enabled": True, "url": "http://127.0.0.1:9", "token": "x"},
        {"id": "rd1", "type": "radio", "name": "E2E 라디오", "enabled": True, "stations": []},
        {"id": "kr1", "type": "kradio", "name": "E2E 공중파", "enabled": False},
    ])
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    names = " ".join(page.locator(".src-tabs .tab").all_inner_texts())
    assert "공중파" not in names, names
    page.locator(".src-tabs .tab:has-text('Plex')").click()
    assert [t.strip() for t in page.locator(".item-tabs .tab").all_inner_texts()] == ["E2E Plex"]
    page.locator(".src-tabs .tab:has-text('라디오')").click()
    assert page.locator(".src-tabs .tab.active .tab-count").inner_text() == "2"
    tabs = [t.strip() for t in page.locator(".item-tabs .tab").all_inner_texts()]
    assert tabs == ["E2E 라디오", "E2E 공중파"], tabs
    assert page.locator(".item-tabs .tab.off").inner_text().strip() == "E2E 공중파"
    page.locator(".item-tabs .tab:has-text('E2E 공중파')").click()
    assert page.locator(".src-card:has(.src-name)").count() == 1 and "공중파 라디오" in page.locator(".src-card .src-type").inner_text()
    page.locator(".pane-toolbar button:has-text('공중파 라디오 추가')").click()     # 라디오 탭 안에 그대로, 새 항목 탭으로
    assert page.locator(".src-tabs .tab.active").inner_text().strip().startswith("라디오")
    assert len(page.locator(".item-tabs .tab").all()) == 3
    assert page.locator(".item-tabs .tab.active").inner_text().strip() == "공중파 라디오"


def test_iptv_org_picker(page, server):
    """IPTV 탭 [공개 IPTV (iptv-org)]: 나라를 고르면 그 M3U 주소로 새 IPTV 소스, 기존 소스에는 [고르기]로 주소를 한 줄 더한다"""
    set_sources(page, server, [{"id": "io1", "type": "iptv", "name": "E2E 기존", "enabled": True, "m3u": "http://127.0.0.1:9/a.m3u"}])
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    page.locator(".src-tabs .tab:has-text('IPTV')").click()
    page.locator(".pane-toolbar .iptvorg-add").click()
    assert page.locator(".modal .iptvorg-url").input_value() == "https://iptv-org.github.io/iptv/countries/kr.m3u"
    page.locator(".modal .iptvorg-item").select_option("jp")
    page.locator(".modal .iptvorg-go").click()
    assert page.locator(".item-tabs .tab.active").inner_text().strip() == "iptv-org 일본"
    assert "countries/jp.m3u" in page.locator(".src-card textarea.url-list").first.input_value()
    page.locator(".item-tabs .tab:has-text('E2E 기존')").click()
    page.locator(".src-card .iptvorg-pick").click()
    page.locator(".modal .iptvorg-kind").select_option("categories")
    page.locator(".modal .iptvorg-item").select_option("news")
    page.locator(".modal .iptvorg-go").click()
    assert page.locator(".src-card textarea.url-list").first.input_value() == (
        "http://127.0.0.1:9/a.m3u\nhttps://iptv-org.github.io/iptv/categories/news.m3u")
    page.locator(".pane-toolbar button:has-text('저장')").click()
    page.wait_for_function("""async () => {
        const c = await (await fetch('/api/config')).json();
        const a = c.sources.find(x => x.id === 'io1'); const b = c.sources.find(x => x.name === 'iptv-org 일본');
        return a && a.m3u.endsWith('categories/news.m3u') && b && b.m3u.endsWith('countries/jp.m3u');
    }""", timeout=5000)


def test_vlc_source(page, server, upstream):
    """설정 > 소스 > [VLC]: IPTV와 따로 된 탭. 주소("이름 | 주소")를 넣고 저장하면 사이드바에 VLC 소스, 라이브 TV 화면에 그 채널"""
    set_sources(page, server, [{"id": "tv1", "type": "iptv", "name": "E2E IPTV", "enabled": True, "m3u": f"{upstream.base}/list.m3u"}])
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    page.locator(".src-tabs .tab:has-text('VLC')").click()
    assert page.locator(".src-card:has(.src-name)").count() == 0          # IPTV 소스는 VLC 탭에 안 보인다
    page.locator(".pane-toolbar .vlc-add").click()
    card = page.locator(".src-card:has(.src-name)")
    assert card.count() == 1 and "VLC" in card.locator(".src-type").inner_text()
    assert card.locator("details.live-builtin").count() == 0   # (IPTV 전용 칸은 없음)
    card.locator("textarea.url-list").first.fill(f"내 방송 | {upstream.base}/live.wav")
    page.locator(".pane-toolbar button:has-text('저장')").click()
    page.wait_for_function("""async () => {
        const c = await (await fetch('/api/config')).json();
        return c.sources.some(x => x.vlc && x.type === 'iptv' && x.name === 'VLC' && x.m3u.startsWith('내 방송 | '));
    }""", timeout=5000)
    page.locator(".src-tabs .tab:has-text('IPTV')").click()
    assert [t.strip() for t in page.locator(".item-tabs .tab").all_inner_texts()] == ["공통", "E2E IPTV"]
    sid = page.evaluate("(async () => (await (await fetch('/api/config')).json()).sources.find(x => x.vlc).id)()")
    chans = page.evaluate(f"(async () => (await (await fetch('/api/iptv/{sid}/channels')).json()).channels)()")
    assert [c["name"] for c in chans] == ["내 방송"]
    page.goto(server + f"/#/live/{sid}")
    page.wait_for_selector("text=내 방송")


def test_extensionless_live_falls_back_to_ts(page, server, upstream):
    """확장자 없는 라이브 주소(셋톱 http://…/stream/868)는 서버가 앞부분을 보고(/api/stream/probe) 엔진을 고르고,
    그래도 못 열면 media_tool처럼 HLS -> MPEG-TS -> 브라우저 그대로를 차례로 시도한다. .m3u8 주소는 그대로 실패"""
    page.goto(server + "/#/home")
    page.wait_for_selector(".sidebar", state="attached")
    js_modules(page)
    got = page.evaluate("""async () => {
        const pl = window._pl; const tried = [];
        const orig = pl._attempt; pl.token = 7;
        pl._attempt = async (url, kind) => { tried.push(kind); if (kind !== 'direct') throw new Error(kind + ' 실패'); return 'DIRECT'; };
        const pb = {url: 'http://192.168.0.20:9801/stream/868', kind: 'hls', live: true, proxyUrl: '/api/stream?url=x'};
        const label = await pl._attemptGuess(pb, '/api/stream?url=x', 7);
        let err = '';
        try { await pl._attemptGuess({url: 'http://a/b/index.m3u8', kind: 'hls', live: true, proxyUrl: '/api/stream?url=y'}, '/api/stream?url=y', 7); }
        catch (e) { err = e.message; }
        pl._attempt = orig;
        return {label, tried, kind: pb.kind, err};
    }""")
    assert got == {"label": "DIRECT", "tried": ["hls", "ts", "direct", "hls"], "kind": "direct", "err": "hls 실패"}, got
    # 서버 확인: 끝없이 흐르는 WAV(audio/…)는 direct, M3U 목록은 hls
    kinds = page.evaluate(f"""async () => {{
        const q = (u) => fetch('/api/stream/probe?url=' + encodeURIComponent(u)).then((r) => r.json());
        return [(await q('{upstream.base}/live.wav')).kind, (await q('{upstream.base}/list.m3u')).kind];
    }}""")
    assert kinds == ["direct", "hls"], kinds


def test_settop_stream_plays_as_ts(page, server, upstream):
    """VLC 소스에 넣은 셋톱 주소(확장자 없음, Content-Type 없음, 끝없는 MPEG-TS)가 실제로 재생된다 - 서버 확인으로 mpegts.js"""
    if not upstream.ts_file:
        pytest.skip("ffmpeg 없음")
    set_sources(page, server, [{"id": "st1", "type": "iptv", "vlc": True, "name": "E2E 셋톱", "enabled": True,
                                "m3u": f"채널S | {upstream.base}/stream/868",
                                "m3u_text": f"#EXTM3U\n#EXTINF:-1,채널P\n{upstream.base}/stream/868?p=1\n"}])
    page.goto(server + "/#/live/st1")
    page.locator("text=채널S").first.click()
    wait_playing(page, timeout=30)
    js_modules(page)
    assert page.evaluate("window._pl.pb.kind") == "ts"
    # 붙여 넣은 M3U의 같은 주소: 채널 목록에는 재생 방식이 없어 HLS로 짐작 -> 서버 확인(/api/stream/probe)으로 TS
    page.locator("text=채널P").first.click()
    page.wait_for_function("window._pl.pb && window._pl.pb.title && window._pl.pb.title.includes('채널P')", timeout=10000)
    wait_playing(page, timeout=30)
    assert page.evaluate("[window._pl.pb.kind, !!window._pl.pb.probed]") == ["ts", True]


def test_iptv_builtin_live_settings(page, server):
    """IPTV 소스의 "내장 라이브 (KBS·MBC·SBS 온에어)": 방송사를 고르면 M3U 없이도 저장된다"""
    set_sources(page, server, [{"id": "lv1", "type": "iptv", "name": "E2E 라이브", "enabled": True, "live": ["kbs"]}])
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    page.locator(".src-tabs .tab:has-text('IPTV')").click()
    page.locator(".item-tabs .tab:has-text('E2E 라이브')").click()
    box = page.locator("details.live-builtin")
    assert box.evaluate("e => e.open")
    assert box.locator("label:has-text('KBS') input").is_checked()
    box.locator("label:has-text('SBS') input").check()
    box.locator("label:has-text('라디오 채널도') input").check()
    page.locator(".pane-toolbar button:has-text('저장')").click()
    page.wait_for_function("""async () => {
        const r = await fetch('/api/config'); const c = await r.json();
        const s = c.sources.find(x => x.id === 'lv1'); return s && s.live.join() === 'kbs,sbs' && s.live_radio;
    }""", timeout=5000)


def test_guide_shows_stream_origin(page, server, upstream):
    """라이브 TV 채널 칸 아랫줄: 지금 쓰는 주소가 온 곳 (M3U 호스트·파일 이름·붙여 넣은 M3U) + 예비 주소 수 (채널+영상 보기)"""
    set_sources(page, server, [{"id": "tvv", "type": "iptv", "name": "E2E 출처", "enabled": True, "m3u": f"{upstream.base}/list.m3u",
                                "m3u_text": "#EXTINF:-1,뉴스 채널\nhttp://127.0.0.1:9/backup.m3u8\n#EXTINF:-1,붙인 채널\nhttp://127.0.0.1:9/p.m3u8\n"}])
    page.goto(server + "/#/live/tvv")
    row = page.locator(".ltv-ch:has(.ltv-name b:text-is('뉴스 채널'))")
    row.wait_for(timeout=15000)
    assert row.locator(".via-tag").inner_text() == "127.0.0.1"
    assert row.locator(".via-alts").inner_text().strip() == "+1"
    assert "예비 1: 붙여 넣은 M3U" in row.locator(".guide-via").get_attribute("title")
    pasted = page.locator(".ltv-ch:has(.ltv-name b:text-is('붙인 채널')) .via-tag")
    assert pasted.inner_text() == "붙여 넣은 M3U"

    # 출처 직접 고르기: 출처 줄을 누르면 고르는 창 -> 고른 출처로 바로 틀고, 그 채널은 다음에도 그 출처부터 (이 브라우저에 기억)
    js_modules(page)
    row.locator(".via-pick").click()
    picks = page.locator(".modal .src-pick")
    assert picks.count() == 2 and "기본" in picks.nth(0).inner_text() and "on" in (picks.nth(0).get_attribute("class") or "")
    picks.nth(1).click()
    page.wait_for_function("() => window._pl.pb && window._pl.pb.channel && window._pl.pb.channel.name === '뉴스 채널'")
    first = page.evaluate("() => [window._pl.pb.url, window._pl.pb.altNote]")
    assert first == ["http://127.0.0.1:9/backup.m3u8", "고른 출처 (붙여 넣은 M3U)"], first
    page.evaluate("window._pl.stop()")
    assert row.locator(".via-tag").inner_text() == "붙여 넣은 M3U" and "picked" in row.locator(".via-tag").get_attribute("class")
    assert "backup.m3u8" in page.evaluate("() => JSON.stringify(JSON.parse(localStorage.getItem('yp_iptv_pick')))")
    # 다시 [기본]으로
    row.locator(".via-pick").click()
    page.locator(".modal .src-pick").nth(0).click()
    page.wait_for_function("() => window._pl.pb && window._pl.pb.altNote === ''")
    page.evaluate("window._pl.stop()")
    assert row.locator(".via-tag").inner_text() == "127.0.0.1"
    assert page.evaluate("() => localStorage.getItem('yp_iptv_pick')") == "{}"
    # 출처 고르기는 글자가 있는 곳까지만 - 그 오른쪽 빈 곳을 누르면 채널 재생 (고르는 창 안 뜸)
    btn = row.locator(".via-pick").bounding_box()
    box = row.bounding_box()
    assert btn["x"] + btn["width"] < box["x"] + box["width"] * 0.6, (btn, box)
    page.mouse.click(btn["x"] + btn["width"] + 30, btn["y"] + btn["height"] / 2)
    page.wait_for_function("() => window._pl.pb && window._pl.pb.channel && window._pl.pb.channel.name === '뉴스 채널'")
    assert page.locator(".modal .src-pick").count() == 0
    page.evaluate("window._pl.stop()")


def test_live_tv_list_and_embedded_player(page, server, upstream):
    """라이브 TV 기본 보기: 왼쪽 채널 목록(번호·이름·찾기·개수) + 오른쪽 영상 칸 안에서 재생 (화면 전체를 덮지 않음).
    트는 채널은 목록에 표시, 다른 화면으로 가면 작은 막대로 계속. [편성표]로 시간표 보기, [채널 + 영상]으로 돌아옴"""
    set_sources(page, server, [{"id": "ltv", "type": "iptv", "name": "E2E 목록", "enabled": True, "m3u": f"{upstream.base}/list.m3u"}])
    page.set_viewport_size({"width": 1400, "height": 860})
    page.goto(server + "/#/live/ltv")
    card = page.locator(".ltv-ch:has(.ltv-name b:text-is('뉴스 채널'))")
    card.wait_for(timeout=15000)
    assert "개 채널" in page.inner_text(".ltv-count") and page.locator(".ltv-stage .ltv-empty").is_visible()
    page.fill(".ltv-search input", "뉴스")
    page.wait_for_function("() => document.querySelectorAll('.ltv-ch').length === 1")
    page.fill(".ltv-search input", "")
    page.wait_for_function("() => document.querySelectorAll('.ltv-ch').length > 1")
    js_modules(page)
    card.click()
    page.wait_for_function("() => window._pl.pb && window._pl.pb.channel && window._pl.pb.channel.name === '뉴스 채널'")
    assert page.evaluate("() => !!document.querySelector('.ltv-stage .player.embedded:not(.hidden)')")
    assert not page.evaluate("() => document.body.classList.contains('player-open')")   # 페이지는 그대로 (목록을 계속 쓸 수 있음)
    box, stage = page.locator(".player.embedded").bounding_box(), page.locator(".ltv-stage").bounding_box()
    assert abs(box["width"] - stage["width"]) < 3 and box["width"] < 1200
    page.wait_for_selector(".ltv-ch.on:has(.ltv-name b:text-is('뉴스 채널'))", timeout=3000)
    assert "뉴스 채널" in page.inner_text(".ltv-cur")
    page.keyboard.press("Escape")                                       # 화면 안에서는 Esc로 작게 만들지 않는다
    assert page.evaluate("() => !document.querySelector('.player').classList.contains('hidden')")

    # 좁은 화면: 틀고 있으면 영상만
    page.set_viewport_size({"width": 600, "height": 860})
    page.wait_for_timeout(300)
    assert not page.locator(".ltv-side").is_visible() and page.locator(".ltv-stage").is_visible()
    page.set_viewport_size({"width": 1400, "height": 860})

    page.goto(server + "/#/home")                                      # 떠나면 작은 막대로 계속
    page.wait_for_selector(".mini:not(.hidden)", timeout=5000)
    assert page.evaluate("() => !document.querySelector('.player').classList.contains('embedded') && window._pl.pb && window._pl.minimized")
    page.goto(server + "/#/live/ltv")                                  # 돌아오면 그 칸에서 다시 크게
    page.wait_for_selector(".ltv-stage .player.embedded:not(.hidden)", timeout=15000)
    assert page.evaluate("() => document.querySelector('.mini').classList.contains('hidden')")
    page.evaluate("window._pl.stop()")
    page.wait_for_timeout(1200)
    assert page.locator(".ltv-ch.on").count() == 0

    page.click(".ltv-title button:has-text('편성표')")                  # 시간표 보기 (예전 편성표)
    page.wait_for_selector(".guide-row:has(.guide-ch-name b:text-is('뉴스 채널'))", timeout=15000)
    page.click(".page-head button:has-text('채널 + 영상')")
    page.wait_for_selector(".ltv-ch", timeout=15000)
    assert page.evaluate("() => localStorage.getItem('yp_live_view')") == '"tv"'


def test_iptv_priority_card(page, server):
    """IPTV [공통] 탭의 출처 우선순위: 위·아래로 옮기고 저장"""
    set_sources(page, server, [{"id": "pr1", "type": "iptv", "name": "E2E 순서", "enabled": True, "live": ["kbs"]}])
    page.goto(server + "/#/settings")
    page.wait_for_selector(".src-tabs")
    page.locator(".src-tabs .tab:has-text('IPTV')").click()
    page.locator(".item-tabs .tab:has-text('공통')").click()
    card = page.locator(".iptv-priority")
    card.locator(".prio-item").first.wait_for(timeout=10000)
    names = [t.strip() for t in card.locator(".prio-name").all_inner_texts()]
    assert names[0].startswith("내장 라이브") and len(names) == 4
    card.locator(".prio-item").nth(0).locator("button[title='아래로']").click()
    assert card.locator(".prio-name").nth(1).inner_text().startswith("내장 라이브")
    card.locator("button:has-text('저장')").click()
    page.wait_for_selector(".toast:has-text('출처 순서를 저장했습니다')", timeout=5000)
    got = page.request.get(server + "/api/admin/iptv-priority").json()["priority"]
    assert got[1] == "builtin" and got[0] == "mcast", got
    page.request.put(server + "/api/admin/iptv-priority", data='{"priority": []}', headers={"Content-Type": "application/json"})


FAKE_SINKS = """
(() => {
  const sinks = new WeakMap();
  const fake = (proto) => {
    Object.defineProperty(proto, 'sinkId', { configurable: true, get() { return sinks.get(this) || ''; } });
    proto.setSinkId = function (id) {
      if (id && id !== 'dac1') return Promise.reject(new DOMException('없는 장치', 'NotFoundError'));
      sinks.set(this, id); window._sinkCalls = (window._sinkCalls || 0) + 1; return Promise.resolve();
    };
  };
  fake(HTMLMediaElement.prototype);
  if (window.AudioContext) fake(AudioContext.prototype);
  navigator.mediaDevices.enumerateDevices = async () => [
    { kind: 'audiooutput', deviceId: 'default', label: '기본값', groupId: 'g' },
    { kind: 'audiooutput', deviceId: 'dac1', label: 'USB DAC', groupId: 'g1' },
    { kind: 'audioinput', deviceId: 'mic', label: '마이크', groupId: 'g2' },
  ];
})();
"""


def test_audio_output_device(page, server, upstream):
    """재생기 [소리 출력 장치]: 장치를 고르면 재생기 소리(<video>, 라디오는 AudioContext까지)만 그쪽으로, 이 브라우저에 기억"""
    page.context.add_init_script(FAKE_SINKS)
    set_sources(page, server, [{"type": "radio", "name": "E2E 라디오", "enabled": True,
                                "stations": [{"name": "테스트 방송", "url": f"{upstream.base}/live.wav"}]}])
    page.goto(server + "/#/home")
    page.click(".card:has-text('테스트 방송')")
    wait_playing(page)
    page.locator(".player .out-btn").click()
    menu = page.locator(".out-menu")
    menu.locator(".out-first .sub-item:has-text('시스템 기본 장치')").wait_for(timeout=5000)
    assert menu.locator(".out-first .sub-item").count() == 2          # 기본 + USB DAC ("기본값" 줄·마이크는 빠짐, 이름이 보이니 허락 버튼 없음)
    assert "null" not in menu.inner_text()
    menu.locator(".out-first .sub-item:has-text('USB DAC')").click()
    page.wait_for_selector(".toast:has-text('소리 출력: USB DAC')", timeout=5000)
    assert page.evaluate("document.querySelector('.player video').sinkId") == "dac1"
    assert page.evaluate("JSON.parse(localStorage.getItem('yp_audio_sink'))") == "dac1"
    assert page.locator(".player .out-btn.on").count() == 1
    js_modules(page)                                         # 라디오는 소리를 AudioContext로 끌어가므로 거기도
    assert page.evaluate("window._pl.viz.ctx.sinkId") == "dac1"
    # 다시 열면 그대로 (새 <video>도 고른 장치로)
    page.evaluate("window._pl.stop()")
    page.reload()
    page.goto(server + "/#/home")
    page.click(".card:has-text('테스트 방송')")
    wait_playing(page)
    page.wait_for_function("document.querySelector('.player video').sinkId === 'dac1'", timeout=5000)
    # 시스템 기본으로 되돌리기
    page.locator(".player .out-btn").click()
    page.locator(".out-menu .out-first .sub-item:has-text('시스템 기본 장치')").click()
    page.wait_for_function("document.querySelector('.player video').sinkId === ''", timeout=5000)
    assert page.evaluate("JSON.parse(localStorage.getItem('yp_audio_sink'))") == ""
    js_modules(page)
    page.evaluate("window._pl.stop()")


def test_audio_second_output(page, server, upstream):
    """두 번째 출력 (함께 듣기): 같은 소리를 다른 장치에도 - 고르면 실제로 소리가 흘러가고, 지연·끄기, 이 브라우저에 기억"""
    page.context.add_init_script(FAKE_SINKS)
    set_sources(page, server, [{"type": "radio", "name": "E2E 라디오", "enabled": True,
                                "stations": [{"name": "테스트 방송", "url": f"{upstream.base}/live.wav"}]}])
    page.goto(server + "/#/home")
    page.click(".card:has-text('테스트 방송')")
    wait_playing(page)
    page.locator(".player .out-btn").click()
    second = page.locator(".out-menu .out-second")
    second.locator(".sub-item.active:has-text('끄기')").wait_for(timeout=5000)
    second.locator(".sub-item:has-text('USB DAC')").click()
    page.wait_for_selector(".toast:has-text('두 번째 출력: USB DAC')", timeout=5000)
    assert page.evaluate("JSON.parse(localStorage.getItem('yp_audio_sink2'))")["id"] == "dac1"
    assert page.evaluate("document.querySelector('.player video').sinkId") == ""     # 첫 번째는 그대로 (시스템 기본)
    assert page.locator(".player .out-btn.on").count() == 1
    # 두 번째 출력으로 실제로 소리가 흐른다 (복사한 소리의 크기)
    page.evaluate("""(async () => {
        const base = [...document.scripts].map(s => s.src).find(s => s.includes('/js/app.js')).replace('app.js', '');
        window._ao = await import(base + 'audioout.js');
    })()""")
    page.wait_for_function("window._ao && window._ao.secondLevel() > 0.05", timeout=8000)
    # 지연
    page.locator(".out-menu .out-delay").fill("200")
    page.wait_for_selector(".out-menu .out-delay-val:has-text('200ms')", timeout=3000)
    assert page.evaluate("JSON.parse(localStorage.getItem('yp_audio_sink2'))")["delay"] == 200
    # 음소거하면 두 번째도 조용
    page.evaluate("document.querySelector('.player video').muted = true")
    page.wait_for_function("window._ao.secondLevel() < 0.01", timeout=5000)
    page.evaluate("document.querySelector('.player video').muted = false")
    # 새로고침해도 켜진 채로 (새 <video>에 다시 물림)
    page.reload()
    page.goto(server + "/#/home")
    page.click(".card:has-text('테스트 방송')")
    wait_playing(page)
    page.evaluate("""(async () => {
        const base = [...document.scripts].map(s => s.src).find(s => s.includes('/js/app.js')).replace('app.js', '');
        window._ao = await import(base + 'audioout.js');
    })()""")
    page.wait_for_function("window._ao.secondLevel() > 0.05", timeout=8000)
    page.locator(".player .out-btn").click()
    page.locator(".out-menu .out-second .sub-item.active:has-text('USB DAC')").wait_for(timeout=5000)
    # 끄기
    page.locator(".out-menu .out-second .sub-item:has-text('끄기')").click()
    page.wait_for_selector(".toast:has-text('두 번째 출력을 껐습니다')", timeout=5000)
    assert page.evaluate("JSON.parse(localStorage.getItem('yp_audio_sink2'))")["on"] is False
    assert page.locator(".player .out-btn.on").count() == 0
    js_modules(page)
    page.evaluate("window._pl.stop()")


def test_audio_menu_on_phone(page, server, upstream):
    """휴대폰 라이브 TV(작은 재생기)에서 [소리 출력 장치] 메뉴가 잘리지 않게 화면 아래 시트로, 밖을 누르면 닫힘 (재생은 그대로)"""
    page.context.add_init_script(FAKE_SINKS)
    page.set_viewport_size({"width": 390, "height": 844})
    set_sources(page, server, [{"id": "tvs", "type": "iptv", "name": "E2E 편성", "enabled": True, "m3u": f"{upstream.base}/list.m3u",
                                "epg": f"{upstream.base}/epg.xml"}])
    page.evaluate("localStorage.setItem('yp_live_view', JSON.stringify('tv'))")
    page.goto(server + "/#/live/tvs")
    page.wait_for_selector(".ltv-ch", timeout=15000)
    page.click(".ltv-ch:has-text('뉴스 채널')")
    page.locator(".player .out-btn").click()
    menu = page.locator(".out-menu")
    menu.locator(".out-first .sub-item:has-text('USB DAC')").wait_for(timeout=5000)
    box = menu.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 844 + 1, box              # 화면 안에 다 보임
    head = menu.locator(".sub-menu-head").first.bounding_box()
    assert page.evaluate(f"document.elementFromPoint({head['x'] + 5}, {head['y'] + 5}).closest('.out-menu') !== null")   # 위가 가려지지 않음
    paused = page.evaluate("document.querySelector('.player video').paused")
    page.mouse.click(195, 120)                                                       # 메뉴 밖
    page.wait_for_selector(".out-menu", state="hidden", timeout=3000)
    assert page.evaluate("document.querySelector('.player video').paused") == paused


def test_audio_menu_network_devices(page, server, upstream):
    """[소리 출력 장치] > 네트워크 기기: Safari는 AirPlay 고르기 창, 그 밖(크롬)은 Remote Playback(Chromecast) 창을 띄운다"""
    page.context.add_init_script(FAKE_SINKS + """
      HTMLMediaElement.prototype.webkitShowPlaybackTargetPicker = function () { window._airplay = (window._airplay || 0) + 1; };
    """)
    set_sources(page, server, [{"type": "radio", "name": "E2E 라디오", "enabled": True,
                                "stations": [{"name": "테스트 방송", "url": f"{upstream.base}/live.wav"}]}])
    page.goto(server + "/#/home")
    page.click(".card:has-text('테스트 방송')")
    wait_playing(page)
    page.locator(".player .out-btn").click()
    item = page.locator(".out-menu .out-remote")
    item.wait_for(timeout=5000)
    assert "AirPlay 기기 고르기" in item.inner_text()
    assert "네트워크 기기 (AirPlay)" in page.locator(".out-menu").inner_text()
    item.click()
    page.wait_for_function("window._airplay === 1", timeout=3000)
    page.wait_for_selector(".out-menu", state="hidden", timeout=3000)
    js_modules(page)
    page.evaluate("window._pl.stop()")


FAKE_RENDERER_DESC = """<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device>
<deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType><friendlyName>E2E 리시버</friendlyName>
<manufacturer>Fake</manufacturer><modelName>RX-1</modelName><UDN>uuid:e2e-rx</UDN><serviceList>
<service><serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType><controlURL>/avt</controlURL></service>
<service><serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType><controlURL>/rc</controlURL></service>
</serviceList></device></root>"""


def _fake_renderer():
    """가짜 DLNA 리시버 (설명서 + SOAP). SetAVTransportURI를 받으면 진짜 리시버처럼 그 주소에서 소리를 받아 본다"""
    import threading
    import urllib.request
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    rx = {"actions": [], "got": 0, "vol": 40}

    def pull(url):
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                rx["got"] = len(r.read(8000))
        except Exception as e:  # noqa: BLE001
            rx["pull_error"] = str(e)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype="text/xml"):
            b = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            self._send(FAKE_RENDERER_DESC)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            action = self.headers["SOAPAction"].strip('"').split("#")[1]
            args = dict(re.findall(r"<(\w+)>([^<]*)</\1>", body))
            rx["actions"].append(action)
            if action == "SetAVTransportURI":
                threading.Thread(target=pull, args=(args["CurrentURI"],), daemon=True).start()
            if action == "SetVolume":
                rx["vol"] = int(args["DesiredVolume"])
            extra = f"<CurrentVolume>{rx['vol']}</CurrentVolume>" if action == "GetVolume" else ""
            self._send(f'<s:Envelope xmlns:s="s"><s:Body><u:{action}Response xmlns:u="u">{extra}</u:{action}Response></s:Body></s:Envelope>')

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, rx


def test_audio_menu_dlna_receiver(page, server, upstream):
    """[소리 출력 장치] > 네트워크 리시버: 설정에 적은 리시버를 찾아 고르면 서버가 MP3로 보내고(리시버가 받아 감) 이 기기 소리는 꺼짐.
    멈추면 리시버도 멈춤, 재생을 닫으면 끊기고 소리는 원래대로"""
    import json
    import time
    srv, rx = _fake_renderer()
    try:
        r = page.request.put(server + "/api/admin/cast", headers={"Content-Type": "application/json"},
                             data=json.dumps({"receivers": f"http://127.0.0.1:{srv.server_port}/desc.xml"}))
        assert r.ok, r.text()
        if not r.json()["ffmpeg"]:
            pytest.skip("서버에 ffmpeg 없음")
        set_sources(page, server, [{"type": "radio", "name": "E2E 라디오", "enabled": True,
                                    "stations": [{"name": "테스트 방송", "url": f"{upstream.base}/live.wav"}]}])
        page.goto(server + "/#/home")
        page.click(".card:has-text('테스트 방송')")
        wait_playing(page)
        page.locator(".player .out-btn").click()
        item = page.locator(".out-menu .out-cast .sub-item:has-text('E2E 리시버')")
        item.wait_for(timeout=10000)
        assert "RX-1" in item.inner_text()
        item.click()
        page.wait_for_selector(".toast:has-text('E2E 리시버(으)로 소리를 보냅니다')", timeout=10000)
        assert rx["actions"][:3] == ["Stop", "SetAVTransportURI", "Play"], rx
        assert page.evaluate("document.querySelector('.player video').muted") is True
        assert page.locator(".player .out-btn.on").count() == 1
        deadline = time.time() + 15
        while time.time() < deadline and not rx["got"] and "pull_error" not in rx:
            page.wait_for_timeout(200)
        assert rx["got"] >= 4000, rx                       # 리시버가 MP3를 받아 감
        # 리시버 소리 크기
        page.locator(".out-menu .out-cast-vol").wait_for(timeout=5000)
        page.wait_for_function("document.querySelector('.out-menu .out-cast-vol').value === '40'", timeout=5000)
        page.locator(".out-menu .out-cast-vol").fill("25")
        deadline = time.time() + 5
        while time.time() < deadline and rx["vol"] != 25:
            page.wait_for_timeout(100)
        assert rx["vol"] == 25
        # 멈추면 리시버도 멈춤
        js_modules(page)
        n = len(rx["actions"])
        page.evaluate("window._pl.video.pause()")
        deadline = time.time() + 5
        while time.time() < deadline and "Stop" not in rx["actions"][n:]:
            page.wait_for_timeout(100)
        assert "Stop" in rx["actions"][n:], rx
        page.evaluate("window._pl.stop()")
        assert page.locator(".player .out-btn.on").count() == 0
        assert page.evaluate("document.querySelector('.player video').muted") is False
        # 설정 > 공통 > 네트워크 리시버: [찾아보기]
        page.goto(server + "/#/settings?tab=general")
        card = page.locator(".cast-card")
        card.locator(".cast-find").wait_for(timeout=10000)
        assert f"127.0.0.1:{srv.server_port}/desc.xml" in card.locator(".cast-receivers").input_value()
        card.locator(".cast-find").click()
        card.locator(".cast-found .cloud-ok:has-text('E2E 리시버 (Fake RX-1)')").wait_for(timeout=10000)
    finally:
        srv.shutdown()


def test_open_in_vlc_and_m3u(page, server, upstream):
    """[소리 출력 장치] > VLC로 열기 (PC: 토큰 주소가 든 .m3u 파일 + 주소 창), 라이브 TV [VLC] -> 채널 M3U 받기"""
    import urllib.request
    set_sources(page, server, [{"type": "radio", "name": "E2E 라디오", "enabled": True,
                                "stations": [{"name": "테스트 방송", "url": f"{upstream.base}/live.wav"}]},
                               {"id": "tvx", "type": "iptv", "name": "E2E 편성", "enabled": True, "m3u": f"{upstream.base}/list.m3u"}])
    page.goto(server + "/#/home")
    page.click(".card:has-text('테스트 방송')")
    wait_playing(page)
    page.locator(".player .out-btn").click()
    with page.expect_download() as dl:
        page.locator(".out-menu .out-vlc").click()
    body = open(dl.value.path(), encoding="utf-8").read()
    assert body.startswith("#EXTM3U") and "테스트 방송" in body
    url = page.locator(".modal .ext-url").input_value()
    assert url in body
    if url.startswith(server):            # (중계로 튼 경우: 토큰 주소 - 쿠키 없이 열림)
        assert "xt=" in url
        with urllib.request.urlopen(url, timeout=10) as r:
            assert r.status == 200 and len(r.read(1000)) > 0
    assert page.evaluate("document.querySelector('.player video').paused")
    page.locator(".modal .icon-btn[title='닫기']").click()
    js_modules(page)
    page.evaluate("window._pl.stop()")
    # 라이브 TV: VLC용 M3U
    page.goto(server + "/#/live/tvx")
    page.locator(".ext-m3u").first.click()
    page.locator(".modal .ext-days").select_option("7")
    with page.expect_download() as dl:
        page.locator(".modal .ext-m3u-go").click()
    m3u = open(dl.value.path(), encoding="utf-8").read()
    assert m3u.startswith("#EXTM3U") and "뉴스 채널" in m3u and "tvg-name=" in m3u


def test_dvr_record_and_timeshift(page, server, upstream):
    """라이브 TV 녹화: 채널을 보다가 재생기 [녹화] -> 지금 녹화 -> 녹화 화면에서 녹화 중인 것을 처음부터(타임시프트) -> 멈추기 -> 보기·지우기"""
    if not upstream.ts_file:
        pytest.skip("ffmpeg 없음")
    set_sources(page, server, [{"id": "dv1", "type": "iptv", "vlc": True, "name": "E2E 녹화", "enabled": True,
                                "m3u": f"녹화채널 | {upstream.base}/stream/868"}])
    page.goto(server + "/#/live/dv1")
    page.locator(".ltv-ch:has-text('녹화채널')").click()
    wait_playing(page, timeout=30)
    rec_btn = page.locator(".player .rec-btn")
    rec_btn.wait_for(state="visible", timeout=5000)
    rec_btn.click()
    page.locator(".modal button:has-text('지금 녹화')").click()
    page.wait_for_selector(".player .rec-btn.on", timeout=10000)
    js_modules(page)
    page.evaluate("window._pl.stop()")

    # 녹화 화면은 사이드바가 아니라 IPTV 화면 위쪽 [녹화] 단추로 연다 (녹화 중이면 개수)
    assert page.locator("nav a[href='#/dvr']").count() == 0
    dvr_btn = page.locator(".page.live a.dvr-link").first
    page.wait_for_function("() => (document.querySelector('.page.live a.dvr-link .dvr-count') || {}).textContent === '● 1'", timeout=10000)
    dvr_btn.click()
    page.wait_for_url("**/#/dvr")
    assert page.locator(".dvr-page a.btn:has-text('편성표')").get_attribute("href") == "#/live/dv1"
    row = page.locator(".dvr-row.recording:has-text('녹화채널')")
    row.wait_for(timeout=10000)
    assert "● 녹화 중" in row.inner_text()
    # 첫 조각이 생기기 전에 눌러도 재생기가 기다렸다가 튼다 (녹화를 막 시작했을 때)
    row.locator("button:has-text('처음부터')").click()
    wait_playing(page, timeout=40)
    js_modules(page)
    assert page.evaluate("[window._pl.pb.kind, !!window._pl.pb.dvr, !!window._pl.pb.extend]") == ["hls", True, True]
    assert page.evaluate("window._pl.video.currentTime") < 20   # 처음부터
    # 받은 데까지 다 보면 더 받은 데까지 다시 불러 이어 본다 (extend: 지금 위치부터, 새 주소)
    nxt = page.evaluate("window._pl.pb.extend(0).then(n => n && [n.startTime, n.url !== window._pl.pb.url, !!n.extend])")
    assert nxt and nxt[0] < 1 and nxt[1] and nxt[2], nxt
    page.evaluate("window._pl.stop()")

    page.locator(".dvr-row.recording button:has-text('멈추기')").click()
    done = page.locator(".dvr-row.done:has-text('녹화채널')")
    done.wait_for(timeout=20000)
    assert done.locator("a[href$='/download']").count() == 1
    done.locator("button:has-text('보기')").click()
    wait_playing(page, timeout=30)
    assert page.evaluate("window._pl.pb.extend") is None   # 다 녹화한 것은 늘어나지 않는다
    page.evaluate("window._pl.stop()")
    page.once("dialog", lambda d: d.accept())
    done.locator("button[title='지우기']").click()
    page.wait_for_selector(".dvr-row.done", state="detached", timeout=10000)


def test_dvr_schedule_from_guide(page, server, upstream):
    """편성표에서 앞으로 할 프로그램을 누르면 녹화 예약 · 매회 녹화 (제목에 글자가 든 것을 알아서 예약) -> 칸에 표시, 녹화 화면에 목록"""
    set_sources(page, server, [{"id": "tvr", "type": "iptv", "name": "E2E 예약", "enabled": True, "m3u": f"{upstream.base}/list.m3u",
                                "epg": f"{upstream.base}/epg.xml"}])
    page.evaluate("localStorage.setItem('yp_live_view', JSON.stringify('tv'))")
    page.goto(server + "/#/live/tvr")
    page.wait_for_selector(".ltv-ch", timeout=15000)
    page.click(".ltv-ch:has-text('뉴스 채널')")
    nxt = page.locator(".ltv-next-list li:has-text('날씨와 생활')")
    nxt.wait_for(timeout=15000)
    nxt.click()
    dlg = page.locator(".modal")
    assert "날씨와 생활" in dlg.locator("h3").inner_text()
    dlg.locator("button:has-text('녹화 예약')").click()
    page.wait_for_selector(".modal", state="detached", timeout=5000)
    # 매회 녹화: "뉴스" -> 저녁 뉴스(앞으로)가 예약된다 (아침 뉴스는 지금 방송이라 예약하지 않음 - 지금 녹화는 따로)
    page.once("dialog", lambda d: d.accept("뉴스"))
    page.locator(".ltv-next-list li:has-text('저녁 뉴스')").click()
    page.locator(".modal button:has-text('매회 녹화')").click()
    page.wait_for_selector(".modal", state="detached", timeout=5000)
    page.goto(server + "/#/dvr")
    page.wait_for_selector(".dvr-row.scheduled", timeout=10000)
    titles = page.locator(".dvr-row.scheduled .dvr-title b").all_inner_texts()
    assert titles == ["날씨와 생활", "저녁 뉴스"], titles
    assert "매회 녹화" in page.locator(".dvr-row.scheduled:has-text('저녁 뉴스') .dvr-meta").inner_text()
    assert '"뉴스"' in page.locator(".dvr-row.rule").inner_text()
    # 편성표 보기에도 예약 표시
    page.evaluate("localStorage.setItem('yp_live_view', JSON.stringify('guide'))")
    page.goto(server + "/#/live/tvr")
    page.wait_for_selector(".guide-prog.has-rec:has-text('날씨와 생활')", timeout=15000)
    # 규칙을 지우면 아직 안 한 예약(저녁 뉴스)도 지운다
    page.goto(server + "/#/dvr")
    page.once("dialog", lambda d: d.accept())
    page.locator(".dvr-row.rule button[title^='규칙 지우기']").click()
    page.wait_for_selector(".dvr-row.rule", state="detached", timeout=5000)
    assert page.locator(".dvr-row.scheduled .dvr-title b").all_inner_texts() == ["날씨와 생활"]
