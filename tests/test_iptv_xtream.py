"""아이디·비밀번호로 보는 IPTV (Xtream Codes 방식): 서버 주소 + 아이디 + 비밀번호 -> get.php(채널)·xmltv.php(편성표)"""
import asyncio
import time

import pytest

from ym_player import config_store, iptv


def test_xtream_urls_and_settings():
    src = config_store._clean_source({"type": "iptv", "name": "유료", "xc_url": " http://panel.example:8080/ ",
                                      "username": " me ", "password": "p@ss w"}, None)
    assert src["xc_url"] == "http://panel.example:8080" and src["username"] == "me" and src["xc_output"] == "m3u8" and src["xc_epg"]
    m3u, epg = iptv.xtream_urls(src)
    assert m3u == "http://panel.example:8080/get.php?username=me&password=p%40ss+w&type=m3u_plus&output=m3u8"
    assert epg == "http://panel.example:8080/xmltv.php?username=me&password=p%40ss+w"
    # 비밀번호를 비워 저장하면 기존 값 그대로, 브라우저로는 안 나간다
    again = config_store._clean_source({**src, "password": "", "xc_output": "ts", "xc_epg": False}, src)
    assert again["password"] == "p@ss w" and again["xc_output"] == "ts" and again["xc_epg"] is False
    assert "output=ts" in iptv.xtream_urls(again)[0]
    pub = config_store.public_config({"sources": [again]})["sources"][0]
    assert "password" not in pub and pub["has_password"] and pub["username"] == "me"
    # 로그인이 없으면 None, 다른 M3U 없이 로그인만 있어도 저장된다
    assert iptv.xtream_urls(config_store._clean_source({"type": "iptv", "m3u": "http://x/a.m3u"}, None)) is None
    with pytest.raises(ValueError):
        config_store._clean_source({"type": "iptv", "xc_url": "panel.example", "username": "me", "password": "x"}, None)
    with pytest.raises(ValueError):
        config_store._clean_source({"type": "iptv", "xc_url": "http://panel.example", "password": "x"}, None)
    with pytest.raises(ValueError):
        config_store._clean_source({"type": "iptv", "xc_url": "http://panel.example", "username": "me"}, None)
    with pytest.raises(ValueError):
        config_store._clean_source({"type": "iptv"}, None)


def test_xtream_channels_and_epg_from_panel(monkeypatch, tmp_path):
    pytest.importorskip("aiohttp")
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(server, "WARM_DELAY_SEC", 3600)
    good = {"user": "me", "pw": "secret1"}

    def ok(request):
        return request.query.get("username") == good["user"] and request.query.get("password") == good["pw"]

    async def get_php(request):
        if not ok(request):
            return web.Response(status=403, text="denied")
        assert request.query.get("type") == "m3u_plus" and request.query.get("output") == "m3u8"
        base = f"{request.scheme}://{request.host}"
        return web.Response(text=f'#EXTM3U\n#EXTINF:-1 tvg-id="kbs1.kr" tvg-name="KBS1" group-title="지상파",KBS1\n'
                                 f'{base}/live/me/secret1/101.m3u8\n')

    async def xmltv_php(request):
        if not ok(request):
            return web.Response(status=403, text="denied")
        t = time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(time.time() - 600))
        e = time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(time.time() + 3000))
        return web.Response(text=f'<tv><channel id="kbs1.kr"><display-name>KBS1</display-name></channel>'
                                 f'<programme channel="kbs1.kr" start="{t}" stop="{e}"><title>뉴스</title></programme></tv>')

    async def run():
        origin = web.Application()
        origin.router.add_get("/get.php", get_php)
        origin.router.add_get("/xmltv.php", xmltv_php)
        osrv = TestServer(origin)
        await osrv.start_server()
        base = str(osrv.make_url("")).rstrip("/")
        cfg = config_store.load()
        config_store.replace_sources(cfg, [{"id": "xc", "type": "iptv", "name": "유료", "xc_url": base, "username": "me", "password": "secret1"}])
        config_store.save(cfg)
        c = TestClient(TestServer(server.create_app(require_auth=False)))
        await c.start_server()
        try:
            d = await (await c.get("/api/iptv/xc/channels")).json()
            assert [x["name"] for x in d["channels"]] == ["KBS1"]
            assert d["channels"][0]["url"].endswith("/live/me/secret1/101.m3u8")
            epg = await (await c.get("/api/iptv/xc/epg")).json()
            assert epg["programmes"]["kbs1.kr"][0][2] == "뉴스"
            # 비밀번호가 틀리면: 무엇을 확인할지 알려 주고, 보고에 비밀번호는 안 보인다
            cfg = config_store.load()
            config_store.replace_sources(cfg, [{"id": "xc", "type": "iptv", "name": "유료", "xc_url": base, "username": "me", "password": "wrong-pw"}])
            config_store.save(cfg)
            r = await c.get("/api/iptv/xc/channels", params={"refresh": "1"})
            text = (await r.json())["error"]
            assert "아이디·비밀번호" in text and "wrong-pw" not in text, text
        finally:
            await c.close()
            await osrv.close()
    asyncio.run(run())
