"""MKV 등을 MP4 파일로 바꿔 두고 원본처럼 틀기 (mp4cache) - HLS 대신"""
import os
import asyncio
import shutil
import subprocess

import pytest

from ym_player import config_store, mp4cache, transcode


@pytest.fixture
def data(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    mp4cache._JOBS.clear()
    return tmp_path


def test_mode_from_decision():
    assert mp4cache.mode_from_decision({"mode": "remux"}) == ("remux", True)
    assert mp4cache.mode_from_decision({"mode": "audio", "audio": "ac3"}) == ("audio", False)
    assert mp4cache.mode_from_decision({"mode": "transcode", "video": "hevc yuv420p10le", "audio": "aac"}) == (None, False)
    assert mp4cache.mode_from_decision({"mode": "transcode", "video": "hevc yuv420p10le", "audio": "aac"}, safari=True) == ("hevc", True)
    assert mp4cache.mode_from_decision({"mode": "transcode", "video": "vp9"}, safari=True) == (None, False)
    assert mp4cache.mode_from_decision({"mode": "direct"}) == (None, False)


def test_hevc_chrome_and_safari_dolby():
    """크롬·엣지가 HEVC를 연다고 하면 HEVC도 포장만 (10비트는 10비트를 열 때만), Safari는 돌비 소리를 그대로"""
    hevc8 = {"mode": "transcode", "video": "hevc", "audio": "aac"}
    hevc10 = {"mode": "transcode", "video": "hevc yuv420p10le", "audio": "ac3"}
    assert mp4cache.mode_from_decision(hevc8, hevc=True) == ("hevc", True)
    assert mp4cache.mode_from_decision(hevc8) == (None, False)                          # HEVC를 못 여는 브라우저
    assert mp4cache.mode_from_decision(hevc10, hevc=True) == (None, False)              # 8비트만 염
    assert mp4cache.mode_from_decision(hevc10, hevc10=True) == ("hevc", False)          # 크롬: AC3는 AAC로
    assert mp4cache.mode_from_decision(hevc10, safari=True) == ("hevc", True)           # Safari: 돌비 그대로
    dolby = {"mode": "audio", "video": "h264", "audio": "eac3"}
    assert mp4cache.mode_from_decision(dolby, safari=True) == ("remux", True)
    assert mp4cache.mode_from_decision(dolby) == ("audio", False)
    assert mp4cache.mode_from_decision({"mode": "audio", "audio": "dts"}, safari=True) == ("audio", False)
    # 갈래: 모두가 쓰는 MP4는 "", Safari 돌비·HEVC는 "s", 크롬 HEVC는 "h"/"h10"
    assert mp4cache.job_variant({"audio": "aac"}, "remux", True) == ""
    assert mp4cache.job_variant(dolby, "remux", True, safari=True) == "s"
    assert mp4cache.job_variant(hevc8, "hevc", True, safari=True) == "s"
    assert mp4cache.job_variant(hevc8, "hevc", True) == "h" and mp4cache.job_variant(hevc10, "hevc", False) == "h10"
    k = "a" * 24
    assert mp4cache.lookup_keys(k) == [k]
    assert mp4cache.lookup_keys(k, safari=True) == [mp4cache.variant_key(k, "s"), k]
    assert mp4cache.lookup_keys(k, hevc=True, hevc10=True) == [mp4cache.variant_key(k, "h10"), mp4cache.variant_key(k, "h"), k]
    assert len({mp4cache.variant_key(k, v) for v in ("s", "h", "h10")}) == 3
    mp4cache.path_of(mp4cache.variant_key(k, "s"))                                         # 파일 이름으로 쓸 수 있는 키
    a, b = mp4cache.make_key("plex", 1), mp4cache.make_key("plex", 1)
    assert a == b and len(a) == 24 and mp4cache.make_key("plex", 2) != a


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg 없음")
def test_mkv_to_mp4_file(data, tmp_path):
    src = tmp_path / "in.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=3",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "ac3", str(src)], check=True)

    async def main():
        info = await transcode.probe(str(src))
        mode, copy_audio = mp4cache.mode_from_decision(transcode.decide(info))
        assert (mode, copy_audio) == ("audio", False)
        key = mp4cache.make_key("t", 1)
        job = await mp4cache.ensure(key, str(src), mode, 3.0, copy_audio)
        assert job.state == "running"
        await job.task
        assert job.state == "done" and job.public()["url"] == f"/api/mp4/file/{key}.mp4"
        out = await transcode.probe(mp4cache.path_of(key))
        assert "mp4" in out["format"]["format_name"]
        assert {s["codec_name"] for s in out["streams"]} == {"h264", "aac"}
        again = await mp4cache.ensure(key, str(src), mode, 3.0)   # 다시 열면 만든 것을 그대로
        assert again.state == "done"
        mp4cache._JOBS.clear()
        assert mp4cache.job(key).state == "done"                  # 서버를 다시 켜도 파일이 있으면
        assert mp4cache.evict(limit_gb=0) == 1                   # 한도를 넘으면 오래 안 쓴 것부터 지움
        assert mp4cache.job(key) is None
    asyncio.run(main())


def test_sweep_partial(tmp_path, monkeypatch):
    """서버를 켤 때 만들다 만 .part는 지우고, 다 만든 MP4와 만드는 중인 것은 그대로"""
    from ym_player import config_store, mp4cache
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    os.makedirs(mp4cache.root())
    for n in ("a" * 24 + ".mp4", "b" * 24 + ".mp4.part", "c" * 24 + ".mp4.part"):
        open(os.path.join(mp4cache.root(), n), "wb").close()
    j = mp4cache.Job("c" * 24, "remux", 10)
    j.state = "running"
    monkeypatch.setitem(mp4cache._JOBS, "c" * 24, j)
    assert mp4cache.sweep_partial() == 1
    assert sorted(os.listdir(mp4cache.root())) == ["a" * 24 + ".mp4", "c" * 24 + ".mp4.part"]


def test_memtrim_release():
    """쓰고 난 메모리 돌려주기: 리눅스면 malloc_trim, 아니어도 오류 없이"""
    from ym_player import memtrim
    assert memtrim.release() in (True, False)
    asyncio.run(memtrim.release_async())
