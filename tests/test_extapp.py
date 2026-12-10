"""VLC 등 외부 앱으로 열기 - 재생 토큰(?xt=)의 범위·만료·비밀번호 변경, 재생목록 안 주소에 토큰 붙이기, VLC용 M3U"""
import asyncio
import re

import pytest

from ym_player import auth, config_store

pytest.importorskip("aiohttp")


@pytest.fixture
def data(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MP_USER", raising=False)
    monkeypatch.delenv("MP_PASSWORD", raising=False)
    auth._fails.clear()
    return tmp_path


def test_ext_token_scope_expiry_password(data):
    auth.create_user("kim", "kimpass", "user")
    u = auth.find_user("kim")
    t = auth.make_ext_token(u, ["/api/iptv/tv/", "/api/stream"], 60)
    assert auth.user_from_ext_token(t, "/api/iptv/tv/live/kbs/11")["username"] == "kim"
    assert auth.user_from_ext_token(t, "/api/stream")
    assert auth.user_from_ext_token(t, "/api/stream/x") is None          # (끝에 /가 없으면 그 경로만)
    assert auth.user_from_ext_token(t, "/api/iptv/tv2/x") is None
    assert auth.user_from_ext_token(t, "/api/config") is None
    assert auth.user_from_token(t) is None                                # 재생 토큰은 로그인 쿠키가 아니다
    assert auth.user_from_ext_token(auth.make_token(u), "/api/stream") is None
    assert auth.user_from_ext_token(auth.make_ext_token(u, ["/api/stream"], -1), "/api/stream") is None   # 만료
    assert auth.user_from_ext_token(t[:-3] + "abc", "/api/stream") is None                               # 서명
    auth.update_user("kim", password="newpass1", acting="kim")
    assert auth.user_from_ext_token(t, "/api/stream") is None             # 비밀번호를 바꾸면 막힘


def test_ext_scopes_and_vlc_m3u():
    from ym_player import server
    assert server.ext_scopes_for("/api/iptv/tv/live/kbs/11") == ["/api/iptv/tv/live/kbs/11", "/api/stream", "/api/iptv/tv/live/kbs/"]
    assert server.ext_scopes_for("/api/stream?url=x") == ["/api/stream", "/api/stream"]    # (/api/ 전체가 되면 안 됨)
    assert server.ext_scopes_for("/api/tg/s1") == ["/api/tg/s1", "/api/stream"]
    for bad in ("/api/admin/users", "/api/config", "/api/ext/token", "http://x/y", "/static/a", "/api/iptv/../admin/x"):
        with pytest.raises(ValueError):
            server.ext_scopes_for(bad)
    chans = [
        {"name": "KBS1", "tvg_id": "KBS1", "logo": "/static/k.png", "group": "지상파", "chno": "9", "url": "/api/iptv/tv/live/kbs/11"},
        {"name": "중계", "url": "http://o/r.m3u8", "relay": True, "ua": "UA/1"},
        {"name": "직접", "url": "http://o/d.m3u8", "ua": "UA/2", "referer": "http://ref/"},
        {"name": "DRM", "url": "/api/iptv/tv/live/wavve/x", "drm": True},
        {"name": "티빙", "url": "https://tving", "web_only": True},
        {"name": "유니캐스트", "url": "udp://@10.0.0.1:1"},
        {"name": 'A "B"\nC', "url": "http://o/q.m3u8"},
    ]
    text = server.vlc_m3u(chans, "https://h", "TOK", "tv", "https://h/api/epg/xmltv.xml?xt=TOK")
    lines = text.splitlines()
    assert lines[0] == '#EXTM3U url-tvg="https://h/api/epg/xmltv.xml?xt=TOK"'
    assert lines[1] == '#EXTINF:-1 tvg-id="KBS1" tvg-name="KBS1" tvg-logo="https://h/static/k.png" tvg-chno="9" group-title="지상파",KBS1'
    assert lines[2] == "https://h/api/iptv/tv/live/kbs/11?xt=TOK"
    assert lines[4] == "https://h/api/stream?url=http%3A%2F%2Fo%2Fr.m3u8&ua=UA%2F1&xt=TOK"
    assert lines[6:9] == ["#EXTVLCOPT:http-user-agent=UA/2", "#EXTVLCOPT:http-referrer=http://ref/", "http://o/d.m3u8"]
    assert "DRM" not in text and "티빙" not in text and "유니캐스트" not in text
    assert "tvg-name=\"A 'B' C\"" in text and ",A \"B\" C" in text


def test_ext_play_flow(data):
    """가짜 원본 HLS를 중계로: 토큰 주소는 쿠키 없이 열리고, 재생목록 안의 주소에도 토큰이 붙는다. 범위 밖·쓰기는 막힘.
    VLC용 M3U는 로그인해야 받고, 그 토큰으로 새 토큰은 못 만든다"""
    from aiohttp import CookieJar, web
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    async def master(request):
        return web.Response(text="#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"key.bin\"\n#EXTINF:6,\nseg1.ts\n",
                            content_type="application/vnd.apple.mpegurl")

    async def seg(request):
        return web.Response(body=b"\x47" * 376, content_type="video/mp2t")

    async def main():
        origin = web.Application()
        origin.router.add_get("/live/index.m3u8", master)
        origin.router.add_get("/live/seg1.ts", seg)
        origin.router.add_get("/live/key.bin", seg)
        osrv = TestServer(origin)
        await osrv.start_server()
        obase = str(osrv.make_url("")).rstrip("/")
        auth.create_user("kim", "kimpass", "admin")
        cfg = config_store.load()
        config_store.replace_sources(cfg, [{"id": "tv", "type": "iptv", "name": "내 TV",
                                            "m3u_text": f"#EXTM3U\n#EXTINF:-1 tvg-id=\"n1\",뉴스\n{obase}/live/index.m3u8\n"
                                                        "#EXTINF:-1,멀티\nudp://@239.1.1.1:5000\n"}])
        config_store.save(cfg)
        app = server.create_app(require_auth=True)
        c = TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True))
        anon = TestClient(TestServer(app))
        await c.start_server()
        await anon.start_server()
        try:
            assert (await c.post("/api/auth/login", json={"username": "kim", "password": "kimpass"})).status == 200
            # [VLC로 열기]: 중계 주소에 재생 토큰
            path = f"/api/stream?url={obase}/live/index.m3u8"
            r = await c.post("/api/ext/token?base=http://ymp.lan:8899", json={"path": path})
            body = await r.json()
            assert r.status == 200 and body["hours"] == 12 and body["url"].startswith("http://ymp.lan:8899/api/stream?url=")
            xt = re.search(r"[?&]xt=([^&]+)", body["url"]).group(1)
            assert (await c.post("/api/ext/token", json={"path": "/api/admin/users"})).status == 400
            assert (await c.post("/api/ext/token", data=b"not json")).status == 400   # 본문이 틀려도 500이 아니라 400
            assert (await c.post("/api/ext/token", json=["x"])).status == 400
            # 쿠키 없는 앱(anon)
            assert (await anon.get(path)).status == 401
            r = await anon.get(path + f"&xt={xt}")
            text = await r.text()
            assert r.status == 200, text
            urls = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
            assert len(urls) == 1 and urls[0].startswith("/api/stream?url=") and urls[0].endswith(f"&xt={xt}")
            key = re.search(r'URI="([^"]+)"', text).group(1)
            assert key.endswith(f"&xt={xt}")
            r = await anon.get(urls[0])
            assert r.status == 200 and (await r.read())[:1] == b"\x47"
            assert (await anon.get(f"/api/config?xt={xt}")).status == 401           # 범위 밖
            assert (await anon.post(f"/api/stream?url=x&xt={xt}")).status in (401, 405)   # 쓰기 안 됨
            # VLC용 M3U (로그인)
            r = await c.get("/api/iptv/tv/vlc.m3u?days=7&base=http://ymp.lan:8899")
            m3u = await r.text()
            assert r.status == 200 and "attachment" in r.headers["Content-Disposition"]
            assert f"{obase}/live/index.m3u8" in m3u                                    # 원본 주소는 그대로
            mc = next(ln for ln in m3u.splitlines() if "/mcast/" in ln)
            assert mc.startswith("http://ymp.lan:8899/api/iptv/tv/mcast/") and "xt=" in mc
            mxt = mc.split("xt=", 1)[1]
            assert (await anon.get(f"/api/iptv/tv/channels?xt={mxt}")).status == 200    # 이 소스 안
            assert (await anon.get(f"/api/iptv/tv/vlc.m3u?xt={mxt}")).status == 403     # 토큰으로 새 토큰은 안 됨
            assert (await anon.get("/api/iptv/tv/vlc.m3u")).status == 401
        finally:
            await c.close()
            await anon.close()
            await osrv.close()
    asyncio.run(main())
