"""멀티캐스트 IPTV 소스 (udpcast.py) - M3U 읽기, RTP 머리 떼기, 설정 검사, 실제 멀티캐스트(127.0.0.1)로 재생 주소 확인"""
import asyncio
import socket
import struct

import pytest

from ym_player import config_store, udpcast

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


def test_parse_m3u_keeps_multicast_only():
    chans = udpcast.parse_m3u(M3U, "mc")
    assert [c["name"] for c in chans] == ["KBS1", "YTN", "239.192.67.101:49220"]
    kbs, ytn = chans[0], chans[1]
    assert (kbs["proto"], kbs["ip"], kbs["port"]) == ("udp", "239.192.67.100", 49220)
    assert kbs["tvg_id"] == "KBS1.kr" and kbs["logo"] == "http://logo/kbs1.png" and kbs["group"] == "지상파"
    assert kbs["id"] == "mc:KBS1.kr" and len(kbs["key"]) == 10
    assert ytn["proto"] == "rtp" and ytn["group"] == "멀티캐스트" and ytn["id"] == "mc:YTN"
    # 키는 주소로 정해진다 (순서를 바꿔도 같은 채널은 같은 재생 주소)
    assert kbs["key"] == udpcast.channel_key("udp", "239.192.67.100", 49220)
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


def test_settings_check_and_hide(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    cfg = config_store.load()
    with pytest.raises(ValueError, match="멀티캐스트 채널이 없습니다"):
        config_store.replace_sources(cfg, [{"type": "udp", "m3u": "http://example.com/a.m3u8"}])
    with pytest.raises(ValueError, match="IPv4"):
        config_store.replace_sources(cfg, [{"type": "udp", "m3u": M3U, "iface": "eth0"}])
    with pytest.raises(ValueError, match="그래픽 장치"):
        config_store.replace_sources(cfg, [{"type": "udp", "m3u": M3U, "device": "/etc/passwd"}])
    config_store.replace_sources(cfg, [{"id": "mc", "type": "udp", "m3u": M3U, "iface": "192.168.0.20", "transcode": "bogus",
                                        "hwaccel": "vaapi", "height": "1080"}])
    src = cfg["sources"][0]
    assert src["name"] == "멀티캐스트 IPTV" and src["transcode"] == "off" and src["hwaccel"] == "vaapi" and src["height"] == 1080
    assert src["device"] == "/dev/dri/renderD128" and src["iface"] == "192.168.0.20"


def test_ffmpeg_args():
    ch = udpcast.parse_m3u(M3U)[0]
    a = udpcast.ffmpeg_args("ffmpeg", ch, "audio", "192.168.0.20")
    assert "udp://@239.192.67.100:49220?fifo_size=1000000&overrun_nonfatal=1&localaddr=192.168.0.20" in a
    assert a[a.index("-c:v") + 1] == "copy" and a[a.index("-c:a") + 1] == "aac" and a[-1] == "pipe:1"
    v = udpcast.ffmpeg_args("ffmpeg", udpcast.parse_m3u(M3U)[1], "video", hwaccel="vaapi", height=720)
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
    """127.0.0.1 멀티캐스트로 RTP·UDP 묶음을 보내 /api/udp/…/live/… 가 TS만 이어 보내는지, 두 사람이 한 받기를 나눠 쓰는지"""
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
    config_store.replace_sources(cfg, [{"id": "mc", "type": "udp", "iface": "127.0.0.1",
                                        "m3u": f"#EXTINF:-1,시험\nrtp://@{group}:{port}\n#EXTINF:-1,조용한 채널\nudp://@239.255.91.8:47812\n"}])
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
            r = await client.get("/api/udp/mc/channels")
            chans = (await r.json())["channels"]
            assert [c["name"] for c in chans] == ["시험", "조용한 채널"]
            assert "ip" not in chans[0] and "url" not in chans[0]   # 멀티캐스트 주소는 브라우저로 안 보낸다

            r1 = await client.get(f"/api/udp/mc/live/{chans[0]['key']}")
            r2 = await client.get(f"/api/udp/mc/live/{chans[0]['key']}")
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

            r = await client.get(f"/api/udp/mc/live/{chans[1]['key']}")
            assert r.status == 504 and "방송이 오지 않았습니다" in (await r.json())["error"]
            r = await client.get("/api/udp/mc/live/0123456789")
            assert r.status == 404

            r = await client.get("/api/admin/status")
            st = next(s for s in (await r.json())["sources"] if s["id"] == "mc")
            assert st["ok"] and "채널 2개" in st["detail"]
        finally:
            stop.set()
            await task
            sender.close()
            await client.close()

    asyncio.run(run())
