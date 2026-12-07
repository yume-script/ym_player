"""내장 EPG (epgmaker.py) - 채널 이름 맞추기, epg2xml 설정, 가짜 epg2xml로 만들기 -> IPTV 편성표에 합쳐지는지"""
import asyncio
import json
import os
import sys
import time

import pytest

from ym_player import config_store, epgmaker

CHANNELS = {
    "NAVER": {"TOTAL": 4, "CHANNELS": [{"Name": "KBS1", "ServiceId": "1"}, {"Name": "KBS1", "ServiceId": "1b"},
                                       {"Name": "YTN", "ServiceId": "2"}, {"Name": "tvN", "ServiceId": "3"}]},
    "KT": {"TOTAL": 1, "CHANNELS": [{"Name": "tv N", "ServiceId": "kt3"}]},
}

# epg2xml 흉내: update_channels -> Channel.json, run -> MY_CHANNELS로 XMLTV (지금 방송 하나씩)
FAKE = r'''
import json, sys, time
a = sys.argv[1:]
cmd = a[0]
opt = {a[i]: a[i + 1] for i in range(1, len(a) - 1) if a[i].startswith("--") and not a[i + 1].startswith("--")}
CH = __CHANNELS__
if cmd == "update_channels":
    json.dump(CH, open(opt["--channelfile"], "w"))
    print("2026/01/01 00:00:00 INFO     PROV   : fetched", file=sys.stderr)
    sys.exit(0)
cfg = json.load(open(opt["--config"]))
now = time.strftime("%Y%m%d%H%M%S", time.gmtime(time.time() - 600)) + " +0000"
end = time.strftime("%Y%m%d%H%M%S", time.gmtime(time.time() + 3000)) + " +0000"
out = ['<?xml version="1.0" encoding="UTF-8"?>', "<tv>"]
for p, c in cfg.items():
    if p == "GLOBAL" or not c.get("ENABLED", True):
        continue
    mine = c["MY_CHANNELS"]
    if mine == "*":
        mine = CH.get(p, {}).get("CHANNELS", [])
    for ch in mine:
        cid = ch.get("Id") or f'{ch["ServiceId"]}.{p.lower()}'
        out.append(f'<channel id="{cid}"><display-name>{ch["Name"]}</display-name></channel>')
        out.append(f'<programme start="{now}" stop="{end}" channel="{cid}"><title>{ch["Name"]} 뉴스</title></programme>')
out.append("</tv>")
open(opt["--xmlfile"], "w", encoding="utf-8").write("\n".join(out))
'''


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    pkg = tmp_path / "vendor" / "epg2xml"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text(FAKE.replace("__CHANNELS__", json.dumps(CHANNELS)), encoding="utf-8")
    monkeypatch.setattr(epgmaker, "VENDOR", str(tmp_path / "vendor"))
    return tmp_path


def test_match_channels_priority_and_names():
    wanted = [{"name": "TVN", "tvg_id": "tvn.kr"}, {"name": "KBS1", "tvg_id": ""}, {"name": "kbs 1", "tvg_id": ""},
              {"name": "없는 채널", "tvg_id": ""}, {"name": "YTN", "tvg_id": "tvn.kr"}]
    mine, found, unmatched = epgmaker.match_channels(CHANNELS, wanted, ["KT", "NAVER"])
    assert found == 3 and unmatched == ["없는 채널"]
    # 우선순위: KT가 먼저 ("tv N" = "TVN" - 공백·대소문자 무시). 내보낼 이름·id는 IPTV 채널 것으로
    assert mine["KT"] == [{"Name": "TVN", "ServiceId": "kt3", "Id": "tvn.kr"}]
    # 같은 이름이 여럿이면 앞의 것, 같은 정규화 이름은 한 번만, 겹치는 tvg-id는 빼고 기본 id
    assert mine["NAVER"] == [{"Name": "KBS1", "ServiceId": "1"}, {"Name": "YTN", "ServiceId": "2"}]


def test_settings_and_config():
    st = epgmaker.clean_settings({})
    assert st == {"enabled": False, "mode": "match", "providers": ["TVING", "SPOTV", "KT", "LG", "SK", "DAUM", "NAVER"],
                  "hour": 4, "proxy": ""}
    st = epgmaker.clean_settings({"enabled": 1, "mode": "x", "providers": ["NAVER", "BAD", "WAVVE"], "hour": 30, "proxy": "socks5://h:1"})
    assert st["providers"] == ["WAVVE", "NAVER"] and st["mode"] == "match" and st["hour"] == 4
    with pytest.raises(ValueError):
        epgmaker.clean_settings({"proxy": "ftp://x"})
    cfg = epgmaker.epg_config(st, {"NAVER": [{"Name": "a", "ServiceId": "1"}]})
    # epg2xml이 "설정을 고쳤다"며 그냥 끝나지 않게 모든 제공자가 들어 있어야 한다
    assert set(cfg) == {"GLOBAL", *epgmaker.ALL_PROVIDERS}
    assert cfg["NAVER"] == {"ENABLED": True, "MY_CHANNELS": [{"Name": "a", "ServiceId": "1"}]}
    assert cfg["KT"]["ENABLED"] is False and cfg["WAVVE"]["HTTP_PROXY"] == "socks5://h:1"


def test_due(fake):
    m = epgmaker.EpgMaker()
    st = epgmaker.clean_settings({"enabled": True, "hour": 4, "providers": ["NAVER"]})
    assert not m.due({**st, "enabled": False})
    assert m.due(st)                                     # 만든 것이 없으면 바로
    os.makedirs(epgmaker.workdir(), exist_ok=True)
    open(epgmaker.xml_path(), "w").write("<tv/>")
    today4 = time.mktime(time.strptime(time.strftime("%Y%m%d") + "0500", "%Y%m%d%H%M"))
    json.dump({"finished": today4 - 86400}, open(os.path.join(epgmaker.workdir(), "status.json"), "w"))
    assert m.due(st, now=today4)                         # 어제 만들었고 오늘 4시가 지남
    assert not m.due(st, now=today4 - 2 * 3600)          # 아직 4시 전
    json.dump({"finished": today4}, open(os.path.join(epgmaker.workdir(), "status.json"), "w"))
    assert not m.due(st, now=today4 + 60)                # 오늘 이미 만듦


def test_server_builds_and_merges_into_iptv_epg(fake):
    """IPTV 소스에서 "내장 EPG 사용"을 켜고 [지금 만들기] -> 그 소스의 편성표에 채널 이름으로 붙는다"""
    pytest.importorskip("aiohttp")
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    cfg = config_store.load()
    m3u = "#EXTM3U\n#EXTINF:-1,KBS1\nhttp://x/kbs1.m3u8\n#EXTINF:-1 tvg-id=\"my.ytn\",YTN 뉴스\nhttp://x/ytn.m3u8\n" \
          "#EXTINF:-1,YTN\nhttp://x/ytn2.m3u8\n#EXTINF:-1,없는 채널\nhttp://x/none.m3u8\n"
    config_store.replace_sources(cfg, [{"id": "tv", "type": "iptv", "name": "TV", "m3u_text": m3u, "epg_builtin": True}])
    config_store.save(cfg)

    async def run():
        client = TestClient(TestServer(server.create_app(require_auth=False)))
        await client.start_server()
        try:
            r = await client.get("/api/iptv/tv/channels")
            assert (await r.json())["has_epg"] is True
            r = await client.put("/api/admin/epg-maker", json={"enabled": False, "providers": ["NAVER"]})
            assert (await r.json())["settings"]["providers"] == ["NAVER"]
            r = await client.get("/api/epg/xmltv.xml")
            assert r.status == 404
            r = await client.post("/api/admin/epg-maker/run")
            assert r.status == 200
            for _ in range(100):
                await asyncio.sleep(0.1)
                d = await (await client.get("/api/admin/epg-maker")).json()
                if not d["running"]:
                    break
            st = d["status"]
            assert st["ok"], st
            assert st["matched"] == 2 and st["unmatched"] == ["YTN 뉴스", "없는 채널"] and st["programmes"] == 2
            r = await client.get("/api/epg/xmltv.xml")
            assert r.status == 200 and "<tv>" in await r.text()
            epg = await (await client.get("/api/iptv/tv/epg")).json()
            # 내보낸 이름이 IPTV 채널 이름이라 이름으로 바로 찾는다
            titles = {cid: [p[2] for p in progs] for cid, progs in epg["programmes"].items()}
            assert titles["1.naver"] == ["KBS1 뉴스"] and titles["2.naver"] == ["YTN 뉴스"]
            assert epg["names"]["kbs1"] == "1.naver" and epg["names"]["ytn"] == "2.naver"
        finally:
            await client.close()

    asyncio.run(run())


def test_failure_is_reported(fake):
    async def run():
        m = epgmaker.EpgMaker()
        st = await m.build(epgmaker.clean_settings({"providers": ["NAVER"]}), [{"name": "없는 채널"}])
        assert not st["ok"] and "하나도 찾지 못했습니다" in st["error"]
        st = await m.build(epgmaker.clean_settings({"providers": []}), [{"name": "KBS1"}])
        assert not st["ok"] and "제공자" in st["error"]
        assert epgmaker.load_status()["error"] == st["error"]
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("YMP_EPG_LIVE"), reason="실제 네이버에서 받기 (YMP_EPG_LIVE=1)")
def test_real_epg2xml_naver(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    st = asyncio.run(epgmaker.EpgMaker().build(epgmaker.clean_settings({"providers": ["NAVER"]}), [{"name": "KBS1"}, {"name": "YTN"}]))
    assert st["ok"] and st["matched"] == 2 and st["programmes"] > 10, st
    assert sys.executable
