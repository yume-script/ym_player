"""웨이브 라이브 (wavve.py + 내장 라이브): 웨이브 계정으로 로그인해 채널 목록·방송 주소, DRM 채널은 재생하지 않고 웨이브 사이트로"""
import asyncio
import base64
import json
import time
from urllib.parse import unquote

import pytest

from ym_player import config_store, wavve


def test_parse_channels_and_stream():
    data = {"list": [
        {"channelid": "C3546", "channelname": "KBS DRAMA", "channelimage": "img.wavve.com/c.png",
         "list": [{"title": "슈퍼맨이 돌아왔다", "starttime": "2000-01-01 00:00", "endtime": "2999-01-01 00:00"}]},
        {"channelid": "C3546", "channelname": "중복"}, {"channelid": "", "channelname": "빈 id"},
        {"channelid": "K07", "channelname": "KBS 1라디오"}]}
    chans = wavve.parse_channels(data)
    assert [c["id"] for c in chans] == ["C3546", "K07"]
    assert chans[0]["logo"] == "https://img.wavve.com/c.png" and chans[0]["program"] == "슈퍼맨이 돌아왔다"
    assert chans[0]["web_url"] == "https://www.wavve.com/player/live?channelid=C3546" and chans[1]["radio"]
    assert wavve.parse_stream({"play_info": {"hls": "https://cdn/x.m3u8"}}) == ("https://cdn/x.m3u8", "")
    assert wavve.parse_stream({"playurl": "https://cdn/y.m3u8", "awscookie": "CloudFront-Policy=a", "drm": ""}) == ("https://cdn/y.m3u8", "CloudFront-Policy=a")
    with pytest.raises(wavve.DrmProtected):
        wavve.parse_stream({"playurl": "https://cdn/z.mpd", "drm": {"drmhost": "x"}})
    with pytest.raises(wavve.DrmProtected):
        wavve.parse_stream({"play_info": {"dash": "https://cdn/z.mpd", "drm": "widevine"}})
    with pytest.raises(wavve.WavveError, match="이용권"):
        wavve.parse_stream({"message": "권한 없음"})
    with pytest.raises(wavve.WavveError, match="미리보기"):
        wavve.parse_stream({"playurl": "https://cdn/preview/a.m3u8"})
    # 만료 시각(CloudFront Policy·Expires)이 보이면 그 1분 전까지 기억
    pol = base64.b64encode(json.dumps({"Statement": [{"Condition": {"DateLessThan": {"AWS:EpochTime": int(time.time()) + 3600}}}]}).encode()).decode()
    pol = pol.replace("+", "-").replace("=", "_").replace("/", "~")
    assert 3400 < wavve.url_ttl(f"https://cdn/a.m3u8?Policy={pol}&Signature=x", 120) <= 3540
    assert 3400 < wavve.url_ttl(f"https://cdn/a.m3u8?Expires={int(time.time()) + 3600}", 120) <= 3540
    assert wavve.url_ttl("https://cdn/a.m3u8", 120) == 120


def test_wavve_settings():
    src = config_store._clean_source({"type": "iptv", "live": ["wavve"], "wavve_id": " me@x.kr ", "wavve_password": "pw1"}, None)
    assert src["live"] == ["wavve"] and src["wavve_id"] == "me@x.kr" and src["wavve_password"] == "pw1"
    again = config_store._clean_source({**src, "wavve_password": ""}, src)   # 빈 칸으로 저장 -> 기존 비밀번호
    assert again["wavve_password"] == "pw1"
    pub = config_store.public_config({"sources": [again]})["sources"][0]
    assert "wavve_password" not in pub and pub["has_wavve_password"] and pub["wavve_id"] == "me@x.kr"
    with pytest.raises(ValueError, match="웨이브 아이디"):
        config_store._clean_source({"type": "iptv", "live": ["wavve"]}, None)
    with pytest.raises(ValueError, match="웨이브 비밀번호"):
        config_store._clean_source({"type": "iptv", "live": ["wavve"], "wavve_id": "me"}, None)


def test_server_wavve_live(monkeypatch, tmp_path):
    """웨이브를 켜면: 로그인 -> 채널 목록에 들어가고, 재생목록·조각은 서버가 웨이브 쿠키를 실어 중계, DRM 채널은 409 + 웨이브 주소"""
    pytest.importorskip("aiohttp")
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(server, "WARM_DELAY_SEC", 3600)
    seen = {"logins": 0, "streams": 0}
    COOKIE = "CloudFront-Policy=pol1; CloudFront-Signature=sig1"

    async def login(request):
        seen["logins"] += 1
        body = await request.json()
        if body.get("id") != "me" or body.get("password") != "pw1":
            return web.json_response({"message": "아이디 또는 비밀번호가 일치하지 않습니다."}, status=550)
        return web.json_response({"credential": "CRED1"})

    async def epgs(request):
        assert request.headers.get("wavve-credential") == "CRED1" and request.query.get("apikey")
        return web.json_response({"list": [
            {"channelid": "C3546", "channelname": "KBS DRAMA", "channelimage": "img/c.png", "list": [{"title": "드라마"}]},
            {"channelid": "C9999", "channelname": "DRM 영화", "channelimage": ""}]})

    async def streaming(request):
        seen["streams"] += 1
        q = request.query
        assert q["contenttype"] == "live" and q["credential"] == "CRED1"
        if q["contentid"] == "C9999":
            return web.json_response({"playurl": "https://cdn/x.mpd", "drm": {"drmhost": "lic"}})
        base = f"{request.scheme}://{request.host}"
        return web.json_response({"playurl": f"{base}/hls/master.m3u8", "awscookie": COOKIE, "drm": ""})

    def need_cookie(request):
        if request.headers.get("Cookie") != COOKIE:
            raise web.HTTPForbidden()

    async def master(request):
        need_cookie(request)
        return web.Response(text="#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n720/index.m3u8\n", content_type="application/vnd.apple.mpegurl")

    async def media(request):
        need_cookie(request)
        return web.Response(text="#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nseg1.ts\n", content_type="application/vnd.apple.mpegurl")

    async def seg(request):
        need_cookie(request)
        return web.Response(body=b"TSDATA", content_type="video/mp2t")

    async def run():
        origin = web.Application()
        origin.router.add_post("/login", login)
        origin.router.add_get("/live/epgs", epgs)
        origin.router.add_get("/streaming", streaming)
        origin.router.add_get("/hls/master.m3u8", master)
        origin.router.add_get("/hls/720/index.m3u8", media)
        origin.router.add_get("/hls/720/seg1.ts", seg)
        osrv = TestServer(origin)
        await osrv.start_server()
        monkeypatch.setattr(wavve, "API", str(osrv.make_url("")).rstrip("/"))
        cfg = config_store.load()
        config_store.replace_sources(cfg, [{"id": "wv", "type": "iptv", "name": "웨이브", "live": ["wavve"], "wavve_id": "me", "wavve_password": "pw1"}])
        config_store.save(cfg)
        c = TestClient(TestServer(server.create_app(require_auth=False)))
        await c.start_server()
        try:
            d = await (await c.get("/api/iptv/wv/channels")).json()
            chans = {x["name"]: x for x in d["channels"]}
            ch = chans["KBS DRAMA"]
            assert ch["url"] == "/api/iptv/wv/live/wavve/C3546" and ch["group"] == "웨이브 라이브" and ch["logo"] == "https://img/c.png"
            assert ch["web_url"].endswith("channelid=C3546") and "drm" not in ch and seen["logins"] == 1
            # 마스터 -> 이 서버의 고정 주소, 하위 재생목록의 조각 -> /api/stream (웨이브 쿠키 실어서)
            text = await (await c.get(ch["url"])).text()
            assert "/api/iptv/wv/live/wavve/C3546/v/0.m3u8" in text, text
            r = await c.get("/api/iptv/wv/live/wavve/C3546/v/0.m3u8")
            segs = [x for x in (await r.text()).splitlines() if x and not x.startswith("#")]
            assert r.status == 200 and len(segs) == 1 and "ck=" in segs[0] and "seg1.ts" in unquote(segs[0])
            r = await c.get(segs[0])
            assert r.status == 200 and await r.read() == b"TSDATA"
            assert seen["logins"] == 1   # 로그인 토큰은 기억
            # DRM 채널: 재생하지 않고 409 + 웨이브 사이트 주소, 다음 목록부터는 drm 표시
            r = await c.get("/api/iptv/wv/live/wavve/C9999")
            j = await r.json()
            assert r.status == 409 and j["drm"] and j["web_url"].endswith("channelid=C9999") and "DRM" in j["error"]
            d = await (await c.get("/api/iptv/wv/channels", params={"refresh": "1"})).json()
            assert {x["name"]: x for x in d["channels"]}["DRM 영화"].get("drm") is True
            # 비밀번호가 틀리면 채널 목록에 로그인 실패가 보인다 (비밀번호는 안 보임)
            cfg = config_store.load()
            config_store.replace_sources(cfg, [{"id": "wv2", "type": "iptv", "name": "틀림", "live": ["wavve"], "wavve_id": "me", "wavve_password": "bad-pw"}])
            config_store.save(cfg)
            r = await c.get("/api/iptv/wv2/channels")
            j = await r.json()
            assert "로그인 실패" in json.dumps(j, ensure_ascii=False) and "bad-pw" not in json.dumps(j, ensure_ascii=False), j
        finally:
            await c.close()
            await osrv.close()
    asyncio.run(run())
