"""라이브 TV 녹화 (DVR) - IPTV·VLC 소스의 채널을 서버가 ffmpeg로 받아 디스크에 남긴다.

- 녹화: 편성표의 프로그램을 [녹화 예약] 하거나, 보고 있는 채널을 [지금 녹화] (지금 프로그램이 끝날 때까지, 편성이 없으면 정한 분만큼).
  [매회 녹화]는 채널 + 제목(포함하는 글자)으로 규칙을 두면 편성표에 그 제목이 보일 때마다 알아서 예약한다.
- 받기: ffmpeg가 이 서버의 재생 주소(/api/iptv/…/mcast/… · /api/iptv/…/live/… · /api/stream 중계)를 그대로 받는다.
  그래서 멀티캐스트·셋톱 TS·HLS·내장 라이브 무엇이든 브라우저에서 나오는 채널이면 녹화도 된다 (재생 토큰 ?xt= 로 로그인).
- 저장: 녹화마다 폴더 하나에 HLS(index.m3u8 + seg_00000.ts …). 영상은 그대로(-c:v copy), 소리는 기본 AAC로 바꿔
  (멀티캐스트의 AC-3·MP2 소리를 브라우저가 못 틀어서) 어느 브라우저에서나 틀 수 있게 한다.
- 타임시프트: 녹화 중인 것도 바로 틀 수 있다. 지금까지 받은 데까지를 한 편의 영상처럼(#EXT-X-ENDLIST를 붙여) 주고,
  끝까지 보면 재생기가 더 받은 데까지 다시 불러 이어 본다 (처음부터 보기 · 되감기 · 멈췄다 보기).
- 끊기면: 녹화 시간 안이면 10초 뒤 다시 붙어 이어 쓴다(같은 재생목록에 이어서). 예비 주소가 있으면 번갈아.
- 용량: 정한 크기(GB)를 넘으면 오래된 녹화부터 지운다 ("지키기"로 표시한 것은 남김).
"""
import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import time
from collections import deque

from . import config_store, iptv, transcode

log = logging.getLogger(__name__)

AUDIO_MODES = ("aac", "copy")
TICK_SEC = 5
RETRY_SEC = 10
RULE_SCAN_SEC = 600            # 매회 녹화 규칙: 편성표를 보고 예약하는 간격
RULE_AHEAD_SEC = 36 * 3600     # 이만큼 앞까지의 편성을 예약
NOW_DEFAULT_MIN = 60           # [지금 녹화] - 편성이 없을 때 녹화할 분
MAX_HOURS = 12                 # 한 번에 녹화할 수 있는 최대 시간
SEG_RE = re.compile(r"^seg_\d{5,}\.ts$")
_ID_RE = re.compile(r"^[a-z0-9]{8,16}$")


# ---------------------------------------------------------------------------
# 설정 (설정 > 녹화, config.json의 "dvr")
# ---------------------------------------------------------------------------
DEFAULTS = {"dir": "", "max_gb": 100, "pad_before": 1, "pad_after": 3, "audio": "aac", "now_min": NOW_DEFAULT_MIN}


def clean_settings(raw):
    """틀리면 ValueError"""
    raw = raw or {}
    out = dict(DEFAULTS)
    d = str(raw.get("dir") or "").strip()
    if d and not os.path.isabs(d):
        raise ValueError("녹화 폴더는 /mnt/hdd/recordings 같은 절대 경로로 넣어 주세요 (비우면 data/recordings).")
    out["dir"] = d
    try:
        out["max_gb"] = max(1, min(100000, int(raw.get("max_gb", DEFAULTS["max_gb"]))))
        out["pad_before"] = max(0, min(30, int(raw.get("pad_before", DEFAULTS["pad_before"]))))
        out["pad_after"] = max(0, min(120, int(raw.get("pad_after", DEFAULTS["pad_after"]))))
        out["now_min"] = max(5, min(MAX_HOURS * 60, int(raw.get("now_min", DEFAULTS["now_min"]))))
    except (TypeError, ValueError):
        raise ValueError("녹화 설정의 숫자 칸을 확인해 주세요.")
    audio = str(raw.get("audio") or "aac")
    out["audio"] = audio if audio in AUDIO_MODES else "aac"
    return out


def load_settings():
    try:
        return clean_settings(config_store.load().get("dvr") or {})
    except ValueError:
        return dict(DEFAULTS)


def rec_root(settings=None):
    s = settings or load_settings()
    return s["dir"] or os.path.join(config_store.DATA_DIR, "recordings")


def _store_path():
    return os.path.join(config_store.DATA_DIR, "dvr.json")


# ---------------------------------------------------------------------------
# 재생목록 (HLS) 다루기
# ---------------------------------------------------------------------------
def playlist_info(path):
    """index.m3u8 -> (조각 수, 길이 초, 끝났는지)"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return 0, 0.0, False
    dur, n = 0.0, 0
    for m in re.finditer(r"#EXTINF:([0-9.]+)", text):
        n += 1
        try:
            dur += float(m.group(1))
        except ValueError:
            pass
    return n, dur, "#EXT-X-ENDLIST" in text


def snapshot_playlist(text):
    """녹화 중인 재생목록 -> 지금까지 받은 것만 한 편의 영상처럼 (끝 표시 붙이기). 재생기가 길이를 알고 되감을 수 있게"""
    text = text.rstrip("\n") + "\n"
    if "#EXT-X-ENDLIST" not in text:
        text += "#EXT-X-ENDLIST\n"
    return text


def strip_endlist(path):
    """끊겨서 다시 붙기 전에: ffmpeg가 끝내며 붙인 끝 표시를 떼어 이어 쓰게"""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return
    if "#EXT-X-ENDLIST" in text:
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.write(text.replace("#EXT-X-ENDLIST\n", "").replace("#EXT-X-ENDLIST", ""))
        os.replace(path + ".tmp", path)


def finish_playlist(path):
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return
    if "#EXT-X-ENDLIST" not in text:
        with open(path, "a", encoding="utf-8") as f:
            f.write(("" if text.endswith("\n") else "\n") + "#EXT-X-ENDLIST\n")


def dir_size(path):
    total = 0
    try:
        for e in os.scandir(path):
            if e.is_file():
                total += e.stat().st_size
    except OSError:
        pass
    return total


_PICKY = None


def _hls_picky_opt():
    """ffmpeg 7.1+의 hls 입력은 조각 주소의 확장자를 따진다 (/api/stream?url=… 은 확장자가 없음) - 그 옵션이 있으면 끈다"""
    global _PICKY
    if _PICKY is None:
        try:
            out = subprocess.run([transcode.ffmpeg_path() or "ffmpeg", "-hide_banner", "-h", "demuxer=hls"],
                                 capture_output=True, text=True, timeout=10, check=False).stdout
            _PICKY = "extension_picky" in out
        except (OSError, subprocess.SubprocessError):
            _PICKY = False
    return ["-extension_picky", "0"] if _PICKY else []


def ffmpeg_args(url, out_dir, audio="aac", seconds=0, resume=False, hls=False):
    args = [transcode.ffmpeg_path() or "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "warning",
            "-rw_timeout", "20000000", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
            *(_hls_picky_opt() if hls else []), "-i", url,   # (hls 입력 전용 옵션 - 다른 입력에 주면 ffmpeg가 거절)
            "-map", "0:v:0?", "-map", "0:a?", "-sn", "-dn", "-c:v", "copy"]
    args += ["-c:a", "aac", "-b:a", "192k"] if audio == "aac" else ["-c:a", "copy"]
    if seconds > 0:
        args += ["-t", str(int(seconds))]
    flags = "append_list+independent_segments" + ("+discont_start" if resume else "")
    args += ["-max_muxing_queue_size", "4096", "-f", "hls", "-hls_time", "6", "-hls_list_size", "0",
             "-hls_playlist_type", "event", "-hls_flags", flags,
             "-hls_segment_filename", os.path.join(out_dir, "seg_%05d.ts"), os.path.join(out_dir, "index.m3u8")]
    return args


# ---------------------------------------------------------------------------
# 녹화 목록 + 돌리기
# ---------------------------------------------------------------------------
PUBLIC_KEYS = ("id", "sid", "source", "ch_id", "ch_name", "logo", "title", "desc", "start", "end", "status", "error",
               "user", "created", "size", "duration", "rule", "keep", "started", "finished")


def new_id():
    return secrets.token_hex(5)


def match_rule(rule, title):
    kw = iptv.normalize_name(rule.get("keyword"))
    return bool(kw) and kw in iptv.normalize_name(title)


class Job:
    def __init__(self, proc):
        self.proc = proc
        self.log = deque(maxlen=20)
        self.stopping = False
        self.reader = asyncio.ensure_future(self._read())

    async def _read(self):
        try:
            while True:
                line = await self.proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").strip()
                if text:
                    self.log.append(text)
        except Exception:  # noqa: BLE001
            pass

    def alive(self):
        return self.proc.returncode is None

    async def stop(self, wait=15):
        """q 대신 SIGINT - ffmpeg가 재생목록을 마무리(끝 표시)하고 나간다"""
        self.stopping = True
        if self.alive():
            try:
                self.proc.send_signal(signal.SIGINT)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(self.proc.wait(), wait)
            except asyncio.TimeoutError:
                self.proc.kill()
                await self.proc.wait()
        try:
            await asyncio.wait_for(self.reader, 2)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            pass


class Dvr:
    """resolve(rec, attempt) -> 받을 주소 (서버가 채널 목록에서 찾아 준다). programmes(sid, ch_id, ch_name) -> 편성 목록"""

    def __init__(self, resolve=None, programmes=None):
        self.resolve = resolve
        self.programmes = programmes
        self.recs = []
        self.rules = []
        self.jobs = {}
        self.retry_at = {}
        self.attempts = {}
        self.last_error = {}
        self.rules_at = 0
        self._loaded = False

    # ----- 저장 -----
    def load(self):
        try:
            with open(_store_path(), encoding="utf-8") as f:
                d = json.load(f)
            self.recs = [r for r in d.get("recs", []) if isinstance(r, dict) and _ID_RE.match(str(r.get("id", "")))]
            self.rules = [r for r in d.get("rules", []) if isinstance(r, dict) and _ID_RE.match(str(r.get("id", "")))]
        except (OSError, ValueError):
            self.recs, self.rules = [], []
        self._loaded = True

    def save(self):
        path = _store_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"recs": self.recs, "rules": self.rules}, f, ensure_ascii=False, indent=1)
        os.replace(path + ".tmp", path)

    def ensure(self):
        if not self._loaded:
            self.load()

    # ----- 찾기·보이기 -----
    def get(self, rid):
        self.ensure()
        return next((r for r in self.recs if r["id"] == rid), None)

    def rec_dir(self, rec, settings=None):
        return os.path.join(rec_root(settings), rec["id"])

    def playlist(self, rec):
        return os.path.join(self.rec_dir(rec), "index.m3u8")

    def public(self, rec):
        out = {k: rec.get(k) for k in PUBLIC_KEYS}
        if rec["status"] == "recording":
            _n, dur, _ = playlist_info(self.playlist(rec))
            out["duration"] = round(dur, 1)
            out["size"] = dir_size(self.rec_dir(rec))
            job = self.jobs.get(rec["id"])
            out["connected"] = bool(job and job.alive())
            if not out["connected"] and self.last_error.get(rec["id"]):
                out["error"] = self.last_error[rec["id"]]
        return out

    def listing(self):
        self.ensure()
        order = {"recording": 0, "scheduled": 1, "done": 2, "failed": 2}
        recs = sorted(self.recs, key=lambda r: (order.get(r["status"], 3), r["start"] if r["status"] == "scheduled" else -r["start"]))
        return [self.public(r) for r in recs]

    def window(self, rec, settings):
        if rec.get("now"):
            return rec["start"], rec["end"]
        return rec["start"] - settings["pad_before"] * 60, rec["end"] + settings["pad_after"] * 60

    # ----- 바꾸기 -----
    def add(self, sid, source, ch, title, start, end, user="", desc="", rule="", now=False):
        """예약(또는 지금 녹화) 하나. 같은 채널·같은 시작이 이미 있으면 그것"""
        self.ensure()
        start, end = int(start), int(end)
        if end <= start:
            raise ValueError("끝나는 시각이 시작보다 앞입니다.")
        if end - start > MAX_HOURS * 3600:
            raise ValueError(f"한 번에 {MAX_HOURS}시간까지 녹화할 수 있습니다.")
        if end <= time.time():
            raise ValueError("이미 끝난 프로그램입니다.")
        for r in self.recs:
            if r["sid"] == sid and r["ch_id"] == str(ch["id"]) and r["start"] == start and r["status"] in ("scheduled", "recording"):
                return r
        rec = {"id": new_id(), "sid": sid, "source": source, "ch_id": str(ch["id"]), "ch_name": ch.get("name", ""),
               "tvg_id": ch.get("tvg_id", ""), "logo": ch.get("logo", ""), "title": str(title or ch.get("name", ""))[:200],
               "desc": str(desc or "")[:1000], "start": start, "end": end, "status": "scheduled", "error": "", "user": user,
               "created": int(time.time()), "size": 0, "duration": 0, "rule": rule, "keep": False, "now": bool(now)}
        self.recs.append(rec)
        self.save()
        return rec

    async def remove(self, rid, delete_files=True):
        rec = self.get(rid)
        if not rec:
            return False
        job = self.jobs.pop(rid, None)
        if job:
            await job.stop()
        self.recs = [r for r in self.recs if r["id"] != rid]
        self.save()
        if delete_files:
            await asyncio.to_thread(shutil.rmtree, self.rec_dir(rec), True)
        return True

    async def stop(self, rid):
        """녹화 중인 것을 지금 끝내기 (받은 데까지 남김)"""
        rec = self.get(rid)
        if not rec or rec["status"] != "recording":
            return rec
        rec["end"] = min(rec["end"], int(time.time()))
        rec["now"] = True   # (뒤 여유 시간 없이)
        job = self.jobs.pop(rid, None)
        if job:
            await job.stop()
        await self._finish(rec)
        return rec

    def set_keep(self, rid, keep):
        rec = self.get(rid)
        if rec:
            rec["keep"] = bool(keep)
            self.save()
        return rec

    def add_rule(self, sid, source, ch, keyword, user=""):
        self.ensure()
        keyword = str(keyword or "").strip()[:100]
        if not keyword:
            raise ValueError("제목(포함할 글자)을 넣어 주세요.")
        for r in self.rules:
            if r["sid"] == sid and r["ch_id"] == str(ch["id"]) and iptv.normalize_name(r["keyword"]) == iptv.normalize_name(keyword):
                return r
        rule = {"id": new_id(), "sid": sid, "source": source, "ch_id": str(ch["id"]), "ch_name": ch.get("name", ""),
                "tvg_id": ch.get("tvg_id", ""), "logo": ch.get("logo", ""), "keyword": keyword, "user": user, "created": int(time.time())}
        self.rules.append(rule)
        self.rules_at = 0   # 다음 차례에 바로 예약
        self.save()
        return rule

    def remove_rule(self, rid, drop_scheduled=True):
        self.ensure()
        before = len(self.rules)
        self.rules = [r for r in self.rules if r["id"] != rid]
        if drop_scheduled:
            self.recs = [r for r in self.recs if not (r.get("rule") == rid and r["status"] == "scheduled")]
        self.save()
        return len(self.rules) != before

    # ----- 돌리기 -----
    async def loop(self):
        self.ensure()
        # 서버를 다시 켰을 때: 녹화 중이던 것은 시간이 남았으면 이어서, 지났으면 마무리
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("[녹화] %s", e)
            await asyncio.sleep(TICK_SEC)

    async def tick(self, now=None):
        self.ensure()
        now = now or time.time()
        settings = load_settings()
        changed = False
        for rec in list(self.recs):
            st = rec["status"]
            if st not in ("scheduled", "recording"):
                continue
            w0, w1 = self.window(rec, settings)
            job = self.jobs.get(rec["id"])
            if now >= w1:
                if job:
                    self.jobs.pop(rec["id"], None)
                    await job.stop()
                if st == "scheduled":
                    rec.update(status="failed", error="녹화할 시간에 서버가 꺼져 있었습니다.")
                    changed = True
                else:
                    await self._finish(rec)
                continue
            if now < w0:
                continue
            if job and job.alive():
                continue
            if job:   # 끊겼다
                self.jobs.pop(rec["id"], None)
                try:
                    await asyncio.wait_for(job.reader, 2)
                except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                    pass
                tail = " / ".join(list(job.log)[-2:]) or f"ffmpeg 종료 코드 {job.proc.returncode}"
                self.last_error[rec["id"]] = f"끊겨서 다시 붙는 중{': ' + tail if tail else ''}"
                log.info("[녹화] %s 끊김 (%s) - %d초 뒤 다시", rec["title"], tail, RETRY_SEC)
                self.retry_at[rec["id"]] = now + RETRY_SEC
            if now < self.retry_at.get(rec["id"], 0):
                continue
            await self._start(rec, settings, w1 - now)
            changed = changed or st != rec["status"]
        if changed:
            self.save()
        if self.rules and now - self.rules_at >= RULE_SCAN_SEC and self.programmes:
            self.rules_at = now
            await self.scan_rules(now)

    async def _start(self, rec, settings, seconds):
        if not transcode.available():
            rec.update(status="failed", error="서버에 ffmpeg가 없어 녹화할 수 없습니다.")
            self.save()
            return
        attempt = self.attempts.get(rec["id"], 0)
        self.attempts[rec["id"]] = attempt + 1
        try:
            got = await self.resolve(rec, attempt)
            url, kind = got if isinstance(got, tuple) else (got, "")
        except Exception as e:  # noqa: BLE001
            self.last_error[rec["id"]] = str(e)
            self.retry_at[rec["id"]] = time.time() + RETRY_SEC * 3
            log.info("[녹화] %s 주소를 못 찾음: %s", rec["title"], e)
            if rec["status"] == "scheduled":
                rec.update(status="recording", started=int(time.time()))
                self.save()
            return
        out = self.rec_dir(rec, settings)
        os.makedirs(out, exist_ok=True)
        pl = os.path.join(out, "index.m3u8")
        resume = os.path.exists(pl)
        if resume:
            strip_endlist(pl)
        args = ffmpeg_args(url, out, settings["audio"], seconds + 30, resume, hls=kind == "hls")
        proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        self.jobs[rec["id"]] = Job(proc)
        if rec["status"] == "scheduled":
            rec.update(status="recording", started=int(time.time()), error="")
            self.save()
        log.info("[녹화] 시작: %s - %s (%d초)", rec["ch_name"], rec["title"], seconds)

    async def _finish(self, rec):
        pl = self.playlist(rec)
        await asyncio.to_thread(finish_playlist, pl)
        n, dur, _ = await asyncio.to_thread(playlist_info, pl)
        rec["size"] = await asyncio.to_thread(dir_size, self.rec_dir(rec))
        rec["duration"] = round(dur, 1)
        rec["finished"] = int(time.time())
        if not n:
            job_log = self.last_error.get(rec["id"])
            log.warning("[녹화] 받은 것 없음: %s - %s (%s)", rec["ch_name"], rec["title"], job_log)
        if n:
            rec.update(status="done", error="")
        else:
            rec.update(status="failed", error=self.last_error.get(rec["id"]) or "받은 방송이 없습니다.")
        for d in (self.retry_at, self.attempts, self.last_error):
            d.pop(rec["id"], None)
        self.save()
        log.info("[녹화] 끝: %s - %s (%s, %.0f초)", rec["ch_name"], rec["title"], rec["status"], dur)
        await self.trim()

    async def trim(self):
        """정한 용량을 넘으면 오래된 녹화부터 지운다 (지키기·녹화 중은 남김)"""
        limit = load_settings()["max_gb"] * 1024 ** 3
        done = [r for r in self.recs if r["status"] in ("done", "failed")]
        total = sum(r.get("size") or 0 for r in done) + sum(dir_size(self.rec_dir(r)) for r in self.recs if r["status"] == "recording")
        for rec in sorted(done, key=lambda r: r.get("finished") or r["start"]):
            if total <= limit:
                break
            if rec.get("keep"):
                continue
            total -= rec.get("size") or 0
            log.info("[녹화] 용량이 넘쳐 지움: %s - %s", rec["ch_name"], rec["title"])
            await self.remove(rec["id"])

    async def scan_rules(self, now=None):
        """매회 녹화: 규칙의 채널 편성에서 제목이 맞는 앞으로의 프로그램을 예약"""
        now = now or time.time()
        added = 0
        for rule in list(self.rules):
            try:
                progs = await self.programmes(rule)
            except Exception as e:  # noqa: BLE001
                log.info("[녹화] 매회 녹화 '%s' 편성표 실패: %s", rule["keyword"], e)
                continue
            ch = {"id": rule["ch_id"], "name": rule["ch_name"], "tvg_id": rule.get("tvg_id", ""), "logo": rule.get("logo", "")}
            for p in progs or []:
                start, stop, title = p[0], p[1] or p[0] + 3600, p[2]
                # (이미 시작한 방송은 빼고 - 규칙을 만들자마자 중간부터 녹화하지 않게)
                if start <= now or start > now + RULE_AHEAD_SEC or not match_rule(rule, title):
                    continue
                if any(r["sid"] == rule["sid"] and r["ch_id"] == rule["ch_id"] and r["start"] == start for r in self.recs):
                    continue
                try:
                    self.add(rule["sid"], rule["source"], ch, title, start, stop, rule.get("user", ""),
                             desc=p[3] if len(p) > 3 else "", rule=rule["id"])
                    added += 1
                except ValueError:
                    pass
        return added

    async def close(self):
        for rid, job in list(self.jobs.items()):
            await job.stop(5)
        self.jobs.clear()
