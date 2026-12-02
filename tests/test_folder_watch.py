"""rclone 도우미 (folder_watch.py): rclone mount 목록·설정 파일·명령 (클라우드 직접 재생이 쓴다).
(예전의 자동 올리기 "폴더" 규칙 시험은 tgup으로 옮겨 감 - https://github.com/yume-script/tgup)"""
import sys

from ym_player import folder_watch


def test_rclone_mounts_and_config(tmp_path, monkeypatch):
    mounts = tmp_path / "mounts"
    mounts.write_text("proc /proc proc rw 0 0\n"
                      "gdrive: /mnt/gdrive fuse.rclone rw,nosuid,nodev,user_id=0 0 0\n"
                      "내드라이브:영화 /mnt/my\\040drive fuse.rclone rw 0 0\n"
                      "/dev/sda1 / ext4 rw 0 0\n")
    assert folder_watch.rclone_mounts(str(mounts)) == [{"remote": "gdrive:", "path": "/mnt/gdrive"},
                                                         {"remote": "내드라이브:영화", "path": "/mnt/my drive"}]
    assert folder_watch.rclone_mounts(str(tmp_path / "없음")) == []
    conf = tmp_path / "r.conf"
    conf.write_text("")
    monkeypatch.setenv("MP_RCLONE_CONFIG", str(conf))
    monkeypatch.setenv("MP_RCLONE", sys.executable)
    assert folder_watch.rclone_cmd("listremotes") == [sys.executable, "--config", str(conf), "listremotes"]


def test_rclone_mountinfo_bind_subfolder(tmp_path):
    """컨테이너에 호스트 마운트의 하위 폴더(GDRIVE)만 연결했으면 mountinfo의 뿌리를 원격 뒤에 붙인다 (/proc/mounts에는 안 보임)"""
    info = tmp_path / "mountinfo"
    info.write_text(
        "22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw\n"
        "912 880 0:123 /GDRIVE /mnt/gds2/GDRIVE rw,nosuid,nodev,relatime shared:500 - fuse.rclone gds2{YRXYK}: rw,user_id=0,allow_other\n"
        "913 880 0:124 / /mnt/my\\040drive rw shared:501 master:7 - fuse.rclone 내드라이브:영화 rw\n"
        "914 880 0:125 /a\\040b /mnt/x rw - fuse.rclone gdrive: rw\n")
    assert folder_watch.rclone_mounts(mountinfo_file=str(info)) == [
        {"remote": "gds2{YRXYK}:GDRIVE", "path": "/mnt/gds2/GDRIVE"},
        {"remote": "내드라이브:영화", "path": "/mnt/my drive"},
        {"remote": "gdrive:a b", "path": "/mnt/x"}]
    from ym_player import cloudplay
    mounts = folder_watch.rclone_mounts(mountinfo_file=str(info))
    assert cloudplay.to_remote("/mnt/gds2/GDRIVE/VIDEO/방송중/a (1).mp4", cloudplay.clean_settings({}), mounts) \
        == "gds2:GDRIVE/VIDEO/방송중/a (1).mp4"
    assert folder_watch.rclone_mounts(mountinfo_file=str(tmp_path / "없음"), mounts_file=str(tmp_path / "없음2")) == []
