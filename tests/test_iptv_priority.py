"""IPTV 출처 우선순위 (설정 > 소스 > IPTV > [공통]) - 같은 채널에 주소가 여럿일 때 어느 출처를 먼저"""
import asyncio

import pytest

from ym_player import config_store, iptv


def test_clean_priority():
    assert iptv.clean_priority(None) == iptv.DEFAULT_PRIORITY
    assert iptv.clean_priority(["m3u", "x", "m3u", "alive"]) == ["m3u", "alive", "builtin", "mcast"]


def test_origin_and_apply():
    assert iptv.origin_of({"url": "/api/iptv/s/live/kbs/11"}) == "builtin"
    assert iptv.origin_of({"url": "/api/iptv/s/mcast/0123456789", "_mcast": ["239.1.1.1", 1234, "udp"]}) == "mcast"
    assert iptv.origin_of({"url": "http://h/a", "via": "alive"}) == "alive"
    assert iptv.origin_of({"url": "http://h/a", "via": "h"}) == "m3u"

    def chans():
        return [{"id": "s:KBS1", "name": "KBS1", "logo": "l.png", "url": "http://other/kbs1", "via": "other",
                 "alts": [{"url": "http://alive/kbs1", "via": "alive"}, {"url": "/api/iptv/s/live/kbs/11", "kind": "hls", "relay": True, "via": "내장 KBS"}]},
                {"id": "s:OCN", "name": "OCN", "url": "http://other/ocn", "via": "other", "alts": []}]
    out = iptv.apply_priority(chans())   # 기본: 내장 → 멀티캐스트 → alive → 그 밖의 M3U
    kbs = out[0]
    assert kbs["url"] == "/api/iptv/s/live/kbs/11" and kbs["kind"] == "hls" and kbs["relay"] and kbs["via"] == "내장 KBS"
    assert [a["via"] for a in kbs["alts"]] == ["alive", "other"]
    assert kbs["id"] == "s:KBS1" and kbs["logo"] == "l.png"        # 채널 자리·즐겨찾기 그대로
    assert out[1]["url"] == "http://other/ocn"
    out = iptv.apply_priority(chans(), ["m3u", "alive", "builtin", "mcast"])
    kbs = out[0]
    assert kbs["url"] == "http://other/kbs1" and "kind" not in kbs and "relay" not in kbs
    assert [a["via"] for a in kbs["alts"]] == ["alive", "내장 KBS"]


def test_priority_api_changes_channel_order(monkeypatch, tmp_path):
    pytest.importorskip("aiohttp")
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    (tmp_path / "a.m3u").write_text("#EXTINF:-1,뉴스\nhttp://a.example/news.m3u8\n", encoding="utf-8")
    cfg = config_store.load()
    config_store.replace_sources(cfg, [{"id": "p", "type": "iptv", "m3u": "a.m3u",
                                        "m3u_text": "#EXTINF:-1,뉴스\nhttp://pasted.example/news.m3u8\n"}])
    config_store.save(cfg)

    async def run():
        client = TestClient(TestServer(server.create_app(require_auth=False)))
        await client.start_server()
        try:
            d = await (await client.get("/api/admin/iptv-priority")).json()
            assert d["priority"] == iptv.DEFAULT_PRIORITY and set(d["origins"]) == set(iptv.ORIGINS)
            ch = (await (await client.get("/api/iptv/p/channels")).json())["channels"][0]
            assert ch["url"] == "http://a.example/news.m3u8"          # 같은 출처(그 밖의 M3U)끼리는 넣은 순서
            key_before = server._m3u_cache_key(config_store.load()["sources"][0])
            r = await client.put("/api/admin/iptv-priority", json={"priority": ["alive", "nope"]})
            assert (await r.json())["priority"] == ["alive", "builtin", "mcast", "m3u"]
            assert config_store.load()["iptv_priority"] == ["alive", "builtin", "mcast", "m3u"]
            assert server._m3u_cache_key(config_store.load()["sources"][0]) != key_before   # 순서를 바꾸면 채널 목록을 새로
        finally:
            await client.close()

    asyncio.run(run())
