"""클라우드 직접 재생: 설정 검사, 경로 대응, rclone 복사·토큰·정리, /api/cloud-play (가짜 rclone·Plex)."""
import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from ym_player import auth, cloudplay, config_store, folder_watch

pytest.importorskip("aiohttp")


def test_clean_settings():
    s = cloudplay.clean_settings({"enabled": True, "temp_dir": "gds2:YMP_tmp/", "viewer_remote": "viewer:x",
                                  "path_map": "/mnt/gds2 = gds2:\n# 메모\n/data/movies=gds2:Movies/", "keep_hours": "200"})
    assert s["temp_dir"] == "gds2:YMP_tmp" and s["viewer_remote"] == "viewer:" and s["keep_hours"] == 72
    for bad in ({"temp_dir": "gds2:"}, {"temp_dir": "gds2:/"}, {"temp_dir": "/mnt/tmp"}, {"enabled": True},
                {"temp_dir": "g:t", "viewer_remote": "nope"}, {"temp_dir": "g:t", "path_map": "mnt = g:"},
                {"temp_dir": "g:t", "path_map": "/mnt/x gds2:"}, {"temp_dir": "g:t", "path_map": "/mnt/x = nocolon"}):
        with pytest.raises(ValueError):
            cloudplay.clean_settings(bad)
    assert cloudplay.clean_settings({})["enabled"] is False


def test_to_remote_and_mp4():
    s = cloudplay.clean_settings({"temp_dir": "g:t", "path_map": "/data/movies = gds2:Movies\n/data = other:"})
    mounts = [{"remote": "gds2:", "path": "/mnt/gds2"}, {"remote": "notremote", "path": "/mnt/x"}]
    assert cloudplay.to_remote("/data/movies/a b.mp4", s, mounts) == "gds2:Movies/a b.mp4"     # 긴 경로 먼저
    assert cloudplay.to_remote("/data/tv/x.mp4", s, mounts) == "other:tv/x.mp4"
    assert cloudplay.to_remote("/mnt/gds2/영화/x.mp4", s, mounts) == "gds2:영화/x.mp4"             # rclone mount 목록
    assert cloudplay.to_remote("/mnt/gds22/x.mp4", s, mounts) == ""                               # 접두어만 같은 다른 폴더
    assert cloudplay.to_remote("relative.mp4", s, mounts) == ""
    assert cloudplay.is_mp4("/a/b.MP4") and cloudplay.is_mp4("/a/b.mkv", "mp4") and not cloudplay.is_mp4("/a/b.mkv")
    assert not cloudplay.is_mp4("/a/b.mp4", "mkv")
    assert cloudplay.cloud_ok("/a/b.mkv", "mkv", "h264") and cloudplay.cloud_ok("/a/b.mkv", "", "H264")
    assert not cloudplay.cloud_ok("/a/b.mkv", "mkv", "hevc") and not cloudplay.cloud_ok("/a/b.avi", "avi", "h264")
    assert cloudplay.cloud_ok("/a/b.mp4", "mp4", "hevc")                                      # MP4는 예전처럼 (브라우저가 판단)


def _iso(sec_from_now):
    """rclone이 쓰는 모양: 나노초 9자리 + 시간대 (예: 2026-11-30T12:34:56.123456789+09:00)"""
    d = datetime.now().astimezone() + timedelta(seconds=sec_from_now)
    return d.strftime("%Y-%m-%dT%H:%M:%S.%f") + "789" + d.strftime("%z")[:3] + ":" + d.strftime("%z")[3:]


def test_parse_expiry():
    t = time.time() + 3600
    assert abs(cloudplay._parse_expiry(_iso(3600)) - t) < 5          # 나노초 자리(rclone)도
    assert abs(cloudplay._parse_expiry("2030-01-01T00:00:00Z") - datetime(2030, 1, 1, tzinfo=timezone.utc).timestamp()) < 1
    assert cloudplay._parse_expiry("") == 0 and cloudplay._parse_expiry("garbage") == 0


class FakeRclone:
    """rclone 명령을 기록하고 정해 둔 답을 준다"""

    def __init__(self):
        self.calls = []
        self.expiry = [time.time() - 10, time.time() + 3600]   # 처음 읽으면 만료, 새로 받은 뒤엔 1시간
        self.tokens = ["OLD", "NEW"]
        self.refreshed = False

    async def __call__(self, *args, timeout=0):
        args = [a for a in args if a not in ("--config",)]
        self.argv = list(args)
        i = next(i for i, a in enumerate(args) if a in ("copyto", "lsjson", "config", "delete", "mkdir", "listremotes", "link"))
        cmd = args[i:]
        self.calls.append(cmd)
        if cmd[0] == "listremotes":
            return 0, b"gds2:\nviewer:\n", ""
        if cmd[0] == "config":
            n = 1 if self.refreshed else 0
            tok = json.dumps({"access_token": self.tokens[n], "expiry": datetime.fromtimestamp(self.expiry[n]).astimezone().isoformat()})
            return 0, json.dumps({"gds2": {"type": "drive", "token": tok}, "viewer": {"type": "drive", "token": tok},
                                  "crypt": {"type": "crypt"}}).encode(), ""
        if cmd[0] == "lsjson" and "--stat" in cmd:
            leaf = cmd[-1].rsplit("/", 1)[-1].split(":")[-1]
            if "." not in leaf:                              # 폴더를 바로 가리키면 진짜 rclone처럼 ID 없이
                return 0, json.dumps({"Name": leaf, "IsDir": True}).encode(), ""
            return 0, json.dumps({"ID": "FILEID_" + leaf[:6], "Name": "x"}).encode(), ""
        if cmd[0] == "lsjson" and "--dirs-only" in cmd and "--max-depth" not in cmd:   # 위 폴더 목록
            self.listed = cmd[-1]
            return 0, json.dumps([{"Name": "other", "IsDir": True, "ID": "X"},
                                  {"Name": "YMP_tmp", "IsDir": True, "ID": "DIRID_TMP"},
                                  {"Name": "encoding", "IsDir": True, "ID": "DIRID_ENC"}]).encode(), ""
        if cmd[0] == "lsjson":
            self.refreshed = True
            return 0, b"[]", ""
        if cmd[0] == "link":
            return 0, b"https://drive.google.com/open?id=X\n", ""
        if cmd[0] == "copyto" and "fail" in cmd[-2]:
            return 1, b"", "copy failed: quota"
        return 0, b"", ""


def test_prepare_token_sweep(monkeypatch):
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    fake = FakeRclone()
    cp = cloudplay.CloudPlay(run=fake)
    s = cloudplay.clean_settings({"enabled": True, "temp_dir": "gds2:YMP_tmp", "keep_hours": 6})

    async def main():
        key = await cp.prepare(s, "gds2:영화/x.mp4", 123)
        assert key == cp.key_of("gds2:영화/x.mp4", 123) and len(key) == 20
        copy = [c for c in fake.calls if c[0] == "copyto"][0]
        assert copy[-2:] == ["gds2:영화/x.mp4", f"gds2:YMP_tmp/{key}.mp4"] and "--drive-server-side-across-configs" in copy
        n = len(fake.calls)
        assert await cp.prepare(s, "gds2:영화/x.mp4", 123) == key and not any(c[0] == "copyto" for c in fake.calls[n:])   # 이미 있음
        url = await cp.url_for(s, key)
        assert url.startswith(cloudplay.DRIVE_FILE + "FILEID_") and "alt=media" in url and url.endswith("access_token=NEW")
        assert fake.refreshed                                             # 만료된 토큰 -> rclone이 새로 받게
        calls = len(fake.calls)
        await cp.url_for(s, key)
        assert len(fake.calls) == calls                                   # 새 토큰은 기억
        with pytest.raises(cloudplay.CloudError, match="quota"):
            await cp.prepare(s, "gds2:fail.mp4", 1)
        with pytest.raises(cloudplay.CloudError, match="복사본이 없습니다"):
            await cp.url_for(s, "0" * 20)
        with pytest.raises(cloudplay.CloudError, match="구글 드라이브 원격이 아닙니다"):
            await cp.token("crypt:")
        cp.copies[key]["at"] -= 7 * 3600                                  # 보관 시간 지남
        await cp.sweep(s, force=True)
        delete = [c for c in fake.calls if c[0] == "delete"][-1]
        assert delete[-1] == "gds2:YMP_tmp" and "6h" in delete and "--drive-use-trash=false" in delete
        assert "--drive-use-created-date" in delete                      # (복사본은 원본의 수정 시각을 물려받음 - 만든 시각으로)
        assert key not in cp.copies
        s2 = cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp", "viewer_remote": "viewer:"})
        k2 = await cp.prepare(s2, "gds2:a.mp4", 1)
        assert "access_token=NEW" in await cp.url_for(s2, k2)
        assert "viewer:" in cp._token
    asyncio.run(main())


@pytest.fixture
def data(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MP_USER", raising=False)
    monkeypatch.delenv("MP_PASSWORD", raising=False)
    monkeypatch.setenv("MP_UPDATE_CHECK", "0")
    auth._fails.clear()
    auth.create_user("boss", "secret1", "admin")
    auth.create_user("kid", "secret2", "user")
    return tmp_path


def test_cloud_play_api(data, monkeypatch):
    from aiohttp import CookieJar
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    monkeypatch.setattr(folder_watch, "rclone_mounts", lambda: [{"remote": "gds2{YRXYK}:", "path": "/mnt/gds2"}])
    fake = FakeRclone()
    monkeypatch.setattr(cloudplay, "CLOUD", cloudplay.CloudPlay(run=fake))
    cfg = config_store.load()
    cfg["sources"] = [{"id": "px", "type": "plex", "name": "P", "url": "http://plex", "token": "T"}]
    config_store.save(cfg)
    files = {"1": ("/mnt/gds2/영화/a.mp4", "mp4", "h264"), "2": ("/mnt/gds2/영화/b.mkv", "mkv", "hevc"), "3": ("/elsewhere/c.mp4", "mp4", "h264"),
             "4": ("/mnt/gds2/영화/d.mkv", "mkv", "h264")}

    async def fake_plex_json(app, cfg, src, path, params=None):
        rid = path.rsplit("/", 1)[-1]
        f, c, v = files[rid]
        return {"MediaContainer": {"Metadata": [{"librarySectionID": "1", "Media": [{"container": c, "videoCodec": v,
                                                                                   "Part": [{"file": f, "size": 10, "container": c}]}]}]}}
    monkeypatch.setattr(server, "_plex_json", fake_plex_json)

    async def main():
        c = TestClient(TestServer(server.create_app(require_auth=True)), cookie_jar=CookieJar(unsafe=True))
        await c.start_server()
        try:
            assert (await c.get("/api/cloud-play")).status == 401
            await c.post("/api/auth/login", json={"username": "kid", "password": "secret2"})
            d = await (await c.get("/api/cloud-play")).json()
            assert d["enabled"] is False and "꺼져 있음" in d["why"]
            assert (await c.post("/api/cloud-play/px", json={"id": "1"})).status == 404      # 꺼져 있음
            assert (await c.get("/api/admin/cloud-play")).status == 403                      # 설정은 관리자만
            await c.post("/api/auth/logout")
            await c.post("/api/auth/login", json={"username": "boss", "password": "secret1"})
            r = await c.put("/api/admin/cloud-play", json={"enabled": True, "temp_dir": "gds2:"})
            assert r.status == 400
            r = await c.put("/api/admin/cloud-play", json={"enabled": True, "temp_dir": "gds2:YMP_tmp", "keep_hours": 4})
            d = await r.json()
            assert d["settings"]["temp_dir"] == "gds2:YMP_tmp" and d["mounts"][0]["remote"] == "gds2:"
            assert d["remotes"] == ["gds2:", "viewer:"] and isinstance(d["config_candidates"], list)
            r = await c.put("/api/admin/cloud-play", json={"temp_dir": "gds2:YMP_tmp", "rclone_config": "/nope/rclone.conf"})
            assert r.status == 400 and "rclone.conf가 없습니다" in (await r.json())["error"]
            d = await (await c.get("/api/cloud-play")).json()
            assert d["enabled"] is True and d["why"] == ""
            r = await c.post("/api/cloud-play/px", json={"id": "1"})
            d = await r.json()
            assert r.status == 200 and d["url"].startswith("/api/cloud-play/sw/")
            key = d["url"].rsplit("/", 1)[1]
            assert (await c.get(d["url"])).status == 409                                    # 서비스 워커가 안 가로챘으면
            r = await c.get(f"/api/cloud-play/auth/{key}")                                  # 서비스 워커가 받는 것
            a = await r.json()
            assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
            assert a["url"].startswith(cloudplay.DRIVE_FILE) and "access_token" not in a["url"] and a["token"] == "NEW"
            assert a["size"] == 10 and a["type"] == "video/mp4" and a["expires_in"] > 3000
            assert (await c.post("/api/cloud-play/px", json={"id": "2"})).status == 400       # HEVC MKV
            assert (await c.post("/api/cloud-play/px", json={"id": "4"})).status == 200       # H.264 MKV (크롬 계열)
            r = await c.post("/api/cloud-play/px", json={"id": "3"})
            assert r.status == 400 and "경로 대응" in (await r.json())["error"]
            n = len(cloudplay.CLOUD.copies)                                                 # 미리 보기(check): 복사하지 않음
            r = await c.post("/api/cloud-play/px", json={"id": "1", "check": True})
            assert r.status == 200 and (await r.json())["ok"] is True and len(cloudplay.CLOUD.copies) == n
            r = await c.post("/api/cloud-play/px", json={"id": "3", "check": True})
            assert r.status == 400 and "경로 대응" in (await r.json())["error"]
            assert (await c.post("/api/cloud-play/px", json={"id": "2", "check": True})).status == 400
            assert (await c.get("/api/cloud-play/auth/" + "0" * 20)).status == 404
            assert (await c.post("/api/cloud-play/nope", json={"id": "1"})).status == 404
        finally:
            await c.close()
    asyncio.run(main())


def test_connection_test_reports(monkeypatch):
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    cp = cloudplay.CloudPlay(run=FakeRclone())

    class Resp:
        def __init__(self, status, body=b"body", ctype="application/json"):
            self.status, self.body, self.headers = status, body, {"Content-Type": ctype}
        async def text(self):
            return self.body.decode()
        async def read(self):
            return self.body
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False

    class Http:
        def __init__(self, status):
            self.status, self.urls = status, []
        def get(self, url, timeout=0, headers=None):
            self.urls.append((url, headers or {}))
            return Resp(self.status)

    async def main():
        s = cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp"})
        http = Http(200)
        steps = await cp.test(s, http)
        assert [x[1] for x in steps] == [True, True, True, True, True]
        assert "access_token" not in http.urls[0][0] and http.urls[0][1]["Authorization"].startswith("Bearer ")
        assert "복사본이 없어" in steps[-1][2]
        assert "같은 계정" in steps[2][2]
        cp._token.clear()
        steps = await cp.test(cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp", "viewer_remote": "viewer:"}), Http(404))
        assert steps[3][1] is False and "공유" in steps[3][2]
        steps = await cp.test(s, Http(401))
        assert steps[3][1] is False and "거절" in steps[3][2]
        assert (await cp.test(cloudplay.clean_settings({}), Http(200)))[-1][1] is False
        steps = await cp.test(cloudplay.clean_settings({"temp_dir": "g:t", "rclone_config": "/nope/rclone.conf"}), Http(200))
        assert steps == [("rclone.conf", False, "파일이 없습니다: /nope/rclone.conf")]
    asyncio.run(main())


def test_remote_braces_and_config(monkeypatch, tmp_path):
    """rclone mount를 옵션과 함께 띄우면 /proc/mounts에 gds2{YRXYK}: -> gds2:로. rclone.conf는 설정 > 돌고 있는 rclone의 --config"""
    assert cloudplay.clean_remote("gds2{YRXYK}:") == "gds2:" and cloudplay.clean_remote("gds2{a}:x/y") == "gds2:x/y"
    s = cloudplay.clean_settings({"temp_dir": "g:t", "path_map": "/m = gds2{AB}:Movies"})
    assert cloudplay.parse_path_map(s["path_map"]) == [("/m", "gds2:Movies")]
    mounts = [{"remote": "gds2{YRXYK}:", "path": "/mnt/gds2/GDRIVE"}]
    assert cloudplay.to_remote("/mnt/gds2/GDRIVE/영화/a.mp4", cloudplay.clean_settings({}), mounts) == "gds2:영화/a.mp4"
    with pytest.raises(ValueError):
        cloudplay.clean_settings({"rclone_config": "relative/rclone.conf"})
    conf = tmp_path / "rclone.conf"
    conf.write_text("[gds2]\ntype = drive\n")
    proc = tmp_path / "proc"
    (proc / "123").mkdir(parents=True)
    (proc / "123" / "cmdline").write_bytes(b"/usr/bin/rclone\0mount\0gds2:\0/mnt/gds2\0--config\0" + str(conf).encode() + b"\0")
    (proc / "124").mkdir()
    (proc / "124" / "cmdline").write_bytes(b"/usr/bin/python3\0--config\0/etc/passwd\0")   # rclone이 아닌 것은 안 봄
    (proc / "self").mkdir()
    monkeypatch.delenv("MP_RCLONE_CONFIG", raising=False)
    monkeypatch.delenv("RCLONE_CONFIG", raising=False)
    cands = cloudplay.config_candidates(str(proc))
    assert cands[0] == str(conf) and "/etc/passwd" not in cands
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    fake = FakeRclone()
    cp = cloudplay.CloudPlay(run=fake)

    async def main():
        remotes, note = await cp.list_remotes(cloudplay.clean_settings({"rclone_config": str(conf)}))
        assert remotes == ["gds2:", "viewer:"] and note == ""
        assert fake.argv[:3] == ["/usr/bin/rclone", str(conf), "listremotes"]          # (가짜는 --config를 뺌)
        cp._token["gds2:"] = ("T", time.time() + 9999)
        cp.use(cloudplay.clean_settings({"rclone_config": str(conf)}))
        assert cp._token                                                                 # 같은 파일이면 토큰 그대로
        cp.use(cloudplay.clean_settings({}))
        assert not cp._token                                                             # 설정 파일이 바뀌면 버림
        remotes, note = await cp.list_remotes(cloudplay.clean_settings({"rclone_config": "/nope.conf"}))
        assert remotes == [] and "rclone.conf가 없습니다" in note
    asyncio.run(main())


def test_warm_local_cache(tmp_path):
    """켜 두면 원본을 mount 경로로 끝까지 읽어 rclone 캐시에 (한 번에 하나씩, 뒤에서). 경로가 없거나 너무 크면 건너뜀"""
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x" * (cloudplay.WARM_CHUNK * 2 + 10))
    cp = cloudplay.CloudPlay(run=FakeRclone())
    off = cloudplay.clean_settings({"temp_dir": "g:t"})
    on = cloudplay.clean_settings({"temp_dir": "g:t", "warm_cache": True, "warm_max_gb": 1})

    async def main():
        assert cp.warm_local(off, str(f), 10) is False and cp.warm == {}          # 꺼져 있으면 안 함
        assert cp.warm_local(on, str(f), f.stat().st_size) is True
        assert cp.warm_local(on, str(f), f.stat().st_size) is False               # 이미 줄에 있음
        await cp._warm_task
        rec = cp.warm[str(f)]
        assert rec["state"] == "끝" and rec["done"] == f.stat().st_size
        assert cp.warm_local(on, str(f), 10) is False                              # 이미 받음
        assert cp.warm_local(on, str(tmp_path / "없음.mp4"), 10) is False
        assert cp.warm[str(tmp_path / "없음.mp4")]["state"] == "건너뜀"
        big = tmp_path / "big.mkv"
        big.write_bytes(b"y")
        assert cp.warm_local(on, str(big), 2 * 1024 ** 3) is False and "1GB보다 큼" in cp.warm[str(big)]["note"]
        assert [w["state"] for w in cp.warm_status()][:1] in (["건너뜀"], ["끝"])
    asyncio.run(main())
    s = cloudplay.clean_settings({"warm_cache": 1, "warm_max_gb": "abc"})
    assert s["warm_cache"] is True and s["warm_max_gb"] == 30.0


def test_upload_fallback_when_server_copy_fails(monkeypatch, tmp_path):
    """임시 폴더 계정이 원본(남의 드라이브)을 못 읽어 드라이브 안 복사가 안 되면: mount 경로에서 뒤에서 올리고(CloudPending),
    다 올리면 다음부터 그 복사본으로. 그 원격 짝은 기억해서 다음 파일은 드라이브 안 복사를 건너뜀"""
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    fake = FakeRclone()
    orig = fake.__call__

    async def run(*args, timeout=0):
        if "copyto" in args and "--drive-server-side-across-configs" in args and any(str(a).startswith("gds2:") for a in args):
            fake.calls.append(["copyto-server-side-fail"])
            return 1, b"", "googleapi: Error 404: File not found"
        return await orig(*args, timeout=timeout)
    cp = cloudplay.CloudPlay(run=run)
    s = cloudplay.clean_settings({"temp_dir": "zeeps_member:enc", "keep_hours": 6})
    local = tmp_path / "a.mp4"
    local.write_bytes(b"v")

    async def main():
        with pytest.raises(cloudplay.CloudPending, match="이 서버를 거쳐"):
            await cp.prepare(s, "gds2:GDRIVE/a.mp4", 1, str(local))
        key = cp.key_of("gds2:GDRIVE/a.mp4", 1)
        with pytest.raises(cloudplay.CloudPending, match="올리는 중"):        # 올리는 동안 다시 눌러도
            await cp.prepare(s, "gds2:GDRIVE/a.mp4", 1, str(local))
        for _ in range(50):
            if key in cp.copies:
                break
            await asyncio.sleep(0.01)
        assert key in cp.copies and key not in cp.uploads
        up = [c for c in fake.calls if c[0] == "copyto"][-1]
        assert up[-2:] == [str(local), f"zeeps_member:enc/{key}.mp4"] and "--drive-server-side-across-configs" not in up
        assert await cp.prepare(s, "gds2:GDRIVE/a.mp4", 1, str(local)) == key          # 다음부터 복사본으로
        n = len([c for c in fake.calls if c[0] == "copyto-server-side-fail"])
        with pytest.raises(cloudplay.CloudPending):
            await cp.prepare(s, "gds2:GDRIVE/b.mp4", 2, str(local))
        assert len([c for c in fake.calls if c[0] == "copyto-server-side-fail"]) == n   # 드라이브 안 복사는 다시 안 해 봄
        with pytest.raises(cloudplay.CloudError) as ei:                               # mount 경로가 없으면 원래 오류
            await cp.prepare(s, "gds2:GDRIVE/c.mp4", 3, "")
        assert not isinstance(ei.value, cloudplay.CloudPending)
        await asyncio.sleep(0.05)
    asyncio.run(main())


def test_connection_test_media_403(monkeypatch):
    """마지막 복사본 앞 1KB를 재생과 같은 방식(Authorization 헤더)으로 받아 보고, 안 되면 구글이 보낸 이유"""
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    cp = cloudplay.CloudPlay(run=FakeRclone())
    cp.copies["k" * 20] = {"id": "FID", "path": "gds2:YMP_tmp/x.mp4", "temp": "gds2:YMP_tmp", "at": time.time(), "src": "gds2:x.mp4"}
    err = json.dumps({"error": {"code": 403, "message": "The download quota for this file has been exceeded.",
                                "errors": [{"reason": "downloadQuotaExceeded"}]}}).encode()

    class Resp:
        def __init__(self, status, body, ctype):
            self.status, self.body, self.headers = status, body, {"Content-Type": ctype}
        async def text(self):
            return self.body.decode()
        async def read(self):
            return self.body
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False

    class Http:
        def __init__(self, header_ok):
            self.header_ok, self.seen = header_ok, []
        def get(self, url, timeout=0, headers=None):
            headers = headers or {}
            self.seen.append((url, headers))
            if "alt=media" not in url:
                return Resp(200, b"{}", "application/json")
            if "Authorization" in headers and self.header_ok:
                return Resp(206, b"\0" * 10, "video/mp4")
            return Resp(403, err, "application/json")

    async def main():
        s = cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp"})
        http = Http(header_ok=False)
        steps = await cp.test(s, http)
        assert steps[-1] == ("영상 받기 (마지막 복사본 앞 1KB)", False,
                             "HTTP 403: downloadQuotaExceeded: The download quota for this file has been exceeded.")
        media = [h for u, h in http.seen if "alt=media" in u]
        assert media and media[0]["Range"] == "bytes=0-1023" and media[0]["Authorization"].startswith("Bearer ")   # 재생과 같은 방식(헤더)
        assert all("access_token" not in u for u, _ in http.seen)
        steps = await cp.test(s, Http(header_ok=True))
        assert steps[-1][1] is True and "HTTP 206" in steps[-1][2]
    asyncio.run(main())
    assert cloudplay.google_error(b"<html><b>Forbidden</b> nope</html>") == "Forbidden nope"


def test_folder_id_from_parent(monkeypatch):
    """임시 폴더(폴더)는 lsjson --stat에 ID가 없어 위 폴더 목록에서 찾는다 (zeeps: zeeps_member:zeepsmenber/encoding)"""
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    fake = FakeRclone()
    cp = cloudplay.CloudPlay(run=fake)

    async def main():
        assert await cp._stat_id("zeeps_member:zeepsmenber/encoding") == "DIRID_ENC" and fake.listed == "zeeps_member:zeepsmenber"
        assert await cp._stat_id("gds2:YMP_tmp") == "DIRID_TMP" and fake.listed == "gds2:"
        assert (await cp._stat_id("gds2:YMP_tmp/abc.mp4")).startswith("FILEID_")
        with pytest.raises(cloudplay.CloudError, match="드라이브 ID를 알 수 없습니다"):
            await cp._stat_id("gds2:nothere")
    asyncio.run(main())


def test_reuse_checks_copy_still_there(monkeypatch):
    """기억한 복사본이 드라이브에서 사라졌으면(지움·예전 정리) 다시 복사한다"""
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    fake = FakeRclone()
    cp = cloudplay.CloudPlay(run=fake)
    s = cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp"})

    async def main():
        key = await cp.prepare(s, "gds2:a.mp4", 5)
        assert cp.copies[key]["size"] == 5
        n = len([c for c in fake.calls if c[0] == "copyto"])
        await cp.prepare(s, "gds2:a.mp4", 5)
        assert len([c for c in fake.calls if c[0] == "copyto"]) == n          # 그대로 있음 -> 복사 안 함
        cp.copies[key]["id"] = "GONE"                                        # 드라이브의 것과 다름(지워지고 없음)
        cp.copies[key]["checked"] = 0                                        # (1분 안에 확인한 것은 다시 묻지 않으므로)
        await cp.prepare(s, "gds2:a.mp4", 5)
        assert len([c for c in fake.calls if c[0] == "copyto"]) == n + 1
        a = await cp.auth_for(s, key)
        assert a["size"] == 5 and a["type"] == "video/mp4" and "access_token" not in a["url"] and a["token"] == "NEW"
    asyncio.run(main())


def test_cloud_play_aac(data, monkeypatch):
    """소리를 브라우저가 못 내는 H.264 MKV(EAC3): 소리만 AAC로 바꾼 MP4를 만들고(재생용 MP4 캐시와 같은 파일) 드라이브 임시 폴더로 올린다.
    처음엔 409(만드는·올리는 중 - 이번엔 Plex로), 다 올라가면 그 복사본 주소. 드라이브 위치(경로 대응)를 몰라도 된다"""
    from aiohttp import CookieJar
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import mp4cache, server, transcode
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    monkeypatch.setattr(folder_watch, "rclone_mounts", lambda: [])
    fake = FakeRclone()
    monkeypatch.setattr(cloudplay, "CLOUD", cloudplay.CloudPlay(run=fake))
    monkeypatch.setattr(transcode, "available", lambda: True)
    probes = []

    async def fake_probe(url):
        probes.append(url)
        return {}
    monkeypatch.setattr(transcode, "probe", fake_probe)
    monkeypatch.setattr(transcode, "decide", lambda info: {"mode": "audio", "audio": "eac3", "video": "h264"})
    made = []

    async def fake_ensure(key, url, mode, duration=0.0, copy_audio=False):
        made.append((key, mode, copy_audio))
        j = mp4cache.Job(key, mode, duration)
        mp4cache._JOBS[key] = j

        async def finish():
            await asyncio.sleep(0.2)
            with open(mp4cache.path_of(key), "wb") as f:
                f.write(b"x" * 77)
            j.state = "done"
        asyncio.ensure_future(finish())
        return j
    monkeypatch.setattr(mp4cache, "ensure", fake_ensure)
    cfg = config_store.load()
    cfg["sources"] = [{"id": "px", "type": "plex", "name": "P", "url": "http://plex", "token": "T"}]
    cfg["cloud_play"] = cloudplay.clean_settings({"enabled": True, "temp_dir": "gds2:YMP_tmp"})
    config_store.save(cfg)
    files = {"1": ("/nowhere/a.mkv", "mkv", "h264"), "2": ("/nowhere/b.mkv", "mkv", "hevc")}

    async def fake_plex_json(app, cfg, src, path, params=None):
        rid = path.rsplit("/", 1)[-1]
        f, c, v = files[rid]
        return {"MediaContainer": {"Metadata": [{"librarySectionID": "1", "title": "T", "duration": 60000,
                                                 "Media": [{"container": c, "videoCodec": v, "audioCodec": "eac3",
                                                            "Part": [{"id": int(rid), "key": f"/library/parts/{rid}/f", "file": f,
                                                                      "size": 100, "container": c}]}]}]}}
    monkeypatch.setattr(server, "_plex_json", fake_plex_json)

    async def main():
        c = TestClient(TestServer(server.create_app(require_auth=True)), cookie_jar=CookieJar(unsafe=True))
        await c.start_server()
        try:
            await c.post("/api/auth/login", json={"username": "kid", "password": "secret2"})
            d = await (await c.post("/api/cloud-play/px", json={"id": "1", "aac": True, "check": True})).json()
            assert d["ok"] is True and d["ready"] is False and not made                       # 미리 보기: 만들지 않음
            r = await c.post("/api/cloud-play/px", json={"id": "1", "aac": True})
            d = await r.json()
            assert r.status == 409 and d["pending"] and "만드는 중" in d["error"] and "올리" in d["error"]
            assert made and made[0][1] == "audio" and probes[0].startswith("http://plex/library/parts/1/f")
            r = await c.post("/api/cloud-play/px", json={"id": "1", "aac": True})              # 만드는 중에 또: 다시 만들지 않음
            assert r.status == 409 and len(made) == 1
            for _ in range(50):
                if cloudplay.CLOUD.copies:
                    break
                await asyncio.sleep(0.1)
            up = [x for x in fake.calls if x[0] == "copyto"]
            assert up and up[-1][-2] == mp4cache.path_of(made[0][0]) and up[-1][-1].startswith("gds2:YMP_tmp/") and up[-1][-1].endswith(".mp4")
            d = await (await c.post("/api/cloud-play/px", json={"id": "1", "aac": True, "check": True})).json()
            assert d["ready"] is True
            r = await c.post("/api/cloud-play/px", json={"id": "1", "aac": True})
            d = await r.json()
            assert r.status == 200 and d["url"].startswith("/api/cloud-play/sw/")
            a = await (await c.get("/api/cloud-play/auth/" + d["url"].rsplit("/", 1)[1])).json()
            assert a["size"] == 77 and a["type"] == "video/mp4"                                # 올린 MP4의 실제 크기
            r = await c.post("/api/cloud-play/px", json={"id": "2", "aac": True})              # HEVC는 안 됨
            assert r.status == 400 and "H.264" in (await r.json())["error"]
        finally:
            await c.close()
            mp4cache._JOBS.clear()
    asyncio.run(main())


def test_ios_direct_urls(monkeypatch):
    """아이패드·아이폰: 서비스 워커 없이 열 주소 - ① 토큰을 주소에 ② 공개 링크 (rclone link, API 키가 있으면 drive API)"""
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    fake = FakeRclone()
    cp = cloudplay.CloudPlay(run=fake)
    assert cloudplay.clean_settings({"ios_mode": "bogus"})["ios_mode"] == "off"
    with pytest.raises(ValueError, match="API 키"):
        cloudplay.clean_settings({"api_key": "short"})

    async def main():
        s = cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp", "ios_mode": "token"})
        key = await cp.prepare(s, "gds2:영화/x.mp4", 1)
        url = await cp.direct_url(s, key)
        assert url.startswith(cloudplay.DRIVE_FILE) and "access_token=NEW" in url
        s = cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp", "ios_mode": "public"})
        url = await cp.direct_url(s, key)
        assert url.startswith(cloudplay.USERCONTENT) and "id=FILEID_" in url and "confirm=t" in url and "token" not in url
        links = [c for c in fake.calls if c[0] == "link"]
        assert len(links) == 1 and links[0][-1] == f"gds2:YMP_tmp/{key}.mp4"
        s = cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp", "ios_mode": "public", "api_key": "AIza" + "x" * 35})
        url = await cp.direct_url(s, key)
        assert "alt=media" in url and url.endswith("key=AIza" + "x" * 35)
        assert len([c for c in fake.calls if c[0] == "link"]) == 1          # 한 번 공유하면 그대로
        with pytest.raises(cloudplay.CloudError):
            await cp.direct_url(s, "0" * 20)

        class Resp:
            def __init__(self, status, ctype, body=b""):
                self.status, self.headers, self.body = status, {"Content-Type": ctype}, body
            async def read(self):
                return self.body
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False

        class Http:
            def __init__(self, resp):
                self.resp, self.urls = resp, []
            def get(self, url, timeout=0, headers=None):
                self.urls.append((url, headers or {}))
                return self.resp
        ok = await cp._test_ios(s, Http(Resp(206, "video/mp4")))
        assert ok[0][1] and "공개 링크 + API 키" in ok[0][0]
        st = cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp", "ios_mode": "token"})
        http = Http(Resp(403, "text/html", b"<html>Our systems have detected unusual traffic ... automated queries</html>"))
        bad = await cp._test_ios(st, http)
        assert not bad[0][1] and "공개 링크" in bad[0][2] and "Authorization" not in http.urls[0][1]
        page = await cp._test_ios(s, Http(Resp(200, "text/html; charset=utf-8", b"<html>virus scan</html>")))
        assert not page[0][1]                                              # 바이러스 검사 안내 페이지 등은 실패
    asyncio.run(main())


def test_cloud_play_ios_api(data, monkeypatch):
    from aiohttp import CookieJar
    from aiohttp.test_utils import TestClient, TestServer

    from ym_player import server
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    monkeypatch.setattr(folder_watch, "rclone_mounts", lambda: [{"remote": "gds2:", "path": "/mnt/gds2"}])
    monkeypatch.setattr(cloudplay, "CLOUD", cloudplay.CloudPlay(run=FakeRclone()))
    cfg = config_store.load()
    cfg["sources"] = [{"id": "px", "type": "plex", "name": "P", "url": "http://plex", "token": "T"}]
    config_store.save(cfg)

    async def fake_plex_json(app, cfg, src, path, params=None):
        return {"MediaContainer": {"Metadata": [{"librarySectionID": "1", "Media": [{"container": "mp4", "videoCodec": "h264",
                                                                                   "Part": [{"file": "/mnt/gds2/a.mp4", "size": 10}]}]}]}}
    monkeypatch.setattr(server, "_plex_json", fake_plex_json)

    async def main():
        c = TestClient(TestServer(server.create_app(require_auth=True)), cookie_jar=CookieJar(unsafe=True))
        await c.start_server()
        try:
            await c.post("/api/auth/login", json={"username": "boss", "password": "secret1"})
            key_ = "AIza" + "k" * 35
            r = await c.put("/api/admin/cloud-play", json={"enabled": True, "temp_dir": "gds2:YMP_tmp", "api_key": key_})
            d = await r.json()
            assert d["settings"]["api_key"] == "" and d["settings"]["has_api_key"] and key_ not in await r.text()
            assert (await (await c.get("/api/cloud-play")).json())["ios"] is False
            d = await (await c.post("/api/cloud-play/px", json={"id": "1", "direct": True})).json()
            assert d["url"].startswith("/api/cloud-play/sw/")                       # 아이패드 방식이 꺼져 있으면 예전 주소
            key = d["url"].rsplit("/", 1)[1]
            assert (await c.get(f"/api/cloud-play/go/{key}", allow_redirects=False)).status == 409
            await c.put("/api/admin/cloud-play", json={"enabled": True, "temp_dir": "gds2:YMP_tmp", "ios_mode": "public"})
            assert config_store.load()["cloud_play"]["api_key"] == key_              # 비워 두고 저장하면 그대로
            assert (await (await c.get("/api/cloud-play")).json())["ios"] is True
            d = await (await c.post("/api/cloud-play/px", json={"id": "1", "direct": True})).json()
            assert d["url"] == f"/api/cloud-play/go/{key}"
            assert (await (await c.post("/api/cloud-play/px", json={"id": "1"})).json())["url"].startswith("/api/cloud-play/sw/")
            r = await c.get(d["url"], allow_redirects=False)
            assert r.status == 302 and r.headers["Location"].endswith("key=" + key_) and r.headers["Cache-Control"] == "no-store"
            await c.put("/api/admin/cloud-play", json={"enabled": True, "temp_dir": "gds2:YMP_tmp", "ios_mode": "token"})
            r = await c.get(d["url"], allow_redirects=False)
            assert r.status == 302 and "access_token=NEW" in r.headers["Location"]
            assert (await c.get("/api/cloud-play/go/" + "0" * 20, allow_redirects=False)).status == 404
            await c.post("/api/auth/logout")
            assert (await c.get(d["url"], allow_redirects=False)).status == 401
        finally:
            await c.close()
    asyncio.run(main())


def test_plex_probe_is_remembered(monkeypatch):
    """Plex 원본 형식 확인(ffprobe)은 원격 파일이면 몇 초~수십 초 - 같은 파일(키)은 한 번만"""
    from ym_player import server, transcode
    calls = []

    async def fake_probe(url, timeout=45):
        calls.append(url)
        if "bad" in url:
            raise RuntimeError("시간 초과")
        return {"streams": [{"codec_type": "video", "codec_name": "hevc"}]}
    monkeypatch.setattr(transcode, "probe", fake_probe)
    monkeypatch.setattr(server, "_PLEX_PROBES", __import__("collections").OrderedDict())

    async def main():
        a = await server._plex_probe("k1", "http://plex/a")
        assert await server._plex_probe("k1", "http://plex/a") == a and len(calls) == 1
        await server._plex_probe("k2", "http://plex/b")
        assert len(calls) == 2
        for _ in range(2):                                  # 실패는 기억하지 않는다
            with pytest.raises(RuntimeError):
                await server._plex_probe("k3", "http://plex/bad")
        assert len(calls) == 4
    asyncio.run(main())


def test_prefetch_copies_while_choosing(monkeypatch):
    """재생할 곳을 고르는 동안 미리 복사 - 고른 뒤 prepare는 그 복사본을 쓰고(다시 복사·확인 안 함), 두 번 미리 해도 한 번만"""
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    fake = FakeRclone()
    cp = cloudplay.CloudPlay(run=fake)
    s = cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp"})

    async def main():
        cp.prefetch(s, "gds2:b.mp4", 7, "px")
        cp.prefetch(s, "gds2:b.mp4", 7, "px")
        for _ in range(50):
            await asyncio.sleep(0.01)
            if cp.copies:
                break
        key = cloudplay.CloudPlay.key_of("gds2:b.mp4", 7)
        assert cp.copies[key]["sid"] == "px"
        n = len(fake.calls)
        assert await cp.prepare(s, "gds2:b.mp4", 7) == key and len(fake.calls) == n
        assert len([c for c in fake.calls if c[0] == "copyto"]) == 1
    asyncio.run(main())


def test_api_copy_then_rclone_fallback(monkeypatch):
    """드라이브 안 복사는 드라이브 API(files.copy)로 바로 - 새 ID를 바로 받아 rclone을 덜 띄운다. 실패하면 rclone copyto로"""
    monkeypatch.setattr(folder_watch, "rclone_path", lambda: "/usr/bin/rclone")
    monkeypatch.setattr(folder_watch, "rclone_config", lambda: "")
    s = cloudplay.clean_settings({"temp_dir": "gds2:YMP_tmp"})

    class Resp:
        def __init__(self, status, body):
            self.status, self.body = status, body
        async def read(self):
            return self.body
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False

    class Http:
        def __init__(self, status, body):
            self.status, self.body, self.calls = status, body, []
        def post(self, url, params=None, json=None, headers=None, timeout=0):
            self.calls.append((url, params, json, headers))
            return Resp(self.status, self.body)

    async def main():
        fake = FakeRclone()
        cp = cloudplay.CloudPlay(run=fake)
        cp.api_copy, cp.http = True, Http(200, b'{"id": "NEWCOPY"}')
        key = await cp.prepare(s, "gds2:영화/x.mp4", 3)
        url, params, body, headers = cp.http.calls[0]
        assert url.endswith("/copy") and params["supportsAllDrives"] == "true" and body["name"] == f"{key}.mp4"
        assert headers["Authorization"] == "Bearer NEW" and len(body["parents"]) == 1
        assert cp.copies[key]["id"] == "NEWCOPY" and not [c for c in fake.calls if c[0] == "copyto"]
        n = len([c for c in fake.calls if c[0] == "lsjson"])
        await cp.prepare(s, "gds2:영화/y.mp4", 4)                     # 임시 폴더 ID는 기억 -> 원본 ID만 새로
        assert len([c for c in fake.calls if c[0] == "lsjson"]) == n + 1

        fake2 = FakeRclone()
        cp2 = cloudplay.CloudPlay(run=fake2)
        cp2.api_copy, cp2.http = True, Http(403, b'{"error": {"errors": [{"reason": "cannotCopyFile"}], "message": "no"}}')
        key2 = await cp2.prepare(s, "gds2:영화/z.mp4", 5)
        assert [c for c in fake2.calls if c[0] == "copyto"] and cp2.copies[key2]["id"].startswith("FILEID_")
    asyncio.run(main())
