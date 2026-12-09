"""라이브 TV 녹화 (dvr.py) - 설정 검사, 재생목록 다루기, 매회 녹화 규칙, 실제 ffmpeg로 IPTV 채널 녹화·타임시프트·받기"""
import asyncio
import os
import shutil
import subprocess
import time

import pytest

from ym_player import config_store, dvr


def test_clean_settings():
    s = dvr.clean_settings({})
    assert s == dvr.DEFAULTS
    s = dvr.clean_settings({"dir": "/mnt/rec", "max_gb": "0", "pad_before": 99, "pad_after": -1, "audio": "x", "now_min": 1})
    assert s["dir"] == "/mnt/rec" and s["max_gb"] == 1 and s["pad_before"] == 30 and s["pad_after"] == 0
    assert s["audio"] == "aac" and s["now_min"] == 5
    with pytest.raises(ValueError):
        dvr.clean_settings({"dir": "recordings"})
    with pytest.raises(ValueError):
        dvr.clean_settings({"max_gb": "많이"})


def test_playlist_helpers(tmp_path):
    pl = tmp_path / "index.m3u8"
    pl.write_text("#EXTM3U\n#EXT-X-PLAYLIST-TYPE:EVENT\n#EXTINF:6.0,\nseg_00000.ts\n#EXTINF:4.5,\nseg_00001.ts\n")
    assert dvr.playlist_info(str(pl)) == (2, 10.5, False)
    snap = dvr.snapshot_playlist(pl.read_text())
    assert snap.endswith("seg_00001.ts\n#EXT-X-ENDLIST\n") and dvr.snapshot_playlist(snap) == snap
    dvr.finish_playlist(str(pl))
    assert dvr.playlist_info(str(pl))[2]
    dvr.strip_endlist(str(pl))   # 끊겨서 다시 붙기 전: 이어 쓰게 끝 표시를 뗀다
    assert "#EXT-X-ENDLIST" not in pl.read_text() and dvr.playlist_info(str(pl))[0] == 2
    assert dvr.playlist_info(str(tmp_path / "없음.m3u8")) == (0, 0.0, False)
    assert dvr.SEG_RE.match("seg_00012.ts") and not dvr.SEG_RE.match("../index.m3u8")


def test_ffmpeg_args(monkeypatch, tmp_path):
    a = dvr.ffmpeg_args("http://127.0.0.1:8899/api/iptv/tv/mcast/abc?xt=t", str(tmp_path), "aac", 3600)
    assert a[a.index("-i") + 1].endswith("?xt=t")
    assert a[a.index("-c:v") + 1] == "copy" and a[a.index("-c:a") + 1] == "aac" and a[a.index("-t") + 1] == "3600"
    assert a[a.index("-hls_playlist_type") + 1] == "event" and "discont_start" not in a[a.index("-hls_flags") + 1]
    monkeypatch.setattr(dvr, "_PICKY", True)   # (ffmpeg 7.1+) hls 입력에만 - TS 입력에 주면 ffmpeg가 "Option not found"로 거절
    assert "-extension_picky" not in dvr.ffmpeg_args("http://x/", str(tmp_path))
    h = dvr.ffmpeg_args("http://x/a.m3u8", str(tmp_path), hls=True)
    assert h[h.index("-extension_picky") + 1] == "0" and h.index("-extension_picky") < h.index("-i")
    b = dvr.ffmpeg_args("http://x/", str(tmp_path), "copy", 0, resume=True)
    assert b[b.index("-c:a") + 1] == "copy" and "-t" not in b and "+discont_start" in b[b.index("-hls_flags") + 1]


def test_add_rules_and_scan(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    now = int(time.time())
    progs = [[now - 600, now + 600, "9시 뉴스"], [now + 3600, now + 7200, "런닝맨 1회"],
             [now + 86400, now + 90000, "런닝맨 2회 (재)"], [now + 200000, now + 203600, "런닝맨 먼 미래"],
             [now + 7200, now + 9000, "다른 프로그램"]]

    async def programmes(rule):
        return progs

    d = dvr.Dvr(programmes=programmes)
    ch = {"id": "tv:SBS", "name": "SBS", "tvg_id": "SBS.kr"}
    with pytest.raises(ValueError):
        d.add("tv", "TV", ch, "끝남", now - 100, now - 10)
    with pytest.raises(ValueError):
        d.add("tv", "TV", ch, "너무 김", now, now + 13 * 3600)
    a = d.add("tv", "TV", ch, "9시 뉴스", now - 600, now + 600, "admin")
    assert d.add("tv", "TV", ch, "9시 뉴스", now - 600, now + 600)["id"] == a["id"]   # 같은 것은 하나만
    with pytest.raises(ValueError):
        d.add_rule("tv", "TV", ch, "  ")
    rule = d.add_rule("tv", "TV", ch, "런닝 맨", "admin")   # (띄어쓰기 무시)
    assert d.add_rule("tv", "TV", ch, "런닝맨")["id"] == rule["id"]

    async def run():
        assert await d.scan_rules(now) == 2   # 36시간 안의 런닝맨 두 편만
        assert await d.scan_rules(now) == 0   # 이미 예약한 것은 다시 안 함
    asyncio.run(run())
    titles = sorted(r["title"] for r in d.recs if r.get("rule") == rule["id"])
    assert titles == ["런닝맨 1회", "런닝맨 2회 (재)"]
    # 저장했다가 다시 읽기
    d2 = dvr.Dvr()
    d2.load()
    assert len(d2.recs) == 3 and d2.rules[0]["keyword"] == "런닝 맨"
    assert d2.remove_rule(rule["id"]) and len(d2.recs) == 1   # 규칙을 지우면 아직 안 한 예약도
    # 녹화 시간: 앞뒤 여유
    s = dvr.clean_settings({"pad_before": 2, "pad_after": 5})
    assert d2.window(d2.recs[0], s) == (now - 600 - 120, now + 600 + 300)


def _make_ts(path):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=duration=14:size=320x240:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=14",
                    "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-c:a", "mp2", "-f", "mpegts", str(path)],
                   check=True, timeout=120)


def test_record_iptv_channel(monkeypatch, tmp_path):
    """IPTV 채널(확장자 없는 HTTP TS)을 [지금 녹화] -> 녹화 중에 틀기(타임시프트) -> 멈추기 -> 받기 -> 지우기"""
    pytest.importorskip("aiohttp")
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg 없음")
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    ts = tmp_path / "src.ts"
    _make_ts(ts)
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))

    async def run():
        async def stream(request):   # 셋톱처럼: 확장자 없는 주소, 천천히 흘려 보냄
            resp = web.StreamResponse(headers={"Content-Type": "application/octet-stream"})
            await resp.prepare(request)
            data = ts.read_bytes()
            step = len(data) // 40
            for i in range(0, len(data), step):
                await resp.write(data[i:i + step])
                await asyncio.sleep(0.15)
            return resp
        up = web.Application()
        up.router.add_get("/stream/7", stream)
        upstream = TestServer(up)
        await upstream.start_server()
        cfg = config_store.load()
        config_store.replace_sources(cfg, [{"id": "tv", "type": "iptv", "vlc": True,
                                            "m3u_text": f"#EXTINF:-1 tvg-id=\"T.kr\",시험 채널\n{upstream.make_url('/stream/7')}\n"}])
        config_store.save(cfg)
        client = TestClient(TestServer(server.create_app(require_auth=False)))
        await client.start_server()
        try:
            chans = (await (await client.get("/api/iptv/tv/channels")).json())["channels"]
            cid = chans[0]["id"]
            r = await client.post("/api/dvr/recs", json={"sid": "tv", "ch_id": "없는 채널", "now": True})
            assert r.status == 404
            r = await client.post("/api/dvr/recs", json={"sid": "tv", "ch_id": cid, "now": True, "title": "시험 녹화",
                                                         "end": int(time.time()) + 600})
            j = await r.json()
            assert r.status == 200, j
            rid = j["rec"]["id"]
            assert j["rec"]["status"] == "recording" and j["rec"]["ch_name"] == "시험 채널"
            # 녹화 중에 틀기: 받은 데까지를 한 편처럼 (끝 표시)
            text = ""
            for _ in range(150):
                r = await client.get(f"/api/dvr/recs/{rid}/index.m3u8")
                if r.status == 200:
                    text = await r.text()
                    if text.count("#EXTINF") >= 1:
                        break
                await asyncio.sleep(0.2)
            dv = client.server.app[server.DVR]
            assert "#EXTINF" in text and text.rstrip().endswith("#EXT-X-ENDLIST"), (
                text, dv.last_error, {k: list(j.log) for k, j in dv.jobs.items()})
            seg = next(ln for ln in text.splitlines() if ln.startswith("seg_"))
            r = await client.get(f"/api/dvr/recs/{rid}/{seg}")
            body = await r.read()
            assert r.status == 200 and body[0] == 0x47
            st = await (await client.get("/api/dvr")).json()
            live = next(x for x in st["recs"] if x["id"] == rid)
            assert live["status"] == "recording" and live["size"] > 0 and st["can_record"]
            # 소리는 AAC로 바뀌어 있다 (원본 MP2 - 브라우저가 못 트는 소리)
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                                    os.path.join(dvr.rec_root(), rid, seg)], capture_output=True, text=True).stdout
            assert "aac" in probe and "h264" in probe and "mp2" not in probe
            # 멈추기 -> 받은 데까지 남김
            r = await client.post(f"/api/dvr/recs/{rid}/stop")
            rec = (await r.json())["rec"]
            assert rec["status"] == "done" and rec["duration"] > 0 and rec["size"] > 0
            r = await client.get(f"/api/dvr/recs/{rid}/download")
            data = await r.read()
            assert r.status == 200 and data[0] == 0x47 and len(data) == rec["size"] - os.path.getsize(
                os.path.join(dvr.rec_root(), rid, "index.m3u8"))
            assert "attachment" in r.headers["Content-Disposition"]
            r = await client.post(f"/api/dvr/recs/{rid}/keep", json={"keep": True})
            assert (await r.json())["rec"]["keep"]
            r = await client.get(f"/api/dvr/recs/{rid}/../../config.json")
            assert r.status == 404
            # 지우기
            r = await client.delete(f"/api/dvr/recs/{rid}")
            assert r.status == 200 and not os.path.exists(os.path.join(dvr.rec_root(), rid))
            assert (await client.get(f"/api/dvr/recs/{rid}/index.m3u8")).status == 404
            # 설정
            r = await client.put("/api/dvr/settings", json={"dir": "상대 경로"})
            assert r.status == 400
            r = await client.put("/api/dvr/settings", json={"dir": str(tmp_path / "rec"), "max_gb": 5})
            assert r.status == 200 and (await r.json())["settings"]["max_gb"] == 5 and os.path.isdir(tmp_path / "rec")
        finally:
            await client.close()
            await upstream.close()

    asyncio.run(run())


def test_dvr_needs_admin(monkeypatch, tmp_path):
    """사용자(보기만)는 녹화를 걸거나 지울 수 없고, 볼 수 없는 소스의 녹화는 목록에도 안 보인다"""
    pytest.importorskip("aiohttp")
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import auth, server

    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(auth, "USERS_FILE", str(tmp_path / "users.json"), raising=False)
    now = int(time.time())
    d = dvr.Dvr()
    d.add("a", "A", {"id": "a:1", "name": "하나"}, "보이는 것", now + 3600, now + 7200, "admin")
    d.add("b", "B", {"id": "b:1", "name": "둘"}, "안 보이는 것", now + 3600, now + 7200, "admin")

    async def run():
        app = server.create_app(require_auth=False)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            monkeypatch.setattr(server, "is_admin", lambda request: False)
            monkeypatch.setattr(auth, "can_source", lambda user, sid: sid == "a")
            st = await (await client.get("/api/dvr")).json()
            assert [r["title"] for r in st["recs"]] == ["보이는 것"] and not st["can_record"] and "rules" not in st
            rid = st["recs"][0]["id"]
            assert (await client.delete(f"/api/dvr/recs/{rid}")).status == 403
            assert (await client.post("/api/dvr/recs", json={"sid": "a", "ch_id": "a:1", "now": True})).status == 403
            hidden = next(r["id"] for r in d.recs if r["sid"] == "b")
            assert (await client.get(f"/api/dvr/recs/{hidden}/index.m3u8")).status == 404
        finally:
            await client.close()

    asyncio.run(run())
