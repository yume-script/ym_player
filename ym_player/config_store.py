"""소스 설정 저장소 - ym_player/data/config.json (git에 안 올라감).

소스 하나는 이렇게 생겼다:
    {"id": "abc123", "type": "plex", "name": "우리집 Plex", "enabled": true,
     "url": "http://192.168.0.10:32400", "token": "...", "verify_ssl": true,
     "hidden_libraries": ["3"]}       <- 가져오지 않을 Plex 라이브러리(섹션 key). 새 라이브러리는 기본으로 보임
    {"id": "tg1", "type": "telegram", "name": "텔레그램", "enabled": true, "api_id": "123456",
     "api_hash": "...", "phone": "+8210...", "channels": [{"id": 1234567890, "title": "영화 채널", "kind": "video"}]}
    {"id": "pod1", "type": "podcast", "name": "팟캐스트", "enabled": true,
     "feeds": [{"id": "주소에서 만든 id", "url": "https://.../rss", "title": "프로그램 이름"}]}
    {"id": "def456", "type": "iptv", "name": "개인", "enabled": true,
     "m3u": "http://.../playlist.m3u", "m3u_text": "#EXTM3U ...", "epg": "http://.../epg.xml.gz",
     "iface": "", "transcode": "off", "hwaccel": "none", "height": 720, "device": "/dev/dri/renderD128"}
        m3u/epg에는 주소를 한 줄에 하나씩 여러 개 넣을 수 있다 (합쳐서 한 채널 목록/편성표로 보여 줌).
        m3u_text는 붙여 넣은(파일로 올린) M3U 내용. 채널 주소가 udp:// · rtp:// 멀티캐스트면 이 서버가 받아 보낸다
        (udpcast.py - iface·transcode…는 그 설정). 예전의 "udp"(멀티캐스트 IPTV) 소스는 불러올 때 이 모양으로 바꾼다

Plex 토큰은 브라우저로 내보내지 않는다(public_config가 has_token만 알려준다). 화면에서
저장할 때 토큰 칸을 비워 보내면 기존 토큰을 그대로 둔다.
"""
import json
import re
import os
import secrets
import threading
import uuid

DATA_DIR = os.environ.get("MP_DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")

SOURCE_TYPES = ("plex", "iptv", "telegram", "radio", "podcast", "cctv", "brunch", "recipe", "bookoasis", "kradio", "shyni", "news", "rss")
_SECRET_FIELDS = ("token", "api_hash", "tmdb_key", "api_key", "password", "totp_secret", "session_token", "trust_cookies", "wavve_password")
_lock = threading.Lock()


def _default():
    return {"client_id": str(uuid.uuid4()), "sources": []}


def load():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        cfg = None
    if not isinstance(cfg, dict):
        cfg = _default()
        save(cfg)
    cfg.setdefault("client_id", str(uuid.uuid4()))
    cfg.setdefault("sources", [])
    if _migrate(cfg):
        save(cfg)
    return cfg


def save(cfg):
    with _lock:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_FILE)


def clean_general(raw):
    """설정 > 공통 (모든 사용자에게 적용). hide_bl_gl: 웹툰 목록에서 BL·GL 작품 숨기기,
    prefer_tg: Plex에서 재생할 때 텔레그램에 같은 영상(자동 올리기로 올린 것)이 있으면 그것을 먼저 (기본 켬),
    plex_mp4: 브라우저가 그대로 못 여는 Plex 원본(MKV 등)을 HLS 변환 대신 서버가 MP4로 바꿔 두고 원본처럼 재생 (기본 켬)"""
    raw = raw if isinstance(raw, dict) else {}
    return {"hide_bl_gl": bool(raw.get("hide_bl_gl")), "prefer_tg": bool(raw.get("prefer_tg", True)),
            "plex_mp4": bool(raw.get("plex_mp4", True))}


def get_source(cfg, source_id):
    for s in cfg.get("sources", []):
        if s.get("id") == source_id:
            return s
    return None


def public_config(cfg):
    """브라우저로 내보낼 모양 - 비밀값은 빼고 has_token만."""
    out = []
    for s in cfg.get("sources", []):
        pub = {k: v for k, v in s.items() if k not in _SECRET_FIELDS}
        pub["has_token"] = bool(s.get("token"))
        pub["has_api_hash"] = bool(s.get("api_hash"))
        pub["has_tmdb_key"] = bool(s.get("tmdb_key"))
        pub["has_api_key"] = bool(s.get("api_key"))
        pub["has_password"] = bool(s.get("password"))
        if s.get("type") == "iptv":
            pub["has_wavve_password"] = bool(s.get("wavve_password"))
        if s.get("type") == "shyni":
            pub["has_totp_secret"] = bool(s.get("totp_secret"))
            pub["has_session"] = bool(s.get("session_token"))
        out.append(pub)
    return {"client_id": cfg.get("client_id"), "sources": out}


def clean_logos(raw):
    """[{"name": 채널 이름, "url": 그림 주소}] - http(s) 그림만, 이름 겹치면 뒤의 것"""
    out = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("name") or "").split())[:60]
        url = str(item.get("url") or "").strip()
        if name and re.match(r"^https?://\S+$", url) and len(url) <= 1000:
            out[name] = url
    return [{"name": k, "url": v} for k, v in out.items()][:500]


def clean_names(raw):
    """[{"from": 원래 채널 이름, "to": 보여 줄 이름}] - 같거나 빈 것은 빼고, 원래 이름이 겹치면 뒤의 것"""
    out = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        a = " ".join(str(item.get("from") or "").split())[:60]
        b = " ".join(str(item.get("to") or "").split())[:60]
        if a and b and a != b:
            out[a] = b
    return [{"from": k, "to": v} for k, v in out.items()][:500]


def _udp_to_iptv(src):
    """예전 "udp"(멀티캐스트 IPTV) 소스 -> IPTV 소스 (붙여 넣은 M3U는 m3u_text로). id는 그대로 - 즐겨찾기가 안 깨지게"""
    return {**src, "type": "iptv", "vlc": True, "m3u": "", "m3u_text": src.get("m3u") or ""}


def _migrate(cfg):
    """예전 설정을 지금 모양으로. 바꾼 것이 있으면 True"""
    changed = False
    sources = cfg.get("sources") if isinstance(cfg.get("sources"), list) else []
    for i, s in enumerate(sources):
        if isinstance(s, dict) and s.get("type") == "udp":
            sources[i] = _udp_to_iptv(s)
            changed = True
    if not cfg.get("mcast_in_vlc"):
        # 멀티캐스트 채널(udp:// · rtp://)을 붙여 넣은 IPTV 소스는 VLC 소스로 (한 번만 - 나중에 사용자가 되돌려도 다시 옮기지 않게).
        # 내장 라이브를 쓰는 소스는 IPTV에 남긴다
        for s in sources:
            if (isinstance(s, dict) and s.get("type") == "iptv" and not s.get("vlc") and not s.get("live")
                    and _has_mcast(s.get("m3u_text"))):
                s["vlc"] = True
        cfg["mcast_in_vlc"] = True
        changed = True
    return changed


def _has_mcast(text):
    return any(line.strip().lower().startswith(("udp://", "rtp://")) for line in str(text or "").splitlines())


def _clean_source(raw, old):
    if raw.get("type") == "udp":   # (예전 화면이 보낸 것)
        raw = _udp_to_iptv(raw)
    stype = raw.get("type")
    if stype not in SOURCE_TYPES:
        raise ValueError(f"알 수 없는 소스 종류: {stype}")
    src = {
        "id": str(raw.get("id") or secrets.token_hex(4)),
        "type": stype,
        "name": str(raw.get("name") or {"plex": "Plex", "iptv": "IPTV", "telegram": "Telegram", "radio": "라디오", "podcast": "팟캐스트", "cctv": "도로 CCTV",
                                   "brunch": "브런치 연재", "recipe": "만개의레시피", "bookoasis": "BookOasis", "kradio": "공중파 라디오", "shyni": "Shyni",
                                   "news": "신문", "rss": "RSS"}[stype]).strip(),
        "enabled": bool(raw.get("enabled", True)),
    }
    # 사이드바·화면 제목에 쓸 아이콘(Font Awesome 이름)과 색 (비우면 소스 종류의 기본 아이콘·글자색)
    icon = str(raw.get("icon") or "").strip()
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", icon):
        src["icon"] = icon
    color = str(raw.get("color") or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        src["color"] = color.lower()
    if stype in ("plex", "shyni"):   # 영화·TV 라이브러리 위쪽의 큰 배경 배너 (기본 켬)
        src["hero"] = bool(raw.get("hero", True))
    if stype == "plex":
        src["url"] = str(raw.get("url") or "").strip().rstrip("/")
        if not src["url"]:
            raise ValueError(f"[{src['name']}] Plex 서버 주소가 비어 있습니다.")
        token = str(raw.get("token") or "").strip()
        src["token"] = token or (old or {}).get("token", "")
        src["verify_ssl"] = bool(raw.get("verify_ssl", True))
        hidden = raw.get("hidden_libraries") or []
        src["hidden_libraries"] = sorted({str(k) for k in hidden if str(k).strip()}) if isinstance(hidden, list) else []
    elif stype == "telegram":
        # api_hash는 Plex 토큰처럼 브라우저로 안 내보내고, 빈 칸으로 저장하면 기존 값 유지
        src["api_id"] = str(raw.get("api_id") or "").strip()
        api_hash = str(raw.get("api_hash") or "").strip()
        src["api_hash"] = api_hash or (old or {}).get("api_hash", "")
        # 작품 정보(TMDB) API 키 - 비밀값이라 브라우저로 안 내보내고, 빈 칸이면 기존 값 유지
        tmdb_key = str(raw.get("tmdb_key") or "").strip()[:400]
        if tmdb_key or (old or {}).get("tmdb_key"):
            src["tmdb_key"] = tmdb_key or (old or {}).get("tmdb_key", "")
        src["phone"] = str(raw.get("phone") or "").strip()
        channels = []
        for c in raw.get("channels") or []:
            if isinstance(c, dict) and str(c.get("id", "")).lstrip("-").isdigit():
                ch = {"id": int(c["id"]), "title": str(c.get("title") or c["id"])[:200]}
                if c.get("kind") in ("video", "image", "webtoon", "doc", "music", "videolink"):   # 영상만 / 사진만 / 웹툰(압축 파일) / 책(PDF·EPUB) (없으면 영상+사진)
                    ch["kind"] = c["kind"]
                name = str(c.get("name") or "").strip()[:200]   # 화면에 보일 이름 (비우면 텔레그램 채널 이름)
                if name and name != ch["title"]:
                    ch["name"] = name
                if c.get("ep_order") in ("asc", "desc"):  # 시리즈 회차 목록 순서 (없으면 1화부터)
                    ch["ep_order"] = c["ep_order"]
                if c.get("hidden"):   # 숨김: 라이브러리 칩·홈·검색에 안 보임 - Plex·Shyni에서 재생할 곳 고르기(같은 영상)에만 쓰임
                    ch["hidden"] = True
                channels.append(ch)
        src["channels"] = channels
    elif stype == "radio":
        stations = raw.get("stations")
        # 새로 추가하면서 비워 두면 기본 방송국
        src["stations"] = clean_stations(stations if stations else DEFAULT_STATIONS)
        if not src["stations"]:
            raise ValueError(f"[{src['name']}] 방송국이 하나도 없습니다.")
    elif stype == "cctv":
        from .cctv import clean_settings
        src.update(clean_settings(raw, old))
    elif stype == "bookoasis":
        from .bookoasis import clean_settings as clean_bookoasis
        try:
            src.update(clean_bookoasis(raw, old))
        except ValueError as e:
            raise ValueError(f"[{src['name']}] {e}")
    elif stype == "shyni":
        from .shyni import clean_settings as clean_shyni
        try:
            src.update(clean_shyni(raw, old))
        except ValueError as e:
            raise ValueError(f"[{src['name']}] {e}")
    elif stype == "kradio":
        src["logos"] = clean_logos(raw.get("logos"))   # 관리자가 정한 채널 로고 (없으면 화면이 글자 로고를 그린다)
        src["names"] = clean_names(raw.get("names"))   # 관리자가 바꾼 채널 이름 (주파수를 붙이는 등)
    elif stype in ("news", "rss"):
        from .news import clean_settings as clean_news
        try:
            src.update(clean_news(stype, raw))
        except ValueError as e:
            raise ValueError(f"[{src['name']}] {e}")
    elif stype in ("brunch", "recipe"):
        pass   # 설정 칸 없음 (정해진 사이트의 공개 목록을 읽는다)
    elif stype == "podcast":
        from .podcast import clean_feeds   # (podcast가 config_store를 가져다 쓴다)
        src["feeds"] = clean_feeds(raw.get("feeds"))
    else:
        from . import iptv, udpcast
        if raw.get("vlc"):   # VLC 소스: IPTV와 같게 읽지만 설정·사이드바에서 따로 (아무 주소나 넣어 보는 곳)
            src["vlc"] = True
            if not raw.get("name"):
                src["name"] = "VLC"
            src.setdefault("icon", "circle-play")
        src["m3u"] = "\n".join(url_list(raw.get("m3u")))
        src["epg"] = "\n".join(url_list(raw.get("epg")))
        check_local_list(src["m3u"], f"[{src['name']}] M3U 주소")
        check_local_list(src["epg"], f"[{src['name']}] EPG 주소")
        # 붙여 넣은(파일로 올린) M3U 내용 - 주소로 받을 수 없는 목록 (셋톱박스용 멀티캐스트 목록 등)
        text = str(raw.get("m3u_text") or "").replace("\r\n", "\n").strip()
        if len(text.encode("utf-8")) > udpcast.M3U_MAX:
            raise ValueError(f"[{src['name']}] 붙여 넣은 M3U가 너무 깁니다 (최대 {udpcast.M3U_MAX // 1024}KB).")
        if text and not iptv.parse_m3u(text):
            raise ValueError(f"[{src['name']}] 붙여 넣은 M3U에서 채널을 찾지 못했습니다 (#EXTINF 다음 줄에 주소).")
        src["m3u_text"] = text
        src["epg_builtin"] = bool(raw.get("epg_builtin"))   # 내장 EPG(epgmaker.py - epg2xml)를 이 소스의 편성표에 합치기
        # 멀티캐스트(udp:// · rtp://) 채널을 받을 네트워크 카드·변환
        try:
            src.update(udpcast.clean_options(raw))
        except ValueError as e:
            raise ValueError(f"[{src['name']}] {e}")
        # 채팅 패널: 채널 이름이 접두어로 시작하면 재생 화면 오른쪽에 이 주소를 띄운다 (브라우저가 바로 엶 - 서버는 받지 않음).
        # 접두어가 비어 있으면 이 소스의 모든 채널
        chat_url = str(raw.get("chat_url") or "").strip()[:1000]
        if chat_url and not chat_url.lower().startswith(("http://", "https://")):
            raise ValueError(f"[{src['name']}] 채팅 패널 주소는 http:// 또는 https://로 시작해야 합니다.")
        src["chat_url"] = chat_url
        src["chat_prefix"] = str(raw.get("chat_prefix") or "").strip()[:80]
        # 채팅 주소(토큰)가 자주 바뀌는 곳: 사이트 페이지 / 주소 공지 텔레그램 채널에서 그때그때 찾는다 (chatfind.py)
        for key, label in (("chat_site", "채팅을 찾을 사이트 주소"), ("chat_notice", "주소 공지 텔레그램 채널")):
            v = str(raw.get(key) or "").strip()[:500]
            if v and not v.lower().startswith(("http://", "https://")):
                raise ValueError(f"[{src['name']}] {label}는 http:// 또는 https://로 시작해야 합니다.")
            src[key] = v
        host = re.sub(r"^https?://", "", str(raw.get("chat_host") or "").strip().lower()).split("/")[0][:200]
        if host and not re.fullmatch(r"[a-z0-9.-]+", host):
            raise ValueError(f"[{src['name']}] 채팅 주소의 호스트는 bizchataicloud.com 같은 이름만 넣어 주세요.")
        src["chat_host"] = host
        # 내장 라이브 (livetv.py - KBS·MBC·SBS 온에어)
        from .livetv import clean_options as clean_live
        try:
            src.update(clean_live(raw, old))
        except ValueError as e:
            raise ValueError(f"[{src['name']}] {e}")
        if src.get("vlc") and not src["m3u"] and not src["m3u_text"]:
            raise ValueError(f"[{src['name']}] 주소가 비어 있습니다 (M3U·방송·영상 주소를 한 줄에 하나씩, 또는 M3U 파일 불러오기).")
        if not src["m3u"] and not src["m3u_text"] and not src["live"]:
            raise ValueError(f"[{src['name']}] M3U 주소도, 붙여 넣은 M3U도, 내장 라이브도 비어 있습니다 (방송사·웨이브).")
    return src


# 인터넷 라디오 기본 방송국 (방송국이 공개한 스트림 주소). 설정에서 바꾸거나 더할 수 있다.
DEFAULT_STATIONS = [
    {"name": "RelaxingJazz", "subtitle": "Smooth Jazz", "url": "https://443-1.autopo.st/171/stream/3/",
     "homepage": "https://relaxingjazz.com/"},
    {"name": "Radio Swiss Jazz", "subtitle": "Jazz · Blues · Soul", "url": "https://stream.srg-ssr.ch/srgssr/rsj/mp3/128",
     "homepage": "https://www.radioswissjazz.ch/"},
    {"name": "Jazz24", "subtitle": "Classic & Modern Jazz", "url": "https://knkx-live-a.edge.audiocdn.com/6285_128k",
     "homepage": "https://www.jazz24.org/"},
]


MAX_STATIONS = 500   # 한국 지역 라디오(194개)를 다 넣어도 넉넉하게


def clean_stations(value):
    """라디오 방송국 목록 검사. 이름과 http(s) 스트림 주소가 있어야 하고, id는 이름에서 만든다 (즐겨찾기가 안 깨지게)."""
    import re as _re
    out, seen = [], set()
    for st in value if isinstance(value, list) else []:
        if not isinstance(st, dict):
            continue
        name = str(st.get("name") or "").strip()[:80]
        url = str(st.get("url") or "").strip()
        if not name or not url.startswith(("http://", "https://")):
            continue
        sid = str(st.get("id") or "").strip() or (_re.sub(r"[\W_]+", "-", name.lower()).strip("-") or "station")
        base, n = sid[:40], 2
        while sid in seen:
            sid = f"{base}-{n}"
            n += 1
        seen.add(sid)
        home = str(st.get("homepage") or "").strip()
        item = {"id": sid, "name": name, "subtitle": str(st.get("subtitle") or "").strip()[:80], "url": url[:500],
                "homepage": home[:300] if home.startswith(("http://", "https://")) else ""}
        group = str(st.get("group") or "").strip()[:40]   # 분류 (지역 등) - 방송국 화면에서 골라 보기
        if group:
            item["group"] = group
        out.append(item)
    return out[:MAX_STATIONS]


def url_list(value):
    """M3U/EPG 칸 값 -> 주소 목록. 한 줄에 하나(목록으로 와도 됨), 빈 줄과 '#' 메모 줄과 같은 주소는 뺀다."""
    lines = value if isinstance(value, list) else str(value or "").splitlines()
    out = []
    for line in lines:
        line = str(line or "").strip()
        if line and not line.startswith("#") and line not in out:
            out.append(line)
    return out


LOCAL_EXTS = (".m3u", ".m3u8", ".txt", ".xml", ".gz", ".xmltv")


def local_path(entry):
    """M3U/EPG 칸의 한 줄이 이 서버 안의 파일이면 그 절대 경로, 주소(http:// 등)면 None.
    file:///경로, /절대/경로, C:\경로, 상대 경로(데이터 폴더 기준 - 도커면 볼륨 안) 모두 된다"""
    entry = str(entry or "").strip()
    if entry.lower().startswith("file://"):
        from urllib.parse import unquote, urlparse
        entry = unquote(urlparse(entry).path)
        if re.match(r"^/[A-Za-z]:[/\\]", entry):   # file:///C:/… (윈도우)
            entry = entry[1:]
    elif "://" in entry:
        return None
    entry = os.path.expanduser(entry)
    if not os.path.isabs(entry):
        entry = os.path.join(DATA_DIR, entry)
    return os.path.normpath(entry)


def _entry_addr(line):
    """"이름 | 주소" 줄의 주소 (iptv.split_entry와 같은 규칙)"""
    return line.partition(" | ")[2].strip() if " | " in line else line


def check_local_list(value, label):
    """칸 안의 파일 줄이 받을 수 있는 종류(.m3u·.m3u8·.txt·.xml·.gz)인지 - 아니면 ValueError"""
    for line in url_list(value):
        path = local_path(_entry_addr(line))
        if path is not None and not path.lower().endswith(LOCAL_EXTS):
            raise ValueError(f"{label}: 이 서버 안의 파일은 {'·'.join(LOCAL_EXTS)} 파일만 읽습니다 ({line}).")


def local_stamp(value):
    """칸 안의 파일들의 (경로, 고친 시각, 크기) - 파일을 고치면 기억해 둔 목록을 새로 읽게 (캐시 키에 넣는다)"""
    out = []
    for line in url_list(value):
        path = local_path(_entry_addr(line))
        if path is not None:
            try:
                st = os.stat(path)
                out.append((path, st.st_mtime_ns, st.st_size))
            except OSError:
                out.append((path, 0, 0))
    return tuple(out)


def replace_sources(cfg, raw_sources):
    """화면에서 보낸 소스 목록으로 통째로 바꾼다. 토큰 칸이 비면 기존 토큰 유지."""
    if not isinstance(raw_sources, list):
        raise ValueError("sources는 목록이어야 합니다.")
    old_by_id = {s.get("id"): s for s in cfg.get("sources", []) if isinstance(s.get("id"), str)}
    out = []
    for r in raw_sources:
        if not isinstance(r, dict):
            continue
        rid = r.get("id") if isinstance(r.get("id"), str) else None
        if r.get("keep"):
            # 화면에서 바꾸지 않은 소스 - 저장된 것을 그대로 (요청을 작게)
            if rid not in old_by_id:
                raise ValueError("저장된 소스를 찾을 수 없습니다. 화면을 새로고침한 뒤 다시 저장해 주세요.")
            out.append(old_by_id[rid])
            continue
        out.append(_clean_source(r, old_by_id.get(rid)))
    _share_telegram_api(out)
    cfg["sources"] = out
    return cfg


def _share_telegram_api(sources):
    """텔레그램 계정을 더 넣을 때 API ID/Hash를 비워 두면 다른 텔레그램 소스의 값을 같이 쓴다
    (my.telegram.org의 앱 하나로 여러 계정이 로그인할 수 있다 - 계정마다 다시 발급받지 않아도 되게)"""
    tgs = [s for s in sources if s.get("type") == "telegram"]
    have = [s for s in tgs if s.get("api_id") and s.get("api_hash")]
    if not have:
        return
    for s in tgs:
        if s.get("api_hash"):
            continue
        donor = next((d for d in have if d["api_id"] == s.get("api_id")), None) or (have[0] if not s.get("api_id") else None)
        if donor:
            s["api_id"], s["api_hash"] = donor["api_id"], donor["api_hash"]
