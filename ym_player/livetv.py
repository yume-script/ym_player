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

방송사들은 한국 밖에서 오는 요청에 방송 주소를 주지 않는다 (GEO Block) - 이 서버가 한국에 있어야 나온다.
재생은 /api/iptv/{소스}/live/{방송사}/{채널} -> 그때 받은 주소를 서버 중계(/api/stream, Referer 포함)로 넘긴다.
"""
import asyncio
import json
import time

from aiohttp import ClientTimeout

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
PROVIDERS = {"kbs": "KBS", "mbc": "MBC", "sbs": "SBS"}
REFERER = {"kbs": "https://onair.kbs.co.kr/", "mbc": "https://onair.imbc.com/", "sbs": "https://www.sbs.co.kr/"}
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


def clean_options(raw):
    """IPTV 소스 설정: live (방송사 목록), live_radio (라디오 채널도)"""
    got = raw.get("live") or []
    if isinstance(got, str):
        got = [x.strip() for x in got.split(",")]
    return {"live": [p for p in PROVIDERS if p in got], "live_radio": bool(raw.get("live_radio"))}


class Directory:
    """방송사별 채널 목록(30분)과 방송 주소(2분)"""

    def __init__(self):
        self.lists = {}   # 방송사 -> (받은 시각, 채널 목록)
        self.urls = {}    # (방송사, 채널) -> (주소, 받은 시각)
        self.locks = {p: asyncio.Lock() for p in PROVIDERS}

    async def _get(self, http, url, prov, as_json=True):
        headers = {"User-Agent": UA, "Referer": REFERER[prov]}
        async with http.get(url, headers=headers, timeout=ClientTimeout(total=15)) as r:
            if r.status >= 400:
                raise RuntimeError(f"{PROVIDERS[prov]} HTTP {r.status}")
            body = (await r.read()).decode("utf-8", "replace")
        return json.loads(body) if as_json else body

    async def _load(self, http, prov):
        if prov == "kbs":
            return parse_kbs_page(await self._get(http, KBS_PAGE, prov, as_json=False))
        if prov == "mbc":
            return parse_mbc_list(await self._get(http, f"{MBC_LIST}?t={int(time.time())}", prov))
        return parse_sbs_list(await self._get(http, SBS_LIST, prov))

    async def channels(self, http, prov, force=False):
        """그 방송사의 채널 목록 [{id, name, logo, radio, program?}] (못 받으면 예전 목록, 그것도 없으면 예외)"""
        async with self.locks[prov]:
            hit = self.lists.get(prov)
            if hit and not force and time.time() - hit[0] < LIST_TTL:
                return hit[1]
            try:
                got = await self._load(http, prov)
            except Exception:
                if hit:
                    return hit[1]
                raise
            self.lists[prov] = (time.time(), got)
            return got

    async def resolve(self, http, prov, cid, force=False):
        """그 채널의 지금 방송 주소 (몇 분 기억)"""
        key = (prov, cid)
        hit = self.urls.get(key)
        if hit and not force and time.time() - hit[1] < url_ttl(prov):
            return hit[0]
        if prov == "kbs":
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
        self.urls[key] = (url, time.time())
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
        out.append({
            "tvg_id": "", "name": c["name"], "logo": c.get("logo", ""), "chno": "",
            "group": "라디오" if c.get("radio") else f"{PROVIDERS[prov]} 온에어",
            "url": f"/api/iptv/{quote(sid, safe='')}/live/{prov}/{quote(c['id'], safe='')}",
            "kind": "hls", "relay": True, "radio": bool(c.get("radio")), "via": f"내장 {PROVIDERS[prov]}",
            "source": source_name, "source_id": sid, "id": f"{sid}:live:{prov}:{c['id']}",
        })
    return out
