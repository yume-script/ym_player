"""rclone 도우미: rclone 실행 파일·설정 파일 찾기, 이 컴퓨터의 rclone mount 목록, 명령 실행 (클라우드 직접 재생 - cloudplay.py).

예전에는 텔레그램 자동 올리기의 "폴더" 규칙(새 동영상 찾기·인코딩 계획)도 여기 있었다. 자동 올리기는 따로 설치하는
tgup(https://github.com/yume-script/tgup)으로 옮겨 갔고, 이름은 그대로 두었다.
"""
import asyncio
import os
import re
import shutil


class FolderError(Exception):
    pass


def rclone_path():
    return shutil.which(os.environ.get("MP_RCLONE") or "rclone")


def rclone_config():
    """rclone 설정 파일 - 서버가 rclone 설정을 만든 사용자와 다른 계정(systemd 서비스 등)으로 돌 때도 원격을 쓰게 찾아 둔다.
    MP_RCLONE_CONFIG > RCLONE_CONFIG > 내 ~/.config/rclone > 읽을 수 있는 /root·/home/*의 rclone.conf. 없으면 "" (rclone 기본값)"""
    import glob
    cands = [os.environ.get("MP_RCLONE_CONFIG"), os.environ.get("RCLONE_CONFIG"),
             os.path.expanduser("~/.config/rclone/rclone.conf"), "/root/.config/rclone/rclone.conf",
             *sorted(glob.glob("/home/*/.config/rclone/rclone.conf")), "/etc/rclone/rclone.conf", "/etc/rclone.conf"]
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.R_OK):
            return c
    return ""


def rclone_cmd(*args):
    """[rclone, (--config 파일), *args]"""
    cfg = rclone_config()
    return [rclone_path(), *(["--config", cfg] if cfg else []), *args]


def _unq_mount(v):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), v)   # /proc/mounts의 \040(빈칸) 등


def _rclone_mountinfo(path):
    """/proc/self/mountinfo로 rclone mount 찾기 - 컨테이너(LXC·도커)에 호스트 마운트의 하위 폴더만 연결(bind)했으면
    /proc/mounts에는 원격 이름만 보이고 어느 폴더인지가 빠진다. mountinfo의 4번째 칸(그 마운트에서 보이는 뿌리)을 원격 뒤에 붙인다.
    예: 호스트 gds2: -> /mnt/gds2, 컨테이너에 /mnt/gds2/GDRIVE만 연결 -> {"remote": "gds2:GDRIVE", "path": <컨테이너 쪽 경로>}"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    out = []
    for line in lines:
        left, sep, right = line.partition(" - ")
        a, b = left.split(), right.split()
        if not sep or len(a) < 5 or len(b) < 2 or "rclone" not in b[0]:
            continue
        root, point, source = _unq_mount(a[3]), _unq_mount(a[4]), _unq_mount(b[1])
        sub = root.strip("/")
        if sub:
            source = source + ("" if source.endswith((":", "/")) else "/") + sub
        out.append({"remote": source, "path": point})
    return out


def rclone_mounts(mounts_file="/proc/mounts", mountinfo_file=None):
    """이 컴퓨터에 rclone mount로 붙인 드라이브 [{"remote": "gdrive:", "path": "/mnt/gdrive"}].
    기본(/proc/mounts)이면 먼저 /proc/self/mountinfo를 본다 (하위 폴더만 연결한 마운트도 정확히)"""
    if mountinfo_file is None and mounts_file == "/proc/mounts":
        mountinfo_file = "/proc/self/mountinfo"
    if mountinfo_file:
        info = _rclone_mountinfo(mountinfo_file)
        if info is not None:
            return info
    out = []
    try:
        with open(mounts_file, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split()
        if len(parts) >= 3 and "rclone" in parts[2]:
            out.append({"remote": _unq_mount(parts[0]), "path": _unq_mount(parts[1])})
    return out


async def _run(*args, timeout=600):
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise FolderError(f"{os.path.basename(args[0])}이(가) {timeout}초 안에 끝나지 않았습니다.")
    return proc.returncode, out, err.decode("utf-8", "replace")
