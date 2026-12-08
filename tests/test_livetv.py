"""내장 라이브 (livetv.py - KBS·MBC·SBS 온에어). 방송사 응답 모양은 실제 응답(2026-12)에서 줄인 것"""
import asyncio
import json
import os
from urllib.parse import unquote

import pytest

from ym_player import config_store, iptv, livetv

KBS_LIST = {"channel": [
    {"channel_master": [
        {"channel_code": "11", "channel_type": "TV", "title": "1TV", "image_path_channel_logo": "https://padmin.static.kbs.co.kr/1tv.png"},
        {"channel_code": "14", "channel_type": "TV", "title": "KBS WORLD", "image_path_channel_logo": ""},
        {"channel_code": "nvod1", "channel_type": "TV", "title": "쌈, 마이웨이"},
        {"channel_code": "24", "channel_type": "RADIO", "title": "1FM"},
        {"channel_code": "40_11", "channel_type": "COUNTRY", "title": "광주1TV"},
        {"channel_code": "51", "channel_type": "DMB", "title": "DMB STAR"},
    ]},
]}
KBS_PAGE = "<script>var adminChannelList = JSON.parse('" + json.dumps(KBS_LIST, ensure_ascii=False).replace('"', '\\"') + "');</script>"
KBS_URL = {"channel_item": [
    {"service_url": "https://1tv.gscdn.kbs.co.kr/1tv_3.m3u8?Policy=x", "media_type": "tv", "channel_id": "1tv"},
    {"service_url": "https://1tv.gscdn.kbs.co.kr/cc.m3u8", "media_type": "cc", "channel_id": "1tv-subtitle"},
]}
MBC_LIST = [
    {"Type": "TV", "ScheduleCode": "MBC", "TypeTitle": "MBC", "Title": "뉴스"},
    {"Type": "RADIO", "ScheduleCode": "FM4U", "TypeTitle": "FM4U", "Title": "정오의 희망곡"},
    {"Type": "MBCPLUS", "ScheduleCode": "P_everyone", "TypeTitle": "MBC every1", "Title": "복면가왕"},
    {"Type": "MBCPLUS", "ScheduleCode": "NEW_THING", "TypeTitle": "모르는 채널", "Title": ""},
]
SBS_LIST = {"list": [
    {"channelid": "S01", "type": "TV", "channelname": "SBS", "title": "SBS 12뉴스"},
    {"channelid": "S07", "type": "Radio", "channelname": "POWER FM", "title": "12시엔"},
    {"channelid": "S17", "type": "Radio", "channelname": "POWER FM", "title": "12시엔"},
    {"channelid": "S04", "type": "TV", "channelname": "SBS funE", "title": "런닝맨"},
]}


def test_parse_lists():
    kbs = livetv.parse_kbs_page(KBS_PAGE)
    assert [(c["id"], c["name"], c["radio"]) for c in kbs] == [("11", "KBS1", False), ("14", "KBS WORLD", False), ("24", "KBS 1FM", True)]
    assert kbs[0]["logo"].endswith("1tv.png")
    mbc = livetv.parse_mbc_list(MBC_LIST)
    assert [(c["id"], c["name"], c["radio"]) for c in mbc] == [("0", "MBC", False), ("mfm", "MBC FM4U", True), ("2", "MBC every1", False)]
    sbs = livetv.parse_sbs_list(SBS_LIST)
    assert [(c["id"], c["name"], c["radio"]) for c in sbs] == [
        ("S01", "SBS", False), ("S07", "SBS POWER FM", True), ("S17", "SBS POWER FM (보는 라디오)", False), ("S04", "SBS funE", False)]
    with pytest.raises(RuntimeError):
        livetv.parse_kbs_page("<html>바뀐 페이지</html>")


def test_stream_urls_and_geo_block():
    assert livetv.kbs_url(KBS_URL).startswith("https://1tv.gscdn.kbs.co.kr/1tv_3.m3u8")
    with pytest.raises(livetv.GeoBlocked):   # 한국 밖이면 service_url이 비어 온다
        livetv.kbs_url({"channel_item": [{"service_url": "", "media_type": "tv"}]})
    assert livetv.mbc_url({"Msg": "", "MediaInfo": {"MediaURL": "https://mbc.example/live.m3u8"}}) == "https://mbc.example/live.m3u8"
    assert livetv.mbc_url({"MediaURL": "https://mbc.example/net.m3u8"}) == "https://mbc.example/net.m3u8"   # (MBC NET 응답)
    with pytest.raises(livetv.GeoBlocked):
        livetv.mbc_url({"Msg": "GEO Block", "MediaInfo": None})
    with pytest.raises(livetv.GeoBlocked):
        livetv.mbc_url({"Msg": "GEO Block", "MediaURL": "block"})
    assert livetv.sbs_url({"onair": {"source": {"mediasource": {"mediaurl": "https://sbs.example/a.m3u8"}}}}) == "https://sbs.example/a.m3u8"
    with pytest.raises(livetv.GeoBlocked):
        livetv.sbs_url({"onair": {"source": {"mediasource": {}}}})
    assert livetv.mbc_path("0") == "OnAirURLUtil?ch=0" and livetv.mbc_path("17") == "NVodURLUtil?chid=17"
    assert livetv.mbc_path("2") == "OnAirPlusURLUtil?ch=2"


def test_options_and_channels():
    assert livetv.clean_options({"live": ["sbs", "kbs", "xx"], "live_radio": 1}) == {"live": ["kbs", "sbs"], "live_radio": True}
    assert livetv.clean_options({}) == {"live": [], "live_radio": False}
    kbs = livetv.parse_kbs_page(KBS_PAGE)
    chans = livetv.as_iptv_channels("kbs", kbs, "s 1", "내 IPTV")
    assert [c["name"] for c in chans] == ["KBS1", "KBS WORLD"]   # 라디오는 켤 때만
    assert chans[0]["url"] == "/api/iptv/s%201/live/kbs/11" and chans[0]["kind"] == "hls" and chans[0]["relay"]
    assert chans[0]["group"] == "KBS 온에어"
    assert len(livetv.as_iptv_channels("kbs", kbs, "s", "x", radio=True)) == 3
    # M3U에 같은 채널이 있으면 내장 라이브는 예비 주소 - 중계 표시(kind·relay)를 그대로 달고
    m3u = iptv.parse_m3u("#EXTINF:-1,KBS1\nhttp://example/kbs1.m3u8\n", "x", "s")
    merged = iptv.merge_channels([m3u, chans])
    assert merged[0]["url"] == "http://example/kbs1.m3u8"
    assert merged[0]["alts"] == [{"url": "/api/iptv/s%201/live/kbs/11", "kind": "hls", "relay": True, "via": "내장 KBS"}]


def test_config_allows_live_without_m3u(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    cfg = config_store.load()
    config_store.replace_sources(cfg, [{"id": "lv", "type": "iptv", "live": ["mbc", "kbs"], "live_radio": True}])
    src = cfg["sources"][0]
    assert src["live"] == ["kbs", "mbc"] and src["live_radio"] is True
    with pytest.raises(ValueError, match="내장 라이브도 비어"):
        config_store.replace_sources(cfg, [{"id": "lv", "type": "iptv"}])


class FakeResp:
    def __init__(self, body, status=200):
        self.body, self.status = body, status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def read(self):
        return self.body if isinstance(self.body, bytes) else (self.body if isinstance(self.body, str) else json.dumps(self.body)).encode()


class FakeHttp:
    def __init__(self):
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, headers))
        if url == livetv.KBS_PAGE:
            return FakeResp(KBS_PAGE)
        if url.startswith(livetv.KBS_API):
            return FakeResp(KBS_URL)
        if url.startswith(livetv.SBS_LIST):
            return FakeResp(SBS_LIST)
        if "apis.sbs.co.kr" in url:
            return FakeResp({"onair": {"source": {"mediasource": {}}}})   # (저작권으로 막힌 방송)
        return FakeResp("", 404)


def test_directory_caches():
    http = FakeHttp()
    d = livetv.Directory()

    async def run():
        assert len(await d.channels(http, "kbs")) == 3
        await d.channels(http, "kbs")
        assert sum(1 for u, _ in http.calls if u == livetv.KBS_PAGE) == 1   # 30분 기억
        assert (await d.resolve(http, "kbs", "11")).startswith("https://1tv.gscdn")
        await d.resolve(http, "kbs", "11")
        assert sum(1 for u, _ in http.calls if u.startswith(livetv.KBS_API)) == 1
        assert http.calls[-1][1]["Referer"] == "https://onair.kbs.co.kr/"
        assert livetv.url_ttl("sbs") < 60 <= livetv.url_ttl("kbs")   # (SBS 토큰은 1분쯤이면 풀려서 그 전에)
        with pytest.raises(RuntimeError, match="MBC HTTP 404"):
            await d.channels(http, "mbc")
        with pytest.raises(livetv.GeoBlocked):
            await d.resolve(http, "sbs", "S01")

    asyncio.run(run())


def test_server_live_channels(monkeypatch, tmp_path):
    """IPTV 소스에 내장 라이브를 켜면 채널 목록에 들어가고, 채널 주소는 방송 주소를 서버 중계(Referer 포함)로 넘긴다"""
    pytest.importorskip("aiohttp")
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    cfg = config_store.load()
    config_store.replace_sources(cfg, [{"id": "lv", "type": "iptv", "name": "라이브", "live": ["kbs", "sbs"],
                                        "m3u_text": "#EXTINF:-1 tvg-id=\"KBS1.kr\",KBS 1\nhttp://alive.example/kbs1.m3u8\n#EXTINF:-1,OCN\nhttp://alive.example/ocn.m3u8\n"}])
    config_store.save(cfg)
    http = FakeHttp()

    async def fake_get(self, _http, url, prov, as_json=True):
        async with http.get(url, headers={"Referer": livetv.REFERER[prov]}) as r:
            if r.status >= 400:
                raise RuntimeError(f"{livetv.PROVIDERS[prov]} HTTP {r.status}")
            body = (await r.read()).decode()
        return json.loads(body) if as_json else body
    monkeypatch.setattr(livetv.Directory, "_get", fake_get)

    # 방송사 CDN 흉내: 토큰(tok=)마다 재생목록, 풀린 토큰은 403. 방송 주소는 새로 받을 때마다 토큰이 바뀐다
    pl = {"n": 0, "expired": set()}
    real_resolve = livetv.Directory.resolve

    async def fake_resolve(self, _http, prov, cid, force=False, src=None):
        url = await real_resolve(self, _http, prov, cid, force=force, src=src)
        if force or "tok=" not in url:
            pl["n"] += 1
            url = f"https://1tv.gscdn.kbs.co.kr/master.m3u8?tok=T{pl['n']}"
            self.urls[(prov, cid)] = (url, __import__("time").time(), 120)
        return url

    async def fake_playlist(_http, url, prov, cookie=""):
        assert prov == "kbs"
        tok = url.split("tok=")[1]
        if tok in pl["expired"]:
            return 403, "", url
        if "/master.m3u8" in url:
            return 200, f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nsd/index.m3u8?tok={tok}\n#EXT-X-STREAM-INF:BANDWIDTH=2\nhd/index.m3u8?tok={tok}\n", url
        return 200, f"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nseg1.ts?tok={tok}\n#EXTINF:6,\nseg2.ts?tok={tok}\n", url
    monkeypatch.setattr(livetv.Directory, "resolve", fake_resolve)
    monkeypatch.setattr(server, "_live_playlist", fake_playlist)

    async def run():
        client = TestClient(TestServer(server.create_app(require_auth=False)))
        await client.start_server()
        try:
            r = await client.get("/api/iptv/lv/channels")
            data = await r.json()
            names = [c["name"] for c in data["channels"]]
            assert names == ["KBS 1", "OCN", "KBS WORLD", "SBS", "SBS POWER FM (보는 라디오)", "SBS funE"], names
            assert {x["url"] for x in data["lists"]} == {"붙여 넣은 M3U", "내장 라이브 KBS", "내장 라이브 SBS"}
            # 이름이 같으면(alive 목록의 KBS 1) 내장 라이브 주소가 먼저, alive 주소는 예비 - 채널 id·자리는 M3U 것
            kbs1 = data["channels"][0]
            assert kbs1["id"] == "lv:KBS1.kr" and kbs1["url"] == "/api/iptv/lv/live/kbs/11" and kbs1["kind"] == "hls" and kbs1["relay"]
            assert kbs1["alts"] == [{"url": "http://alive.example/kbs1.m3u8", "via": "붙여 넣은 M3U"}]
            assert kbs1["via"] == "내장 KBS" and data["channels"][1]["via"] == "붙여 넣은 M3U"   # 편성표 채널 칸에 보일 "어디서 온 주소"
            assert data["channels"][1]["url"] == "http://alive.example/ocn.m3u8"
            # 재생목록은 서버가 직접 준다 (302로 토큰 붙은 주소를 넘기지 않음): 마스터 안의 재생목록은 고정 주소로
            r = await client.get(kbs1["url"], allow_redirects=False)
            assert r.status == 200 and "mpegurl" in r.headers["Content-Type"] and r.headers["Cache-Control"] == "no-store"
            text = await r.text()
            assert "/api/iptv/lv/live/kbs/11/v/0.m3u8" in text and "/api/iptv/lv/live/kbs/11/v/1.m3u8" in text and "gscdn" not in text
            # 하위 재생목록: 조각은 /api/stream 중계 (방송사 Referer)
            r = await client.get("/api/iptv/lv/live/kbs/11/v/1.m3u8")
            text = await r.text()
            seg = [x for x in text.splitlines() if x and not x.startswith("#")]
            assert r.status == 200 and len(seg) == 2 and all(x.startswith("/api/stream?url=") for x in seg)
            assert "1tv.gscdn.kbs.co.kr/hd/seg1.ts?tok=T1" in unquote(seg[0]) and "ref=https://onair.kbs.co.kr/" in unquote(seg[0])
            # 토큰이 풀리면(403) 방송 주소를 새로 받아 한 번 더 - 재생기는 같은 주소 그대로
            pl["expired"].add("T1")
            r = await client.get("/api/iptv/lv/live/kbs/11/v/1.m3u8")
            assert r.status == 200 and "tok=T2" in unquote(await r.text())
            assert (await client.get("/api/iptv/lv/live/kbs/11/v/7.m3u8")).status == 404     # 없는 하위 재생목록
            monkeypatch.setattr(livetv.Directory, "resolve", real_resolve)
            r = await client.get("/api/iptv/lv/live/sbs/S01", allow_redirects=False)
            assert r.status == 502 and "SBS" in (await r.json())["error"]
            r = await client.get("/api/iptv/lv/live/kbs/99", allow_redirects=False)   # 목록에 없는 채널
            assert r.status == 404
            r = await client.get("/api/iptv/lv/live/mbc/0", allow_redirects=False)    # 켜지 않은 방송사
            assert r.status == 404
        finally:
            await client.close()

    asyncio.run(run())


@pytest.mark.skipif(os.environ.get("YMP_LIVE_NET") != "1", reason="YMP_LIVE_NET=1일 때만 (방송사에 실제로 접속)")
def test_live_lists_from_broadcasters():
    from aiohttp import ClientSession

    async def run():
        async with ClientSession(trust_env=True) as http:
            d = livetv.Directory()
            for prov in livetv.PROVIDERS:
                chans = await d.channels(http, prov)
                assert any(not c["radio"] for c in chans), prov
    asyncio.run(run())


def test_via_labels(monkeypatch, tmp_path):
    from ym_player import server
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    assert server._via_label("http://192.168.0.5:9999/alive/api/m3u?apikey=x") == "alive"
    assert server._via_label("https://www.example.com/kr.m3u") == "example.com"
    assert server._via_label("lists/home.m3u") == "home.m3u"
    assert server._via_label("file:///srv/iptv/all.m3u8") == "all.m3u8"
