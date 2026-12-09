"""멀티캐스트 채널 (udpcast.py, IPTV 소스에 합침) - M3U 읽기, RTP 머리 떼기, 설정 검사·예전 소스 옮기기,
실제 멀티캐스트(127.0.0.1)로 재생 주소 확인"""
import asyncio
import socket
import struct

import pytest

from ym_player import config_store, iptv, udpcast

M3U = """#EXTM3U
#EXTINF:-1 tvg-id="KBS1.kr" tvg-logo="http://logo/kbs1.png" group-title="지상파",KBS1
udp://@239.192.67.100:49220
#EXTINF:-1,YTN
rtp://239.192.47.7:49220
#EXTINF:-1,유니캐스트는 안 됨
udp://@192.168.0.5:1234
#EXTINF:-1,HTTP도 안 됨
http://example.com/live.ts
#EXTINF:-1,KBS1 같은 주소
udp://@239.192.67.100:49220
udp://@239.192.67.101:49220
"""


def test_parse_m3u_marks_multicast():
    """IPTV M3U 안의 udp:// · rtp:// 채널은 서버가 받는 주소로 (멀티캐스트가 아닌 주소는 원래대로)"""
    from ym_player import server
    chans = server._mark_mcast(iptv.merge_channels([iptv.parse_m3u(M3U, "MC", "mc")]), "mc")
    by = {c["name"]: c for c in chans}
    kbs, ytn = by["KBS1"], by["YTN"]
    key = udpcast.channel_key("udp", "239.192.67.100", 49220)
    assert kbs["url"] == f"/api/iptv/mc/mcast/{key}" and kbs["kind"] == "ts" and kbs["relay"]
    assert kbs["_mcast"] == ["udp", "239.192.67.100", 49220] and kbs["id"] == "mc:KBS1.kr" and kbs["group"] == "지상파"
    assert ytn["_mcast"][0] == "rtp" and ytn["id"] == "mc:YTN"
    # 멀티캐스트가 아닌 주소: 원래대로 (브라우저가 열거나 중계)
    assert by["유니캐스트는 안 됨"]["url"] == "udp://@192.168.0.5:1234" and not by["유니캐스트는 안 됨"].get("relay")
    assert by["HTTP도 안 됨"]["url"] == "http://example.com/live.ts"
    # #EXTINF 없이 주소만 있는 줄도 채널 (주소를 이름으로)
    assert by["239.192.67.101:49220"]["relay"]
    # 브라우저로 보내는 목록에는 받을 주소가 없다
    pub = server._public_channels({"channels": chans})["channels"]
    assert all("_mcast" not in c for c in pub) and "239.192.67.100" not in repr(pub)   # (이름이 주소인 채널만 이름에)
    assert udpcast.parse_target("udp://@10.0.0.1:1234") is None
    assert udpcast.parse_target("udp://@239.1.1.1:0") is None
    assert udpcast.parse_target("UDP://239.1.1.1:5000?pkt_size=1316") == ("udp", "239.1.1.1", 5000)


def _rtp(payload, cc=0, ext=b"", pad=0):
    first = 0x80 | cc | (0x10 if ext else 0) | (0x20 if pad else 0)
    head = bytes([first, 33]) + struct.pack("!HII", 1, 2, 3) + b"\0\0\0\0" * cc
    if ext:
        head += struct.pack("!HH", 0xBEDE, len(ext) // 4) + ext
    tail = (b"\0" * (pad - 1) + bytes([pad])) if pad else b""
    return head + payload + tail


def test_rtp_payload():
    ts = b"\x47" + b"\x11" * 187
    assert udpcast.rtp_payload(ts) == ts                         # 이미 TS (udp)
    assert udpcast.rtp_payload(_rtp(ts)) == ts                   # 기본 12바이트 머리
    assert udpcast.rtp_payload(_rtp(ts, cc=2)) == ts             # CSRC
    assert udpcast.rtp_payload(_rtp(ts, ext=b"\1\2\3\4" * 2)) == ts   # 확장 머리
    assert udpcast.rtp_payload(_rtp(ts, pad=4)) == ts            # 끝 채움
    assert udpcast.rtp_payload(b"") == b""


def test_settings_check(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    cfg = config_store.load()
    with pytest.raises(ValueError, match="비어 있습니다"):
        config_store.replace_sources(cfg, [{"type": "iptv", "m3u": "", "m3u_text": ""}])
    with pytest.raises(ValueError, match="채널을 찾지 못했습니다"):
        config_store.replace_sources(cfg, [{"type": "iptv", "m3u_text": "그냥 글"}])
    with pytest.raises(ValueError, match="IPv4"):
        config_store.replace_sources(cfg, [{"type": "iptv", "m3u_text": M3U, "iface": "eth0"}])
    with pytest.raises(ValueError, match="그래픽 장치"):
        config_store.replace_sources(cfg, [{"type": "iptv", "m3u_text": M3U, "device": "/etc/passwd"}])
    config_store.replace_sources(cfg, [{"id": "mc", "type": "iptv", "m3u_text": M3U, "iface": "192.168.0.20", "transcode": "bogus",
                                        "hwaccel": "vaapi", "height": "1080"}])
    src = cfg["sources"][0]
    assert src["m3u"] == "" and src["m3u_text"] == M3U.strip()
    assert src["transcode"] == "off" and src["hwaccel"] == "vaapi" and src["height"] == 1080
    assert src["device"] == "/dev/dri/renderD128" and src["iface"] == "192.168.0.20"
    # 예전 화면이 "udp"로 보내도 IPTV로
    config_store.replace_sources(cfg, [{"id": "old", "type": "udp", "name": "멀티캐스트", "m3u": M3U}])
    assert cfg["sources"][0]["type"] == "iptv" and cfg["sources"][0]["m3u_text"] == M3U.strip()
    assert cfg["sources"][0]["vlc"] is True     # (멀티캐스트는 VLC 소스로)


def test_old_udp_source_becomes_iptv(monkeypatch, tmp_path):
    """예전 "멀티캐스트 IPTV"(udp) 소스는 불러올 때 IPTV 소스로 (id·설정 그대로 - 즐겨찾기가 안 깨지게)"""
    import json
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"client_id": "x", "sources": [
        {"id": "mc", "type": "udp", "name": "집 IPTV", "enabled": True, "m3u": M3U, "epg": "http://e/epg.xml",
         "iface": "192.168.0.20", "transcode": "audio", "hwaccel": "none", "height": 720, "device": "/dev/dri/renderD128"}]}),
        encoding="utf-8")
    src = config_store.load()["sources"][0]
    assert src["type"] == "iptv" and src["vlc"] is True and src["id"] == "mc" and src["name"] == "집 IPTV"
    assert src["m3u"] == "" and src["m3u_text"] == M3U and src["epg"] == "http://e/epg.xml"
    assert src["iface"] == "192.168.0.20" and src["transcode"] == "audio"
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["sources"][0]["type"] == "iptv"   # 저장도


def test_multicast_iptv_source_moves_to_vlc(monkeypatch, tmp_path):
    """멀티캐스트 목록을 붙여 넣은 IPTV 소스는 불러올 때 한 번 VLC 소스로 (내장 라이브를 쓰는 소스·일반 IPTV는 그대로).
    사용자가 나중에 IPTV로 되돌리면 다시 옮기지 않는다"""
    import json
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"client_id": "x", "sources": [
        {"id": "mc", "type": "iptv", "name": "멀티캐스트", "enabled": True, "m3u": "", "m3u_text": M3U, "iface": "192.168.0.20"},
        {"id": "al", "type": "iptv", "name": "공통 IPTV", "enabled": True, "m3u": "http://alive/list.m3u", "m3u_text": ""},
        {"id": "lv", "type": "iptv", "name": "개인 IPTV", "enabled": True, "m3u": "", "m3u_text": M3U, "live": ["kbs"]}]}),
        encoding="utf-8")
    got = {s["id"]: s for s in config_store.load()["sources"]}
    assert got["mc"].get("vlc") is True and got["mc"]["iface"] == "192.168.0.20" and got["mc"]["name"] == "멀티캐스트"
    assert not got["al"].get("vlc") and not got["lv"].get("vlc")
    saved = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert saved["mcast_in_vlc"] is True and saved["sources"][0]["vlc"] is True
    # 되돌린 뒤 다시 불러와도 그대로
    saved["sources"][0].pop("vlc")
    (tmp_path / "config.json").write_text(json.dumps(saved), encoding="utf-8")
    assert not config_store.load()["sources"][0].get("vlc")


def test_ffmpeg_args():
    ch = udpcast.channel("udp", "239.192.67.100", 49220, "KBS1")
    a = udpcast.ffmpeg_args("ffmpeg", ch, "audio", "192.168.0.20")
    assert "udp://@239.192.67.100:49220?fifo_size=1000000&overrun_nonfatal=1&localaddr=192.168.0.20" in a
    assert a[a.index("-c:v") + 1] == "copy" and a[a.index("-c:a") + 1] == "aac" and a[-1] == "pipe:1"
    v = udpcast.ffmpeg_args("ffmpeg", udpcast.channel("rtp", "239.192.47.7", 49220), "video", hwaccel="vaapi", height=720)
    assert "rtp://239.192.47.7:49220" in v and "h264_vaapi" in v and "vaapi=va:/dev/dri/renderD128" in v
    assert "scale=-2:720,format=nv12,hwupload" in v
    c = udpcast.ffmpeg_args("ffmpeg", ch, "video", height=0)
    assert "libx264" in c and "-vf" not in c


def _multicast_works(group, port):
    r = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        r.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        r.bind((group, port))
        r.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, struct.pack("4s4s", socket.inet_aton(group), socket.inet_aton("127.0.0.1")))
        r.settimeout(1)
        _sender(s)
        s.sendto(b"\x47", (group, port))
        return r.recvfrom(10)[0] == b"\x47"
    except OSError:
        return False
    finally:
        r.close()
        s.close()


def _sender(s):
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton("127.0.0.1"))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)


def test_server_relays_multicast(monkeypatch, tmp_path):
    """127.0.0.1 멀티캐스트로 RTP·UDP 묶음을 보내 /api/iptv/…/mcast/… 가 TS만 이어 보내는지, 두 사람이 한 받기를 나눠 쓰는지"""
    pytest.importorskip("aiohttp")
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    group, port = "239.255.91.7", 47811
    if not _multicast_works(group, port):
        pytest.skip("이 환경은 127.0.0.1 멀티캐스트가 안 됨")
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(udpcast, "FIRST_DATA_SEC", 1)
    monkeypatch.setattr(udpcast, "LINGER", 0.2)
    cfg = config_store.load()
    config_store.replace_sources(cfg, [{"id": "mc", "type": "iptv", "iface": "127.0.0.1",
                                        "m3u_text": f"#EXTINF:-1,시험\nrtp://@{group}:{port}\n#EXTINF:-1,조용한 채널\nudp://@239.255.91.8:47812\n"}])
    config_store.save(cfg)

    async def run():
        client = TestClient(TestServer(server.create_app(require_auth=False)))
        await client.start_server()
        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        _sender(sender)
        stop = asyncio.Event()

        async def pump():
            n = 0
            while not stop.is_set():
                n += 1
                ts = bytes([0x47, n % 256]) + b"\0" * 186
                sender.sendto(_rtp(ts * 7), (group, port))
                await asyncio.sleep(0.005)

        task = asyncio.ensure_future(pump())
        try:
            r = await client.get("/api/iptv/mc/channels")
            chans = (await r.json())["channels"]
            assert [c["name"] for c in chans] == ["시험", "조용한 채널"]
            assert group not in repr(chans) and chans[0]["kind"] == "ts"   # 멀티캐스트 주소는 브라우저로 안 보낸다

            r1 = await client.get(chans[0]["url"])
            r2 = await client.get(chans[0]["url"])
            assert r1.status == 200 and r1.content_type == "video/mp2t"
            for r in (r1, r2):
                got = await r.content.readexactly(188 * 20)
                assert all(got[i] == 0x47 for i in range(0, len(got), 188))   # RTP 머리가 빠진 TS
            hub = client.server.app[server.UDP]
            assert [x["viewers"] for x in hub.active()] == [2]
            r1.close()
            r2.close()
            for _ in range(50):
                await asyncio.sleep(0.05)
                if not hub.relays:
                    break
            assert not hub.relays   # 다 나가면 잠깐 뒤 그룹에서 나온다

            r = await client.get(chans[1]["url"])
            assert r.status == 504 and "방송이 오지 않았습니다" in (await r.json())["error"]
            r = await client.get("/api/iptv/mc/mcast/0123456789")
            assert r.status == 404

            r = await client.get("/api/admin/status")
            st = next(s for s in (await r.json())["sources"] if s["id"] == "mc")
            assert st["ok"] and "채널 2개" in st["detail"] and "멀티캐스트 2개" in st["detail"]
        finally:
            stop.set()
            await task
            sender.close()
            await client.close()

    asyncio.run(run())
