"""BookOasis 소스 - 서재(BookOasis)의 책·오디오북·영상을 YMPlayer에서 찾아 읽고 듣고 본다.

연결: 설정에 넣은 BookOasis 주소와 계정으로 이 서버가 로그인(POST /login)해서 세션 쿠키를 들고 있고,
브라우저의 요청(/api/bo/{소스}/…)을 BookOasis의 정해진 읽기 주소로만 이어 준다 (Plex 소스와 같은 방식 - 계정은 브라우저로 안 나간다).
  목록   /api/media/libraries · /api/media/list · /api/media/detail · /api/media/recently-added · /api/media/history
  책     /api/media/books/{id}/reader-info · /api/media/stream(쪽 그림) · /api/media/pdf · /api/media/epub…(본문) · 원본 받기(/download - EPUB 보기용)
  오디오 /api/media/audiobooks/{id}/tracks/{트랙}/stream · cover
  영상   /api/media/videos/{id}/episodes/{화}/stream · hls-segment · subtitle · cover
  표지   /covers/…
보던 위치는 BookOasis에 그 계정으로 저장한다 (POST /api/bo/{소스}/progress - 책/오디오북/영상).
  → YMPlayer 사용자가 여럿이어도 BookOasis에는 한 계정의 기록으로 남는다.
볼 수 있는 세션(일반·오디오북·영상·성인)은 소스 설정에서 고른다. 고르지 않은 세션은 주소로 직접 불러도 막는다.
플러그인 뷰어: BookOasis 사이드바의 플러그인 화면(카테고리 플러그인) 가운데 관리자가 소스 설정에서 고른 것만 YMPlayer에서 연다.
  목록   /api/media/category-plugins?type=… + /api/media/metadata/plugins/manage (관리자가 고를 때만 - 허브에 합친 플러그인은 앞쪽에 없음)
  화면   /api/media/plugins/{id}/ui ({css, html, js} - BookOasis 화면과 같은 방식으로 붙인다, plugin_frame_html)
  자료   /api/media/dashboard/widgets/{id}/data · POST /api/media/context-menu/book/plugins/action {plugin_id: 고른 것}
  고르지 않은 플러그인의 주소는 막는다.
"""
import asyncio
import re
import time
from urllib.parse import parse_qs, quote

from aiohttp import ClientSession, ClientTimeout, CookieJar

SESSIONS = ("general", "audiobook", "video", "adult")
SESSION_LABEL = {"general": "책", "audiobook": "오디오북", "video": "영상", "adult": "성인 서재"}
UA = "YMPlayer (BookOasis source)"
LOGIN_TTL = 6 * 3600          # 이만큼 지나면 다시 로그인해 둔다 (세션이 살아 있어도)
# 이어 줄 수 있는 읽기 주소 (GET)
ALLOW_GET = [re.compile(p) for p in (
    r"^api/media/(libraries|list|list-totals|detail|card-info|recently-added|history|next-book|progress-state|tags|genres)$",
    r"^api/media/books/\d+/(info|reader-info|download)$",
    r"^api/media/(stream|pdf|txt|epub|epub/meta|epub/chapter|epub/chapters|epub-image)$",
    r"^api/media/audiobooks/\d+/(cover|progress)$",
    r"^api/media/audiobooks/\d+/tracks/\d+/(stream|cover|lyrics|transcode-status)$",
    r"^api/media/videos$",
    r"^api/media/videos/\d+(/cover|/progress)?$",
    r"^api/media/videos/\d+/episodes/\d+/(stream|subtitle)$",
    r"^api/media/videos/\d+/episodes/\d+/hls-segment/[\w.\-]+$",
    r"^covers/[^?#\\]+$",
)]


PLUGIN_ID = re.compile(r"^[A-Za-z0-9_.\-]{1,80}$")
MAX_PLUGINS = 40


def clean_plugins(raw):
    """관리자가 고른 플러그인 뷰어 [{id, title, icon, sessions}]"""
    out, seen = [], set()
    for p in raw if isinstance(raw, list) else []:
        if isinstance(p, str):
            p = {"id": p}
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip()
        if not PLUGIN_ID.match(pid) or pid in seen:
            continue
        seen.add(pid)
        icon = str(p.get("icon") or "").strip()[:60]
        out.append({"id": pid, "title": str(p.get("title") or pid).strip()[:80] or pid,
                    "icon": icon if re.match(r"^[\w\s-]*$", icon) else "",
                    "sessions": [x for x in SESSIONS if x in (p.get("sessions") or [])]})
        if len(out) >= MAX_PLUGINS:
            break
    return out


def parse_category_plugins(data):
    """/api/media/category-plugins 응답 -> [{id, title, icon}] (모양이 조금 달라도 받아 준다)"""
    if isinstance(data, dict):
        for k in ("category_plugins", "plugins", "tabs", "items", "categories", "data"):   # (BookOasis는 category_plugins)
            if isinstance(data.get(k), list):
                data = data[k]
                break
        else:
            data = []
    out = []
    for p in data if isinstance(data, list) else []:
        if not isinstance(p, dict):
            continue
        tab = p.get("category_tab") if isinstance(p.get("category_tab"), dict) else p.get("tab") if isinstance(p.get("tab"), dict) else {}
        pid = str(p.get("id") or p.get("plugin_id") or "").strip()
        if not PLUGIN_ID.match(pid):
            continue
        out.append({"id": pid, "title": str(tab.get("title") or p.get("title") or p.get("name") or pid)[:80],
                    "icon": str(tab.get("icon") or p.get("icon") or "")[:60]})
    return out


def _plugin_sessions(tab):
    """category_tab의 sessions (BookOasis utils/plugin_session_helper.resolve_plugin_sessions와 같은 규칙)"""
    raw = tab.get("sessions")
    if raw is None:
        return ["general"]
    if isinstance(raw, str):
        if raw.strip().lower() == "all":
            return list(SESSIONS)
        raw = [raw]
    got = {str(x).strip().lower() for x in raw} if isinstance(raw, (list, tuple, set)) else set()
    return [x for x in SESSIONS if x in got] or ["general"]


def parse_manage_plugins(data):
    """/api/media/metadata/plugins/manage (관리자 계정만) -> 화면(category_tab)이 있는 켜진 플러그인 [{id, title, icon, sessions}].
    플러그인 허브에 합친 플러그인은 사이드바 목록(category-plugins)에서 빠지므로 여기서 찾는다."""
    out = []
    for p in (data or {}).get("plugins") or [] if isinstance(data, dict) else []:
        if not isinstance(p, dict) or not p.get("enabled"):
            continue
        tab = p.get("category_tab")
        pid = str(p.get("id") or "").strip()
        if not isinstance(tab, dict) or not PLUGIN_ID.match(pid):
            continue
        out.append({"id": pid, "title": str(tab.get("title") or p.get("name") or pid)[:80],
                    "icon": str(tab.get("icon") or "fa-solid fa-puzzle-piece")[:60], "sessions": _plugin_sessions(tab)})
    return out


def plugin_of(tail):
    """플러그인 뷰어가 쓰는 GET 주소면 그 플러그인 id (아니면 "")"""
    m = re.match(r"^api/media/(?:plugins/([^/]+)/ui|dashboard/widgets/([^/]+)/data)$", tail)
    return (m.group(1) or m.group(2)) if m else ""


def plugin_ids(src):
    return {p["id"] for p in src.get("plugins") or []}


def clean_settings(raw, old):
    """소스 설정: 주소·계정(비밀번호는 비워 두면 기존 값), 보여 줄 세션"""
    url = str(raw.get("url") or "").strip().rstrip("/")
    if not re.match(r"^https?://[^\s/]+", url):
        raise ValueError("BookOasis 주소는 http:// 또는 https://로 시작해야 합니다.")
    username = str(raw.get("username") or "").strip()[:80]
    if not username:
        raise ValueError("BookOasis 계정 이름이 비어 있습니다.")
    password = str(raw.get("password") or "")[:200] or (old or {}).get("password", "")
    sessions = [s for s in SESSIONS if s in (raw.get("sessions") or ["general", "audiobook", "video"])]
    return {"url": url, "username": username, "password": password, "sessions": sessions or ["general"],
            "verify_ssl": bool(raw.get("verify_ssl", True)), "plugins": clean_plugins(raw.get("plugins"))}


def cover_tail(value):
    """BookOasis 표지 값(books.cover_image 등) -> 이어 줄 주소 꼬리 "covers/…" (BookOasis 화면의 getBookCoverSrc와 같은 규칙,
    BO3D와 같음): 뒤의 ?…는 떼고, \\는 /로, 파일 이름에 확장자가 있어야. 바깥 주소·/api/…·빈 값은 "" """
    c = str(value or "").strip()
    if not c or c.startswith(("http://", "https://", "/api/")):
        return ""
    c = c.split("?", 1)[0].split("#", 1)[0].replace("\\", "/").lstrip("/")
    if c.lower().startswith("covers/"):
        c = c[7:].lstrip("/")
    if not c or ".." in c.split("/") or "." not in c.rsplit("/", 1)[-1]:
        return ""
    return "covers/" + c


def series_cover_tails(name, lib=None, cover_image=""):
    """시리즈 카드 표지 후보 (BO3D와 같은 순서): 시리즈 대표 표지 {보관함}/series_{md5}.jpg -> series_{md5}.jpg -> 책 표지"""
    import hashlib
    out = []
    name = str(name or "")
    if name:
        h = hashlib.md5(name.encode("utf-8")).hexdigest()
        if str(lib or "").isdigit():
            out.append(f"covers/{lib}/series_{h}.jpg")
        out.append(f"covers/series_{h}.jpg")
    t = cover_tail(cover_image)
    if t:
        out.append(t)
    return out


def allowed(tail):
    return any(p.match(tail) for p in ALLOW_GET)


def session_of(tail, query):
    """이 요청이 어느 세션의 것인지 (모르면 "") - 고르지 않은 세션을 막는 데 쓴다"""
    q = {k: v[0] for k, v in parse_qs(query or "").items() if v}
    if tail.startswith("api/media/audiobooks/"):
        return "audiobook"
    if tail.startswith("api/media/videos"):
        return "video"
    return q.get("type") or q.get("db_type") or ("general" if tail.startswith("api/media/") else "")


class LoginError(Exception):
    pass


class Client:
    """소스 하나의 BookOasis 연결 (쿠키를 든 세션 하나, 로그인은 필요할 때)"""

    def __init__(self, src):
        self.key = (src["url"], src["username"], src.get("password", ""), bool(src.get("verify_ssl", True)))
        self.base = src["url"]
        self.username, self.password = src["username"], src.get("password", "")
        self.ssl = None if src.get("verify_ssl", True) else False
        self.http = None
        self.logged_at = 0.0
        self.lock = asyncio.Lock()

    async def _session(self):
        if self.http is None or self.http.closed:
            self.http = ClientSession(cookie_jar=CookieJar(unsafe=True), auto_decompress=True, headers={"User-Agent": UA})
        return self.http

    async def login(self, force=False):
        async with self.lock:
            if not force and self.logged_at and time.time() - self.logged_at < LOGIN_TTL:
                return
            http = await self._session()
            try:
                async with http.post(self.base + "/login", json={"username": self.username, "password": self.password, "remember_me": True},
                                     ssl=self.ssl, timeout=ClientTimeout(total=20)) as r:
                    try:
                        data = await r.json(content_type=None)
                    except Exception:  # noqa: BLE001
                        data = {}
                    if r.status != 200 or not data.get("success"):
                        raise LoginError(str(data.get("error") or f"HTTP {r.status}")[:200])
                    if data.get("is_default_password"):
                        raise LoginError("이 계정은 기본 비밀번호 상태입니다. BookOasis에서 비밀번호를 먼저 바꾸세요.")
            except LoginError:
                self.logged_at = 0.0
                raise
            except Exception as e:  # noqa: BLE001
                self.logged_at = 0.0
                raise LoginError(f"BookOasis에 연결하지 못했습니다: {type(e).__name__}: {e}")
            self.logged_at = time.time()

    async def request(self, method, tail, query="", headers=None, json=None, stream_timeout=False):
        """BookOasis에 요청 (로그인이 풀렸으면 한 번 다시 로그인). 응답은 호출한 쪽이 release 한다."""
        await self.login()
        http = await self._session()
        url = f"{self.base}/{quote(tail, safe='/')}" + (f"?{query}" if query else "")
        timeout = ClientTimeout(total=None, sock_connect=15, sock_read=120) if stream_timeout else ClientTimeout(total=60)
        for attempt in (0, 1):
            resp = await http.request(method, url, headers=headers, json=json, ssl=self.ssl, timeout=timeout, allow_redirects=False)
            if resp.status in (401, 302) and attempt == 0:   # 세션이 끊김 (API는 401, 화면 주소는 로그인으로 넘김)
                resp.release()
                await self.login(force=True)
                continue
            return resp
        return resp

    async def close(self):
        if self.http is not None and not self.http.closed:
            await self.http.close()


class Clients:
    """소스 id → Client (설정이 바뀌면 새로 만든다)"""

    def __init__(self):
        self.items = {}

    def of(self, src):
        c = self.items.get(src["id"])
        key = (src["url"], src["username"], src.get("password", ""), bool(src.get("verify_ssl", True)))
        if c is None or c.key != key:
            if c is not None:
                asyncio.ensure_future(c.close())
            c = self.items[src["id"]] = Client(src)
        return c

    async def close(self):
        for c in self.items.values():
            await c.close()
        self.items.clear()


def rewrite_playlist(text, sid):
    """HLS 목록 안의 BookOasis 주소(/api/media/…)를 이 서버의 중계 주소로"""
    return re.sub(r"(?m)^/api/media/", f"/api/bo/{sid}/api/media/", text)


def progress_request(body):
    """브라우저가 보낸 보던 위치 → (BookOasis 주소, 보낼 내용, 세션). 모르는 모양이면 ValueError"""
    kind = str(body.get("kind") or "")
    try:
        if kind == "book":
            db = str(body.get("db_type") or "general")
            if db not in ("general", "adult"):
                raise ValueError
            return "api/media/progress", {"db_type": db, "book_id": int(body["book_id"]), "page_idx": max(0, int(body.get("page_idx") or 0)),
                                         "total_pages": max(1, int(body.get("total_pages") or 1)), "flush_immediately": bool(body.get("flush"))}, db
        if kind == "audio":
            return (f"api/media/audiobooks/{int(body['id'])}/progress",
                    {"current_track_id": int(body["track"]), "current_time": max(0.0, float(body.get("time") or 0)),
                     "playback_rate": float(body.get("rate") or 1.0), "is_completed": bool(body.get("done"))}, "audiobook")
        if kind == "video":
            return (f"api/media/videos/{int(body['id'])}/progress",
                    {"current_episode_id": int(body["episode"]), "current_time": max(0.0, float(body.get("time") or 0)),
                     "playback_rate": float(body.get("rate") or 1.0), "is_completed": bool(body.get("done"))}, "video")
    except (KeyError, TypeError, ValueError):
        pass
    raise ValueError("보던 위치 형식이 맞지 않습니다.")



def _js(v):
    import json
    return json.dumps(v, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def plugin_frame_html(sid, pid, title, sess):
    """플러그인 뷰어를 띄우는 페이지 (YMPlayer 화면 안 iframe). BookOasis 화면이 플러그인을 붙이는 방식 그대로
    (css+html을 넣고 new Function('pluginId', 'container', js)), 다만 /api/…·/covers/… 요청은 이 서버의 중계 주소로 돌린다."""
    import html as _html
    base = f"/api/bo/{quote(sid, safe='')}"
    return f"""<!DOCTYPE html>
<html lang="ko" data-library-type="{_html.escape(sess)}" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_html.escape(title)}</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.2/css/all.min.css">
<style>
:root {{ color-scheme: dark; --bg-color: #111318; --text-color: #e8e8ea; --card-bg: #1b1e25; --border-color: #2c313b; --primary-color: #e5a00d; }}
html, body {{ margin: 0; background: var(--bg-color); color: var(--text-color); font-family: 'Noto Sans KR', system-ui, sans-serif; }}
#bo-plugin-root {{ padding: 12px; box-sizing: border-box; display: flow-root; }}
#bo-plugin-status {{ padding: 24px; color: #aaa; }}
/* 스크롤바는 감춘다 (휠·터치·키보드로는 그대로 스크롤) - YMPlayer 화면 안에서 회색 막대가 튀어 보이지 않게 */
html, body, * {{ scrollbar-width: none; }}
::-webkit-scrollbar {{ display: none; width: 0; height: 0; }}
#bo-plugin-status.error {{ color: #ff8a80; }}
</style>
<script>
(function () {{
  var BASE = {_js(base)};
  function fix(u) {{
    if (typeof u !== 'string') return u;
    if (u.indexOf(BASE + '/') === 0) return u;
    try {{
      var x = new URL(u, location.href);
      if (x.origin !== location.origin) return u;
      if (/^\\/(api\\/media\\/|covers\\/)/.test(x.pathname)) return BASE + x.pathname + x.search + x.hash;
    }} catch (e) {{ /* 그대로 */ }}
    return u;
  }}
  window.__boFix = fix;
  var of = window.fetch.bind(window);
  window.fetch = function (input, init) {{
    if (typeof input === 'string' || input instanceof URL) input = fix(String(input));
    else if (input && input.url && fix(input.url) !== input.url) input = new Request(fix(input.url), input);
    return of(input, init);
  }};
  var xo = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (m, u) {{ arguments[1] = fix(String(u)); return xo.apply(this, arguments); }};
  // 그림·영상 주소 (<img src="/covers/…"> 등)
  var sa = Element.prototype.setAttribute;
  Element.prototype.setAttribute = function (n, v) {{
    if (/^(src|href|poster)$/i.test(n)) v = fix(String(v));
    return sa.call(this, n, v);
  }};
  [[HTMLImageElement, 'src'], [HTMLMediaElement, 'src'], [HTMLSourceElement, 'src'], [HTMLAnchorElement, 'href']].forEach(function (pair) {{
    var d = Object.getOwnPropertyDescriptor(pair[0].prototype, pair[1]);
    if (!d || !d.set) return;
    Object.defineProperty(pair[0].prototype, pair[1], {{ configurable: true, enumerable: d.enumerable, get: d.get,
      set: function (v) {{ d.set.call(this, fix(String(v))); }} }});
  }});
  function sweep(el) {{
    if (!el || el.nodeType !== 1) return;
    ['src', 'href', 'poster'].forEach(function (n) {{
      var v = el.getAttribute(n);
      if (v && fix(v) !== v) sa.call(el, n, fix(v));
    }});
    if (el.querySelectorAll) el.querySelectorAll('[src],[href],[poster]').forEach(function (c) {{ sweep1(c); }});
  }}
  function sweep1(el) {{
    ['src', 'href', 'poster'].forEach(function (n) {{
      var v = el.getAttribute(n);
      if (v && fix(v) !== v) sa.call(el, n, fix(v));
    }});
  }}
  new MutationObserver(function (list) {{
    list.forEach(function (m) {{
      if (m.type === 'attributes') sweep1(m.target);
      else m.addedNodes.forEach(sweep);
    }});
  }}).observe(document.documentElement, {{ subtree: true, childList: true, attributes: true, attributeFilter: ['src', 'href', 'poster'] }});
  // BookOasis 화면이 플러그인에 주던 것 가운데 흔히 쓰는 것
  window.__bookOasisViewerCleanups = window.__bookOasisViewerCleanups || new Map();
  window.i18n = window.i18n || {{ currentLang: 'ko', t: function (k) {{ return k; }} }};
  window.showToast = window.showToast || function (msg) {{ try {{ parent.postMessage({{ boToast: String(msg) }}, location.origin); }} catch (e) {{ console.log(msg); }} }};
}})();
</script>
</head>
<body>
<div id="bo-plugin-status">불러오는 중...</div>
<div id="bo-plugin-root"></div>
<script>
(function () {{
  var PID = {_js(pid)}, BASE = {_js(base)};
  var status = document.getElementById('bo-plugin-status'), root = document.getElementById('bo-plugin-root');
  fetch(BASE + '/api/media/plugins/' + encodeURIComponent(PID) + '/ui', {{ credentials: 'same-origin' }})
    .then(function (r) {{ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }})
    .then(function (d) {{
      if (!d || !d.success || !d.bundle) throw new Error((d && d.error) || '화면이 없는 플러그인입니다.');
      var b = d.bundle;
      root.innerHTML = (b.css ? '<style>' + b.css + '</style>' : '') + (b.html || '');
      status.remove();
      // 내용 높이를 YMPlayer 화면에 알려 iframe을 그만큼 늘린다 (플러그인 화면이 잘리지 않게 - 스크롤은 YMPlayer 화면이)
      var last = 0;
      function report() {{
        var hgt = Math.ceil(Math.max(root.offsetTop + root.scrollHeight, document.body.scrollHeight));
        if (Math.abs(hgt - last) < 2) return;
        last = hgt;
        try {{ parent.postMessage({{ boHeight: hgt }}, location.origin); }} catch (e) {{ /* 무시 */ }}
      }}
      if (window.ResizeObserver) {{ var ro = new ResizeObserver(report); ro.observe(root); ro.observe(document.body); }}
      new MutationObserver(report).observe(root, {{ childList: true, subtree: true }});
      window.addEventListener('load', report);
      setInterval(report, 1500);
      if (b.js) new Function('pluginId', 'container', b.js)(PID, root);
      report();
    }})
    .catch(function (e) {{ status.className = 'error'; status.textContent = '플러그인 화면을 열지 못했습니다: ' + (e.message || e); }});
}})();
</script>
</body>
</html>
"""
