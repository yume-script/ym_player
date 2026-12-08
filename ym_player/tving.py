"""티빙(TVING) 편성표 - 티빙의 공개 편성표로 채널 목록과 방송 중인 프로그램을 보여 주고, 누르면 티빙 사이트에서 연다.

YMP는 티빙 영상을 받거나 재생하지 않는다 (로그인도 하지 않음). 채널을 누르면 티빙 사이트의 그 채널 화면을
새 탭으로 열고, 볼 수 있는지는 그 사람의 티빙 이용권대로다.
편성표는 epg2xml(내장 EPG)의 TVING 제공자와 같은 공개 주소 (/v2/media/schedules - 한 번에 20채널, 3시간까지).
"""
import time
from datetime import datetime, timedelta, timezone

from aiohttp import ClientTimeout

API = "https://api.tving.com/v2/media/schedules"
WEB_LIVE = "https://www.tving.com/live/player/{}"
IMG = "https://image.tving.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
REFERER = "https://www.tving.com/schedule/main.do"
BASE_PARAMS = {
    "pageSize": "20", "order": "chno", "scope": "all", "adult": "all", "free": "all",
    "screenCode": "CSSD0100", "networkCode": "CSND0900", "osCode": "CSOD0900", "teleCode": "CSCD0900",
    "apiKey": "1e7952d0917d6aab1f0293a063697610",
}
KST = timezone(timedelta(hours=9))
LOGO_CODES = ("CAIC2300", "CAIC1600", "CAIC0100", "CAIC0400")
MAX_PAGES = 30


def web_url(code):
    """그 채널을 티빙 사이트에서 여는 주소"""
    return WEB_LIVE.format(code)


def tvg_id(code):
    """편성표 매칭용 채널 id (다른 편성표의 id와 겹치지 않게)"""
    return f"tving.{code}"


def _logo(item):
    imgs = item.get("image") if isinstance(item.get("image"), list) else []
    for code in LOGO_CODES:
        for x in imgs:
            if x.get("code") == code and (x.get("url") or x.get("url2")):
                return IMG + (x.get("url") or x.get("url2"))
    return ""


def _ko(v):
    return str((v or {}).get("ko") or "") if isinstance(v, dict) else str(v or "")


def _ts(value):
    """20261208093000 (KST) -> 유닉스 초"""
    try:
        return int(datetime.strptime(str(value), "%Y%m%d%H%M%S").replace(tzinfo=KST).timestamp())
    except (TypeError, ValueError):
        return None


def parse_schedules(items):
    """/v2/media/schedules 결과 여러 쪽 -> (채널 목록, {tvg_id: [[시작, 끝, 제목, 설명, 분류]]})"""
    chans, progs, seen = [], {}, set()
    for x in items:
        code = str(x.get("channel_code") or "").strip()
        name = _ko(x.get("channel_name")).strip()
        if not code or not name:
            continue
        lst = progs.setdefault(tvg_id(code), [])
        for s in x.get("schedules") or []:
            body = s.get("movie") or s.get("program") or {}
            start, end = _ts(s.get("broadcast_start_time")), _ts(s.get("broadcast_end_time"))
            if start is None:
                continue
            title = _ko(body.get("name")) or "제목 없음"
            if (s.get("episode") or {}).get("frequency"):
                title += f" {s['episode']['frequency']}회"
            desc = _ko(body.get("synopsis") or body.get("story"))[:500]
            row = [start, end, title, desc, _ko(body.get("category1_name"))]
            if not lst or lst[-1][0] != start:
                lst.append(row)
        if code in seen:
            continue
        seen.add(code)
        chans.append({"id": code, "name": name, "logo": _logo(x), "web_url": web_url(code), "tvg_id": tvg_id(code)})
    for lst in progs.values():
        lst.sort(key=lambda p: p[0])
    return chans, {k: v for k, v in progs.items() if v}


def windows(now=None, hours=9):
    """지금 3시간 칸부터 hours시간 동안의 (날짜, 시작, 끝) - 티빙은 한 번에 3시간까지"""
    now = datetime.fromtimestamp(now or time.time(), KST)
    start = now.replace(minute=0, second=0, microsecond=0, hour=now.hour // 3 * 3)
    out = []
    for i in range(max(1, hours // 3)):
        t = start + timedelta(hours=3 * i)
        end = "240000" if t.hour == 21 else f"{t.hour + 3:02d}0000"
        out.append((t.strftime("%Y%m%d"), f"{t.hour:02d}0000", end))
    return out


async def _page_all(http, day, start, end):
    items = []
    for page in range(1, MAX_PAGES + 1):
        params = {**BASE_PARAMS, "pageNo": str(page), "broadDate": day, "broadcastDate": day,
                  "startBroadTime": start, "endBroadTime": end}
        async with http.get(API, params=params, headers={"User-Agent": UA, "Referer": REFERER},
                            timeout=ClientTimeout(total=15)) as r:
            if r.status >= 400:
                raise RuntimeError(f"티빙 편성표 HTTP {r.status}")
            data = await r.json(content_type=None)
        if (data.get("header") or {}).get("status") not in (200, "200", None):
            raise RuntimeError(f"티빙 편성표 오류: {(data.get('header') or {}).get('message') or data.get('header')}")
        body = data.get("body") or {}
        items.extend(body.get("result") or [])
        if body.get("has_more") != "Y":
            break
    return items


async def schedules(http, hours=9):
    """지금부터 hours시간의 티빙 편성 -> (채널 목록, 편성표). 첫 칸(지금)을 못 받으면 예외, 뒤 칸은 받은 만큼"""
    items = []
    for i, (day, start, end) in enumerate(windows(hours=hours)):
        try:
            items.extend(await _page_all(http, day, start, end))
        except Exception:
            if i == 0:
                raise
            break
    return parse_schedules(items)
