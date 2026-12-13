"""YMPlayer - Plex/IPTV를 한 화면에서 보는 독립형 웹 동영상 플레이어 (README.md 참고)."""

import os as _os
import sys as _sys

# 버전은 여기 한 곳에서만 정한다. 아이콘 배지, 설정 > 상태, 시작 로그에 그대로 나온다.
# PR(업데이트)마다 셋째 자리를 하나씩 올리고, web/js/credits.js CHANGELOG 맨 위 줄에 같은 version을 적는다
# -> 화면이 아이콘 옆 [NEW]로 새로워진 점을 알려 준다.
__version__ = "1.4.40"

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
