"""네트워크 리시버 (dlna.py) - 설정 검사, 설명서 읽기, SSDP(직접 주소), 가짜 UPnP 리시버로 보내기·소리 크기·끊기"""
import asyncio
import re
import socket
import subprocess

import pytest

from ym_player import config_store, dlna

DESC = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
 <device>
  <deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
  <friendlyName>거실 리시버</friendlyName><manufacturer>Yamaha</manufacturer><modelName>RX-V6A</modelName>
  <UDN>uuid:fake-1</UDN>
  <serviceList>
   <service><serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType><controlURL>/rc</controlURL></service>
   <service><serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType><controlURL>avt</controlURL></service>
  </serviceList>
 </device>
</root>"""


def test_clean_settings():
    s = dlna.clean_settings({"receivers": "192.168.0.50, 192.168.0.51:1901\nhttp://10.0.0.2:49152/desc.xml 192.168.0.50",
                             "base_url": "http://192.168.0.31:8899/", "bitrate": "192"})
    assert s == {"receivers": ["192.168.0.50", "192.168.0.51:1901", "http://10.0.0.2:49152/desc.xml"],
                 "base_url": "http://192.168.0.31:8899", "bitrate": 192}
    assert dlna.clean_settings(None) == {"receivers": [], "base_url": "", "bitrate": 320}
    assert dlna.clean_settings({"bitrate": 999})["bitrate"] == 320
    with pytest.raises(ValueError, match="리시버 주소"):
        dlna.clean_settings({"receivers": ["a b;rm"]})
    with pytest.raises(ValueError, match="YMP 주소"):
        dlna.clean_settings({"base_url": "http://x/y"})
    assert dlna._host_targets(["1.2.3.4", "1.2.3.5:1901", "http://h/d.xml"]) == ([("1.2.3.4", 1900), ("1.2.3.5", 1901)], ["http://h/d.xml"])


def test_parse_description_and_didl():
    r = dlna.parse_description(DESC, "http://10.0.0.9:49152/dev/desc.xml")
    assert r == {"id": "uuid:fake-1", "name": "거실 리시버", "model": "Yamaha RX-V6A", "location": "http://10.0.0.9:49152/dev/desc.xml",
                 "avt": "http://10.0.0.9:49152/dev/avt", "rc": "http://10.0.0.9:49152/rc"}
    # AVTransport가 없으면 (서버·미디어 저장소 등) 리시버가 아니다
    assert dlna.parse_description(DESC.replace("AVTransport", "ConnectionManager"), "http://h/") is None
    d = dlna.didl("http://h/cast/a.mp3?x=1&y=2", "<뉴스> & 날씨")
    assert "&lt;뉴스&gt; &amp; 날씨" in d and "x=1&amp;y=2" in d and dlna.DLNA_FEATURES in d


def test_ffmpeg_args():
    m = dlna.CastManager()
    base = {"headers": {"Cookie": "c=1"}, "live": False, "start": 12.5, "src": "http://127.0.0.1:1/a", "bitrate": 256}
    a = m.ffmpeg_args("ffmpeg", base)
    assert a[a.index("-ss") + 1] == "12.50" and "Cookie: c=1\r\n" in a and a[a.index("-b:a") + 1] == "256k"
    assert "file" not in a[a.index("-protocol_whitelist") + 1]
    a = m.ffmpeg_args("ffmpeg", {**base, "live": True, "headers": {}})
    assert "-ss" not in a and "-reconnect" in a and "-headers" not in a


def test_ssdp_search_unicast():
    """멀티캐스트 없이 설정에 적은 주소로 직접 M-SEARCH -> 대답의 LOCATION"""
    async def run():
        loop = asyncio.get_running_loop()
        got = []

        class Responder(asyncio.DatagramProtocol):
            def connection_made(self, t):
                self.t = t

            def datagram_received(self, data, addr):
                got.append(data)
                self.t.sendto(b"HTTP/1.1 200 OK\r\nST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n"
                              b"LOCATION: http://127.0.0.1:5/desc.xml\r\n\r\n", addr)
        t, _ = await loop.create_datagram_endpoint(Responder, local_addr=("127.0.0.1", 0))
        port = t.get_extra_info("sockname")[1]
        try:
            locs = await dlna.ssdp_search([("127.0.0.1", port)], timeout=0.4, multicast=False)
        finally:
            t.close()
        assert locs == ["http://127.0.0.1:5/desc.xml"]
        assert b"M-SEARCH" in got[0] and b"MediaRenderer" in got[0]
    asyncio.run(run())


def _ffmpeg_ok():
    from ym_player import transcode
    return transcode.available()


def _tone_wav():
    """1초짜리 소리 (ffmpeg로 만든 WAV)"""
    return subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                           "-f", "wav", "pipe:1"], capture_output=True, check=True).stdout


def test_cast_to_fake_receiver(monkeypatch, tmp_path):
    """가짜 UPnP 리시버: 찾기 -> 보내기(SetAVTransportURI·Play) -> 리시버처럼 /cast/…mp3 받기 -> 소리 크기 -> 끊기"""
    if not _ffmpeg_ok():
        pytest.skip("ffmpeg 없음")
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    wav = _tone_wav()
    actions = []
    state = {"vol": 30}

    async def desc(request):
        return web.Response(text=DESC, content_type="text/xml")

    async def control(request):
        action = request.headers["SOAPAction"].strip('"').split("#")[1]
        body = await request.text()
        args = dict(re.findall(r"<(\w+)>([^<]*)</\1>", body))
        actions.append((action, args))
        extra = ""
        if action == "SetVolume":
            state["vol"] = int(args["DesiredVolume"])
        if action == "GetVolume":
            extra = f"<CurrentVolume>{state['vol']}</CurrentVolume>"
        if action == "Stop" and len(actions) == 1:
            return web.Response(status=500, text="<s:Envelope><s:Body><s:Fault><detail><UPnPError><errorDescription>"
                                                 "Transition not available</errorDescription></UPnPError></detail></s:Fault></s:Body></s:Envelope>")
        return web.Response(text=f'<s:Envelope xmlns:s="x"><s:Body><u:{action}Response xmlns:u="y">{extra}'
                                 f'</u:{action}Response></s:Body></s:Envelope>', content_type="text/xml")

    async def media(request):
        return web.Response(body=wav, content_type="audio/wav")

    async def run():
        rx = web.Application()
        rx.router.add_get("/dev/desc.xml", desc)
        rx.router.add_post("/dev/avt", control)
        rx.router.add_post("/rc", control)
        rx.router.add_get("/media/tone.wav", media)
        rsrv = TestServer(rx)
        await rsrv.start_server()
        rbase = str(rsrv.make_url("")).rstrip("/")

        client = TestClient(TestServer(server.create_app(require_auth=False)))
        await client.start_server()
        try:
            r = await client.put("/api/admin/cast", json={"receivers": f"{rbase}/dev/desc.xml", "base_url": "http://192.0.2.1:1"})
            assert r.status == 200 and (await r.json())["settings"]["base_url"] == "http://192.0.2.1:1"
            r = await client.put("/api/admin/cast", json={"receivers": f"{rbase}/dev/desc.xml", "bitrate": 128})
            assert r.status == 200
            client.server.app[server.CAST].found_at = 0
            # (테스트에서는 멀티캐스트를 보내지 않는다)
            orig = dlna.ssdp_search
            monkeypatch.setattr(dlna, "ssdp_search", lambda hosts, timeout, multicast: orig(hosts, 0.1, False))

            r = await client.get("/api/cast/receivers?refresh=1")
            body = await r.json()
            assert body["receivers"] == [{"id": "uuid:fake-1", "name": "거실 리시버", "model": "Yamaha RX-V6A"}]
            assert body["session"] is None

            r = await client.post("/api/cast/start", json={"receiver": "uuid:nope", "url": "/x"})
            assert r.status == 404

            r = await client.post("/api/cast/start", json={"receiver": "uuid:fake-1", "url": f"{rbase}/media/tone.wav",
                                                           "start": 0, "live": False, "title": "테스트 <곡>"})
            body = await r.json()
            assert r.status == 200, body
            assert body["session"]["receiver"]["name"] == "거실 리시버" and body["session"]["title"] == "테스트 <곡>"
            names = [a for a, _ in actions]
            assert names == ["Stop", "SetAVTransportURI", "Play"]   # (처음 Stop은 거절돼도 괜찮다)
            uri = actions[1][1]["CurrentURI"]
            assert re.match(r"^http://127\.0\.0\.1:\d+/cast/[\w-]+\.mp3$", uri), uri   # base_url 없으면 리시버 쪽 IP + 듣는 포트
            assert "테스트 &amp;lt;곡&amp;gt;" in actions[1][1]["CurrentURIMetaData"]

            # 리시버처럼 로그인 없이 받아 간다 -> MP3
            path = uri[uri.index("/cast/"):]
            r = await client.head(path)
            assert r.status == 200 and r.headers["Content-Type"] == "audio/mpeg" and "DLNA.ORG_PN=MP3" in r.headers["contentFeatures.dlna.org"]
            r = await client.get(path)
            data = await r.read()
            assert len(data) > 4000 and (data[:3] == b"ID3" or data[0] == 0xFF), data[:8]
            assert (await client.get("/cast/nope.mp3")).status == 404

            r = await client.get("/api/cast/receivers")
            assert (await r.json())["session"]["receiver"]["id"] == "uuid:fake-1"

            r = await client.get("/api/cast/volume")
            assert (await r.json())["volume"] == 30
            r = await client.post("/api/cast/volume", json={"volume": 150})
            assert (await r.json())["volume"] == 100 and state["vol"] == 100

            r = await client.post("/api/cast/stop")
            assert r.status == 200 and actions[-1][0] == "Stop"
            assert (await client.get(path)).status == 404       # 끊으면 주소도 없어진다
            r = await client.get("/api/cast/volume")
            assert r.status == 400

            # 보낼 수 없는 주소
            r = await client.post("/api/cast/start", json={"receiver": "uuid:fake-1", "url": "file:///etc/passwd"})
            assert r.status == 400
        finally:
            await client.close()
            await rsrv.close()
    asyncio.run(run())


def test_cast_source_rewrites_own_urls():
    from ym_player import server

    class T:
        def get_extra_info(self, k):
            return ("0.0.0.0", 8899)

    class R:
        transport = T()
        cookies = {}
        host = "ymp.example.com"
    src, h = server._cast_source(R(), "/api/iptv/tv/stream/1")
    assert src == "http://127.0.0.1:8899/api/iptv/tv/stream/1" and h == {}
    src, _ = server._cast_source(R(), "https://ymp.example.com/api/x?a=1")
    assert src == "http://127.0.0.1:8899/api/x?a=1"
    assert server._cast_source(R(), "http://other/a.m3u8") == ("http://other/a.m3u8", {})
    for bad in ("", "//evil/x", "rtmp://x/y", "file:///etc/passwd"):
        with pytest.raises(ValueError):
            server._cast_source(R(), bad)


def test_lan_ip_towards():
    assert dlna.lan_ip_towards("127.0.0.1") == "127.0.0.1"
    assert socket.inet_aton(dlna.lan_ip_towards("127.0.0.1"))
