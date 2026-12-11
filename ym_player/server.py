"""YMPlayer 서버 - Plex 스타일 웹 화면 + Plex/IPTV 중계.

실행:  python -m ym_player            (기본 http://127.0.0.1:8899)
환경변수:
    MP_HOST / MP_PORT        듣는 주소/포트 (기본 127.0.0.1 / 8899)
    MP_USER / MP_PASSWORD    사용자가 아직 없을 때 이 아이디/비밀번호로 첫 관리자를 만든다
                             (없으면 첫 접속 화면에서 관리자 계정을 만든다 - auth.py)
    MP_DATA_DIR              설정 폴더 (기본 ym_player/data)

하는 일:
- /                       web/index.html (단일 페이지 앱) - 로그인해야 열림, 아니면 /login
- /login, /api/auth/...   로그인 화면, 로그인/로그아웃/첫 관리자 만들기/비밀번호 변경
- /api/users              사용자 관리 (관리자만)
- /api/me/prefs           내 즐겨찾기 채널 등 사용자별 작은 설정 (prefs.py)
- /api/admin/...          상태 점검, 백업 내려받기/복원, 동영상 캐시 설정/비우기, 화면 이름/아이콘 (관리자만)
- /api/branding, /brand/icon  화면 이름과 아이콘 (로그인 화면도 쓰므로 로그인 없이)
- /api/config             소스 목록 조회/저장 (Plex 토큰은 브라우저로 안 내보냄)
- /api/iptv/{id}/channels M3U를 받아 채널 목록 JSON으로
- /api/iptv/{id}/epg      XMLTV(.gz 포함)를 받아 지금-3시간 ~ +24시간 편성표 JSON으로
- /api/stream?url=        CORS/혼합콘텐츠로 막힌 스트림 중계 (.m3u8 안 주소까지 바꿔줌)
- /api/iptv/{id}/mcast/{ch} M3U의 멀티캐스트(udp/rtp) 채널을 이 서버가 받아 MPEG-TS로 (udpcast.py)
- /api/plex/{id}/...      Plex 서버 API/이미지/스트림 중계 - 토큰은 서버가 붙인다
- /api/plex-sub/{id}      Plex 외부 자막(srt/smi/ass/vtt)을 WebVTT로 바꿔 줌
- /api/tg/{id}/...        텔레그램 로그인/채널/영상 목록/스트림/썸네일/이어보기 (telegram_src.py),
                          브라우저가 못 여는 영상은 ffmpeg 서버 변환 (transcode.py)
- /api/plex-auth/...      plex.tv PIN 로그인 (토큰/서버 목록 받아오기)
"""
import asyncio
import base64
import binascii
import collections
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import re
import os
import platform
import secrets
import shutil
import time
from urllib.parse import quote, urlencode, urljoin, urlparse

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector, web
from yarl import URL

from . import __version__, activity, auth, metasource, bookoasis, brunch, perf, cctv, chatfind, cloudplay, config_store, discord_feed, dlna, dvr, epgmaker, folder_watch, iptv, kradio, livetv, mcp, media_cache, memtrim, mp4cache, netguard, news, podcast, prefs, radio, recipe, selfupdate, shyni, subtitles, telegram_src, tg_posters, tmdb, transcode, udpcast, updates, wavve

log = logging.getLogger("ym_player")

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
PRODUCT = "YMPlayer"
TEXT_MAX_BYTES = 80 * 1024 * 1024  # 통합 EPG가 수십 MB인 경우가 있어 넉넉히
CHANNEL_CACHE_SEC = 10 * 60
EPG_CACHE_SEC = 30 * 60
EPG_PAST_SEC = 3 * 3600
EPG_FUTURE_SEC = 24 * 3600
DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"

# 응답으로 그대로 넘겨줄 헤더 (나머지 hop-by-hop/압축 헤더는 버린다)
_PASS_RESP_HEADERS = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges",
                      "Cache-Control", "Last-Modified", "ETag")
_PASS_REQ_HEADERS = ("Range", "Accept", "Accept-Language", "Content-Type", "If-None-Match", "If-Modified-Since")


class _RecentWarnings(logging.Handler):
    """상태 화면에 보여줄 최근 경고/오류 몇 개 (메모리에만)."""

    def __init__(self, size=60):
        super().__init__(logging.WARNING)
        self.items = collections.deque(maxlen=size)

    def emit(self, record):
        try:
            self.items.append({"time": record.created, "level": record.levelname, "logger": record.name,
                               "message": record.getMessage()[:500]})
        except Exception:
            pass


RECENT = _RecentWarnings()


class _LogBuffer(logging.Handler):
    """설정 > 로그 탭에 보여줄 최근 로그 (INFO 이상, 메모리에 LOG_KEEP줄). 요청마다 찍히는 접속 기록(aiohttp.access)은 뺀다."""

    def __init__(self, size=3000):
        super().__init__(logging.INFO)
        self.items = collections.deque(maxlen=size)
        self.seq = 0

    def emit(self, record):
        if record.name == "aiohttp.access":
            return
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg += "\n" + logging.Formatter().formatException(record.exc_info)
            self.seq += 1
            self.items.append({"id": self.seq, "time": record.created, "level": record.levelname,
                               "logger": record.name, "message": msg[:4000]})
        except Exception:
            pass

    def load_file(self, paths):
        """지난 실행의 로그 파일(오래된 것부터)을 읽어 최근 maxlen줄을 채운다 - 업데이트·재시작해도 로그 탭이 비지 않게.
        한 줄 모양: "2026-11-14 01:02:03,123 INFO 이름: 내용" (여러 줄 오류는 앞 줄에 붙임). 돌려준 수 = 읽은 항목 수"""
        items = collections.deque(maxlen=self.items.maxlen)
        pat = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:,(\d{1,3}))? (DEBUG|INFO|WARNING|ERROR|CRITICAL) ([^:\s]+): (.*)$")
        for path in paths:
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        line = line.rstrip("\n")
                        m = pat.match(line)
                        if m:
                            try:
                                t = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")) + int(m.group(2) or 0) / 1000
                            except ValueError:
                                continue
                            items.append({"time": t, "level": m.group(3), "logger": m.group(4), "message": m.group(5)[:4000]})
                        elif items and line:
                            items[-1]["message"] = (items[-1]["message"] + "\n" + line)[:4000]
            except OSError:
                continue
        self.items = collections.deque([*items, *self.items], maxlen=self.items.maxlen)   # 지금 실행에서 남긴 줄보다 앞에
        for i, it in enumerate(self.items):   # id는 오래된 것부터 늘어나게 다시
            it["id"] = i + 1
        self.seq = len(self.items)
        return len(items)

    def query(self, after=0, level="", q="", limit=500):
        """after보다 새 줄 중 level 이상, q가 들어간 것 (오래된 것부터, 최근 limit줄)"""
        rank = logging.getLevelName(level.upper()) if level else 0
        rank = rank if isinstance(rank, int) else 0
        q = q.casefold()
        rows = [it for it in list(self.items) if it["id"] > after
                and logging.getLevelName(it["level"]) >= rank
                and (not q or q in it["message"].casefold() or q in it["logger"].casefold())]
        return rows[-limit:]


LOGS = _LogBuffer()
LOG_FILE_NAME = "ymplayer.log"


def log_file_path():
    return os.path.join(config_store.DATA_DIR, "logs", LOG_FILE_NAME)


def setup_file_log():
    """데이터 폴더/logs/ymplayer.log 에도 남긴다 (5MB씩 3개까지 돌려 씀) - 서버를 다시 켜도 지난 로그를 받을 수 있게"""
    from logging.handlers import RotatingFileHandler
    try:
        os.makedirs(os.path.dirname(log_file_path()), exist_ok=True)
        fh = RotatingFileHandler(log_file_path(), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    except OSError as e:
        log.warning("로그 파일을 열지 못했습니다 (%s): %s", log_file_path(), e)
        return
    # 지난 실행의 로그를 로그 탭(메모리)으로 - 파일에 이번 실행 줄이 붙기 전에 읽는다
    path = log_file_path()
    n = LOGS.load_file([f"{path}.{i}" for i in (3, 2, 1)] + [path])
    for it in list(LOGS.items)[-RECENT.items.maxlen * 4:]:   # 상태 탭의 최근 경고도
        if it["level"] in ("WARNING", "ERROR", "CRITICAL"):
            RECENT.items.append({"time": it["time"], "level": it["level"], "logger": it["logger"], "message": it["message"][:500]})
    fh.setLevel(logging.INFO)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    fh.addFilter(lambda r: r.name != "aiohttp.access")
    logging.getLogger().addHandler(fh)
    if n:
        log.info("지난 로그 %s줄을 로그 탭으로 읽어 왔습니다 (%s)", n, path)


STARTED = time.time()

HTTP = web.AppKey("http", ClientSession)
HTTP_GUARDED = web.AppKey("http_guarded", ClientSession)   # 관리자가 아닌 사람의 스트림 중계용 - 안쪽 주소는 열지 않음 (netguard.py)
STREAM_POLICY = web.AppKey("stream_policy", netguard.Policy)
CHAT_FINDER = web.AppKey("chat_finder", chatfind.ChatFinder)   # IPTV 채팅 패널 주소 찾기 (공개 주소만 여는 따로 된 연결)
CHANNEL_CACHE = web.AppKey("channel_cache", dict)
EPG_CACHE = web.AppKey("epg_cache", dict)
UDP = web.AppKey("udp", udpcast.Hub)
TELEGRAM = web.AppKey("telegram", dict)
REQUIRE_AUTH = web.AppKey("require_auth", bool)
TG_INTERNAL = web.AppKey("tg_internal", dict)   # ffmpeg용 내부 주소 토큰 -> (소스id, 채널, 메시지, 만료)
TG_PLAY_ERR = web.AppKey("tg_play_err", dict)   # (사용자, 소스, 채널, 메시지) -> 브라우저 재생 요청이 실패한 이유
TG_INTERNAL_ERR = web.AppKey("tg_internal_err", dict)   # 내부 주소 토큰 -> 텔레그램에서 받다가 난 오류 (변환 실패 이유로 보여 줌)
TRANSCODES = web.AppKey("transcodes", dict)     # 사용자명 -> 돌고 있는 ffmpeg 프로세스
PLEX_FILES = web.AppKey("plex_files", dict)  # 캐시 키 -> (크기, Content-Type) - Plex 원본 파일
HLS_JOBS = web.AppKey("hls_jobs", dict)  # HLS 변환 id -> HlsJob (Safari용 서버 변환)
HLS_SWEEPER = web.AppKey("hls_sweeper", asyncio.Task)
UPDATES = web.AppKey("updates", updates.UpdateChecker)
UPDATE_TASK = web.AppKey("update_task", asyncio.Task)
DISCORD = web.AppKey("discord", discord_feed.Feed)   # 디스코드 채널 새 글 -> 아래쪽 흐르는 글
DISCORD_TASK = web.AppKey("discord_task", asyncio.Task)
ACTIVITY = web.AppKey("activity", activity.Activity)   # 지금 재생 중인 스트림 수 (/api/activity)
MEMTRIM_TASK = web.AppKey("memtrim_task", asyncio.Task)
CLOUD_TASK = web.AppKey("cloud_task", asyncio.Task)
# 텔레그램 채널 영상의 작품 정보(TMDB 포스터) 찾아 두기 - 자동 올리기는 따로 설치하는 tgup으로 옮겨 갔다
POSTERS = web.AppKey("tg_posters", tg_posters.TgPosters)
POSTERS_TASK = web.AppKey("tg_posters_task", asyncio.Task)
PROBES = web.AppKey("probes", dict)  # (소스id, 채널, 메시지) -> 돌고 있는 ffprobe (같은 영상을 겹쳐 보지 않게)  # 소스 id -> telegram_src.TelegramSource (연결을 계속 유지)


# ---------------------------------------------------------------------------
# 공통
# ---------------------------------------------------------------------------
def _json_error(status, message):
    return web.json_response({"success": False, "error": message}, status=status)


# 로그인 없이 열리는 경로 (로그인 화면과 그 화면이 쓰는 것만)
_PUBLIC_PATHS = {"/login", "/api/auth/state", "/api/auth/login", "/api/auth/setup", "/api/branding", "/brand/icon",
                 "/manifest.webmanifest", "/sw.js"}   # (앱 설치용 - 이름·아이콘과 화면 파일 저장 규칙뿐)


@web.middleware
async def auth_middleware(request, handler):
    """로그인한 사용자를 request["user"]에 넣는다. 안 했으면 API는 401, 화면은 /login으로."""
    if not request.app[REQUIRE_AUTH]:
        request["user"] = {"username": "", "role": "admin"}
        return await handler(request)
    user = auth.user_from_token(request.cookies.get(auth.COOKIE))
    if user:
        request["user"] = auth.public_user(user)
        return await handler(request)
    # VLC 같은 외부 앱: 주소의 ?xt= 재생 토큰으로 (토큰에 적힌 재생 경로만, 읽기만). 재생목록 안의 주소에도 토큰을 붙여 준다
    xt = request.query.get("xt")
    if xt and request.method in ("GET", "HEAD"):
        ext = auth.user_from_ext_token(xt, request.path)
        if ext:
            request["user"] = auth.public_user(ext)
            request["ext"] = True
            return _ext_rewrite(request, await handler(request), xt)
    # 재생 현황(/api/activity)은 이 경로만 MP_ACTIVITY_TOKEN으로도 (다른 API는 이 토큰으로 안 열린다)
    if request.path == "/api/activity" and _activity_token_ok(request):
        request["activity_token"] = True
        return await handler(request)
    # /mcp는 쿠키가 아니라 MCP 토큰으로 (mcp_endpoint가 확인)
    if request.path in _PUBLIC_PATHS or request.path.startswith(("/static/", "/s/", "/internal/tg/", "/mcp/", "/cast/")) or request.path == "/mcp":
        return await handler(request)
    if request.path.startswith("/api/"):
        return web.json_response({"success": False, "error": "로그인이 필요합니다.", "login": True}, status=401)
    raise web.HTTPFound("/login")


M3U8_TYPES = ("application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl", "audio/x-mpegurl")
_URI_ATTR = re.compile(r'URI="([^"]+)"')


def _ext_url(u, request, xt):
    """재생목록 안의 주소 -> 토큰을 붙인 이 서버 주소 (다른 서버 주소는 그대로)"""
    if not u or u.startswith(("http://", "https://", "//", "data:", "skd:")):
        return u
    path = urljoin(request.path, u)
    return f"{path}{'&' if '?' in path else '?'}xt={xt}"


def _ext_rewrite(request, resp, xt):
    """외부 앱이 받은 HLS 재생목록: 이 서버의 조각·하위 재생목록 주소에도 같은 재생 토큰을 붙인다 (VLC에는 쿠키가 없으니)"""
    if not isinstance(resp, web.Response) or resp.content_type not in M3U8_TYPES or resp.body is None:
        return resp
    try:
        text = resp.body.decode("utf-8") if isinstance(resp.body, (bytes, bytearray)) else resp.text
    except (UnicodeDecodeError, AttributeError, TypeError):
        return resp
    out = []
    for line in text.splitlines():
        t = line.strip()
        if t and not t.startswith("#"):
            line = _ext_url(t, request, xt)
        elif 'URI="' in line:
            line = _URI_ATTR.sub(lambda m: f'URI="{_ext_url(m.group(1), request, xt)}"', line)
        out.append(line)
    resp.text = "\n".join(out) + "\n"
    return resp


def _trusted_proxies(raw=None):
    """MP_TRUSTED_PROXIES (쉼표로 IP·CIDR, 기본 127.0.0.1,::1) -> 네트워크 목록. 이 주소에서 온 요청만 X-Forwarded-For를 믿는다"""
    raw = os.environ.get("MP_TRUSTED_PROXIES", "127.0.0.1,::1") if raw is None else raw
    nets = []
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            log.warning("MP_TRUSTED_PROXIES의 '%s'는 IP·CIDR이 아니라 무시합니다.", part)
    return nets


_TRUSTED = {}   # 환경변수 값 -> 네트워크 목록 (요청마다 다시 풀지 않게)


def _is_trusted(ip):
    raw = os.environ.get("MP_TRUSTED_PROXIES", "127.0.0.1,::1")
    if raw not in _TRUSTED:
        _TRUSTED.clear()
        _TRUSTED[raw] = _trusted_proxies(raw)
    try:
        addr = ipaddress.ip_address(str(ip or "").strip())
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr in net for net in _TRUSTED[raw] if net.version == addr.version)


def client_ip(request):
    """요청한 사람의 IP. 믿는 프록시(MP_TRUSTED_PROXIES)에서 온 요청이면 X-Forwarded-For를 오른쪽부터 거슬러
    믿는 프록시가 아닌 첫 주소 (왼쪽 값은 아무나 써 넣을 수 있어서 쓰지 않는다)"""
    ip = request.remote or ""
    if not _is_trusted(ip):
        return ip or "?"
    hops = [h.strip() for h in ",".join(request.headers.getall("X-Forwarded-For", [])).split(",") if h.strip()]
    for hop in reversed(hops):
        if not _is_trusted(hop):
            try:
                return str(ipaddress.ip_address(hop))
            except ValueError:
                return ip or "?"   # 모양이 틀린 값 - 믿지 않고 프록시 주소로
    return (hops[0] if hops else ip) or "?"


def request_is_https(request):
    """https로 들어온 요청인가 (https 리버스 프록시 뒤면 X-Forwarded-Proto). 쿠키의 Secure를 정할 때만 쓰므로
    누가 머리를 꾸며도 자기 쿠키가 https에서만 가게 될 뿐이다"""
    if request.secure:
        return True
    return request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower() == "https"


def _activity_token_ok(request):
    want = os.environ.get("MP_ACTIVITY_TOKEN", "")
    got = request.headers.get("X-Activity-Token", "")
    return bool(want) and hmac.compare_digest(got.encode("utf-8"), want.encode("utf-8"))


def is_admin(request):
    return request.get("user", {}).get("role") == "admin"


def admin_only(handler):
    async def wrapped(request, *args):
        if not is_admin(request):
            return _json_error(403, "관리자만 할 수 있습니다.")
        return await handler(request, *args)
    return wrapped


def username(request):
    return request.get("user", {}).get("username", "")


def require_source(request, sid):
    """이 사용자에게 허락되지 않은 소스면 404 (있다는 것도 모르게)."""
    if not auth.can_source(request.get("user"), sid):
        raise web.HTTPNotFound(text="소스를 찾을 수 없습니다.")


class DirectStream(Exception):
    """M3U 칸의 주소가 목록이 아니라 방송·영상 스트림 그 자체 (Content-Type이 video/ · audio/)"""


async def _fetch_bytes(session, url, timeout=30, headers=None, max_bytes=TEXT_MAX_BYTES):
    hdrs = {"User-Agent": DEFAULT_UA, "Accept-Encoding": "gzip, deflate"}
    hdrs.update(headers or {})
    async with session.get(url, headers=hdrs, timeout=ClientTimeout(total=timeout)) as resp:
        if resp.status >= 400:
            raise web.HTTPBadGateway(text=f"원본 서버 응답 HTTP {resp.status}")
        ctype = resp.headers.get("Content-Type", "").lower()
        if ctype.startswith(("video/", "audio/")) and "mpegurl" not in ctype:
            raise DirectStream(ctype)   # 목록이 아니라 방송·영상 그 자체 (확장자 없는 주소) - 끝없이 받지 않게
        buf = bytearray()
        sniffed = False
        async for chunk in resp.content.iter_chunked(64 * 1024):
            buf.extend(chunk)
            if not sniffed and len(buf) >= 1024:
                # Content-Type을 안 알려 주는 끝없는 스트림(셋톱 MPEG-TS 등)을 목록인 줄 알고 끝까지 받지 않게
                sniffed = True
                kind = iptv.sniff_kind(ctype, url, bytes(buf[:4096]))
                if kind in ("ts", "direct"):
                    raise DirectStream("video/mp2t" if kind == "ts" else (ctype or "video/unknown"))
            if len(buf) > max_bytes:
                raise web.HTTPRequestEntityTooLarge(max_size=max_bytes, actual_size=len(buf))
        return bytes(buf)


def _resp_headers(upstream):
    headers = {k: upstream.headers[k] for k in _PASS_RESP_HEADERS if k in upstream.headers}
    if upstream.headers.get("Content-Encoding"):
        # aiohttp가 압축을 풀어서 넘겨주므로 원래 길이는 더 이상 맞지 않는다
        headers.pop("Content-Length", None)
    return headers


async def _pipe_response(request, upstream):
    """원본 응답을 버퍼링 없이 그대로 흘려보낸다 (Range 재생/라이브 스트림)."""
    headers = _resp_headers(upstream)
    if upstream.status == 200 and request.path.endswith("/photo/:/transcode") and "image" in headers.get("Content-Type", ""):
        # Plex 포스터·썸네일: 주소에 그림 경로(바뀌면 시각이 붙음)와 크기가 들어 있어서 일주일 기억해도 된다
        headers["Cache-Control"] = "private, max-age=604800"
    resp = web.StreamResponse(status=upstream.status, headers=headers)
    await resp.prepare(request)
    try:
        async for chunk in upstream.content.iter_chunked(64 * 1024):
            await resp.write(chunk)
    except (ConnectionError, asyncio.CancelledError):
        # 브라우저가 채널을 바꾸거나 탐색(seek)하면 연결을 끊는다 - 정상 상황
        pass
    return resp


# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------
# 관리자가 아닌 사용자에게는 서버 주소/M3U 주소(키가 들어 있기도 함)/API ID 등을 안 보여준다
_USER_VISIBLE = ("id", "type", "name", "enabled", "channels", "hidden_libraries", "stations", "feeds",
                 "chat_url", "chat_prefix", "plugins", "hero")   # (채팅 패널: 관리자가 넣은 공개 채팅 페이지 주소 - 브라우저가 열어야 해서)


async def get_config(request):
    pub = config_store.public_config(config_store.load())
    if not is_admin(request):
        user = request.get("user")
        out = []
        for s in pub["sources"]:
            if not auth.can_source(user, s["id"]):
                continue
            item = {**{k: s[k] for k in _USER_VISIBLE if k in s}, "has_epg": _has_epg(s)}
            allowed = auth.allowed_libraries(user, s["id"])
            if s["type"] == "plex" and allowed is not None:
                item["allowed_libraries"] = sorted(allowed)
            if s["type"] == "telegram" and allowed is not None:
                item["channels"] = [c for c in item.get("channels") or [] if str(c["id"]) in allowed]
            if s["type"] == "radio" and allowed is not None:  # 라디오는 방송국 id
                item["stations"] = [st for st in item.get("stations") or [] if st["id"] in allowed]
            if s["type"] == "iptv":   # 채팅을 그때그때 찾는 소스인지만 (사이트·공지 주소는 관리자만)
                item["chat_auto"] = bool(s.get("chat_host"))
            if s["type"] == "podcast" and allowed is not None:  # 팟캐스트는 프로그램(피드) id
                item["feeds"] = [f for f in item.get("feeds") or [] if f["id"] in allowed]
            if s["type"] in ("news", "rss"):   # 신문·RSS: 피드 주소는 관리자만, 라이브러리 id("f-피드 id")만
                item["feeds"] = [{"id": f["id"], "title": f.get("title") or ""} for f in s.get("feeds") or []
                                 if allowed is None or f"f-{f['id']}" in allowed]
            out.append(item)
        pub["sources"] = out
    return web.json_response(pub)


@admin_only
async def put_config(request):
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("설정 형식이 아닙니다.")
        cfg = config_store.replace_sources(config_store.load(), body.get("sources"))
    except ValueError as e:
        return _json_error(400, str(e))
    try:
        return await _save_config(request, cfg)
    except OSError as e:
        log.exception("설정 저장 실패")
        return _json_error(500, f"설정 파일을 쓰지 못했습니다 ({e.strerror or e}: {getattr(e, 'filename', '') or config_store.CONFIG_FILE}). "
                                "data 폴더의 권한(주인)을 확인해 주세요.")
    except Exception as e:  # 화면에 원인이 보이게 (빈 "HTTP 500" 대신)
        log.exception("설정 저장 실패")
        return _json_error(500, f"설정을 저장하지 못했습니다: {type(e).__name__}: {e}")


async def _save_config(request, cfg):
    old_ids = {s["id"] for s in config_store.load().get("sources", []) if s.get("type") == "telegram"}
    old_plex = {s["id"] for s in config_store.load().get("sources", []) if s.get("type") == "plex"}
    old_pod = {s["id"] for s in config_store.load().get("sources", []) if s.get("type") == "podcast"}
    config_store.save(cfg)
    # 지운 팟캐스트 소스의 들은 위치와 빠진 피드의 캐시는 지운다
    for sid in old_pod - {s["id"] for s in cfg["sources"] if s.get("type") == "podcast"}:
        await asyncio.to_thread(podcast.forget_source, sid)
    request.app[PODCAST].forget_except([f["url"] for s in cfg["sources"] if s.get("type") == "podcast" for f in s.get("feeds") or []])
    # (채널 목록·편성표 기억은 지우지 않는다 - 주소가 열쇠에 들어 있어서 바꾸면 저절로 새로 받는다)
    # 지운 Plex 소스의 동영상 캐시는 지운다
    for sid in old_plex - {s["id"] for s in cfg["sources"] if s.get("type") == "plex"}:
        await asyncio.to_thread(media_cache.STORE.drop_prefix, f"plex:{sid}:")
    # 지운 텔레그램 소스는 로그아웃(텔레그램의 "활성 세션"에서도 빠지게)하고 색인·캐시도 지운다
    new_ids = {s["id"] for s in cfg["sources"] if s.get("type") == "telegram"}
    for sid in old_ids - new_ids:
        tg = request.app[TELEGRAM].pop(sid, None) or telegram_src.TelegramSource({"id": sid})
        asyncio.ensure_future(_forget_telegram(tg))
    return web.json_response(config_store.public_config(cfg))


async def _forget_telegram(tg):
    try:
        await tg.logout()
    except Exception as e:
        log.warning("텔레그램 소스 %s 로그아웃 실패(세션 파일만 지움): %s", tg.sid, e)
        for suffix in ("", "-journal"):
            try:
                os.remove(tg.session_path + suffix)
            except OSError:
                pass
    telegram_src.forget_source(tg.sid)


def _source_or_404(source_id, stype, request=None):
    if request is not None:
        require_source(request, source_id)
    src = config_store.get_source(config_store.load(), source_id)
    if not src or src.get("type") != stype:
        raise web.HTTPNotFound(text="소스를 찾을 수 없습니다.")
    return src


# ---------------------------------------------------------------------------
# IPTV
# ---------------------------------------------------------------------------
async def _fetch_all(request, urls, timeout):
    """주소 여러 개를 동시에 받는다. 반환 [(주소, bytes 또는 예외)] (순서 유지). request 대신 app도 된다"""
    app = getattr(request, "app", request)

    async def one(url):
        try:
            path = config_store.local_path(url)
            if path is not None:   # 이 서버 안의 파일 (M3U·EPG)
                return url, await asyncio.to_thread(_read_local, path)
            return url, await _fetch_bytes(app[HTTP], url, timeout=timeout)
        except Exception as e:  # 네트워크 오류 종류가 많아서 넓게 잡는다
            return url, e
    return await asyncio.gather(*(one(u) for u in urls))


def _read_local(path, max_bytes=TEXT_MAX_BYTES):
    """이 서버 안의 M3U·EPG 파일 읽기 (.m3u·.m3u8·.txt·.xml·.gz만, 너무 크면 거절)"""
    if not path.lower().endswith(config_store.LOCAL_EXTS):
        raise RuntimeError(f"{'·'.join(config_store.LOCAL_EXTS)} 파일만 읽습니다")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"이 서버에 파일이 없습니다: {path}")
    if os.path.getsize(path) > max_bytes:
        raise RuntimeError(f"파일이 너무 큽니다 (최대 {max_bytes // 1024 // 1024}MB)")
    with open(path, "rb") as f:
        return f.read()


def _fetch_error(e):
    if isinstance(e, web.HTTPException):
        return e.text or e.reason
    return f"{type(e).__name__}: {e}"


def _short_url(url):
    """오류 메시지에 쓸 주소 (apikey 같은 쿼리는 빼고)."""
    return url.split("?", 1)[0][-80:]


async def _load_m3u(request, src, timeout=20):
    """소스의 M3U 주소들(과 붙여 넣은 M3U)을 받아 합친 채널 목록과 목록별 결과. 하나도 못 받으면 RuntimeError.
    멀티캐스트(udp:// · rtp://) 채널은 이 서버가 받아 보내는 주소로 바꾼다 (_mark_mcast)"""
    names, urls, direct = {}, [], {}
    for line in config_store.url_list(src.get("m3u")):
        name, url = iptv.split_entry(line)   # "이름 | 주소"도 된다 (방송 주소 하나를 채널로 넣을 때)
        names[url] = name
        if iptv.is_direct_url(url):   # 영상·방송 주소 하나 (.mp4·.ts·.mpd …) - 받아 볼 것 없이 채널 하나
            direct[url] = iptv.direct_channel(url, name, src["name"], src["id"])
        urls.append(url)
    lists, report = [], []
    fetched = dict(await _fetch_all(request, [u for u in urls if u not in direct], timeout))
    for url in urls:
        if url in direct:
            lists.append(_with_via([direct[url]], _via_label(url)))
            report.append({"url": _short_url(url), "ok": True, "count": 1, "error": ""})
            continue
        got = fetched[url]
        if isinstance(got, DirectStream):
            lists.append(_with_via([iptv.direct_channel(url, names.get(url, ""), src["name"], src["id"], ctype=str(got))], _via_label(url)))
            report.append({"url": _short_url(url), "ok": True, "count": 1, "error": ""})
            continue
        if isinstance(got, Exception):
            report.append({"url": _short_url(url), "ok": False, "error": _fetch_error(got)})
            continue
        text = iptv.decode_text(got)
        if iptv.is_hls_stream(text):   # .m3u8 방송 주소 그 자체 (채널 목록이 아님) -> 채널 하나
            chans = [iptv.direct_channel(url, names.get(url, ""), src["name"], src["id"])]
        else:
            chans = iptv.parse_m3u(text, src["name"], src["id"])
        if iptv.is_iptv_org(url):
            iptv.tidy_iptv_org(chans)
        chans = _with_via(chans, _via_label(url))
        note = ""
        if not chans and text.lstrip()[:80].lower().startswith(("<!doctype", "<html")):
            note = "로그인 화면(HTML)이 온 것 같습니다. apikey를 확인하세요"
        lists.append(chans)
        report.append({"url": _short_url(url), "ok": bool(chans), "count": len(chans), "error": note or ("" if chans else "채널 0개")})
    if src.get("m3u_text"):
        chans = _with_via(iptv.parse_m3u(src["m3u_text"], src["name"], src["id"]), "붙여 넣은 M3U")
        lists.append(chans)
        report.append({"url": "붙여 넣은 M3U", "ok": bool(chans), "count": len(chans), "error": "" if chans else "채널 0개"})
    # 내장 라이브 (livetv.py - KBS·MBC·SBS 온에어). 같은 이름의 채널이 M3U에도 있으면 어느 주소를 먼저 쓸지는 출처 순서로 (iptv.apply_priority)
    web_only = []   # (티빙) 편성표만 보여 주는 채널 - 다른 목록과 합치지 않는다 (같은 이름의 재생되는 채널의 예비 주소가 되면 안 되니까)
    for prov in src.get("live") or []:
        label = f"내장 라이브 {livetv.PROVIDERS[prov]}" if prov not in livetv.WEB_ONLY else f"{livetv.PROVIDERS[prov]} 편성표"
        try:
            app = getattr(request, "app", request)
            got = await app[LIVETV].channels(app[HTTP], prov, src=src)
        except Exception as e:  # noqa: BLE001
            report.append({"url": label, "ok": False, "error": _fetch_error(e)})
            continue
        chans = livetv.as_iptv_channels(prov, got, src["id"], src["name"], radio=src.get("live_radio"))
        (web_only if prov in livetv.WEB_ONLY else lists).append(chans)
        report.append({"url": label, "ok": bool(chans), "count": len(chans), "error": "" if chans else "채널 0개"})
    if not lists and not web_only:
        raise RuntimeError(" / ".join(r["error"] for r in report) or "M3U 주소가 없습니다")
    channels = _mark_mcast(iptv.merge_channels(lists), src["id"]) if lists else []
    return iptv.apply_priority(channels, _iptv_priority()) + [c for chans in web_only for c in chans], report


def _iptv_priority():
    """설정 > 소스 > IPTV > [공통]의 출처 순서"""
    return iptv.clean_priority(config_store.load().get("iptv_priority"))


def _via_label(url):
    """편성표 채널 칸에 보일 "어디서 온 주소인지": alive / 파일 이름 / 주소의 호스트"""
    from urllib.parse import urlsplit
    path = config_store.local_path(url)
    if path is not None:
        return os.path.basename(path)
    parts = urlsplit(url)
    if "/alive/" in parts.path or parts.path.startswith("/alive"):
        return "alive"
    host = (parts.hostname or "").removeprefix("www.")
    return host or "M3U"


def _with_via(channels, via):
    for ch in channels:
        ch["via"] = via
    return channels


def _mark_mcast(channels, sid):
    """멀티캐스트 주소(udp:// · rtp://)인 채널·예비 주소 -> /api/iptv/{소스}/mcast/{키} (kind ts).
    받을 주소는 _mcast에 두고 브라우저로는 보내지 않는다 (_public_channels)"""
    base = f"/api/iptv/{quote(sid, safe='')}/mcast/"
    for ch in channels:
        for u in [ch, *ch.get("alts", [])]:
            t = udpcast.parse_target(u.get("url"))
            if t:
                key = udpcast.channel_key(*t)
                u.update(url=base + key, kind="ts", relay=True, _mcast=[*t], via="멀티캐스트")
                u.pop("ua", None)
                u.pop("referer", None)
    return channels


def _public_channels(data):
    """채널 목록 응답에서 멀티캐스트 받을 주소(_mcast) 빼기"""
    chans = data.get("channels") or []
    if not any(c.get("relay") or any(a.get("relay") for a in c.get("alts", [])) for c in chans):
        return data
    strip = lambda d: {k: v for k, v in d.items() if k != "_mcast"}   # noqa: E731
    return {**data, "channels": [{**strip(c), "alts": [strip(a) for a in c.get("alts", [])]} if c.get("alts") else strip(c) for c in chans]}


# 채널 목록에 담는 칸이 바뀌면 올린다 - 업데이트 뒤 서버를 다시 켜도 예전 모양(디스크에 남은 것)을 내놓지 않게
# (2: 주소가 온 곳 via)
CHANNEL_FORMAT = 2


def _m3u_cache_key(src):
    """채널 목록 기억 키 (붙여 넣은 M3U가 바뀌어도, 채널 목록 모양이 바뀌어도 새로)"""
    text = src.get("m3u_text")
    key = (src["id"], src.get("m3u", "")) if not text else (src["id"], src.get("m3u", ""), hashlib.sha1(text.encode()).hexdigest()[:16])
    key += (f"fmt{CHANNEL_FORMAT}",)
    stamp = config_store.local_stamp(src.get("m3u"))
    if stamp:   # 이 서버 안의 파일: 고치면 새로
        key += ("files", stamp)
    key += ("prio", ",".join(_iptv_priority()))   # 출처 순서를 바꾸면 새로
    if src.get("live"):   # 내장 라이브를 켜고 끄면 새로 (웨이브 아이디를 바꿔도)
        key += ("live", ",".join(src["live"]), bool(src.get("live_radio")))
        if "wavve" in src["live"]:
            key += ("wavve", livetv.Directory._acct(src))   # (아이디·비밀번호를 바꾸면 새로)
    return key


# ----- 받아 둔 것 먼저 (stale-while-revalidate) -----
# 채널 목록·편성표처럼 원본을 받는 데 몇 초~십몇 초 걸리는 것은: 기억해 둔 것(서버를 다시 켜도 디스크에 남은 것)을
# 바로 주고, 오래됐으면 뒤에서 새로 받는다. 처음 한 번만 기다린다. 같은 것을 여러 사람이 동시에 새로 받지 않게 하나로.
SWR_TASKS = web.AppKey("swr_tasks", dict)


def _swr_path(kind, key):
    name = hashlib.sha1(repr(key).encode()).hexdigest()[:20]
    return os.path.join(config_store.DATA_DIR, "source_cache", f"{kind}_{name}.json.gz")


def _swr_disk_load(kind, key):
    import gzip
    try:
        with gzip.open(_swr_path(kind, key), "rt", encoding="utf-8") as f:
            d = json.load(f)
        return d["at"], d["data"]
    except (OSError, ValueError, KeyError):
        return None


def _swr_disk_save(kind, key, at, data):
    import gzip
    path = _swr_path(kind, key)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with gzip.open(path + ".tmp", "wt", encoding="utf-8", compresslevel=5) as f:
            json.dump({"at": at, "data": data}, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)
    except OSError as e:
        log.info("받아 둔 목록 저장 실패 (%s): %s", kind, e)


async def _swr(app, cache, kind, key, ttl, load, force=False):
    """load() -> data (실패하면 예외). 반환: data"""
    tasks = app[SWR_TASKS]

    async def refresh():
        data = await load()
        at = time.time()
        cache[key] = (at, data)
        await asyncio.to_thread(_swr_disk_save, kind, key, at, data)
        return data

    def start():
        t = tasks.get((kind, key))
        if t is None or t.done():
            t = tasks[(kind, key)] = asyncio.ensure_future(refresh())
            t.add_done_callback(lambda f: f.cancelled() or f.exception())   # (뒤에서 실패해도 경고만 안 나게)
        return t
    hit = cache.get(key)
    if hit is None and not force:
        hit = await asyncio.to_thread(_swr_disk_load, kind, key)   # 서버를 다시 켰으면 디스크에 남은 것
        if hit:
            cache[key] = hit
    if hit and not force:
        if time.time() - hit[0] >= ttl:
            start()   # 오래됐으면 뒤에서 새로 (지금은 받아 둔 것으로)
        return hit[1]
    return await asyncio.shield(start())


async def _iptv_channels_data(app, src):
    channels, report = await _load_m3u(app, src)
    errors = [f"{r['url']}: {r['error']}" for r in report if not r["ok"]]
    return {"success": True, "channels": channels, "has_epg": _has_epg(src), "lists": report, "errors": errors}


async def iptv_channels(request):
    src = _source_or_404(request.match_info["sid"], "iptv", request)
    try:
        data = await _iptv_channels_cached(request.app, src, force=bool(request.query.get("refresh")))
    except RuntimeError as e:
        return _json_error(502, f"M3U 받기 실패: {e}")
    return web.json_response(_public_channels(data))


async def _iptv_channels_cached(app, src, force=False):
    return await _swr(app, app[CHANNEL_CACHE], "m3u", _m3u_cache_key(src), CHANNEL_CACHE_SEC,
                      lambda: _iptv_channels_data(app, src), force=force)


def _web_epg(src):
    """편성표만 보여 주는 곳(티빙) 중 이 소스에서 켠 것"""
    return [p for p in (src.get("live") or []) if p in livetv.WEB_ONLY]


def _has_epg(src):
    return bool(src.get("epg") or src.get("epg_builtin") or _web_epg(src))


async def iptv_epg(request):
    src = _source_or_404(request.match_info["sid"], "iptv", request)
    if not _has_epg(src):
        return web.json_response({"success": True, "names": {}, "icons": {}, "programmes": {}})
    try:
        data = await _iptv_epg_cached(request.app, src, force=bool(request.query.get("refresh")))
    except RuntimeError as e:
        return _json_error(502, str(e))
    return web.json_response(data)


async def _iptv_epg_cached(app, src, force=False):
    """소스의 편성표: EPG 주소들 + (켰으면) 내장 EPG (epgmaker.py가 만든 xmltv.xml - 새로 만들면 키가 바뀌어 새로 읽음)"""
    urls = config_store.url_list(src.get("epg"))
    builtin = bool(src.get("epg_builtin"))
    key = (src["id"], src.get("epg", "")) if not builtin else (src["id"], src.get("epg", ""), "builtin", epgmaker.xml_mtime())
    stamp = config_store.local_stamp(src.get("epg"))
    if stamp:   # 이 서버 안의 파일: 고치면 새로
        key += ("files", stamp)
    web_provs = _web_epg(src)
    if web_provs:   # (티빙) 채널 목록과 같이 받은 편성
        key += ("web", ",".join(web_provs))
    return await _swr(app, app[EPG_CACHE], "epg", key, EPG_CACHE_SEC, lambda: _iptv_epg_data(app, urls, builtin, web_provs), force=force)


async def _iptv_epg_data(app, urls, builtin=False, web_provs=()):
    now = int(time.time())
    parsed, errors = [], []
    for prov in web_provs:   # (티빙) 편성표만 보여 주는 곳 - 채널 목록을 받을 때 같이 받아 둔 편성
        try:
            await app[LIVETV].channels(app[HTTP], prov)
            progs = app[LIVETV].web_epg.get(prov) or {}
            parsed.append({"names": {}, "icons": {}, "programmes": {
                k: [p for p in v if (p[1] or p[0] + 3600) > now - EPG_PAST_SEC and p[0] < now + EPG_FUTURE_SEC] for k, v in progs.items()}})
        except Exception as e:  # noqa: BLE001
            errors.append(f"{livetv.PROVIDERS[prov]} 편성표: {_fetch_error(e)}")
    for url, got in await _fetch_all(app, urls, 60):
        if isinstance(got, Exception):
            errors.append(f"{_short_url(url)}: {_fetch_error(got)}")
            continue
        try:
            # 큰 XML 파싱은 CPU를 오래 잡으니 이벤트 루프 밖에서
            parsed.append(await asyncio.get_running_loop().run_in_executor(
                None, iptv.parse_xmltv, got, now - EPG_PAST_SEC, now + EPG_FUTURE_SEC))
        except Exception as e:
            errors.append(f"{_short_url(url)}: {type(e).__name__}: {e}")
    if builtin:
        try:
            got = await asyncio.to_thread(_read_bytes, epgmaker.xml_path())
            parsed.append(await asyncio.get_running_loop().run_in_executor(
                None, iptv.parse_xmltv, got, now - EPG_PAST_SEC, now + EPG_FUTURE_SEC))
        except FileNotFoundError:
            errors.append("내장 EPG: 아직 만든 편성표가 없습니다 (설정 > 소스 > IPTV > 내장 EPG)")
        except Exception as e:
            errors.append(f"내장 EPG: {type(e).__name__}: {e}")
    if not parsed:
        raise RuntimeError(f"EPG 받기 실패: {' / '.join(errors)}")
    return {"success": True, **iptv.merge_epg(parsed), "errors": errors}


def _read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


# ---------------------------------------------------------------------------
# 내장 EPG (epgmaker.py) - epg2xml로 IPTV 채널의 편성표를 이 서버가 직접 만든다
# ---------------------------------------------------------------------------
EPG_MAKER = web.AppKey("epg_maker", epgmaker.EpgMaker)
EPG_MAKER_TASK = web.AppKey("epg_maker_task", asyncio.Task)


async def _epg_wanted(app):
    """\"내장 EPG 사용\"을 켠 IPTV 소스들의 채널 [{name, tvg_id}]"""
    out = []
    for src in config_store.load().get("sources", []):
        if src.get("type") != "iptv" or not src.get("enabled", True) or not src.get("epg_builtin"):
            continue
        try:
            data = await _iptv_channels_cached(app, src)
        except RuntimeError as e:
            log.info("[내장 EPG] %s 채널 목록 실패: %s", src.get("name"), e)
            continue
        out += [{"name": c.get("name", ""), "tvg_id": c.get("tvg_id", "")} for c in data.get("channels") or []]
    return out


async def _epg_maker_start(app):
    return app[EPG_MAKER].start(epgmaker.load_settings(), await _epg_wanted(app))


async def _epg_maker_loop(app):
    """1분마다: 켜 있고 만들 때가 됐으면 만든다 (crontab으로 정한 때, 만든 것이 없으면 바로)"""
    await asyncio.sleep(30)
    while True:
        try:
            if app[EPG_MAKER].due(epgmaker.load_settings()):
                await asyncio.shield(await _epg_maker_start(app))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[내장 EPG] %s", e)
        await asyncio.sleep(60)


def _epg_maker_state(app):
    settings = epgmaker.load_settings()
    return {"success": True, "settings": settings, "status": epgmaker.load_status(),
            "next_runs": epgmaker.next_runs(settings["cron"]) if settings["enabled"] else [],
            "running": app[EPG_MAKER].running(), "log": app[EPG_MAKER].log_tail[-15:] if app[EPG_MAKER].running() else [],
            "providers": list(epgmaker.PROVIDERS), "has_xml": bool(epgmaker.xml_mtime())}


@admin_only
async def admin_epg_maker(request):
    return web.json_response(_epg_maker_state(request.app))


@admin_only
async def admin_iptv_priority(request):
    """GET /api/admin/iptv-priority -> {"priority": [출처…], "origins": {키: 이름}}"""
    return web.json_response({"success": True, "priority": _iptv_priority(), "origins": iptv.ORIGINS})


@admin_only
async def admin_iptv_priority_save(request):
    """PUT /api/admin/iptv-priority {"priority": [출처…]} - 같은 채널에 주소가 여럿일 때 먼저 쓸 출처 순서"""
    body = await request.json()
    cfg = config_store.load()
    cfg["iptv_priority"] = iptv.clean_priority((body or {}).get("priority"))
    config_store.save(cfg)
    return web.json_response({"success": True, "priority": cfg["iptv_priority"], "origins": iptv.ORIGINS})


@admin_only
async def admin_epg_maker_save(request):
    try:
        body = await request.json()
        cfg = config_store.load()
        cfg["epg_maker"] = epgmaker.clean_settings(body)
    except ValueError as e:
        return _json_error(400, str(e))
    config_store.save(cfg)
    return web.json_response(_epg_maker_state(request.app))


@admin_only
async def admin_epg_maker_run(request):
    """[지금 만들기] - 뒤에서 만들고 바로 돌아온다 (화면이 상태를 다시 물어 봄)"""
    await _epg_maker_start(request.app)
    return web.json_response(_epg_maker_state(request.app))


async def epg_xmltv(request):
    """GET /api/epg/xmltv.xml - 내장 EPG가 만든 XMLTV 그대로 (다른 프로그램에서 쓸 때, 로그인 필요)"""
    if not epgmaker.xml_mtime():
        raise web.HTTPNotFound(text="아직 만든 편성표가 없습니다.")
    return web.FileResponse(epgmaker.xml_path(), headers={"Content-Type": "application/xml; charset=utf-8"})


# ---------------------------------------------------------------------------
# VLC 등 외부 앱으로 열기 - 로그인 쿠키 대신 재생 토큰(?xt=)이 붙은 주소 (auth.make_ext_token)
# ---------------------------------------------------------------------------
EXT_TTL = 12 * 3600                 # [VLC로 열기] 주소: 12시간
EXT_M3U_DAYS = (1, 7, 30, 90)       # VLC용 M3U: 고른 날 수 (기본 30일)
_EXT_DENY = ("/api/admin", "/api/auth", "/api/ext", "/api/config", "/api/users", "/api/mcp")


def _ext_base(request):
    """외부 앱이 부를 이 서버 주소: 화면이 알려 준 주소(location.origin), 없으면 요청 머리"""
    base = str(request.query.get("base") or "").strip().rstrip("/")
    if re.match(r"^https?://[^\s/?#]+$", base):
        return base
    proto = request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
    host = request.headers.get("X-Forwarded-Host", request.host).split(",")[0].strip()
    return f"{proto}://{host}"


def _ext_token(request, scopes, ttl):
    """로그인 없이 돌리는 서버(require_auth=False)면 토큰 없이"""
    if not request.app[REQUIRE_AUTH]:
        return ""
    user = auth.find_user(request["user"]["username"])
    if not user:
        raise web.HTTPForbidden(text="사용자를 찾을 수 없습니다.")
    return auth.make_ext_token(user, scopes, ttl)


def _with_xt(url, xt):
    return f"{url}{'&' if '?' in url else '?'}xt={xt}" if xt else url


def ext_scopes_for(path):
    """재생 주소 하나 -> 토큰 범위: 그 주소 + 같은 폴더(HLS 조각) + 중계(/api/stream). 너무 넓거나 막힌 곳이면 ValueError"""
    p = urlparse(path).path
    if not p.startswith("/api/") or p.startswith(_EXT_DENY) or ".." in p:
        raise ValueError("외부 앱으로 열 수 없는 주소입니다")
    scopes = [p, "/api/stream"]
    folder = p.rsplit("/", 1)[0] + "/"
    if len([x for x in folder.split("/") if x]) >= 3:    # /api/iptv/tv/live/kbs/ 처럼 충분히 좁을 때만 폴더 전체
        scopes.append(folder)
    return scopes


async def ext_token(request):
    """POST /api/ext/token {path} -> {url: 토큰을 붙인 절대 주소, hours} - [VLC로 열기]"""
    if request.get("ext"):
        raise web.HTTPForbidden(text="로그인이 필요합니다.")
    body = await _json_body(request)
    path = str(body.get("path") or "")
    try:
        scopes = ext_scopes_for(path)
    except ValueError as e:
        return _json_error(400, str(e))
    xt = _ext_token(request, scopes, EXT_TTL)
    return web.json_response({"success": True, "url": _with_xt(_ext_base(request) + path, xt), "hours": EXT_TTL // 3600})


def vlc_m3u(channels, base, xt, sid, epg_url=""):
    """IPTV 채널 -> VLC·TiviMate 등에서 여는 M3U (이 서버 주소는 토큰을 붙인 절대 주소, 원본 주소는 그대로 + #EXTVLCOPT)"""
    def attr(v):
        return str(v or "").replace('"', "'").replace("\n", " ")
    lines = [f'#EXTM3U url-tvg="{attr(epg_url)}"' if epg_url else "#EXTM3U"]
    for c in channels:
        if c.get("web_only") or c.get("drm"):
            continue
        u = str(c.get("url") or "")
        opts = []
        if u.startswith("/"):
            url = _with_xt(base + u, xt)
        elif u.startswith(("http://", "https://")):
            if c.get("relay"):
                url = _with_xt(base + iptv.stream_proxy_url(u, c.get("ua", ""), c.get("referer", "")), xt)
            else:
                url = u
                if c.get("ua"):
                    opts.append(f"#EXTVLCOPT:http-user-agent={c['ua']}")
                if c.get("referer"):
                    opts.append(f"#EXTVLCOPT:http-referrer={c['referer']}")
        else:
            continue
        logo = str(c.get("logo") or "")
        if logo.startswith("/"):
            logo = base + logo
        tags = [f'tvg-id="{attr(c.get("tvg_id"))}"', f'tvg-name="{attr(c.get("name"))}"']
        if logo:
            tags.append(f'tvg-logo="{attr(logo)}"')
        if c.get("chno"):
            tags.append(f'tvg-chno="{attr(c["chno"])}"')
        if c.get("group"):
            tags.append(f'group-title="{attr(c["group"])}"')
        lines += [f"#EXTINF:-1 {' '.join(tags)},{str(c.get('name') or '').replace(chr(10), ' ')}", *opts, url]
    return "\n".join(lines) + "\n"


async def iptv_vlc_m3u(request):
    """GET /api/iptv/{sid}/vlc.m3u?base=&days= - 이 소스의 채널을 VLC·IPTV 앱에서 여는 M3U (받는 파일).
    주소에 붙는 재생 토큰은 이 소스의 재생 주소·중계·내장 EPG만 열고, 비밀번호를 바꾸거나 기간이 지나면 막힌다"""
    if request.get("ext"):   # (재생 토큰으로 새 토큰을 만들 수 없게)
        raise web.HTTPForbidden(text="로그인이 필요합니다.")
    sid = request.match_info["sid"]
    src = _source_or_404(sid, "iptv", request)
    try:
        days = int(request.query.get("days") or 30)
    except ValueError:
        days = 30
    days = days if days in EXT_M3U_DAYS else 30
    try:
        data = await _iptv_channels_cached(request.app, src)
    except RuntimeError as e:
        return _json_error(502, f"M3U 받기 실패: {e}")
    has_epg = bool(epgmaker.xml_mtime())
    scopes = [f"/api/iptv/{sid}/", "/api/stream"] + (["/api/epg/xmltv.xml"] if has_epg else [])
    xt = _ext_token(request, scopes, days * 86400)
    base = _ext_base(request)
    text = vlc_m3u(data.get("channels") or [], base, xt, sid, _with_xt(base + "/api/epg/xmltv.xml", xt) if has_epg else "")
    name = re.sub(r"[^\w.-]+", "_", src.get("name") or sid) or "iptv"
    return web.Response(text=text, content_type="audio/x-mpegurl", charset="utf-8", headers={
        "Content-Disposition": f"attachment; filename=\"ymp-{quote(name)}.m3u\"; filename*=UTF-8''{quote(name)}.m3u",
        "Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# 네트워크 리시버 (dlna.py) - 재생 중인 소리를 집 안의 DLNA/UPnP 리시버로 (이 서버가 MP3로 바꿔 리시버가 받아 감)
# ---------------------------------------------------------------------------
CAST = web.AppKey("cast", dlna.CastManager)


def _cast_settings(cfg=None):
    return dlna.clean_settings((cfg or config_store.load()).get("cast") or {})


def _cast_base_url(request, settings, receiver):
    """리시버가 이 서버를 부를 주소: 설정값, 없으면 리시버 쪽으로 나가는 이 서버의 IP + 듣는 포트"""
    if settings["base_url"]:
        return settings["base_url"]
    sock = request.transport.get_extra_info("sockname") if request.transport else None
    port = sock[1] if sock else int(os.environ.get("MP_PORT", "8899"))
    host = urlparse(receiver.get("location") or receiver.get("avt") or "").hostname or ""
    ip = dlna.lan_ip_towards(host) if host else ""
    if not ip:
        raise RuntimeError("리시버가 이 서버를 부를 주소를 알 수 없습니다 - 설정 > 공통 > 네트워크 리시버에 YMP 주소를 넣어 주세요")
    return f"http://{ip}:{port}"


def _cast_source(request, url):
    """재생기가 트는 주소 -> ffmpeg가 받을 주소와 헤더 (이 서버 주소면 같은 로그인 쿠키로 이 서버에서 직접)"""
    url = str(url or "").strip()
    if url.startswith("/") and not url.startswith("//"):
        sock = request.transport.get_extra_info("sockname") if request.transport else None
        port = sock[1] if sock else int(os.environ.get("MP_PORT", "8899"))
        cookie = request.cookies.get(auth.COOKIE)
        return f"http://127.0.0.1:{port}{url}", ({"Cookie": f"{auth.COOKIE}={cookie}"} if cookie else {})
    p = urlparse(url)
    if p.scheme in ("http", "https") and p.netloc:
        own = request.host and p.netloc == request.host
        if own:   # 이 서버의 바깥 주소(https://ymp.example.com/api/…)로 왔으면 안쪽으로
            return _cast_source(request, url[url.index(p.netloc) + len(p.netloc):] or "/")
        return url, {}
    raise ValueError("이 재생은 리시버로 보낼 수 없는 주소입니다")


async def cast_receivers(request):
    """GET /api/cast/receivers?refresh=1 -> {receivers: [{id, name, model}], session}"""
    mgr = request.app[CAST]
    found = await mgr.discover(_cast_settings(), refresh=request.query.get("refresh") == "1")
    found.sort(key=lambda r: r["name"])
    return web.json_response({"success": True, "receivers": [{"id": r["id"], "name": r["name"], "model": r["model"]} for r in found],
                              "session": mgr.public(mgr.session_of(request["user"]["username"]))})


async def cast_start(request):
    """POST /api/cast/start {receiver, url, start, live, title} - 이 리시버로 보내기 (이전 것은 멈춤)"""
    if not transcode.available():
        return _json_error(501, "서버에 ffmpeg가 없어 리시버로 보낼 수 없습니다.")
    body = await request.json()
    mgr = request.app[CAST]
    settings = _cast_settings()
    rid = str(body.get("receiver") or "")
    rec = mgr.found.get(rid)
    if not rec:
        await mgr.discover(settings)
        rec = mgr.found.get(rid)
    if not rec:
        return _json_error(404, "리시버를 찾지 못했습니다 - [다시 찾기]를 눌러 보세요.")
    try:
        src, headers = _cast_source(request, body.get("url"))
        base = _cast_base_url(request, settings, rec)
        sess = await mgr.start(request["user"]["username"], rec, src, headers, body.get("start") or 0, bool(body.get("live")),
                               str(body.get("title") or "")[:200], base, settings["bitrate"])
    except (ValueError, RuntimeError) as e:
        return _json_error(400, str(e))
    except (ClientError, asyncio.TimeoutError, OSError) as e:
        return _json_error(502, f"리시버에 연결하지 못했습니다: {e or type(e).__name__}")
    log.info("[리시버] %s -> %s (%s)", request["user"]["username"], rec["name"], sess["title"])
    return web.json_response({"success": True, "session": mgr.public(sess)})


async def cast_stop(request):
    """POST /api/cast/stop"""
    await request.app[CAST].stop(request["user"]["username"])
    return web.json_response({"success": True})


async def cast_volume(request):
    """GET/POST /api/cast/volume {volume: 0~100}"""
    mgr = request.app[CAST]
    value = None
    if request.method == "POST":
        value = (await request.json()).get("volume")
    try:
        v = await mgr.volume(request["user"]["username"], value)
    except (RuntimeError, ValueError, TypeError) as e:
        return _json_error(400, str(e))
    except (ClientError, asyncio.TimeoutError, OSError) as e:
        return _json_error(502, f"리시버에 연결하지 못했습니다: {e or type(e).__name__}")
    return web.json_response({"success": True, "volume": v})


async def cast_stream(request):
    """GET/HEAD /cast/{token}.mp3 - 리시버가 받아 가는 소리 (로그인 없이, 토큰으로). ffmpeg가 MP3로 바꿔 흘려보낸다"""
    mgr = request.app[CAST]
    sess = mgr.sessions.get(request.match_info["token"])
    if not sess:
        raise web.HTTPNotFound()
    resp = web.StreamResponse(headers={
        "Content-Type": "audio/mpeg", "Cache-Control": "no-cache", "Accept-Ranges": "none",
        "transferMode.dlna.org": "Streaming", "contentFeatures.dlna.org": dlna.DLNA_FEATURES,
        "icy-name": sess["title"].encode("utf-8", "replace").decode("latin-1", "replace")})
    if request.method == "HEAD":
        await resp.prepare(request)
        return resp
    proc = await asyncio.create_subprocess_exec(*mgr.ffmpeg_args(transcode.ffmpeg_path() or "ffmpeg", sess),
                                                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    sess["procs"].add(proc)
    errs = []

    async def drain():
        async for line in proc.stderr:
            errs.append(line.decode("utf-8", "replace").strip())
            del errs[:-5]
    drainer = asyncio.ensure_future(drain())
    try:
        await resp.prepare(request)
        while True:
            chunk = await proc.stdout.read(16384)
            if not chunk:
                break
            await resp.write(chunk)
    except (ConnectionResetError, ConnectionError, asyncio.CancelledError):
        pass
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
        drainer.cancel()
        sess["procs"].discard(proc)
        if proc.returncode not in (0, -9) and errs:
            sess["error"] = errs[-1][:200]
            log.info("[리시버] ffmpeg: %s", sess["error"])
    return resp


@admin_only
async def admin_cast(request):
    """GET/PUT /api/admin/cast - 네트워크 리시버 설정 (직접 적은 리시버 주소, 리시버가 부를 YMP 주소, 음질)"""
    if request.method == "PUT":
        try:
            cfg = config_store.load()
            cfg["cast"] = dlna.clean_settings(await request.json())
        except ValueError as e:
            return _json_error(400, str(e))
        config_store.save(cfg)
        request.app[CAST].found_at = 0   # 다음에 다시 찾기
    return web.json_response({"success": True, "settings": _cast_settings(), "bitrates": list(dlna.BITRATES),
                              "ffmpeg": transcode.available()})


# ---------------------------------------------------------------------------
# 라이브 TV 녹화 (dvr.py) - ffmpeg가 이 서버의 재생 주소를 받아 HLS로 남긴다 (녹화 중에도 처음부터 보기 = 타임시프트)
# ---------------------------------------------------------------------------
DVR = web.AppKey("dvr", dvr.Dvr)
DVR_TASK = web.AppKey("dvr_task", asyncio.Task)
DVR_BASE = web.AppKey("dvr_base", list)


def _dvr_note_base(request):
    """ffmpeg가 부를 이 서버 주소: 녹화 화면을 쓴 요청이 들어온 주소/포트 (MP_HOST를 LAN 주소 하나로 열어도 맞게)"""
    sock = request.transport.get_extra_info("sockname") if request.transport else None
    if sock:
        host, port = sock[:2]
        if host in ("0.0.0.0", "::", ""):
            host = "127.0.0.1"
        request.app[DVR_BASE][:] = [f"http://{f'[{host}]' if ':' in host else host}:{port}"]


def _dvr_base(app):
    if app[DVR_BASE]:
        return app[DVR_BASE][0]
    host = os.environ.get("MP_HOST", "127.0.0.1")
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{f'[{host}]' if ':' in host else host}:{int(os.environ.get('MP_PORT', '8899'))}"


def _dvr_find_channel(channels, ch_id, name=""):
    for c in channels:
        if str(c.get("id")) == str(ch_id):
            return c
    want = iptv.normalize_name(name)
    return next((c for c in channels if want and iptv.normalize_name(c.get("name")) == want), None)


def _dvr_user(rec_user):
    """녹화를 건 사람의 재생 토큰 (그 사람이 없어졌으면 첫 관리자)"""
    user = auth.find_user(rec_user) if rec_user else None
    if not user:
        admins = [u for u in auth.load_users() if u["role"] == "admin"]
        user = admins[0] if admins else None
    if not user:
        raise RuntimeError("녹화할 사용자(관리자)가 없습니다.")
    return user


def _dvr_resolver(app):
    async def resolve(rec, attempt):
        src = config_store.get_source(config_store.load(), rec["sid"])
        if not src or src.get("type") != "iptv" or not src.get("enabled", True):
            raise RuntimeError("소스가 없거나 꺼져 있습니다.")
        data = await _iptv_channels_cached(app, src)
        ch = _dvr_find_channel(data.get("channels") or [], rec["ch_id"], rec.get("ch_name", ""))
        if not ch:
            raise RuntimeError(f"채널 목록에 '{rec.get('ch_name')}'이(가) 없습니다.")
        if ch.get("drm") or ch.get("web_only"):
            raise RuntimeError("DRM·웹 전용 채널은 녹화할 수 없습니다.")
        urls = [ch, *(ch.get("alts") or [])]
        u = urls[attempt % len(urls)]
        url = str(u.get("url") or "")
        path = url if url.startswith("/") else iptv.stream_proxy_url(url, u.get("ua", ""), u.get("referer", ""))
        kind = u.get("kind") or ("hls" if ".m3u8" in url.split("?")[0].lower() or "/live/" in url else "")
        if app[REQUIRE_AUTH]:
            xt = auth.make_ext_token(_dvr_user(rec.get("user")), [f"/api/iptv/{rec['sid']}/", "/api/stream"],
                                     (dvr.MAX_HOURS + 1) * 3600)
            path = _with_xt(path, xt)
        return _dvr_base(app) + path, kind
    return resolve


def _dvr_programmes(app):
    async def programmes(rule):
        src = config_store.get_source(config_store.load(), rule["sid"])
        if not src or not _has_epg(src):
            return []
        epg = await _iptv_epg_cached(app, src)
        return _epg_for(epg, rule.get("tvg_id", ""), rule.get("ch_name", ""))
    return programmes


def _epg_for(epg, tvg_id, name):
    """화면의 programmesFor와 같은 규칙: tvg-id -> 표시 이름 -> 채널 이름"""
    progs = epg.get("programmes") or {}
    if tvg_id and tvg_id in progs:
        return progs[tvg_id]
    mapped = (epg.get("names") or {}).get(iptv.normalize_name(name))
    if mapped and mapped in progs:
        return progs[mapped]
    return progs.get(name) or []


def _dvr_raise(cls, message):
    """화면(api())이 이유를 그대로 보이게 JSON 오류로"""
    raise cls(text=json.dumps({"success": False, "error": message}, ensure_ascii=False), content_type="application/json")


def _dvr_visible(request, rec):
    return auth.can_source(request.get("user"), rec["sid"])


def _dvr_rec_or_404(request):
    rid = request.match_info["rid"]
    rec = request.app[DVR].get(rid)
    if not rec or not _dvr_visible(request, rec):
        _dvr_raise(web.HTTPNotFound, "녹화를 찾을 수 없습니다.")
    return rec


def _dvr_state(request):
    d = request.app[DVR]
    d.ensure()
    out = {"success": True, "recs": [r for r in d.listing() if _dvr_visible(request, r)],
           "can_record": is_admin(request), "ffmpeg": transcode.available()}
    if is_admin(request):
        out["rules"] = [r for r in d.rules if _dvr_visible(request, r)]
        out["settings"] = dvr.load_settings()
        out["root"] = dvr.rec_root()
        try:
            du = shutil.disk_usage(out["root"] if os.path.isdir(out["root"]) else config_store.DATA_DIR)
            out["disk_free"] = du.free
        except OSError:
            pass
    return out


async def dvr_list(request):
    """GET /api/dvr -> {recs, (관리자) rules, settings}"""
    _dvr_note_base(request)
    return web.json_response(_dvr_state(request))


async def _dvr_channel(request, sid, ch_id):
    src = _source_or_404(sid, "iptv", request)
    try:
        data = await _iptv_channels_cached(request.app, src)
    except RuntimeError as e:
        _dvr_raise(web.HTTPBadGateway, f"M3U 받기 실패: {e}")
    ch = _dvr_find_channel(data.get("channels") or [], ch_id)
    if not ch:
        _dvr_raise(web.HTTPNotFound, "채널을 찾을 수 없습니다.")
    if ch.get("drm") or ch.get("web_only"):
        _dvr_raise(web.HTTPBadRequest, "DRM·웹 전용 채널은 녹화할 수 없습니다.")
    return src, ch


@admin_only
async def dvr_add(request):
    """POST /api/dvr/recs {sid, ch_id, title, start, end, desc} - 예약. now=true면 지금부터 (end가 없으면 지금 프로그램 끝 또는 정한 분)"""
    _dvr_note_base(request)
    if not transcode.available():
        return _json_error(501, "서버에 ffmpeg가 없어 녹화할 수 없습니다.")
    body = await _json_body(request)
    src, ch = await _dvr_channel(request, str(body.get("sid") or ""), str(body.get("ch_id") or ""))
    now = int(time.time())
    try:
        if body.get("now"):
            end = int(body.get("end") or 0)
            if end <= now + 60:
                end = now + dvr.load_settings()["now_min"] * 60
            rec = request.app[DVR].add(src["id"], src["name"], ch, body.get("title") or ch.get("name"), now, end,
                                       username(request), desc=body.get("desc", ""), now=True)
        else:
            rec = request.app[DVR].add(src["id"], src["name"], ch, body.get("title"), int(body.get("start") or 0),
                                       int(body.get("end") or 0), username(request), desc=body.get("desc", ""))
    except (TypeError, ValueError) as e:
        return _json_error(400, str(e) or "시각을 확인해 주세요.")
    if body.get("now"):
        await request.app[DVR].tick()   # 바로 시작
    return web.json_response({"success": True, "rec": request.app[DVR].public(rec)})


@admin_only
async def dvr_stop(request):
    rec = _dvr_rec_or_404(request)
    await request.app[DVR].stop(rec["id"])
    return web.json_response({"success": True, "rec": request.app[DVR].public(rec)})


@admin_only
async def dvr_keep(request):
    rec = _dvr_rec_or_404(request)
    body = await _json_body(request)
    request.app[DVR].set_keep(rec["id"], bool(body.get("keep")))
    return web.json_response({"success": True, "rec": request.app[DVR].public(rec)})


@admin_only
async def dvr_delete(request):
    rec = _dvr_rec_or_404(request)
    await request.app[DVR].remove(rec["id"])
    return web.json_response({"success": True})


async def dvr_playlist(request):
    """GET /api/dvr/recs/{rid}/index.m3u8 - 녹화 중이면 지금까지 받은 데까지를 한 편처럼 (끝 표시를 붙여서)"""
    rec = _dvr_rec_or_404(request)
    path = request.app[DVR].playlist(rec)
    try:
        text = await asyncio.to_thread(lambda: open(path, encoding="utf-8", errors="replace").read())
    except OSError:
        return _json_error(404, "아직 받은 방송이 없습니다 - 몇 초 뒤에 다시 틀어 주세요.")
    if "#EXTINF" not in text:
        return _json_error(404, "아직 받은 방송이 없습니다 - 몇 초 뒤에 다시 틀어 주세요.")
    return web.Response(text=dvr.snapshot_playlist(text), content_type="application/vnd.apple.mpegurl",
                        headers={"Cache-Control": "no-store"})


async def dvr_segment(request):
    rec = _dvr_rec_or_404(request)
    name = request.match_info["seg"]
    if not dvr.SEG_RE.match(name):
        raise web.HTTPNotFound()
    path = os.path.join(request.app[DVR].rec_dir(rec), name)
    if not os.path.isfile(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Content-Type": "video/mp2t", "Cache-Control": "private, max-age=86400"})


async def dvr_download(request):
    """GET /api/dvr/recs/{rid}/download - 조각을 이어 붙인 하나의 .ts (VLC 등에서 그대로 열림)"""
    rec = _dvr_rec_or_404(request)
    folder = request.app[DVR].rec_dir(rec)
    pl = request.app[DVR].playlist(rec)
    try:
        names = [ln.strip() for ln in open(pl, encoding="utf-8") if dvr.SEG_RE.match(ln.strip())]
    except OSError:
        _dvr_raise(web.HTTPNotFound, "녹화 파일이 없습니다.")
    when = time.strftime("%Y%m%d_%H%M", time.localtime(rec["start"]))
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", f"{rec['ch_name']}_{when}_{rec['title']}")[:120] or rec["id"]
    resp = web.StreamResponse(headers={
        "Content-Type": "video/mp2t",
        "Content-Disposition": f"attachment; filename=\"{rec['id']}.ts\"; filename*=UTF-8''{quote(name)}.ts"})
    if rec["status"] != "recording":
        resp.content_length = sum(os.path.getsize(os.path.join(folder, n)) for n in names if os.path.isfile(os.path.join(folder, n)))
    await resp.prepare(request)
    try:
        for n in names:
            try:
                with open(os.path.join(folder, n), "rb") as f:
                    while True:
                        chunk = await asyncio.to_thread(f.read, 1024 * 1024)
                        if not chunk:
                            break
                        await resp.write(chunk)
            except FileNotFoundError:
                continue
    except (ConnectionError, asyncio.CancelledError):
        pass
    return resp


@admin_only
async def dvr_rule_add(request):
    """POST /api/dvr/rules {sid, ch_id, keyword} - 매회 녹화 (편성표에 그 제목이 보일 때마다 예약)"""
    _dvr_note_base(request)
    body = await _json_body(request)
    src, ch = await _dvr_channel(request, str(body.get("sid") or ""), str(body.get("ch_id") or ""))
    try:
        rule = request.app[DVR].add_rule(src["id"], src["name"], ch, body.get("keyword"), username(request))
    except ValueError as e:
        return _json_error(400, str(e))
    added = await request.app[DVR].scan_rules()
    return web.json_response({"success": True, "rule": rule, "added": added})


@admin_only
async def dvr_rule_delete(request):
    if not request.app[DVR].remove_rule(request.match_info["rid"]):
        return _json_error(404, "규칙을 찾을 수 없습니다.")
    return web.json_response({"success": True})


@admin_only
async def dvr_settings_save(request):
    """PUT /api/dvr/settings {dir, max_gb, pad_before, pad_after, audio, now_min}"""
    body = await _json_body(request)
    try:
        settings = dvr.clean_settings(body)
        if settings["dir"]:
            os.makedirs(settings["dir"], exist_ok=True)
            if not os.access(settings["dir"], os.W_OK):
                raise ValueError(f"{settings['dir']}에 쓸 수 없습니다 (권한 확인).")
    except OSError as e:
        return _json_error(400, f"녹화 폴더를 만들 수 없습니다: {e}")
    except ValueError as e:
        return _json_error(400, str(e))
    if settings["dir"] != dvr.load_settings()["dir"] and any(r["status"] == "recording" for r in request.app[DVR].recs):
        return _json_error(409, "녹화 중에는 녹화 폴더를 바꿀 수 없습니다.")
    cfg = config_store.load()
    cfg["dvr"] = settings
    config_store.save(cfg)
    return web.json_response(_dvr_state(request))


# ---------------------------------------------------------------------------
# 멀티캐스트 채널 (udpcast.py) - IPTV 소스의 M3U에 있는 udp:// · rtp:// 채널은 이 서버가 그룹에 들어가 받아서 보낸다
# ---------------------------------------------------------------------------
async def iptv_mcast(request):
    """GET /api/iptv/{sid}/mcast/{key} -> 그 채널의 멀티캐스트를 MPEG-TS로 (끝나지 않는 응답).
    소스의 채널 목록에 있는 주소만 연다 (주소를 요청에서 받지 않음)"""
    src = _source_or_404(request.match_info["sid"], "iptv", request)
    key = request.match_info["key"]
    try:
        data = await _iptv_channels_cached(request.app, src)
    except RuntimeError as e:
        return _json_error(502, f"M3U 받기 실패: {e}")
    ch = None
    for c in data.get("channels") or []:
        for u in [c, *c.get("alts", [])]:
            if u.get("_mcast") and u["url"].endswith("/" + key):
                ch = udpcast.channel(*u["_mcast"], name=c.get("name", ""))
                break
        if ch:
            break
    if ch is None:
        raise web.HTTPNotFound(text="채널을 찾을 수 없습니다.")
    hub = request.app[UDP]
    relay = hub.get(src, ch)
    try:
        q = await relay.join()
    except Exception as e:  # noqa: BLE001 - 소켓·ffmpeg 오류를 화면에 그대로
        hub._forget(relay)
        log.warning("[멀티캐스트] %s %s: %s", src["name"], ch["name"], e)
        return _json_error(502, str(e))
    try:
        wait = udpcast.FIRST_DATA_SEC if (src.get("transcode") or "off") == "off" else udpcast.FIRST_DATA_SEC_FFMPEG
        first = await udpcast.first_chunk(q, wait)
        if first is None:
            why = relay.error or (f"{wait}초 동안 방송이 오지 않았습니다 - 이 서버가 IPTV 망(멀티캐스트)에 연결되어 있는지, "
                                  "'받을 네트워크 카드 IP'가 맞는지 확인해 주세요.")
            log.warning("[멀티캐스트] %s %s (%s:%s): %s", src["name"], ch["name"], ch["ip"], ch["port"], why)
            return _json_error(504, why)
        resp = web.StreamResponse(headers={"Content-Type": "video/mp2t", "Cache-Control": "no-cache, no-store",
                                           "X-Accel-Buffering": "no"})
        await resp.prepare(request)
        data, ended = udpcast.drain(q, first)
        try:
            while True:
                await resp.write(data)
                if ended:
                    break
                nxt = await q.get()
                if nxt is None:
                    break
                data, ended = udpcast.drain(q, nxt)
        except (ConnectionError, asyncio.CancelledError):
            pass
        return resp
    finally:
        relay.leave(q)


def _mcast_note(request, src, channels):
    """상태 점검: 멀티캐스트 채널이 있으면 받을 준비가 됐는지 (문제면 (False, 이유))"""
    n = sum(1 for c in channels if c.get("relay"))
    if not n:
        return True, ""
    if not udpcast.iface_ok(src.get("iface")):
        return False, f"이 서버에 {src['iface']} 주소가 없습니다 ('받을 네트워크 카드 IP' 확인)"
    missing = udpcast.ffmpeg_missing_note(src)
    if missing:
        return False, missing
    mode = {"off": "그대로", "audio": "소리만 AAC로", "video": "H.264로 변환"}.get(src.get("transcode") or "off", "")
    note = f" · 멀티캐스트 {n}개({mode})"
    now = [r for r in request.app[UDP].active() if r["viewers"] and r["source"] == src["id"]]
    if now:
        note += f" · 지금 받는 중 {len(now)}개"
    return True, note


# ---------------------------------------------------------------------------
# 인터넷 라디오 (지금 나오는 곡 + 앨범 표지). 소리는 브라우저가 스트림을 바로(막히면 /api/stream 중계로) 받는다
# ---------------------------------------------------------------------------
RADIO_NOW = web.AppKey("radio_now", dict)   # 스트림 주소 -> (시각, 곡 dict)
RADIO_ART = web.AppKey("radio_art", dict)   # "가수|제목" -> (시각, 표지 주소)
RADIO_NOW_SEC = 15
RADIO_ART_SEC, RADIO_ART_MISS_SEC = 3600, 600


async def _radio_icy(session, url):
    """스트림의 첫 곡 정보 블록만 읽는다."""
    headers = {"User-Agent": DEFAULT_UA, "Icy-MetaData": "1"}
    async with session.get(url, headers=headers, timeout=ClientTimeout(total=6, sock_read=5)) as resp:
        if resp.status >= 400:
            return ""
        metaint = int(resp.headers.get("icy-metaint") or 0)
        if not 0 < metaint <= radio.ICY_MAX_METAINT:
            return ""
        await resp.content.readexactly(metaint)
        size = (await resp.content.readexactly(1))[0] * 16
        return radio.parse_icy_block(await resp.content.readexactly(size)) if size else ""


async def _radio_art(app, artist, title):
    key = f"{artist}|{title}".lower()
    hit = app[RADIO_ART].get(key)
    if hit and time.time() - hit[0] < (RADIO_ART_SEC if hit[1] else RADIO_ART_MISS_SEC):
        return hit[1]
    art = ""
    try:
        params = {"term": f"{artist} {title}".strip(), "entity": "song", "limit": "8", "media": "music"}
        async with app[HTTP].get("https://itunes.apple.com/search", params=params,
                                 timeout=ClientTimeout(total=5)) as resp:
            if resp.status < 400:
                art = radio.pick_artwork(artist, title, (await resp.json(content_type=None)).get("results"))
    except Exception as e:
        log.info("라디오 앨범 표지 찾기 실패 (%s - %s): %s", artist, title, e)
        return ""
    if len(app[RADIO_ART]) > 2000:
        app[RADIO_ART].clear()
    app[RADIO_ART][key] = (time.time(), art)
    return art


async def _radio_now(app, station):
    cache = app[RADIO_NOW]
    hit = cache.get(station["url"])
    if hit and time.time() - hit[0] < RADIO_NOW_SEC:
        return hit[1]
    try:
        text = await _radio_icy(app[HTTP], station["url"])
    except Exception as e:  # 방송국마다 사정이 달라서 넓게 (ICY 200 같은 옛 응답, 끊김)
        log.debug("라디오 곡 정보 %s 실패: %s", station["name"], e)
        text = hit[1]["text"] if hit else ""
    now = radio.split_title(text)
    now["art"] = ""
    if not radio.looks_like_station_text(now, station) and now["title"]:
        now["art"] = await _radio_art(app, now["artist"], now["title"])
    if not hit or hit[1]["text"] != now["text"]:
        now["since"] = time.time()
    else:
        now["since"] = hit[1].get("since", time.time())
    cache[station["url"]] = (time.time(), now)
    return now


RADIO_NOW_WAIT = 1.5   # 곡 정보 응답을 기다리는 최대 시간 (못 받은 방송국은 뒤에서 마저)
RADIO_JOBS = web.AppKey("radio_jobs", dict)   # 스트림 주소 -> 곡 정보를 받고 있는 작업
RADIO_NOW_MAX = 60   # 한 번에 곡 정보를 알아보는 방송국 수 (방송국이 많으면 화면에 보이는 것만 ?ids=로)


async def radio_now(request):
    """GET /api/radio/{sid}/now[?ids=a,b] -> 방송국마다 지금 나오는 곡 (15초 캐시).
    방송국이 수백 개일 수 있어서 ids(화면에 보이는 것·재생 중인 것)만, 없으면 앞에서 RADIO_NOW_MAX개만."""
    src = _source_or_404(request.match_info["sid"], "radio", request)
    stations = src.get("stations") or []
    allowed = auth.allowed_libraries(request.get("user"), src["id"])
    if allowed is not None:
        stations = [st for st in stations if st["id"] in allowed]
    ids = [x for x in request.query.get("ids", "").split(",") if x]
    if ids:
        want = set(ids)
        stations = [st for st in stations if st["id"] in want]
    stations = stations[:RADIO_NOW_MAX]
    # 느린 방송국 하나 때문에 전체가 기다리지 않게: RADIO_NOW_WAIT까지 온 것만 주고, 나머지는 뒤에서 마저 받아
    # 다음 확인(화면은 몇 초마다 다시 묻는다) 때 준다. 그동안은 지난번 곡(없으면 빈 칸)
    jobs = request.app[RADIO_JOBS]
    tasks = {}
    for st in stations:
        t = jobs.get(st["url"])
        if t is None or t.done():
            t = jobs[st["url"]] = asyncio.ensure_future(_radio_now(request.app, st))
            t.add_done_callback(lambda f: f.cancelled() or f.exception())
        tasks[st["id"]] = (st, t)
    if tasks:
        await asyncio.wait([t for _st, t in tasks.values()], timeout=RADIO_NOW_WAIT)
    now = {}
    for sid, (st, t) in tasks.items():
        if t.done() and not t.cancelled() and t.exception() is None:
            now[sid] = t.result()
        else:
            hit = request.app[RADIO_NOW].get(st["url"])
            now[sid] = hit[1] if hit else {"text": "", "artist": "", "title": "", "art": "", "pending": True}
    return web.json_response({"success": True, "now": now})


async def stream_proxy(request):
    target = request.query.get("url", "")
    if not target.startswith(("http://", "https://")):
        return _json_error(400, "http(s) 주소만 중계합니다.")
    return await _proxy(request, target, request.query.get("ua", ""), request.query.get("ref", ""), request.query.get("ck", ""))


async def stream_probe(request):
    """GET /api/stream/probe?url=…(&ua&ref&ck): 스트림 앞부분을 조금 받아 재생 방식(hls·dash·ts·direct)을 알려 준다.
    확장자 없는 라이브 주소를 재생기가 어느 엔진으로 열지 고를 때 (media_tool처럼 여러 엔진을 차례로 시도하기 전에)"""
    target = request.query.get("url", "")
    if not target.startswith(("http://", "https://")):
        return _json_error(400, "http(s) 주소만 확인합니다.")
    headers = {"User-Agent": request.query.get("ua", "") or DEFAULT_UA}
    if request.query.get("ref"):
        headers["Referer"] = request.query["ref"]
    if request.query.get("ck"):
        headers["Cookie"] = request.query["ck"]
    try:
        up = await _stream_get(request, target, headers, ClientTimeout(total=12, sock_connect=8))
    except netguard.Blocked as e:
        return _json_error(403, str(e))
    except Exception as e:  # noqa: BLE001 - 연결 실패 종류가 많다
        return web.json_response({"kind": "", "status": 0, "error": f"{type(e).__name__}: {e}"[:300]})
    try:
        async with up:
            head = b""
            if up.status < 400:
                async def grab():
                    buf = b""
                    async for chunk in up.content.iter_chunked(4096):
                        buf += chunk
                        if len(buf) >= 4096:
                            break
                    return buf
                try:
                    head = await asyncio.wait_for(grab(), timeout=8)
                except asyncio.TimeoutError:
                    head = b""
            ctype = up.headers.get("Content-Type", "")
            kind = iptv.sniff_kind(ctype, str(up.url), head) if up.status < 400 else ""
            return web.json_response({"kind": kind, "status": up.status, "type": ctype.split(";")[0].strip()})
    except Exception as e:  # noqa: BLE001 - 연결 실패 종류가 많다
        return web.json_response({"kind": "", "status": 0, "error": f"{type(e).__name__}: {e}"[:300]})


def _stream_guarded(request):
    """이 요청의 중계는 안쪽 주소를 막아야 하나: 관리자가 아니거나 외부 앱 재생 토큰(?xt=)으로 온 것"""
    return bool(request.get("ext")) or not is_admin(request)


_REDIRECTS = (301, 302, 303, 307, 308)


async def _stream_get(request, target, headers, timeout, max_redirects=10):
    """중계할 주소 받기. 막아야 하는 요청이면 리다이렉트를 한 단계씩 따라가며 주소마다 검사하고(netguard.check_url),
    호스트 이름은 안쪽 주소를 거르는 DNS로 연결한다 (HTTP_GUARDED). 관리자는 예전처럼 그대로"""
    if not _stream_guarded(request):
        return await request.app[HTTP].get(target, headers=headers, allow_redirects=True, timeout=timeout)
    policy, session = request.app[STREAM_POLICY], request.app[HTTP_GUARDED]
    url = target
    for _ in range(max_redirects + 1):
        try:
            policy.check_url(url)
            resp = await session.get(url, headers=headers, allow_redirects=False, timeout=timeout)
        except (netguard.Blocked, ClientError):
            if request.app[STREAM_WARMED]:
                raise
            await _warm_channel_lists(request.app)   # 채널 목록을 올린 뒤 한 번 더
            policy.check_url(url)
            resp = await session.get(url, headers=headers, allow_redirects=False, timeout=timeout)
        loc = resp.headers.get("Location")
        if resp.status not in _REDIRECTS or not loc:
            return resp
        resp.release()
        url = str(resp.url.join(URL(loc)))
    raise ClientError("리다이렉트가 너무 많습니다.")


def _stream_allowed_hosts(app):
    """집 안 주소여도 일반 사용자 중계를 허락하는 (호스트, 포트): 관리자가 넣은 소스의 http(s) 주소, IPTV 채널 목록의 주소,
    MP_STREAM_ALLOW. 설정 파일·채널 목록이 바뀔 때만 다시 센다"""
    cfg_path = config_store.CONFIG_FILE
    try:
        stamp = os.stat(cfg_path).st_mtime_ns
    except OSError:
        stamp = 0
    cache = app[CHANNEL_CACHE]
    key = (cfg_path, stamp, os.environ.get("MP_STREAM_ALLOW", ""), tuple(id(v) for v in cache.values()))
    memo = _STREAM_ALLOW_MEMO.get(id(app))
    if memo and memo[0] == key:
        return memo[1]
    hosts = set(netguard.env_allowed())

    def walk(v):
        if isinstance(v, str):
            for m in _URL_IN_TEXT.finditer(v):   # (붙여 넣은 M3U 글 안의 주소도)
                hp = netguard.host_port(m.group(0))
                if hp:
                    hosts.add(hp)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(config_store.load().get("sources") or [])
    for _at, data in list(cache.values()):
        for ch in (data or {}).get("channels") or []:
            for u in [ch, *(ch.get("alts") or [])]:
                hp = netguard.host_port(u.get("url") or "")
                if hp:
                    hosts.add(hp)
    _STREAM_ALLOW_MEMO.clear()   # (앱은 하나 - 테스트에서 여러 번 만들어도 마지막 것만)
    _STREAM_ALLOW_MEMO[id(app)] = (key, hosts)
    return hosts


_STREAM_ALLOW_MEMO = {}   # id(app) -> (바뀜 표시, 허락하는 호스트)
_URL_IN_TEXT = re.compile(r"https?://[^\s\"'<>]+")
STREAM_WARMED = web.AppKey("stream_warmed", list)


async def _warm_channel_lists(app):
    """서버를 켠 뒤 처음 막힌 중계 한 번: IPTV 채널 목록을 기억에 올려(대개 디스크에 받아 둔 것) 그 안의 집 안 주소도 허락되게.
    (채널 목록을 아직 아무도 안 연 채로 VLC·녹화가 집 안 채널을 부르는 경우)"""
    if app[STREAM_WARMED]:
        return
    app[STREAM_WARMED].append(True)
    for src in config_store.load().get("sources") or []:
        if src.get("type") == "iptv" and src.get("enabled", True):
            try:
                await asyncio.wait_for(_iptv_channels_cached(app, src), timeout=20)
            except Exception as e:  # noqa: BLE001 - 못 받으면 그 목록만 빠짐
                log.info("중계 허락 목록: %s 채널 목록을 못 받음 (%s)", src.get("name"), e)


async def _proxy(request, target, ua="", referer="", cookie=""):
    """target을 받아 그대로 넘긴다 (Range 그대로 - 탐색 가능, m3u8/mpd는 안 주소를 바꿔서)"""
    headers = {"User-Agent": ua or DEFAULT_UA}
    if referer:
        headers["Referer"] = referer
    if cookie:
        headers["Cookie"] = cookie
    if "Range" in request.headers:
        headers["Range"] = request.headers["Range"]

    try:
        upstream = await _stream_get(request, target, headers, ClientTimeout(total=None, sock_connect=10, sock_read=30))
    except netguard.Blocked as e:
        return _json_error(403, str(e))
    except Exception as e:
        return _json_error(502, f"스트림 연결 실패: {type(e).__name__}: {e}")

    try:
        head = await upstream.content.read(7) if upstream.status < 400 else b""
        if upstream.status < 400 and iptv.looks_like_m3u8(upstream.headers.get("Content-Type"), str(upstream.url), head):
            rest = await upstream.content.read(8 * 1024 * 1024)
            text = iptv.decode_text(head + rest)
            body = iptv.rewrite_m3u8(text, str(upstream.url), lambda u: iptv.stream_proxy_url(u, ua, referer, cookie))
            return web.Response(text=body, content_type="application/vnd.apple.mpegurl",
                                headers={"Cache-Control": "no-cache"})
        if upstream.status < 400 and iptv.looks_like_mpd(upstream.headers.get("Content-Type"), str(upstream.url), head):
            rest = await upstream.content.read(8 * 1024 * 1024)
            text = iptv.decode_text(head + rest)
            if "<MPD" in text:
                return web.Response(text=iptv.rewrite_mpd(text, str(upstream.url)), content_type="application/dash+xml",
                                    headers={"Cache-Control": "no-cache"})
            head = head + rest  # MPD가 아니었다 - 읽은 만큼 그대로 넘긴다

        resp = web.StreamResponse(status=upstream.status, headers=_resp_headers(upstream))
        await resp.prepare(request)
        try:
            if head:
                await resp.write(head)
            async for chunk in upstream.content.iter_chunked(64 * 1024):
                await resp.write(chunk)
        except (ConnectionError, asyncio.CancelledError):
            pass
        return resp
    finally:
        upstream.release()


# ---------------------------------------------------------------------------
# 팟캐스트 (podcast.py) - RSS 피드, 들은 위치, 오디오 중계
# ---------------------------------------------------------------------------
PODCAST = web.AppKey("podcast", podcast.FeedCache)
PODCAST_LOCKS = web.AppKey("podcast_locks", dict)   # 피드 주소 -> asyncio.Lock (같은 피드를 겹쳐 받지 않게)
PODCAST_HOME_DAYS = 45   # 홈 "새 에피소드" 줄에 넣을 기간


def _podcast_feeds(request, src):
    """이 사용자가 볼 수 있는 피드 (사용자별 범위는 피드 id)"""
    feeds = src.get("feeds") or []
    allowed = auth.allowed_libraries(request.get("user"), src["id"])
    return feeds if allowed is None else [f for f in feeds if f["id"] in allowed]


def _podcast_feed_or_404(request, src, fid):
    for f in _podcast_feeds(request, src):
        if f["id"] == fid:
            return f
    raise web.HTTPNotFound(text="프로그램을 찾을 수 없습니다.")


PODCAST_UA = f"YMPlayer/{__version__} (podcast; +https://github.com/yume-script/ym_player)"
_PODCAST_TRY_AGAIN = (401, 403, 404, 406, 410, 429)   # 브라우저처럼 물으면 거절하는 곳이 있어서 팟캐스트 앱처럼 한 번 더


async def _podcast_get(session, url):
    """피드 bytes. 브라우저 UA로 물어 거절(403·404 등)되면 팟캐스트 앱 UA로, http 주소면 https로도 한 번 더.
    끝내 안 되면 podcast.FeedHTTPError (상태 코드별로 알아보기 쉬운 말)"""
    tries = [(url, {"User-Agent": DEFAULT_UA, "Accept": "application/rss+xml, application/xml;q=0.9, text/xml;q=0.9, */*;q=0.5"}),
             (url, {"User-Agent": PODCAST_UA, "Accept": "*/*"})]
    if url.startswith("http://"):
        tries.append(("https://" + url[7:], {"User-Agent": PODCAST_UA, "Accept": "*/*"}))
    first = None
    for i, (target, headers) in enumerate(tries):
        try:
            async with session.get(target, headers={**headers, "Accept-Encoding": "gzip, deflate"},
                                   timeout=ClientTimeout(total=25)) as resp:
                if resp.status >= 400:
                    first = first or resp.status
                    if resp.status in _PODCAST_TRY_AGAIN and i + 1 < len(tries):
                        continue
                    raise podcast.FeedHTTPError(first)
                buf = bytearray()
                async for chunk in resp.content.iter_chunked(64 * 1024):
                    buf.extend(chunk)
                    if len(buf) > podcast.FEED_MAX_BYTES:
                        raise web.HTTPRequestEntityTooLarge(max_size=podcast.FEED_MAX_BYTES, actual_size=len(buf))
                if i:
                    log.info("팟캐스트 피드 %s: HTTP %s라서 다른 방법(%d번째)으로 받음", _short_url(url), first, i + 1)
                return bytes(buf)
        except (ClientError, asyncio.TimeoutError):
            if i + 1 < len(tries) and first:   # https로 바꿔 본 것이 안 닿으면 처음 오류로
                continue
            if first:
                raise podcast.FeedHTTPError(first) from None
            raise
    raise podcast.FeedHTTPError(first or 0)


async def _podcast_fetch(app, url):
    """피드를 받아 캐시에 넣는다 (실패하면 예전 것을 그대로 두고 오류만 기록)"""
    cache = app[PODCAST]
    lock = app[PODCAST_LOCKS].setdefault(url, asyncio.Lock())
    if lock.locked():   # 누가 받는 중이면 그것을 기다린다
        async with lock:
            return cache.get(url)
    async with lock:
        try:
            data = await _podcast_get(app[HTTP], url)
            cache.put(url, await asyncio.to_thread(podcast.parse_feed, data))
        except Exception as e:  # 네트워크·형식 오류 종류가 많아서 넓게
            msg = str(e) if isinstance(e, (ValueError, podcast.FeedHTTPError)) else _fetch_error(e)
            if isinstance(e, web.HTTPRequestEntityTooLarge):
                msg = "피드가 너무 큽니다 (15MB 넘음)"
            log.info("팟캐스트 피드 %s 받기 실패: %s", _short_url(url), msg)
            cache.fail(url, msg)
    return cache.get(url)


async def _podcast_feed(app, url, force=False):
    """캐시에 있으면 바로 (오래됐으면 뒤에서 다시 받음), 없으면 받아서. {"at", "feed", "error"}"""
    cache = app[PODCAST]
    hit = cache.get(url)
    if force or not hit:
        return await _podcast_fetch(app, url) or {"feed": None, "error": "피드를 받지 못했습니다"}
    if not cache.fresh(url) and not app[PODCAST_LOCKS].get(url, asyncio.Lock()).locked():
        asyncio.ensure_future(_podcast_fetch(app, url))
    return hit


async def _podcast_all(request, src):
    feeds = _podcast_feeds(request, src)
    got = await asyncio.gather(*(_podcast_feed(request.app, f["url"]) for f in feeds))
    return list(zip(feeds, got))


async def podcast_shows(request):
    """GET /api/podcast/{sid}/shows -> 프로그램 목록 (안 들은 에피소드 수와 함께)"""
    src = _source_or_404(request.match_info["sid"], "podcast", request)
    pairs = await _podcast_all(request, src)
    prog = await asyncio.to_thread(podcast.progress_of, username(request), src["id"])
    return web.json_response({"success": True, "shows": [podcast.public_show(f, e["feed"], prog, e["error"]) for f, e in pairs]})


async def podcast_show(request):
    """GET /api/podcast/{sid}/show/{fid}[?refresh=1] -> 프로그램 정보 + 에피소드 (최신부터)"""
    src = _source_or_404(request.match_info["sid"], "podcast", request)
    f = _podcast_feed_or_404(request, src, request.match_info["fid"])
    e = await _podcast_feed(request.app, f["url"], force=request.query.get("refresh") == "1")
    prog = await asyncio.to_thread(podcast.progress_of, username(request), src["id"], [f["id"]])
    feed = e["feed"] or {}
    return web.json_response({"success": True, "show": podcast.public_show(f, e["feed"], prog, e["error"]),
                              "episodes": [podcast.public_episode(f["id"], ep, prog) for ep in feed.get("episodes") or []]})


def _podcast_find(feed, eid):
    eps = (feed or {}).get("episodes") or []
    for i, ep in enumerate(eps):
        if ep["id"] == eid:
            return i, ep, eps
    raise web.HTTPNotFound(text="에피소드를 찾을 수 없습니다 (피드에서 내려갔을 수 있습니다).")


async def podcast_episode(request):
    """GET /api/podcast/{sid}/episode/{fid}/{eid} -> 에피소드 하나 + 앞뒤 에피소드 (newer: 다음에 나온 것, older: 그 전 것)"""
    src = _source_or_404(request.match_info["sid"], "podcast", request)
    f = _podcast_feed_or_404(request, src, request.match_info["fid"])
    e = await _podcast_feed(request.app, f["url"])
    i, ep, eps = _podcast_find(e["feed"], request.match_info["eid"])
    prog = await asyncio.to_thread(podcast.progress_of, username(request), src["id"], [f["id"]])
    show = podcast.public_show(f, e["feed"], prog, e["error"])
    side = lambda x: {"id": x["id"], "title": x["title"]} if x else None
    return web.json_response({"success": True, "show": show, "episode": podcast.public_episode(f["id"], ep, prog, show),
                              "newer": side(eps[i - 1] if i > 0 else None), "older": side(eps[i + 1] if i + 1 < len(eps) else None)})


async def podcast_home(request):
    """GET /api/podcast/{sid}/home -> 이어 듣기 + 새 에피소드 (프로그램을 합쳐 최신순) + 프로그램 목록"""
    src = _source_or_404(request.match_info["sid"], "podcast", request)
    pairs = await _podcast_all(request, src)
    prog = await asyncio.to_thread(podcast.progress_of, username(request), src["id"])
    by_feed = {f["id"]: (f, e["feed"]) for f, e in pairs if e["feed"]}
    cont = []
    for (fid, eid), p in sorted(prog.items(), key=lambda kv: kv[1]["updated"], reverse=True):
        if p["watched"] or p["position"] < 10 or fid not in by_feed:
            continue
        f, feed = by_feed[fid]
        ep = next((x for x in feed["episodes"] if x["id"] == eid), None)
        if ep:
            cont.append(podcast.public_episode(fid, ep, prog, feed))
        if len(cont) >= 20:
            break
    since = time.time() - PODCAST_HOME_DAYS * 86400
    recent = [podcast.public_episode(f["id"], ep, prog, feed) for f, feed in by_feed.values()
              for ep in feed["episodes"][:10] if ep["date"] >= since]
    recent.sort(key=lambda x: x["date"], reverse=True)
    return web.json_response({"success": True, "continue": cont, "recent": recent[:30],
                              "shows": [podcast.public_show(f, e["feed"], prog, e["error"]) for f, e in pairs]})


async def podcast_progress(request):
    """POST /api/podcast/{sid}/progress {feed, ep, position, duration, watched?}"""
    src = _source_or_404(request.match_info["sid"], "podcast", request)
    try:
        body = await request.json()
        f = _podcast_feed_or_404(request, src, str(body.get("feed") or ""))
        ep = str(body.get("ep") or "")
        if not re.fullmatch(r"[0-9a-f]{12}", ep):
            raise ValueError("에피소드 id가 아닙니다.")
        watched = body.get("watched")
        await asyncio.to_thread(podcast.save_progress, username(request), src["id"], f["id"], ep,
                                float(body.get("position") or 0), float(body.get("duration") or 0),
                                None if watched is None else bool(watched))
    except (ValueError, TypeError, AttributeError) as e:
        return _json_error(400, str(e) or "형식이 맞지 않습니다.")
    return web.json_response({"success": True})


async def podcast_watched(request):
    """POST /api/podcast/{sid}/watched {feed, eps: [...] (없으면 그 프로그램 전부), watched}"""
    src = _source_or_404(request.match_info["sid"], "podcast", request)
    try:
        body = await request.json()
        f = _podcast_feed_or_404(request, src, str(body.get("feed") or ""))
    except (ValueError, AttributeError):
        return _json_error(400, "형식이 맞지 않습니다.")
    eps = body.get("eps")
    if not isinstance(eps, list):
        e = await _podcast_feed(request.app, f["url"])
        eps = [x["id"] for x in (e["feed"] or {}).get("episodes") or []]
    eps = [str(x) for x in eps if re.fullmatch(r"[0-9a-f]{12}", str(x))][:podcast.MAX_EPISODES]
    await asyncio.to_thread(podcast.set_watched_many, username(request), src["id"], f["id"], eps, bool(body.get("watched")))
    return web.json_response({"success": True, "count": len(eps)})


async def podcast_audio(request):
    """GET /api/podcast/{sid}/audio/{fid}/{eid} -> 에피소드 오디오(영상) 중계 (Range 그대로, 피드에 적힌 주소만)"""
    src = _source_or_404(request.match_info["sid"], "podcast", request)
    f = _podcast_feed_or_404(request, src, request.match_info["fid"])
    e = await _podcast_feed(request.app, f["url"])
    _i, ep, _eps = _podcast_find(e["feed"], request.match_info["eid"])
    headers = {"User-Agent": DEFAULT_UA}
    if "Range" in request.headers:
        headers["Range"] = request.headers["Range"]
    try:
        upstream = await request.app[HTTP].get(ep["url"], headers=headers, allow_redirects=True,
                                               timeout=ClientTimeout(total=None, sock_connect=15, sock_read=60))
    except Exception as ex:
        return _json_error(502, f"오디오 연결 실패: {type(ex).__name__}: {ex}")
    try:
        if upstream.status >= 400:
            return _json_error(502, f"오디오 서버 응답 HTTP {upstream.status}")
        resp_headers = _resp_headers(upstream)
        ctype = resp_headers.get("Content-Type", "")
        if ep.get("mime") and (not ctype or ctype.startswith(("application/octet-stream", "binary/", "text/"))):
            resp_headers["Content-Type"] = ep["mime"]   # 일부 호스트는 octet-stream으로 줘서 Safari가 못 연다
        resp_headers["Cache-Control"] = "private, max-age=3600"
        resp = web.StreamResponse(status=upstream.status, headers=resp_headers)
        await resp.prepare(request)
        try:
            async for chunk in upstream.content.iter_chunked(64 * 1024):
                await resp.write(chunk)
        except (ConnectionError, asyncio.CancelledError):
            pass   # 탐색하거나 멈추면 브라우저가 끊는다
        return resp
    finally:
        upstream.release()


# ---------------------------------------------------------------------------
# 공중파 라디오 (kradio.py) - 채널 목록과 방송 주소를 공개 저장소(BSofDeath/radio.bsod.kr)에서 받아 읽는다
# ---------------------------------------------------------------------------
KRADIO = web.AppKey("kradio", kradio.Directory)


async def kradio_stations(request):
    """GET /api/kradio/{sid}/stations[?refresh=1] -> 지역과 채널 목록 (하루 보관, refresh=1이면 지금 다시 받기 - 관리자만)"""
    _source_or_404(request.match_info["sid"], "kradio", request)
    force = request.query.get("refresh") == "1"
    if force and not is_admin(request):
        return _json_error(403, "채널 목록을 새로 받는 것은 관리자만 할 수 있습니다.")
    data = await request.app[KRADIO].stations(request.app[HTTP], force=force)
    return web.json_response({"success": True, **data})


async def kradio_live(request):
    """GET /api/kradio/{sid}/live/{채널}[?direct=1] -> 그 채널의 지금 방송 주소로 넘긴다 (토큰이 붙는 방송은 방송사에 물어 받는다).
    기본은 서버 중계(/api/stream)로, direct=1이면 방송사 주소로 바로. retry=1이면 기억해 둔 주소를 버리고 다시 받는다"""
    _source_or_404(request.match_info["sid"], "kradio", request)
    directory = request.app[KRADIO]
    await directory.stations(request.app[HTTP])
    try:
        url = await directory.resolve(request.app[HTTP], request.match_info["station"], force=request.query.get("retry") == "1")
    except KeyError:
        return _json_error(404, "이 채널을 찾을 수 없습니다 (목록에서 빠졌을 수 있습니다).")
    except Exception as e:  # noqa: BLE001
        return _json_error(502, str(e))
    target = url if request.query.get("direct") == "1" else iptv.stream_proxy_url(url, "", "")
    raise web.HTTPFound(target, headers={"Cache-Control": "no-store"})


LIVETV = web.AppKey("livetv", livetv.Directory)


_LIVE_EXPIRED = (401, 403, 404, 410)   # 방송 주소(토큰)가 풀렸을 때 방송사 CDN이 주는 답


async def _live_playlist(http, url, prov, cookie=""):
    """방송사 재생목록을 받는다 -> (상태, 본문, 실제 주소)"""
    headers = {"User-Agent": livetv.UA, "Referer": livetv.REFERER[prov]}
    if cookie:
        headers["Cookie"] = cookie
    async with http.get(url, headers=headers, allow_redirects=True,
                        timeout=ClientTimeout(total=20, sock_connect=10)) as r:
        if r.status >= 400:
            return r.status, "", str(r.url)
        return r.status, iptv.decode_text(await r.content.read(8 * 1024 * 1024)), str(r.url)


async def iptv_live(request):
    """GET /api/iptv/{sid}/live/{방송사}/{채널}[?retry=1] -> 내장 라이브(livetv.py) 채널의 재생목록을 이 서버가 직접 준다.

    방송 주소에는 금방 풀리는 토큰이 붙는다 (SBS는 1분쯤). 예전처럼 토큰 붙은 주소로 넘기면(302 -> /api/stream)
    토큰이 풀릴 때마다 재생기가 처음부터 다시 붙느라 몇 초씩 끊겼다. 그래서 재생기는 늘 이 주소(와 아래 /v/{n}.m3u8)를
    다시 받고, 서버가 받을 때마다 토큰이 풀리기 전에 새 방송 주소로 바꿔(livetv.url_ttl) 그 재생목록을 준다.
    풀린 토큰(401·403·404·410)을 만나면 바로 새로 받아 한 번 더. 조각(.ts)은 지금처럼 /api/stream 중계 (방송사 Referer).
    직접 주기 때문에 역방향 프록시가 302 주소(url=https://…)를 막는 경우에도 된다. retry=1이면 기억해 둔 주소를 버리고 다시"""
    src = _source_or_404(request.match_info["sid"], "iptv", request)
    prov, cid = request.match_info["prov"], request.match_info["ch"]
    if prov not in (src.get("live") or []):
        return _json_error(404, "이 소스에서 켜지 않은 방송사입니다.")
    variant = request.match_info.get("v")
    directory, http = request.app[LIVETV], request.app[HTTP]
    base = f"/api/iptv/{quote(src['id'], safe='')}/live/{prov}/{cid}"
    ua, ref = livetv.UA, livetv.REFERER[prov]
    cookie = ""
    try:
        chans = await directory.channels(http, prov, src=src)
        if not any(c["id"] == cid for c in chans):
            return _json_error(404, "이 채널을 찾을 수 없습니다 (목록에서 빠졌을 수 있습니다).")
        status, body = 502, ""
        for attempt in range(2):
            force = attempt == 1 or (request.query.get("retry") == "1" and variant is None)
            url = await directory.resolve(http, prov, cid, force=force, src=src)
            cookie = directory.cookies.get(url, "")
            status, text, final = await _live_playlist(http, url, prov, cookie)
            if status < 400 and variant is not None:
                # 하위 재생목록: 지금 방송 주소의 마스터에서 n번째 주소를 다시 찾아 받는다 (토큰이 새것으로)
                subs = []
                iptv.rewrite_m3u8(text, final, lambda u: subs.append(u) or u)
                n = int(variant)
                if "#EXT-X-STREAM-INF" not in text or n >= len(subs):
                    return _json_error(404, "방송 재생목록이 바뀌었습니다 - 다시 틀어 주세요.")
                status, text, final = await _live_playlist(http, subs[n], prov, cookie)
            if status < 400:
                break
            if status not in _LIVE_EXPIRED:
                break
        if status >= 400:
            return _json_error(502, f"{livetv.PROVIDERS[prov]} 방송 재생목록 HTTP {status}")
    except wavve.DrmProtected as e:   # (웨이브) DRM 채널 - 화면은 "웨이브에서 보기"를 띄운다
        return web.json_response({"success": False, "error": str(e), "drm": True, "web_url": wavve.web_url(cid)}, status=409)
    except (livetv.GeoBlocked, wavve.WavveError) as e:
        return _json_error(502, str(e))
    except Exception as e:  # noqa: BLE001
        return _json_error(502, str(e) or type(e).__name__)
    if variant is None and "#EXT-X-STREAM-INF" in text:
        n = [0]

        def sub(_u):   # 마스터 안의 재생목록은 이 서버의 고정 주소로 (토큰이 풀려도 재생기는 같은 주소를 다시 받으면 된다)
            n[0] += 1
            return f"{base}/v/{n[0] - 1}.m3u8"
        body = iptv.rewrite_m3u8(text, final, sub)
    else:
        body = iptv.rewrite_m3u8(text, final, lambda u: iptv.stream_proxy_url(u, ua, ref, cookie))
    return web.Response(text=body, content_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# BookOasis (bookoasis.py) - 서재의 책·오디오북·영상. 이 서버가 계정으로 로그인해 정해진 읽기 주소만 이어 준다
# ---------------------------------------------------------------------------
BOOKOASIS = web.AppKey("bookoasis", bookoasis.Clients)


def _bo_check_session(src, tail, query):
    sess = bookoasis.session_of(tail, query)
    if sess and sess not in (src.get("sessions") or []):
        raise web.HTTPForbidden(text="이 소스에서 볼 수 없는 서재입니다.")


async def bookoasis_proxy(request):
    """GET /api/bo/{sid}/{tail} -> BookOasis의 목록·표지·쪽 그림·본문·오디오·영상 (Range 그대로)"""
    src = _source_or_404(request.match_info["sid"], "bookoasis", request)
    tail = request.match_info["tail"]
    if ".." in tail or not (bookoasis.allowed(tail) or bookoasis.plugin_of(tail) in bookoasis.plugin_ids(src)):
        raise web.HTTPNotFound(text="이어 줄 수 없는 주소입니다.")
    _bo_check_session(src, tail, request.query_string)
    headers = {k: request.headers[k] for k in ("Range", "If-None-Match", "If-Modified-Since", "Accept") if k in request.headers}
    if request.query.get("ua") == "safari" and tail.endswith("/stream"):
        headers["User-Agent"] = "Mozilla/5.0 (Macintosh) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"   # BookOasis가 HLS로 주게
    try:
        upstream = await request.app[BOOKOASIS].of(src).request("GET", tail, request.query_string, headers=headers, stream_timeout=True)
    except bookoasis.LoginError as e:
        return _json_error(502, f"BookOasis 로그인 실패: {e}")
    except Exception as e:  # noqa: BLE001
        return _json_error(502, f"BookOasis 연결 실패: {type(e).__name__}: {e}")
    try:
        ctype = upstream.headers.get("Content-Type", "")
        if upstream.status == 200 and "mpegurl" in ctype.lower():
            text = bookoasis.rewrite_playlist(await upstream.text(), src["id"])
            return web.Response(text=text, content_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})
        resp_headers = _resp_headers(upstream)
        if tail.startswith("covers/") or tail.endswith("/cover"):
            resp_headers["Cache-Control"] = "private, max-age=86400"
        resp = web.StreamResponse(status=upstream.status, headers=resp_headers)
        await resp.prepare(request)
        try:
            async for chunk in upstream.content.iter_chunked(64 * 1024):
                await resp.write(chunk)
        except (ConnectionError, asyncio.CancelledError):
            pass
        return resp
    finally:
        upstream.release()


# ---------------------------------------------------------------------------
# Shyni (shyni.py) - Shyni 서버의 영화·TV·음악. 이 서버가 계정으로 로그인해 정해진 읽기 주소만 이어 준다
# ---------------------------------------------------------------------------
SHYNI = web.AppKey("shyni", shyni.Clients)


def _shyni_persist(sid, token, cookies):
    """Shyni에 새로 로그인하면 그 세션·신뢰 기기 쿠키를 소스 설정에 (다시 켜도 2단계 인증을 안 묻게)"""
    cfg = config_store.load()
    src = config_store.get_source(cfg, sid)
    if not src or src.get("type") != "shyni":
        return
    if src.get("session_token") == token and (src.get("trust_cookies") or {}) == (cookies or {}):
        return
    src["session_token"] = token
    src["trust_cookies"] = dict(cookies or {})
    config_store.save(cfg)


async def shyni_proxy(request):
    """GET /api/shyni/{sid}/{tail} -> Shyni의 목록·상세·홈·검색 JSON, 원본 파일(Range 그대로)·HLS·자막·그림"""
    src = _source_or_404(request.match_info["sid"], "shyni", request)
    tail = request.match_info["tail"]
    if not shyni.allowed(tail):
        log.info("Shyni 중계: 이어 주지 않는 주소 /%s", tail)
        raise web.HTTPNotFound(text="이어 줄 수 없는 주소입니다.")
    client = request.app[SHYNI].of(src)
    hidden = shyni.hidden_ids(src, client.views, client.feeds)
    if shyni.library_of(tail) in hidden:
        raise web.HTTPForbidden(text="이 소스에서 가져오지 않는 라이브러리입니다.")
    if tail in shyni.FILTERED:                      # 목록은 가져오지 않는 라이브러리를 빼고 돌려준다
        try:
            data = await client.json("GET", tail, request.query_string)
        except shyni.LoginError as e:
            return _json_error(502, f"Shyni 로그인 실패: {e}")
        except Exception as e:  # noqa: BLE001
            return _json_error(502, str(e) or type(e).__name__)
        if tail == "libraries" and isinstance(data, list):
            client.views = {str(x.get("id")): x.get("library_view_id") for x in data if isinstance(x, dict)}
            feeds = await client.home_feeds(data)
            hidden = shyni.hidden_ids(src, client.views, feeds)
            data = [{**x, "home_feed": True} if isinstance(x, dict) and str(x.get("id")) in feeds else x for x in data]
        return web.json_response(shyni.filter_json(tail, data, hidden), headers={"Cache-Control": "no-store"})
    headers = {k: request.headers[k] for k in ("Range", "If-None-Match", "If-Modified-Since", "Accept") if k in request.headers}
    streaming = bool(shyni.STREAMING.match(tail))
    try:
        upstream = await client.request("GET", tail, request.query_string, headers=headers, stream_timeout=streaming)
    except shyni.LoginError as e:
        return _json_error(502, f"Shyni 로그인 실패: {e}")
    except Exception as e:  # noqa: BLE001
        return _json_error(502, f"Shyni 연결 실패: {type(e).__name__}: {e}")
    try:
        ctype = upstream.headers.get("Content-Type", "")
        if upstream.status == 200 and ("mpegurl" in ctype.lower() or tail.endswith(".m3u8")):
            text = shyni.rewrite_playlist(await upstream.text(), src["id"])
            return web.Response(text=text, content_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})
        resp_headers = _resp_headers(upstream)
        if shyni.IMAGES.match(tail):
            resp_headers["Cache-Control"] = "private, max-age=86400"
        elif not streaming:
            resp_headers["Cache-Control"] = "no-store"
        resp = web.StreamResponse(status=upstream.status, headers=resp_headers)
        await resp.prepare(request)
        try:
            async for chunk in upstream.content.iter_chunked(64 * 1024):
                await resp.write(chunk)
        except (ConnectionError, asyncio.CancelledError):
            pass
        return resp
    finally:
        upstream.release()


async def shyni_play(request):
    """POST /api/shyni/{sid}/play {lib, item, mode: direct|hls, start_ms, part?} -> {kind, url, part_id, 문맥…, subtitles}"""
    src = _source_or_404(request.match_info["sid"], "shyni", request)
    try:
        body = await request.json()
        lib, item = int(body["lib"]), int(body["item"])
        mode = "hls" if body.get("mode") == "hls" else "direct"
        start_ms = max(0, int(float(body.get("start_ms") or 0)))
        part = int(body["part"]) if body.get("part") not in (None, "") else None
    except Exception:  # noqa: BLE001
        return _json_error(400, "재생 요청 형식이 맞지 않습니다.")
    c0 = request.app[SHYNI].of(src)
    if str(lib) in shyni.hidden_ids(src, c0.views, c0.feeds):
        raise web.HTTPForbidden(text="이 소스에서 가져오지 않는 라이브러리입니다.")
    try:
        out = await shyni.prepare_play(request.app[SHYNI].of(src), src["id"], lib, item, mode, start_ms, part)
    except shyni.LoginError as e:
        return _json_error(502, f"Shyni 로그인 실패: {e}")
    except Exception as e:  # noqa: BLE001
        log.warning("Shyni 재생 준비 실패 (%s, 라이브러리 %s 항목 %s, %s): %s", src["name"], lib, item, mode, e)
        return _json_error(502, str(e) or type(e).__name__)
    return web.json_response({"success": True, **out})


async def shyni_progress(request):
    """POST /api/shyni/{sid}/progress {part_id, position_ms, duration_ms, metadata_item_id, library_view_id, view_item_id, state}
    -> 보던 위치를 Shyni에 그 계정으로 저장"""
    src = _source_or_404(request.match_info["sid"], "shyni", request)
    try:
        payload = shyni.progress_body(await request.json())
    except Exception:  # noqa: BLE001
        return _json_error(400, "보던 위치 형식이 맞지 않습니다.")
    try:
        upstream = await request.app[SHYNI].of(src).request("POST", "playback/progress", json=payload)
    except Exception as e:  # noqa: BLE001
        return _json_error(502, f"Shyni 연결 실패: {e}")
    try:
        return web.json_response({"success": upstream.status < 400}, status=200 if upstream.status < 400 else 502)
    finally:
        upstream.release()


@admin_only
async def admin_shyni_test(request):
    """POST /api/admin/shyni/test {url, username, password, id?, totp_code?} -> 로그인해 보고 라이브러리 수를 알려 준다 (비밀번호를 비우면 저장된 것).
    저장된 소스와 설정이 같으면 그 연결(유지 중인 세션)을 그대로 쓰고, 2단계 인증 코드(totp_code)를 주면 그것으로 다시 로그인해
    "이 기기 신뢰" 세션을 설정에 저장한다 (다음부터는 코드를 안 묻게)"""
    body = await request.json()
    old = config_store.get_source(config_store.load(), str(body.get("id") or "")) or {}
    old = old if old.get("type") == "shyni" else {}
    try:
        src = shyni.clean_settings(body, old)
    except ValueError as e:
        return _json_error(400, str(e))
    code = str(body.get("totp_code") or "").strip().replace(" ", "")
    if code and not re.fullmatch(r"\d{6,8}", code):
        return _json_error(400, "2단계 인증 코드는 인증 앱의 숫자 6자리입니다.")
    shared = bool(old) and shyni.client_key(src) == shyni.client_key(old)
    client = request.app[SHYNI].of(old) if shared else shyni.Client(src)
    try:
        if code:
            await client.login(force=True, code=code)
        else:
            await client.login(force=not shared)
        libs = await client.json("GET", "libraries")
        info = {}
        try:
            info = await client.json("GET", "server/info")
        except Exception:  # noqa: BLE001
            pass
        kinds = {}
        for lib in libs if isinstance(libs, list) else []:
            t = str((lib or {}).get("type") or "기타")
            kinds[t] = kinds.get(t, 0) + 1
        feeds = set()
        try:
            layout = await client.json("GET", "home/layout")
            try:
                sections = await client.json("GET", "home/sections")
            except Exception:  # noqa: BLE001
                sections = None
            feeds = shyni.home_feed_ids(libs, layout, sections)
        except Exception:  # noqa: BLE001
            pass
        listing = [{"id": str(x.get("id")), "name": x.get("name") or "", "type": str(x.get("type") or ""), "sort_order": x.get("sort_order") or 0,
                    "home_feed": str(x.get("id")) in feeds}
                   for x in (libs if isinstance(libs, list) else []) if isinstance(x, dict)]
        listing.sort(key=lambda x: (x["sort_order"], int(x["id"]) if x["id"].isdigit() else 0))
        return web.json_response({"success": True, "libraries": len(listing), "kinds": kinds, "list": listing,
                                  "session": bool(client.token) and shared, "two_factor": bool(client.totp_secret) or bool(code),
                                  "version": (info or {}).get("version", "")})
    except shyni.NeedCode as e:
        return web.json_response({"success": False, "need_code": True, "error": str(e), "saved": bool(old)}, status=400)
    except shyni.LoginError as e:
        return _json_error(400, f"로그인 실패: {e}")
    except Exception as e:  # noqa: BLE001
        return _json_error(502, f"연결 실패: {type(e).__name__}: {e}")
    finally:
        if not shared:
            await client.close()


_BO_COVER_PICK = {}   # (소스, 이름, 보관함, 표지 값) -> (찾은 꼬리 또는 "", 찾은 때)
BO_COVER_PICK_SEC = 3600


async def bookoasis_series_cover(request):
    """GET /api/bo/{sid}/series-cover?name=&lib=&img= -> 시리즈 표지 (BookOasis 화면·BO3D와 같은 순서로 찾아 처음 있는 것).
    {보관함}/series_{md5(시리즈)}.jpg -> series_{md5}.jpg -> 책의 cover_image. 찾은 것은 한 시간 기억한다"""
    src = _source_or_404(request.match_info["sid"], "bookoasis", request)
    q = request.query
    key = (src["id"], q.get("name", ""), q.get("lib", ""), q.get("img", ""))
    hit = _BO_COVER_PICK.get(key)
    if hit and time.time() - hit[1] < BO_COVER_PICK_SEC:
        tails = [hit[0]] if hit[0] else []
    else:
        tails = bookoasis.series_cover_tails(q.get("name", ""), q.get("lib", ""), q.get("img", ""))
    client = request.app[BOOKOASIS].of(src)
    for tail in tails:
        if not bookoasis.allowed(tail):
            continue
        try:
            upstream = await client.request("GET", tail, headers={"Accept": "image/*"})
        except Exception:  # noqa: BLE001
            continue
        try:
            ctype = upstream.headers.get("Content-Type", "")
            if upstream.status != 200 or not ctype.startswith("image/"):
                continue
            body = await upstream.read()
        finally:
            upstream.release()
        _BO_COVER_PICK[key] = (tail, time.time())
        return web.Response(body=body, content_type=ctype.split(";")[0],
                            headers={"Cache-Control": "private, max-age=86400"})
    _BO_COVER_PICK[key] = ("", time.time())
    return _json_error(404, "표지가 없습니다.")


async def bookoasis_progress(request):
    """POST /api/bo/{sid}/progress {kind: book|audio|video, …} -> 보던 위치를 BookOasis에 저장"""
    src = _source_or_404(request.match_info["sid"], "bookoasis", request)
    try:
        tail, payload, sess = bookoasis.progress_request(await request.json())
    except Exception:  # noqa: BLE001
        return _json_error(400, "보던 위치 형식이 맞지 않습니다.")
    if sess not in (src.get("sessions") or []):
        raise web.HTTPForbidden(text="이 소스에서 볼 수 없는 서재입니다.")
    try:
        upstream = await request.app[BOOKOASIS].of(src).request("POST", tail, json=payload)
    except Exception as e:  # noqa: BLE001
        return _json_error(502, f"BookOasis 연결 실패: {e}")
    try:
        return web.json_response({"success": upstream.status < 400}, status=200 if upstream.status < 400 else 502)
    finally:
        upstream.release()


async def bookoasis_plugin_frame(request):
    """GET /api/bo/{sid}/plugin/{pid}?type= -> 관리자가 고른 BookOasis 플러그인 뷰어를 띄우는 페이지 (YMPlayer 화면의 iframe)"""
    src = _source_or_404(request.match_info["sid"], "bookoasis", request)
    pid = request.match_info["pid"]
    plug = next((p for p in src.get("plugins") or [] if p["id"] == pid), None)
    if plug is None:
        raise web.HTTPNotFound(text="이 소스에서 고르지 않은 플러그인입니다.")
    sess = request.query.get("type") or next((x for x in plug.get("sessions") or [] if x in src.get("sessions", [])), "") \
        or (src.get("sessions") or ["general"])[0]
    if sess not in (src.get("sessions") or []):
        raise web.HTTPForbidden(text="이 소스에서 볼 수 없는 서재입니다.")
    return web.Response(text=bookoasis.plugin_frame_html(src["id"], pid, plug["title"], sess), content_type="text/html",
                        headers={"Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN"})


async def bookoasis_plugin_action(request):
    """POST /api/bo/{sid}/api/media/context-menu/book/plugins/action {type, plugin_id, action_id, context}
    -> 플러그인 뷰어의 RPC (관리자가 고른 플러그인만)"""
    src = _source_or_404(request.match_info["sid"], "bookoasis", request)
    try:
        body = await request.json()
        assert isinstance(body, dict)
    except Exception:  # noqa: BLE001
        return _json_error(400, "요청 형식이 맞지 않습니다.")
    if str(body.get("plugin_id") or "") not in bookoasis.plugin_ids(src):
        return _json_error(403, "이 소스에서 고르지 않은 플러그인입니다.")
    sess = str(body.get("type") or body.get("db_type") or "general")
    if sess not in (src.get("sessions") or []):
        return _json_error(403, "이 소스에서 볼 수 없는 서재입니다.")
    try:
        upstream = await request.app[BOOKOASIS].of(src).request("POST", "api/media/context-menu/book/plugins/action", json=body)
    except bookoasis.LoginError as e:
        return _json_error(502, f"BookOasis 로그인 실패: {e}")
    except Exception as e:  # noqa: BLE001
        return _json_error(502, f"BookOasis 연결 실패: {type(e).__name__}: {e}")
    try:
        data = await upstream.read()
        return web.Response(body=data, status=upstream.status,
                            content_type=(upstream.headers.get("Content-Type") or "application/json").split(";")[0].strip(),
                            headers={"Cache-Control": "no-store"})
    finally:
        upstream.release()


@admin_only
async def admin_bookoasis_plugins(request):
    """POST /api/admin/bookoasis/plugins {url, username, password, sessions, id?} -> BookOasis에 있는 플러그인 뷰어 목록
    [{id, title, icon, sessions}] (그 계정이 볼 수 있는 것, 세션마다 물어 합친다)"""
    body = await request.json()
    old = config_store.get_source(config_store.load(), str(body.get("id") or "")) or {}
    try:
        src = bookoasis.clean_settings(body, old if old.get("type") == "bookoasis" else {})
    except ValueError as e:
        return _json_error(400, str(e))
    client = bookoasis.Client(src)
    found = {}
    try:
        for sess in src["sessions"]:
            r = await client.request("GET", "api/media/category-plugins", f"type={sess}")
            try:
                data = await r.json(content_type=None) if r.status == 200 else None
            finally:
                r.release()
            for p in bookoasis.parse_category_plugins(data):
                found.setdefault(p["id"], {**p, "sessions": []})["sessions"].append(sess)
        # 플러그인 허브에 합친 플러그인은 사이드바 목록에서 빠진다 -> 플러그인 관리 목록(BookOasis 관리자 계정일 때)에서 더 찾는다
        r = await client.request("GET", "api/media/metadata/plugins/manage")
        try:
            data = await r.json(content_type=None) if r.status == 200 else None
        except Exception:  # noqa: BLE001
            data = None
        finally:
            r.release()
        for p in bookoasis.parse_manage_plugins(data):
            sessions = [x for x in p["sessions"] if x in src["sessions"]]
            if p["id"] in found or not sessions:
                continue
            found[p["id"]] = {**p, "sessions": sessions, "hidden": True}
        return web.json_response({"success": True, "plugins": list(found.values())})
    except bookoasis.LoginError as e:
        return _json_error(400, f"로그인 실패: {e}")
    except Exception as e:  # noqa: BLE001
        return _json_error(502, f"연결 실패: {type(e).__name__}: {e}")
    finally:
        await client.close()


@admin_only
async def admin_bookoasis_test(request):
    """POST /api/admin/bookoasis/test {url, username, password, id?} -> 로그인해 보고 서재 수를 알려 준다 (비밀번호를 비우면 저장된 것)"""
    body = await request.json()
    old = config_store.get_source(config_store.load(), str(body.get("id") or "")) or {}
    try:
        src = bookoasis.clean_settings(body, old if old.get("type") == "bookoasis" else {})
    except ValueError as e:
        return _json_error(400, str(e))
    client = bookoasis.Client(src)
    try:
        await client.login(force=True)
        counts = {}
        for sess in src["sessions"]:
            r = await client.request("GET", "api/media/libraries", f"type={sess}")
            try:
                data = await r.json(content_type=None) if r.status == 200 else {}
            finally:
                r.release()
            counts[sess] = len(data.get("libraries") or []) if r.status == 200 else None
        return web.json_response({"success": True, "libraries": counts})
    except bookoasis.LoginError as e:
        return _json_error(400, f"로그인 실패: {e}")
    except Exception as e:  # noqa: BLE001
        return _json_error(502, f"연결 실패: {type(e).__name__}: {e}")
    finally:
        await client.close()


@admin_only
async def admin_podcast_search(request):
    """GET /api/admin/podcast/search?q= -> iTunes 팟캐스트 검색 (RSS 주소가 있는 것만)"""
    q = request.query.get("q", "").strip()[:100]
    if not q:
        return web.json_response({"success": True, "results": []})
    params = {"media": "podcast", "entity": "podcast", "term": q, "limit": "25", "country": request.query.get("country", "KR")[:2]}
    try:
        async with request.app[HTTP].get("https://itunes.apple.com/search", params=params, timeout=ClientTimeout(total=10)) as resp:
            if resp.status >= 400:
                return _json_error(502, f"iTunes 검색 응답 HTTP {resp.status}")
            results = (await resp.json(content_type=None)).get("results")
    except Exception as e:
        return _json_error(502, f"iTunes 검색 실패: {type(e).__name__}: {e}")
    return web.json_response({"success": True, "results": podcast.pick_search(results)})


async def _podcast_discover(app, url):
    """RSS를 못 받은 주소 -> 웹 페이지에서 찾은 RSS 주소와 그 피드 (url, 캐시 항목), 못 찾으면 None"""
    for page_url in podcast.page_candidates(url):
        try:
            async with app[HTTP].get(page_url, headers={"User-Agent": DEFAULT_UA, "Accept": "text/html,*/*"},
                                     timeout=ClientTimeout(total=15)) as resp:
                if resp.status >= 400 or "html" not in resp.headers.get("Content-Type", "").lower():
                    continue
                page = await resp.content.read(2 * 1024 * 1024)
                base = str(resp.url)
        except (ClientError, asyncio.TimeoutError):
            continue
        for cand in podcast.discover_feeds(page, base):
            if cand == url:
                continue
            e = await _podcast_feed(app, cand, force=True)
            if e["feed"]:
                log.info("팟캐스트 RSS 주소 찾음: %s -> %s", _short_url(url), _short_url(cand))
                return cand, e
    return None


@admin_only
async def admin_podcast_probe(request):
    """POST /api/admin/podcast/probe {url} -> 피드를 받아 보고 이름·에피소드 수 (추가하기 전에 확인)"""
    try:
        url = str((await request.json()).get("url") or "").strip()
    except (ValueError, AttributeError):
        url = ""
    if not url.startswith(("http://", "https://")):
        return _json_error(400, "http(s)로 시작하는 RSS 주소를 넣어 주세요.")
    e = await _podcast_feed(request.app, url, force=True)
    if not e["feed"]:
        # 웹 페이지 주소를 넣었거나 RSS 주소가 옮겨졌으면(404) 그 페이지·프로그램 페이지에서 RSS 링크를 찾아 본다
        found = await _podcast_discover(request.app, url)
        if found:
            url, e = found
        else:
            return _json_error(400, f"{e['error'] or '피드를 받지 못했습니다.'} (주소: {url[:200]})")
    feed = e["feed"]
    return web.json_response({"success": True, "url": url, "id": podcast.feed_id(url), "title": feed["title"],
                              "author": feed["author"], "image": feed["image"], "count": len(feed["episodes"])})


async def _check_podcast(request, src):
    feeds = src.get("feeds") or []
    if not feeds:
        return False, "프로그램이 없습니다 (설정 > 소스 > 팟캐스트에서 추가)"
    got = await asyncio.gather(*(_podcast_feed(request.app, f["url"], force=True) for f in feeds))
    bad = [(f.get("title") or _short_url(f["url"]), e["error"]) for f, e in zip(feeds, got) if e["error"] or not e["feed"]]
    eps = sum(len((e["feed"] or {}).get("episodes") or []) for e in got)
    note = f"프로그램 {len(feeds)}개 · 에피소드 {eps}개"
    if bad:
        note += f" · 받기 실패 {len(bad)}개 (" + "; ".join(f"{t}: {err}" for t, err in bad[:3]) + ")"
    return len(bad) < len(feeds), note


# ---------------------------------------------------------------------------
# 도로 CCTV (cctv.py) - 국가교통정보센터 오픈 API
# ---------------------------------------------------------------------------
BRUNCH = web.AppKey("brunch", brunch.Brunch)          # 브런치 연재 목록·글 (잠시 기억)
RECIPES = web.AppKey("recipes", recipe.Recipes)       # 만개의레시피 목록·레시피 (잠시 기억)
CCTV_CACHE = web.AppKey("cctv_cache", dict)   # 소스 id -> {"at", "key", "cams", "error"}
CCTV_LOCKS = web.AppKey("cctv_locks", dict)
CCTV_TTL = 5 * 60        # 영상 주소에 만료되는 값이 붙는 곳이 있어서 짧게
CCTV_STALE_MAX = 60 * 60  # 새로 받기에 실패하면 이만큼 지난 목록까지는 그대로 쓴다


async def _cctv_fetch(app, src):
    """설정한 도로 종류마다 API를 불러 합친 목록. (cams, error)"""
    if not src.get("api_key"):
        return [], "인증키가 없습니다 (설정 > 소스 > 도로 CCTV에서 넣어 주세요)"
    cams, errors = [], []
    for road in src.get("roads") or ["ex", "its"]:
        try:
            async with app[HTTP].get(cctv.API, params=cctv.request_params(src, road), headers={"User-Agent": DEFAULT_UA},
                                     timeout=ClientTimeout(total=30)) as resp:
                body = await resp.read()
                if resp.status >= 400:
                    errors.append(f"{cctv.ROADS[road]}: HTTP {resp.status}")
                    continue
            try:
                data = json.loads(body.decode("utf-8", "replace"))
            except ValueError:
                text = body.decode("utf-8", "replace")
                msg = re.search(r"<(?:resultMsg|message|returnAuthMsg|errMsg)>([^<]{1,200})<", text)
                errors.append(f"{cctv.ROADS[road]}: {msg.group(1) if msg else 'JSON이 아닌 응답 (인증키를 확인해 주세요)'}")
                continue
            got = cctv.parse_cams(data, road)
            if not got and cctv.api_error(data):
                errors.append(f"{cctv.ROADS[road]}: {cctv.api_error(data)}")
            cams += got
        except (ClientError, asyncio.TimeoutError) as e:
            errors.append(f"{cctv.ROADS[road]}: 연결 실패 ({type(e).__name__})")
    seen, out = set(), []
    for c in cams:
        if c["id"] not in seen:
            seen.add(c["id"])
            out.append(c)
    out.sort(key=lambda c: (c["road"] != "ex", c["group"], c["name"]))
    return out, " / ".join(errors)


async def _cctv_cams(app, src, force=False):
    """캐시한 목록 {"cams", "error", "at"} (오래됐으면 새로 받는다)"""
    key = (src.get("api_key"), tuple(src.get("roads") or ()), src.get("region"), src.get("box"), src.get("cctv_type"))
    hit = app[CCTV_CACHE].get(src["id"])
    if hit and hit["key"] == key and not force and time.time() - hit["at"] < CCTV_TTL:
        return hit
    lock = app[CCTV_LOCKS].setdefault(src["id"], asyncio.Lock())
    async with lock:
        hit = app[CCTV_CACHE].get(src["id"])
        if hit and hit["key"] == key and not force and time.time() - hit["at"] < CCTV_TTL:
            return hit
        cams, error = await _cctv_fetch(app, src)
        if not cams and hit and hit["key"] == key and hit["cams"] and time.time() - hit["at"] < CCTV_STALE_MAX:
            hit = app[CCTV_CACHE][src["id"]] = {**hit, "error": error or hit["error"]}   # 잠깐 실패 - 예전 목록으로 (다음 요청 때 다시)
            return hit
        entry = {"at": time.time(), "key": key, "cams": cams, "error": error}
        app[CCTV_CACHE][src["id"]] = entry
        if error:
            log.info("도로 CCTV %s: %s", src["name"], error)
        return entry


async def cctv_cams(request):
    """GET /api/cctv/{sid}/cams[?refresh=1] -> CCTV 목록 (영상 주소·인증키는 빼고)"""
    src = _source_or_404(request.match_info["sid"], "cctv", request)
    e = await _cctv_cams(request.app, src, force=request.query.get("refresh") == "1" and is_admin(request))
    return web.json_response({"success": True, "cams": [cctv.public_cam(c) for c in e["cams"]], "error": e["error"]})


async def cctv_live(request):
    """GET /api/cctv/{sid}/live/{cid} -> 지금 쓸 수 있는 영상 주소의 서버 중계(/api/stream)로 넘긴다"""
    src = _source_or_404(request.match_info["sid"], "cctv", request)
    cid = request.match_info["cid"]
    e = await _cctv_cams(request.app, src)
    cam = next((c for c in e["cams"] if c["id"] == cid), None)
    if cam is None and time.time() - e["at"] > 30:   # 목록이 바뀌었을 수 있다 - 한 번 새로
        e = await _cctv_cams(request.app, src, force=True)
        cam = next((c for c in e["cams"] if c["id"] == cid), None)
    if cam is None:
        return _json_error(404, "이 CCTV를 찾을 수 없습니다 (목록에서 빠졌을 수 있습니다).")
    raise web.HTTPFound(iptv.stream_proxy_url(cam["url"], "", ""), headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# 읽을거리: 브런치 연재 / 만개의레시피 (정해진 사이트의 공개 목록만 서버가 받아 넘긴다)
# ---------------------------------------------------------------------------
async def brunch_list(request):
    """GET /api/brunch/{sid}/list?day=MONDAY..SUNDAY|COMPLETE&sort=PUBLISH_TIME|...&next=(직전 next_url)"""
    _source_or_404(request.match_info["sid"], "brunch", request)
    q = request.query
    try:
        data = await request.app[BRUNCH].list(q.get("day", ""), q.get("sort", ""), q.get("next") or None)
    except ValueError as e:
        return _json_error(400, str(e))
    except brunch.BrunchError as e:
        return _json_error(502, str(e))
    return web.json_response({"success": True, **data})


async def brunch_article(request):
    """GET /api/brunch/{sid}/article/{user}/{no} -> 글 (본문은 허용한 태그만 남긴 HTML)"""
    _source_or_404(request.match_info["sid"], "brunch", request)
    try:
        data = await request.app[BRUNCH].article(request.match_info["user"], request.match_info["no"])
    except ValueError as e:
        return _json_error(400, str(e))
    except brunch.BrunchError as e:
        return _json_error(502, str(e))
    return web.json_response({"success": True, "article": data})


async def recipe_list(request):
    """GET /api/recipe/{sid}/list?cat=(분류 번호)&q=(검색어)&page= -> 레시피 카드들 (둘 다 없으면 추천순)"""
    _source_or_404(request.match_info["sid"], "recipe", request)
    q = request.query
    try:
        items = await request.app[RECIPES].list(q.get("cat", ""), q.get("q", "").strip(), int(q.get("page") or 1))
    except ValueError as e:
        return _json_error(400, str(e))
    except recipe.RecipeError as e:
        return _json_error(502, str(e))
    return web.json_response({"success": True, "items": items,
                              "categories": [name for name, _ in recipe.CATEGORIES]})


async def recipe_item(request):
    """GET /api/recipe/{sid}/item/{rid} -> 레시피 (재료, 만드는 순서 - 글자만)"""
    _source_or_404(request.match_info["sid"], "recipe", request)
    try:
        data = await request.app[RECIPES].recipe(request.match_info["rid"])
    except ValueError as e:
        return _json_error(400, str(e))
    except recipe.RecipeError as e:
        return _json_error(502, str(e))
    return web.json_response({"success": True, "recipe": data})


# ---------------------------------------------------------------------------
# 신문·RSS (news.py) - 언론사 RSS와 직접 넣은 RSS·Atom 피드
# ---------------------------------------------------------------------------
NEWS_CACHE = web.AppKey("news_cache", dict)   # 피드 주소 -> {"at", "feed", "error"}
NEWS_LOCKS = web.AppKey("news_locks", dict)


async def _news_fetch(app, url):
    cache = app[NEWS_CACHE]
    lock = app[NEWS_LOCKS].setdefault(url, asyncio.Lock())
    async with lock:
        hit = cache.get(url)
        if hit and time.time() - hit["at"] < news.FEED_TTL:   # (기다리는 동안 누가 받았다)
            return hit
        try:
            data = await _podcast_get(app[HTTP], url)
            old = (cache.get(url) or {}).get("feed") or {}
            seen = {it["id"]: it["date"] for it in old.get("items") or [] if it.get("guessed")}   # 시각을 짐작한 기사는 그때 시각 그대로
            hit = {"at": time.time(), "feed": await asyncio.to_thread(news.parse_feed, data, None, seen), "error": ""}
        except Exception as e:  # 네트워크·형식 오류 종류가 많아서 넓게
            msg = str(e) if isinstance(e, (ValueError, podcast.FeedHTTPError)) else _fetch_error(e)
            if isinstance(e, web.HTTPRequestEntityTooLarge):
                msg = "피드가 너무 큽니다 (15MB 넘음)"
            log.info("RSS %s 받기 실패: %s", _short_url(url), msg)
            old = cache.get(url)
            # 예전에 받은 것이 있으면 그대로 쓰고 잠깐(2분) 뒤에 다시
            hit = {"at": time.time() - news.FEED_TTL + 120, "feed": (old or {}).get("feed"), "error": msg}
        if len(cache) > 400:
            for k in sorted(cache, key=lambda k: cache[k]["at"])[:100]:
                cache.pop(k, None)
        cache[url] = hit
        return hit


async def _news_feed(app, url):
    hit = app[NEWS_CACHE].get(url)
    if hit and time.time() - hit["at"] < news.FEED_TTL:
        return hit
    if hit and hit.get("feed"):   # 오래된 것은 바로 주고 뒤에서 새로
        if not app[NEWS_LOCKS].get(url, asyncio.Lock()).locked():
            asyncio.ensure_future(_news_fetch(app, url))
        return hit
    return await _news_fetch(app, url)


def _news_scope(request):
    """(소스, 범위) - 범위 "rss": 신문 소스의 직접 넣는 RSS (사이드바의 RSS 항목)"""
    sid = request.match_info["sid"]
    require_source(request, sid)
    src = config_store.get_source(config_store.load(), sid)
    if not src or src.get("type") not in ("news", "rss"):
        raise web.HTTPNotFound(text="소스를 찾을 수 없습니다.")
    scope = "rss" if src["type"] == "rss" else "news"   # (신문의 직접 넣는 RSS는 분류 안에 - 따로 보는 범위 없음)
    return src, scope


def _news_libs(src, scope, request=None):
    """[{"id", "title", "kind": "latest"|"group"|"feed", "cats": [[단추, 이름]], "targets": {단추: [(이름, 주소)...]}}]
    단추 "@all"은 그 라이브러리를 섞어 본 것. 사용자별 범위는 분류("g-분류")·피드("f-피드 id") id"""
    libs = _news_libs_all(src, scope)
    allowed = auth.allowed_libraries(request.get("user"), src["id"]) if request is not None else None
    if allowed is not None:
        libs = [x for x in libs if x["kind"] == "latest" or x["id"] in allowed]
    # 최신: 보이는 라이브러리의 "@all"을 모두 섞어
    libs[0]["targets"] = {"@all": [t for x in libs[1:] for t in x["targets"]["@all"]]}
    return libs


def _news_libs_all(src, scope):
    latest = {"id": "@latest", "title": "최신 글" if scope == "rss" else "최신 뉴스", "kind": "latest", "cats": [], "targets": {}}
    if scope == "rss":
        return [latest] + [{"id": f"f-{f['id']}", "title": f.get("title") or _short_url(f["url"]), "kind": "feed", "cats": [],
                            "targets": {"@all": [(f.get("title") or _short_url(f["url"]), f["url"])]}} for f in src.get("feeds") or []]
    out = [latest]
    for g in news.group_libs(src):
        targets = {k: [v] for k, v in g["feeds"].items()}
        targets["@all"] = [g["feeds"][oid] for oid in g["mix"]]
        out.append({"id": g["id"], "title": g["title"], "kind": "group", "cats": g["cats"], "targets": targets})
    return out


async def _news_list(request, src, scope, lib_id, cat):
    """고른 라이브러리·단추의 기사 [(기사, 나온 곳 이름, 피드 주소)] (최신순)와 오류들"""
    libs = _news_libs(src, scope, request)
    lib = next((x for x in libs if x["id"] == lib_id), None)
    if lib is None:
        raise web.HTTPNotFound(text="이 라이브러리를 찾을 수 없습니다 (설정에서 뺐을 수 있습니다).")
    targets = lib["targets"].get(cat) or lib["targets"]["@all"]
    got = await asyncio.gather(*(_news_feed(request.app, url) for _, url in targets))
    rows, errors, seen = [], [], set()
    for (name, url), e in zip(targets, got):
        if e.get("error"):
            errors.append(f"{name}: {e['error']}")
        for it in (e.get("feed") or {}).get("items") or []:
            key = it["link"] or it["id"]
            if key in seen:
                continue
            seen.add(key)
            rows.append((it, name, url))
    rows.sort(key=lambda r: r[0]["date"], reverse=True)
    return rows, errors


async def news_libs(request):
    """GET /api/news/{sid}/libs[?scope=rss] -> 라이브러리 (최신 + 언론사 또는 피드)"""
    src, scope = _news_scope(request)
    return web.json_response({"success": True, "libs": [{k: v for k, v in x.items() if k != "targets"} for x in _news_libs(src, scope, request)]})


async def news_items(request):
    """GET /api/news/{sid}/items?lib=&cat=&start=&size=[&hours=] -> 기사 목록 (요약만, hours: 최근 N시간 안의 것만)"""
    src, scope = _news_scope(request)
    q = request.query
    try:
        start, size = max(0, int(q.get("start") or 0)), min(200, max(1, int(q.get("size") or 60)))
    except ValueError:
        return _json_error(400, "start·size는 숫자입니다.")
    rows, errors = await _news_list(request, src, scope, q.get("lib", "@latest"), q.get("cat", "@all"))
    try:   # 작성 시간대: 최근 N시간 안의 기사만 (0이면 전체)
        hours = max(0.0, min(24 * 30.0, float(q.get("hours") or 0)))
    except ValueError:
        return _json_error(400, "hours는 숫자입니다.")
    if hours:
        since = time.time() - hours * 3600
        rows = [r for r in rows if r[0]["date"] >= since]
    keys = news.url_keys(src)
    return web.json_response({"success": True, "total": len(rows), "errors": errors,
                              "items": [_news_public(src, it, name, keys.get(url)) for it, name, url in rows[start:start + size]]})


def _news_public(src, it, name, key, full=False):
    """기사 + 그림이 없으면 "logo" (그 언론사·RSS의 로고 그림 주소 - /api/news/{소스}/logo/{key})"""
    out = news.public_item(it, name, full=full)
    if key and not it.get("image"):
        ver = hashlib.sha1((news.custom_logo(src, key) or "auto").encode("utf-8")).hexdigest()[:8]   # (설정을 바꾸면 새 주소)
        out["logo"] = f"/api/news/{quote(src['id'], safe='')}/logo/{key}?v={ver}"
    return out


NEWS_LOGOS = web.AppKey("news_logos", dict)   # 홈페이지 주소 -> {"data": 로고 data 주소 또는 "", "at"}
NEWS_LOGO_FILE = "news_logos.json"
NEWS_LOGO_OK_TTL = 30 * 86400
NEWS_LOGO_FAIL_TTL = 86400


async def _logo_get(session, url, max_bytes, accept="*/*"):
    async with session.get(url, headers={"User-Agent": DEFAULT_UA, "Accept": accept, "Accept-Encoding": "gzip, deflate"},
                           timeout=ClientTimeout(total=12)) as resp:
        if resp.status >= 400:
            raise ValueError(f"HTTP {resp.status}")
        buf = bytearray()
        async for chunk in resp.content.iter_chunked(64 * 1024):
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ValueError("너무 큽니다")
        return bytes(buf), str(resp.url), (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()


async def _find_logo(session, site):
    """홈페이지 -> 로고 data 주소 ("" 못 찾음): 홈페이지의 apple-touch-icon·icon -> /favicon.ico -> og:image"""
    import base64
    from urllib.parse import urljoin
    try:
        page, final, _ = await _logo_get(session, site, 3 * 1024 * 1024, "text/html,application/xhtml+xml,*/*;q=0.8")
        cands = news.icon_candidates(page[:600000].decode("utf-8", "replace"), final)
    except Exception:  # 홈페이지가 안 열려도 /favicon.ico는 해 본다
        cands = [urljoin(site, "/favicon.ico")]
    for url in cands:
        try:
            data, _, ctype = await _logo_get(session, url, 300 * 1024)
        except Exception:
            continue
        mime = news.sniff_image(data) or (ctype if ctype.startswith("image/") and ctype != "image/svg+xml" else "")
        if mime and len(data) >= 64:
            return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
    return ""


def _logo_file():
    return os.path.join(config_store.DATA_DIR, NEWS_LOGO_FILE)


async def _news_logo_data(app, site):
    cache = app[NEWS_LOGOS]
    if not cache.get("@loaded"):
        try:
            with open(_logo_file(), encoding="utf-8") as f:
                cache.update(json.load(f))
        except (OSError, ValueError):
            pass
        cache["@loaded"] = {"data": "", "at": 0}
    lock = app[NEWS_LOCKS].setdefault("logo:" + site, asyncio.Lock())
    async with lock:
        hit = cache.get(site)
        if hit and time.time() - hit["at"] < (NEWS_LOGO_OK_TTL if hit["data"] else NEWS_LOGO_FAIL_TTL):
            return hit["data"]
        data = await _find_logo(app[HTTP], site)
        if not data and hit and hit["data"]:   # (잠깐 안 열리면 예전 로고를 그대로)
            data = hit["data"]
        cache[site] = {"data": data, "at": time.time()}
        try:
            body = json.dumps({k: v for k, v in cache.items() if k != "@loaded"})
            await asyncio.to_thread(_write_text, _logo_file(), body)
        except OSError as e:
            log.info("신문 로고 저장 실패: %s", e)
        return data


def _write_text(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(body)
    os.replace(tmp, path)


async def news_logo(request):
    """GET /api/news/{sid}/logo/{key} -> 그림 없는 기사의 카드 그림: 설정에서 넣은 그림(그 주소로) 또는 홈페이지 로고를 그린 SVG"""
    src, _scope = _news_scope(request)
    key = request.match_info["key"]
    if not news.LOGO_KEY.match(key):
        raise web.HTTPNotFound()
    custom = news.custom_logo(src, key)
    if custom:
        raise web.HTTPFound(custom, headers={"Cache-Control": "private, max-age=3600"})
    links = {u: ((e.get("feed") or {}).get("link") or "") for u, e in request.app[NEWS_CACHE].items()}
    info = news.logo_sources(src, links).get(key)
    if not info:
        raise web.HTTPNotFound()
    data = await _news_logo_data(request.app, info["site"]) if info["site"] else ""
    return web.Response(text=news.logo_svg(info["name"], key, data), content_type="image/svg+xml",
                        headers={"Cache-Control": "private, max-age=86400"})


async def news_item(request):
    """GET /api/news/{sid}/item?lib=&cat=&id=[&scope=rss] -> 기사 하나 (피드에 든 본문 글자) + 앞뒤 기사"""
    src, scope = _news_scope(request)
    q = request.query
    rows, _errors = await _news_list(request, src, scope, q.get("lib", "@latest"), q.get("cat", "@all"))
    i = next((n for n, r in enumerate(rows) if r[0]["id"] == q.get("id")), -1)
    if i < 0:
        return _json_error(404, "기사를 찾을 수 없습니다 (피드에서 내려갔을 수 있습니다).")
    side = lambda r: {"id": r[0]["id"], "title": r[0]["title"]}
    return web.json_response({"success": True, "item": _news_public(src, rows[i][0], rows[i][1], news.url_keys(src).get(rows[i][2]), full=True),
                              "newer": side(rows[i - 1]) if i > 0 else None,
                              "older": side(rows[i + 1]) if i + 1 < len(rows) else None})


@admin_only
async def news_outlets(request):
    """GET /api/admin/news/outlets -> 고를 수 있는 언론사·분야 (설정 화면)"""
    return web.json_response({"success": True, "categories": news.CATEGORIES, "groups": news.GROUPS, "defaults": news.DEFAULT_OUTLETS,
                              "outlets": [{"id": k, "name": o["name"], "group": o["group"], "cats": list(o["feeds"])} for k, o in news.OUTLETS.items()]})


async def _check_news(request, src):
    scopes = ["rss"] if src["type"] == "rss" else ["news"]
    targets = {url: name for scope in scopes for name, url in _news_libs(src, scope)[0]["targets"]["@all"]}
    if not targets:
        return False, "언론사·RSS 주소가 없습니다"
    got = await asyncio.gather(*(_news_fetch(request.app, url) for url in targets))
    total = sum(len((e.get("feed") or {}).get("items") or []) for e in got)
    errors = [f"{name}: {e['error']}" for (url, name), e in zip(targets.items(), got) if e.get("error")]
    note = f"피드 {len(targets)}개 · 기사 {total}개"
    if errors:
        note += f" · 받기 실패 {len(errors)}개 (" + "; ".join(errors[:3]) + ")"
    return len(errors) < len(targets), note


async def _check_brunch(request, src):
    import datetime
    day = brunch.DAYS[datetime.datetime.now().weekday()]
    try:
        data = await request.app[BRUNCH].list(day)
    except Exception as e:
        return False, str(e)
    return True, f"오늘 연재 {len(data['items'])}편"


async def _check_recipe(request, src):
    try:
        items = await request.app[RECIPES].list()
    except Exception as e:
        return False, str(e)
    return bool(items), f"인기 레시피 {len(items)}개" if items else "레시피를 읽지 못했습니다 (사이트 구조가 바뀌었을 수 있음)"


async def _check_cctv(request, src):
    e = await _cctv_cams(request.app, src, force=True)
    if not e["cams"]:
        return False, e["error"] or "CCTV가 0개입니다 (지역·도로 종류를 확인해 주세요)"
    roads = collections.Counter(c["road"] for c in e["cams"])
    note = f"CCTV {len(e['cams'])}개 (" + ", ".join(f"{cctv.ROADS[r]} {n}" for r, n in roads.items()) + ")"
    return True, note + (f" · 일부 실패: {e['error']}" if e["error"] else "")


# ---------------------------------------------------------------------------
# Plex
# ---------------------------------------------------------------------------
def plex_headers(cfg, token=None):
    h = {
        "X-Plex-Product": PRODUCT,
        "X-Plex-Version": "1.0",
        "X-Plex-Client-Identifier": cfg["client_id"],
        "X-Plex-Platform": "Chrome",
        "X-Plex-Device": "Web",
        "X-Plex-Device-Name": PRODUCT,
    }
    if token:
        h["X-Plex-Token"] = token
    return h


async def plex_proxy(request):
    """/api/plex/{sid}/<경로>?<쿼리> -> <Plex 서버>/<경로>?<쿼리> (토큰은 여기서 붙임).

    Plex 트랜스코더의 HLS 재생목록은 상대 주소라, 브라우저가 이 프록시 경로 기준으로
    그대로 풀어서 다시 여기로 요청한다 - 따로 주소를 바꿀 필요가 없다.
    """
    cfg = config_store.load()
    src = config_store.get_source(cfg, request.match_info["sid"])
    if not src or src.get("type") != "plex":
        return _json_error(404, "Plex 소스를 찾을 수 없습니다.")
    require_source(request, src["id"])
    if not is_admin(request) and not _plex_allowed_for_user(request):
        return _json_error(403, "이 Plex 요청은 관리자만 할 수 있습니다.")
    allowed = auth.allowed_libraries(request.get("user"), src["id"])
    if allowed is not None:
        return await _plex_restricted(request, cfg, src, allowed)
    if _RE_PLEX_PART_FILE.match("/" + request.match_info["tail"]):
        cached = await _plex_part_cached(request, cfg, src)
        if cached is not None:
            return cached
    upstream = await _plex_upstream(request, cfg, src)
    if isinstance(upstream, web.Response):
        return upstream
    try:
        return await _pipe_response(request, upstream)
    finally:
        upstream.release()


_RE_PLEX_PART_FILE = re.compile(r"^/library/parts/\d+/\d+/[^/]+$")
PLEX_PROBE_TIMEOUT = 60   # 원본 파일 첫 요청(크기 확인) - 원격 파일을 처음 열 때를 위해 넉넉히


def _plex_tail(request, src):
    raw_path = request.rel_url.raw_path
    prefix = f"/api/plex/{src['id']}/"
    return raw_path[len(prefix):] if raw_path.startswith(prefix) else request.match_info["tail"]


async def _plex_part_cached(request, cfg, src):
    """Plex 원본 파일(/library/parts/{id}/{시각}/파일)을 조각 캐시와 미리 받기를 거쳐 보낸다.
    경로의 {시각}은 파일이 바뀌면 달라지므로 그대로 캐시 키로 쓴다. Range를 못 하는 서버면 None (그냥 중계)."""
    if request.method not in ("GET", "HEAD") or not media_cache.STORE.enabled:
        return None
    tail = _plex_tail(request, src)
    url = f"{src['url']}/{tail}"
    headers = plex_headers(cfg, src.get("token"))
    ssl = None if src.get("verify_ssl", True) else False
    http = request.app[HTTP]
    key = f"plex:{src['id']}:{tail.split('?')[0]}"
    info = request.app[PLEX_FILES].get(key)
    if info is None:
        # 원격(rclone) 파일을 처음 열면 Plex가 첫 바이트를 주기까지 수십 초 걸릴 수 있다 - 넉넉히 기다리고,
        # 그래도 안 되면 바로 502를 내지 않고 그냥 중계(None)로 넘긴다 (중계 쪽에서 한 번 더 기다린다)
        try:
            async with http.get(URL(url, encoded=True), headers={**headers, "Range": "bytes=0-0"}, ssl=ssl,
                                timeout=ClientTimeout(total=PLEX_PROBE_TIMEOUT)) as r:
                m = re.match(r"bytes \d+-\d+/(\d+)", r.headers.get("Content-Range", ""))
                if r.status != 206 or not m:
                    return None
                info = (int(m.group(1)), r.headers.get("Content-Type") or "application/octet-stream")
        except Exception as e:
            log.warning("Plex 파일 크기 확인 실패, 그냥 중계로 (%s): %s: %s", tail.rsplit("/", 1)[-1][:60], type(e).__name__, e)
            return None
        request.app[PLEX_FILES][key] = info
    size, ctype = info

    async def fetch(bi):
        a = bi * media_cache.BLOCK
        b = min(size, a + media_cache.BLOCK) - 1
        async with http.get(URL(url, encoded=True), headers={**headers, "Range": f"bytes={a}-{b}"}, ssl=ssl,
                            timeout=ClientTimeout(total=120, sock_connect=10)) as r:
            if r.status != 206:
                raise IOError(f"Plex 조각 요청 HTTP {r.status}")
            data = await r.read()
        if len(data) != b - a + 1:
            raise IOError("Plex에서 조각을 다 받지 못했습니다.")
        return data

    st = media_cache.streamer(key, size, fetch, meta={"source": src["id"], "title": tail.rsplit("/", 1)[-1]},
                              concurrency=4)
    return await _range_response(request, size, ctype, st.iter_range, f"Plex 파일 {tail}")


async def _plex_upstream(request, cfg, src, accept=None):
    """요청을 그대로 Plex로 보내고 원본 응답을 돌려준다 (연결 실패면 502 응답). 호출한 쪽이 release."""
    # 이미 인코딩된 원래 모양 그대로 넘긴다 (match_info/query_string은 디코딩된 값이라
    # /library/parts/.../파일명.mkv 의 %20 같은 게 깨진다)
    raw_path = request.rel_url.raw_path
    prefix = f"/api/plex/{src['id']}/"
    tail = raw_path[len(prefix):] if raw_path.startswith(prefix) else request.match_info["tail"]
    url = f"{src['url']}/{tail}"
    if request.rel_url.raw_query_string:
        url += "?" + request.rel_url.raw_query_string

    headers = plex_headers(cfg, src.get("token"))
    # 브라우저가 기기별 ID(서버 ID-기기 꼬리표)를 주소에 실어 보내면 머리에도 같은 것을 - 머리는 서버 ID,
    # 주소는 기기 ID로 갈리면 Plex가 어느 쪽을 볼지 모르고, 같은 ID면 다른 기기의 트랜스코드를 끊는다
    dev = request.rel_url.query.get("X-Plex-Client-Identifier", "")
    if re.fullmatch(re.escape(str(cfg["client_id"])) + r"-[0-9a-f]{12}", dev):
        headers["X-Plex-Client-Identifier"] = dev
    for k in _PASS_REQ_HEADERS:
        if k in request.headers:
            headers[k] = request.headers[k]
    if accept:
        headers["Accept"] = accept
    body = await request.read() if request.can_read_body else None
    try:
        return await request.app[HTTP].request(
            request.method, URL(url, encoded=True), headers=headers, data=body,
            ssl=None if src.get("verify_ssl", True) else False,
            timeout=ClientTimeout(total=None, sock_connect=10, sock_read=60))
    except Exception as e:
        return _json_error(502, f"Plex 서버 연결 실패: {type(e).__name__}: {e}")


# ---- 라이브러리 제한이 있는 사용자 ------------------------------------------------
# 허락된 라이브러리(섹션)의 것만 보이게 한다. 경로마다 정해 둔 것만 통과(나머지는 403):
#   - 섹션 목록/허브/검색/이어보기 응답은 JSON으로 받아 허락된 섹션 항목만 남긴다
#   - /library/metadata/{rk}, 이미지 변환, 트랜스코드 시작, timeline/scrobble 은 rk의 섹션을 확인
#   - 원본 파일(/library/parts/{id})과 자막(/library/streams/{id})은 이 사용자에게 보여준
#     항목 응답에서 본 id만 (id가 순서대로라 하나씩 넣어 보는 걸 막는다)
PLEX_SECTIONS = web.AppKey("plex_sections", dict)  # (소스id, "rk"|"part"|"stream", id) -> 섹션 key
_PLEX_SECTIONS_MAX = 200_000
_RE_PLEX_SECTION = re.compile(r"^/(?:library|hubs)/sections/([^/]+)(?:/|$)")
_RE_PLEX_META = re.compile(r"^/library/metadata/(\d+)(?:/|$|\?)")
_RE_PLEX_PART = re.compile(r"^/library/parts/(\d+)(?:/|$)")
_RE_PLEX_TRANSCODE = re.compile(r"^/(?:video|audio|music)/:/transcode/universal/")
_PLEX_FILTER_PATHS = {"/hubs", "/hubs/search", "/hubs/home/continueWatching", "/hubs/continueWatching",
                      "/hubs/home/onDeck", "/hubs/home/recentlyAdded", "/library/onDeck", "/library/recentlyAdded"}
_PLEX_PINGS = {"/:/timeline", "/:/scrobble", "/:/unscrobble", "/:/progress"}   # (progress: 텔레그램 사본으로 볼 때 본 위치만 남기기)


def _remember_sections(cache, sid, data):
    """Plex JSON 응답 안 항목들의 섹션을 기억하고, 허락 여부 판단 없이 그대로 둔다."""
    if len(cache) > _PLEX_SECTIONS_MAX:
        cache.clear()
    mc = data.get("MediaContainer") if isinstance(data, dict) else None
    if not isinstance(mc, dict):
        return
    for m in _plex_items(mc):
        sec = m.get("librarySectionID", mc.get("librarySectionID"))
        if sec is not None:
            _remember_item(cache, sid, m, str(sec))


def _plex_items(mc):
    for m in mc.get("Metadata") or []:
        if isinstance(m, dict):
            yield m
    for hub in mc.get("Hub") or []:
        for m in (hub.get("Metadata") or []) if isinstance(hub, dict) else []:
            if isinstance(m, dict):
                yield m


def _remember_item(cache, sid, m, sec):
    for k in ("ratingKey", "parentRatingKey", "grandparentRatingKey"):
        if m.get(k) is not None:
            cache[(sid, "rk", str(m[k]))] = sec
    for media in m.get("Media") or []:
        for part in media.get("Part") or []:
            if part.get("id") is not None:
                cache[(sid, "part", str(part["id"]))] = sec
            for st in part.get("Stream") or []:
                if st.get("id") is not None:
                    cache[(sid, "stream", str(st["id"]))] = sec
    deck = (m.get("OnDeck") or {}).get("Metadata")
    if isinstance(deck, dict):
        _remember_item(cache, sid, deck, sec)


def filter_plex_json(data, allowed, sections_list=False):
    """허락된 섹션 항목만 남긴다. 섹션을 알 수 없는 항목도 뺀다."""
    mc = data.get("MediaContainer") if isinstance(data, dict) else None
    if not isinstance(mc, dict):
        return data
    if sections_list:
        mc["Directory"] = [d for d in mc.get("Directory") or [] if str(d.get("key")) in allowed]
        mc["size"] = len(mc["Directory"])
        return data
    default = mc.get("librarySectionID")

    def ok(m):
        sec = m.get("librarySectionID", default)
        return sec is not None and str(sec) in allowed

    if "Metadata" in mc:
        mc["Metadata"] = [m for m in mc.get("Metadata") or [] if isinstance(m, dict) and ok(m)]
    if "Hub" in mc:
        hubs = []
        for hub in mc.get("Hub") or []:
            if not isinstance(hub, dict):
                continue
            if "Metadata" in hub:
                hub["Metadata"] = [m for m in hub.get("Metadata") or [] if isinstance(m, dict) and ok(m)]
                hub["size"] = len(hub["Metadata"])
                if not hub["Metadata"]:
                    continue
            elif str(hub.get("librarySectionID", "")) not in allowed:
                continue
            hubs.append(hub)
        mc["Hub"] = hubs
    return data


async def _plex_rk_section(request, cfg, src, rk):
    cache = request.app[PLEX_SECTIONS]
    hit = cache.get((src["id"], "rk", rk))
    if hit is not None:
        return hit
    try:
        async with request.app[HTTP].get(
                f"{src['url']}/library/metadata/{rk}",
                headers={**plex_headers(cfg, src.get("token")), "Accept": "application/json"},
                ssl=None if src.get("verify_ssl", True) else False, timeout=ClientTimeout(total=20)) as r:
            if r.status >= 400:
                return None
            data = await r.json(content_type=None)
    except Exception:
        return None
    _remember_sections(cache, src["id"], data)
    return cache.get((src["id"], "rk", rk))


def _rk_from(value):
    m = _RE_PLEX_META.match(value or "")
    if m:
        return m.group(1)
    return value if (value or "").isdigit() else None


async def _plex_restricted(request, cfg, src, allowed):
    sid = src["id"]
    path = "/" + request.match_info["tail"]
    q = request.query
    cache = request.app[PLEX_SECTIONS]
    denied = _json_error(403, "볼 수 없는 라이브러리입니다.")
    filtered, sections_list = False, False

    async def rk_ok(rk):
        return rk is not None and await _plex_rk_section(request, cfg, src, rk) in allowed

    if path == "/library/sections":
        filtered = sections_list = True
    elif _RE_PLEX_SECTION.match(path):
        if _RE_PLEX_SECTION.match(path).group(1) not in allowed:
            return denied
        filtered = True
    elif _RE_PLEX_META.match(path):
        if not await rk_ok(_RE_PLEX_META.match(path).group(1)):
            return denied
        filtered = True
    elif _RE_PLEX_PART.match(path):
        if cache.get((sid, "part", _RE_PLEX_PART.match(path).group(1))) not in allowed:
            return denied
        if _RE_PLEX_PART_FILE.match(path):
            cached = await _plex_part_cached(request, cfg, src)
            if cached is not None:
                return cached
    elif path in _PLEX_FILTER_PATHS:
        filtered = True
    elif path == "/photo/:/transcode":
        url = q.get("url", "")
        if not url.startswith(("http://", "https://")) and not await rk_ok(_rk_from(url)):
            return denied
    elif _RE_PLEX_TRANSCODE.match(path):
        # 시작/결정 요청에는 path=/library/metadata/{rk}, 그 뒤 세션 조각 요청은 추측할 수 없는 세션 id
        if "path" in q and not await rk_ok(_rk_from(q["path"])):
            return denied
    elif path in _PLEX_PINGS:
        if not await rk_ok(_rk_from(q.get("ratingKey") or q.get("key"))):
            return denied
    else:
        return denied

    upstream = await _plex_upstream(request, cfg, src, accept="application/json" if filtered else None)
    if isinstance(upstream, web.Response):
        return upstream
    try:
        if not filtered or upstream.status >= 400 or "json" not in upstream.headers.get("Content-Type", ""):
            return await _pipe_response(request, upstream)
        raw = await upstream.content.read(TEXT_MAX_BYTES)
        try:
            data = json.loads(raw)
        except ValueError:
            return _json_error(502, "Plex 응답을 읽을 수 없습니다.")
        _remember_sections(cache, sid, data)
        return web.json_response(filter_plex_json(data, allowed, sections_list),
                                 headers={"Cache-Control": "no-store"})
    finally:
        upstream.release()


async def plex_subtitle(request):
    """Plex 외부 자막 파일(/library/streams/{id})을 받아 WebVTT로 바꿔 준다 (<track>용).

    ?path=/library/streams/123&codec=srt  - codec은 Plex가 알려준 형식(없으면 내용으로 판단)
    """
    cfg = config_store.load()
    src = config_store.get_source(cfg, request.match_info["sid"])
    if not src or src.get("type") != "plex":
        return _json_error(404, "Plex 소스를 찾을 수 없습니다.")
    path = request.query.get("path", "")
    # 아무 Plex 경로나 받아오는 통로가 되지 않게 자막 스트림 경로만 허용
    if not path.startswith("/library/streams/") or ".." in path:
        return _json_error(400, "자막 스트림 경로가 아닙니다.")
    require_source(request, src["id"])
    allowed = auth.allowed_libraries(request.get("user"), src["id"])
    stream_id = path[len("/library/streams/"):].split("/")[0].split(".")[0]
    if allowed is not None and request.app[PLEX_SECTIONS].get((src["id"], "stream", stream_id)) not in allowed:
        return _json_error(403, "볼 수 없는 라이브러리입니다.")
    try:
        async with request.app[HTTP].get(
                f"{src['url']}{path}", headers=plex_headers(cfg, src.get("token")),
                ssl=None if src.get("verify_ssl", True) else False,
                timeout=ClientTimeout(total=30)) as r:
            if r.status >= 400:
                return _json_error(502, f"Plex 자막 받기 실패 (HTTP {r.status})")
            data = await r.content.read(20 * 1024 * 1024)
    except Exception as e:
        return _json_error(502, f"Plex 서버 연결 실패: {type(e).__name__}: {e}")
    vtt = subtitles.to_vtt(data, request.query.get("codec", ""))
    return web.Response(text=vtt, content_type="text/vtt", charset="utf-8",
                        headers={"Cache-Control": "private, max-age=3600"})


_PLEX_USER_PUT = re.compile(r"^/api/plex/[^/]+/library/parts/\d+$")


def _plex_allowed_for_user(request):
    """일반 사용자는 서버 토큰으로 읽기(GET)만. 쓰기는 재생기가 쓰는 자막 선택 저장(PUT parts)뿐."""
    if request.method in ("GET", "HEAD"):
        return True
    return request.method == "PUT" and bool(_PLEX_USER_PUT.match(request.path))


@admin_only
async def plex_pin_create(request):
    cfg = config_store.load()
    async with request.app[HTTP].post("https://plex.tv/api/v2/pins?strong=true",
                                        headers={**plex_headers(cfg), "Accept": "application/json"}) as r:
        if r.status >= 400:
            return _json_error(502, f"plex.tv PIN 발급 실패 (HTTP {r.status})")
        pin = await r.json()
    auth_url = "https://app.plex.tv/auth#?" + urlencode({
        "clientID": cfg["client_id"], "code": pin["code"],
        "context[device][product]": PRODUCT,
    })
    return web.json_response({"success": True, "id": pin["id"], "auth_url": auth_url})


@admin_only
async def plex_pin_check(request):
    """PIN이 승인됐으면 계정 토큰으로 서버 목록(각 서버 접속 주소 + 서버용 토큰)을 돌려준다."""
    cfg = config_store.load()
    http = request.app[HTTP]
    hdrs = {**plex_headers(cfg), "Accept": "application/json"}
    async with http.get(f"https://plex.tv/api/v2/pins/{int(request.match_info['pin_id'])}", headers=hdrs) as r:
        if r.status >= 400:
            return _json_error(502, f"PIN 확인 실패 (HTTP {r.status})")
        pin = await r.json()
    token = pin.get("authToken")
    if not token:
        return web.json_response({"success": True, "done": False})

    async with http.get("https://plex.tv/api/v2/resources?includeHttps=1&includeRelay=1",
                        headers={**hdrs, "X-Plex-Token": token}) as r:
        resources = await r.json() if r.status < 400 else []
    servers = []
    for res in resources:
        if "server" not in (res.get("provides") or ""):
            continue
        conns = sorted(res.get("connections") or [],
                       key=lambda c: (c.get("relay", False), not c.get("local", False)))
        servers.append({
            "name": res.get("name"),
            "token": res.get("accessToken") or token,
            "owned": res.get("owned", False),
            "connections": [{"uri": c.get("uri"), "local": c.get("local", False),
                             "relay": c.get("relay", False)} for c in conns],
        })
    return web.json_response({"success": True, "done": True, "servers": servers})


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------
def _telegram(request):
    """설정의 텔레그램 소스에 맞는 연결 객체. API ID/Hash가 바뀌었으면 새로 만든다."""
    src = config_store.get_source(config_store.load(), request.match_info["sid"])
    if not src or src.get("type") != "telegram":
        raise web.HTTPNotFound(text="텔레그램 소스를 찾을 수 없습니다.")
    require_source(request, src["id"])
    return _tg_source(request.app, src)


def _tg_forget_channel(sid, channel, reason):
    """들어갈 수 없게 된 텔레그램 채널(나갔음·비공개·차단)을 설정에서 뺀다 -> 사이드바·홈에서 사라지고 뒤 작업도 멈춘다"""
    cfg = config_store.load()
    src = config_store.get_source(cfg, sid)
    if not src or src.get("type") != "telegram":
        return
    gone = [c for c in src.get("channels") or [] if int(c["id"]) == int(channel)]
    if not gone:
        return
    src["channels"] = [c for c in src["channels"] if int(c["id"]) != int(channel)]
    config_store.save(cfg)
    log.warning("텔레그램 소스 %s: 채널 '%s'(%s)에 더 이상 들어갈 수 없어 설정에서 뺐습니다 (%s). "
                "다시 들어가면 설정 > 소스 > 텔레그램에서 다시 체크하세요.", src.get("name"), gone[0].get("title"), channel, reason)


def _tg_source(app, src):
    pool = app[TELEGRAM]
    tg = pool.get(src["id"])
    if tg is None or not tg.matches(src):
        if tg is not None:
            asyncio.ensure_future(tg.close())
        tg = pool[src["id"]] = telegram_src.TelegramSource(src)
        tg.on_lost = _tg_forget_channel
    tg.set_channels(src)
    tg.phone = tg.phone if tg._code_hash else str(src.get("phone") or "").strip()
    return tg


def telegram_api(handler):
    """TgError는 화면에 그대로, FloodWait는 몇 초 기다리라고, 나머지는 502로."""
    async def wrapped(request):
        try:
            return await handler(request, _telegram(request))
        except web.HTTPException:
            raise
        except telegram_src.TgError as e:
            return _json_error(400, str(e))
        except Exception as e:
            if type(e).__name__ == "FloodWaitError":
                return _json_error(429, f"텔레그램 요청 제한에 걸렸습니다. {getattr(e, 'seconds', '?')}초 뒤에 다시 시도하세요.")
            log.exception("telegram 요청 실패")
            return _json_error(502, f"텔레그램 처리 실패: {type(e).__name__}: {e}")
    return wrapped


async def _json_body(request):
    try:
        body = await request.json()
    except ValueError:
        body = {}
    return body if isinstance(body, dict) else {}


@admin_only
@telegram_api
async def tg_status(request, tg):
    return web.json_response({"success": True, **await tg.status()})


@admin_only
@telegram_api
async def tg_code(request, tg):
    body = await _json_body(request)
    return web.json_response({"success": True, **await tg.send_code(str(body.get("phone") or ""))})


@admin_only
@telegram_api
async def tg_sign_in(request, tg):
    body = await _json_body(request)
    return web.json_response({"success": True, **await tg.sign_in(str(body.get("code") or ""), str(body.get("password") or ""))})


@admin_only
@telegram_api
async def tg_logout(request, tg):
    await tg.logout()
    return web.json_response({"success": True, "authorized": False})


@admin_only
@telegram_api
async def tg_channels(request, tg):
    return web.json_response({"success": True, "channels": await tg.list_channels()})


def _int_arg(request, name, default=0, lo=0, hi=10 ** 12):
    try:
        return max(lo, min(hi, int(request.query.get(name, default))))
    except (TypeError, ValueError):
        return default


def _user_channels(request, tg):
    """설정에서 고른 채널 중 이 사용자가 볼 수 있는 것 (관리자/제한 없음이면 전부)."""
    allowed = auth.allowed_libraries(request.get("user"), tg.sid)
    return [c for c in tg.channels if allowed is None or str(c) in allowed]


def _listed_channels(request, tg):
    """홈·검색에 보일 채널: 이 사용자가 볼 수 있는 것 중 숨기지 않은 것 (숨긴 채널은 재생할 곳 고르기에만)"""
    hidden = getattr(tg, "hidden", set())
    return [c for c in _user_channels(request, tg) if c not in hidden]


@telegram_api
async def tg_videos(request, tg):
    channel = request.query.get("channel")
    mine = _user_channels(request, tg)
    if channel and channel.lstrip("-").isdigit():
        channels = [int(channel)] if int(channel) in mine else []
    else:
        channels = _listed_channels(request, tg)   # (여러 채널 찾기·목록: 숨긴 채널은 빼고)
    data = await tg.videos(channels, offset=_int_arg(request, "offset"), limit=_int_arg(request, "limit", 40, 1, 200),
                           q=request.query.get("q", "").strip(), sort=request.query.get("sort", "latest"),
                           user=username(request), kind=request.query.get("kind", ""),
                           group=request.query.get("group") == "1")
    return web.json_response({"success": True, **data})


# ---------------------------------------------------------------------------
# MP4로 바꿔 두고 원본처럼 틀기 (mp4cache) - HLS 서버 변환 대신. 아이패드 Safari에서 HLS가 끊기던 문제
#   POST /api/mp4/plex/{sid}  {id: Plex 항목 번호, safari}       -> 작업 {key, state, progress, left, url} 또는 {mode: null}
#   POST /api/mp4/tg/{sid}/{channel}/{msg}  {safari}             -> 위와 같음 (텔레그램 영상)
#   GET  /api/mp4/job/{key}                                      -> 진행
#   GET  /api/mp4/file/{key}.mp4                                 -> 다 만든 MP4 (Range)
# ---------------------------------------------------------------------------
# 클라우드 직접 재생 (Plex MP4 -> 구글 드라이브 임시 폴더 복사본을 브라우저가 바로)
# ---------------------------------------------------------------------------
async def cloud_play_info(request):
    """GET /api/cloud-play -> {enabled} (Plex 재생 고르기 창에 '클라우드 직접 재생'을 넣을지)"""
    s = cloudplay.load_settings()
    on = bool(s["enabled"] and s["temp_dir"])
    # why: 꺼져 있는 이유 (재생할 곳 고르기 창에 '드라이브에서 바로 재생이 안 되는 이유'로 보여 줌)
    why = "" if on else ("설정 > 캐시 > 클라우드 직접 재생이 꺼져 있음" if not s["enabled"]
                         else "설정 > 캐시 > 클라우드 직접 재생의 임시 폴더가 비어 있음")
    # ios: 아이패드·아이폰에서도 (서비스 워커 없이 /api/cloud-play/go/ 로) 드라이브에서 바로 재생하는지
    return web.json_response({"success": True, "enabled": on, "why": why, "ios": on and s.get("ios_mode", "off") != "off"})


def _cloud_play_url(s, key, body):
    """재생기가 열 주소: 보통은 서비스 워커가 가로채는 주소, 아이패드·아이폰(direct)이면 이 서버가 구글로 넘겨 주는 주소"""
    if body.get("direct") and s.get("ios_mode", "off") != "off":
        return f"/api/cloud-play/go/{key}"
    return f"/api/cloud-play/sw/{key}"


async def cloud_play_prepare(request):
    """POST /api/cloud-play/{sid} {id} -> 원본을 임시 폴더로 복사하고 {url: /api/cloud-play/go/<키>}
    {id, check: true}면 복사하지 않고 될지만 본다 -> {ok: true} 또는 오류(이유) - 재생할 곳 고르기 창에 이유를 보여 주려고"""
    s = cloudplay.load_settings()
    if not (s["enabled"] and s["temp_dir"]):
        return _json_error(404, "클라우드 직접 재생이 꺼져 있습니다.")
    body = await _json_body(request)
    cfg = config_store.load()
    src = config_store.get_source(cfg, request.match_info["sid"])
    if not src or src.get("type") != "plex":
        return _json_error(404, "Plex 소스를 찾을 수 없습니다.")
    require_source(request, src["id"])
    rid = str(body.get("id") or "")
    if not rid.isdigit():
        return _json_error(400, "Plex 항목 번호가 필요합니다.")
    data = await _plex_json(request.app, cfg, src, f"/library/metadata/{rid}")
    m = ((data.get("MediaContainer") or {}).get("Metadata") or [None])[0]
    allowed = auth.allowed_libraries(request.get("user"), src["id"])
    if not m or (allowed is not None and str(m.get("librarySectionID") or "") not in allowed):
        return _json_error(404, "볼 수 없는 항목입니다.")
    media = (m.get("Media") or [{}])[0]
    part = (media.get("Part") or [{}])[0]
    if body.get("aac"):   # 브라우저가 소리(EAC3 등)를 못 냄 -> 소리를 AAC로 바꾼 MP4를 만들어 올린 것으로
        return await _cloud_play_aac(request, s, src, m, media, part, bool(body.get("check")), body)
    path = str(part.get("file") or "")
    if not cloudplay.cloud_ok(path, part.get("container") or media.get("container"), media.get("videoCodec")):
        return _json_error(400, "MP4 또는 H.264 영상의 MKV만 클라우드에서 바로 재생할 수 있습니다.")
    remote = cloudplay.to_remote(path, s)
    if not remote:
        return _json_error(400, f"이 파일의 드라이브 위치를 모릅니다 ({os.path.dirname(path)}) - 설정 > 캐시 > 클라우드 직접 재생의 경로 대응에 적어 주세요.")
    if body.get("check"):
        # 고르는 동안 미리 복사 (드라이브 안의 복사라 집 회선은 안 씀 - 안 고르면 보관 시간 뒤 정리)
        if body.get("prefetch"):
            cloudplay.CLOUD.prefetch(s, remote, part.get("size") or 0, src["id"])
        return web.json_response({"success": True, "ok": True})
    # 두 곳에: 드라이브 임시 폴더(아래 복사) + (켜 두면) 이 서버의 rclone 캐시 - 드라이브 쪽이 안 돼도 캐시는 채운다
    cloudplay.CLOUD.warm_local(s, path, part.get("size") or 0)
    try:
        key = await cloudplay.CLOUD.prepare(s, remote, part.get("size") or 0, path)
        await cloudplay.CLOUD.auth_for(s, key)   # 토큰을 미리 받아 둔다 (못 받으면 여기서 알림)
    except cloudplay.CloudPending as e:   # 이 서버를 거쳐 올리는 중 - 이번엔 Plex로
        return web.json_response({"success": False, "pending": True, "error": str(e)}, status=409)
    except cloudplay.CloudError as e:
        return _json_error(502, str(e))
    cloudplay.CLOUD.copies[key]["sid"] = src["id"]
    # 재생기는 이 주소를 연다 -> 브라우저의 서비스 워커(sw.js)가 가로채 토큰을 헤더로 붙여 구글에서 바로 받는다
    # (토큰을 주소에 붙이면 구글이 "automated queries"로 403 - 2026-11 zeeps에서 확인)
    return web.json_response({"success": True, "url": _cloud_play_url(s, key, body)})


_PLEX_PROBES = collections.OrderedDict()   # MP4 키(파일·크기·수정 시각) -> ffprobe 결과
_PLEX_PROBES_MAX = 2000


async def _plex_probe(key, url):
    """Plex 원본의 형식 확인 (ffprobe). 원격(rclone) 파일은 머리를 읽는 데만 몇 초~수십 초가 걸려 [재생]이 그만큼 늦어진다 ->
    한 번 본 파일은 기억해 둔다 (키에 크기·수정 시각이 들어 있어 파일이 바뀌면 다시 본다). 실패는 기억하지 않는다."""
    if key in _PLEX_PROBES:
        _PLEX_PROBES.move_to_end(key)
        return _PLEX_PROBES[key]
    t0 = time.monotonic()
    info = await transcode.probe(url)
    if time.monotonic() - t0 > 3:
        log.info("Plex 원본 형식 확인에 %.1f초 걸림 (다음부터는 기억한 것으로)", time.monotonic() - t0)
    _PLEX_PROBES[key] = info
    while len(_PLEX_PROBES) > _PLEX_PROBES_MAX:
        _PLEX_PROBES.popitem(last=False)
    return info


def _plex_mp4_key(src, m, part):
    """Plex 항목을 MP4로 바꾼 파일의 키 (mp4_plex와 같은 값 - 재생하며 만든 MP4를 드라이브 올리기에도 그대로 쓴다)"""
    return mp4cache.make_key("plex", src["id"], part.get("id") or part["key"], part.get("size") or 0,
                             part.get("updatedAt") or m.get("updatedAt") or "")


async def _cloud_play_aac(request, s, src, m, media, part, check, body=None):
    """소리를 브라우저가 못 내는 H.264 영상(EAC3 MKV 등): 영상은 그대로, 소리만 AAC로 바꾼 MP4(재생용 MP4 캐시와 같은 파일)를
    이 서버에서 만들어 드라이브 임시 폴더로 올린다. 올라가 있으면 재생 주소, 아니면 409(만드는·올리는 중 - 이번엔 Plex로).
    check면 될지만 -> {ok, ready}. (집 회선으로 한 번 올림 - 원본 복사와 달리 드라이브 위치를 몰라도 됨)"""
    if not transcode.available():
        return _json_error(400, "서버에 ffmpeg가 없어 소리를 AAC로 바꿀 수 없습니다.")
    if str(media.get("videoCodec") or "").lower() != "h264":
        return _json_error(400, "영상이 H.264일 때만 소리를 AAC로 바꿔 드라이브에서 바로 재생할 수 있습니다.")
    if not part.get("key"):
        return _json_error(404, "Plex 항목에 파일이 없습니다.")
    size_gb = int(part.get("size") or 0) / 1024 ** 3
    if size_gb > mp4cache.max_source_gb():
        return _json_error(400, f"파일이 커서({size_gb:.1f}GB) MP4로 만들지 않음 (설정 > 캐시의 MP4 원본 크기 한도)")
    mkey = _plex_mp4_key(src, m, part)
    ckey = cloudplay.CloudPlay.key_of(f"aac:{mkey}", part.get("size") or 0)
    if await cloudplay.CLOUD.ready(s, ckey, quick=check):
        if check:
            return web.json_response({"success": True, "ok": True, "ready": True})
    elif check:
        return web.json_response({"success": True, "ok": True, "ready": False})
    else:
        url = f"{src['url']}{part['key']}?X-Plex-Token={quote(str(src.get('token') or ''))}"
        j = mp4cache.job(mkey)
        if j is None or j.state == "error":
            try:
                info = await _plex_probe(mkey, url)
            except Exception as e:  # noqa: BLE001
                return _json_error(502, f"형식 확인 실패: {e}"[:200])
            mode, copy_audio = mp4cache.mode_from_decision(transcode.decide(info))
            if mode not in ("remux", "audio"):
                return _json_error(400, "다시 압축해야 하는 형식이라 드라이브용 MP4를 만들지 않습니다.")
            j = await mp4cache.ensure(mkey, url, mode, (m.get("duration") or media.get("duration") or 0) / 1000, copy_audio)

        async def wait():
            while j.state == "running":
                await asyncio.sleep(2)
            return j.state == "done"
        name = os.path.basename(str(part.get("file") or "")) or m.get("title") or mkey
        pct = j.public()["progress"]
        note = f"{name} - 소리를 AAC로 바꾼 MP4" + (f" (만드는 중 {int(pct * 100)}%)" if j.state == "running" else "")
        try:
            await cloudplay.CLOUD.prepare_file(s, ckey, mp4cache.path_of(mkey), name, wait=None if j.state == "done" else wait, note=note)
        except cloudplay.CloudPending as e:
            return web.json_response({"success": False, "pending": True, "error": str(e)}, status=409)
        except cloudplay.CloudError as e:
            return _json_error(502, str(e))
    try:
        await cloudplay.CLOUD.auth_for(s, ckey)
    except cloudplay.CloudError as e:
        return _json_error(502, str(e))
    cloudplay.CLOUD.copies[ckey]["sid"] = src["id"]
    return web.json_response({"success": True, "url": _cloud_play_url(s, ckey, body or {})})


async def cloud_play_sw(request):
    """GET /api/cloud-play/sw/{key} - 서비스 워커가 가로채는 주소. 여기까지 왔으면 서비스 워커가 없는 것 -> 재생기가 Plex로"""
    return _json_error(409, "이 브라우저에서 서비스 워커가 동작하지 않아 드라이브에서 바로 재생할 수 없습니다 (새로고침 후 다시).")


async def cloud_play_go(request):
    """GET /api/cloud-play/go/{key} - 아이패드·아이폰: 구글 주소로 넘긴다 (범위 요청마다 - 토큰이 만료되면 새 토큰으로).
    영상은 이 서버를 거치지 않는다. 못 하면 502 -> 재생기가 보던 자리에서 Plex로"""
    key = request.match_info["key"]
    c = cloudplay.CLOUD.copies.get(key)
    if not c:
        return _json_error(404, "복사본이 없습니다 (정리됐거나 서버가 다시 시작됨). 다시 재생해 주세요.")
    require_source(request, c.get("sid") or "")
    s = cloudplay.load_settings()
    if s.get("ios_mode", "off") == "off":
        return _json_error(409, "아이패드·아이폰 재생 방식이 꺼져 있습니다.")
    try:
        url = await cloudplay.CLOUD.direct_url(s, key)
    except cloudplay.CloudError as e:
        return _json_error(502, str(e))
    raise web.HTTPFound(url, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


async def cloud_play_auth(request):
    """GET /api/cloud-play/auth/{key} -> {url, token, size, type, expires_in} (서비스 워커가 헤더로 붙여 구글에서 받는다)"""
    key = request.match_info["key"]
    c = cloudplay.CLOUD.copies.get(key)
    if not c:
        return _json_error(404, "복사본이 없습니다 (정리됐거나 서버가 다시 시작됨). 다시 재생해 주세요.")
    require_source(request, c.get("sid") or "")
    try:
        info = await cloudplay.CLOUD.auth_for(cloudplay.load_settings(), key)
    except cloudplay.CloudError as e:
        return _json_error(502, str(e))
    return web.json_response({"success": True, **info}, headers={"Cache-Control": "no-store"})


@admin_only
async def admin_cloud_play_get(request):
    s = cloudplay.load_settings()
    remotes, note = await cloudplay.CLOUD.list_remotes(s)
    mounts = [{**m, "remote": cloudplay.clean_remote(m.get("remote"))} for m in folder_watch.rclone_mounts()]
    s = {**s, "api_key": "", "has_api_key": bool(s.get("api_key"))}   # (API 키는 화면으로 안 보냄 - 비워 두고 저장하면 그대로)
    return web.json_response({"success": True, "settings": s, "mounts": mounts, "copies": len(cloudplay.CLOUD.copies),
                              "config_detected": folder_watch.rclone_config(),
                              "config_candidates": await asyncio.to_thread(cloudplay.config_candidates),
                              "remotes": remotes, "remotes_note": note, "warm": cloudplay.CLOUD.warm_status(),
                              "uploads": cloudplay.CLOUD.upload_status()})


@admin_only
async def admin_cloud_play_put(request):
    body = await _json_body(request)
    cfg = config_store.load()
    try:
        if isinstance(body, dict) and not str(body.get("api_key") or "").strip():
            body = {**body, "api_key": (cfg.get("cloud_play") or {}).get("api_key", "")}
        cfg["cloud_play"] = cloudplay.clean_settings(body)
    except ValueError as e:
        return _json_error(400, str(e))
    conf = cfg["cloud_play"]["rclone_config"]
    if conf and not os.path.isfile(conf):
        return _json_error(400, f"rclone.conf가 없습니다 (이 서버에서 본 경로로): {conf}")
    config_store.save(cfg)
    return await admin_cloud_play_get(request)


@admin_only
async def admin_cloud_play_test(request):
    body = await _json_body(request)
    if not str(body.get("api_key") or "").strip():   # (화면은 저장된 API 키를 모름 - 비어 있으면 저장된 것으로)
        body = {**body, "api_key": cloudplay.load_settings().get("api_key", "")}
    try:
        s = cloudplay.clean_settings({**body, "enabled": False})
    except ValueError as e:
        return _json_error(400, str(e))
    steps = await cloudplay.CLOUD.test(s, request.app[HTTP])
    return web.json_response({"success": True, "steps": [{"step": a, "ok": b, "note": c} for a, b, c in steps]})


# ---------------------------------------------------------------------------
def _mp4_reply(job, size_gb=0.0):
    return web.json_response({"success": True, **job.public(), "size_gb": round(size_gb, 2)})


async def mp4_plex(request):
    if not transcode.available():
        return _json_error(501, "서버에 ffmpeg가 없습니다.")
    body = await _json_body(request)
    cfg = config_store.load()
    src = config_store.get_source(cfg, request.match_info["sid"])
    if not src or src.get("type") != "plex":
        return _json_error(404, "Plex 소스를 찾을 수 없습니다.")
    require_source(request, src["id"])
    if not config_store.clean_general(cfg.get("general"))["plex_mp4"]:   # 설정 > 공통에서 끔 -> 예전처럼 Plex 원본/HLS
        return web.json_response({"success": True, "mode": None, "reason": "설정에서 Plex MP4 변환을 껐음"})
    rid = str(body.get("id") or "")
    if not rid.isdigit():
        return _json_error(400, "Plex 항목 번호가 필요합니다.")
    data = await _plex_json(request.app, cfg, src, f"/library/metadata/{rid}")
    m = ((data.get("MediaContainer") or {}).get("Metadata") or [None])[0]
    allowed = auth.allowed_libraries(request.get("user"), src["id"])
    if not m or (allowed is not None and str(m.get("librarySectionID") or "") not in allowed):
        return _json_error(404, "볼 수 없는 항목입니다.")
    media = (m.get("Media") or [{}])[0]
    part = (media.get("Part") or [{}])[0]
    if not part.get("key"):
        return _json_error(404, "Plex 항목에 파일이 없습니다.")
    size_gb = int(part.get("size") or 0) / 1024 ** 3
    if size_gb > mp4cache.max_source_gb():
        return web.json_response({"success": True, "mode": None, "reason": f"파일이 커서({size_gb:.1f}GB) MP4로 만들지 않음"})
    url = f"{src['url']}{part['key']}?X-Plex-Token={quote(str(src.get('token') or ''))}"
    key = _plex_mp4_key(src, m, part)
    job = _mp4_existing(key, body)
    if job is None:
        try:
            info = await _plex_probe(key, url)
        except Exception as e:  # noqa: BLE001
            return web.json_response({"success": True, "mode": None, "reason": f"형식 확인 실패: {e}"[:200]})
        decision = transcode.decide(info)
        mode, copy_audio = _mp4_mode(decision, body)
        if not mode:
            return web.json_response({"success": True, "mode": None, "reason": "다시 압축해야 하는 형식"})
        key = mp4cache.variant_key(key, mp4cache.job_variant(decision, mode, copy_audio, bool(body.get("safari"))))
        job = await mp4cache.ensure(key, url, mode, (m.get("duration") or media.get("duration") or 0) / 1000, copy_audio)
    return _mp4_reply(job, size_gb)


def _mp4_mode(decision, body):
    return mp4cache.mode_from_decision(decision, bool(body.get("safari")), bool(body.get("hevc")), bool(body.get("hevc10")))


def _mp4_existing(key, body):
    """이 브라우저가 쓸 수 있는 이미 만든(또는 만드는 중인) MP4 - 없거나 실패했으면 None"""
    for k in mp4cache.lookup_keys(key, bool(body.get("safari")), bool(body.get("hevc")), bool(body.get("hevc10"))):
        j = mp4cache.job(k)
        if j is not None and j.state != "error":
            return j
    return None


@telegram_api
async def mp4_tg(request, tg):
    if not transcode.available():
        return _json_error(501, "서버에 ffmpeg가 없습니다.")
    channel, msg = _ids(request, tg)
    row = telegram_src.get_video(tg.sid, channel, msg)
    if not row:
        return _json_error(404, "색인에 없는 영상입니다.")
    body = await _json_body(request)
    size_gb = int(row.get("size") or 0) / 1024 ** 3
    if size_gb > mp4cache.max_source_gb():
        return web.json_response({"success": True, "mode": None, "reason": f"파일이 커서({size_gb:.1f}GB) MP4로 만들지 않음"})
    key = mp4cache.make_key("tg", tg.sid, channel, msg, row.get("size") or 0)
    job = _mp4_existing(key, body)
    if job is None:
        decision = await _tg_decision(request, tg, channel, msg)
        mode, copy_audio = _mp4_mode(decision, body)
        if not mode:
            return web.json_response({"success": True, "mode": None, "reason": decision.get("reason") or ""})
        key = mp4cache.variant_key(key, mp4cache.job_variant(decision, mode, copy_audio, bool(body.get("safari"))))
        await tg.authorized_client()
        _token, url = _internal_url(request, tg, channel, msg)
        job = await mp4cache.ensure(key, url, mode, float(row.get("duration") or 0), copy_audio)
    return _mp4_reply(job, size_gb)


async def mp4_job(request):
    job = mp4cache.job(request.match_info["key"])
    if not job:
        return _json_error(404, "없는 작업입니다.")
    return web.json_response({"success": True, **job.public()})


async def mp4_file(request):
    try:
        path = mp4cache.path_of(request.match_info["key"])
    except ValueError:
        return web.Response(status=404)
    if not os.path.isfile(path):
        return web.Response(status=404)
    try:
        os.utime(path)
    except OSError:
        pass
    return web.FileResponse(path, headers={"Cache-Control": "private, max-age=3600", "Content-Type": "video/mp4"})


@telegram_api
async def tg_refresh(request, tg):
    """POST /api/tg/{sid}/refresh {channel} - [목록 새로 고침]: 채널의 새 메시지를 지금 받아 색인하고(평소엔 몇 분에 한 번),
    작품 정보(TMDB)가 없는 영상도 뒤에서 찾게 한다. channel이 없으면 볼 수 있는 채널 전부"""
    body = await _json_body(request)
    mine = _user_channels(request, tg)
    ch = str(body.get("channel") or request.query.get("channel") or "")
    channels = [int(ch)] if ch.lstrip("-").isdigit() and int(ch) in mine else ([] if ch else mine)
    if not channels:
        return _json_error(404, "설정에서 고르지 않은 채널입니다.")
    removed = 0
    for c in channels:
        await asyncio.wait_for(tg.sync_latest(c, force=True), 120)
        # 텔레그램에서 지운 메시지도 목록에서 뺀다 (새 메시지만 받아서는 알 수 없음)
        removed += await asyncio.wait_for(tg.prune_deleted(c), 300)
    # 작품 정보(TMDB)가 없는 영상을 지금 찾는다 (예전에 못 찾은 것도 다시) - 다 찾은 뒤 목록을 그리게 기다린다.
    # 예전엔 뒤에서 돌려 놓고 바로 목록을 그려서 새로 고침해도 포스터가 안 붙은 것처럼 보였다
    tmdb_res = {"found": 0, "tried": 0, "left": 0, "missing": [], "error": ""}
    mirror = request.app.get(POSTERS)
    if mirror is not None:
        budget = 50.0 / len(channels)
        for c in channels:
            r = await mirror.fill_channel_tmdb(tg.sid, c, budget=budget)
            for k in ("found", "tried", "left"):
                tmdb_res[k] += r[k]
            tmdb_res["missing"] += r["missing"]
            tmdb_res["error"] = tmdb_res["error"] or r["error"]
    tmdb_res["missing"] = tmdb_res["missing"][:30]
    return web.json_response({"success": True, "channels": channels, "removed": removed, "tmdb": tmdb_res})


@telegram_api
async def tg_random(request, tg):
    """랜덤 재생할 영상 하나. channel(없으면 볼 수 있는 채널 전부), unwatched=1, exclude="채널:메시지,..." """
    channel = request.query.get("channel", "")
    mine = _user_channels(request, tg)
    if channel.lstrip("-").isdigit():
        channels = [int(channel)] if int(channel) in mine else []
    else:
        channels = mine
    exclude = []
    for part in request.query.get("exclude", "").split(",")[:50]:
        c, _, m = part.partition(":")
        if c.lstrip("-").isdigit() and m.isdigit():
            exclude.append((int(c), int(m)))
    item = telegram_src.random_video(tg.sid, channels, user=username(request),
                                     unwatched=request.query.get("unwatched") == "1", exclude=exclude, kinds=tg.kinds)
    return web.json_response({"success": True, "item": item})


# 홈 채널 줄에 보일 것 (채널 종류마다). 정하지 않은 채널은 영상과 책 (사진은 홈에 안 보임)
_HOME_KIND = {"webtoon": "book,doc", "doc": "doc", "video": "video", "image": "video", "music": "audio"}


@telegram_api
async def tg_home(request, tg):
    """홈 줄: 이어보기 + 채널마다 최신 영상 몇 개. 채널들을 동시에, 오래된 쪽 채우기 없이."""
    async def one(ch):
        try:
            data = await tg.videos([ch], limit=12, fill=False, user=username(request),
                                   kind=_HOME_KIND.get(tg.kinds.get(ch, ""), "video,doc"), group=True)
        except telegram_src.TgError:
            raise
        except Exception as e:
            log.warning("telegram 홈 %s 실패: %s", ch, e)
            return None
        return {"channel": ch, "items": data["items"]}

    mine = _listed_channels(request, tg)   # (숨긴 채널은 홈에 안 보임)
    rows = [r for r in await asyncio.gather(*(one(ch) for ch in mine)) if r]
    # 채널이 여럿이면 채널들을 합친 "새로 올라온 영상" 줄도 (사진만 보는 채널은 빼고)
    recent = []
    vid_channels = [c for c in mine if tg.kinds.get(c, "") not in ("image", "webtoon", "doc", "music")]
    if len(vid_channels) > 1:
        recent = (await tg.videos(vid_channels, limit=30, fill=False, user=username(request), kind="video"))["items"]
    return web.json_response({"success": True,
                              "continue": await asyncio.to_thread(telegram_src.continue_watching, tg.sid, mine, user=username(request)),
                              "channels": rows, "recent": recent})


def _ids(request, tg):
    channel, msg = int(request.match_info["channel"]), int(request.match_info["msg"])
    if channel not in _user_channels(request, tg):
        raise web.HTTPNotFound(text="설정에서 고르지 않은 채널입니다.")
    return channel, msg


@telegram_api
async def tg_video(request, tg):
    """?probe=1 이면 어떻게 재생할지(play: direct/remux/audio/transcode)도 같이."""
    channel, msg = _ids(request, tg)
    row = telegram_src.get_video(tg.sid, channel, msg, user=username(request))
    if not row:
        return _json_error(404, "색인에 없는 영상입니다.")
    parts = telegram_src.video_parts(tg.sid, channel, msg, user=username(request))
    if len(parts) > 1 and (request.query.get("probe") or telegram_src.get_joined(tg.sid, channel, parts[0]["msg"]) is not None):
        await tg.authorized_client()
        if await _tg_joined(tg, channel, msg):
            # 크기로 자른 조각 묶음: 첫 조각 하나가 전체 영상 (이어 붙여 보낸다) - 다음 조각으로 넘기지 않는다
            if msg != parts[0]["msg"]:
                msg = parts[0]["msg"]
                row = telegram_src.get_video(tg.sid, channel, msg, user=username(request)) or row
            row = {**row, "joined": len(parts), "title": telegram_src.part_base_title(row["title"]),
                   "size": sum(p["size"] for p in parts), "duration": sum(int(p["duration"] or 0) for p in parts)}
            parts = []
    row = {**row, "parts": parts,
           "subs": telegram_src.video_subs(tg.sid, channel, msg),
           "series": telegram_src.series_of(tg.sid, channel, msg)}
    if request.query.get("probe"):
        await tg.authorized_client()
        row = {**row, "play": await _tg_decision(request, tg, channel, msg)}
    return web.json_response({"success": True, "item": row})


# ----- 작품 정보 (TMDB) -----
META_FRESH_SEC = 30 * 86400      # 찾은 정보는 30일 동안 그대로
META_MISS_SEC = 7 * 86400        # 못 찾았으면 7일 뒤 다시
SEASON_FRESH_SEC = 7 * 86400


def _tmdb_for(request, tg):
    src = config_store.get_source(config_store.load(), tg.sid) or {}
    return tmdb.Tmdb(request.app[HTTP], src.get("tmdb_key", ""))


async def _anilist_meta(request, target):
    """TMDB에서 못 찾은 작품을 AniList(애니) -> 한국어 위키백과(드라마·예능)에서 -> (정보 또는 None, 실패했나).
    실패(요청 제한·연결)는 '못 찾음'으로 적지 않게"""
    return await metasource.fallback(request.app[HTTP], target)


async def _tg_meta(request, tg, target, refresh=False):
    """target(meta_target) -> 저장한 정보 또는 새로 찾은 정보. TMDB에서 못 찾았거나 TMDB 키가 없으면 AniList(애니) -> 위키백과(드라마·예능)"""
    if not target:
        return None
    api = _tmdb_for(request, tg)
    hit = telegram_src.meta_get(tg.sid, target["mkey"])
    if hit and not refresh:
        age = time.time() - (hit["fetched"] or 0)
        if hit["manual"] or (hit["data"] and age < META_FRESH_SEC) or (not hit["data"] and age < META_MISS_SEC):
            return hit["data"]
    if hit and hit["manual"] and not hit["tmdb_id"] and hit["data"]:   # 직접 고른 AniList 정보 등은 그대로
        return hit["data"]
    tmdb_id, data = (hit["tmdb_id"] if hit and hit["manual"] else None), None
    if api.key:
        tmdb_id = tmdb_id or await api.find(target["kind"], target["titles"], target["year"])
        data = await api.details(target["kind"], tmdb_id) if tmdb_id else None
    if not data:
        data, failed = await _anilist_meta(request, target)
        tmdb_id = None
        if failed:   # AniList에 못 물어봄 - 못 찾은 것으로 적지 않고 다음에 다시
            return hit["data"] if hit else None
    telegram_src.meta_put(tg.sid, target["mkey"], target["kind"], tmdb_id, data, manual=bool(hit and hit["manual"]))
    return data


async def _tg_seasons(request, tg, meta, seasons):
    """{시즌: {회차: 정보}} - TV 작품의 고른 시즌들"""
    out = {}
    if not meta or meta.get("kind") != "tv" or not meta.get("id"):   # (AniList 정보는 TMDB 번호가 없어 회차 정보 없음)
        return out
    api = _tmdb_for(request, tg)
    for s in sorted({int(x) for x in seasons if x is not None}):
        data, fetched = telegram_src.season_get(meta["id"], s)
        if data is None or time.time() - fetched > SEASON_FRESH_SEC:
            try:
                data = await api.season(meta["id"], s)
            except tmdb.TmdbError:
                data = data or {}
            telegram_src.season_put(meta["id"], s, data)
        out[str(s)] = data
    return out


async def _match_aired(request, tg, meta, aired):
    """방송일(파일 이름의 241124)로 TMDB 회차 찾기 -> (시즌, 회차) 또는 None. 장수 예능은 TMDB가 해마다 시즌을 나눠 두어
    파일의 회차 번호(E730)와 맞지 않는다 - 방송일은 맞다. 시즌 회차 목록은 저장해 두고 다시 쓴다 (최근 시즌부터, 40개까지)"""
    if not aired or not meta or meta.get("kind") != "tv" or not meta.get("id"):
        return None
    api = _tmdb_for(request, tg)
    seasons = sorted({int(s) for s in meta.get("seasons") or [] if s is not None}, key=lambda s: (s == 0, -s))[:40]
    for s in seasons:
        data, fetched = telegram_src.season_get(meta["id"], s)
        if data is None or time.time() - fetched > SEASON_FRESH_SEC:
            if not api.key:
                continue
            try:
                data = await api.season(meta["id"], s)
            except tmdb.TmdbError:
                data = data or {}
            telegram_src.season_put(meta["id"], s, data)
        for ep, info in (data or {}).items():
            if str((info or {}).get("air_date") or "") == aired:
                return s, int(ep)
        dates = [str((i or {}).get("air_date") or "") for i in (data or {}).values() if (i or {}).get("air_date")]
        if dates and max(dates) < aired[:4]:   # 이 시즌(과 그 앞 시즌들)은 방송일보다 앞 - 더 볼 것 없음
            break
    return None


@telegram_api
async def tg_meta(request, tg):
    """GET /api/tg/{sid}/meta/{channel}/{msg} (영상) 또는 /meta/{channel}?series=키 -> {meta, episodes}"""
    channel = int(request.match_info["channel"])
    if channel not in _user_channels(request, tg):
        return _json_error(404, "설정에서 고르지 않은 채널입니다.")
    msg = request.match_info.get("msg")
    target = telegram_src.meta_target(tg.sid, channel, msg=int(msg) if msg else None,
                                      series_key=None if msg else request.query.get("series", ""))
    # Plex -> 텔레그램 자동 올리기로 올린 영상이면 그때 붙여 둔 Plex 작품 정보 (TMDB 키가 없어도)
    plex = telegram_src.plex_meta_for(tg.sid, channel, msg=int(msg) if msg else None,
                                      series_key=None if msg else request.query.get("series", ""))
    if plex:
        meta, episodes = plex
        if target and target.get("season") is None and meta.get("kind") == "tv" and msg:   # 회차를 이름에서 못 읽었으면 Plex 값으로
            ep = next((e for eps in episodes.values() for e in eps.values()), None)
            if ep:
                target = {**target, "season": ep.get("season"), "ep": ep.get("ep")}
        return web.json_response({"success": True, "meta": meta, "episodes": episodes,
                                  "target": {k: target[k] for k in ("kind", "season", "ep")} if target else None})
    try:   # (TMDB 키가 없어도 AniList에서 애니는 찾는다)
        meta = await _tg_meta(request, tg, target, refresh=request.query.get("refresh") == "1" and is_admin(request))
    except tmdb.TmdbError as e:
        return web.json_response({"success": True, "meta": None, "error": str(e)})
    except Exception as e:  # TMDB에 못 붙어도 화면은 나오게
        log.warning("TMDB 실패: %s", e)
        return web.json_response({"success": True, "meta": None, "error": f"{type(e).__name__}: {e}"})
    seasons = []
    if target and target.get("aired") and meta and meta.get("kind") == "tv":   # 방송일로 회차 맞추기 (예능 E730 ↔ TMDB 시즌·회차)
        try:
            hit = await _match_aired(request, tg, meta, target["aired"])
        except Exception as e:  # noqa: BLE001
            log.info("방송일로 회차 찾기 실패: %s", e)
            hit = None
        if hit:
            target = {**target, "season": hit[0], "ep": hit[1]}
    if target and target.get("season") is not None:
        seasons = [target["season"]]
    elif msg is None and meta and meta.get("kind") == "tv":
        seasons = [s for s in request.query.get("seasons", "").split(",") if s.isdigit()]
    episodes = await _tg_seasons(request, tg, meta, seasons) if meta else {}
    return web.json_response({"success": True, "meta": meta, "episodes": episodes,
                              "target": {k: target[k] for k in ("kind", "season", "ep")} if target else None})


# 텔레그램 사본 찾기는 영상 채널에서만 (사진·웹툰·책·음악 채널은 건너뜀 - 색인이 커서 찾기가 느려지고 맞을 일도 없다)
_TG_VIDEO_KINDS = ("video", "videolink", "")   # "" = 종류를 안 정한 채널(영상+사진)


def _tg_video_channels(cfg, user):
    """{텔레그램 소스 id: {이 사람이 볼 수 있는 영상 채널}} - 켜진 소스만, 채널이 없으면 빼고"""
    allowed = {}
    for s in cfg.get("sources", []):
        if s.get("type") != "telegram" or not s.get("enabled", True) or not auth.can_source(user, s["id"]):
            continue
        libs = auth.allowed_libraries(user, s["id"])
        chans = {int(c["id"]) for c in s.get("channels") or []
                 if (c.get("kind") or "") in _TG_VIDEO_KINDS and (libs is None or str(c["id"]) in libs)}
        if chans:
            allowed[s["id"]] = chans
    return allowed


async def plex_tg_copy(request):
    """GET /api/plex-tg/{sid}/{key}?type=movie|episode&title=&original=&year=&show=&show_original=&season=&ep=&tmdb=&show_tmdb=&duration=
    -> 이 Plex 항목과 같은 영상이 텔레그램(볼 수 있는 채널 아무 데서나)에 있으면 {"found": true, "tg", "channel", "msg", "title", "how"}
    (설정 > 공통에서 끄면 늘 없음). 찾는 순서는 telegram_src.find_plex_copy"""
    src = _source_or_404(request.match_info["sid"], "plex", request)
    cfg = config_store.load()
    if not config_store.clean_general(cfg.get("general"))["prefer_tg"]:
        return web.json_response({"success": True, "found": False})
    allowed = _tg_video_channels(cfg, request.get("user"))
    q = request.query
    info = {"kind": q.get("type", ""), **{k: q.get(k, "")[:300] for k in (
        "title", "original", "year", "show", "show_original", "season", "ep", "tmdb", "show_tmdb", "duration")}}
    try:
        info["duration"] = float(info["duration"] or 0)
    except ValueError:
        info["duration"] = 0
    t0 = time.monotonic()
    # 같은 항목을 잠깐 사이에 다시 찾으면(재생할 곳 고르기 -> 재생, 다음 화 미리 보기 등) 기억한 것으로 - 색인이 크면 몇 초 걸린다
    ck = (src["id"], request.match_info["key"], json.dumps(sorted((k, sorted(v)) for k, v in allowed.items())),
          json.dumps(info, sort_keys=True, ensure_ascii=False))
    got = _PLEX_TG_HITS.get(ck)
    if got and time.monotonic() - got[0] < 600:
        hit = got[1]
    else:
        hit = await asyncio.to_thread(telegram_src.find_plex_copy, allowed, src["id"], request.match_info["key"], info)
        _PLEX_TG_HITS[ck] = (time.monotonic(), hit)
        while len(_PLEX_TG_HITS) > 500:
            _PLEX_TG_HITS.pop(next(iter(_PLEX_TG_HITS)))
    ms = round((time.monotonic() - t0) * 1000)
    if ms > 1000:
        log.info("텔레그램 사본 찾기에 %.1f초 걸림 (%s)", ms / 1000, info.get("title") or info.get("show") or "")
    return web.json_response({"success": True, "found": bool(hit), "ms": ms, **(hit or {})})


_PLEX_TG_HITS = {}   # (Plex 소스, 항목, 볼 수 있는 채널, 찾는 정보) -> (시각, 찾은 것) - 10분


async def copies_tg(request):
    """GET /api/copies/tg?type=movie|episode&title=&original=&year=&show=&show_original=&season=&ep=&tmdb=&show_tmdb=&duration=
    -> {"enabled": 설정 > 공통의 '다른 곳에 같은 영상이 있으면 먼저'(prefer_tg), "found", 텔레그램 사본…}.
    Plex 항목이 아닌 것(Shyni 등)에서 텔레그램 사본을 찾을 때 (자동 올리기 기록의 Plex 번호로는 못 찾고 제목·TMDB·파일 이름으로)"""
    cfg = config_store.load()
    if not config_store.clean_general(cfg.get("general"))["prefer_tg"]:
        return web.json_response({"success": True, "enabled": False, "found": False})
    if request.query.get("only_enabled"):      # (켜져 있는지만 - Plex·Shyni끼리 찾을 때)
        return web.json_response({"success": True, "enabled": True, "found": False})
    allowed = _tg_video_channels(cfg, request.get("user"))
    q = request.query
    info = {"kind": q.get("type", ""), **{k: q.get(k, "")[:300] for k in (
        "title", "original", "year", "show", "show_original", "season", "ep", "tmdb", "show_tmdb", "duration")}}
    try:
        info["duration"] = float(info["duration"] or 0)
    except ValueError:
        info["duration"] = 0
    hit = await asyncio.to_thread(telegram_src.find_plex_copy, allowed, "", "", info) if allowed else None
    return web.json_response({"success": True, "enabled": True, "found": bool(hit), **(hit or {})})


async def tg_plex_art(request):
    """자동 올리기가 받아 둔 Plex 포스터·배경·스틸 (data/telegram_thumbs/{소스}/plex/)"""
    sid, name = request.match_info["sid"], request.match_info["name"]
    src = config_store.get_source(config_store.load(), sid)
    if not src or src.get("type") != "telegram":
        raise web.HTTPNotFound()
    require_source(request, sid)
    path = os.path.join(config_store.DATA_DIR, "telegram_thumbs", sid, "plex", name)
    if not os.path.isfile(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Cache-Control": "private, max-age=604800", "Content-Type": "image/jpeg"})


@telegram_api
async def tg_meta_search(request, tg):
    """[정보 고치기] 검색: ?kind=movie|tv&q=이름&year= (관리자)"""
    if not is_admin(request):
        return _json_error(403, "관리자만 할 수 있습니다.")
    kind = request.query.get("kind") if request.query.get("kind") in ("movie", "tv") else "movie"
    try:
        res = await _tmdb_for(request, tg).search(kind, request.query.get("q", "").strip(), request.query.get("year", ""))
    except tmdb.TmdbError as e:
        return _json_error(400, str(e))
    return web.json_response({"success": True, "results": [{k: v for k, v in r.items() if k != "_raw"} for r in res[:20]]})


@telegram_api
async def tg_meta_fix(request, tg):
    """[정보 고치기] 고른 작품으로 정하기 (관리자). {channel, msg | series, kind, tmdb_id(0이면 정보 없음)}"""
    if not is_admin(request):
        return _json_error(403, "관리자만 할 수 있습니다.")
    body = await _json_body(request)
    channel = int(body.get("channel") or 0)
    if channel not in _user_channels(request, tg):
        return _json_error(404, "설정에서 고르지 않은 채널입니다.")
    target = telegram_src.meta_target(tg.sid, channel, msg=int(body["msg"]) if body.get("msg") else None,
                                      series_key=None if body.get("msg") else str(body.get("series") or ""))
    if not target:
        return _json_error(404, "영상을 찾을 수 없습니다.")
    kind = body.get("kind") if body.get("kind") in ("movie", "tv") else target["kind"]
    tmdb_id = int(body.get("tmdb_id") or 0) or None
    try:
        data = await _tmdb_for(request, tg).details(kind, tmdb_id) if tmdb_id else None
    except tmdb.TmdbError as e:
        return _json_error(400, str(e))
    telegram_src.meta_put(tg.sid, target["mkey"], kind, tmdb_id, data, manual=True)
    return web.json_response({"success": True, "meta": data})


@telegram_api
async def tg_series(request, tg):
    """시리즈 회차 목록 GET /api/tg/{sid}/series/{channel}?key=작품이름키"""
    channel = int(request.match_info["channel"])
    if channel not in _user_channels(request, tg):
        return _json_error(404, "설정에서 고르지 않은 채널입니다.")
    data = telegram_src.series_episodes(tg.sid, channel, request.query.get("key", ""), user=username(request))
    if not data:
        return _json_error(404, "시리즈를 찾을 수 없습니다.")
    # 작품 정보 파일(웹툰명.yaml)이 채널에 있으면 같이 (작아서 한 번 받아 두고 다시 쓴다)
    meta = None
    mmsg = telegram_src.series_meta_file(tg.sid, channel, data["key"])
    if mmsg:
        try:
            meta = await tg.file_meta(channel, mmsg)
        except Exception as e:
            log.info("telegram 작품 정보 파일 %s/%s 읽기 실패: %s", channel, mmsg, e)
            meta = {"error": str(e)}
    return web.json_response({"success": True, **data, "file_meta": meta})


@telegram_api
async def tg_artists(request, tg):
    """음악 채널의 아티스트들 GET /api/tg/{sid}/artists/{channel}?q=   /  한 아티스트 ?name=이름 (앨범·곡)"""
    channel = int(request.match_info["channel"])
    if channel not in _user_channels(request, tg):
        return _json_error(404, "설정에서 고르지 않은 채널입니다.")
    name = request.query.get("name")
    if name is not None:
        data = await asyncio.to_thread(telegram_src.music_artist, tg.sid, channel, name, username(request))
        if not data:
            return _json_error(404, "아티스트를 찾을 수 없습니다.")
        return web.json_response({"success": True, **data})
    items = await asyncio.to_thread(telegram_src.music_artists, tg.sid, channel, request.query.get("q", ""))
    return web.json_response({"success": True, "items": items})


@telegram_api
async def tg_series_cover(request, tg):
    """작품 카드/상세 그림 GET /api/tg/{sid}/series-cover/{channel}?key=작품키 - 작품 정보 파일의 표지 (서버가 한 번 받아 둠).
    없으면 그 작품 회차의 썸네일로"""
    channel = int(request.match_info["channel"])
    if channel not in _user_channels(request, tg):
        return _json_error(404, "설정에서 고르지 않은 채널입니다.")
    key = request.query.get("key", "")
    path = await tg.series_cover(request.app[HTTP], channel, key)
    if not path:
        eps = (telegram_src.series_episodes(tg.sid, channel, key) or {}).get("episodes") or []
        for ep in reversed(eps):
            if ep.get("has_thumb"):
                try:
                    path = await tg.thumbnail(channel, ep["msg"])
                    break
                except telegram_src.TgError:
                    continue
    if not path:
        return _json_error(404, "표지가 없습니다.")
    with open(path, "rb") as f:
        head = f.read(16)
    ctype = "image/png" if head.startswith(b"\x89PNG") else "image/webp" if head[8:12] == b"WEBP" else \
        "image/gif" if head.startswith(b"GIF") else "image/jpeg"
    return web.FileResponse(path, headers={"Cache-Control": "private, max-age=86400", "Content-Type": ctype,
                                           "X-Content-Type-Options": "nosniff"})


@telegram_api
async def tg_subtitle(request, tg):
    """영상 옆에 올린 자막 파일 -> WebVTT (<track>용). ?shift=초 - 서버 변환 스트림처럼 그 위치가 0초인 경우"""
    channel, msg = _ids(request, tg)
    row = telegram_src.get_video(tg.sid, channel, msg)
    if not row or row.get("kind") != "subtitle":
        return _json_error(404, "색인에 없는 자막입니다.")
    try:
        data = await tg.subtitle_bytes(channel, msg)
    except telegram_src.TgError as e:
        return _json_error(404, str(e))
    ext = os.path.splitext(row.get("file_name") or "")[1].lstrip(".").lower()
    try:
        shift = max(0.0, float(request.query.get("shift") or 0))
    except ValueError:
        shift = 0.0
    vtt = subtitles.shift_vtt(subtitles.to_vtt(data, ext), shift)
    return web.Response(text=vtt, content_type="text/vtt", charset="utf-8", headers={"Cache-Control": "private, max-age=3600"})


ISUBS = web.AppKey("isubs", dict)   # (소스id, 채널, 메시지, 트랙) -> 영상 안 자막 뽑기 {"proc", "task", "tmp", "error", "seen"}
ISUB_MAX_JOBS = 2                   # 동시에 뽑는 자막 수 (자막을 뽑으려면 영상 파일을 끝까지 받는다)
ISUB_IDLE_SEC = 120                 # 재생기가 이만큼 묻지 않으면 (다른 것을 틂) 뽑기를 멈춘다


def _isub_path(channel, msg, index):
    return os.path.join(config_store.DATA_DIR, "telegram_subs", f"inner_{abs(int(channel))}_{int(msg)}_{int(index)}.vtt")


async def _isub_run(app, key, job, url, token, out):
    """ffmpeg로 자막 트랙을 끝까지 뽑아 out에 둔다 (도중에는 out.part에 쓰는 대로) - 아무도 안 보면 멈춤"""
    proc = job["proc"]
    errs = []

    async def read_err():
        async for line in proc.stderr:
            errs.append(line.decode("utf-8", "replace").strip())
            del errs[:-5]
    err_task = asyncio.ensure_future(read_err())
    try:
        while proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), 15)
            except asyncio.TimeoutError:
                if time.time() - job["seen"] > ISUB_IDLE_SEC:
                    proc.kill()
                    await proc.wait()
                    job["stopped"] = True
                    break
        await asyncio.wait_for(err_task, 5)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if proc.returncode is None:
            proc.kill()
    finally:
        err_task.cancel()
        app[TG_INTERNAL].pop(token, None)
    if proc.returncode == 0 and os.path.exists(job["tmp"]) and not job.get("stopped"):
        os.replace(job["tmp"], out)
        log.info("telegram %s/%s 영상 안 자막(트랙 %s) 뽑기 끝", key[1], key[2], key[3])
        app[ISUBS].pop(key, None)
        return
    try:
        os.remove(job["tmp"])
    except OSError:
        pass
    if job.get("stopped"):   # 아무도 안 보거나 다른 자막에 자리를 내줌 - 다음에 물으면 처음부터 다시
        app[ISUBS].pop(key, None)
        return
    job["error"] = (errs[-1] if errs else f"ffmpeg 종료 코드 {proc.returncode}")[:200]
    job["ended"] = time.time()
    log.warning("telegram %s/%s 영상 안 자막(트랙 %s) 뽑기 실패: %s", key[1], key[2], key[3], job["error"])


@telegram_api
async def tg_inner_subtitle(request, tg):
    """영상 안 자막(소프트 자막) 트랙 -> WebVTT. GET /api/tg/{sid}/isub/{c}/{m}/{트랙}?since=글자수
    자막은 파일 전체에 흩어져 있어 영상을 끝까지 받아야 다 나온다 - 뒤에서 뽑으며 그때까지 나온 것을 돌려준다.
    -> {"done", "vtt"(since 뒤 글자만), "size"(지금까지 전체 글자 수), "error"}. 다 뽑은 것은 data/telegram_subs/에 둔다"""
    channel, msg = _ids(request, tg)
    try:
        index, since = int(request.match_info["index"]), max(0, int(request.query.get("since") or 0))
    except ValueError:
        return _json_error(400, "트랙 번호가 잘못됐습니다.")
    if not telegram_src.get_video(tg.sid, channel, msg):
        return _json_error(404, "색인에 없는 영상입니다.")
    out = _isub_path(channel, msg, index)

    def reply(text, done, error=""):
        if not done:   # 쓰는 중인 파일: 다 써진 자막 덩어리(빈 줄로 끝남)까지만
            text = text[:text.rfind("\n\n") + 2] if "\n\n" in text else ""
        return web.json_response({"success": True, "done": done, "vtt": text[since:], "size": len(text), "error": error},
                                 headers={"Cache-Control": "no-store"})

    def read(path):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""
    if os.path.exists(out):
        return reply(read(out), True)
    if not transcode.available():
        return _json_error(501, "서버에 ffmpeg가 없어 영상 안 자막을 꺼낼 수 없습니다.")
    jobs = request.app[ISUBS]
    key = (tg.sid, channel, msg, index)
    job = jobs.get(key)
    if job is not None and job.get("error"):   # 실패한 것은 10분 동안 그대로 알려 준다 (retry=1이면 바로 다시)
        if time.time() - job.get("ended", 0) < 600 and not request.query.get("retry"):
            return reply("", True, job["error"])
        jobs.pop(key, None)
        job = None
    if job is None:
        running = [j for j in jobs.values() if j["proc"].returncode is None]
        if len(running) >= ISUB_MAX_JOBS:   # 가장 오래 안 물어본 것을 멈추고 자리를 낸다
            old = min(running, key=lambda j: j["seen"])
            old["stopped"] = True
            old["proc"].kill()
        await tg.authorized_client()
        token, url = _internal_url(request, tg, channel, msg)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        tmp = out + ".part"
        proc = await asyncio.create_subprocess_exec(*transcode.build_sub_args(url, index, tmp), stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        job = jobs[key] = {"proc": proc, "tmp": tmp, "error": "", "seen": time.time(), "stopped": False}
        job["task"] = asyncio.ensure_future(_isub_run(request.app, key, job, url, token, out))
        log.info("telegram %s/%s 영상 안 자막(트랙 %s) 뽑기 시작", channel, msg, index)
    job["seen"] = time.time()
    if os.path.exists(out):
        return reply(read(out), True)
    return reply(read(job["tmp"]), False)


def _play_err_key(request):
    m = request.match_info
    return (username(request) or "-", m.get("sid"), m.get("channel"), m.get("msg"))


def _remember_play_error(handler):
    """<video>는 서버가 준 오류(JSON)를 못 읽고 "미디어 오류 4"(형식 미지원)로만 알린다.
    재생 주소(원본·서버 변환)가 오류로 답하면 그 이유를 기억해 두고, 재생기가 play-error로 물어보면 준다."""
    async def wrapped(request):
        resp = await handler(request)
        if resp.status >= 400 and isinstance(getattr(resp, "body", None), (bytes, bytearray)):
            try:
                text = json.loads(resp.body).get("error")
            except Exception:
                text = None
            if text:
                errs = request.app[TG_PLAY_ERR]
                errs[_play_err_key(request)] = (time.time(), str(text)[:300])
                while len(errs) > 200:
                    errs.pop(next(iter(errs)))
        return resp
    return wrapped


PLAY_ERR_TTL = 300


@telegram_api
async def tg_play_error(request, tg):
    """GET /api/tg/{sid}/play-error/{c}/{m} -> 이 영상을 방금 재생하다 서버가 낸 오류 (없으면 빈 글자)"""
    _ids(request, tg)
    hit = request.app[TG_PLAY_ERR].pop(_play_err_key(request), None)
    text = hit[1] if hit and time.time() - hit[0] < PLAY_ERR_TTL else ""
    return web.json_response({"success": True, "error": text})


@_remember_play_error
@telegram_api
async def tg_stream(request, tg):
    channel, msg = _ids(request, tg)
    url = telegram_src.video_url(tg.sid, channel, msg)
    if url:   # mp4 주소 글 (채널 종류 "영상+mp4 주소"): 그 주소를 중계 (텔레그램에서 받을 파일이 없음)
        return await _proxy(request, url)
    return await _tg_range_response(request, tg, channel, msg)


def _tg_err_text(e):
    """텔레그램에서 파일을 받다가 난 오류를 화면에 보일 말로"""
    name = type(e).__name__
    hints = {"FileReferenceExpiredError": "파일 참조가 만료됨 - 채널 목록을 새로고침한 뒤 다시",
             "FileMigrateError": "텔레그램 데이터센터 이동 중", "FloodWaitError": "텔레그램 요청 제한 - 잠시 뒤에 다시",
             "AuthKeyUnregisteredError": "텔레그램 로그인이 풀림 - 설정에서 다시 로그인",
             "LocationInvalidError": "텔레그램에서 이 파일을 찾을 수 없음 (지워졌거나 바뀜)"}
    text = str(e).strip() or name
    if name in hints:
        text = f"{hints[name]} ({name})"
    return f"텔레그램에서 받지 못했습니다: {text}"[:300]


JOIN_HEAD_BYTES = 256


async def _tg_joined(tg, channel, msg):
    """이 영상이 크기로 자른 조각 묶음("이름_0000", "이름_0001"…, 둘째 조각부터는 머리가 없어 따로 재생 안 됨)이면
    조각들 [{msg, size, ...}] (번호순), 아니면 None. 둘째 조각의 처음 몇 바이트로 한 번 알아내고 기억한다"""
    parts = telegram_src.video_parts(tg.sid, channel, msg)
    if len(parts) < 2 or not all(p["size"] for p in parts):
        return None
    first = parts[0]["msg"]
    joined = telegram_src.get_joined(tg.sid, channel, first)
    if joined is None:
        second = parts[1]
        head = b""
        try:
            async def read():
                nonlocal head
                async for chunk in tg.iter_cached(channel, second["msg"], 0, min(JOIN_HEAD_BYTES, second["size"]), second["size"]):
                    head += chunk
            await asyncio.wait_for(read(), 30)
        except Exception as e:   # 이번엔 모름 - 따로따로 (다음에 다시 본다)
            log.info("telegram %s/%s 조각 확인 실패: %s", channel, second["msg"], e)
            return None
        joined = not telegram_src.looks_like_container(head)
        telegram_src.save_joined(tg.sid, channel, first, joined)
        log.info("telegram %s/%s 조각 %d개: %s", channel, first, len(parts),
                 "크기로 자른 파일 - 이어 붙여 재생" if joined else "조각마다 따로 재생되는 파일")
    return parts if joined else None


def _joined_range(tg, channel, parts):
    """조각들을 이어 붙인 하나의 파일처럼 Range 읽기"""
    async def open_range(start, length):
        pos = 0
        for p in parts:
            psz = int(p["size"])
            if length > 0 and start < pos + psz:
                off = start - pos
                n = min(psz - off, length)
                async for chunk in tg.iter_cached(channel, p["msg"], off, n, psz, duration=p.get("duration") or 0):
                    yield chunk
                start += n
                length -= n
            pos += psz
    return open_range


async def _tg_range_response(request, tg, channel, msg, on_error=None):
    row = telegram_src.get_video(tg.sid, channel, msg)
    if not row or not row["size"]:
        return _json_error(404, "색인에 없는 영상입니다.")
    await tg.authorized_client()  # 로그인 안 됐으면 응답을 시작하기 전에 JSON 오류로
    joined = await _tg_joined(tg, channel, msg)
    if joined:   # 크기로 자른 조각 묶음 - 어느 조각을 열어도 이어 붙인 전체를
        return await _range_response(
            request, sum(int(p["size"]) for p in joined), telegram_src.browser_mime(joined[0]["mime"] or row["mime"]),
            _joined_range(tg, channel, joined), f"telegram 스트림 {channel}/{joined[0]['msg']} (조각 {len(joined)}개 이어서)",
            on_error=on_error, err_text=_tg_err_text)
    size = int(row["size"])
    return await _range_response(
        request, size, telegram_src.browser_mime(row["mime"]),
        lambda start, length: tg.iter_cached(channel, msg, start, length, size, duration=row.get("duration") or 0),
        f"telegram 스트림 {channel}/{msg}", on_error=on_error, err_text=_tg_err_text)


async def _range_response(request, size, content_type, open_range, label, on_error=None, err_text=str):
    """Range 요청 하나에 답한다. open_range(start, length)는 바이트 조각을 내는 async iterator.
    첫 조각은 응답 머리를 보내기 전에 받아 본다 - 원본에서 아예 못 받으면 빈 206 대신 502와 이유를 준다
    (ffmpeg가 "Input/output error"로만 실패하지 않게, on_error(e)로 이유를 알린다)"""
    try:
        start, end, partial = telegram_src.parse_range(request.headers.get("Range"), size)
    except ValueError:
        return web.Response(status=416, headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"})
    length = end - start + 1
    headers = {"Content-Type": content_type, "Accept-Ranges": "bytes",
               "Content-Length": str(length), "Cache-Control": "no-store"}
    if partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    first, chunks, t0 = b"", None, time.monotonic()
    if request.method != "HEAD":
        chunks = open_range(start, length).__aiter__()
        try:
            first = await chunks.__anext__()
        except StopAsyncIteration:
            chunks = None
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("%s 실패 (%s-%s): %s: %s", label, start, end, type(e).__name__, e)
            if on_error:
                on_error(e)
            return _json_error(502, err_text(e))
    resp = web.StreamResponse(status=206 if partial else 200, headers=headers)
    await resp.prepare(request)
    if request.method == "HEAD":
        return resp
    # Safari(아이폰/아이패드)는 Chrome과 달리 작은 구간을 여러 번 나눠 요청한다. 그쪽 재생 문제를 볼 수 있게
    # Safari 요청만 구간/첫 바이트까지 걸린 시간/보낸 양을 남긴다.
    ua = request.headers.get("User-Agent", "")
    trace = "Safari" in ua and "Chrome" not in ua and "CriOS" not in ua
    ttfb, sent = time.monotonic() - t0, 0
    try:
        if first:
            await resp.write(first)
            sent += len(first)
        if chunks is not None:
            async for chunk in chunks:
                await resp.write(chunk)
                sent += len(chunk)
    except (ConnectionError, asyncio.CancelledError):
        pass  # 브라우저가 탐색하거나 닫으면 연결을 끊는다 - 정상
    except Exception as e:
        log.warning("%s 중단: %s", label, e)
    finally:
        if chunks is not None and hasattr(chunks, "aclose"):
            try:
                await chunks.aclose()
            except Exception:
                pass
        if trace:
            log.info("Safari %s: %s-%s/%s 첫 바이트 %.2f초, %d/%d바이트 %.2f초", label, start, end, size,
                     ttfb if ttfb is not None else -1, sent, length, time.monotonic() - t0)
    return resp


# ---- 서버 변환 (ffmpeg) -----------------------------------------------------------
# ffmpeg/ffprobe는 이 서버의 내부 주소(/internal/tg/{토큰})로 텔레그램 파일을 Range로 읽는다.
# 토큰은 추측할 수 없는 값이고 변환이 끝나면(또는 몇 시간 뒤) 지운다. 로그인 없이 열리는 유일한 영상 주소.
_INTERNAL_TTL = 6 * 3600


def _internal_url(request, tg, channel, msg):
    now = time.time()
    pool = request.app[TG_INTERNAL]
    for k in [k for k, v in pool.items() if v[3] < now]:
        pool.pop(k, None)
    token = secrets.token_urlsafe(24)
    pool[token] = (tg.sid, channel, msg, now + _INTERNAL_TTL)
    # 브라우저가 들어온 바로 그 주소/포트로 (MP_HOST를 LAN 주소 하나로 열어도 맞게)
    host, port = request.transport.get_extra_info("sockname")[:2]
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    host = f"[{host}]" if ":" in host else host
    return token, f"http://{host}:{port}/internal/tg/{token}"


async def internal_tg(request):
    item = request.app[TG_INTERNAL].get(request.match_info["token"])
    if not item or item[3] < time.time():
        return web.Response(status=404)
    sid, channel, msg, _ = item
    tg = request.app[TELEGRAM].get(sid)
    if tg is None:
        return web.Response(status=404)
    errs = request.app[TG_INTERNAL_ERR]

    def failed(e):
        errs[request.match_info["token"]] = _tg_err_text(e)
        while len(errs) > 200:
            errs.pop(next(iter(errs)))
    return await _tg_range_response(request, tg, channel, msg, on_error=failed)


async def _tg_decision(request, tg, channel, msg):
    """ffprobe로 이 영상을 어떻게 보낼지. 결과는 DB에 남겨 두고(파일은 안 바뀜), 같은 영상을 동시에
    물어보면(상세 화면이 미리 물어본 직후 [재생]) 돌고 있는 것을 같이 기다린다. ffmpeg가 없으면 원본 그대로."""
    if telegram_src.video_url(tg.sid, channel, msg):   # mp4 주소 글: 브라우저가 바로 (서버 중계 /stream)
        return {"mode": "direct", "available": transcode.available(), "reason": "mp4 주소"}
    if not transcode.available():
        return {"mode": "direct", "available": False, "reason": "서버에 ffmpeg가 없습니다"}
    saved = telegram_src.get_probe(tg.sid, channel, msg)
    if saved:
        return saved
    key = (tg.sid, channel, msg)
    running = request.app[PROBES].get(key)
    if running is None:
        # 내부 주소는 지금 만든다 (미리 확인 요청은 응답이 먼저 끝나서 나중엔 연결 정보가 없다)
        token, url = _internal_url(request, tg, channel, msg)
        app = request.app
        running = app[PROBES][key] = asyncio.ensure_future(_tg_probe(app, tg, channel, msg, token, url))
        running.add_done_callback(lambda _f: app[PROBES].pop(key, None))
    # 기다리던 브라우저가 떠나도 판단은 끝까지 해서 남겨 둔다
    return await asyncio.shield(running)


async def _tg_probe(app, tg, channel, msg, token, url):
    t0 = time.monotonic()
    try:
        info = await transcode.probe(url)
        result = {**transcode.decide(info), "available": True}
    except Exception as e:
        why = app[TG_INTERNAL_ERR].pop(token, None) or str(e)
        log.warning("telegram %s/%s ffprobe 실패: %s", channel, msg, why)
        return {"mode": "direct", "available": True, "reason": f"형식을 알아내지 못했습니다: {why}"}
    finally:
        app[TG_INTERNAL].pop(token, None)
    log.info("telegram %s/%s 형식 확인 %.1f초: %s (%s/%s/%s, 음성 트랙 %s개, 음성 시작 차이 %+.3f초)", channel, msg,
             time.monotonic() - t0, result["mode"], result.get("container"), result.get("video"), result.get("audio"),
             result.get("audio_tracks", "?"), result.get("av_offset", 0.0))
    telegram_src.save_probe(tg.sid, channel, msg, result)
    return result


@telegram_api
async def tg_probe(request, tg):
    """미리 형식 확인 (상세 화면을 열거나 재생 버튼에 마우스를 올리면). 결과는 기억만 하고 바로 돌려준다.
    ?head=1 이면 앞부분 몇 MB도 받아 둔다 (재생 중인 영상이 끝나 갈 때 다음 회차/조각을)."""
    channel, msg = _ids(request, tg)
    row = telegram_src.get_video(tg.sid, channel, msg)
    if not row or row.get("kind") != "video":
        return _json_error(404, "색인에 없는 영상입니다.")
    if row.get("link"):   # mp4 주소 글: 미리 확인할 텔레그램 파일이 없음
        return web.json_response({"success": True})
    need_probe = transcode.available() and not telegram_src.get_probe(tg.sid, channel, msg)
    if need_probe or request.query.get("head"):
        await tg.authorized_client()
    if need_probe:
        asyncio.ensure_future(_tg_decision(request, tg, channel, msg))
    if request.query.get("head"):
        async def head():
            try:
                await tg.warm_head(channel, msg, int(row["size"]), row.get("duration") or 0)
            except Exception as e:  # 미리 받기라 실패해도 재생 때 다시 받으면 된다
                log.info("telegram %s/%s 앞부분 미리 받기 실패: %s", channel, msg, e)
        asyncio.ensure_future(head())
    return web.json_response({"success": True})


# ---- Safari용 서버 변환 (HLS) ------------------------------------------------------
# Safari(아이폰/아이패드)는 길이를 모르는 스트림(tg_transcode)을 <video>로 열지 못하고, MP4 안의 MP3 소리는
# 처음 몇 초를 못 낸다. 그래서 Safari에서는 같은 ffmpeg 변환을 HLS(fMP4 조각 + 재생목록)로 data/hls_tmp에 쓰고
# 그 파일을 내준다. 탐색은 fMP4 스트림처럼 재생기가 ?start=초 로 새 변환을 시작한다.
HLS_IDLE_SEC = 120
_HLS_NAME_RE = re.compile(r"^(index\.m3u8|init\.mp4|seg\d{5}\.m4s)$")


_DEV_RE = re.compile(r"[0-9a-f]{12}")


def _viewer(request):
    """서버 변환을 한 묶음으로 보는 단위 - 사람 + 기기 (?dev=기기 꼬리표). 같은 계정이라도 다른 기기에서
    틀면 따로 돈다 (예전에는 사람마다 하나라, 다른 기기에서 틀면 보던 기기의 변환이 끊겼다)."""
    me = username(request) or "-"
    dev = request.query.get("dev", "")
    return f"{me}#{dev}" if _DEV_RE.fullmatch(dev) else me


class HlsJob:
    def __init__(self, job_id, owner, proc, folder, token, label, viewer=None):
        self.id, self.owner, self.proc, self.dir, self.token, self.label = job_id, owner, proc, folder, token, label
        self.viewer = viewer or owner
        self.last = time.monotonic()
        self.errors = []
        self.err_task = None

    def playlist(self):
        try:
            with open(os.path.join(self.dir, "index.m3u8"), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""


def _hls_root():
    return os.path.join(config_store.DATA_DIR, "hls_tmp")


async def _hls_stop(app, job):
    app[HLS_JOBS].pop(job.id, None)
    if job.proc.returncode is None:
        job.proc.kill()
    await job.proc.wait()
    if job.err_task:
        job.err_task.cancel()
    app[TG_INTERNAL].pop(job.token, None)
    jobs = app[TRANSCODES]
    for k, v in list(jobs.items()):
        if v is job.proc:
            jobs.pop(k, None)
    await asyncio.to_thread(shutil.rmtree, job.dir, True)


async def _hls_sweeper(app):
    """아무도 안 받아 가는 HLS 변환(창을 닫았거나 다른 영상으로 감)을 끄고 파일을 지운다."""
    while True:
        await asyncio.sleep(30)
        now = time.monotonic()
        for job in list(app[HLS_JOBS].values()):
            if now - job.last > HLS_IDLE_SEC:
                log.info("%s HLS 변환 정리 (%d초 동안 요청 없음)", job.label, HLS_IDLE_SEC)
                await _hls_stop(app, job)


def _max_height(request):
    """?maxh=720 (화면의 데이터 절약) -> 다시 압축할 때 이 높이까지 (그대로 옮기는 변환에는 안 씀)"""
    try:
        h = int(request.query.get("maxh") or 0)
    except ValueError:
        return 0
    return h if h in (360, 480, 720, 1080) else 0


@telegram_api
async def tg_hls_start(request, tg):
    """POST /api/tg/{sid}/hls/{c}/{m}?start=초&mode=remux|audio|transcode -> {"url": 재생목록 주소}."""
    channel, msg = _ids(request, tg)
    if not transcode.available():
        return _json_error(501, "서버에 ffmpeg가 없습니다. sudo apt install ffmpeg 후 다시 시작하세요.")
    if not telegram_src.get_video(tg.sid, channel, msg):
        return _json_error(404, "색인에 없는 영상입니다.")
    mode = request.query.get("mode") or (await _tg_decision(request, tg, channel, msg))["mode"]
    if mode == "direct":
        mode = "remux"
    try:
        start = max(0.0, float(request.query.get("start") or 0))
    except ValueError:
        start = 0.0
    await tg.authorized_client()

    app, me, viewer = request.app, username(request) or "-", _viewer(request)
    # 한 기기에서 보는 영상은 하나 - 그 기기의 이전 변환(스트림이든 HLS든)은 끈다
    old = app[TRANSCODES].pop(viewer, None)
    if old is not None and old.returncode is None:
        old.kill()
    for job in [j for j in app[HLS_JOBS].values() if j.viewer == viewer]:
        await _hls_stop(app, job)
    if sum(p.returncode is None for p in app[TRANSCODES].values()) >= transcode.max_jobs():
        return _json_error(503, "서버 변환이 이미 여러 개 돌고 있습니다. 잠시 뒤에 다시 시도하세요.")

    job_id = secrets.token_urlsafe(12)
    folder = os.path.join(_hls_root(), job_id)
    os.makedirs(folder, exist_ok=True)
    token, url = _internal_url(request, tg, channel, msg)
    try:
        args = transcode.build_hls_args(url, mode, start, folder, _max_height(request))
    except ValueError as e:
        app[TG_INTERNAL].pop(token, None)
        await asyncio.to_thread(shutil.rmtree, folder, True)
        return _json_error(400, str(e))
    proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    label = f"telegram {channel}/{msg}"
    job = HlsJob(job_id, me, proc, folder, token, label, viewer)
    app[TRANSCODES][viewer] = proc
    app[HLS_JOBS][job_id] = job

    async def read_err():
        async for line in proc.stderr:
            job.errors.append(line.decode("utf-8", "replace").strip())
            del job.errors[:-5]
    job.err_task = asyncio.ensure_future(read_err())
    log.info("%s HLS 변환 시작 (%s, %.0f초부터, %s)", label, mode, start, me)

    # 첫 조각이 나올 때까지 기다렸다가 주소를 준다 (재생기가 빈 재생목록을 받고 실패하지 않게)
    deadline = time.monotonic() + 45
    while "#EXTINF" not in job.playlist():
        if proc.returncode is not None or time.monotonic() > deadline:
            reason = app[TG_INTERNAL_ERR].pop(token, None) or (job.errors[-1] if job.errors else (
                f"ffmpeg 종료 코드 {proc.returncode}" if proc.returncode is not None else "첫 조각을 만들지 못했습니다 (시간 초과)"))
            log.warning("%s HLS 변환 실패: %s", label, reason)
            await _hls_stop(app, job)
            return _json_error(502, f"서버 변환 실패: {reason}")
        await asyncio.sleep(0.2)
    job.last = time.monotonic()
    return web.json_response({"success": True, "mode": mode, "url": f"/api/tg-hls/{job_id}/index.m3u8"})


async def tg_hls_file(request):
    """HLS 변환의 재생목록/조각. 변환을 시작한 사람만 받을 수 있다."""
    job = request.app[HLS_JOBS].get(request.match_info["job"])
    name = request.match_info["name"]
    if not job or not _HLS_NAME_RE.match(name) or (request.app[REQUIRE_AUTH] and job.owner != (username(request) or "-")):
        return web.Response(status=404)
    job.last = time.monotonic()
    if name == "index.m3u8":
        text = job.playlist()
        # 계속 늘어나는(EVENT) 재생목록이라도 맨 앞부터 재생하게
        if "#EXT-X-START" not in text:
            text = text.replace("#EXTM3U\n", "#EXTM3U\n#EXT-X-START:TIME-OFFSET=0,PRECISE=YES\n", 1)
        return web.Response(text=text, content_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})
    # 다 쓰인 조각만 (재생목록에 올라간 것). 아직이면 조금 기다린다
    for _ in range(100):
        if name in job.playlist() or job.proc.returncode is not None:
            break
        await asyncio.sleep(0.15)
    path = os.path.join(job.dir, name)
    if not os.path.exists(path):
        return web.Response(status=404)
    return web.FileResponse(path, headers={"Content-Type": "video/mp4" if name.endswith(".mp4") else "video/iso.segment",
                                           "Cache-Control": "no-store"})


@_remember_play_error
@telegram_api
async def tg_transcode(request, tg):
    """GET /api/tg/{sid}/transcode/{c}/{m}?start=초&mode=remux|audio|transcode -> 조각난 MP4 스트림."""
    channel, msg = _ids(request, tg)
    if not transcode.available():
        return _json_error(501, "서버에 ffmpeg가 없습니다. sudo apt install ffmpeg 후 다시 시작하세요.")
    if not telegram_src.get_video(tg.sid, channel, msg):
        return _json_error(404, "색인에 없는 영상입니다.")
    mode = request.query.get("mode") or (await _tg_decision(request, tg, channel, msg))["mode"]
    if mode == "direct":
        mode = "remux"
    try:
        start = max(0.0, float(request.query.get("start") or 0))
    except ValueError:
        start = 0.0
    await tg.authorized_client()

    jobs = request.app[TRANSCODES]
    me = _viewer(request)
    old = jobs.pop(me, None)  # 한 기기에서 보는 영상은 하나 - 탐색하면 이전 변환은 끈다
    if old is not None and old.returncode is None:
        old.kill()
    if sum(p.returncode is None for p in jobs.values()) >= transcode.max_jobs():
        return _json_error(503, "서버 변환이 이미 여러 개 돌고 있습니다. 잠시 뒤에 다시 시도하세요.")

    token, url = _internal_url(request, tg, channel, msg)
    try:
        args = transcode.build_args(url, mode, start, _max_height(request))
    except ValueError as e:
        request.app[TG_INTERNAL].pop(token, None)
        return _json_error(400, str(e))
    proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    jobs[me] = proc
    log.info("telegram %s/%s 서버 변환 시작 (%s, %.0f초부터, %s)", channel, msg, mode, start, me)
    errors = []

    async def read_err():
        async for line in proc.stderr:
            errors.append(line.decode("utf-8", "replace").strip())
            del errors[:-5]
    err_task = asyncio.ensure_future(read_err())

    resp = web.StreamResponse(status=200, headers={"Content-Type": "video/mp4", "Cache-Control": "no-store",
                                                   "X-Transcode-Mode": mode})
    try:
        first = await proc.stdout.read(64 * 1024)
        if not first:
            await proc.wait()
            await err_task
            msg_ = request.app[TG_INTERNAL_ERR].pop(token, None) or (
                errors[-1] if errors else f"ffmpeg 종료 코드 {proc.returncode}")
            log.warning("telegram %s/%s 서버 변환 실패: %s", channel, msg, msg_)
            return _json_error(502, f"서버 변환 실패: {msg_}")
        await resp.prepare(request)
        await resp.write(first)
        while True:
            chunk = await proc.stdout.read(256 * 1024)
            if not chunk:
                break
            await resp.write(chunk)
    except (ConnectionError, asyncio.CancelledError):
        pass  # 브라우저가 탐색하거나 닫았다
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        err_task.cancel()
        request.app[TG_INTERNAL].pop(token, None)
        if jobs.get(me) is proc:
            jobs.pop(me, None)
        if proc.returncode not in (0, -9) and errors:
            log.warning("telegram %s/%s 서버 변환 중단: %s", channel, msg, errors[-1])
    return resp


@telegram_api
async def tg_thumb(request, tg):
    channel, msg = _ids(request, tg)
    try:
        path = await tg.thumbnail(channel, msg)
    except telegram_src.TgError as e:
        return _json_error(404, str(e))
    return web.FileResponse(path, headers={"Cache-Control": "private, max-age=86400", "Content-Type": "image/jpeg"})


_IMAGE_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
                ".bmp": "image/bmp", ".avif": "image/avif", ".heic": "image/heic", ".heif": "image/heif"}


@telegram_api
async def tg_image(request, tg):
    """사진 원본 (뷰어). 처음 한 번 텔레그램에서 받아 data/telegram_images에 둔다."""
    channel, msg = _ids(request, tg)
    row = telegram_src.get_video(tg.sid, channel, msg)
    if not row or row.get("kind") != "image":
        return _json_error(404, "색인에 없는 사진입니다.")
    try:
        path = await tg.image(channel, msg, row)
    except telegram_src.TgError as e:
        return _json_error(404, str(e))
    ctype = _IMAGE_TYPES.get(os.path.splitext(path)[1], "image/jpeg")
    return web.FileResponse(path, headers={"Cache-Control": "private, max-age=86400", "Content-Type": ctype,
                                           "X-Content-Type-Options": "nosniff"})


@telegram_api
async def tg_book(request, tg):
    """웹툰 압축 파일 GET /api/tg/{sid}/book/{c}/{m} -> {ready, pages: [이름...], item, series}.
    파일을 통째로 받지 않고 목차(파일 맨 끝)만 읽어 바로 답한다. ?warm=1 이면 목차와 앞쪽 몇 장을 뒤에서 미리 받기만 (다음 화)"""
    channel, msg = _ids(request, tg)
    row = telegram_src.get_video(tg.sid, channel, msg, user=username(request))
    if not row or row.get("kind") != "book":
        return _json_error(404, "색인에 없는 웹툰 파일입니다.")
    if request.query.get("warm"):
        await tg.authorized_client()
        asyncio.ensure_future(tg.book_warm(channel, msg, row))
        return web.json_response({"success": True})
    try:
        _zf, pages = await tg.book_open(channel, msg, row)
    except telegram_src.TgError as e:
        return _json_error(502, str(e))
    return web.json_response({"success": True, "ready": True, "pages": [name for _info, name in pages], "item": row,
                              "series": telegram_src.series_of(tg.sid, channel, msg)})


@telegram_api
async def tg_book_page(request, tg):
    """웹툰 한 쪽 GET /api/tg/{sid}/book/{c}/{m}/{n} (n은 0부터) - 그 그림 부분만 텔레그램에서 받아 푼다"""
    channel, msg = _ids(request, tg)
    row = telegram_src.get_video(tg.sid, channel, msg)
    if not row or row.get("kind") != "book":
        return _json_error(404, "색인에 없는 웹툰 파일입니다.")
    try:
        data, ctype = await tg.book_page(channel, msg, row, int(request.match_info["n"]))
    except telegram_src.TgError as e:
        return _json_error(404, str(e))
    return web.Response(body=data, headers={"Content-Type": ctype, "Cache-Control": "private, max-age=604800, immutable",
                                            "X-Content-Type-Options": "nosniff"})


@telegram_api
async def tg_progress(request, tg):
    body = await _json_body(request)
    try:
        channel, msg = int(body.get("channel")), int(body.get("msg"))
    except (TypeError, ValueError):
        return _json_error(400, "channel/msg가 없습니다.")
    if channel not in _user_channels(request, tg):
        return _json_error(404, "설정에서 고르지 않은 채널입니다.")
    watched = body.get("watched")
    telegram_src.save_progress(tg.sid, channel, msg, body.get("position"), body.get("duration"),
                               None if watched is None else bool(watched), user=username(request))
    return web.json_response({"success": True})


# ---------------------------------------------------------------------------
# 로그인 / 사용자
# ---------------------------------------------------------------------------
def _set_session(request, resp, user, remember):
    resp.set_cookie(auth.COOKIE, auth.make_token(user, remember), httponly=True, samesite="Lax",
                    secure=request_is_https(request), path="/", max_age=auth.REMEMBER_SEC if remember else None)
    return resp


async def login_page(request):
    return _render_page("login.html", request.app[STATIC_TOKEN])


async def auth_state(request):
    user = auth.user_from_token(request.cookies.get(auth.COOKIE))
    return web.json_response({"success": True, "setup": auth.needs_setup(),
                              "user": auth.public_user(user) if user else None})


async def _verify_password(key, name, password):
    """비밀번호 확인 (실패 제한 포함). PBKDF2 계산은 스레드에서 - 이벤트 루프(다른 사람의 재생)를 막지 않게.
    확인 전에 실패로 먼저 적어 둔다 (동시에 여러 번 보내 제한을 넘기지 못하게) - 맞으면 지운다. 막혔으면 None 대신 False"""
    if auth.throttled(key):
        return False
    auth.record_failure(key)
    user = await asyncio.to_thread(auth.verify_password, name, password)
    if user:
        auth.clear_failures(key)
    else:
        await asyncio.sleep(0.5)  # 무작위 대입을 느리게
    return user


async def auth_login(request):
    body = await _json_body(request)
    user = await _verify_password(client_ip(request), body.get("username"), str(body.get("password") or ""))
    if user is False:
        return _json_error(429, "로그인 실패가 너무 많습니다. 10분 뒤에 다시 시도하세요.")
    if not user:
        return _json_error(401, "아이디 또는 비밀번호가 틀렸습니다.")
    return _set_session(request, web.json_response({"success": True, "user": auth.public_user(user)}),
                        user, bool(body.get("remember")))


async def auth_setup(request):
    """사용자가 하나도 없을 때만: 첫 관리자 만들기."""
    if not auth.needs_setup():
        return _json_error(403, "이미 관리자 계정이 있습니다.")
    body = await _json_body(request)
    try:
        auth.create_user(body.get("username"), str(body.get("password") or ""), "admin")
    except auth.AuthError as e:
        return _json_error(400, str(e))
    user = auth.find_user(body.get("username"))
    return _set_session(request, web.json_response({"success": True, "user": auth.public_user(user)}),
                        user, bool(body.get("remember")))


async def auth_logout(request):
    resp = web.json_response({"success": True})
    resp.del_cookie(auth.COOKIE, path="/")
    return resp


async def auth_me(request):
    return web.json_response({"success": True, "user": request.get("user")})


async def auth_password(request):
    """내 비밀번호 바꾸기 (지금 비밀번호 확인). 바꾸면 다른 기기의 로그인은 끊기고 이 기기는 새 쿠키."""
    body = await _json_body(request)
    name = username(request)
    ok = await _verify_password(f"pw:{name.lower()}", name, str(body.get("current") or ""))
    if ok is False:
        return _json_error(429, "비밀번호 확인 실패가 너무 많습니다. 10분 뒤에 다시 시도하세요.")
    if not ok:
        return _json_error(400, "지금 비밀번호가 틀렸습니다.")
    try:
        auth.update_user(name, password=str(body.get("new") or ""))
    except auth.AuthError as e:
        return _json_error(400, str(e))
    return _set_session(request, web.json_response({"success": True}), auth.find_user(name), True)


async def prefs_get(request):
    return web.json_response({"success": True, "prefs": prefs.get(username(request))})


async def prefs_put(request):
    try:
        mine = prefs.update(username(request), await _json_body(request))
    except ValueError as e:
        return _json_error(400, str(e))
    return web.json_response({"success": True, "prefs": mine})


@admin_only
async def users_list(request):
    return web.json_response({"success": True, "users": [auth.public_user(u) for u in auth.load_users()]})


@admin_only
async def users_create(request):
    body = await _json_body(request)
    try:
        user = auth.create_user(body.get("username"), str(body.get("password") or ""), body.get("role") or "user")
    except auth.AuthError as e:
        return _json_error(400, str(e))
    return web.json_response({"success": True, "user": user})


@admin_only
async def users_update(request):
    body = await _json_body(request)
    try:
        user = auth.update_user(request.match_info["name"],
                                password=str(body["password"]) if body.get("password") else None,
                                role=body.get("role"), acting=username(request),
                                access=body["access"] if "access" in body else False)
    except auth.AuthError as e:
        return _json_error(400, str(e))
    return web.json_response({"success": True, "user": user})


@admin_only
async def users_delete(request):
    try:
        auth.delete_user(request.match_info["name"], acting=username(request))
    except auth.AuthError as e:
        return _json_error(400, str(e))
    prefs.forget(request.match_info["name"])
    mcp.forget_user(request.match_info["name"])
    return web.json_response({"success": True})


# ---------------------------------------------------------------------------
# MCP - AI 앱(Claude 등)이 쓰는 도구 (mcp.py가 JSON-RPC와 토큰을 맡고, 여기는 도구가 하는 일)
# 토큰 주인(사용자)이 볼 수 있는 소스·라이브러리만. 읽기만 한다 (재생 기록을 바꾸거나 설정을 건드리지 않음).
# ---------------------------------------------------------------------------
MCP_LIMIT_MAX = 50


def _public_base(request):
    """화면 주소 (리버스 프록시 뒤면 X-Forwarded-* 를 따름)"""
    proto = request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip() or "http"
    host = request.headers.get("X-Forwarded-Host", request.host).split(",")[0].strip()
    return f"{proto}://{host}"


def _item_url(base, sid, item_id):
    return f"{base}/#/item/{quote(str(sid), safe='')}/{quote(str(item_id), safe=':')}"


def _mcp_limit(args, default=10):
    try:
        return max(1, min(MCP_LIMIT_MAX, int(args.get("limit") or default)))
    except (TypeError, ValueError):
        return default


def _mcp_sources(user, stype=None):
    return [s for s in config_store.load()["sources"]
            if auth.can_source(user, s["id"]) and (stype is None or s["type"] == stype)]


def _mcp_tg_channels(user, src):
    allowed = auth.allowed_libraries(user, src["id"])
    return [c for c in src.get("channels") or [] if allowed is None or str(c["id"]) in allowed]


def _mcp_tg_item(base, src, row):
    titles = {int(c["id"]): c.get("title", "") for c in src.get("channels") or []}
    kind = {"book": "webtoon", "image": "photo", "doc": "ebook", "audio": "music"}.get(row.get("kind"), "video")
    out = {"source": src["name"], "channel": titles.get(row["channel"], ""), "date": (row.get("date") or "")[:10]}
    s = row.get("series")
    if s:
        out.update(type=f"{kind}_series", title=s["title"], episodes=s["count"], unwatched=s["unwatched"],
                   url=_item_url(base, src["id"], f"series:{row['channel']}:{s['key']}"))
        return out
    out.update(type=kind, title=row.get("title", ""), url=_item_url(base, src["id"], f"{row['channel']}:{row['msg']}"))
    if row.get("duration"):
        if kind == "webtoon":
            out["pages"] = int(row["duration"])
        else:
            out["minutes"] = round(row["duration"] / 60)
        if row.get("position"):
            out["progress"] = round(min(1.0, row["position"] / row["duration"]), 2)
    if row.get("watched"):
        out["watched"] = True
    return out


async def _plex_json(app, cfg, src, path, params=None):
    hdrs = {**plex_headers(cfg, src.get("token")), "Accept": "application/json"}
    async with app[HTTP].get(f"{src['url']}{path}", params=params or {}, headers=hdrs,
                             ssl=None if src.get("verify_ssl", True) else False, timeout=ClientTimeout(total=15)) as r:
        if r.status >= 400:
            raise RuntimeError(f"Plex HTTP {r.status}")
        return await r.json(content_type=None)


def _plex_visible(data, user, src):
    """허락된 섹션 + 숨기지 않은 섹션의 항목만 [Metadata...]"""
    allowed = auth.allowed_libraries(user, src["id"])
    if allowed is not None:
        data = filter_plex_json(data, allowed)
    mc = (data or {}).get("MediaContainer") or {}
    items = list(mc.get("Metadata") or [])
    for hub in mc.get("Hub") or []:
        items += hub.get("Metadata") or []
    hidden = set(map(str, src.get("hidden_libraries") or []))
    default = mc.get("librarySectionID")
    return [m for m in items if isinstance(m, dict) and str(m.get("librarySectionID", default)) not in hidden]


def _mcp_plex_item(base, src, m):
    kind = m.get("type", "")
    title = m.get("title", "")
    if kind == "episode":
        title = f"{m.get('grandparentTitle', '')} S{m.get('parentIndex', '?')}E{m.get('index', '?')} {title}".strip()
    elif kind == "season":
        title = f"{m.get('parentTitle', '')} {title}".strip()
    elif kind in ("track", "album"):
        title = f"{m.get('grandparentTitle') or m.get('parentTitle', '')} - {title}".strip(" -")
    out = {"source": src["name"], "type": kind, "title": title, "url": _item_url(base, src["id"], m.get("ratingKey", ""))}
    if m.get("year"):
        out["year"] = m["year"]
    if m.get("librarySectionTitle"):
        out["library"] = m["librarySectionTitle"]
    if m.get("duration") and m.get("viewOffset"):
        out["progress"] = round(m["viewOffset"] / m["duration"], 2)
    if m.get("summary"):
        out["summary"] = m["summary"][:200]
    return out


async def _mcp_each(sources, fn):
    """소스마다 fn(src)를 동시에. 실패한 소스는 errors로 (하나가 안 돼도 나머지는 보여 줌)"""
    async def one(src):
        try:
            return src, await fn(src), None
        except Exception as e:
            return src, [], f"{src['name']}: {e}"
    got = await asyncio.gather(*(one(s) for s in sources))
    items = [it for _s, part, _e in got for it in part]
    errors = [e for _s, _p, e in got if e]
    return items, errors


async def _mcp_call(request, user, name, args):
    app, base, me = request.app, _public_base(request), user["username"]
    cfg = config_store.load()
    limit = _mcp_limit(args)
    if name == "get_status":
        up = app[UPDATES].info()
        return {"version": __version__, "update_available": up.get("newer", False), "latest_version": up.get("latest", ""),
                "user": me, "role": user["role"], "url": base,
                "sources": [{"id": s["id"], "type": s["type"], "name": s["name"]} for s in _mcp_sources(user)]}
    if name == "list_libraries":
        async def libs(src):
            if src["type"] == "plex":
                data = await _plex_json(app, cfg, src, "/library/sections")
                allowed = auth.allowed_libraries(user, src["id"])
                hidden = set(map(str, src.get("hidden_libraries") or []))
                dirs = ((data.get("MediaContainer") or {}).get("Directory")) or []
                return [{"source": src["name"], "library": d.get("title"), "type": d.get("type"),
                         "url": f"{base}/#/library/{quote(src['id'], safe='')}/{d.get('key')}"}
                        for d in dirs if str(d.get("key")) not in hidden and (allowed is None or str(d.get("key")) in allowed)]
            if src["type"] == "telegram":
                kinds = {"video": "영상", "image": "사진", "webtoon": "웹툰", "doc": "책(PDF·EPUB)", "music": "음악", "videolink": "영상+mp4 주소"}
                return [{"source": src["name"], "library": c.get("title"), "type": "telegram:" + (c.get("kind") or "video+photo"),
                         "kind": kinds.get(c.get("kind"), "영상+사진"),
                         "url": f"{base}/#/library/{quote(src['id'], safe='')}/{c['id']}"} for c in _mcp_tg_channels(user, src)]
            if src["type"] == "radio":
                stations = _mcp_stations(user, src)
                groups = collections.Counter(st.get("group") or "" for st in stations)
                return [{"source": src["name"], "library": g or "방송국", "type": "radio", "stations": n,
                         "url": f"{base}/#/library/{quote(src['id'], safe='')}/stations"} for g, n in groups.items()]
            return [{"source": src["name"], "library": "라이브 TV", "type": src["type"],
                     "url": f"{base}/#/live/{quote(src['id'], safe='')}"}]
        items, errors = await _mcp_each(_mcp_sources(user), libs)
        return {"libraries": items, "errors": errors}
    if name == "search":
        query = str(args.get("query") or "").strip()
        if not query:
            raise mcp.McpError(-32602, "query가 비었습니다.")
        q = query.casefold()

        async def find(src):
            if src["type"] == "plex":
                data = await _plex_json(app, cfg, src, "/hubs/search", {"query": query, "limit": limit})
                return [_mcp_plex_item(base, src, m) for m in _plex_visible(data, user, src)
                        if m.get("type") in ("movie", "show", "season", "episode", "artist", "album", "track")][:limit]
            if src["type"] == "telegram":
                chans = [int(c["id"]) for c in _mcp_tg_channels(user, src)]
                rows, _total = telegram_src.query_videos(src["id"], chans, limit=limit, q=query, user=me, kinds=_tg_kinds(src))
                return [_mcp_tg_item(base, src, r) for r in rows]
            if src["type"] == "radio":
                hits = [st for st in _mcp_stations(user, src)
                        if q in f"{st['name']} {st.get('subtitle', '')} {st.get('group', '')}".casefold()][:limit]
                return [_mcp_station(base, src, st) for st in hits]
            return []
        items, errors = await _mcp_each(_mcp_sources(user), find)
        return {"query": query, "results": items, "errors": errors}
    if name == "continue_watching":
        async def cont(src):
            if src["type"] == "plex":
                data = await _plex_json(app, cfg, src, "/library/onDeck", {"X-Plex-Container-Start": 0, "X-Plex-Container-Size": limit})
                return [_mcp_plex_item(base, src, m) for m in _plex_visible(data, user, src)][:limit]
            if src["type"] == "telegram":
                chans = [int(c["id"]) for c in _mcp_tg_channels(user, src)]
                return [_mcp_tg_item(base, src, r) for r in telegram_src.continue_watching(src["id"], chans, limit=limit, user=me)]
            return []
        items, errors = await _mcp_each(_mcp_sources(user), cont)
        return {"items": items[:limit * 2], "errors": errors}
    if name == "recently_added":
        only = str(args.get("source") or "")

        async def recent(src):
            if src["type"] == "plex":
                data = await _plex_json(app, cfg, src, "/library/recentlyAdded",
                                        {"X-Plex-Container-Start": 0, "X-Plex-Container-Size": limit})
                return [_mcp_plex_item(base, src, m) for m in _plex_visible(data, user, src)][:limit]
            if src["type"] == "telegram":
                chans = [int(c["id"]) for c in _mcp_tg_channels(user, src)]
                rows, _total = telegram_src.query_videos(src["id"], chans, limit=limit, user=me, kinds=_tg_kinds(src), group=True)
                return [_mcp_tg_item(base, src, r) for r in rows if r.get("kind") != "image"]
            return []
        items, errors = await _mcp_each([s for s in _mcp_sources(user) if not only or s["id"] == only], recent)
        return {"items": items, "errors": errors}
    if name == "radio_now_playing":
        q = str(args.get("query") or "").strip().casefold()
        picked = []
        for src in _mcp_sources(user, "radio"):
            for st in _mcp_stations(user, src):
                if not q or q in f"{st['name']} {st.get('subtitle', '')} {st.get('group', '')}".casefold():
                    picked.append((src, st))
        picked = picked[:limit]
        nows = await asyncio.gather(*(_radio_now(app, st) for _src, st in picked))
        return {"stations": [{**_mcp_station(base, src, st), "now_playing": n.get("text", ""),
                              "artist": n.get("artist", ""), "song": n.get("title", "")}
                             for (src, st), n in zip(picked, nows)]}
    if name == "now_watching":
        if user["role"] != "admin":
            raise mcp.McpError(-32602, "now_watching은 관리자의 토큰으로만 쓸 수 있습니다.")
        tg_sources = [s for s in cfg.get("sources", []) if s.get("type") == "telegram"]
        label = {"plex": "Plex 영상", "live": "라이브 TV·라디오", "podcast": "팟캐스트", "telegram": "텔레그램 영상"}
        known = {u["username"] for u in auth.load_users()}
        sessions, seen = [], set()
        for kind, who, what in app[ACTIVITY].active():
            title, source = "", ""
            if kind == "telegram":
                m = re.fullmatch(r"(-?\d+)/(\d+)", what)
                if m:   # 채널/메시지 번호 → 그 영상의 제목 (소스는 번호만으로는 몰라 차례로 찾는다)
                    for src in tg_sources:
                        row = await asyncio.to_thread(telegram_src.get_video, src["id"], int(m.group(1)), int(m.group(2)), who)
                        if row:
                            title, source = str(row.get("title") or ""), src.get("name", "")
                            break
                elif what.startswith("hls/"):
                    job = app[HLS_JOBS].get(what[4:])
                    title = str(getattr(job, "label", "") or "")
            entry = {"user": who if who in known else "", "kind": kind, "title": title or label.get(kind, kind), "source": source}
            if (entry["user"], entry["kind"], entry["title"]) in seen:   # 같은 영상의 직접 재생·변환이 겹치면 한 번만
                continue
            seen.add((entry["user"], entry["kind"], entry["title"]))
            sessions.append(entry)
        return {"sessions": sessions, "playing": len(sessions)}
    raise mcp.McpError(-32602, f"없는 도구입니다: {name}")


def _tg_kinds(src):
    return {int(c["id"]): c["kind"] for c in src.get("channels") or [] if c.get("kind") in telegram_src.CHANNEL_KINDS}


def _mcp_stations(user, src):
    allowed = auth.allowed_libraries(user, src["id"])
    return [st for st in src.get("stations") or [] if allowed is None or st["id"] in allowed]


def _mcp_station(base, src, st):
    return {"source": src["name"], "type": "radio", "title": st["name"], "group": st.get("group", ""),
            "url": f"{base}/#/library/{quote(src['id'], safe='')}/stations"}


async def mcp_endpoint(request):
    """POST /mcp (Authorization: Bearer 토큰) · POST /mcp/{token}. GET은 SSE를 안 쓰므로 405 (MCP 규칙)."""
    if request.method != "POST":
        return web.Response(status=405, headers={"Allow": "POST"})
    raw = request.match_info.get("token") or ""
    authz = request.headers.get("Authorization", "")
    if not raw and authz.lower().startswith("bearer "):
        raw = authz[7:].strip()
    rec = mcp.find_token(raw)
    user = auth.find_user(rec["user"]) if rec else None
    if not user:
        return web.json_response({"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "MCP 토큰이 맞지 않습니다."}},
                                 status=401, headers={"WWW-Authenticate": 'Bearer realm="YMPlayer"'})
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return web.json_response({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, status=400)
    pub = auth.public_user(user)

    async def call(name, args):
        return await _mcp_call(request, pub, name, args)
    if isinstance(body, list):   # 예전 규격의 묶음 요청
        out = [r for r in [await mcp.handle(m, call) for m in body] if r is not None]
        return web.json_response(out) if out else web.Response(status=202)
    resp = await mcp.handle(body, call)
    return web.json_response(resp) if resp is not None else web.Response(status=202)


@admin_only
async def admin_mcp_list(request):
    return web.json_response({"success": True, "tokens": mcp.list_tokens(), "url": f"{_public_base(request)}/mcp"})


@admin_only
async def admin_mcp_create(request):
    body = await _json_body(request)
    user = auth.find_user(body.get("user") or username(request))
    if not user:
        return _json_error(400, "그런 사용자가 없습니다.")
    try:
        raw, rec = mcp.create_token(body.get("name"), user["username"])
    except ValueError as e:
        return _json_error(400, str(e))
    base = _public_base(request)
    return web.json_response({"success": True, "token": raw, "item": rec, "url": f"{base}/mcp", "url_with_token": f"{base}/mcp/{raw}"})


@admin_only
async def admin_mcp_delete(request):
    if not mcp.delete_token(request.match_info["tid"]):
        return _json_error(404, "없는 토큰입니다.")
    return web.json_response({"success": True})


class _HideMcpToken(logging.Filter):
    """접속 기록에 /mcp/<토큰> 주소가 그대로 남지 않게"""
    _re = re.compile(r"/mcp/[A-Za-z0-9_\-]+")

    def filter(self, record):
        if isinstance(record.msg, str) and "/mcp/" in record.msg:
            record.msg = self._re.sub("/mcp/***", record.msg)
        return True


logging.getLogger("aiohttp.access").addFilter(_HideMcpToken())


# ---------------------------------------------------------------------------
# 상태 점검 / 백업·복원 (관리자)
# ---------------------------------------------------------------------------
async def _timed(coro):
    t0 = time.monotonic()
    try:
        ok, detail = await coro
    except asyncio.TimeoutError:
        ok, detail = False, "시간 초과"
    except Exception as e:
        ok, detail = False, f"{type(e).__name__}: {e}"
    return ok, detail, int((time.monotonic() - t0) * 1000)


async def _check_plex(request, cfg, src):
    hdrs = {**plex_headers(cfg, src.get("token")), "Accept": "application/json"}
    ssl = None if src.get("verify_ssl", True) else False
    http = request.app[HTTP]
    async with http.get(f"{src['url']}/identity", headers=hdrs, ssl=ssl, timeout=ClientTimeout(total=8)) as r:
        if r.status >= 400:
            return False, f"HTTP {r.status}"
        version = ((await r.json(content_type=None)).get("MediaContainer") or {}).get("version", "?")
    async with http.get(f"{src['url']}/library/sections", headers=hdrs, ssl=ssl, timeout=ClientTimeout(total=8)) as r:
        if r.status == 401:
            return False, f"Plex {version} - 토큰이 맞지 않습니다 (HTTP 401)"
        if r.status >= 400:
            return False, f"Plex {version} - 라이브러리 목록 HTTP {r.status}"
        dirs = ((await r.json(content_type=None)).get("MediaContainer") or {}).get("Directory") or []
    hidden = len(set(src.get("hidden_libraries") or []) & {str(d.get("key")) for d in dirs})
    return True, f"Plex {version} · 라이브러리 {len(dirs)}개" + (f" (숨김 {hidden})" if hidden else "")


async def _check_radio(request, src):
    stations = src.get("stations") or []
    nows = await asyncio.gather(*(_radio_now(request.app, st) for st in stations))
    with_info = sum(bool(n["text"]) for n in nows)
    return True, f"방송국 {len(stations)}개 · 곡 정보 받음 {with_info}개"


async def _check_kradio(request, src):
    """공중파 라디오: 채널 목록(공개 저장소)을 받을 수 있는지"""
    data = await request.app[KRADIO].stations(request.app[HTTP], force=True)
    n = len(data["stations"])
    if not n:
        return False, data["error"] or "채널이 0개입니다"
    regions = len({s["region"] for s in data["stations"]})
    note = f"채널 {n}개 · 지역 {regions}곳"
    return (False, f"{note} (이전 목록) - {data['error']}") if data["error"] else (True, note)


async def _check_bookoasis(request, src):
    try:
        await request.app[BOOKOASIS].of(src).login()
    except Exception as e:  # noqa: BLE001
        return False, f"로그인하지 못했습니다: {e}"
    return True, "로그인됨"


async def _check_shyni(request, src):
    try:
        libs = await request.app[SHYNI].of(src).json("GET", "libraries")
    except Exception as e:  # noqa: BLE001
        return False, f"연결하지 못했습니다: {e}"
    return True, f"로그인됨 · 라이브러리 {len(libs) if isinstance(libs, list) else 0}개"


async def _check_iptv(request, src):
    try:
        channels, report = await _load_m3u(request, src, timeout=15)
    except RuntimeError as e:
        return False, str(e)
    if not channels:
        return False, "채널이 0개입니다" + "".join(f" - {r['error']}" for r in report if r["error"])
    ok, mnote = _mcast_note(request, src, channels)
    if not ok:
        return False, mnote
    note = f"채널 {len(channels)}개" + (" · EPG 있음" if src.get("epg") else "") + mnote
    if len(report) > 1:
        ok = sum(r["ok"] for r in report)
        note += f" · M3U {ok}/{len(report)}개 받음"
        bad = [f"{r['url']}: {r['error']}" for r in report if not r["ok"]]
        if bad:
            note += " (" + "; ".join(bad) + ")"
    return True, note


async def _check_telegram(request, src):
    pool = request.app[TELEGRAM]
    tg = pool.get(src["id"])
    if tg is None or not tg.matches(src):
        tg = pool[src["id"]] = telegram_src.TelegramSource(src)
        tg.on_lost = _tg_forget_channel
    tg.set_channels(src)
    st = await asyncio.wait_for(tg.status(), 15)
    counts = telegram_src.index_counts(src["id"])
    total = sum(counts.values())
    if not st.get("authorized"):
        return False, st.get("error") or "로그인이 필요합니다 (설정 > 소스에서 로그인)"
    note = f"{st.get('name') or '로그인됨'} · 채널 {len(tg.channels)}개 · 색인한 영상 {total}개"
    if not st.get("fast_crypto"):
        note += " · cryptg 없음(느림)"
    return True, note


@admin_only
async def admin_status(request):
    cfg = config_store.load()

    async def one(src):
        if not src.get("enabled", True):
            return {"id": src["id"], "name": src["name"], "type": src["type"], "enabled": False,
                    "ok": None, "detail": "꺼 둠", "ms": 0}
        if src["type"] == "plex":
            coro = _check_plex(request, cfg, src)
        elif src["type"] == "iptv":
            coro = _check_iptv(request, src)
        elif src["type"] == "radio":
            coro = _check_radio(request, src)
        elif src["type"] == "podcast":
            coro = _check_podcast(request, src)
        elif src["type"] == "cctv":
            coro = _check_cctv(request, src)
        elif src["type"] == "brunch":
            coro = _check_brunch(request, src)
        elif src["type"] == "recipe":
            coro = _check_recipe(request, src)
        elif src["type"] in ("news", "rss"):
            coro = _check_news(request, src)
        elif src["type"] == "kradio":
            coro = _check_kradio(request, src)
        elif src["type"] == "bookoasis":
            coro = _check_bookoasis(request, src)
        elif src["type"] == "shyni":
            coro = _check_shyni(request, src)
        elif src["type"] == "telegram":
            coro = _check_telegram(request, src)
        else:   # 새 소스 종류에 점검이 아직 없을 때 (예전엔 모두 텔레그램으로 점검해 엉뚱한 오류가 났다)
            async def _none():
                return None, "점검 방법 없음"
            coro = _none()
        ok, detail, ms = await _timed(coro)
        return {"id": src["id"], "name": src["name"], "type": src["type"], "enabled": True,
                "ok": ok, "detail": detail, "ms": ms}

    sources = await asyncio.gather(*(one(s) for s in cfg["sources"]))
    users = auth.load_users()
    return web.json_response({"success": True, "server": {
        "version": __version__, "python": platform.python_version(), "uptime": int(time.time() - STARTED),
        "data_dir": config_store.DATA_DIR, "users": len(users),
        "admins": sum(u["role"] == "admin" for u in users),
        "cryptg": telegram_src.fast_crypto(), "telethon": telegram_src.available(),
        "cache": {**await asyncio.to_thread(media_cache.STORE.stats), "enabled": media_cache.STORE.enabled},
        "ffmpeg": transcode.available(), "transcoding": sum(p.returncode is None for p in request.app[TRANSCODES].values()),
    }, "sources": sources, "warnings": list(reversed(RECENT.items)),
        "slow": request.app[TIMINGS].top(10), "slow_since": int(request.app[TIMINGS].since)})


@admin_only
async def admin_logs(request):
    """최근 로그 (메모리) - ?after=마지막 id 로 새 줄만, level=WARNING 등, q=찾을 말"""
    qs = request.query
    try:
        after, limit = int(qs.get("after") or 0), max(1, min(int(qs.get("limit") or 500), 3000))
    except ValueError:
        raise web.HTTPBadRequest(text="after/limit는 숫자")
    rows = LOGS.query(after, qs.get("level", ""), qs.get("q", "").strip(), limit)
    return web.json_response({"success": True, "items": rows, "last": LOGS.seq, "keep": LOGS.items.maxlen,
                              "file": os.path.exists(log_file_path())})


@admin_only
async def admin_logs_download(request):
    """로그 파일 받기 (지난 것부터 이어 붙임). 파일이 없으면 메모리의 최근 로그"""
    path = log_file_path()
    parts = [f"{path}.{i}" for i in (3, 2, 1)] + [path]
    chunks = []
    for f in parts:
        if os.path.exists(f):
            with open(f, encoding="utf-8", errors="replace") as fp:
                chunks.append(fp.read())
    if not chunks:
        chunks = [f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(it['time']))} {it['level']} {it['logger']}: {it['message']}\n"
                  for it in LOGS.items]
    name = f"ymplayer-{time.strftime('%Y%m%d-%H%M%S')}.log"
    return web.Response(text="".join(chunks), content_type="text/plain", charset="utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})


@admin_only
async def admin_update_get(request):
    """GitHub에 새 버전이 있는지 (마지막으로 확인한 결과, 6시간마다 다시 봄)"""
    return web.json_response({"success": True, **request.app[UPDATES].info()})


@admin_only
async def admin_selfupdate_get(request):
    """화면에서 업데이트: 받을 커밋·진행 상황 (?fetch=1이면 GitHub에서 새로 받아 봄) - selfupdate.py"""
    fetch = request.query.get("fetch") == "1"
    return web.json_response(await asyncio.to_thread(selfupdate.status, fetch))


@admin_only
async def admin_selfupdate_post(request):
    """{action: update | rollback} - 받고 점검한 뒤 스스로 다시 시작 (실패하면 되돌림)"""
    body = await _json_body(request)
    try:
        await asyncio.to_thread(selfupdate.start, str(body.get("action") or "update"))
    except RuntimeError as e:
        return _json_error(400, str(e))
    return web.json_response({"success": True, "started": True})


@admin_only
async def admin_update_check(request):
    """지금 바로 GitHub 확인 ([지금 확인] 버튼)"""
    return web.json_response({"success": True, **await request.app[UPDATES].check(request.app[HTTP])})


@admin_only
async def admin_cache_get(request):
    cfg = config_store.load()
    return web.json_response({"success": True, "settings": media_cache.clean_settings(cfg.get("cache")),
                              "stats": await asyncio.to_thread(media_cache.STORE.stats)})


@admin_only
async def admin_cache_put(request):
    body = await _json_body(request)
    settings = media_cache.clean_settings(body)
    if settings["dir"]:
        try:
            os.makedirs(settings["dir"], exist_ok=True)
            probe_file = os.path.join(settings["dir"], ".write-test")
            with open(probe_file, "w") as f:
                f.write("ok")
            os.remove(probe_file)
        except OSError as e:
            return _json_error(400, f"캐시 폴더에 쓸 수 없습니다: {e}")
    cfg = config_store.load()
    cfg["cache"] = settings
    config_store.save(cfg)
    media_cache.STORE.configure(settings)
    return web.json_response({"success": True, "settings": settings,
                              "stats": await asyncio.to_thread(media_cache.STORE.stats)})


@admin_only
async def admin_cache_clear(request):
    await asyncio.to_thread(media_cache.STORE.clear)
    request.app[PLEX_FILES].clear()
    log.warning("관리자 %s가 동영상 캐시를 비웠습니다", username(request))
    return web.json_response({"success": True, "stats": await asyncio.to_thread(media_cache.STORE.stats)})


# ---- Plex 새 동영상 -> 텔레그램 채널 자동 올리기 -------------------------------------
def _make_posters(app):
    def tg_for(sid):
        src = config_store.get_source(config_store.load(), sid)
        if not src or src.get("type") != "telegram":
            raise RuntimeError("텔레그램 소스를 찾을 수 없습니다.")
        return _tg_source(app, src)
    return tg_posters.TgPosters(tg_for, lambda: app[HTTP])


async def activity_get(request):
    """GET /api/activity -> {"success", "playing", "by": {"plex", "telegram", "live"}}
    X-Activity-Token(= MP_ACTIVITY_TOKEN)으로, 또는 관리자 로그인으로"""
    if not (request.get("activity_token") or _activity_token_ok(request) or is_admin(request)):
        return _json_error(403, "관리자만 볼 수 있습니다.")
    return web.json_response({"success": True, **request.app[ACTIVITY].snapshot()})


async def activity_report(request):
    """POST /api/activity/report {event: stall|retry, kind: plex|telegram|live} - 재생기가 버벅임을 알린다 (로그인한 사용자)"""
    body = await _json_body(request)
    ok = request.app[ACTIVITY].report(username(request) or client_ip(request), str(body.get("event") or ""), str(body.get("kind") or ""))
    return web.json_response({"success": ok})


# ---- 공통 설정 (모든 사용자에게 적용) ------------------------------------------------
def _apply_general(app, raw):
    st = config_store.clean_general(raw)
    telegram_src.HIDE_BL = st["hide_bl_gl"]
    if st["hide_bl_gl"]:   # 작품 정보 파일(웹툰명.yaml)의 장르를 아직 안 봤으면 뒤에서 읽어 둔다
        for tg in list(app[TELEGRAM].values()):
            tg.background(("meta_flags",), tg.scan_meta_flags)
    return st


@admin_only
async def admin_general_get(request):
    return web.json_response({"success": True, "settings": config_store.clean_general(config_store.load().get("general"))})


@admin_only
async def admin_general_put(request):
    body = await _json_body(request)
    cfg = config_store.load()
    cfg["general"] = config_store.clean_general({**(cfg.get("general") or {}), **body})
    config_store.save(cfg)
    return web.json_response({"success": True, "settings": _apply_general(request.app, cfg["general"])})


# ---- 디스코드 채널 새 글 (아래쪽 흐르는 글) -------------------------------------------
async def ticker_get(request):
    """?after=마지막으로 받은 seq&boot=서버 켠 시각. 처음(after 없음)이면 방금 올라온 것 몇 개"""
    feed = request.app[DISCORD]
    st = discord_feed.clean_settings(config_store.load().get("discord"))
    after = request.query.get("after")
    if request.query.get("boot") != str(feed.boot) or not str(after or "").isdigit():
        after = None
    items = feed.since(int(after) if after is not None else None)   # 꺼져 있으면 받아 온 글이 없다 (관리자의 시험 글만)
    return web.json_response({"success": True, "enabled": st["enabled"], "boot": feed.boot, "latest": feed.seq,
                              "items": items, "repeat": st["repeat"], "speed": st["speed"]})


def _discord_state(request):
    feed = request.app[DISCORD]
    return {"success": True, "settings": discord_feed.public_settings(config_store.load().get("discord")), "status": feed.status}


@admin_only
async def admin_discord_get(request):
    return web.json_response(_discord_state(request))


@admin_only
async def admin_discord_put(request):
    body = await _json_body(request)
    cfg = config_store.load()
    try:
        cfg["discord"] = discord_feed.clean_settings(body, cfg.get("discord"))
    except ValueError as e:
        return _json_error(400, str(e))
    config_store.save(cfg)
    request.app[DISCORD].reconfigure()
    await asyncio.sleep(1.5)   # 바로 한 번 확인해 본 결과(채널 이름·오류)를 같이 돌려주려고
    return web.json_response(_discord_state(request))


@admin_only
async def admin_discord_test(request):
    """흐르는 글이 어떻게 보이는지 시험 글 하나"""
    request.app[DISCORD].add("#시험", username(request), "흐르는 글 시험입니다. 디스코드 채널에 새 글이 올라오면 이렇게 보입니다.")
    return web.json_response({"success": True})


# ---- 화면 이름/아이콘 (관리자가 바꿈) --------------------------------------------
# 이름은 config.json의 branding.title, 아이콘은 data/brand_icon.<확장자> (그림 파일만 - SVG는 스크립트를 품을 수 있어 받지 않음)
DEFAULT_TITLE = PRODUCT
BRAND_ICON_MAX = 512 * 1024
_ICON_TYPES = {  # 파일 머리 -> (확장자, Content-Type)
    b"\x89PNG\r\n\x1a\n": ("png", "image/png"),
    b"\xff\xd8\xff": ("jpg", "image/jpeg"),
    b"GIF87a": ("gif", "image/gif"),
    b"GIF89a": ("gif", "image/gif"),
    b"\x00\x00\x01\x00": ("ico", "image/x-icon"),
}


def _icon_kind(data):
    for magic, kind in _ICON_TYPES.items():
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ("webp", "image/webp")
    return None


def _brand_icon_path():
    for ext, _ct in set(_ICON_TYPES.values()) | {("webp", "image/webp")}:
        path = os.path.join(config_store.DATA_DIR, f"brand_icon.{ext}")
        if os.path.exists(path):
            return path
    return None


def branding_info():
    b = config_store.load().get("branding") or {}
    icon = _brand_icon_path()
    version = int(os.path.getmtime(icon)) if icon else 0
    title = b.get("title") or ""
    if title == "Yume Player":  # 예전 이름을 그대로 저장해 둔 경우는 새 기본 이름으로
        title = ""
    return {"title": title or DEFAULT_TITLE, "icon_url": f"/brand/icon?v={version}" if icon else None,
            "theme": b.get("theme") if b.get("theme") in prefs.THEMES else "cinema",   # 관리자가 안 골랐으면 넷플릭스풍
            "accent": b.get("accent") if b.get("accent") in prefs.ACCENTS else "amber",
            "show_version": b.get("show_version", True) is not False, "version": __version__}


def _clean_branding(raw, old=None):
    """branding 설정 검사. 보낸 항목만 바꾸고 나머지는 old 그대로. 잘못된 값은 ValueError."""
    out = dict(old or {})
    if "title" in raw:
        title = str(raw.get("title") or "").strip()
        if len(title) > 40:
            raise ValueError("이름은 40자까지 쓸 수 있습니다.")
        out["title"] = title
    if "show_version" in raw:
        out["show_version"] = bool(raw.get("show_version"))
    for key, options in (("theme", prefs.THEMES), ("accent", prefs.ACCENTS)):
        if key in raw:
            value = str(raw.get(key) or "")
            if value and value not in options:
                raise ValueError(f"알 수 없는 {key}: {value}")
            out[key] = value
    return out


async def branding_get(request):
    return web.json_response({"success": True, **branding_info()}, headers={"Cache-Control": "no-cache"})


async def brand_icon(request):
    path = _brand_icon_path()
    if not path:
        return web.Response(status=404)
    ext = path.rsplit(".", 1)[1]
    ctype = next(ct for e, ct in list(_ICON_TYPES.values()) + [("webp", "image/webp")] if e == ext)
    return web.FileResponse(path, headers={"Content-Type": ctype, "Cache-Control": "public, max-age=86400",
                                           "X-Content-Type-Options": "nosniff"})


@admin_only
async def branding_put(request):
    body = await _json_body(request)
    cfg = config_store.load()
    try:
        cfg["branding"] = _clean_branding(body, cfg.get("branding"))
    except ValueError as e:
        return _json_error(400, str(e))
    config_store.save(cfg)
    return web.json_response({"success": True, **branding_info()})


@admin_only
async def branding_icon_put(request):
    data = await request.content.read(BRAND_ICON_MAX + 1)
    if len(data) > BRAND_ICON_MAX:
        return _json_error(400, "아이콘 파일은 512KB까지 올릴 수 있습니다.")
    kind = _icon_kind(data)
    if not kind:
        return _json_error(400, "PNG, JPG, GIF, WebP, ICO 그림만 올릴 수 있습니다.")
    old = _brand_icon_path()
    if old:
        os.remove(old)
    os.makedirs(config_store.DATA_DIR, exist_ok=True)
    with open(os.path.join(config_store.DATA_DIR, f"brand_icon.{kind[0]}"), "wb") as f:
        f.write(data)
    return web.json_response({"success": True, **branding_info()})


@admin_only
async def branding_icon_delete(request):
    old = _brand_icon_path()
    if old:
        os.remove(old)
    return web.json_response({"success": True, **branding_info()})


BACKUP_FORMAT = "ym_player-backup"


@admin_only
async def admin_backup(request):
    """설정(토큰 포함) + 사용자(비밀번호 해시) + 사용자별 즐겨찾기. 텔레그램 로그인/색인은 안 들어감."""
    data = {"format": BACKUP_FORMAT, "version": 1, "created": int(time.time()),
            "config": config_store.load(), "users": auth.load_users(), "prefs": prefs.load_all()}
    icon = _brand_icon_path()
    if icon:
        with open(icon, "rb") as f:
            data["brand_icon"] = base64.b64encode(f.read()).decode()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return web.json_response(data, dumps=lambda o: json.dumps(o, ensure_ascii=False, indent=2), headers={
        "Content-Disposition": f'attachment; filename="ym_player-backup-{stamp}.json"', "Cache-Control": "no-store"})


@admin_only
async def admin_restore(request):
    body = await _json_body(request)
    if body.get("format") != BACKUP_FORMAT:
        return _json_error(400, "YMPlayer 백업 파일이 아닙니다.")
    try:
        raw_cfg = body.get("config") or {}
        cfg = config_store.replace_sources({"client_id": str(raw_cfg.get("client_id") or ""), "sources": []},
                                           raw_cfg.get("sources") or [])
        if not cfg["client_id"]:
            cfg["client_id"] = config_store.load()["client_id"]
        if "cache" in raw_cfg:
            cfg["cache"] = media_cache.clean_settings(raw_cfg.get("cache"))
        if isinstance(raw_cfg.get("general"), dict):
            cfg["general"] = config_store.clean_general(raw_cfg["general"])
        if isinstance(raw_cfg.get("discord"), dict):
            cfg["discord"] = discord_feed.clean_settings(raw_cfg["discord"])
        if isinstance(raw_cfg.get("branding"), dict):
            raw_b = raw_cfg["branding"]
            cfg["branding"] = _clean_branding({"title": str(raw_b.get("title") or "")[:40],
                                               **{k: raw_b[k] for k in ("theme", "accent", "show_version") if k in raw_b}})
        users = auth.clean_backup_users(body.get("users"))
        icon = base64.b64decode(body["brand_icon"], validate=True) if body.get("brand_icon") else None
        if icon is not None and (len(icon) > BRAND_ICON_MAX or not _icon_kind(icon)):
            raise ValueError("아이콘 그림이 올바르지 않습니다.")
    except (ValueError, auth.AuthError, binascii.Error) as e:
        return _json_error(400, f"백업 내용이 올바르지 않습니다: {e}")
    old_tg = {s["id"] for s in config_store.load().get("sources", []) if s.get("type") == "telegram"}
    config_store.save(cfg)
    media_cache.STORE.configure(cfg.get("cache"))
    request.app[DISCORD].reconfigure()
    _apply_general(request.app, cfg.get("general"))
    auth.save_users(users)
    prefs.replace_all(body.get("prefs") if isinstance(body.get("prefs"), dict) else {})
    old_icon = _brand_icon_path()
    if old_icon:
        os.remove(old_icon)
    if icon is not None:
        with open(os.path.join(config_store.DATA_DIR, f"brand_icon.{_icon_kind(icon)[0]}"), "wb") as f:
            f.write(icon)
    request.app[CHANNEL_CACHE].clear()
    request.app[EPG_CACHE].clear()
    request.app[PLEX_SECTIONS].clear()
    for sid in old_tg | {s["id"] for s in cfg["sources"] if s.get("type") == "telegram"}:
        tg = request.app[TELEGRAM].pop(sid, None)
        if tg is not None:
            asyncio.ensure_future(tg.close())  # 바뀐 API ID로 다시 연결되게 (세션 파일은 그대로)
    log.warning("관리자 %s가 백업을 복원했습니다 (소스 %d개, 사용자 %d명)", username(request), len(cfg["sources"]), len(users))
    me = auth.find_user(username(request))
    return web.json_response({"success": True, "sources": len(cfg["sources"]), "users": len(users),
                              "still_logged_in": bool(me and me.get("role") == "admin")})


# ---------------------------------------------------------------------------
# 앱
# ---------------------------------------------------------------------------
async def index(request):
    return _render_page("index.html", request.app[STATIC_TOKEN])


# 기본 아이콘 (초승달 + 재생). 화면 안에서는 색을 강조색 변수로 칠해 테마를 따르고, 브라우저 탭은 주황 고정
DEFAULT_FAVICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E"
                   "%3Crect width='64' height='64' rx='15' fill='%23e5a00d'/%3E"
                   "%3Ccircle cx='27' cy='33' r='19' fill='%23141517'/%3E"
                   "%3Ccircle cx='37' cy='26' r='15.5' fill='%23e5a00d'/%3E"
                   "%3Cpath d='M33 19.5v15l12.5-7.5z' fill='%23141517'/%3E%3C/svg%3E")
LOGO_SVG = ('<svg class="logo" viewBox="0 0 64 64" aria-hidden="true">'
            '<rect class="logo-bg" width="64" height="64" rx="15"/>'
            '<circle class="logo-ink" cx="27" cy="33" r="19"/>'
            '<circle class="logo-bg" cx="37" cy="26" r="15.5"/>'
            '<path class="logo-ink" d="M33 19.5v15l12.5-7.5z"/></svg>')


def version_short(version=__version__):
    """배지에 쓸 버전 ("1.1.1" 그대로 - 작은 수정도 보이게)."""
    return version


def brand_mark_html(icon_url, show_version=True):
    inner = f'<img src="{html.escape(icon_url)}" alt="">' if icon_url else LOGO_SVG
    badge = f'<span class="brand-ver">{html.escape(version_short())}</span>' if show_version else ""
    return f'<span class="brand-mark{" has-img" if icon_url else ""}">{inner}{badge}</span>'


def static_token():
    """화면 파일(web/) 전체의 지문. 파일이 바뀌면(업데이트) 값이 바뀐다."""
    h = hashlib.sha1()
    for root, _dirs, files in sorted(os.walk(WEB_DIR)):
        for fn in sorted(files):
            path = os.path.join(root, fn)
            st = os.stat(path)
            h.update(f"{os.path.relpath(path, WEB_DIR)}:{st.st_size}:{st.st_mtime_ns}".encode())
    return h.hexdigest()[:10]


STATIC_TOKEN = web.AppKey("static_token", str)
TIMINGS = web.AppKey("timings", perf.Timings)   # 라우트마다 걸린 시간 (설정 > 상태의 느린 요청)


async def versioned_static(request):
    """/s/{지문}/js/app.js -> web/js/app.js. 주소에 지문이 들어 있어 파일이 바뀌면 주소도 바뀌므로 오래 캐시해도 된다.
    (예전엔 /static/만 있고 캐시 지시가 없어서, Safari가 업데이트 뒤에도 옛 화면 코드를 며칠씩 썼다)"""
    rel = request.match_info["path"]
    path = os.path.realpath(os.path.join(WEB_DIR, rel))
    if not path.startswith(os.path.realpath(WEB_DIR) + os.sep) or not os.path.isfile(path):
        return web.Response(status=404)
    current = request.match_info["token"] == request.app[STATIC_TOKEN]
    headers = {"Cache-Control": "public, max-age=31536000, immutable" if current else "no-cache"}
    # JS·CSS는 압축본을 한 번 만들어 기억해 두고 (요청마다 압축하지 않게)
    return perf.static_gzip(request, path, headers) or web.FileResponse(path, headers=headers)


async def _static_no_cache(request, response):
    """옛 주소(/static/)로 받는 파일은 매번 바뀌었는지 확인하게 (바뀌지 않았으면 304라 가볍다)."""
    if request.path.startswith("/static/") and "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache"


def _render_page(name, token=""):
    """index.html/login.html에 관리자가 정한 이름과 아이콘을 넣어서 (처음 그릴 때부터 바른 이름이 보이게).
    화면 파일 주소는 지문이 들어간 /s/{지문}/로 바꿔서, 업데이트하면 브라우저가 새 파일을 받게 한다."""
    with open(os.path.join(WEB_DIR, name), encoding="utf-8") as f:
        page = f.read()
    b = branding_info()
    page = page.replace("__APPLE_ICON__", html.escape(b["icon_url"] or "/static/img/apple-touch-icon.png"))   # (아래에서 /s/{지문}/으로)
    if token:
        page = page.replace('"/static/', f'"/s/{token}/')
    page = (page.replace("__BRAND_TITLE__", html.escape(b["title"]))
                .replace("__BRAND_FAVICON__", html.escape(b["icon_url"] or DEFAULT_FAVICON))
                .replace("__BRAND_MARK__", brand_mark_html(b["icon_url"], b["show_version"]))
                .replace("__THEME__", b["theme"]).replace("__ACCENT__", b["accent"])
                .replace("__VERSION__", html.escape(__version__)))
    return web.Response(text=page, content_type="text/html", headers={"Cache-Control": "no-cache"})


async def pwa_manifest(request):
    """앱 설치(PWA) 정보: 이름·아이콘(관리자가 올린 아이콘이 있으면 그것)·전체 화면으로 열기"""
    b = branding_info()
    if b["icon_url"]:
        kind = _icon_kind(open(_brand_icon_path(), "rb").read(64)) or ("png", "image/png")
        icons = [{"src": b["icon_url"], "sizes": "any", "type": kind[1], "purpose": "any"}]
    else:
        base = f"/s/{request.app[STATIC_TOKEN]}/img"
        icons = [{"src": f"{base}/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                 {"src": f"{base}/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                 {"src": f"{base}/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}]
    body = {"name": b["title"], "short_name": b["title"][:12], "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#141517", "theme_color": "#141517", "lang": "ko", "icons": icons}
    return web.Response(text=json.dumps(body, ensure_ascii=False), content_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


# 화면 파일 저장(서비스 워커): 지문이 붙은 화면 파일(/s/{지문}/…)만 기기에 저장해 두고 다음부터 바로 꺼내 쓴다.
# 화면(HTML)·API·영상·그림은 저장하지 않는다 (로그인·새 내용이 늘 서버에서 오게). 업데이트하면 지문이 바뀌어 옛 것은 지운다.
_SW_JS = r"""// YMPlayer 서비스 워커 (server.py가 만듦)
const CACHE = 'ymp-__TOKEN__';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k.startsWith('ymp-') && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim())));
// 클라우드 직접 재생 (cloudplay.py): /api/cloud-play/sw/<키> -> 구글 드라이브에서 바로 (토큰은 Authorization 헤더로,
// 범위 요청 그대로). 영상은 YMPlayer 서버를 거치지 않는다. 안 되면 502 -> 재생기가 보던 자리에서 Plex로
const CLOUD = new Map();
async function cloudAuth(key, fresh) {
    const c = CLOUD.get(key);
    if (c && !fresh && c.exp - Date.now() > 120000) return c;
    const r = await fetch('/api/cloud-play/auth/' + key, { credentials: 'same-origin', cache: 'no-store' });
    if (!r.ok) throw new Error('auth ' + r.status);
    const d = await r.json();
    d.exp = Date.now() + d.expires_in * 1000;
    CLOUD.set(key, d);
    return d;
}
async function cloudFetch(req, key) {
    let a;
    try { a = await cloudAuth(key, false); } catch (err) { return new Response('', { status: 502 }); }
    const size = a.size;
    if (!size) return new Response('', { status: 502 });
    const m = /bytes=(\d+)-(\d*)/.exec(req.headers.get('Range') || '');
    const start = m ? Number(m[1]) : 0;
    const end = Math.min(m && m[2] ? Number(m[2]) : size - 1, size - 1);
    if (start > end) return new Response('', { status: 416, headers: { 'Content-Range': 'bytes */' + size } });
    const get = (tok) => fetch(a.url, { headers: { Authorization: 'Bearer ' + tok, Range: 'bytes=' + start + '-' + end },
                                        mode: 'cors', credentials: 'omit', cache: 'no-store' });
    let res;
    try {
        res = await get(a.token);
        if (res.status === 401) { a = await cloudAuth(key, true); res = await get(a.token); }
    } catch (err) { return new Response('', { status: 502 }); }
    if (res.status !== 200 && res.status !== 206) return new Response('', { status: 502 });
    const headers = { 'Content-Type': a.type, 'Accept-Ranges': 'bytes', 'Content-Length': String(end - start + 1) };
    if (m) headers['Content-Range'] = 'bytes ' + start + '-' + end + '/' + size;
    return new Response(res.body, { status: m ? 206 : 200, headers });
}
self.addEventListener('fetch', (e) => {
    const req = e.request;
    const url = new URL(req.url);
    const cloud = /^\/api\/cloud-play\/sw\/([0-9a-f]{20})$/.exec(url.pathname);
    if (cloud && req.method === 'GET' && url.origin === self.location.origin) { e.respondWith(cloudFetch(req, cloud[1])); return; }
    if (req.method !== 'GET' || url.origin !== self.location.origin || !url.pathname.startsWith('/s/__TOKEN__/')) return;
    e.respondWith(caches.open(CACHE).then(async (cache) => {
        const hit = await cache.match(req);
        if (hit) return hit;
        const res = await fetch(req);
        if (res.ok) cache.put(req, res.clone());
        return res;
    }));
});
"""


async def service_worker(request):
    return web.Response(text=_SW_JS.replace("__TOKEN__", request.app[STATIC_TOKEN]), content_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


WARM_TASK = web.AppKey("warm_task", asyncio.Task)
WARM_DELAY_SEC = 3


async def _warm_up(app):
    """서버를 켠 뒤 뒤에서 미리 준비: IPTV 채널 목록·편성표(디스크에 남은 것이 오래됐으면 새로), 텔레그램 조각 묶음,
    그래픽 인코더 확인 - 서버를 다시 켠 직후 처음 여는 사람이 기다리지 않게. 실패해도 그 화면을 열 때 다시 한다"""
    await asyncio.sleep(WARM_DELAY_SEC)
    cfg = config_store.load()
    for src in cfg.get("sources", []):
        if not src.get("enabled", True):
            continue
        try:
            if src["type"] == "iptv" and (src.get("m3u") or src.get("m3u_text")):
                await _iptv_channels_cached(app, src)
                if _has_epg(src) and (src.get("epg") or _web_epg(src) or epgmaker.xml_mtime()):
                    await _iptv_epg_cached(app, src)
            elif src["type"] == "telegram" and src.get("channels"):
                await asyncio.to_thread(telegram_src.warm_part_groups, src["id"], [c["id"] for c in src["channels"]])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.info("미리 준비 실패 (%s): %s", src.get("name"), e)


async def _on_startup(app):
    app[HTTP] = ClientSession(auto_decompress=True)
    app[STREAM_POLICY] = netguard.Policy(lambda: _stream_allowed_hosts(app))
    app[STREAM_WARMED] = []
    app[HTTP_GUARDED] = ClientSession(auto_decompress=True, connector=TCPConnector(
        resolver=netguard.GuardResolver(app[STREAM_POLICY]), use_dns_cache=False))
    media_cache.STORE.configure(config_store.load().get("cache"))
    _apply_general(app, config_store.load().get("general"))
    shutil.rmtree(_hls_root(), ignore_errors=True)  # 지난번에 남은 HLS 변환 파일
    # 서버를 끄거나 죽어서 남은 작업 파일: 만들다 만 MP4(.part), 예전 자동 올리기(지금은 tgup)의 작업 폴더
    n_part = mp4cache.sweep_partial()
    tg_tmp = os.path.join(config_store.DATA_DIR, "plex_to_tg_tmp")
    n_tg = len(os.listdir(tg_tmp)) if os.path.isdir(tg_tmp) else 0
    shutil.rmtree(tg_tmp, ignore_errors=True)
    if n_part or n_tg:
        log.info("지난번에 남은 작업 파일 정리: 만들다 만 MP4 %d개, 자동 올리기 임시 폴더 %d개", n_part, n_tg)
    app[HLS_SWEEPER] = asyncio.ensure_future(_hls_sweeper(app))
    # 텔레그램 사본 찾기 색인을 뒤에서 미리 (색인이 크면 몇 초 - 첫 재생이 기다리지 않게)
    if any(s.get("type") == "telegram" for s in config_store.load().get("sources", [])):
        asyncio.get_running_loop().run_in_executor(None, telegram_src.warm_copy_index)
    cloudplay.CLOUD.http = app[HTTP]   # 드라이브 안 복사를 드라이브 API로 바로
    app[EPG_MAKER_TASK] = asyncio.ensure_future(_epg_maker_loop(app))   # 내장 EPG: 매일 정한 시각에 (epgmaker.py)
    app[DVR_TASK] = asyncio.ensure_future(app[DVR].loop())   # 녹화: 예약 시각에 시작·끝, 매회 녹화 규칙 (dvr.py)
    app[CLOUD_TASK] = asyncio.ensure_future(cloudplay.CLOUD.loop())   # 30분마다 지난 클라우드 재생 복사본 정리
    app[MEMTRIM_TASK] = asyncio.ensure_future(memtrim.loop())   # 10분마다 쓰고 난 메모리를 OS에 (스왑 줄이기)
    app[UPDATE_TASK] = asyncio.ensure_future(app[UPDATES].loop(app[HTTP]))
    app[DISCORD_TASK] = asyncio.ensure_future(app[DISCORD].loop(app[HTTP]))
    app[POSTERS_TASK] = asyncio.ensure_future(app[POSTERS].loop())
    app[WARM_TASK] = asyncio.ensure_future(_warm_up(app))
    if app[REQUIRE_AUTH]:
        made = auth.bootstrap_from_env()
        if made:
            log.info("MP_USER로 첫 관리자 '%s'를 만들었습니다.", made["username"])
        admins = [u["username"] for u in auth.load_users() if u["role"] == "admin"]
        telegram_src.MIGRATE_USER = admins[0] if admins else ""


async def iptv_chat_url(request):
    """GET /api/iptv/{sid}/chat-url[?refresh=1] -> {"url": 채팅 페이지 주소} - 설정의 사이트·공지 채널에서 찾은 것 (10분 기억).
    브라우저가 이 주소를 iframe으로 바로 연다 (서버는 채팅을 중계하지 않음)"""
    src = _source_or_404(request.match_info["sid"], "iptv", request)
    try:
        url = await request.app[CHAT_FINDER].find(src, force=request.query.get("refresh") == "1")
    except chatfind.ChatFindError as e:
        return _json_error(502, f"채팅 주소를 찾지 못했습니다: {e}")
    return web.json_response({"success": True, "url": url})


@admin_only
async def iptv_chat_url_send(request):
    """POST /api/iptv/{sid}/chat-url {url} - 북마크 [채팅 주소 보내기]가 관리자 브라우저에서 찾은 채팅 주소를 저장
    (서버가 사이트를 열 수 없을 때). 설정한 채팅 호스트의 http(s) 주소만"""
    src = _source_or_404(request.match_info["sid"], "iptv", request)
    body = await _json_body(request)
    try:
        url = chatfind.check_sent(body.get("url"), src.get("chat_host") or "")
    except chatfind.ChatFindError as e:
        return _json_error(400, str(e))
    await asyncio.to_thread(chatfind.save_sent, src["id"], url)
    return web.json_response({"success": True, "url": url, "source": src["name"]})


async def _on_cleanup(app):
    await app[CHAT_FINDER].close()
    for task in (app.get(HLS_SWEEPER), app.get(UPDATE_TASK), app.get(DISCORD_TASK), app.get(POSTERS_TASK), app.get(WARM_TASK), app.get(MEMTRIM_TASK), app.get(CLOUD_TASK), app.get(EPG_MAKER_TASK)):
        if task:
            task.cancel()
    for job in list(app[HLS_JOBS].values()):
        await _hls_stop(app, job)
    for proc in list(app[TRANSCODES].values()):
        if proc.returncode is None:
            proc.kill()
    for tok in list(app[CAST].sessions):   # (리시버로 보내던 ffmpeg)
        app[CAST]._drop(tok)
    if app.get(DVR_TASK):
        app[DVR_TASK].cancel()
    await app[DVR].close()   # (녹화 중인 ffmpeg는 재생목록을 마무리하고 끝냄 - 다시 켜면 이어서)
    app[UDP].close()
    await app[HTTP].close()
    if HTTP_GUARDED in app:
        await app[HTTP_GUARDED].close()
    await app[BOOKOASIS].close()
    await app[SHYNI].close()
    for tg in list(app[TELEGRAM].values()):
        try:
            await tg.close()
        except Exception:
            pass


def create_app(require_auth=True):
    """require_auth=False는 테스트용 (모든 요청을 관리자로 본다)."""
    tracker = activity.Activity()
    timings = perf.Timings()
    # 맨 바깥: 응답 압축(gzip)과 걸린 시간 재기 / 재생 현황은 로그인한 다음에 센다 (누가 = 사용자 이름, 로그인을 안 쓰면 접속 주소)
    app = web.Application(middlewares=[perf.middleware(timings), auth_middleware,
                                       activity.middleware(tracker, lambda r: username(r) or (r.remote or ""))],
                          client_max_size=8 * 1024 * 1024)
    app[ACTIVITY] = tracker
    # 화면 업데이트 확인 창에 보일 "지금 하는 일" (재생 중인 스트림)
    selfupdate.set_busy(lambda: [f"재생 중: {who or '?'} - {what}" for _k, who, what in tracker.active()][:10])
    app[TIMINGS] = timings
    root = logging.getLogger()
    if RECENT not in root.handlers:
        root.addHandler(RECENT)
    if LOGS not in root.handlers:
        root.addHandler(LOGS)
    app[REQUIRE_AUTH] = require_auth
    app[CHANNEL_CACHE] = {}
    app[SWR_TASKS] = {}
    app[EPG_CACHE] = {}
    app[UDP] = udpcast.Hub()
    app[EPG_MAKER] = epgmaker.EpgMaker()
    app[DVR] = dvr.Dvr(_dvr_resolver(app), _dvr_programmes(app))
    app[DVR_BASE] = []
    app[CAST] = dlna.CastManager()
    app[TELEGRAM] = {}
    app[PLEX_SECTIONS] = {}
    app[TG_INTERNAL] = {}
    app[TG_INTERNAL_ERR] = {}
    app[TG_PLAY_ERR] = {}
    app[TRANSCODES] = {}
    app[PROBES] = {}
    app[ISUBS] = {}
    app[HLS_JOBS] = {}
    app[UPDATES] = updates.UpdateChecker()
    app[DISCORD] = discord_feed.Feed()
    app[POSTERS] = _make_posters(app)
    app[RADIO_NOW] = {}
    app[RADIO_JOBS] = {}
    app[RADIO_ART] = {}
    app[PODCAST] = podcast.FeedCache()
    app[BOOKOASIS] = bookoasis.Clients()
    app[SHYNI] = shyni.Clients(persist=_shyni_persist)
    app[KRADIO] = kradio.Directory()
    app[LIVETV] = livetv.Directory()
    app[PODCAST_LOCKS] = {}
    app[CCTV_CACHE] = {}
    app[BRUNCH] = brunch.Brunch(lambda: app[HTTP])
    app[RECIPES] = recipe.Recipes(lambda: app[HTTP])
    app[NEWS_CACHE] = {}
    app[NEWS_LOCKS] = {}
    app[NEWS_LOGOS] = {}
    app[CHAT_FINDER] = chatfind.ChatFinder()
    app[CCTV_LOCKS] = {}
    app[PLEX_FILES] = {}
    app[STATIC_TOKEN] = static_token()
    app.on_response_prepare.append(_static_no_cache)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)

    app.router.add_get("/", index)
    app.router.add_get("/login", login_page)
    app.router.add_get("/api/auth/state", auth_state)
    app.router.add_post("/api/auth/login", auth_login)
    app.router.add_post("/api/auth/setup", auth_setup)
    app.router.add_post("/api/auth/logout", auth_logout)
    app.router.add_get("/api/auth/me", auth_me)
    app.router.add_post("/api/auth/password", auth_password)
    app.router.add_get("/api/me/prefs", prefs_get)
    app.router.add_put("/api/me/prefs", prefs_put)
    app.router.add_get("/api/branding", branding_get)
    app.router.add_get("/brand/icon", brand_icon)
    app.router.add_get("/manifest.webmanifest", pwa_manifest)
    app.router.add_get("/sw.js", service_worker)
    app.router.add_put("/api/admin/branding", branding_put)
    app.router.add_put("/api/admin/branding/icon", branding_icon_put)
    app.router.add_delete("/api/admin/branding/icon", branding_icon_delete)
    app.router.add_get("/api/admin/status", admin_status)
    app.router.add_get("/api/admin/logs", admin_logs)
    app.router.add_get("/api/admin/logs/download", admin_logs_download)
    app.router.add_get("/api/admin/backup", admin_backup)
    app.router.add_get("/api/admin/update", admin_update_get)
    app.router.add_get("/api/admin/selfupdate", admin_selfupdate_get)
    app.router.add_post("/api/admin/selfupdate", admin_selfupdate_post)
    app.router.add_get("/api/admin/mcp", admin_mcp_list)
    app.router.add_post("/api/admin/mcp", admin_mcp_create)
    app.router.add_delete("/api/admin/mcp/{tid}", admin_mcp_delete)
    app.router.add_route("*", "/mcp", mcp_endpoint)
    app.router.add_route("*", "/mcp/{token}", mcp_endpoint)
    app.router.add_post("/api/admin/update/check", admin_update_check)
    app.router.add_get("/api/admin/cache", admin_cache_get)
    app.router.add_get("/api/admin/cloud-play", admin_cloud_play_get)
    app.router.add_put("/api/admin/cloud-play", admin_cloud_play_put)
    app.router.add_post("/api/admin/cloud-play/test", admin_cloud_play_test)
    app.router.add_get("/api/cloud-play", cloud_play_info)
    app.router.add_post(r"/api/cloud-play/{sid}", cloud_play_prepare)
    app.router.add_get(r"/api/cloud-play/sw/{key:[0-9a-f]{20}}", cloud_play_sw)
    app.router.add_get(r"/api/cloud-play/auth/{key:[0-9a-f]{20}}", cloud_play_auth)
    app.router.add_get(r"/api/cloud-play/go/{key:[0-9a-f]{20}}", cloud_play_go)
    app.router.add_get("/api/ticker", ticker_get)
    app.router.add_get("/api/admin/general", admin_general_get)
    app.router.add_get("/api/activity", activity_get)
    app.router.add_post("/api/activity/report", activity_report)
    app.router.add_put("/api/admin/general", admin_general_put)
    app.router.add_get("/api/admin/discord", admin_discord_get)
    app.router.add_put("/api/admin/discord", admin_discord_put)
    app.router.add_post("/api/admin/discord/test", admin_discord_test)
    app.router.add_put("/api/admin/cache", admin_cache_put)
    app.router.add_delete("/api/admin/cache", admin_cache_clear)
    app.router.add_post("/api/admin/restore", admin_restore)
    app.router.add_get("/api/users", users_list)
    app.router.add_post("/api/users", users_create)
    app.router.add_put("/api/users/{name}", users_update)
    app.router.add_delete("/api/users/{name}", users_delete)
    app.router.add_get("/api/config", get_config)
    app.router.add_put("/api/config", put_config)
    app.router.add_get("/api/iptv/{sid}/channels", iptv_channels)
    app.router.add_get("/api/iptv/{sid}/epg", iptv_epg)
    app.router.add_get("/api/iptv/{sid}/chat-url", iptv_chat_url)
    app.router.add_post("/api/iptv/{sid}/chat-url", iptv_chat_url_send)
    app.router.add_get("/api/stream", stream_proxy)
    app.router.add_get("/api/stream/probe", stream_probe)
    app.router.add_get("/api/dvr", dvr_list)
    app.router.add_post("/api/dvr/recs", dvr_add)
    app.router.add_post(r"/api/dvr/recs/{rid:[a-z0-9]{8,16}}/stop", dvr_stop)
    app.router.add_post(r"/api/dvr/recs/{rid:[a-z0-9]{8,16}}/keep", dvr_keep)
    app.router.add_delete(r"/api/dvr/recs/{rid:[a-z0-9]{8,16}}", dvr_delete)
    app.router.add_get(r"/api/dvr/recs/{rid:[a-z0-9]{8,16}}/index.m3u8", dvr_playlist)
    app.router.add_get(r"/api/dvr/recs/{rid:[a-z0-9]{8,16}}/download", dvr_download)
    app.router.add_get(r"/api/dvr/recs/{rid:[a-z0-9]{8,16}}/{seg:seg_\d{5,}\.ts}", dvr_segment)
    app.router.add_post("/api/dvr/rules", dvr_rule_add)
    app.router.add_delete(r"/api/dvr/rules/{rid:[a-z0-9]{8,16}}", dvr_rule_delete)
    app.router.add_put("/api/dvr/settings", dvr_settings_save)
    app.router.add_post("/api/ext/token", ext_token)
    app.router.add_get("/api/iptv/{sid}/vlc.m3u", iptv_vlc_m3u)
    app.router.add_get(r"/api/iptv/{sid}/mcast/{key:[0-9a-f]{10}}", iptv_mcast)
    app.router.add_get(r"/api/iptv/{sid}/live/{prov:kbs|mbc|sbs|wavve}/{ch:[\w.\-]{1,40}}", iptv_live)
    app.router.add_get(r"/api/iptv/{sid}/live/{prov:kbs|mbc|sbs|wavve}/{ch:[\w.\-]{1,40}}/v/{v:\d{1,3}}.m3u8", iptv_live)
    app.router.add_get("/api/admin/iptv-priority", admin_iptv_priority)
    app.router.add_put("/api/admin/iptv-priority", admin_iptv_priority_save)
    app.router.add_get("/api/admin/epg-maker", admin_epg_maker)
    app.router.add_put("/api/admin/epg-maker", admin_epg_maker_save)
    app.router.add_post("/api/admin/epg-maker/run", admin_epg_maker_run)
    app.router.add_get("/api/epg/xmltv.xml", epg_xmltv)
    app.router.add_get("/api/cast/receivers", cast_receivers)
    app.router.add_post("/api/cast/start", cast_start)
    app.router.add_post("/api/cast/stop", cast_stop)
    app.router.add_route("*", "/api/cast/volume", cast_volume)
    app.router.add_get(r"/cast/{token:[\w\-]{10,60}}.mp3", cast_stream)   # (HEAD도 - aiohttp가 GET에 붙여 줌)
    app.router.add_get("/api/admin/cast", admin_cast)
    app.router.add_put("/api/admin/cast", admin_cast)
    app.router.add_get("/api/radio/{sid}/now", radio_now)
    app.router.add_get("/api/podcast/{sid}/shows", podcast_shows)
    app.router.add_get("/api/cctv/{sid}/cams", cctv_cams)
    app.router.add_get("/api/brunch/{sid}/list", brunch_list)
    app.router.add_get(r"/api/brunch/{sid}/article/{user:[A-Za-z0-9]{1,40}}/{no:\d{1,10}}", brunch_article)
    app.router.add_get("/api/recipe/{sid}/list", recipe_list)
    app.router.add_get("/api/admin/news/outlets", news_outlets)
    app.router.add_get("/api/news/{sid}/libs", news_libs)
    app.router.add_get("/api/news/{sid}/items", news_items)
    app.router.add_get("/api/news/{sid}/item", news_item)
    app.router.add_get("/api/news/{sid}/logo/{key}", news_logo)
    app.router.add_get(r"/api/recipe/{sid}/item/{rid:\d{1,12}}", recipe_item)
    app.router.add_get(r"/api/cctv/{sid}/live/{cid:[0-9a-f]{10}}", cctv_live)
    app.router.add_get("/api/podcast/{sid}/home", podcast_home)
    app.router.add_get(r"/api/podcast/{sid}/show/{fid:[0-9a-f]{10}}", podcast_show)
    app.router.add_get(r"/api/podcast/{sid}/episode/{fid:[0-9a-f]{10}}/{eid:[0-9a-f]{12}}", podcast_episode)
    app.router.add_get(r"/api/podcast/{sid}/audio/{fid:[0-9a-f]{10}}/{eid:[0-9a-f]{12}}", podcast_audio)
    app.router.add_get("/api/kradio/{sid}/stations", kradio_stations)
    app.router.add_get(r"/api/kradio/{sid}/live/{station:[\w.\-]+}", kradio_live)
    app.router.add_post("/api/bo/{sid}/progress", bookoasis_progress)
    app.router.add_get("/api/bo/{sid}/series-cover", bookoasis_series_cover)
    app.router.add_get("/api/bo/{sid}/plugin/{pid}", bookoasis_plugin_frame)
    app.router.add_post("/api/bo/{sid}/api/media/context-menu/book/plugins/action", bookoasis_plugin_action)
    app.router.add_get("/api/bo/{sid}/{tail:.+}", bookoasis_proxy)
    app.router.add_post("/api/admin/bookoasis/plugins", admin_bookoasis_plugins)
    app.router.add_post("/api/admin/bookoasis/test", admin_bookoasis_test)
    app.router.add_post("/api/shyni/{sid}/play", shyni_play)
    app.router.add_post("/api/shyni/{sid}/progress", shyni_progress)
    app.router.add_get("/api/shyni/{sid}/{tail:.+}", shyni_proxy)
    app.router.add_post("/api/admin/shyni/test", admin_shyni_test)
    app.router.add_post("/api/podcast/{sid}/progress", podcast_progress)
    app.router.add_post("/api/podcast/{sid}/watched", podcast_watched)
    app.router.add_get("/api/admin/podcast/search", admin_podcast_search)
    app.router.add_post("/api/admin/podcast/probe", admin_podcast_probe)
    app.router.add_post("/api/plex-auth/pin", plex_pin_create)
    app.router.add_get("/api/plex-auth/pin/{pin_id}", plex_pin_check)
    app.router.add_get("/api/plex-sub/{sid}", plex_subtitle)
    app.router.add_get("/api/tg/{sid}/status", tg_status)
    app.router.add_post("/api/tg/{sid}/code", tg_code)
    app.router.add_post("/api/tg/{sid}/sign-in", tg_sign_in)
    app.router.add_post("/api/tg/{sid}/logout", tg_logout)
    app.router.add_get("/api/tg/{sid}/channels", tg_channels)
    app.router.add_get("/api/tg/{sid}/videos", tg_videos)
    app.router.add_get("/api/tg/{sid}/random", tg_random)
    app.router.add_post("/api/tg/{sid}/refresh", tg_refresh)
    app.router.add_post("/api/mp4/plex/{sid}", mp4_plex)
    app.router.add_post(r"/api/mp4/tg/{sid}/{channel:-?\d+}/{msg:\d+}", mp4_tg)
    app.router.add_get("/api/mp4/job/{key}", mp4_job)
    app.router.add_get(r"/api/mp4/file/{key:[0-9a-f]{24}}.mp4", mp4_file)
    app.router.add_get("/api/tg/{sid}/home", tg_home)
    app.router.add_get(r"/api/tg/{sid}/video/{channel:-?\d+}/{msg:\d+}", tg_video)
    app.router.add_get(r"/api/tg/{sid}/stream/{channel:-?\d+}/{msg:\d+}", tg_stream)
    app.router.add_get(r"/api/tg/{sid}/transcode/{channel:-?\d+}/{msg:\d+}", tg_transcode)
    app.router.add_get(r"/api/tg/{sid}/play-error/{channel:-?\d+}/{msg:\d+}", tg_play_error)
    app.router.add_post(r"/api/tg/{sid}/hls/{channel:-?\d+}/{msg:\d+}", tg_hls_start)
    app.router.add_get("/api/tg-hls/{job}/{name}", tg_hls_file)
    app.router.add_post(r"/api/tg/{sid}/probe/{channel:-?\d+}/{msg:\d+}", tg_probe)
    app.router.add_get("/internal/tg/{token}", internal_tg)
    app.router.add_get(r"/api/tg/{sid}/thumb/{channel:-?\d+}/{msg:\d+}", tg_thumb)
    app.router.add_get(r"/api/tg/{sid}/image/{channel:-?\d+}/{msg:\d+}", tg_image)
    app.router.add_get(r"/api/tg/{sid}/sub/{channel:-?\d+}/{msg:\d+}", tg_subtitle)
    app.router.add_get(r"/api/tg/{sid}/isub/{channel:-?\d+}/{msg:\d+}/{index:\d+}", tg_inner_subtitle)
    app.router.add_get(r"/api/tg/{sid}/series/{channel:-?\d+}", tg_series)
    app.router.add_get(r"/api/tg/{sid}/artists/{channel:-?\d+}", tg_artists)
    app.router.add_get(r"/api/tg/{sid}/series-cover/{channel:-?\d+}", tg_series_cover)
    app.router.add_get(r"/api/tg/{sid}/book/{channel:-?\d+}/{msg:\d+}", tg_book)
    app.router.add_get(r"/api/tg/{sid}/book/{channel:-?\d+}/{msg:\d+}/{n:\d+}", tg_book_page)
    app.router.add_get(r"/api/tg/{sid}/meta/{channel:-?\d+}/{msg:\d+}", tg_meta)
    app.router.add_get(r"/api/tg/{sid}/meta/{channel:-?\d+}", tg_meta)
    app.router.add_get("/api/tg/{sid}/meta-search", tg_meta_search)
    app.router.add_get(r"/api/tg/{sid}/plex-art/{name:[0-9a-f]{16}\.jpg}", tg_plex_art)
    app.router.add_post("/api/tg/{sid}/meta-fix", tg_meta_fix)
    app.router.add_post("/api/tg/{sid}/progress", tg_progress)
    app.router.add_get(r"/api/plex-tg/{sid}/{key:\d+}", plex_tg_copy)
    app.router.add_get("/api/copies/tg", copies_tg)
    app.router.add_route("*", "/api/plex/{sid}/{tail:.*}", plex_proxy)
    app.router.add_get("/s/{token}/{path:.+}", versioned_static)
    app.router.add_static("/static/", WEB_DIR, show_index=False)
    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    setup_file_log()
    host = os.environ.get("MP_HOST", "127.0.0.1")
    port = int(os.environ.get("MP_PORT", "8899"))
    if host not in ("127.0.0.1", "localhost", "::1") and auth.needs_setup() and not (
            os.environ.get("MP_USER") and os.environ.get("MP_PASSWORD")):
        log.warning("MP_HOST=%s 로 열었고 아직 사용자가 없습니다 - 가장 먼저 접속한 사람이 관리자 계정을 만들게 됩니다. "
                    "바로 접속해서 관리자를 만들거나 MP_USER/MP_PASSWORD를 넣고 시작하세요.", host)
    # 화면에서 업데이트한 뒤: 자기에게 SIGTERM -> run_app이 정상 종료 -> 같은 프로세스를 새 코드로 다시 띄움 (selfupdate.py)
    import signal
    selfupdate.set_restart(lambda: os.kill(os.getpid(), signal.SIGTERM))
    web.run_app(create_app(), host=host, port=port, print=lambda *_: log.info("YMPlayer %s: http://%s:%d", __version__, host, port))
    if selfupdate.restart_pending():
        selfupdate.exec_self()


if __name__ == "__main__":
    main()
