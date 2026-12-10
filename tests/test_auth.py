"""로그인/다중 사용자 - 첫 관리자 만들기, 로그인·쿠키, 관리자만 되는 것, 일반 사용자 제한."""
import asyncio

import pytest

from ym_player import auth, config_store

pytest.importorskip("aiohttp")


@pytest.fixture
def data(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MP_USER", raising=False)
    monkeypatch.delenv("MP_PASSWORD", raising=False)
    auth._fails.clear()
    return tmp_path


def run(flow, require_auth=True):
    from aiohttp import CookieJar
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server

    async def main():
        app = server.create_app(require_auth=require_auth)
        # 테스트 서버는 127.0.0.1(IP 주소)이라 기본 쿠키 저장소가 쿠키를 버린다 -> unsafe=True
        client = TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True))
        await client.start_server()
        try:
            await flow(client, app)
        finally:
            await client.close()
    asyncio.run(main())


def test_password_store_and_token(data):
    u = auth.create_user("yume", "secret1", "admin")
    assert u == {"username": "yume", "role": "admin", "access": None}
    raw = auth.load_users()[0]
    assert "secret1" not in str(raw) and len(raw["hash"]) == 64  # 해시만 저장
    assert auth.verify_password("YUME", "secret1")["username"] == "yume"  # 아이디는 대소문자 무시
    assert auth.verify_password("yume", "wrong") is None and auth.verify_password("nobody", "x") is None

    token = auth.make_token(raw)
    assert auth.user_from_token(token)["username"] == "yume"
    assert auth.user_from_token(token[:-2] + "xx") is None          # 서명 위조
    assert auth.user_from_token("garbage") is None
    auth.update_user("yume", password="newpass")
    assert auth.user_from_token(token) is None                      # 비밀번호 바꾸면 기존 쿠키 무효

    with pytest.raises(auth.AuthError):
        auth.create_user("yume", "another", "user")                 # 중복
    with pytest.raises(auth.AuthError):
        auth.create_user("x", "secret1")                            # 아이디 너무 짧음
    with pytest.raises(auth.AuthError):
        auth.create_user("kim", "123")                              # 비밀번호 너무 짧음
    with pytest.raises(auth.AuthError):
        auth.update_user("yume", role="user")                       # 마지막 관리자
    with pytest.raises(auth.AuthError):
        auth.delete_user("yume")


def test_env_bootstrap(data, monkeypatch):
    monkeypatch.setenv("MP_USER", "boss")
    monkeypatch.setenv("MP_PASSWORD", "bosspass")
    assert auth.bootstrap_from_env() == {"username": "boss", "role": "admin", "access": None}
    assert auth.bootstrap_from_env() is None  # 이미 사용자가 있으면 아무것도 안 함


def test_setup_login_and_permissions(data):
    async def flow(c, app):
        # 로그인 전: 화면은 /login으로, API는 401, 로그인 화면/정적 파일은 열림
        r = await c.get("/", allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == "/login"
        assert (await c.get("/api/config")).status == 401
        assert (await c.get("/login")).status == 200
        assert (await c.get("/static/js/login.js")).status == 200
        st = await (await c.get("/api/auth/state")).json()
        assert st["setup"] is True and st["user"] is None

        # 첫 관리자 만들기 -> 바로 로그인됨. 두 번째 setup은 막힘
        r = await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw", "remember": True})
        assert r.status == 200 and auth.COOKIE in r.cookies
        assert "HttpOnly" in r.headers["Set-Cookie"] and "SameSite=Lax" in r.headers["Set-Cookie"]
        assert (await c.post("/api/auth/setup", json={"username": "evil", "password": "evilpw"})).status == 403
        me = await (await c.get("/api/auth/me")).json()
        assert me["user"] == {"username": "admin", "role": "admin", "access": None}

        # 관리자: 소스 저장, 사용자 추가
        r = await c.put("/api/config", json={"sources": [
            {"id": "tv", "type": "iptv", "name": "개인", "m3u": "http://nas/list.m3u?apikey=KEY", "epg": "http://nas/epg.xml"},
            {"id": "px", "type": "plex", "name": "집", "url": "http://plex:32400", "token": "TOK", "hidden_libraries": ["3"]},
            {"id": "tg", "type": "telegram", "name": "텔레", "api_id": "111", "api_hash": "H", "channels": [{"id": 7, "title": "채널"}]},
        ]})
        assert r.status == 200
        r = await c.post("/api/users", json={"username": "kim", "password": "kimpass", "role": "user"})
        assert r.status == 200
        users = (await (await c.get("/api/users")).json())["users"]
        assert {u["username"]: u["role"] for u in users} == {"admin": "admin", "kim": "user"}

        # 로그아웃 -> 401
        await c.post("/api/auth/logout")
        c.session.cookie_jar.clear()
        assert (await c.get("/api/auth/me")).status == 401

        # 일반 사용자로 로그인 (틀린 비밀번호 먼저)
        assert (await c.post("/api/auth/login", json={"username": "kim", "password": "nope"})).status == 401
        r = await c.post("/api/auth/login", json={"username": "kim", "password": "kimpass"})
        assert r.status == 200 and "Max-Age" not in r.headers["Set-Cookie"]  # 로그인 유지 안 하면 세션 쿠키

        # 설정은 볼 수 있는 것만: 주소/키/API ID 없음
        cfg = await (await c.get("/api/config")).json()
        # (client_id는 무작위 UUID라 "111" 같은 글자가 우연히 들어 있을 수 있어 빼고 본다 - 실제로 CI가 그렇게 한 번 실패)
        text = str({k: v for k, v in cfg.items() if k != "client_id"})
        assert "api_id" not in text and "api_hash" not in text
        for secret in ("KEY", "nas", "plex:32400", "111", "TOK"):
            assert secret not in text
        by_id = {s["id"]: s for s in cfg["sources"]}
        assert by_id["tv"]["has_epg"] is True and by_id["px"]["hidden_libraries"] == ["3"]
        assert by_id["tg"]["channels"] == [{"id": 7, "title": "채널"}]

        # 관리자 전용은 전부 403
        assert (await c.put("/api/config", json={"sources": []})).status == 403
        assert (await c.get("/api/users")).status == 403
        assert (await c.post("/api/users", json={"username": "lee", "password": "leepass"})).status == 403
        assert (await c.delete("/api/users/admin")).status == 403
        assert (await c.post("/api/plex-auth/pin")).status == 403
        assert (await c.get("/api/tg/tg/status")).status == 403
        assert (await c.post("/api/tg/tg/code", json={})).status == 403
        assert (await c.get("/api/tg/tg/channels")).status == 403
        # Plex 중계: 일반 사용자는 읽기와 자막 선택 저장만
        assert (await c.delete("/api/plex/px/library/metadata/1")).status == 403
        assert (await c.post("/api/plex/px/library/sections/1/refresh")).status == 403
        assert (await c.put("/api/plex/px/:/prefs")).status == 403

        # 내 비밀번호 변경
        assert (await c.post("/api/auth/password", json={"current": "bad", "new": "kimpass2"})).status == 400
        r = await c.post("/api/auth/password", json={"current": "kimpass", "new": "kimpass2"})
        assert r.status == 200
        assert (await c.get("/api/auth/me")).status == 200  # 이 기기는 새 쿠키로 계속 로그인

    run(flow)


def test_admin_can_manage_users_and_stale_sessions_die(data):
    async def flow(c, app):
        await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw"})
        await c.post("/api/users", json={"username": "kim", "password": "kimpass"})
        kim = auth.find_user("kim")
        kim_cookie = auth.make_token(kim)

        assert (await c.delete("/api/users/admin")).status == 400       # 자기 자신
        assert (await c.put("/api/users/admin", json={"role": "user"})).status == 400  # 마지막 관리자
        r = await c.put("/api/users/kim", json={"role": "admin"})
        assert (await r.json())["user"]["role"] == "admin"
        await c.put("/api/users/kim", json={"password": "reset99"})     # 관리자가 비밀번호 초기화
        assert auth.user_from_token(kim_cookie) is None                 # kim의 기존 로그인은 끊김
        await c.delete("/api/users/kim")
        assert auth.find_user("kim") is None

    run(flow)


def test_login_throttle(data):
    async def flow(c, app):
        auth.create_user("admin", "adminpw", "admin")
        for _ in range(auth.FAIL_LIMIT):
            await c.post("/api/auth/login", json={"username": "admin", "password": "x"})
        r = await c.post("/api/auth/login", json={"username": "admin", "password": "adminpw"})
        assert r.status == 429  # 맞는 비밀번호여도 잠시 막힘

    auth.FAIL_LIMIT, old = 3, auth.FAIL_LIMIT
    try:
        run(flow)
    finally:
        auth.FAIL_LIMIT = old


def test_login_throttle_behind_proxy(data, monkeypatch):
    """믿는 프록시(기본 127.0.0.1) 뒤: X-Forwarded-For의 진짜 IP마다 따로 센다 - 한 사람이 틀려도 다른 사람은 로그인된다"""
    async def flow(c, app):
        auth.create_user("admin", "adminpw", "admin")
        bad = {"X-Forwarded-For": "203.0.113.9"}
        for _ in range(auth.FAIL_LIMIT):
            await c.post("/api/auth/login", json={"username": "admin", "password": "x"}, headers=bad)
        assert (await c.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}, headers=bad)).status == 429
        # 왼쪽 값을 꾸며도 프록시가 붙인 오른쪽 값(진짜 IP)으로 센다
        spoof = {"X-Forwarded-For": "1.2.3.4, 203.0.113.9"}
        assert (await c.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}, headers=spoof)).status == 429
        good = {"X-Forwarded-For": "198.51.100.7"}
        assert (await c.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}, headers=good)).status == 200

    monkeypatch.delenv("MP_TRUSTED_PROXIES", raising=False)
    auth.FAIL_LIMIT, old = 3, auth.FAIL_LIMIT
    try:
        run(flow)
    finally:
        auth.FAIL_LIMIT = old


def test_forwarded_for_ignored_from_untrusted(data, monkeypatch):
    """믿는 프록시가 아닌 곳에서 온 X-Forwarded-For는 무시 (IP를 바꿔 가며 제한을 피하지 못하게)"""
    async def flow(c, app):
        auth.create_user("admin", "adminpw", "admin")
        for i in range(auth.FAIL_LIMIT):
            await c.post("/api/auth/login", json={"username": "admin", "password": "x"},
                         headers={"X-Forwarded-For": f"203.0.113.{i}"})
        r = await c.post("/api/auth/login", json={"username": "admin", "password": "adminpw"},
                         headers={"X-Forwarded-For": "198.51.100.7"})
        assert r.status == 429

    monkeypatch.setenv("MP_TRUSTED_PROXIES", "10.9.9.9")
    auth.FAIL_LIMIT, old = 3, auth.FAIL_LIMIT
    try:
        run(flow)
    finally:
        auth.FAIL_LIMIT = old


def test_client_ip_and_https():
    from types import SimpleNamespace

    from multidict import CIMultiDict

    from ym_player import server

    def req(remote, xff=None, proto=None, secure=False):
        h = CIMultiDict()
        if xff:
            h["X-Forwarded-For"] = xff
        if proto:
            h["X-Forwarded-Proto"] = proto
        return SimpleNamespace(remote=remote, headers=h, secure=secure)

    assert server.client_ip(req("127.0.0.1", "203.0.113.5")) == "203.0.113.5"
    assert server.client_ip(req("127.0.0.1", "evil, 203.0.113.5, 127.0.0.1")) == "203.0.113.5"
    assert server.client_ip(req("127.0.0.1", "not-an-ip")) == "127.0.0.1"
    assert server.client_ip(req("127.0.0.1")) == "127.0.0.1"
    assert server.client_ip(req("192.0.2.1", "203.0.113.5")) == "192.0.2.1"   # 기본 목록에 없는 곳
    assert server.client_ip(req("::ffff:127.0.0.1", "203.0.113.5")) == "203.0.113.5"
    nets = server._trusted_proxies("172.16.0.0/12, bad, ::1")
    assert [str(n) for n in nets] == ["172.16.0.0/12", "::1/128"]
    assert server.request_is_https(req("127.0.0.1", proto="https"))
    assert server.request_is_https(req("127.0.0.1", secure=True))
    assert not server.request_is_https(req("127.0.0.1", proto="http"))


def test_session_cookie_secure_behind_https_proxy(data):
    async def flow(c, app):
        auth.create_user("admin", "adminpw", "admin")
        r = await c.post("/api/auth/login", json={"username": "admin", "password": "adminpw"},
                         headers={"X-Forwarded-Proto": "https"})
        assert r.status == 200 and "Secure" in r.headers["Set-Cookie"]
        r = await c.post("/api/auth/login", json={"username": "admin", "password": "adminpw"})
        assert r.status == 200 and "Secure" not in r.headers["Set-Cookie"]

    run(flow)


def test_password_change_throttle(data):
    """비밀번호 바꾸기의 "지금 비밀번호"도 계속 틀리면 잠시 막힌다 (쿠키를 훔친 사람이 비밀번호를 알아내지 못하게)"""
    async def flow(c, app):
        auth.create_user("admin", "adminpw", "admin")
        await c.post("/api/auth/login", json={"username": "admin", "password": "adminpw"})
        for _ in range(auth.FAIL_LIMIT):
            r = await c.post("/api/auth/password", json={"current": "x", "new": "newpass1"})
            assert r.status == 400
        r = await c.post("/api/auth/password", json={"current": "adminpw", "new": "newpass1"})
        assert r.status == 429
        assert auth.verify_password("admin", "adminpw")

    auth.FAIL_LIMIT, old = 3, auth.FAIL_LIMIT
    try:
        run(flow)
    finally:
        auth.FAIL_LIMIT = old


def test_login_does_not_block_event_loop(data, monkeypatch):
    """비밀번호 해시 계산은 스레드에서 - 그동안 다른 요청이 답을 받는다"""
    import threading
    import time as _time

    real = auth.verify_password
    seen = {}

    def slow(name, pw):
        seen["thread"] = threading.current_thread() is not threading.main_thread()
        _time.sleep(0.4)
        return real(name, pw)

    async def flow(c, app):
        auth.create_user("admin", "adminpw", "admin")
        login = asyncio.ensure_future(c.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}))
        await asyncio.sleep(0.1)
        t0 = _time.monotonic()
        r = await c.get("/api/auth/state")
        assert r.status == 200 and _time.monotonic() - t0 < 0.3
        assert (await login).status == 200

    monkeypatch.setattr(auth, "verify_password", slow)
    run(flow)
    assert seen["thread"]


def test_fail_records_bounded(monkeypatch):
    auth._fails.clear()
    monkeypatch.setattr(auth, "FAIL_KEYS_MAX", 5)
    for i in range(20):
        auth.record_failure(f"10.0.0.{i}")
    assert len(auth._fails) <= 5 and "10.0.0.19" in auth._fails
    auth._fails.clear()


def test_backup_users_iterations_range(data):
    auth.create_user("admin", "adminpw", "admin")
    users = auth.load_users()
    assert auth.clean_backup_users(users)[0]["iterations"] == auth.ITERATIONS
    for bad in (10 ** 12, 1):
        with pytest.raises(auth.AuthError):
            auth.clean_backup_users([{**users[0], "iterations": bad}])


def test_concurrent_user_updates_keep_all(data):
    """동시에 여러 사용자를 만들어도 하나도 사라지지 않는다 (읽기-고치기-저장을 한 번에)"""
    import threading

    auth.create_user("admin", "adminpw", "admin")
    threads = [threading.Thread(target=auth.create_user, args=(f"user{i}", "secret1")) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(auth.load_users()) == 9


def test_access_clean_and_checks():
    assert auth.clean_access(None) is None and auth.clean_access({"sources": "x"}) is None
    acc = auth.clean_access({"sources": ["px", "tv", ""], "libraries": {"px": [2, "1", "1"], "gone": ["9"]}})
    assert acc == {"sources": ["px", "tv"], "libraries": {"px": ["1", "2"]}}
    kid = {"role": "user", "access": acc}
    assert auth.can_source(kid, "px") and not auth.can_source(kid, "tg")
    assert auth.allowed_libraries(kid, "px") == {"1", "2"} and auth.allowed_libraries(kid, "tv") is None
    admin = {"role": "admin", "access": acc}
    assert auth.can_source(admin, "tg") and auth.allowed_libraries(admin, "px") is None


def _fake_plex():
    """섹션 1(만화), 2(성인) 두 라이브러리를 가진 가짜 Plex."""
    from aiohttp import web

    def meta(rk, sec, **kw):
        return {"ratingKey": str(rk), "librarySectionID": sec, "title": f"t{rk}", **kw}

    items = {
        "10": meta(10, 1, Media=[{"Part": [{"id": 100, "key": "/library/parts/100/1/a.mp4",
                                           "Stream": [{"id": 1000, "streamType": 3}]}]}]),
        "20": meta(20, 2, Media=[{"Part": [{"id": 200, "key": "/library/parts/200/1/b.mp4"}]}]),
    }

    async def handle(request):
        path = request.path
        if path == "/library/sections":
            return web.json_response({"MediaContainer": {"Directory": [
                {"key": "1", "type": "movie", "title": "만화"}, {"key": "2", "type": "movie", "title": "성인"}]}})
        if path == "/hubs":
            return web.json_response({"MediaContainer": {"Hub": [
                {"title": "최근", "Metadata": [items["10"], items["20"]]},
                {"title": "성인만", "Metadata": [items["20"]]}]}})
        if path.startswith("/library/metadata/"):
            rk = path.split("/")[3]
            if rk not in items:
                return web.json_response({}, status=404)
            if path.endswith("/thumb/1"):
                return web.Response(body=b"IMG", content_type="image/jpeg")
            return web.json_response({"MediaContainer": {"Metadata": [items[rk]]}})
        if path.startswith("/library/parts/") or path.startswith("/library/streams/") or path.startswith("/photo/"):
            return web.Response(body=b"DATA", content_type="application/octet-stream")
        if path.startswith("/library/sections/"):
            return web.json_response({"MediaContainer": {"librarySectionID": int(path.split("/")[3]), "Metadata": []}})
        if path.startswith("/video/:/transcode/universal/") or path == "/:/timeline":
            return web.Response(text="ok")
        return web.Response(status=404)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handle)
    return app


def test_user_access_limits_sources_and_plex_libraries(data):
    from aiohttp.test_utils import TestServer

    async def flow(c, app):
        origin = TestServer(_fake_plex())
        await origin.start_server()
        try:
            await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw"})
            await c.put("/api/config", json={"sources": [
                {"id": "px", "type": "plex", "name": "집", "url": str(origin.make_url("")).rstrip("/"), "token": "T"},
                {"id": "tv", "type": "iptv", "name": "TV", "m3u": "http://127.0.0.1:9/x.m3u"},
                {"id": "tg", "type": "telegram", "name": "텔레", "api_id": "1", "api_hash": "H"},
            ]})
            await c.post("/api/users", json={"username": "kid", "password": "kidpass"})
            r = await c.put("/api/users/kid", json={"access": {"sources": ["px"], "libraries": {"px": ["1"]}}})
            assert (await r.json())["user"]["access"] == {"sources": ["px"], "libraries": {"px": ["1"]}}
            # 비밀번호만 바꾸는 요청은 access를 건드리지 않는다
            await c.put("/api/users/kid", json={"password": "kidpass"})
            assert auth.find_user("kid")["access"]["sources"] == ["px"]

            await c.post("/api/auth/logout")
            c.session.cookie_jar.clear()
            await c.post("/api/auth/login", json={"username": "kid", "password": "kidpass"})

            cfg = await (await c.get("/api/config")).json()
            assert [s["id"] for s in cfg["sources"]] == ["px"]
            assert cfg["sources"][0]["allowed_libraries"] == ["1"]
            assert (await c.get("/api/iptv/tv/channels")).status == 404
            assert (await c.get("/api/tg/tg/videos")).status == 404

            j = await (await c.get("/api/plex/px/library/sections")).json()
            assert [d["key"] for d in j["MediaContainer"]["Directory"]] == ["1"]
            j = await (await c.get("/api/plex/px/hubs")).json()
            hubs = j["MediaContainer"]["Hub"]
            assert [h["title"] for h in hubs] == ["최근"] and [m["ratingKey"] for m in hubs[0]["Metadata"]] == ["10"]

            assert (await c.get("/api/plex/px/library/sections/1/all")).status == 200
            assert (await c.get("/api/plex/px/library/sections/2/all")).status == 403
            assert (await c.get("/api/plex/px/hubs/sections/2")).status == 403
            assert (await c.get("/api/plex/px/library/metadata/10")).status == 200
            assert (await c.get("/api/plex/px/library/metadata/20")).status == 403
            assert (await c.get("/api/plex/px/library/metadata/20/thumb/1")).status == 403
            assert (await c.get("/api/plex/px/photo/:/transcode", params={"url": "/library/metadata/10/thumb/1"})).status == 200
            assert (await c.get("/api/plex/px/photo/:/transcode", params={"url": "/library/metadata/20/thumb/1"})).status == 403
            # 원본 파일/자막은 보여준 항목의 것만
            assert (await c.get("/api/plex/px/library/parts/100/1/a.mp4")).status == 200
            assert (await c.get("/api/plex/px/library/parts/200/1/b.mp4")).status == 403
            assert (await c.get("/api/plex-sub/px", params={"path": "/library/streams/1000"})).status == 200
            assert (await c.get("/api/plex-sub/px", params={"path": "/library/streams/1001"})).status == 403
            tc = "/api/plex/px/video/:/transcode/universal/start.m3u8"
            assert (await c.get(tc, params={"path": "/library/metadata/10"})).status == 200
            assert (await c.get(tc, params={"path": "/library/metadata/20"})).status == 403
            assert (await c.get("/api/plex/px/:/timeline", params={"ratingKey": "20", "key": "/library/metadata/20"})).status == 403
            assert (await c.get("/api/plex/px/:/timeline", params={"ratingKey": "10", "key": "/library/metadata/10"})).status == 200
            # 정해 둔 길 밖은 막힘
            assert (await c.get("/api/plex/px/library/all")).status == 403
            assert (await c.get("/api/plex/px/status/sessions")).status == 403
        finally:
            await origin.close()

    run(flow)


def test_prefs_are_per_user(data):
    async def flow(c, app):
        await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw"})
        await c.post("/api/users", json={"username": "kim", "password": "kimpass"})
        assert (await (await c.get("/api/me/prefs")).json())["prefs"] == {}
        r = await c.put("/api/me/prefs", json={"fav_channels": ["tv:1", "tv:2", "tv:1"]})
        assert (await r.json())["prefs"] == {"fav_channels": ["tv:1", "tv:2"]}
        assert (await c.put("/api/me/prefs", json={"evil": 1})).status == 400
        assert (await c.put("/api/me/prefs", json={"fav_channels": "x"})).status == 400

        await c.post("/api/auth/logout")
        c.session.cookie_jar.clear()
        await c.post("/api/auth/login", json={"username": "kim", "password": "kimpass"})
        assert (await (await c.get("/api/me/prefs")).json())["prefs"] == {}  # 남의 즐겨찾기는 안 보임
        await c.put("/api/me/prefs", json={"fav_channels": ["tv:9"]})
        from ym_player import prefs
        assert prefs.get("ADMIN")["fav_channels"] == ["tv:1", "tv:2"]
        assert prefs.get("kim")["fav_channels"] == ["tv:9"]
        # 사이드바 순서 (사람마다)
        r = await c.put("/api/me/prefs", json={"nav_order": {"sources": ["tg", "px", "tg"], "libs": {"px": ["2", "1"], "bad": "x"}}})
        assert (await r.json())["prefs"]["nav_order"] == {"sources": ["tg", "px"], "libs": {"px": ["2", "1"]}}
        assert (await c.put("/api/me/prefs", json={"nav_order": "x"})).status == 400
        r = await c.put("/api/me/prefs", json={"home_hidden": ["br", "rc", "br"]})        # 홈에 안 보일 소스
        assert (await r.json())["prefs"]["home_hidden"] == ["br", "rc"]
        r = await c.put("/api/me/prefs", json={"home_recent_libs": {"px": ["1", "1", "3"], "tg": [], "bad": "x"}})   # 최근 추가에 쓸 라이브러리
        assert (await r.json())["prefs"]["home_recent_libs"] == {"px": ["1", "3"], "tg": []}
        assert (await c.put("/api/me/prefs", json={"home_recent_libs": ["px"]})).status == 400
        r = await c.put("/api/me/prefs", json={"home_recent_rows": {"px": ["1"]}})               # 따로 한 줄로 볼 라이브러리
        assert (await r.json())["prefs"]["home_recent_rows"] == {"px": ["1"]}
        assert (await (await c.put("/api/me/prefs", json={"nav_order": {}})).json())["prefs"]["nav_order"] == {}
        assert "nav_order" not in prefs.get("admin")

    run(flow)


def test_backup_restore_and_status(data):
    from aiohttp.test_utils import TestServer

    async def flow(c, app):
        origin = TestServer(_fake_plex())
        await origin.start_server()
        try:
            await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw"})
            await c.post("/api/users", json={"username": "kim", "password": "kimpass"})
            await c.put("/api/config", json={"sources": [
                {"id": "px", "type": "plex", "name": "집", "url": str(origin.make_url("")).rstrip("/"), "token": "T"},
                {"id": "tv", "type": "iptv", "name": "TV", "m3u": "http://127.0.0.1:9/x.m3u"},
                {"id": "kr", "type": "kradio", "name": "공중파 라디오"},
            ]})
            from ym_player import server
            app[server.KRADIO].base = "http://127.0.0.1:9/"   # 저장소에 닿지 않게
            await c.put("/api/me/prefs", json={"fav_channels": ["tv:1"]})

            st = await (await c.get("/api/admin/status")).json()
            by_id = {s["id"]: s for s in st["sources"]}
            assert by_id["px"]["ok"] is False  # 가짜 Plex에는 /identity가 없다
            assert by_id["tv"]["ok"] is False and st["server"]["users"] == 2
            # 공중파 라디오는 자기 방법으로 점검한다 (예전엔 텔레그램으로 점검해 "Telegram API ID…" 오류가 났다)
            assert "Telegram" not in by_id["kr"]["detail"] and "채널" in by_id["kr"]["detail"]

            r = await c.get("/api/admin/backup")
            assert r.status == 200 and "attachment" in r.headers["Content-Disposition"]
            backup = await r.json()
            assert backup["format"] == "ym_player-backup" and backup["config"]["sources"][0]["token"] == "T"
            assert {u["username"] for u in backup["users"]} == {"admin", "kim"}

            # 바꿔 놓고 복원하면 돌아온다
            await c.put("/api/config", json={"sources": []})
            await c.delete("/api/users/kim")
            assert (await c.post("/api/admin/restore", json={"format": "nope"})).status == 400
            bad = {**backup, "users": [{**u, "role": "user"} for u in backup["users"]]}
            assert (await c.post("/api/admin/restore", json=bad)).status == 400  # 관리자 없음
            r = await c.post("/api/admin/restore", json=backup)
            res = await r.json()
            assert r.status == 200 and res["still_logged_in"] and res["users"] == 2
            assert config_store.get_source(config_store.load(), "px")["token"] == "T"
            assert auth.verify_password("kim", "kimpass")
            assert (await (await c.get("/api/me/prefs")).json())["prefs"]["fav_channels"] == ["tv:1"]

            # 일반 사용자는 못 함
            await c.post("/api/auth/logout")
            c.session.cookie_jar.clear()
            await c.post("/api/auth/login", json={"username": "kim", "password": "kimpass"})
            for path in ("/api/admin/status", "/api/admin/backup", "/api/admin/logs", "/api/admin/logs/download"):
                assert (await c.get(path)).status == 403
            assert (await c.post("/api/admin/restore", json=backup)).status == 403
        finally:
            await origin.close()

    run(flow)


def test_admin_logs(data, tmp_path):
    import logging

    async def flow(c, app):
        await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw"})
        lg = logging.getLogger("ym_player.test")
        lg.setLevel(logging.INFO)
        lg.info("보통 로그 하나")
        lg.warning("경고 로그 둘")
        logging.getLogger("aiohttp.access").info("GET / 200")   # 접속 기록은 빠진다
        res = await (await c.get("/api/admin/logs")).json()
        msgs = [it["message"] for it in res["items"]]
        assert "보통 로그 하나" in msgs and "경고 로그 둘" in msgs and "GET / 200" not in msgs
        last = res["last"]
        warn = await (await c.get("/api/admin/logs?level=WARNING")).json()
        assert all(it["level"] in ("WARNING", "ERROR", "CRITICAL") for it in warn["items"])
        assert "경고 로그 둘" in [it["message"] for it in warn["items"]]
        found = await (await c.get("/api/admin/logs?q=보통")).json()
        assert [it["message"] for it in found["items"]] == ["보통 로그 하나"]
        # after: 새 줄만
        lg.info("새 줄 셋")
        new = await (await c.get(f"/api/admin/logs?after={last}")).json()
        assert [it["message"] for it in new["items"]] == ["새 줄 셋"]
        assert (await c.get("/api/admin/logs?after=x")).status == 400
        r = await c.get("/api/admin/logs/download")
        assert r.status == 200 and "attachment" in r.headers["Content-Disposition"]
        assert "새 줄 셋" in await r.text()

    run(flow)


def test_logs_survive_restart(data, tmp_path):
    """지난 실행의 로그 파일을 읽어 로그 탭과 상태 탭의 최근 경고를 채운다 (업데이트·재시작해도 비지 않게)"""
    import logging
    from ym_player import server
    path = server.log_file_path()
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".1", "w", encoding="utf-8") as f:
        f.write("2026-11-13 10:00:00,001 INFO ym_player: 아주 예전 줄\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write("2026-11-14 01:02:03,123 INFO ym_player.telegram: 지난번 줄\n"
                "2026-11-14 01:02:04,000 ERROR ym_player: 오류 났음\nTraceback (most recent call last):\n  File x\n"
                "엉뚱한 줄 없이 시작하는 것도 앞 줄에 붙음\n")
    buf, recent = server._LogBuffer(), server.RECENT
    old_logs, server.LOGS = server.LOGS, buf
    try:
        recent.items.clear()
        server.setup_file_log()
        msgs = [it["message"].split("\n")[0] for it in buf.items]
        assert msgs[:3] == ["아주 예전 줄", "지난번 줄", "오류 났음"]
        assert "Traceback" in buf.items[2]["message"] and buf.items[2]["level"] == "ERROR"
        assert [it["id"] for it in buf.items][:3] == [1, 2, 3]
        assert any(w["message"].startswith("오류 났음") for w in recent.items)
        assert buf.query(level="ERROR")[0]["logger"] == "ym_player"
    finally:
        server.LOGS = old_logs
        root = logging.getLogger()
        for h in list(root.handlers):
            if isinstance(h, logging.FileHandler):
                root.removeHandler(h)
                h.close()


def test_branding_title_and_icon(data):
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

    async def flow(c, app):
        # 로그인 전에도 이름/아이콘은 보인다 (로그인 화면이 씀)
        b = await (await c.get("/api/branding")).json()
        assert b["title"] == "YMPlayer" and b["icon_url"] is None
        assert "<title>로그인 · YMPlayer</title>" in await (await c.get("/login")).text()
        assert (await c.get("/brand/icon")).status == 404

        await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw"})
        r = await c.put("/api/admin/branding", json={"title": "우리집 <극장>"})
        assert (await r.json())["title"] == "우리집 <극장>"
        assert (await c.put("/api/admin/branding", json={"title": "x" * 41})).status == 400
        page = await (await c.get("/")).text()
        assert "<title>우리집 &lt;극장&gt;</title>" in page and '<span class="brand-name">우리집 &lt;극장&gt;</span>' in page
        assert "__BRAND" not in page

        assert (await c.put("/api/admin/branding/icon", data=b"<svg onload=alert(1)>")).status == 400
        assert (await c.put("/api/admin/branding/icon", data=b"x" * (600 * 1024))).status == 400
        r = await c.put("/api/admin/branding/icon", data=png)
        icon = (await r.json())["icon_url"]
        assert icon.startswith("/brand/icon?v=")
        r = await c.get("/brand/icon")
        assert r.status == 200 and r.content_type == "image/png" and await r.read() == png
        page = await (await c.get("/")).text()
        assert 'class="brand-mark has-img"' in page and f'<link rel="icon" href="{icon}">' in page

        # 일반 사용자는 못 바꾼다
        await c.post("/api/users", json={"username": "kim", "password": "kimpass"})
        await c.post("/api/auth/logout")
        c.session.cookie_jar.clear()
        await c.post("/api/auth/login", json={"username": "kim", "password": "kimpass"})
        assert (await c.put("/api/admin/branding", json={"title": "해킹"})).status == 403
        assert (await c.delete("/api/admin/branding/icon")).status == 403
        assert (await (await c.get("/api/branding")).json())["title"] == "우리집 <극장>"

        # 백업에 이름과 아이콘이 들어가고, 복원하면 돌아온다
        await c.post("/api/auth/logout")
        c.session.cookie_jar.clear()
        await c.post("/api/auth/login", json={"username": "admin", "password": "adminpw"})
        backup = await (await c.get("/api/admin/backup")).json()
        assert backup["brand_icon"] and backup["config"]["branding"]["title"] == "우리집 <극장>"
        await c.delete("/api/admin/branding/icon")
        await c.put("/api/admin/branding", json={"title": ""})
        assert (await c.post("/api/admin/restore", json={**backup, "brand_icon": "!!"})).status == 400
        assert (await c.post("/api/admin/restore", json=backup)).status == 200
        b = await (await c.get("/api/branding")).json()
        assert b["title"] == "우리집 <극장>" and b["icon_url"]
        assert await (await c.get("/brand/icon")).read() == png

    run(flow)


def test_theme_default_and_per_user(data):
    async def flow(c, app):
        assert 'data-theme="cinema" data-accent="amber"' in await (await c.get("/login")).text()   # 기본: 넷플릭스풍
        await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw"})
        r = await c.put("/api/admin/branding", json={"title": "집", "theme": "light", "accent": "blue"})
        b = await r.json()
        assert (b["title"], b["theme"], b["accent"]) == ("집", "light", "blue")
        # 일부만 보내면 나머지는 그대로
        b = await (await c.put("/api/admin/branding", json={"accent": "teal"})).json()
        assert (b["title"], b["theme"], b["accent"]) == ("집", "light", "teal")
        assert (await c.put("/api/admin/branding", json={"theme": "rainbow"})).status == 400
        page = await (await c.get("/")).text()
        assert 'data-theme="light" data-accent="teal"' in page and "__THEME__" not in page
        from ym_player import __version__
        assert f'data-version="{__version__}"' in page          # 새 버전 알림(notice.js)이 지금 버전을 안다
        # 새로워진 점을 본 버전 (버전 꼴만)
        r = await c.put("/api/me/prefs", json={"seen_version": "1.1.2"})
        assert (await r.json())["prefs"]["seen_version"] == "1.1.2"
        assert (await c.put("/api/me/prefs", json={"seen_version": "1.1<b>"})).status == 400
        # 텔레그램 "새로 올라온 영상"을 마지막으로 본 시각 (ISO만)
        r = await c.put("/api/me/prefs", json={"tg_seen": "2026-10-14T10:00:00+00:00"})
        assert (await r.json())["prefs"]["tg_seen"] == "2026-10-14T10:00:00+00:00"
        assert (await c.put("/api/me/prefs", json={"tg_seen": "<script>"})).status == 400

        # 사용자 선택은 prefs에 (빈 값 = 관리자 기본)
        r = await c.put("/api/me/prefs", json={"theme": "black", "accent": ""})
        assert (await r.json())["prefs"] == {"theme": "black", "accent": "", "seen_version": "1.1.2",
                                             "tg_seen": "2026-10-14T10:00:00+00:00"}
        assert (await c.put("/api/me/prefs", json={"theme": "<script>"})).status == 400
        assert (await c.put("/api/me/prefs", json={"accent": "gold"})).status == 400

        # 백업/복원에 기본 테마가 들어간다. 이상한 사용자 테마 값은 버린다
        backup = await (await c.get("/api/admin/backup")).json()
        assert backup["config"]["branding"]["theme"] == "light"
        backup["prefs"]["admin"]["theme"] = "nope"
        await c.put("/api/admin/branding", json={"theme": "dark"})
        assert (await c.post("/api/admin/restore", json=backup)).status == 200
        assert (await (await c.get("/api/branding")).json())["theme"] == "light"
        assert "theme" not in (await (await c.get("/api/me/prefs")).json())["prefs"]

    run(flow)


def test_version_badge(data):
    from ym_player import __version__

    async def flow(c, app):
        short = __version__
        page = await (await c.get("/login")).text()
        assert f'<span class="brand-ver">{short}</span>' in page and 'class="logo"' in page
        b = await (await c.get("/api/branding")).json()
        assert b["version"] == __version__ and b["show_version"] is True
        await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw"})
        b = await (await c.put("/api/admin/branding", json={"show_version": False})).json()
        assert b["show_version"] is False and b["title"] == "YMPlayer"
        assert "brand-ver" not in await (await c.get("/")).text()
        status = await (await c.get("/api/admin/status")).json()
        assert status["server"]["version"] == __version__

    run(flow)


def test_static_files_get_versioned_urls(data):
    import re

    async def flow(c, app):
        page = await (await c.get("/login")).text()
        m = re.search(r'src="/s/([0-9a-f]{10})/js/login\.js"', page)
        assert m and '"/static/' not in page
        r = await c.get(f"/s/{m.group(1)}/js/login.js")
        assert r.status == 200 and "immutable" in r.headers["Cache-Control"]
        r = await c.get("/s/0000000000/js/login.js")  # 옛 지문 - 받긴 하지만 매번 확인
        assert r.status == 200 and r.headers["Cache-Control"] == "no-cache"
        assert (await c.get("/static/js/login.js")).headers["Cache-Control"] == "no-cache"
        assert (await c.get(f"/s/{m.group(1)}/../server.py")).status == 404
        assert (await c.get(f"/s/{m.group(1)}/%2e%2e/server.py")).status == 404

    run(flow)


def test_radio_stations_for_users(data):
    async def flow(c, app):
        await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw"})
        stations = [{"name": "재즈", "url": "http://127.0.0.1:9/a"}, {"name": "블루스", "url": "http://127.0.0.1:9/b"},
                    {"name": "클래식", "url": "http://127.0.0.1:9/c"}]
        assert (await c.put("/api/config", json={"sources": [{"id": "rd", "type": "radio", "name": "라디오",
                                                              "stations": stations}]})).status == 200
        await c.post("/api/users", json={"username": "kim", "password": "kimpass"})
        await c.post("/api/users", json={"username": "lee", "password": "leepass"})
        r = await c.put("/api/users/lee", json={"access": {"sources": ["rd"], "libraries": {"rd": ["재즈", "클래식"]}}})
        assert r.status == 200

        async def login(name, pw):
            await c.post("/api/auth/logout")
            c.session.cookie_jar.clear()
            await c.post("/api/auth/login", json={"username": name, "password": pw})

        # 일반 사용자도 방송국 목록을 받는다 (예전엔 빠져서 방송국 화면이 비었다)
        await login("kim", "kimpass")
        src = (await (await c.get("/api/config")).json())["sources"][0]
        assert [s["id"] for s in src["stations"]] == ["재즈", "블루스", "클래식"]
        # 고른 방송국만
        await login("lee", "leepass")
        src = (await (await c.get("/api/config")).json())["sources"][0]
        assert [s["id"] for s in src["stations"]] == ["재즈", "클래식"]
        now = (await (await c.get("/api/radio/rd/now")).json())["now"]
        assert sorted(now) == ["재즈", "클래식"]

    run(flow)


def test_config_save_errors_are_readable(data, monkeypatch):
    """설정 파일을 못 쓰면 빈 500 대신 원인을 JSON으로"""
    def deny(cfg):
        raise PermissionError(13, "Permission denied", "/data/config.json")

    async def flow(c, app):
        await c.post("/api/auth/setup", json={"username": "admin", "password": "adminpw"})
        monkeypatch.setattr(config_store, "save", deny)
        r = await c.put("/api/config", json={"sources": [{"type": "iptv", "name": "TV", "m3u": "http://x/a.m3u"}]})
        body = await r.json()
        assert r.status == 500 and "Permission denied" in body["error"] and "권한" in body["error"]
        assert (await c.put("/api/config", json=[1])).status == 400

    run(flow)


def test_config_keep_unchanged_sources(data):
    """화면이 바뀌지 않은 소스는 {id, keep}만 보내도 저장된 그대로 (토큰·방송국 목록 유지)"""
    from ym_player import config_store as cs
    cfg = cs.load()
    cs.replace_sources(cfg, [
        {"id": "px", "type": "plex", "name": "집", "url": "http://p:32400", "token": "SECRET"},
        {"id": "rd", "type": "radio", "name": "라디오", "stations": [{"name": f"방송 {i}", "url": f"http://r/{i}"} for i in range(300)]},
    ])
    cs.save(cfg)
    cfg = cs.replace_sources(cs.load(), [
        {"id": "px", "type": "plex", "keep": True},
        {"id": "rd", "type": "radio", "name": "라디오 2", "stations": [{"name": "하나", "url": "http://r/1"}]},
    ])
    px, rd = cfg["sources"]
    assert px["token"] == "SECRET" and px["url"] == "http://p:32400"
    assert rd["name"] == "라디오 2" and len(rd["stations"]) == 1
    with pytest.raises(ValueError):
        cs.replace_sources(cs.load(), [{"id": "nope", "type": "plex", "keep": True}])
