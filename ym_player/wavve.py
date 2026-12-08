"""웨이브(wavve) 라이브 - 사용자의 웨이브 계정으로 로그인해 라이브 채널 목록과 방송 주소를 받는다 (내장 라이브, livetv.py).

- 로그인: POST apis.wavve.com/login (아이디·비밀번호) -> credential (로그인 토큰, 비밀번호 대신 기억)
- 채널 목록: /live/epgs (지금 시간대 편성에 있는 채널 = 서비스 중인 채널 + 지금 프로그램 제목)
- 방송 주소: /streaming?contenttype=live&action=hls (계정의 이용권으로 볼 수 있는 채널만 주소를 준다)

DRM(복제 방지)이 걸린 채널은 재생하지 않는다 (DrmProtected) - 화면에서 "웨이브에서 보기"로 웨이브 사이트를 연다.
웨이브는 한국 밖에서 오는 요청을 막는 경우가 많아서 서버가 한국에 있어야 한다.
API 모양은 공개된 연동 코드(epg2xml·Kodi 애드온)를 따랐다. 웨이브가 바꾸면 여기를 고친다.
"""
import json
import time
import uuid
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientTimeout

API = "https://apis.wavve.com"
WEB_LIVE = "https://www.wavve.com/player/live?channelid={}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
REFERER = "https://www.wavve.com/"
BASE_PARAMS = {
    "apikey": "E5F3E0D30947AA5440556471321BB6D9",
    "client_version": "6.0.1",
    "device": "pc",
    "drm": "wm",
    "partner": "pooq",
    "pooqzone": "none",
    "region": "kor",
    "targetage": "all",
}
# 라디오 채널 (영상 없음) - alive와 같은 목록
RADIO = {"C2107", "C2701", "C2702", "C2703", "C2705", "C2706", "C2708", "C2709", "C2710", "C2713", "K07", "K08", "M07", "M08"}
URL_TTL_MAX = 6 * 3600   # 방송 주소에 만료 시각이 적혀 있으면 그 1분 전까지 (최대 6시간), 없으면 livetv의 기본값


class WavveError(RuntimeError):
    pass


class LoginFailed(WavveError):
    pass


class DrmProtected(WavveError):
    """DRM이 걸린 채널 - YMP에서는 재생하지 않는다"""


def web_url(cid):
    """그 채널을 웨이브 사이트에서 여는 주소"""
    return WEB_LIVE.format(cid)


def _abs(url):
    url = str(url or "").strip()
    if not url:
        return ""
    if url.startswith(("http://", "https://")):
        return url
    return "https://" + url.lstrip("/")


def _message(data):
    if isinstance(data, dict):
        for k in ("message", "resultmessage", "msg", "error"):
            if data.get(k):
                return str(data[k])
    return ""


def parse_channels(data):
    """/live/epgs 응답 -> [{id, name, logo, radio, program}] (같은 채널은 한 번)"""
    out, seen = [], set()
    for ch in (data or {}).get("list") or []:
        cid = str(ch.get("channelid") or "").strip()
        name = str(ch.get("channelname") or "").strip()
        if not cid or not name or cid in seen:
            continue
        seen.add(cid)
        progs = ch.get("list") or []
        now = time.strftime("%Y-%m-%d %H:%M", time.localtime())
        cur = next((p for p in progs if str(p.get("starttime", "")) <= now < str(p.get("endtime", "~"))), progs[0] if progs else None)
        out.append({"id": cid, "name": name, "logo": _abs(ch.get("channelimage")), "radio": cid in RADIO,
                    "program": str((cur or {}).get("title") or ""), "web_url": web_url(cid)})
    return out


def parse_stream(data):
    """/streaming 응답 -> (주소, 쿠키). DRM이면 DrmProtected, 주소가 없거나 미리보기만이면 WavveError"""
    if not isinstance(data, dict):
        raise WavveError("웨이브가 방송 주소를 주지 않았습니다")
    info = data.get("play_info") if isinstance(data.get("play_info"), dict) else {}
    drm = data.get("drm") or info.get("drm") or info.get("drm_type") or info.get("license_url")
    url = str(info.get("hls") or data.get("playurl") or info.get("url") or "").strip()
    if drm or (not url and (info.get("dash") or str(data.get("playurl") or "").lower().split("?")[0].endswith(".mpd"))):
        raise DrmProtected("DRM(복제 방지)이 걸린 채널이라 YMP에서는 재생할 수 없습니다 - 웨이브에서 보기를 눌러 주세요.")
    if not url.startswith("http"):
        msg = _message(data)
        raise WavveError(f"웨이브가 방송 주소를 주지 않았습니다{f': {msg}' if msg else ''} (이용권에 없는 채널이거나, 한국 밖 서버는 막힙니다)")
    if "preview" in url.lower():
        raise WavveError("웨이브가 미리보기 주소만 줍니다 - 이 계정의 이용권으로는 볼 수 없는 채널입니다.")
    cookie = str(data.get("awscookie") or info.get("awscookie") or info.get("aws_cookie") or "").strip()
    return url, cookie


def url_ttl(url, default):
    """방송 주소의 만료 시각(CloudFront Policy·Expires)이 보이면 그 1분 전까지, 아니면 default초"""
    try:
        q = parse_qs(urlsplit(url).query)
        if "Expires" in q:
            exp = int(q["Expires"][0])
        elif "Policy" in q:
            import base64
            raw = q["Policy"][0].replace("-", "+").replace("_", "=").replace("~", "/")
            pol = json.loads(base64.b64decode(raw + "==="))
            exp = int(pol["Statement"][0]["Condition"]["DateLessThan"]["AWS:EpochTime"])
        else:
            return default
    except Exception:  # noqa: BLE001 - 못 읽으면 기본값
        return default
    return max(30, min(URL_TTL_MAX, exp - time.time() - 60))


class Account:
    """웨이브 계정 하나 (아이디별) - 로그인 토큰을 기억해 두고, 풀리면 다시 로그인"""

    def __init__(self, user, password):
        self.user, self.password = user, password
        self.credential = ""
        self.guid = uuid.uuid4().hex

    def _headers(self):
        return {"User-Agent": UA, "Referer": REFERER, "Origin": REFERER.rstrip("/"), "wavve-credential": self.credential or "none"}

    def _params(self, **extra):
        return {**BASE_PARAMS, "credential": self.credential or "none", **extra}

    async def login(self, http):
        if not self.user or not self.password:
            raise LoginFailed("웨이브 아이디·비밀번호가 비어 있습니다")
        body = {"type": "general", "id": self.user, "password": self.password, "profile": "0", "pushid": "", "isremember": "y"}
        last = ""
        for as_json in (True, False):   # (예전 API는 폼으로 받았다)
            kw = {"json": body} if as_json else {"data": body}
            async with http.post(f"{API}/login", params={**BASE_PARAMS, "credential": "none"}, headers={**self._headers(), "wavve-credential": "none"},
                                 timeout=ClientTimeout(total=15), **kw) as r:
                text = await r.text()
            try:
                data = json.loads(text)
            except ValueError:
                data = {}
            cred = str((data or {}).get("credential") or "").strip() if isinstance(data, dict) else ""
            if r.status < 400 and cred and cred != "none":
                self.credential = cred
                return cred
            last = _message(data) or f"HTTP {r.status}"
            if r.status in (401, 403) or "비밀번호" in last or "아이디" in last:
                break
        raise LoginFailed(f"웨이브 로그인 실패: {last} (아이디·비밀번호를 확인하세요)")

    async def _get(self, http, path, params, relogin=True):
        if not self.credential:
            await self.login(http)
        async with http.get(f"{API}{path}", params=self._params(**params), headers=self._headers(), timeout=ClientTimeout(total=15)) as r:
            text = await r.text()
        try:
            data = json.loads(text)
        except ValueError:
            data = {}
        if r.status in (401, 403) or (r.status >= 400 and "credential" in text.lower()):
            if relogin:   # 로그인이 풀렸다 - 한 번 다시
                self.credential = ""
                return await self._get(http, path, params, relogin=False)
        if r.status >= 400 and not (isinstance(data, dict) and (data.get("play_info") or data.get("playurl") or data.get("drm"))):
            raise WavveError(f"웨이브 HTTP {r.status}{f': {_message(data)}' if _message(data) else ''}")
        return data

    async def channels(self, http):
        h3 = time.localtime().tm_hour // 3 * 3
        day = time.strftime("%Y-%m-%d")
        end = f"{day} {h3 + 3:02d}:00" if h3 < 21 else f"{day} 23:59"
        data = await self._get(http, "/live/epgs", {"genre": "all", "limit": 500, "offset": 0,
                                                    "startdatetime": f"{day} {h3:02d}:00", "enddatetime": end})
        return parse_channels(data)

    async def stream(self, http, cid, quality="1080p"):
        data = await self._get(http, "/streaming", {
            "contentid": cid, "contenttype": "live", "action": "hls", "quality": quality, "isabr": "y", "ishevc": "n",
            "authtype": "cookie", "lastplayid": "none", "guid": self.guid, "deviceModelId": "Windows 10"})
        return parse_stream(data)
