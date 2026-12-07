"""IPTV 소스의 M3U·EPG 칸에 이 서버 안의 파일 경로"""
import asyncio
import json

import pytest

from ym_player import config_store


def test_local_m3u_and_epg_files(monkeypatch, tmp_path):
    """M3U·EPG 칸에 이 서버 안의 파일 경로 (절대·file://·데이터 폴더 기준 상대) - 고치면 새로 읽는다"""
    pytest.importorskip("aiohttp")
    import gzip

    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    (tmp_path / "lists").mkdir()
    m3u = tmp_path / "lists" / "home.m3u"
    m3u.write_text("#EXTINF:-1 tvg-id=\"ch1\",내 채널\nhttp://example/ch1.m3u8\n", encoding="utf-8")
    other = tmp_path / "other.m3u8"
    other.write_text("#EXTINF:-1,두 번째\nhttp://example/ch2.m3u8\n", encoding="utf-8")
    with gzip.open(tmp_path / "lists" / "epg.xml.gz", "wt", encoding="utf-8") as f:
        f.write('<tv><channel id="ch1"><display-name>내 채널</display-name></channel>'
                '<programme channel="ch1" start="20000101000000 +0000" stop="20991231000000 +0000"><title>오래 하는 방송</title></programme></tv>')

    assert config_store.local_path("http://x/a.m3u") is None
    assert config_store.local_path("lists/home.m3u") == str(m3u)
    assert config_store.local_path(f"file://{other}") == str(other)
    cfg = config_store.load()
    with pytest.raises(ValueError, match="파일만 읽습니다"):
        config_store.replace_sources(cfg, [{"id": "f", "type": "iptv", "m3u": "/etc/passwd"}])
    config_store.replace_sources(cfg, [{"id": "f", "type": "iptv", "name": "파일",
                                        "m3u": f"lists/home.m3u\nfile://{other}\n/없는/파일.m3u", "epg": "lists/epg.xml.gz"}])
    config_store.save(cfg)

    async def run():
        client = TestClient(TestServer(server.create_app(require_auth=False)))
        await client.start_server()
        try:
            data = await (await client.get("/api/iptv/f/channels")).json()
            assert [c["name"] for c in data["channels"]] == ["내 채널", "두 번째"]
            bad = [x for x in data["lists"] if not x["ok"]]
            assert len(bad) == 1 and "파일이 없습니다" in bad[0]["error"]
            epg = await (await client.get("/api/iptv/f/epg")).json()
            assert "오래 하는 방송" in json.dumps(epg, ensure_ascii=False)
            # 파일을 고치면 (크기·시각이 바뀌면) 바로 새 목록
            m3u.write_text("#EXTINF:-1,바뀐 채널\nhttp://example/new.m3u8\n#EXTINF:-1,하나 더\nhttp://example/b.m3u8\n", encoding="utf-8")
            data = await (await client.get("/api/iptv/f/channels")).json()
            assert [c["name"] for c in data["channels"]][:2] == ["바뀐 채널", "하나 더"]
        finally:
            await client.close()

    asyncio.run(run())


def test_old_cached_channel_list_is_not_reused(monkeypatch, tmp_path):
    """업데이트 전에 디스크에 남은 채널 목록(주소 출처 via 없음)을 업데이트 뒤에 그대로 내놓지 않는다"""
    pytest.importorskip("aiohttp")
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    (tmp_path / "a.m3u").write_text("#EXTINF:-1,새 채널\nhttp://example/a.m3u8\n", encoding="utf-8")
    cfg = config_store.load()
    config_store.replace_sources(cfg, [{"id": "c", "type": "iptv", "m3u": "a.m3u"}])
    config_store.save(cfg)
    src = cfg["sources"][0]
    old_key = tuple(k for k in server._m3u_cache_key(src) if not str(k).startswith("fmt"))   # (예전 키: fmt 없이)
    server._swr_disk_save("m3u", old_key, 9e9, {"success": True, "channels": [{"name": "예전 채널", "url": "http://x", "alts": []}], "lists": []})

    async def run():
        client = TestClient(TestServer(server.create_app(require_auth=False)))
        await client.start_server()
        try:
            data = await (await client.get("/api/iptv/c/channels")).json()
            assert [c["name"] for c in data["channels"]] == ["새 채널"] and data["channels"][0]["via"] == "a.m3u"
        finally:
            await client.close()

    asyncio.run(run())
