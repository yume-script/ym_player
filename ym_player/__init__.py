"""YMPlayer - Plex/IPTV를 한 화면에서 보는 독립형 웹 동영상 플레이어 (README.md 참고)."""

import os as _os
import sys as _sys

# 버전은 여기 한 곳에서만 정한다. 아이콘 배지, 설정 > 상태, 시작 로그에 그대로 나온다.
# PR(업데이트)마다 셋째 자리를 하나씩 올리고, web/js/credits.js CHANGELOG 맨 위 줄에 같은 version을 적는다
# -> 화면이 아이콘 옆 [NEW]로 새로워진 점을 알려 준다.
__version__ = "1.4.42"

# ── 리소스 경로의 기준점 ─────────────────────────────────────────────────────
# 이 파일(__init__.py)은 배포에서도 '소스'로 남는다. 그래서 __file__ 은 언제나
# 패키지 폴더(.../ym_player/__init__.py)를 가리킨다. web/·data/·_vendor/ 같은
# 리소스는 이 두 상수를 기준으로 찾는다 - 각 모듈이 제 __file__ 대신 이 값을 쓴다.
# (배포본에서는 모듈이 _pyc/cpXY/ 안 .pyc 라 제 __file__ 이 다른 곳을 가리키기 때문.)
PKG_ROOT = _os.path.dirname(_os.path.abspath(__file__))      # .../ym_player
INSTALL_ROOT = _os.path.dirname(PKG_ROOT)                    # 설치 폴더(= git 저장소 루트)

# ── 여러 파이썬 버전 지원 ────────────────────────────────────────────────────
# 배포본에는 .py 원본이 없고, 실행 중인 파이썬(3.10~3.13)에 맞는 .pyc 가
# _pyc/cpXY/ 안에 버전별로 들어 있다. 여기서 실행 버전에 맞는 폴더를 import 경로(__path__)로
# 삼으면, ym_player.server 등 하위 모듈이 그 폴더의 .pyc 에서 로드된다.
# 개발(소스) 트리에는 server.py 가 그대로 있으므로 이 분기는 건너뛰고 평소대로 동작한다.
_cp = "cp%d%d" % (_sys.version_info[0], _sys.version_info[1])
if _os.path.exists(_os.path.join(PKG_ROOT, "server.py")):
    # 소스(개발) 모드: 모듈과 _vendor 가 이 폴더에 .py 로 그대로 있다.
    VENDOR_DIR = _os.path.join(PKG_ROOT, "_vendor")
else:
    # 소스리스(배포) 모드: 실행 중인 파이썬에 맞는 .pyc 폴더를 쓴다.
    _pycdir = _os.path.join(PKG_ROOT, "_pyc", _cp)
    if not _os.path.isdir(_pycdir):
        _pdir = _os.path.join(PKG_ROOT, "_pyc")
        _have = sorted(n for n in _os.listdir(_pdir)
                       if n.startswith("cp")) if _os.path.isdir(_pdir) else []
        _nice = ", ".join("%s.%s" % (n[2], n[3:]) for n in _have) or "(없음)"
        raise ImportError(
            "이 파이썬(%d.%d)에 맞는 YMPlayer 빌드가 없습니다. 지원하는 버전으로 실행하세요. "
            "(함께 담긴 빌드: %s)" % (_sys.version_info[0], _sys.version_info[1], _nice))
    __path__ = [_pycdir]
    VENDOR_DIR = _os.path.join(_pycdir, "_vendor")


# ── 환경변수 파일(.env) 읽기 ────────────────────────────────────────────────
# systemd 로 띄우면 유닛의 EnvironmentFile=/etc/ym_player.env 가 프로세스 환경을 채워 준다.
# 하지만 직접(python -m ym_player) 띄우면 그걸 읽어 줄 systemd 가 없다. 그래서 여기서
# 아래 후보 파일들을 읽어 MP_* 같은 환경변수를 채운다. 이미 들어 있는 값은 건드리지 않으므로
# (setdefault), systemd·셸 export 로 넣은 값이 항상 이긴다 - 기존 동작은 그대로다.
# 후보(앞에 오는 파일·먼저 정의된 키가 이긴다):
#   1) $MP_ENV_FILE (직접 지정)   2) 설치 폴더/ym_player.env   3) 설치 폴더/.env   4) /etc/ym_player.env
LOADED_ENV_FILES = []


def _parse_env_line(line):
    s = line.strip()
    if not s or s[0] == "#":
        return None
    if s.startswith("export ") or s.startswith("export\t"):
        s = s[7:].strip()
    if "=" not in s:
        return None
    key, val = s.split("=", 1)
    key = key.strip()
    if not key or any(c.isspace() for c in key):
        return None
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        q, val = val[0], val[1:-1]
        if q == '"':
            val = val.replace("\\n", "\n").replace('\\"', '"').replace("\\\\", "\\")
    return key, val


def _load_env_files():
    cands = []
    _explicit = _os.environ.get("MP_ENV_FILE")
    if _explicit:
        cands.append(_explicit)
    cands += [_os.path.join(INSTALL_ROOT, "ym_player.env"),
              _os.path.join(INSTALL_ROOT, ".env"),
              "/etc/ym_player.env"]
    seen = set()
    for path in cands:
        try:
            ap = _os.path.abspath(path)
            if ap in seen or not _os.path.isfile(ap):
                continue
            seen.add(ap)
            with open(ap, "r", encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        n = 0
        for line in text.splitlines():
            try:
                kv = _parse_env_line(line)
            except Exception:
                kv = None
            if kv and kv[0] not in _os.environ:
                _os.environ[kv[0]] = kv[1]
                n += 1
        if n:
            LOADED_ENV_FILES.append(ap)


_load_env_files()
