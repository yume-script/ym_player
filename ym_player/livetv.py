"""내장 라이브 - KBS·MBC·SBS 온에어(누구나 보는 무료 실시간 방송)를 IPTV 채널로.

방송사 웹 플레이어가 쓰는 공개 주소에서 채널 목록과 지금 방송 주소(토큰이 붙은 HLS)를 받는다.
(by275/alive 플러그인의 아이디어를 참고해 이 프로그램에 맞게 새로 짠 것 - 그 코드는 가져오지 않았다)

  KBS  목록 https://onair.kbs.co.kr (페이지 안의 adminChannelList)
       주소 https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/<코드>  → channel_item[].service_url
  MBC  목록 https://control.imbc.com/Schedule/ONAIRWITHNVOD
       주소 https://mediaapi.imbc.com/Player/OnAirURLUtil?ch=0 (MBC) · OnAirPlusURLUtil?ch=<n> (MBC every1 등)
            · NVodURLUtil?chid=17 (MBC NET) → MediaURL, 라디오는 sminiplay.imbc.com/aacplay.ashx
  SBS  목록 https://static.apis.sbs.co.kr/play-api/1.0/onair/channels
       주소 https://apis.sbs.co.kr/play-api/1.0/onair/channel/<id> → onair.source.mediasource.mediaurl

  웨이브 사용자의 웨이브 계정(IPTV 소스의 wavve_id·wavve_password)으로 로그인해 받는다 (wavve.py).
       DRM이 걸린 채널은 재생하지 않고 "웨이브에서 보기"(웨이브 사이트)로

방송사들은 한국 밖에서 오는 요청에 방송 주소를 주지 않는다 (GEO Block) - 이 서버가 한국에 있어야 나온다.
재생은 /api/iptv/{소스}/live/{방송사}/{채널} -> 그때 받은 주소를 서버 중계(/api/stream, Referer 포함)로 넘긴다.
"""
import asyncio
import json
import time

from aiohttp import ClientTimeout

from . import tving, wavve

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
PROVIDERS = {"kbs": "KBS", "mbc": "MBC", "sbs": "SBS", "wavve": "웨이브", "tving": "티빙"}
REFERER = {"kbs": "https://onair.kbs.co.kr/", "mbc": "https://onair.imbc.com/", "sbs": "https://www.sbs.co.kr/", "wavve": wavve.REFERER,
           "tving": tving.REFERER}
# 편성표만 보여 주고 누르면 그 서비스의 사이트에서 여는 곳 (이 서버는 영상을 받지 않음 - tving.py)
WEB_ONLY = {"tving"}
ACCOUNT = {"wavve"}   # 계정(아이디·비밀번호)이 있어야 하는 곳 - 소스 설정의 {곳}_id · {곳}_password
LIST_TTL = 30 * 60     # 채널 목록 (편성 제목이 바뀌어도 목록은 거의 그대로)
URL_TTL = 2 * 60       # 방송 주소 (MBC·SBS 토큰은 몇 분이면 바뀐다)
# 방송사별로 더 짧게 기억할 주소 - SBS 토큰은 1분쯤이면 풀려서 그 전에 새로 받는다 (재생목록을 받을 때마다 서버가 확인)
URL_TTL_BY = {"sbs": 40}


def url_ttl(prov):
    return URL_TTL_BY.get(prov, URL_TTL)

KBS_PAGE = "https://onair.kbs.co.kr"
KBS_API = "https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/"
MBC_LIST = "https://control.imbc.com/Schedule/ONAIRWITHNVOD"
MBC_API = "https://mediaapi.imbc.com/Player/"
MBC_RADIO = "https://sminiplay.imbc.com/aacplay.ashx?channel={}&protocol=M3U8&agent=webapp"
SBS_LIST = "https://static.apis.sbs.co.kr/play-api/1.0/onair/channels"
SBS_API = "https://apis.sbs.co.kr/play-api/1.0/onair/channel/{}?v_type=2&platform=pcweb&protocol=hls&ssl=N&rscuse=&jwt-token=&sbsmain="

# MBC 편성표의 ScheduleCode -> 방송 주소를 물을 채널 번호 (라디오는 aacplay의 channel 이름)
MBC_CODES = {"MBC": "0", "P_drama": "1", "P_everyone": "2", "P_music": "3", "P_on": "6", "MBCNET": "17",
             "FM": "sfm", "FM4U": "mfm", "ALLTHAT": "chm"}
KBS_NAMES = {"1TV": "KBS1", "2TV": "KBS2"}   # 편성표(EPG)가 쓰는 이름으로


class GeoBlocked(RuntimeError):
    pass


def _named(prefix, title):
    title = str(title or "").strip()
    return title if title.upper().startswith(prefix) else f"{prefix} {title}"


def _abs(url):
    url = str(url or "").strip()
    return "https://" + url.lstrip("/") if url and not url.startswith("http") else url


def parse_kbs_page(html):
    """onair.kbs.co.kr 페이지 -> 채널 목록. 지역국(코드에 _)·DMB·다시보기 채널(nvod)은 뺀다"""
    key = "adminChannelList = JSON.parse('"
    a = html.find(key)
    if a < 0:
        raise RuntimeError("KBS 채널 목록을 찾지 못했습니다 (페이지가 바뀌었을 수 있습니다)")
    a += len(key)
    data = json.loads(html[a:html.find("');", a)].replace("\\", ""))
    out = []
    for group in data.get("channel") or []:
        for cm in group.get("channel_master") or []:
            code = str(cm.get("channel_code") or "")
            kind = cm.get("channel_type")
            if not code or "_" in code or code.startswith("nvod") or kind not in ("TV", "RADIO"):
                continue
            title = str(cm.get("title") or code).strip()
            out.append({"id": code, "name": KBS_NAMES.get(title) or _named("KBS", title), "logo": _abs(cm.get("image_path_channel_logo")),
                        "radio": kind == "RADIO"})
    return out


def kbs_url(data):
    """KBS 방송 주소 응답 -> HLS 주소 (한국 밖이면 비어 있다)"""
    items = data.get("channel_item") or []
    for it in sorted(items, key=lambda x: x.get("media_type") != "tv"):   # 자막(cc)·미리보기(preview)보다 본방송
        url = str(it.get("service_url") or "").strip()
        if url.startswith("http") and it.get("media_type") not in ("preview",):
            return url
    raise GeoBlocked("KBS가 방송 주소를 주지 않았습니다 (한국 밖 서버는 막힙니다)")


def parse_mbc_list(items):
    out = []
    for it in items or []:
        code = MBC_CODES.get(it.get("ScheduleCode"))
        if not code:
            continue
        radio = it.get("Type") == "RADIO"
        title = str(it.get("TypeTitle") or it.get("ScheduleCode")).strip()
        out.append({"id": code, "name": _named("MBC", title), "logo": "", "radio": radio, "program": str(it.get("Title") or "").strip()})
    return out


def mbc_path(code):
    if code == "0":
        return "OnAirURLUtil?ch=0"
    if code == "17":
        return "NVodURLUtil?chid=17"
    return f"OnAirPlusURLUtil?ch={code}"


def mbc_url(data):
    if str(data.get("Msg") or "").lower().startswith("geo"):
        raise GeoBlocked("MBC가 방송 주소를 주지 않았습니다 (한국 밖 서버는 막힙니다)")
    info = data.get("MediaInfo") if isinstance(data.get("MediaInfo"), dict) else data
    url = str((info or {}).get("MediaURL") or "").strip()
    if not url.startswith("http"):
        raise GeoBlocked("MBC가 방송 주소를 주지 않았습니다 (한국 밖 서버는 막힙니다)")
    return url


def parse_sbs_list(data):
    out, seen = [], set()
    for it in (data or {}).get("list") or []:
        cid = str(it.get("channelid") or "")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        name = str(it.get("channelname") or cid).strip()
        radio = str(it.get("type") or "TV").lower() == "radio"
        if cid in ("S17", "S18"):   # 보이는 라디오 (영상)
            name, radio = f"{name} (보는 라디오)", False
        out.append({"id": cid, "name": _named("SBS", name), "logo": "", "radio": radio, "program": str(it.get("title") or "").strip()})
    return out


def sbs_url(data):
    src = ((data or {}).get("onair") or {}).get("source") or {}
    url = str((src.get("mediasource") or {}).get("mediaurl") or "").strip()
    if not url.startswith("http"):
        raise GeoBlocked("SBS가 방송 주소를 주지 않았습니다 (한국 밖 서버는 막히고, 저작권 때문에 막힌 방송도 있습니다)")
    return url


def clean_options(raw, old=None):
    """IPTV 소스 설정: live (방송사 목록), live_radio (라디오 채널도), 웨이브 계정 (wavve_id·wavve_password)
    비밀번호는 다른 비밀값처럼 브라우저로 안 내보내고, 빈 칸으로 저장하면 기존 값 유지"""
    got = raw.get("live") or []
    if isinstance(got, str):
        got = [x.strip() for x in got.split(",")]
    out = {"live": [p for p in PROVIDERS if p in got], "live_radio": bool(raw.get("live_radio"))}
    user = str(raw.get("wavve_id") or "").strip()[:200]
    pw = str(raw.get("wavve_password") or "")[:200] or ((old or {}).get("wavve_password", "") if user else "")
    if "wavve" in out["live"]:
        if not user:
            raise ValueError("웨이브를 켰으면 웨이브 아이디를 넣어 주세요.")
        if not pw:
            raise ValueError("웨이브 비밀번호가 비어 있습니다.")
    if user:
        out["wavve_id"] = user
        if pw:
            out["wavve_password"] = pw
    return out


class Directory:
    """방송사별 채널 목록(30분)과 방송 주소(2분)"""

    def __init__(self):
        self.lists = {}   # 방송사(웨이브는 (wavve, 아이디)) -> (받은 시각, 채널 목록)
        self.urls = {}    # (방송사, 채널[, 아이디]) -> (주소, 받은 시각, 기억할 초)
        self.cookies = {}   # 주소 -> 재생목록·조각을 받을 때 실을 쿠키 (웨이브 CloudFront)
        self.drm = set()    # DRM이라 재생 못 한 (아이디, 웨이브 채널) - 목록에 표시
        self.accounts = {}  # 웨이브 아이디 -> wavve.Account
        self.web_epg = {}   # 편성표만 보여 주는 곳(티빙) -> {tvg_id: [[시작, 끝, 제목, 설명, 분류]]} (채널 목록과 같이 받음)
        self.locks = {}

    def _lock(self, key):
        if key not in self.locks:
            self.locks[key] = asyncio.Lock()
        return self.locks[key]

    def account(self, src):
        """소스의 웨이브 계정 (비밀번호가 바뀌면 새로 로그인)"""
        user, pw = (src or {}).get("wavve_id", ""), (src or {}).get("wavve_password", "")
        acc = self.accounts.get(user)
        if acc is None or acc.password != pw:
            acc = self.accounts[user] = wavve.Account(user, pw)
        return acc

    @staticmethod
    def _acct(src):
        """기억 키용 계정 (비밀번호를 바꾸면 새로 - 비밀번호는 해시로만)"""
        import hashlib
        pw = (src or {}).get("wavve_password", "")
        return f"{(src or {}).get('wavve_id', '')}#{hashlib.sha1(pw.encode()).hexdigest()[:12]}"

    def _key(self, prov, src):
        return ("wavve", self._acct(src)) if prov == "wavve" else prov

    async def _get(self, http, url, prov, as_json=True):
        headers = {"User-Agent": UA, "Referer": REFERER[prov]}
        async with http.get(url, headers=headers, timeout=ClientTimeout(total=15)) as r:
            if r.status >= 400:
                raise RuntimeError(f"{PROVIDERS[prov]} HTTP {r.status}")
            body = (await r.read()).decode("utf-8", "replace")
        return json.loads(body) if as_json else body

    async def _load(self, http, prov, src=None):
        if prov == "wavve":
            return await self.account(src).channels(http)
        if prov == "tving":
            chans, progs = await tving.schedules(http)
            self.web_epg["tving"] = progs
            return chans
        if prov == "kbs":
            return parse_kbs_page(await self._get(http, KBS_PAGE, prov, as_json=False))
        if prov == "mbc":
            return parse_mbc_list(await self._get(http, f"{MBC_LIST}?t={int(time.time())}", prov))
        return parse_sbs_list(await self._get(http, SBS_LIST, prov))

    async def channels(self, http, prov, force=False, src=None):
        """그 방송사의 채널 목록 [{id, name, logo, radio, program?}] (못 받으면 예전 목록, 그것도 없으면 예외)
        웨이브는 src(IPTV 소스)의 계정으로, DRM이라 못 튼 채널에는 drm: True"""
        key = self._key(prov, src)
        async with self._lock(key):
            hit = self.lists.get(key)
            if hit and not force and time.time() - hit[0] < LIST_TTL:
                got = hit[1]
            else:
                try:
                    got = await self._load(http, prov, src)
                    self.lists[key] = (time.time(), got)
                except Exception:
                    if not hit:
                        raise
                    got = hit[1]
        if prov == "wavve":
            user = (src or {}).get("wavve_id", "")
            got = [dict(c, drm=True) if (user, c["id"]) in self.drm else c for c in got]
        return got

    async def resolve(self, http, prov, cid, force=False, src=None):
        """그 채널의 지금 방송 주소 (몇 분 기억). 웨이브는 src의 계정으로 (DRM이면 wavve.DrmProtected)"""
        key = (prov, cid) if prov != "wavve" else (prov, cid, self._acct(src))
        user = (src or {}).get("wavve_id", "")
        hit = self.urls.get(key)
        if hit and not force and time.time() - hit[1] < hit[2]:
            return hit[0]
        ttl = url_ttl(prov)
        if prov == "wavve":
            try:
                url, cookie = await self.account(src).stream(http, cid)
            except wavve.DrmProtected:
                self.drm.add((user, cid))
                raise
            self.drm.discard((user, cid))
            if cookie:
                self.cookies[url] = cookie
                if len(self.cookies) > 200:
                    for k in list(self.cookies)[:100]:
                        del self.cookies[k]
            ttl = wavve.url_ttl(url, ttl)
        elif prov == "kbs":
            url = kbs_url(await self._get(http, KBS_API + cid, prov))
        elif prov == "mbc":
            if cid in ("sfm", "mfm", "chm"):
                url = (await self._get(http, MBC_RADIO.format(cid), prov, as_json=False)).strip()
                if not url.startswith("http"):
                    raise GeoBlocked("MBC 라디오 주소를 받지 못했습니다")
            else:
                url = mbc_url(await self._get(http, f"{MBC_API}{mbc_path(cid)}&type=PC&t={int(time.time() * 1000)}", prov))
        else:
            url = sbs_url(await self._get(http, SBS_API.format(cid), prov))
        self.urls[key] = (url, time.time(), ttl)
        if len(self.urls) > 200:
            for k in sorted(self.urls, key=lambda k: self.urls[k][1])[:100]:
                del self.urls[k]
        return url


def is_live_url(url):
    """내장 라이브 채널의 재생 주소인지 (/api/iptv/{소스}/live/{방송사}/{채널})"""
    parts = str(url or "").split("/")
    return len(parts) == 7 and parts[1:3] == ["api", "iptv"] and parts[4] == "live" and parts[5] in PROVIDERS


def as_iptv_channels(prov, chans, sid, source_name, radio=False):
    """방송사 채널 목록 -> IPTV 채널 (재생 주소는 이 서버의 /api/iptv/{소스}/live/…)"""
    from urllib.parse import quote
    out = []
    for c in chans:
        if c.get("radio") and not radio:
            continue
        if prov in WEB_ONLY:   # (티빙) 편성표만 - 누르면 그 서비스의 사이트에서 (재생기는 열지 않음)
            out.append({
                "tvg_id": c.get("tvg_id", ""), "name": c["name"], "logo": c.get("logo", ""), "chno": "",
                "group": PROVIDERS[prov], "url": c["web_url"], "web_url": c["web_url"], "web_only": True, "kind": "web",
                "via": f"{PROVIDERS[prov]}에서 보기", "source": source_name, "source_id": sid, "id": f"{sid}:live:{prov}:{c['id']}",
            })
            continue
        out.append({
            "tvg_id": "", "name": c["name"], "logo": c.get("logo", ""), "chno": "",
            "group": "라디오" if c.get("radio") else (f"{PROVIDERS[prov]} 라이브" if prov in ACCOUNT else f"{PROVIDERS[prov]} 온에어"),
            "url": f"/api/iptv/{quote(sid, safe='')}/live/{prov}/{quote(c['id'], safe='')}",
            "kind": "hls", "relay": True, "radio": bool(c.get("radio")), "via": f"내장 {PROVIDERS[prov]}",
            "source": source_name, "source_id": sid, "id": f"{sid}:live:{prov}:{c['id']}",
        })
        if c.get("web_url"):   # (웨이브) 웨이브 사이트에서 보기 - DRM 채널이나 재생이 안 될 때
            out[-1]["web_url"] = c["web_url"]
        if c.get("drm"):
            out[-1]["drm"] = True
    return out
