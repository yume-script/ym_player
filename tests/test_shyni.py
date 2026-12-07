"""Shyni 소스: 설정 정리, 이어 줄 주소, 로그인(Bearer)해서 중계, 재생 준비(티켓·HLS·자막), 보던 위치 (가짜 Shyni 서버)"""
import asyncio

import pytest
from aiohttp import web

from ym_player import auth, config_store, shyni


def test_settings_and_rules():
    with pytest.raises(ValueError):
        shyni.clean_settings({"url": "ftp://x", "username": "u"}, None)
    with pytest.raises(ValueError):
        shyni.clean_settings({"url": "https://shyni.example", "username": " "}, None)
    s = shyni.clean_settings({"url": "https://shyni.example/ ", "username": "me", "password": "pw"}, None)
    assert s == {"url": "https://shyni.example", "username": "me", "password": "pw", "verify_ssl": True, "play_mode": "auto", "hidden_libraries": [], "totp_secret": ""}
    assert shyni.clean_settings({"url": "http://a", "username": "u", "hidden_libraries": ["3", "x", " 12 ", 3]}, None)["hidden_libraries"] == ["3", "12"]
    assert shyni.library_of("libraries/12/movies") == "12" and shyni.library_of("libraries") == ""
    libs = [{"id": 28, "name": "최근 추가된 TV", "library_view_id": 28}, {"id": 2, "name": "방영 한국드라마", "library_view_id": 2},
            {"id": 30, "name": "최근 추가된 애니", "library_view_id": 31}]
    lay = {"sections": [{"title": "최근 추가된 TV", "library_view_ids": [28]}, {"title": "최근 추가된 애니", "library_view_ids": [31]},
                        {"title": "방영 한국드라마", "library_view_ids": [99]}]}
    assert shyni.home_feed_ids(libs, lay) == {"28", "30"} and shyni.home_feed_ids(libs, None) == set()
    # 사용자가 라이브러리를 홈에 올린 섹션 (이름·보기가 라이브러리와 같음): 섹션 종류를 알면 "최근 추가"(recent_…)만 홈 전용
    libs2 = libs + [{"id": 40, "name": "드라마 방영중", "library_view_id": 40}, {"id": 41, "name": "영화 더빙", "library_view_id": 41}]
    lay2 = {"sections": [{"id": 1, "title": "최근 추가된 TV", "library_view_ids": [28], "preset_key": "recent_episodes"},
                         {"id": 2, "title": "최근 추가된 애니", "library_view_ids": [31], "preset_key": "recent_episodes"},
                         {"id": 3, "title": "드라마 방영중", "library_view_ids": [40], "preset_key": "library"},
                         {"id": 4, "title": "영화 더빙", "library_view_ids": [41], "preset_key": None}]}
    assert shyni.home_feed_ids(libs2, lay2) == {"28", "30"}
    # 홈 구성에 종류가 없으면 홈 섹션 목록(home/sections)의 preset_key로 (id나 제목으로 맞춤)
    lay3 = {"sections": [{k: v for k, v in s.items() if k != "preset_key"} for s in lay2["sections"]]}
    assert shyni.home_feed_ids(libs2, lay3) == {"28", "30", "40", "41"}           # (종류를 모르면 예전처럼)
    assert shyni.home_feed_ids(libs2, lay3, {"sections": lay2["sections"]}) == {"28", "30"}
    assert shyni.hidden_ids({"hidden_libraries": ["28", "2"]}, {}, {"28"}) == {"2"}       # (홈 전용 보기는 막지 않음)
    kept = shyni.clean_settings({"url": "https://shyni.example", "username": "me", "password": "", "play_mode": "hls"}, s)
    assert kept["password"] == "pw" and kept["play_mode"] == "hls"
    assert shyni.clean_settings({"url": "http://a", "username": "u", "play_mode": "x"}, None)["play_mode"] == "auto"

    for ok in ("libraries", "libraries/1/movies", "libraries/1/movies/3019", "libraries/2/shows/6/episodes", "libraries/2/shows/6/seasons/7/episodes",
               "libraries/9/albums/3/tracks", "libraries/1/items/3019/primary_part", "home/sections", "continue-watching", "search",
               "stream/1533", "transcode/hls/ab-12/index.m3u8", "transcode/hls/ab-12/seg_00001.ts", "subtitles/1533", "subtitles/track/7.vtt",
               "media-assets/image", "image-proxy/local/ab12_cd.jpg", "api/metadata/discover/image", "libraries/2/items/5/local-extras/3/thumb"):
        assert shyni.allowed(ok), ok
    for bad in ("admin/library-views", "auth/login", "users", "libraries/1/movies/2/delete-preview", "libraries/1/trash", "settings/gdrive-stream/1",
                "transcode/1/hls", "stream-ticket/1", "playback/progress/x", "libraries/../admin", "backups", "image-proxy/local/a/b",
                "settings/image-proxy"):
        assert not shyni.allowed(bad), bad

    pl = "#EXTM3U\n#EXT-X-MAP:URI=\"/transcode/hls/s1/init.mp4?ticket=t\"\n/transcode/hls/s1/a.ts?ticket=t\nb.ts?ticket=t\nhttps://shyni.example/transcode/hls/s1/c.ts?ticket=t\n"
    assert shyni.rewrite_playlist(pl, "sx") == ("#EXTM3U\n#EXT-X-MAP:URI=\"/api/shyni/sx/transcode/hls/s1/init.mp4?ticket=t\"\n"
                                              "/api/shyni/sx/transcode/hls/s1/a.ts?ticket=t\nb.ts?ticket=t\n/api/shyni/sx/transcode/hls/s1/c.ts?ticket=t\n")
    assert shyni.ticket_of({"ticket": "T1", "expires_in": 60}) == "T1"
    assert shyni.ticket_of({"url": "/stream/5?ticket=T2&x=1"}) == "T2" and shyni.ticket_of({}) == ""
    assert shyni.hls_path({"playlist": "/transcode/hls/s9/index.m3u8"}, "T") == "/transcode/hls/s9/index.m3u8?ticket=T"
    assert shyni.hls_path({"session_id": "s9"}, "T") == "/transcode/hls/s9/index.m3u8?ticket=T"
    assert shyni.hls_path({"data": {"url": "https://h/transcode/hls/s9/master.m3u8?ticket=Z"}}, "T") == "/transcode/hls/s9/master.m3u8?ticket=Z"
    assert shyni.hls_path({"ok": True}, "T") == ""

    assert shyni.progress_body({"part_id": "5", "position_ms": 1200.7, "duration_ms": 9000, "library_view_id": 2, "state": "paused"}) == \
        {"part_id": 5, "position_ms": 1200, "duration_ms": 9000, "library_view_id": 2, "state": "paused"}
    for bad in ({}, {"part_id": "x"}, {"part_id": 1, "state": "deleted"}):
        with pytest.raises(ValueError):
            shyni.progress_body(bad)


@pytest.fixture
def data(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MP_USER", raising=False)
    monkeypatch.delenv("MP_PASSWORD", raising=False)
    monkeypatch.setenv("MP_UPDATE_CHECK", "0")
    auth._fails.clear()
    auth.create_user("boss", "secret1", "admin")
    return tmp_path


def test_config_hides_password(data):
    src = config_store._clean_source({"id": "sh", "type": "shyni", "url": "https://shyni.example", "username": "me", "password": "pw"}, None)
    assert src["name"] == "Shyni" and src["password"] == "pw"
    cfg = config_store.load()
    cfg["sources"] = [src]
    pub = config_store.public_config(cfg)["sources"][0]
    assert "password" not in pub and pub["has_password"] and pub["username"] == "me"
    with pytest.raises(ValueError):
        config_store._clean_source({"id": "sh2", "type": "shyni", "url": "", "username": "u"}, None)


def test_shyni_proxy_and_play(data):
    from aiohttp import CookieJar
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server
    video = bytes(range(256)) * 8
    st = {"logins": 0, "token": "", "progress": [], "tickets": [], "hls": []}

    async def login(request):
        b = await request.json()
        if b.get("username") != "me" or b.get("password") != "pw":
            return web.json_response({"detail": "Invalid username or password"}, status=401)
        st["logins"] += 1
        st["token"] = f"tok{st['logins']}"
        return web.json_response({"token": st["token"], "user_id": "u", "username": "me", "is_admin": False})

    def need(handler):
        async def wrapped(request):
            if request.headers.get("Authorization") != f"Bearer {st['token']}":
                return web.json_response({"detail": "Not authenticated"}, status=401)
            return await handler(request)
        return wrapped

    async def libraries(request):
        return web.json_response([{"id": 1, "name": "영화", "type": "movie", "library_view_id": 1},
                                  {"id": 2, "name": "드라마", "type": "tv", "library_view_id": 2},
                                  {"id": 28, "name": "최근 추가된 TV", "type": "tv", "library_view_id": 28}])

    async def layout(request):
        return web.json_response({"sections": [{"id": 2, "title": "최근 추가된 TV", "library_view_ids": [28], "items": []},
                                               {"id": 5, "title": "드라마", "library_view_ids": [], "items": []}]})

    async def movies(request):
        return web.json_response([{"id": 3019, "library_view_id": 1, "view_item_id": 64, "title": "영화 하나", "year": 2026,
                                   "thumb_url": "https://image.tmdb.org/a.jpg", "added_at": "2026-09-26T05:14:51+00:00"}])

    async def primary_part(request):
        if request.match_info["lib"] == "28":
            return web.json_response({"part_id": 1533, "metadata_item_id": 77, "library_view_id": 28, "view_item_id": 900, "library_section_id": 8})
        return web.json_response({"part_id": 1533, "metadata_item_id": int(request.match_info["item"]), "library_view_id": 1,
                                  "view_item_id": 64, "library_section_id": 2})

    async def ticket(request):
        st["tickets"].append(dict(request.query))
        q = request.query
        if q.get("library_view_id") and q.get("library_section_id"):        # (실제 Shyni 0.3.0-beta.14와 같게)
            return web.json_response({"detail": "library_view_id와 library_section_id를 함께 사용할 수 없습니다"}, status=400)
        if q.get("library_view_id") == "28":                                # (홈 전용 보기: 보기 id만 받는다고 치고)
            if q.get("view_item_id"):
                return web.json_response({"detail": "library_view_id와 library_section_id를 함께 사용할 수 없습니다"}, status=400)
            return web.json_response({"ticket": "TK28"})
        if q.get("library_view_id") != "1" or q.get("view_item_id") != "64":
            return web.json_response({"detail": "이 Library Section에서 재생 가능한 파트를 찾을 수 없습니다"}, status=404)
        return web.json_response({"ticket": "TK", "expires_in": 600})

    async def stream(request):          # 티켓으로 (Authorization 없이도)
        if request.query.get("ticket") != "TK":
            return web.Response(status=403)
        rng = request.headers.get("Range", "")
        if rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            a, b = int(a), int(b or len(video) - 1)
            return web.Response(status=206, body=video[a:b + 1], headers={"Content-Range": f"bytes {a}-{b}/{len(video)}", "Content-Type": "video/x-matroska"})
        return web.Response(body=video, content_type="video/x-matroska")

    async def hls_create(request):
        st["hls"].append(dict(request.query))
        if request.query.get("library_view_id") == "28" and request.query.get("view_item_id"):
            return web.json_response({"detail": "library_view_id와 library_section_id를 함께 사용할 수 없습니다"}, status=400)
        if st.get("hls_needs_view") and not request.query.get("library_view_id"):
            return web.json_response({"detail": "재생에는 View 문맥(library_view_id)이 필요합니다"}, status=400)
        return web.json_response({"session_id": "s1", "playlist": "/transcode/hls/s1/index.m3u8"})

    async def tticket(request):
        st.setdefault("ttickets", []).append(dict(request.query))
        if st.get("no_tticket"):
            return web.json_response({"detail": "Not Found"}, status=404)
        return web.json_response({"ticket": "TT", "expires_in": 600})

    async def hls_index(request):                   # 변환 재생목록은 변환 티켓으로 (원본 티켓은 403) - 변환 티켓이 없는 Shyni면 원본 티켓
        if request.query.get("ticket") != ("TK" if st.get("no_tticket") else "TT"):
            return web.Response(status=403)
        return web.Response(text="#EXTM3U\n#EXTINF:6,\nseg0.ts?ticket=TK\n/transcode/hls/s1/seg1.ts?ticket=TK\n", content_type="application/vnd.apple.mpegurl")

    async def subs(request):
        if not request.query.get("library_view_id"):
            return web.json_response({"detail": "재생에는 View 문맥(library_view_id)이 필요합니다"}, status=400)
        return web.json_response([{"id": 7, "language": "ko", "codec": "srt", "title": "한국어"}])

    async def progress(request):
        st["progress"].append(await request.json())
        return web.json_response({"ok": True})

    async def admin(request):
        return web.json_response({"secret": True})

    async def sections(request):
        return web.json_response({"sections": [
            {"id": 1, "title": "최근 추가된 영화", "library_view_ids": [1], "items": [{"library_view_id": 1, "title": "영화"}]},
            {"id": 2, "title": "최근 추가된 TV", "library_view_ids": [2], "items": [{"library_view_id": 2, "title": "드라마"}]},
            {"id": 3, "title": "섞인 것", "library_view_ids": [], "items": [{"library_view_id": 1, "title": "a"}, {"library_view_id": 2, "title": "b"}]}]})

    async def search(request):
        return web.json_response([{"library_id": 1, "library_view_id": 1, "title": "영화"}, {"library_id": 2, "library_view_id": 2, "title": "드라마"}])

    async def main():
        up = web.Application()
        up.router.add_post("/auth/login", login)
        up.router.add_get("/libraries", need(libraries))
        up.router.add_get("/libraries/1/movies", need(movies))
        up.router.add_get("/libraries/{lib}/items/{item}/primary_part", need(primary_part))
        up.router.add_post("/stream-ticket/{part}", need(ticket))
        up.router.add_get("/stream/1533", stream)
        up.router.add_post("/transcode/1533/hls", need(hls_create))
        up.router.add_get("/transcode/hls/s1/index.m3u8", hls_index)
        up.router.add_post("/playback/transcode-ticket/{part}", need(tticket))
        up.router.add_get("/subtitles/1533", need(subs))
        up.router.add_post("/playback/progress", need(progress))
        up.router.add_get("/admin/library-views", need(admin))
        up.router.add_get("/home/sections", need(sections))
        up.router.add_get("/home/layout", need(layout))
        up.router.add_get("/search", need(search))
        up.router.add_get("/libraries/2/shows", need(movies))
        upstream = TestServer(up)
        await upstream.start_server()
        base = f"http://127.0.0.1:{upstream.port}"
        cfg = config_store.load()
        cfg["sources"] = [config_store._clean_source({"id": "sh", "type": "shyni", "url": base, "username": "me", "password": "pw"}, None)]
        config_store.save(cfg)
        c = TestClient(TestServer(server.create_app(require_auth=True)), cookie_jar=CookieJar(unsafe=True))
        await c.start_server()
        try:
            assert (await c.get("/api/shyni/sh/libraries")).status in (401, 302, 403)        # YMPlayer 로그인 전
            await c.post("/api/auth/login", json={"username": "boss", "password": "secret1"})
            pub = (await (await c.get("/api/config")).json())["sources"][0]
            assert pub["type"] == "shyni" and "password" not in pub and pub["has_password"]

            libs = await (await c.get("/api/shyni/sh/libraries")).json()
            assert [x["name"] for x in libs] == ["영화", "드라마", "최근 추가된 TV"] and st["logins"] == 1
            # 홈 전용 보기 (같은 이름의 홈 섹션이 쓰는 보기) 표시 - 이름만 같은 "드라마"(섹션이 그 보기를 안 씀)는 아님
            assert [x.get("home_feed", False) for x in libs] == [False, False, True]
            assert (await (await c.get("/api/shyni/sh/libraries/1/movies")).json())[0]["title"] == "영화 하나"
            assert st["logins"] == 1                                                     # 로그인은 한 번
            st["token"] = "expired"                                                      # 토큰이 풀리면 다시 로그인
            assert (await c.get("/api/shyni/sh/libraries")).status == 200 and st["logins"] == 2
            assert (await c.get("/api/shyni/sh/admin/library-views")).status == 404       # 이어 주지 않는 주소
            assert (await c.get("/api/shyni/nope/libraries")).status == 404

            # 재생 준비: 원본 (보기 문맥을 붙여 티켓) -> 이 서버를 거친 주소, 자막
            p = await (await c.post("/api/shyni/sh/play", json={"lib": 1, "item": 3019})).json()
            assert p["success"] and p["kind"] == "direct" and p["url"] == "/api/shyni/sh/stream/1533?ticket=TK"
            assert "library_section_id" not in st["tickets"][-1]                    # (보기 문맥과 Section을 함께 주면 Shyni가 400)
            assert p["part_id"] == 1533 and p["library_view_id"] == 1 and p["view_item_id"] == 64 and p["metadata_item_id"] == 3019
            assert p["subtitles"] == [{"id": "7", "label": "한국어 · srt", "lang": "ko", "url": "/api/shyni/sh/subtitles/track/7.vtt?ticket=TK"}]
            r = await c.get(p["url"], headers={"Range": "bytes=5-14"})
            assert r.status == 206 and await r.read() == video[5:15] and r.headers["Content-Range"] == f"bytes 5-14/{len(video)}"
            # Shyni 변환 (HLS) -> 재생목록 주소도 중계로
            h = await (await c.post("/api/shyni/sh/play", json={"lib": 1, "item": 3019, "mode": "hls", "start_ms": 60000})).json()
            assert h["kind"] == "hls" and h["url"] == "/api/shyni/sh/transcode/hls/s1/index.m3u8?ticket=TT"
            assert st["ttickets"][-1]["mode"] == "audio" and "library_section_id" not in st["ttickets"][-1]
            assert st["hls"][-1]["start_ms"] == "60000" and st["hls"][-1]["mode"] == "audio"
            r = await c.get(h["url"])
            assert "mpegurl" in r.headers["Content-Type"]
            assert (await r.text()) == "#EXTM3U\n#EXTINF:6,\nseg0.ts?ticket=TK\n/api/shyni/sh/transcode/hls/s1/seg1.ts?ticket=TK\n"
            r = await c.get(h["url"].replace("TT", "TK"))
            assert r.status == 403                                                       # (원본 티켓으로는 막힘)
            st["no_tticket"] = True                                                      # 변환 티켓이 없는 Shyni: 원본 티켓으로
            h2 = await (await c.post("/api/shyni/sh/play", json={"lib": 1, "item": 3019, "mode": "hls"})).json()
            assert h2["url"].endswith("?ticket=TK") and (await c.get(h2["url"])).status == 200
            st["no_tticket"] = False
            assert (await c.post("/api/shyni/sh/play", json={"lib": "x"})).status == 400
            # 보기 문맥을 거절하는 보기(홈 전용 등)면 다른 문맥으로 다시 - 원본·HLS 모두
            for mode in ("direct", "hls"):
                f = await (await c.post("/api/shyni/sh/play", json={"lib": 28, "item": 77, "mode": mode})).json()
                assert f["success"] and ("TK28" if mode == "direct" else "TT") in f["url"], f
            assert st["tickets"][-1] == {"library_view_id": "28"}
            # 변환 세션이 보기 문맥을 요구하면 티켓이 받아들인 문맥으로 (홈 전용 보기는 보기 id만)
            st["hls_needs_view"] = True
            f = await (await c.post("/api/shyni/sh/play", json={"lib": 28, "item": 77, "mode": "hls"})).json()
            assert f["success"] and f["kind"] == "hls" and st["hls"][-1]["library_view_id"] == "28" and "view_item_id" not in st["hls"][-1]
            f = await (await c.post("/api/shyni/sh/play", json={"lib": 1, "item": 3019, "mode": "hls"})).json()
            assert f["success"] and st["hls"][-1]["view_item_id"] == "64"
            st["hls_needs_view"] = False

            assert (await (await c.post("/api/shyni/sh/progress", json={"part_id": 1533, "position_ms": 30000, "duration_ms": 6560000,
                                                                       "metadata_item_id": 3019, "library_view_id": 1, "state": "playing"})).json())["success"]
            assert st["progress"][-1] == {"part_id": 1533, "position_ms": 30000, "duration_ms": 6560000, "metadata_item_id": 3019,
                                          "library_view_id": 1, "state": "playing"}
            assert (await c.post("/api/shyni/sh/progress", json={"nope": 1})).status == 400

            # 연결 확인 (비밀번호를 비우면 저장된 것, 틀리면 알려 준다)
            t = await (await c.post("/api/admin/shyni/test", json={"id": "sh", "url": base, "username": "me", "password": ""})).json()
            assert t["success"] and t["libraries"] == 3 and t["kinds"] == {"movie": 1, "tv": 2}
            assert [x["home_feed"] for x in t["list"]] == [False, False, True]
            r = await c.post("/api/admin/shyni/test", json={"url": base, "username": "me", "password": "wrong"})
            assert r.status == 400 and "Invalid username" in (await r.json())["error"]
            assert [x["id"] for x in t["list"]] == ["1", "2", "28"] and t["list"][1]["name"] == "드라마"

            # 가져오지 않을 라이브러리 (Plex처럼): 목록·홈·검색에서 빠지고, 주소로 직접 불러도 막는다
            cfg = config_store.load()
            cfg["sources"] = [config_store._clean_source({**cfg["sources"][0], "hidden_libraries": ["2"]}, cfg["sources"][0])]
            config_store.save(cfg)
            assert [x["id"] for x in await (await c.get("/api/shyni/sh/libraries")).json()] == [1, 28]
            assert (await c.get("/api/shyni/sh/libraries/2/shows")).status == 403
            assert (await c.get("/api/shyni/sh/libraries/1/movies")).status == 200
            assert (await c.post("/api/shyni/sh/play", json={"lib": 2, "item": 5})).status == 403
            secs = (await (await c.get("/api/shyni/sh/home/sections")).json())["sections"]
            assert [s["title"] for s in secs] == ["최근 추가된 영화", "섞인 것"] and [x["title"] for x in secs[1]["items"]] == ["a"]
            assert [x["title"] for x in await (await c.get("/api/shyni/sh/search?q=x")).json()] == ["영화"]
            pub = (await (await c.get("/api/config")).json())["sources"][0]
            assert pub["hidden_libraries"] == ["2"]
            t = await (await c.post("/api/admin/shyni/test", json={"id": "sh", "url": base, "username": "me", "password": ""})).json()
            assert [x["id"] for x in t["list"]] == ["1", "2", "28"]                 # (고르는 화면에는 끈 것도 보여야)
            # 설정 > 상태
            s = await (await c.get("/api/admin/status")).json()
            row = next(x for x in s["sources"] if x["id"] == "sh")
            assert row["ok"] and "라이브러리 3개" in row["detail"]
        finally:
            await c.close()
            await upstream.close()

    asyncio.run(main())


def test_totp_and_secret():
    # RFC 6238 부록 B (SHA1, 비밀 "12345678901234567890")
    sec = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert shyni.totp(sec, at=59, digits=8) == "94287082" and shyni.totp(sec, at=1111111109, digits=8) == "07081804"
    assert shyni.totp(sec, at=59) == "287082"
    assert shyni.norm_secret("jbsw y3dp-ehpk 3pxp") == "JBSWY3DPEHPK3PXP"
    assert shyni.norm_secret("otpauth://totp/Shyni:me?secret=JBSWY3DPEHPK3PXP&issuer=Shyni") == "JBSWY3DPEHPK3PXP"
    assert shyni.norm_secret("not a key 1890") == "" and shyni.norm_secret("") == ""
    with pytest.raises(ValueError):
        shyni.clean_settings({"url": "http://a", "username": "u", "totp_secret": "!!!"}, None)
    old = {"url": "http://a", "username": "u", "password": "p", "totp_secret": "JBSWY3DPEHPK3PXP", "session_token": "S", "trust_cookies": {"t": "1"}}
    kept = shyni.clean_settings({"url": "http://a", "username": "u", "session_token": "HACK"}, old)
    assert kept["totp_secret"] == "JBSWY3DPEHPK3PXP" and kept["session_token"] == "S" and kept["trust_cookies"] == {"t": "1"}
    moved = shyni.clean_settings({"url": "http://b", "username": "u"}, old)            # 주소가 바뀌면 유지하던 로그인은 버림
    assert "session_token" not in moved and "trust_cookies" not in moved
    assert shyni.clean_settings({"url": "http://a", "username": "u", "totp_secret_clear": True}, old)["totp_secret"] == ""


def test_two_factor_login(data):
    """2단계 인증 계정: 코드를 한 번 넣으면 "이 기기 신뢰"로 로그인해 세션·쿠키를 설정에 저장 -> 세션이 풀려도 쿠키로 코드 없이 다시 로그인.
    TOTP 비밀 키를 저장해 두면 코드를 스스로 만든다"""
    from aiohttp import CookieJar
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server
    SECRET = "JBSWY3DPEHPK3PXP"
    st = {"tokens": set(), "logins": 0, "totp": []}

    async def login(request):
        b = await request.json()
        if b.get("username") != "two" or b.get("password") != "pw":
            return web.json_response({"detail": "Invalid username or password"}, status=401)
        if request.cookies.get("shyni_trusted") == "dev1":                  # 신뢰한 기기면 코드 없이
            st["logins"] += 1
            tok = f"t{st['logins']}"
            st["tokens"].add(tok)
            return web.json_response({"token": tok})
        return web.json_response({"challenge_token": "CH", "totp_required": True})

    async def login_totp(request):
        b = await request.json()
        st["totp"].append(b)
        if b.get("challenge_token") != "CH" or b.get("code") not in ("123456", shyni.totp(SECRET)):
            return web.json_response({"detail": "Invalid code"}, status=401)
        st["logins"] += 1
        tok = f"t{st['logins']}"
        st["tokens"].add(tok)
        resp = web.json_response({"token": tok})
        if b.get("trust_device"):
            resp.set_cookie("shyni_trusted", "dev1")
        return resp

    async def libraries(request):
        if request.headers.get("Authorization", "")[7:] not in st["tokens"]:
            return web.json_response({"detail": "Not authenticated"}, status=401)
        return web.json_response([{"id": 1, "name": "영화", "type": "movie", "library_view_id": 1}])

    async def main():
        up = web.Application()
        up.router.add_post("/auth/login", login)
        up.router.add_post("/auth/login/totp", login_totp)
        up.router.add_get("/libraries", libraries)
        up.router.add_get("/home/layout", lambda r: web.json_response({"sections": []}))
        up.router.add_get("/server/info", lambda r: web.json_response({"version": "x"}))
        upstream = TestServer(up)
        await upstream.start_server()
        base = f"http://127.0.0.1:{upstream.port}"
        cfg = config_store.load()
        cfg["sources"] = [config_store._clean_source({"id": "s2", "type": "shyni", "url": base, "username": "two", "password": "pw"}, None),
                          config_store._clean_source({"id": "s3", "type": "shyni", "url": base, "username": "two", "password": "pw",
                                                      "totp_secret": SECRET}, None)]
        config_store.save(cfg)
        c = TestClient(TestServer(server.create_app(require_auth=True)), cookie_jar=CookieJar(unsafe=True))
        await c.start_server()
        try:
            await c.post("/api/auth/login", json={"username": "boss", "password": "secret1"})
            r = await c.get("/api/shyni/s2/libraries")
            assert r.status == 502 and "2단계 인증 코드가 필요" in (await r.json())["error"]
            body = {"id": "s2", "url": base, "username": "two", "password": ""}
            r = await c.post("/api/admin/shyni/test", json=body)
            j = await r.json()
            assert r.status == 400 and j["need_code"] and j["saved"]
            assert (await c.post("/api/admin/shyni/test", json={**body, "totp_code": "12ab"})).status == 400
            assert (await c.post("/api/admin/shyni/test", json={**body, "totp_code": "000000"})).status == 400    # 틀린 코드
            j = await (await c.post("/api/admin/shyni/test", json={**body, "totp_code": "123 456"})).json()
            assert j["success"] and j["libraries"] == 1 and st["totp"][-1]["trust_device"] is True
            saved = config_store.get_source(config_store.load(), "s2")
            assert saved["session_token"] in st["tokens"] and saved["trust_cookies"] == {"shyni_trusted": "dev1"}
            pub = next(s for s in (await (await c.get("/api/config")).json())["sources"] if s["id"] == "s2")
            assert pub["has_session"] and "session_token" not in pub and "trust_cookies" not in pub and not pub["has_totp_secret"]
            assert (await c.get("/api/shyni/s2/libraries")).status == 200
            # 세션이 풀리면(Shyni에서 로그아웃 등) 신뢰 기기 쿠키로 코드 없이 다시 로그인하고 새 세션을 저장
            st["tokens"].clear()
            n = len(st["totp"])
            assert (await c.get("/api/shyni/s2/libraries")).status == 200 and len(st["totp"]) == n
            assert config_store.get_source(config_store.load(), "s2")["session_token"] in st["tokens"]
            # 다시 켠 서버(새 연결)도 저장해 둔 세션으로 바로
            c2 = TestClient(TestServer(server.create_app(require_auth=True)), cookie_jar=CookieJar(unsafe=True))
            await c2.start_server()
            try:
                await c2.post("/api/auth/login", json={"username": "boss", "password": "secret1"})
                logins = st["logins"]
                assert (await c2.get("/api/shyni/s2/libraries")).status == 200 and st["logins"] == logins
            finally:
                await c2.close()
            # 설정을 저장해도(브라우저는 세션을 모름) 유지
            cfg = config_store.load()
            src2 = cfg["sources"][0]
            cfg["sources"][0] = config_store._clean_source({k: v for k, v in src2.items() if k not in ("session_token", "trust_cookies")}, src2)
            assert cfg["sources"][0]["session_token"] == src2["session_token"]
            # TOTP 비밀 키를 저장해 둔 소스는 코드를 스스로 만들어 처음부터 된다
            assert (await c.get("/api/shyni/s3/libraries")).status == 200
            assert st["totp"][-1]["code"] == shyni.totp(SECRET) and st["totp"][-1]["trust_device"] is True
        finally:
            await c.close()
            await upstream.close()

    asyncio.run(main())
