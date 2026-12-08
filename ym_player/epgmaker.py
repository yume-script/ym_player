"""내장 EPG - epg2xml로 IPTV 편성표(XMLTV)를 이 서버가 직접 만든다 (예전 FlaskFarm 플러그인 myepg를 옮긴 것).

- epg2xml(https://github.com/epg2xml/epg2xml, BSD-3)은 KT·LG·SK·다음·네이버·티빙·웨이브·SPOTV에서 편성표를 받아 XMLTV로 만든다.
  PyPI에 없어서 ym_player/_vendor/epg2xml에 넣어 두고 `python -m epg2xml`로 따로 실행한다 (원래 코드를 고치지 않으려고).
- 만드는 방법 (설정 > 소스 > IPTV 위 "내장 EPG")
    match : "내장 EPG 사용"을 켠 IPTV 소스의 채널 이름에 맞는 채널만 (myepg의 "ALive m3uall tag-name 사용").
            제공자 우선순위대로 같은 이름(공백·대소문자 무시)의 채널을 찾고, 찾은 채널은 IPTV 채널 이름·tvg-id로 내보낸다
            -> 편성표가 그 채널에 바로 붙는다
    all   : 고른 제공자의 모든 채널 (myepg의 예전 방식. 채널이 많아 오래 걸림)
- crontab(분 시 일 월 요일)으로 정한 때마다 (하루 여러 번도. 처음 켰을 때·만든 것이 없을 때는 바로), [지금 만들기]로 언제든.
  시각은 TZ가 없으면 한국 시간. 그 때 전에 [지금 만들기]로 만든 것은 예약을 막지 않고, 실패하면 30분 뒤 다시.
- 결과: data/epg_maker/xmltv.xml -> "내장 EPG 사용"을 켠 IPTV 소스의 편성표에 합쳐진다 (server.py _iptv_epg_data).
"""
import asyncio
import json
import logging
import os
import sys
import time

from . import config_store, cronexpr, iptv

log = logging.getLogger(__name__)

PROVIDERS = ("WAVVE", "TVING", "SPOTV", "KT", "LG", "SK", "DAUM", "NAVER")   # 이 순서가 우선순위 (myepg와 같음)
ALL_PROVIDERS = ("KT", "LG", "SK", "DAUM", "NAVER", "TVING", "WAVVE", "SPOTV", "KBS", "MBC", "SBS")   # epg2xml 설정에 다 있어야 함
MODES = ("match", "all")
VENDOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_vendor")
RUN_TIMEOUT = 30 * 60   # (_epg2xml 기본값 - 편성표 받기는 설정의 timeout 분)
TIMEOUT_DEFAULT, TIMEOUT_MIN, TIMEOUT_MAX = 60, 10, 360   # 편성표 받기 시간 제한 (분)
RETRY_AFTER = 30 * 60   # 실패하면 이만큼 뒤 다시
GLOBAL = {
    "ENABLED": True, "FETCH_LIMIT": 2, "ID_FORMAT": "{ServiceId}.{Source.lower()}", "ADD_REBROADCAST_TO_TITLE": False,
    "ADD_EPNUM_TO_TITLE": True, "ADD_DESCRIPTION": True, "ADD_XMLTV_NS": False, "ADD_CHANNEL_ICON": True, "HTTP_PROXY": None,
}


def workdir():
    return os.path.join(config_store.DATA_DIR, "epg_maker")


def xml_path():
    return os.path.join(workdir(), "xmltv.xml")


def xml_mtime():
    try:
        return int(os.path.getmtime(xml_path()))
    except OSError:
        return 0


def clean_settings(raw):
    raw = raw if isinstance(raw, dict) else {}
    provs = [p for p in PROVIDERS if p in (raw.get("providers") or [])]
    cron = " ".join(str(raw.get("cron") or "").split())
    if not cron:   # 예전 설정 ("hour": 매일 그 시각 한 번)
        try:
            hour = int(raw.get("hour", 4))
        except (TypeError, ValueError):
            hour = 4
        cron = f"0 {hour if 0 <= hour <= 23 else 4} * * *"
    cronexpr.Cron(cron)   # 잘못됐으면 ValueError (설정 화면에 그대로)
    try:
        tmo = int(raw.get("timeout", TIMEOUT_DEFAULT))
    except (TypeError, ValueError):
        tmo = TIMEOUT_DEFAULT
    proxy = str(raw.get("proxy") or "").strip()[:300]
    if proxy and not proxy.lower().startswith(("http://", "https://", "socks5://", "socks5h://")):
        raise ValueError("웨이브 프록시는 http:// · socks5:// 주소로 넣어 주세요.")
    return {
        "enabled": bool(raw.get("enabled")),
        "mode": raw.get("mode") if raw.get("mode") in MODES else "match",
        "providers": provs if "providers" in raw else [p for p in PROVIDERS if p != "WAVVE"],
        "cron": cron,   # 만들 때 (crontab: 분 시 일 월 요일) - 하루에 여러 번도
        "timeout": min(max(tmo, TIMEOUT_MIN), TIMEOUT_MAX),   # 편성표 받기(epg2xml run) 시간 제한, 분
        "proxy": proxy,   # 웨이브만 (해외 서버에서 막힐 때 - myepg의 WAVVE Proxy)
    }


def load_settings(cfg=None):
    return clean_settings((cfg or config_store.load()).get("epg_maker") or {})


def load_status():
    try:
        with open(os.path.join(workdir(), "status.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def epg_config(settings, my_channels):
    """epg2xml 설정 (전부 적어 둬야 epg2xml이 "설정을 고쳤다"며 그냥 끝나지 않는다)"""
    cfg = {"GLOBAL": dict(GLOBAL)}
    for p in ALL_PROVIDERS:
        on = p in settings["providers"]
        cfg[p] = {"ENABLED": on, "MY_CHANNELS": my_channels.get(p, []) if on else []}
    if "WAVVE" in settings["providers"]:
        cfg["WAVVE"]["HTTP_PROXY"] = settings.get("proxy") or None
    return cfg


def match_channels(channel_json, wanted, providers):
    """IPTV 채널([{name, tvg_id}])마다 우선순위가 높은 제공자에서 이름이 같은 채널을 찾는다.
    반환 (제공자별 MY_CHANNELS, 찾은 수, 못 찾은 이름들)"""
    index = {}
    for p in providers:
        by = {}
        for ch in (channel_json.get(p) or {}).get("CHANNELS") or []:
            by.setdefault(iptv.normalize_name(ch.get("Name")), ch)   # (같은 이름이 지역별로 여럿이면 앞의 것)
        index[p] = by
    mine, used_ids, unmatched, found = {p: [] for p in providers}, set(), [], 0
    seen = set()
    for w in wanted:
        key = iptv.normalize_name(w.get("name"))
        if not key or key in seen:
            continue
        seen.add(key)
        hit = next(((p, index[p][key]) for p in providers if key in index[p]), None)
        if hit is None:
            unmatched.append(w["name"])
            continue
        p, ch = hit
        cid = (w.get("tvg_id") or "").strip()
        if not cid or cid in used_ids:   # (tvg-id가 겹치면 epg2xml이 멈춘다 -> 기본 id)
            cid = ""
        used_ids.add(cid)
        # Name: IPTV 채널 이름으로 내보내 편성표가 그 이름에 바로 붙게. Id: tvg-id가 있으면 그것으로
        mine[p].append({**ch, "Name": w["name"], **({"Id": cid} if cid else {})})
        found += 1
    return mine, found, unmatched


def _count_programmes(path):
    n, tail = 0, b""
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            buf = tail + chunk
            n += buf.count(b"<programme ")
            tail = buf[-12:]
            n -= tail.count(b"<programme ")   # (다음 조각과 이어 붙여 다시 셀 끝부분)
    return n + tail.count(b"<programme ")


class EpgMaker:
    def __init__(self):
        self.task = None
        self.log_tail = []

    def running(self):
        return self.task is not None and not self.task.done()

    def start(self, settings, wanted):
        """뒤에서 만들기 시작 (이미 만드는 중이면 그대로). wanted: IPTV 채널 [{name, tvg_id}]"""
        if not self.running():
            self.task = asyncio.ensure_future(self.build(settings, wanted))
            self.task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return self.task

    async def _epg2xml(self, *args, timeout=RUN_TIMEOUT):
        env = dict(os.environ)
        env["PYTHONPATH"] = VENDOR + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "epg2xml", *args, cwd=workdir(), env=env,
                                                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.PIPE)

        async def read():
            async for line in proc.stderr:
                text = line.decode("utf-8", "replace").rstrip()
                if text:
                    self.log_tail = (self.log_tail + [text[20:] if text[:4].isdigit() else text])[-40:]
        try:
            await asyncio.wait_for(asyncio.gather(read(), proc.wait()), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError(f"epg2xml이 {timeout // 60}분 안에 끝나지 않았습니다")
        if proc.returncode:
            raise RuntimeError(f"epg2xml 오류 (종료 코드 {proc.returncode})")

    async def build(self, settings, wanted):
        os.makedirs(workdir(), exist_ok=True)
        conf, chfile, out = (os.path.join(workdir(), n) for n in ("epg2xml.json", "Channel.json", "xmltv.xml.part"))
        st = {"started": int(time.time()), "mode": settings["mode"], "providers": settings["providers"]}
        self.log_tail = []
        try:
            if not settings["providers"]:
                raise RuntimeError("편성표를 받을 곳(제공자)을 하나 이상 고르세요")
            # 1) 제공자별 채널 목록 (Channel.json - 오래된 것만 새로)
            await asyncio.to_thread(_save_json, conf, epg_config(settings, {}))
            await self._epg2xml("update_channels", "--config", conf, "--channelfile", chfile, "--parallel", timeout=10 * 60)
            try:
                with open(chfile, encoding="utf-8") as f:
                    chjson = json.load(f)
            except (OSError, ValueError):
                raise RuntimeError("제공자 채널 목록(Channel.json)을 받지 못했습니다")
            st["service_channels"] = {p: (chjson.get(p) or {}).get("TOTAL", 0) for p in settings["providers"]}
            # 2) 받을 채널
            if settings["mode"] == "all":
                mine = {p: "*" for p in settings["providers"]}
                st["matched"] = sum(st["service_channels"].values())
                st["unmatched"] = []
            else:
                if not wanted:
                    raise RuntimeError("\"내장 EPG 사용\"을 켠 IPTV 소스의 채널이 없습니다")
                order = [p for p in PROVIDERS if p in settings["providers"]]
                mine, st["matched"], st["unmatched"] = match_channels(chjson, wanted, order)
                st["wanted"] = len({iptv.normalize_name(w["name"]) for w in wanted if w.get("name")})
                if not st["matched"]:
                    raise RuntimeError("제공자 채널 목록에서 IPTV 채널 이름과 같은 채널을 하나도 찾지 못했습니다")
            # 3) 편성표
            await asyncio.to_thread(_save_json, conf, epg_config(settings, mine))
            await self._epg2xml("run", "--config", conf, "--channelfile", chfile, "--xmlfile", out, "--parallel",
                                timeout=settings.get("timeout", TIMEOUT_DEFAULT) * 60)
            size = os.path.getsize(out) if os.path.exists(out) else 0
            with open(out, "rb") as f:
                head = f.read(4096)
            if b"<tv" not in head:
                raise RuntimeError("epg2xml이 XMLTV를 만들지 못했습니다")
            os.replace(out, xml_path())
            st["programmes"] = await asyncio.to_thread(_count_programmes, xml_path())
            st.update(ok=True, error="", at=int(time.time()), size=size)
            log.info("[내장 EPG] 채널 %s개 · 프로그램 %s개", st.get("matched"), st["programmes"])
        except Exception as e:  # noqa: BLE001 - 이유를 설정 화면에 그대로
            prev = load_status()
            st.update(ok=False, error=str(e), at=prev.get("at", 0) if os.path.exists(xml_path()) else 0,
                      programmes=prev.get("programmes", 0))
            log.warning("[내장 EPG] 실패: %s", e)
        st["finished"] = int(time.time())
        st["log"] = self.log_tail[-15:]
        await asyncio.to_thread(_save_json, os.path.join(workdir(), "status.json"), st)
        return st

    def due(self, settings, now=None):
        """지금 만들 때인지: 켜 있고, crontab이 마지막으로 맞은 때 뒤로 성공한 적이 없으면.
        - [지금 만들기]나 실패처럼 그 때 *전*에 끝난 것은 예약을 막지 않는다
        - 실패했으면 30분 뒤 다시"""
        if not settings["enabled"] or self.running():
            return False
        now = now or time.time()
        st = load_status()
        ok = st.get("ok", True)
        ok_at = 0
        if os.path.exists(xml_path()):   # 마지막으로 성공한 때 (예전 status.json엔 "at"이 없을 수 있음)
            ok_at = st.get("at") or (st.get("finished") if ok else 0) or 0
        if ok_at and ok_at >= scheduled_at(settings["cron"], now):
            return False
        finished = st.get("finished") or 0
        return ok or now - finished > RETRY_AFTER


def _tz():
    """정한 시각의 기준 시간대: TZ를 정했으면 그 시간대(로컬), 아니면 한국 시간 (컨테이너는 보통 UTC)"""
    return None if os.environ.get("TZ") else iptv.DEFAULT_TZ


def scheduled_at(cron, now=None):
    """now 이하에서 crontab이 마지막으로 맞은 때 (epoch 초, 없으면 0)"""
    return cronexpr.prev_time(cron, now or time.time(), _tz())


def next_runs(cron, now=None, count=3):
    """앞으로 만들 때 count개 (epoch 초) - 설정 화면에 보여 줌"""
    return cronexpr.next_times(cron, now or time.time(), count, _tz())
