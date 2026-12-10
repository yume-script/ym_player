"""스트림 중계(/api/stream)가 일반 사용자에게 서버 안쪽·집 안 주소를 대신 열어 주지 않는지 (netguard.py)."""
import asyncio

import pytest

from ym_player import auth, config_store, netguard

pytest.importorskip("aiohttp")


@pytest.fixture
def data(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MP_USER", raising=False)
    monkeypatch.delenv("MP_PASSWORD", raising=False)
    monkeypatch.delenv("MP_STREAM_ALLOW", raising=False)
    auth._fails.clear()
    return tmp_path


def test_ip_blocked():
    for ip in ("127.0.0.1", "10.1.2.3", "192.168.0.10", "172.20.0.1", "169.254.169.254", "0.0.0.0", "::1",
               "fc00::1", "fe80::1", "::ffff:127.0.0.1", "100.64.0.1", "239.1.1.1", "garbage"):
        assert netguard.ip_blocked(ip), ip
    for ip in ("8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"):
        assert not netguard.ip_blocked(ip), ip


def test_policy_check_url_and_env():
    allowed = {("192.168.0.5", 9981), ("nas.lan", None)}
    pol = netguard.Policy(lambda: allowed)
    pol.check_url("http://8.8.8.8/x.m3u8")
    pol.check_url("http://192.168.0.5:9981/stream/1")            # 소스로 넣은 호스트:포트
    pol.check_url("http://example.com/live")                     # 호스트 이름은 연결할 때 DNS로 본다
    for bad in ("http://192.168.0.5:22/", "http://127.0.0.1:8899/api/config", "http://[::1]/",
                "http://169.254.169.254/latest/meta-data/", "http://localhost:8080/", "file:///etc/passwd"):
        with pytest.raises(netguard.Blocked):
            pol.check_url(bad)
    assert pol.allowed("NAS.lan", 1234)
    assert netguard.env_allowed("nas.lan, 10.0.0.2:8000, http://tv.lan:9981, ,") == {
        ("nas.lan", None), ("10.0.0.2", 8000), ("tv.lan", 9981)}


def test_guard_resolver():
    class Fake:
        def __init__(self, ip):
            self.ip = ip

        async def resolve(self, host, port=0, *a, **k):
            return [{"hostname": host, "host": self.ip, "port": port, "family": 2, "proto": 0, "flags": 0}]

        async def close(self):
            pass

    pol = netguard.Policy(lambda: {("tv.lan", 80)})

    async def main():
        assert (await netguard.GuardResolver(pol, Fake("8.8.8.8")).resolve("ok.example", 80))[0]["host"] == "8.8.8.8"
        with pytest.raises(OSError):
            await netguard.GuardResolver(pol, Fake("127.0.0.1")).resolve("rebind.example", 80)
        assert await netguard.GuardResolver(pol, Fake("192.168.0.9")).resolve("tv.lan", 80)   # 소스로 넣은 곳
        with pytest.raises(OSError):
            await netguard.GuardResolver(pol, Fake("192.168.0.9")).resolve("tv.lan", 22)
    asyncio.run(main())


def test_stream_proxy_guard(data, monkeypatch):
    """일반 사용자: 소스에 없는 안쪽 주소·리다이렉트로 안쪽에 가는 것은 403. 소스에 넣은 주소·MP_STREAM_ALLOW·관리자는 된다"""
    from aiohttp import CookieJar, web
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    async def secret(request):
        return web.Response(text="SECRET")

    async def main():
        inner = web.Application()
        inner.router.add_get("/secret", secret)
        isrv = TestServer(inner)
        await isrv.start_server()
        ibase = str(isrv.make_url("")).rstrip("/")

        async def go(request):
            raise web.HTTPFound(f"{ibase}/secret")

        async def live(request):
            return web.Response(text="#EXTM3U\n#EXTINF:6,\nseg1.ts\n", content_type="application/vnd.apple.mpegurl")

        hop = web.Application()   # 다른 포트의 "허락된" 서버가 안쪽으로 리다이렉트
        hop.router.add_get("/go", go)
        hop.router.add_get("/live.m3u8", live)
        hsrv = TestServer(hop)
        await hsrv.start_server()
        hbase = str(hsrv.make_url("")).rstrip("/")

        auth.create_user("boss", "bosspass", "admin")
        auth.create_user("kim", "kimpass", "user")
        cfg = config_store.load()
        config_store.replace_sources(cfg, [{"id": "tv", "type": "iptv", "name": "TV",
                                            "m3u_text": f"#EXTM3U\n#EXTINF:-1,뉴스\n{hbase}/live.m3u8\n"}])
        config_store.save(cfg)
        app = server.create_app(require_auth=True)
        kim = TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True))
        await kim.start_server()
        boss = TestClient(kim.server, cookie_jar=CookieJar(unsafe=True))
        try:
            assert (await kim.post("/api/auth/login", json={"username": "kim", "password": "kimpass"})).status == 200
            assert (await boss.post("/api/auth/login", json={"username": "boss", "password": "bosspass"})).status == 200
            own = str(kim.make_url("/api/config"))
            for url in (f"{ibase}/secret", own, "http://169.254.169.254/latest/meta-data/", f"{hbase}/go"):
                r = await kim.get("/api/stream", params={"url": url})
                assert r.status == 403, (url, r.status, await r.text())
                assert "SECRET" not in await r.text()
            r = await kim.get("/api/stream/probe", params={"url": f"{ibase}/secret"})
            assert r.status == 403
            # 소스(IPTV M3U)에 넣은 집 안 주소는 그대로 중계
            r = await kim.get("/api/stream", params={"url": f"{hbase}/live.m3u8"})
            assert r.status == 200 and "/api/stream?url=" in await r.text()
            # 관리자는 예전처럼
            r = await boss.get("/api/stream", params={"url": f"{ibase}/secret"})
            assert r.status == 200 and await r.text() == "SECRET"
            # MP_STREAM_ALLOW에 넣으면 일반 사용자도
            monkeypatch.setenv("MP_STREAM_ALLOW", ibase.split("://", 1)[1])
            r = await kim.get("/api/stream", params={"url": f"{ibase}/secret"})
            assert r.status == 200 and await r.text() == "SECRET"
        finally:
            await kim.close()
            await boss.close()
            await isrv.close()
            await hsrv.close()
    asyncio.run(main())
