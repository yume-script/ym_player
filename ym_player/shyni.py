"""Shyni 소스 - Shyni 서버의 영화·TV·음악을 YMPlayer에서 찾아 보고 듣는다.

연결: 설정에 넣은 Shyni 주소와 계정으로 이 서버가 로그인(POST /auth/login)해서 세션 토큰을 들고 있고
(Authorization: Bearer), 브라우저의 요청(/api/shyni/{소스}/…)을 Shyni의 정해진 읽기 주소로만 이어 준다
(Plex·BookOasis 소스와 같은 방식 - 계정과 토큰은 브라우저로 안 나간다).
  목록   /libraries · /libraries/{id}/movies|shows|albums · …/shows/{id}/episodes · …/albums/{id}/tracks
  홈     /home/sections · /continue-watching       검색 /search
  재생   POST /stream-ticket/{part} -> /stream/{part}?ticket=  (원본)
         POST /transcode/{part}/hls -> /transcode/hls/{세션}/index.m3u8?ticket=  (Shyni가 변환)
  자막   /subtitles/{part} · /subtitles/track/{id}.vtt?ticket=     그림 /media-assets/image?src=
보던 위치는 Shyni에 그 계정으로 저장한다 (POST /playback/progress) -> YMPlayer 사용자가 여럿이어도 Shyni에는 한 계정의 기록.
(Shyni 0.3.0-beta.14 API로 만들었다 - Shyni가 바뀌면 여기만 맞추면 된다)
"""
import asyncio
import base64
import hashlib
import hmac
import logging
import re
import struct
import time
from urllib.parse import quote, urlencode, urlsplit

from aiohttp import ClientSession, ClientTimeout, CookieJar
from yarl import URL

log = logging.getLogger("ym_player.shyni")

UA = "YMPlayer (Shyni source)"
PLAY_MODES = ("auto", "hls")   # auto: 원본 먼저(브라우저가 못 열면 Shyni 변환), hls: 처음부터 Shyni 변환
# 이어 줄 수 있는 읽기 주소 (GET)
ALLOW_GET = [re.compile(p) for p in (
    r"^libraries$",
    r"^libraries/\d+/(movies|shows|albums|artists|collections|search)$",
    r"^libraries/\d+/(movies|shows|albums|artists)/\d+$",
    r"^libraries/\d+/shows/\d+/(seasons|episodes)$",
    r"^libraries/\d+/shows/\d+/seasons/\d+/episodes$",
    r"^libraries/\d+/(albums/\d+/tracks|artists/\d+/albums)$",
    r"^libraries/\d+/items/\d+/primary_part$",
    r"^(home/layout|home/sections|continue-watching|search|playback/progress|server/info|auth/me)$",
    r"^subtitles/\d+$",
    r"^subtitles/track/\d+\.vtt$",
    r"^stream/\d+$",
    r"^transcode/hls/[\w\-]+/[\w.\-]+$",
    r"^media-assets/image$",
    r"^api/metadata/discover/image$",
    r"^image-proxy/local/[\w.\-]+$",                       # Shyni가 보관한 그림 (포스터를 Shyni에 저장해 둔 작품)
    r"^libraries/\d+/items/\d+/local-extras/\d+/thumb$",
)]
IMAGES = re.compile(r"^(media-assets/image|api/metadata/discover/image|image-proxy/local/.+|libraries/\d+/items/\d+/local-extras/\d+/thumb)$")
# 재생 파일 (오래 걸리는 응답 - 시간 제한 없이 흘려 보낸다)
STREAMING = re.compile(r"^(stream/\d+|transcode/hls/.+)$")


def clean_settings(raw, old):
    """소스 설정: 주소·계정(비밀번호는 비워 두면 기존 값), 재생 방식"""
    url = str(raw.get("url") or "").strip().rstrip("/")
    if not re.match(r"^https?://[^\s/]+", url):
        raise ValueError("Shyni 주소는 http:// 또는 https://로 시작해야 합니다.")
    username = str(raw.get("username") or "").strip()[:80]
    if not username:
        raise ValueError("Shyni 아이디가 비어 있습니다.")
    password = str(raw.get("password") or "")[:200] or (old or {}).get("password", "")
    mode = str(raw.get("play_mode") or "auto")
    old = old or {}
    # 2단계 인증: TOTP 비밀 키(선택 - 있으면 코드를 스스로 만든다, 비우면 기존 값, totp_secret_clear면 지움)
    secret = norm_secret(raw.get("totp_secret") or "")
    if raw.get("totp_secret") and not secret:
        raise ValueError("TOTP 비밀 키 형식이 맞지 않습니다 (인증 앱에 넣은 base32 글자: A-Z, 2-7).")
    if raw.get("totp_secret_clear"):
        secret = ""
    elif not secret:
        secret = old.get("totp_secret", "")
    # 로그인 유지 (이 서버가 받아 둔 세션·신뢰 기기 쿠키) - 주소나 아이디가 바뀌면 버린다. 브라우저에서는 못 넣는다
    same = old.get("url") == url and old.get("username") == username
    keep = {k: old[k] for k in ("session_token", "trust_cookies") if same and old.get(k)}
    hidden = raw.get("hidden_libraries") or []
    hidden = sorted({str(k).strip() for k in hidden if str(k).strip().isdigit()}, key=int) if isinstance(hidden, list) else []
    return {"url": url, "username": username, "password": password, "verify_ssl": bool(raw.get("verify_ssl", True)),
            "play_mode": mode if mode in PLAY_MODES else "auto", "hidden_libraries": hidden, "totp_secret": secret, **keep}


def norm_secret(s):
    """TOTP 비밀 키: 공백·하이픈 빼고 대문자 base32 (otpauth:// 주소면 secret= 값). 틀리면 "" """
    s = str(s or "").strip()
    m = re.search(r"[?&]secret=([^&]+)", s)
    if m:
        s = m.group(1)
    s = re.sub(r"[\s\-]", "", s).upper().rstrip("=")
    if not s or not re.fullmatch(r"[A-Z2-7]{16,128}", s):
        return ""
    try:
        base64.b32decode(s + "=" * (-len(s) % 8))
    except Exception:  # noqa: BLE001
        return ""
    return s


def totp(secret, at=None, digits=6, step=30):
    """RFC 6238 TOTP (인증 앱과 같은 6자리 코드)"""
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    counter = int((time.time() if at is None else at) // step)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    code = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def allowed(tail):
    return ".." not in tail and any(p.match(tail) for p in ALLOW_GET)


def library_of(tail):
    """주소 꼬리의 라이브러리 id ("libraries/12/…" -> "12", 없으면 "")"""
    m = re.match(r"^libraries/(\d+)/", tail)
    return m.group(1) if m else ""


def hidden_ids(src, views=None, feeds=()):
    """가져오지 않기로 한 라이브러리 id와 그 보기(view) id들 (보기 id는 보통 라이브러리 id와 같다).
    홈 전용 보기(feeds)는 홈 줄이 쓰므로 막지 않는다"""
    ids = {str(x) for x in src.get("hidden_libraries") or []} - {str(x) for x in feeds}
    return ids | {str(v) for k, v in (views or {}).items() if str(k) in ids and v is not None}


def filter_json(tail, data, hidden):
    """목록 응답에서 가져오지 않기로 한 라이브러리의 것을 뺀다 (라이브러리 목록·홈 섹션·검색·이어보기)"""
    if not hidden:
        return data

    def keep(x):
        if not isinstance(x, dict):
            return True
        for k in ("library_id", "library_view_id", "source_library_view_id"):
            if x.get(k) is not None and str(x[k]) in hidden:
                return False
        return True
    if tail == "libraries" and isinstance(data, list):
        return [x for x in data if not (isinstance(x, dict) and str(x.get("id")) in hidden)]
    if tail == "search" and isinstance(data, list):
        return [x for x in data if keep(x)]
    if tail == "home/sections" and isinstance(data, dict):
        secs = []
        for s in data.get("sections") or []:
            if isinstance(s, dict):
                views = [str(v) for v in s.get("library_view_ids") or []]
                if views and all(v in hidden for v in views):
                    continue
                s = {**s, "items": [x for x in s.get("items") or [] if keep(x)]}
            secs.append(s)
        return {**data, "sections": secs}
    if tail == "continue-watching" and isinstance(data, dict):
        return {**data, "items": [x for x in data.get("items") or [] if keep(x)]}
    return data


FILTERED = ("libraries", "search", "home/sections", "continue-watching")


def home_feed_ids(libs, layout, sections=None):
    """Shyni 홈 섹션이 쓰는 홈 전용 보기("최근 추가된 영화" 같은 라이브러리) id들.
    같은 이름의 홈 섹션이 그 보기를 쓰면 홈 전용으로 본다 (Shyni 앱 사이드바에 안 나오는 것) - 이름만 같거나 보기만 같으면 아님.
    섹션 종류(preset_key)를 알면 "최근 추가"(recent_…) 섹션만 홈 전용 - 사용자가 라이브러리를 홈에 올린 섹션
    ("드라마 방영중"처럼 이름·보기가 라이브러리와 같은 것)은 진짜 라이브러리라 사이드바에 그대로 둔다"""
    secs = [s for s in ((layout or {}).get("sections") if isinstance(layout, dict) else None) or [] if isinstance(s, dict)]
    more = [s for s in ((sections or {}).get("sections") if isinstance(sections, dict) else None) or [] if isinstance(s, dict)]
    presets = {}                                  # 섹션 id·제목 -> preset_key (홈 구성에 없으면 홈 섹션 목록에서)
    for s in secs + more:
        if s.get("preset_key") is None:
            continue
        for k in (("id", s.get("id")), ("title", str(s.get("title") or "").strip())):
            if k[1] not in (None, ""):
                presets.setdefault(k, str(s.get("preset_key") or ""))
    known = bool(presets)

    def preset(s):
        if s.get("preset_key") is not None:
            return str(s.get("preset_key") or "")
        return presets.get(("id", s.get("id")), presets.get(("title", str(s.get("title") or "").strip()), ""))
    out = set()
    for lib in libs if isinstance(libs, list) else []:
        if not isinstance(lib, dict):
            continue
        name = str(lib.get("name") or "").strip()
        views = {str(lib.get("library_view_id")), str(lib.get("id"))}
        for s in secs:
            if str(s.get("title") or "").strip() == name and views & {str(v) for v in s.get("library_view_ids") or []}:
                if not known or preset(s).startswith("recent_"):
                    out.add(str(lib.get("id")))
    return out


def rewrite_playlist(text, sid):
    """HLS 목록 안의 Shyni 주소(/transcode/…, 바깥 주소면 그 경로)를 이 서버의 중계 주소로. 상대 주소는 그대로 둬도 중계를 거친다"""
    def fix(line):
        s = line.strip()
        if not s or s.startswith("#"):
            # #EXT-X-KEY / #EXT-X-MAP 의 URI="…"
            return re.sub(r'URI="(/[^"]+)"', lambda m: f'URI="/api/shyni/{sid}{m.group(1)}"', line)
        if s.startswith(("http://", "https://")):
            u = urlsplit(s)
            return f"/api/shyni/{sid}{u.path}" + (f"?{u.query}" if u.query else "")
        if s.startswith("/"):
            return f"/api/shyni/{sid}{s}"
        return line
    return "\n".join(fix(x) for x in text.split("\n"))


def find_string(obj, test, depth=0):
    """응답(JSON) 어딘가의 문자열 중 test를 만족하는 첫 것 (Shyni 응답 모양이 버전마다 조금씩 달라서)"""
    if depth > 4:
        return None
    if isinstance(obj, str):
        return obj if test(obj) else None
    if isinstance(obj, dict):
        for v in obj.values():
            r = find_string(v, test, depth + 1)
            if r:
                return r
    if isinstance(obj, list):
        for v in obj[:20]:
            r = find_string(v, test, depth + 1)
            if r:
                return r
    return None


def ticket_of(resp):
    """POST /stream-ticket 응답 -> 티켓 문자열"""
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        for k in ("ticket", "stream_ticket", "media_ticket", "token"):
            if isinstance(resp.get(k), str) and resp[k]:
                return resp[k]
        url = find_string(resp, lambda s: "ticket=" in s)
        if url:
            m = re.search(r"[?&]ticket=([^&#]+)", url)
            if m:
                return m.group(1)
    return ""


def hls_path(resp, ticket):
    """POST /transcode/{part}/hls 응답 -> Shyni 쪽 재생목록 경로(+쿼리) "/transcode/hls/…/index.m3u8?ticket=…" """
    p = find_string(resp, lambda s: ".m3u8" in s)
    if not p and isinstance(resp, dict) and resp.get("session_id"):
        p = f"/transcode/hls/{resp['session_id']}/index.m3u8"
    if not p:
        return ""
    if p.startswith(("http://", "https://")):
        u = urlsplit(p)
        p = u.path + (f"?{u.query}" if u.query else "")
    if not p.startswith("/"):
        p = "/" + p
    if "ticket=" not in p and ticket:
        p += ("&" if "?" in p else "?") + "ticket=" + quote(ticket, safe="")
    return p


def progress_body(body):
    """브라우저가 보낸 보던 위치 -> Shyni POST /playback/progress 내용. 모르는 모양이면 ValueError"""
    try:
        out = {"part_id": int(body["part_id"]), "position_ms": max(0, int(float(body.get("position_ms") or 0)))}
        for k in ("metadata_item_id", "library_view_id", "view_item_id", "duration_ms"):
            if body.get(k) not in (None, ""):
                out[k] = int(float(body[k]))
        state = str(body.get("state") or "")
        if state:
            if state not in ("playing", "paused", "stopped", "completed"):
                raise ValueError
            out["state"] = state
        return out
    except (KeyError, TypeError, ValueError):
        raise ValueError("보던 위치 형식이 맞지 않습니다.")


class LoginError(Exception):
    pass


class NeedCode(LoginError):
    """2단계 인증 코드가 필요한데 TOTP 비밀 키도, 신뢰된 세션도 없을 때"""
    def __init__(self):
        super().__init__("2단계 인증 코드가 필요합니다 - 설정 > 소스 > Shyni에서 인증 앱의 6자리 코드를 넣고 [연결 확인]을 누르면 "
                         "이 서버가 로그인을 유지합니다 (또는 TOTP 비밀 키를 저장해 두면 코드를 스스로 만듭니다).")


class Client:
    """소스 하나의 Shyni 연결 (세션 토큰 하나, 로그인은 필요할 때)"""

    def __init__(self, src):
        self.key = client_key(src)
        self.base = src["url"]
        self.username, self.password = src["username"], src.get("password", "")
        self.totp_secret = src.get("totp_secret", "")
        self.ssl = None if src.get("verify_ssl", True) else False
        self.http = None
        self.token = str(src.get("session_token") or "")          # 저장해 둔 세션이 있으면 그것부터 (401이면 다시 로그인)
        self.logged_at = time.time() if self.token else 0.0
        self.cookies = dict(src.get("trust_cookies") or {})       # 신뢰 기기 쿠키 (2단계 인증을 다시 안 묻게)
        self.on_auth = None                                       # 새로 로그인하면 불림 (token, cookies) - 서버가 설정에 저장
        self.views = {}          # 라이브러리 id -> 보기(view) id (라이브러리 목록을 받을 때 채운다)
        self.feeds = set()       # 홈 전용 보기 라이브러리 id (home_feed_ids)
        self.feeds_at = 0.0
        self.lock = asyncio.Lock()

    async def home_feeds(self, libs):
        """홈 전용 보기 id들 (홈 구성은 10분 기억)"""
        if time.time() - self.feeds_at > 600:
            try:
                layout = await self.json("GET", "home/layout")
                try:
                    sections = await self.json("GET", "home/sections")
                except Exception:  # noqa: BLE001
                    sections = None
                self.feeds = home_feed_ids(libs, layout, sections)
            except Exception as e:  # noqa: BLE001
                log.info("Shyni 홈 구성을 못 받음: %s", e)
            self.feeds_at = time.time()
        return self.feeds

    async def _session(self):
        if self.http is None or self.http.closed:
            # (IP 주소로 붙어도 신뢰 기기 쿠키를 받게 unsafe - 기본 쿠키 저장소는 IP 주소의 쿠키를 버린다)
            self.http = ClientSession(auto_decompress=True, headers={"User-Agent": UA}, cookie_jar=CookieJar(unsafe=True))
            if self.cookies:
                self.http.cookie_jar.update_cookies(self.cookies, response_url=URL(self.base))
        return self.http

    async def _post(self, http, path, body):
        async with http.post(self.base + path, ssl=self.ssl, timeout=ClientTimeout(total=20), json=body) as r:
            try:
                data = await r.json(content_type=None)
            except Exception:  # noqa: BLE001
                data = {}
            if r.status != 200 or not isinstance(data, dict):
                raise LoginError(str((data or {}).get("detail") if isinstance(data, dict) else "") or f"HTTP {r.status}")
            self.cookies.update({k: v.value for k, v in r.cookies.items()})
            return data

    async def login(self, force=False, code=None):
        """로그인. 2단계 인증을 묻으면: 넣어 준 코드 -> TOTP 비밀 키로 만든 코드 -> 없으면 NeedCode.
        코드로 들어가면 "이 기기 신뢰"로 해서 다음부터는 안 묻게, 받은 세션·쿠키는 on_auth로 저장"""
        async with self.lock:
            if not force and self.token:
                return
            http = await self._session()
            try:
                data = await self._post(http, "/auth/login", {"username": self.username, "password": self.password,
                                                              "device_name": "YMPlayer", "app_name": "YMPlayer"})
                if data.get("challenge_token") and not (data.get("token") or data.get("access_token")):
                    code = str(code or "").strip().replace(" ", "") or (totp(self.totp_secret) if self.totp_secret else "")
                    if not code:
                        raise NeedCode()
                    data = await self._post(http, "/auth/login/totp", {"challenge_token": data["challenge_token"], "code": code,
                                                                       "trust_device": True})
                token = data.get("token") or data.get("access_token")
                if not token:
                    raise LoginError("로그인 응답에 토큰이 없습니다.")
            except LoginError:
                self.token, self.logged_at = "", 0.0
                raise
            except Exception as e:  # noqa: BLE001
                self.token, self.logged_at = "", 0.0
                raise LoginError(f"Shyni에 연결하지 못했습니다: {type(e).__name__}: {e}")
            self.token, self.logged_at = str(token), time.time()
            self.cookies.update({c.key: c.value for c in http.cookie_jar})
            if self.on_auth:
                try:
                    self.on_auth(self.token, self.cookies)
                except Exception as e:  # noqa: BLE001
                    log.warning("Shyni 로그인 유지 저장 실패: %s", e)

    async def request(self, method, tail, query="", headers=None, json=None, stream_timeout=False):
        """Shyni에 요청 (토큰이 풀렸으면 한 번 다시 로그인). 응답은 호출한 쪽이 release 한다."""
        await self.login()
        http = await self._session()
        if isinstance(query, dict):
            query = urlencode({k: v for k, v in query.items() if v is not None and v != ""})
        url = f"{self.base}/{quote(tail.lstrip('/'), safe='/.')}" + (f"?{query}" if query else "")
        timeout = ClientTimeout(total=None, sock_connect=15, sock_read=120) if stream_timeout else ClientTimeout(total=60)
        resp = None
        for attempt in (0, 1):
            h = dict(headers or {}, Authorization=f"Bearer {self.token}")
            resp = await http.request(method, url, headers=h, json=json, ssl=self.ssl, timeout=timeout, allow_redirects=False)
            if resp.status == 401 and attempt == 0:
                resp.release()
                await self.login(force=True)
                continue
            return resp
        return resp

    async def json(self, method, tail, query="", json=None):
        """요청해서 JSON으로 (실패면 RuntimeError - Shyni가 준 이유를 담아)"""
        r = await self.request(method, tail, query, json=json)
        try:
            try:
                data = await r.json(content_type=None)
            except Exception:  # noqa: BLE001
                data = None
            if r.status >= 400:
                why = data.get("detail") if isinstance(data, dict) else ""
                raise RuntimeError(f"Shyni {method} /{tail}: HTTP {r.status}" + (f" - {why}" if why else ""))
            return data
        finally:
            r.release()

    async def close(self):
        if self.http is not None and not self.http.closed:
            await self.http.close()


def client_key(src):
    return (src["url"], src["username"], src.get("password", ""), bool(src.get("verify_ssl", True)), src.get("totp_secret", ""))


class Clients:
    """소스 id → Client (설정이 바뀌면 새로 만든다). persist(소스 id, 세션, 쿠키): 새로 로그인하면 설정에 저장"""

    def __init__(self, persist=None):
        self.items = {}
        self.persist = persist

    def of(self, src):
        c = self.items.get(src["id"])
        if c is None or c.key != client_key(src):
            if c is not None:
                asyncio.ensure_future(c.close())
            c = self.items[src["id"]] = Client(src)
            if self.persist:
                sid = src["id"]
                c.on_auth = lambda token, cookies: self.persist(sid, token, cookies)
        return c

    async def close(self):
        for c in self.items.values():
            await c.close()
        self.items.clear()


async def pick_playlist(client, path, tickets):
    """변환 재생목록 주소에 붙일 티켓 고르기: Shyni가 준 주소(티켓이 이미 있으면 그대로) -> 변환 티켓 -> 원본 티켓.
    실제로 열어 보고 403/401이 아닌 첫 것 (아직 만드는 중인 404 등은 받아들인다)"""
    if not path:
        return ""
    plain = re.sub(r"([?&])ticket=[^&]*&?", r"\1", path).rstrip("?&")
    cands = [path] if "ticket=" in path else []
    cands += [plain + ("&" if "?" in plain else "?") + "ticket=" + quote(t, safe="") for t in tickets if t]
    seen = []
    for c in cands:
        if c in seen:
            continue
        seen.append(c)
        tail, _, query = c.lstrip("/").partition("?")
        try:
            r = await client.request("GET", tail, query)
            status = r.status
            r.release()
        except Exception as e:  # noqa: BLE001
            log.info("Shyni 변환 재생목록 확인 실패: %s", e)
            return c
        if status not in (401, 403):
            return c
        log.info("Shyni 변환 재생목록 %s: HTTP %s - 다른 티켓으로", re.sub(r"ticket=[^&]+", "ticket=…", c), status)
    return seen[-1] if seen else ""


async def prepare_play(client, sid, lib, item, mode="direct", start_ms=0, part_hint=None):
    """재생 준비: 대표 파일(part)과 보기 문맥을 찾고, 티켓을 받아 이 서버의 중계 주소로 돌려준다.
    mode: direct(원본 /stream) | hls(Shyni 변환, mode=audio: 영상은 그대로 두고 소리만 바꾸는 가벼운 변환)"""
    pp = await client.json("GET", f"libraries/{int(lib)}/items/{int(item)}/primary_part")
    part = int(pp.get("part_id") or part_hint or 0)
    if not part:
        raise RuntimeError("재생할 파일이 없습니다.")
    ctx = {k: pp.get(k) for k in ("library_view_id", "view_item_id", "library_section_id") if pp.get(k) is not None}
    # 티켓은 보기 문맥(library_view_id + view_item_id) 또는 Section(library_section_id) 중 하나로만 (둘 다 주면 Shyni가 400)
    view_ctx = {k: ctx[k] for k in ("library_view_id", "view_item_id") if k in ctx}
    section_ctx = {k: ctx[k] for k in ("library_section_id",) if k in ctx}
    # 항목(보기)에 따라 Shyni가 받는 문맥이 달라서 차례로: 보기 문맥 -> 보기 id만 -> Section -> 문맥 없이 (같은 것은 한 번만)
    tries = []
    for q in (view_ctx, {k: v for k, v in view_ctx.items() if k == "library_view_id"}, section_ctx, {}):
        if q not in tries:
            tries.append(q)
    t, errors, used = None, [], {}
    for q in tries:
        try:
            t = await client.json("POST", f"stream-ticket/{part}", q)
            used = q
            if errors:
                log.info("Shyni 재생 티켓: %s 로 받음 (앞의 시도: %s)", sorted(q) or "문맥 없이", " / ".join(errors))
            break
        except RuntimeError as e:
            errors.append(f"{sorted(q) or '문맥 없이'}: {e}")
    if t is None:
        log.warning("Shyni 재생 티켓 실패 (part %s, primary_part %s): %s", part, ctx, " / ".join(errors))
        raise RuntimeError("Shyni가 재생 티켓을 주지 않았습니다 - " + " / ".join(errors))
    ticket = ticket_of(t)
    if not ticket:
        log.warning("Shyni stream-ticket 응답에서 티켓을 못 찾음 (키: %s)", sorted(t) if isinstance(t, dict) else type(t).__name__)
        raise RuntimeError("Shyni가 재생 티켓을 주지 않았습니다.")
    base = f"/api/shyni/{sid}"
    out = {"part_id": part, "metadata_item_id": int(pp.get("metadata_item_id") or item), **ctx}
    if mode == "hls":
        # 변환 재생목록은 원본 티켓이 아니라 변환 티켓(POST /playback/transcode-ticket)으로 연다 (원본 티켓이면 403)
        tticket = ""
        for q in [x for i, x in enumerate(tries) if x not in tries[:i]]:
            q2 = {k: v for k, v in q.items() if k != "library_section_id"}
            try:
                tticket = ticket_of(await client.json("POST", f"playback/transcode-ticket/{part}", {"mode": "audio", **q2}))
                if tticket:
                    break
            except RuntimeError as e:
                log.info("Shyni 변환 티켓 (%s): %s", sorted(q2) or "문맥 없이", e)
        base_q = {"mode": "audio", "start_ms": max(0, int(start_ms)), "client_session_id": f"ymp-{sid}-{part}"}
        # 변환 세션도 항목(보기)에 따라 문맥을 달리 받는다: 티켓이 받아들인 문맥 -> 문맥 없이 -> 티켓 -> 다른 문맥 (같은 것은 한 번만)
        h_tries = []
        for extra in (used, {}, *([{"ticket": tticket}] if tticket else []), {"ticket": ticket}, view_ctx, {k: v for k, v in view_ctx.items() if k == "library_view_id"}, section_ctx):
            if extra not in h_tries:
                h_tries.append(extra)
        h, h_errors = None, []
        for extra in h_tries:
            try:
                h = await client.json("POST", f"transcode/{part}/hls", {**base_q, **extra})
                if h_errors:
                    log.info("Shyni 변환 세션: %s 로 만듦 (앞의 시도: %s)", sorted(extra) or "문맥 없이", " / ".join(h_errors))
                break
            except RuntimeError as e:
                h_errors.append(f"{sorted(k for k in extra if k != 'ticket') or ('티켓' if extra else '문맥 없이')}: {e}")
        if h is None:
            log.warning("Shyni 변환 세션 실패 (part %s, primary_part %s): %s", part, ctx, " / ".join(h_errors))
            raise RuntimeError("Shyni가 변환(HLS)을 시작하지 않았습니다 - " + " / ".join(h_errors))
        path = await pick_playlist(client, hls_path(h, ""), [tticket, ticket])
        if not path:
            log.warning("Shyni HLS 응답에서 재생목록을 못 찾음 (키: %s)", sorted(h) if isinstance(h, dict) else type(h).__name__)
            raise RuntimeError("Shyni가 변환 재생목록을 주지 않았습니다.")
        out.update(kind="hls", url=base + path)
    else:
        out.update(kind="direct", url=f"{base}/stream/{part}?ticket={quote(ticket, safe='')}")
    # 자막 (못 받으면 없이)
    subs = []
    try:
        s = await client.json("GET", f"subtitles/{part}", {"library_view_id": ctx.get("library_view_id")})
        rows = s if isinstance(s, list) else (s or {}).get("subtitles") or (s or {}).get("items") or []
        for x in rows[:30]:
            if not isinstance(x, dict) or x.get("id") is None:
                continue
            label = " · ".join(str(v) for v in (x.get("display_title") or x.get("title") or x.get("language_name") or x.get("language"),
                                                 x.get("codec") or x.get("format")) if v) or f"자막 {x['id']}"
            subs.append({"id": str(x["id"]), "label": label, "lang": str(x.get("language") or x.get("lang") or ""),
                         "url": f"{base}/subtitles/track/{int(x['id'])}.vtt?ticket={quote(ticket, safe='')}"})
    except Exception as e:  # noqa: BLE001
        log.info("Shyni 자막 목록 못 받음: %s", e)
    out["subtitles"] = subs
    return out
