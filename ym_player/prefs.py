"""사용자마다 따로 두는 작은 설정 (data/prefs.json) - IPTV 즐겨찾기 채널, 화면 테마.

{"사용자명(소문자)": {"fav_channels": ["채널id", ...], "theme": "light", "accent": "blue", "seen_version": "1.1.2",
                     "nav_order": {"sources": ["소스id", ...], "libs": {"소스id": ["라이브러리id", ...]}}}}
theme/accent가 ""(또는 없음)이면 관리자가 정한 기본값을 따른다.
브라우저(localStorage)에만 두면 기기마다 달라서, 로그인한 사람 기준으로 서버에 둔다.
"""
import json
import os
import re
import threading

from . import config_store

_lock = threading.Lock()
MAX_ITEMS = 5000
MAX_LEN = 500


def _str_list(value):
    if not isinstance(value, list):
        raise ValueError("목록이어야 합니다.")
    out = []
    for v in value[:MAX_ITEMS]:
        v = str(v)
        if v and len(v) <= MAX_LEN and v not in out:
            out.append(v)
    return out


# 화면 테마와 강조색 (web/css/app.css의 :root[data-theme=...] / [data-accent=...]와 같은 이름)
THEMES = ("cinema", "dark", "light", "black", "navy", "auto")   # cinema: 넷플릭스풍 (기본)
ACCENTS = ("amber", "blue", "green", "purple", "red", "pink", "teal")


def _choice(options):
    def check(value):
        value = str(value or "")
        if value and value not in options:
            raise ValueError(f"알 수 없는 값: {value}")
        return value
    return check


def _version(value):
    """마지막으로 "새로워진 점"을 본 버전 ("1.1.2" 꼴, 없으면 "")"""
    value = str(value or "")
    if value and not re.fullmatch(r"\d{1,4}(\.\d{1,4}){0,3}", value):
        raise ValueError(f"버전 형식이 아닙니다: {value}")
    return value


def _iso_time(value):
    """텔레그램 "새로 올라온 영상"을 마지막으로 본 시각 (ISO, 영상 date와 같은 꼴)"""
    value = str(value or "")
    if value and (len(value) > 40 or not re.fullmatch(r"\d{4}-\d\d-\d\dT[0-9:.+\-Z]*", value)):
        raise ValueError(f"시각 형식이 아닙니다: {value}")
    return value


def _nav_order(value):
    """사이드바 순서 {"sources": [소스id...], "libs": {소스id: [라이브러리id...]}} (빈 값이면 설정 순서대로)"""
    if not value:
        return {}
    if not isinstance(value, dict):
        raise ValueError("메뉴 순서 형식이 아닙니다.")
    libs = value.get("libs") if isinstance(value.get("libs"), dict) else {}
    return {"sources": _str_list(value.get("sources") or [])[:200],
            "libs": {str(k)[:MAX_LEN]: _str_list(v)[:500] for k, v in list(libs.items())[:200] if isinstance(v, list)}}


def _fav_items(value):
    """즐겨찾는 항목 [{pid, id, title, image, sub}] (레시피 등 - 목록을 다시 받지 않고 카드를 그리게 제목·그림도)"""
    if not isinstance(value, list):
        raise ValueError("목록이어야 합니다.")
    out, seen = [], set()
    for v in value[:500]:
        if not isinstance(v, dict):
            continue
        pid, iid = str(v.get("pid") or "")[:64], str(v.get("id") or "")[:200]
        image = str(v.get("image") or "")[:1000]
        if not pid or not iid or (pid, iid) in seen:
            continue
        seen.add((pid, iid))
        out.append({"pid": pid, "id": iid, "title": str(v.get("title") or "")[:200],
                    "image": image if re.match(r"^(https?://|/)", image) else "", "sub": str(v.get("sub") or "")[:100]})
    return out


def _lib_map(value):
    """소스 id -> 라이브러리 id 목록 (홈 "최근 추가"에 쓸 라이브러리 - 소스가 없으면 그 소스는 전부)"""
    if not isinstance(value, dict):
        raise ValueError("소스마다의 목록이어야 합니다.")
    return {str(k)[:MAX_LEN]: _str_list(v)[:500] for k, v in list(value.items())[:200] if str(k) and isinstance(v, list)}


# 받아 주는 키와 검사 함수
KEYS = {"fav_channels": _str_list, "theme": _choice(THEMES), "accent": _choice(ACCENTS), "seen_version": _version, "tg_seen": _iso_time,
        "nav_order": _nav_order, "fav_items": _fav_items,
        "home_hidden": lambda v: _str_list(v)[:200],   # 홈에 안 보일 소스 id들 (사이드바에서는 그대로)
        "home_recent_libs": _lib_map,                  # 홈 "최근 추가"(합친 줄)에 쓸 라이브러리 (Plex·Shyni·텔레그램, 소스마다)
        "home_recent_rows": _lib_map}                  # 홈에 따로 한 줄로 볼 라이브러리의 최근 추가 (소스마다)


def _path():
    return os.path.join(config_store.DATA_DIR, "prefs.json")


def _load_all():
    try:
        with open(_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _save_all(data):
    os.makedirs(config_store.DATA_DIR, exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, _path())


def get(user):
    return dict(_load_all().get(str(user).lower(), {}))


def update(user, changes):
    """알려진 키만 검사해서 덮어쓴다. 모르는 키는 ValueError."""
    if not isinstance(changes, dict):
        raise ValueError("JSON 객체여야 합니다.")
    clean = {}
    for k, v in changes.items():
        if k not in KEYS:
            raise ValueError(f"알 수 없는 항목: {k}")
        clean[k] = KEYS[k](v)
    with _lock:
        data = _load_all()
        mine = data.setdefault(str(user).lower(), {})
        mine.update(clean)
        _save_all(data)
        return dict(mine)


def forget(user):
    with _lock:
        data = _load_all()
        if data.pop(str(user).lower(), None) is not None:
            _save_all(data)


def load_all():
    return _load_all()


def replace_all(data):
    """백업 복원용. 사용자마다 알려진 키만 검사해서 남긴다."""
    out = {}
    for user, items in (data or {}).items():
        if isinstance(items, dict):
            mine = out[str(user).lower()] = {}
            for k, v in items.items():
                try:
                    if k in KEYS:
                        mine[k] = KEYS[k](v)
                except ValueError:
                    pass  # 다른 버전에서 만든 값 등은 버린다
    with _lock:
        _save_all(out)
