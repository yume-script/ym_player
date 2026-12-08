"""티빙 편성표 (tving.py + 내장 라이브): 공개 편성표로 채널·방송 중인 프로그램, 누르면 티빙 사이트 (재생·로그인은 안 함)"""
import asyncio
import time
from datetime import datetime

import pytest

from ym_player import config_store, tving


def _item(code, name, start, end, title, freq=0):
    return {"channel_code": code, "channel_name": {"ko": name},
            "image": [{"code": "CAIC0100", "url": f"/ch/{code}.png"}],
            "schedules": [{"broadcast_start_time": start, "broadcast_end_time": end, "rerun_yn": "N", "movie": None,
                           "episode": {"frequency": freq} if freq else None,
                           "program": {"name": {"ko": title}, "synopsis": {"ko": "줄거리"}, "category1_name": {"ko": "드라마"}}}]}


def test_parse_schedules_and_windows():
    items = [_item("C00551", "tvN", 20261208090000, 20261208103000, "슬기로운 생활", 3),
             _item("C00551", "tvN", 20261208103000, 20261208120000, "다음 프로"),
             _item("C00544", "OCN", 20261208090000, 20261208110000, "영화")]
    chans, progs = tving.parse_schedules(items)
    assert [c["id"] for c in chans] == ["C00551", "C00544"]
    tvn = chans[0]
    assert tvn["name"] == "tvN" and tvn["logo"] == "https://image.tving.com/ch/C00551.png"
    assert tvn["web_url"] == "https://www.tving.com/live/player/C00551" and tvn["tvg_id"] == "tving.C00551"
    p = progs["tving.C00551"]
    assert [x[2] for x in p] == ["슬기로운 생활 3회", "다음 프로"] and p[0][3] == "줄거리" and p[0][4] == "드라마"
    assert p[0][0] == int(datetime.fromisoformat("2026-12-08T09:00:00+09:00").timestamp())   # 티빙 시각은 KST
    assert p[1][0] - p[0][0] == 90 * 60
    # 3시간 칸: 지금 칸부터, 21시 칸은 240000까지
    kst_2230 = datetime.fromisoformat("2026-12-08T22:30:00+09:00").timestamp()
    assert tving.windows(kst_2230, hours=6) == [("20261208", "210000", "240000"), ("20261209", "000000", "030000")]


def test_server_tving_guide(monkeypatch, tmp_path):
    """IPTV 소스에서 티빙을 켜면 채널(누르면 티빙 사이트)과 편성표가 들어가고, 재생되는 다른 채널과는 합치지 않는다"""
    pytest.importorskip("aiohttp")
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(server, "WARM_DELAY_SEC", 3600)
    seen = {"pages": 0}

    async def schedules(request):
        q = request.query
        assert q["apiKey"] and q["pageSize"] == "20"
        seen["pages"] += 1
        now = datetime.fromtimestamp(time.time(), tving.KST)
        s = now.strftime("%Y%m%d%H0000")
        e = now.replace(minute=59).strftime("%Y%m%d%H%M00")
        if q["pageNo"] == "1":
            return web.json_response({"header": {"status": 200}, "body": {"has_more": "Y", "result": [_item("C00551", "tvN", s, e, "지금 프로")]}})
        return web.json_response({"header": {"status": 200}, "body": {"has_more": "N", "result": [_item("C00544", "OCN", s, e, "영화")]}})

    async def run():
        origin = web.Application()
        origin.router.add_get("/v2/media/schedules", schedules)
        osrv = TestServer(origin)
        await osrv.start_server()
        monkeypatch.setattr(tving, "API", str(osrv.make_url("/v2/media/schedules")))
        cfg = config_store.load()
        config_store.replace_sources(cfg, [{"id": "tv", "type": "iptv", "name": "TV", "live": ["tving"],
                                            "m3u_text": "#EXTINF:-1,tvN\nhttp://alive.example/tvn.m3u8\n"}])
        config_store.save(cfg)
        c = TestClient(TestServer(server.create_app(require_auth=False)))
        await c.start_server()
        try:
            d = await (await c.get("/api/iptv/tv/channels")).json()
            assert d["has_epg"]
            names = [(x["name"], x.get("web_only", False)) for x in d["channels"]]
            assert names == [("tvN", False), ("tvN", True), ("OCN", True)], names   # 재생되는 tvN과 합치지 않음
            tvn = d["channels"][1]
            assert tvn["url"] == tvn["web_url"] == "https://www.tving.com/live/player/C00551" and tvn["group"] == "티빙"
            assert tvn["tvg_id"] == "tving.C00551" and not d["channels"][0].get("alts")
            assert {x["url"] for x in d["lists"]} == {"붙여 넣은 M3U", "티빙 편성표"}
            epg = await (await c.get("/api/iptv/tv/epg")).json()
            assert epg["programmes"]["tving.C00551"][0][2] == "지금 프로", epg
            assert epg["programmes"]["tving.C00544"][0][2] == "영화"
        finally:
            await c.close()
            await osrv.close()
    asyncio.run(run())
