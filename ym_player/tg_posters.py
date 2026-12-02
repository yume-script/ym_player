"""텔레그램 채널 영상의 작품 정보(TMDB 포스터) 찾아 두기.

예전에는 자동 올리기(plex_to_tg.Mirror)가 같이 했다. 자동 올리기는 따로 설치하는 tgup(https://github.com/yume-script/tgup)으로
옮겨 갔고, 목록 카드 포스터를 채우는 이 일만 여기 남았다.
  - auto_tmdb: 10분마다 채널에서 작품 정보가 아직 없는 영상을 찾아 둔다 (한 번에 AUTO_TMDB_MAX개, 못 찾은 것은 하루 뒤에 다시)
  - fill_channel_tmdb: [목록 새로 고침] - 그 채널에서 지금 찾는다 (예전에 못 찾은 것도 다시)
TMDB에서 못 찾으면 애니는 AniList, 드라마·예능은 위키백과에서 (metasource.fallback).
"""
import asyncio
import logging
import time

from . import config_store, telegram_src

log = logging.getLogger("ym_player.tg_posters")
AUTO_TMDB_SEC = 10 * 60     # 텔레그램 채널의 작품 정보(TMDB)가 없는 영상을 이만큼마다 찾아 둔다 (목록 카드 포스터)
AUTO_TMDB_MAX = 150         # 한 번에 찾는 작품 수
AUTO_TMDB_MISS = 86400      # 못 찾은 작품은 하루 뒤에 다시 ([목록 새로 고침]은 바로 다시)
LOOP_SEC = 120
OK = ("ok", "ok-anilist", "ok-wiki", "cached")


class TgPosters:
    def __init__(self, tg_for, http):
        """tg_for(id) -> TelegramSource, http() -> ClientSession"""
        self.tg_for, self.http = tg_for, http
        self._auto_tmdb_at = 0   # 마지막으로 채널들의 작품 정보를 찾아 둔 때
        self._tmdb_done = {}     # (소스, 채널) -> 다 찾아 본 때의 채널 모양 (영상 수, 마지막 메시지) - 그대로면 다시 훑지 않음

    @staticmethod
    def _tmdb_key(tg_id):
        cfg = config_store.load()
        key = str((config_store.get_source(cfg, tg_id) or {}).get("tmdb_key") or "").strip()
        if not key:   # 계정이 여럿이면 TMDB 키는 한 곳에만 넣어도 되게 (다른 텔레그램 소스의 키)
            key = next((str(s.get("tmdb_key")).strip() for s in cfg.get("sources", []) if s.get("type") == "telegram" and s.get("tmdb_key")), "")
        return key

    async def _lookup_poster(self, tg_id, tgt, force=False):
        """작품 하나를 TMDB에서 찾아 작품 정보 저장소(meta 표)에 넣는다.
        돌려주는 값: "ok" / "cached"(이미 찾아 둠 - 같은 드라마의 다른 회차, 직접 고른 것) / 못 찾은 까닭"""
        hit = telegram_src.meta_get(tg_id, tgt["mkey"])
        if hit and (hit["manual"] or (hit["data"] and not force)):
            return "cached"
        key = self._tmdb_key(tg_id)
        from . import metasource, tmdb
        tid, data = None, None
        if key:
            api = tmdb.Tmdb(self.http(), key)
            try:
                tid = await api.find(tgt["kind"], tgt["titles"], tgt.get("year") or "")
                data = await api.details(tgt["kind"], tid) if tid else None
            except Exception as e:  # noqa: BLE001 - 연결 실패·키 오류 등은 나중에 다시
                return f"TMDB 오류: {e}"[:200]
        if not data:   # TMDB에서 못 찾았거나 키가 없으면 애니는 AniList, 드라마·예능은 위키백과에서
            data, failed = await metasource.fallback(self.http(), tgt)
            if failed and not data:   # 요청 제한·연결 실패: 못 찾은 것으로 적지 않고 나중에 다시
                return "TMDB 오류: AniList·위키백과에 묻지 못함" if key else "AniList·위키백과 오류"
            tid = None
        if not data:
            return "TMDB에서 못 찾음" if key else "TMDB 키 없음 (설정 > 소스 > 텔레그램) · AniList·위키백과에서도 못 찾음"
        telegram_src.meta_put(tg_id, tgt["mkey"], tgt["kind"], tid, data)
        if not data.get("poster"):
            return "TMDB에 포스터 없음"
        return {"anilist": "ok-anilist", "wikipedia": "ok-wiki"}.get(data.get("source"), "ok")

    async def auto_tmdb(self, force=False):
        """텔레그램 채널에 들어온 영상 중 작품 정보(TMDB)가 아직 없는 것을 찾아 둔다 - 예전엔 영상을 한 번 열어 보거나
        [정보 고치기]를 해야 목록 카드에 포스터가 붙었다 (다른 프로그램·자동 올리기로 올린 mp4 등). 찾은 수"""
        now = time.time()
        if not force and now - self._auto_tmdb_at < AUTO_TMDB_SEC:
            return 0
        self._auto_tmdb_at = now
        found = tried = 0
        for s in config_store.load().get("sources", []):
            if s.get("type") != "telegram" or not self._tmdb_key(s.get("id")):
                continue
            try:
                chans = [int(c) for c in getattr(self.tg_for(s["id"]), "channels", None) or []]
            except Exception:  # noqa: BLE001 - 지운 소스 등
                continue
            for ch in chans:
                sig = await asyncio.to_thread(telegram_src.channel_sig, s["id"], ch)
                if sig and self._tmdb_done.get((s["id"], ch)) == sig and not force:
                    continue
                left = False
                for t in await asyncio.to_thread(telegram_src.tmdb_targets, s["id"], ch):
                    # 찾았어도 포스터가 없으면(포스터 없는 항목으로 맞춰졌거나 그때 그림이 없었음) 하루에 한 번 다시
                    if t["manual"] or (t["have"] and t.get("poster", True)) or (t["fetched"] and now - t["fetched"] < AUTO_TMDB_MISS):
                        continue
                    if tried >= AUTO_TMDB_MAX:
                        left = True
                        break
                    tried += 1
                    res = await self._lookup_poster(s["id"], t, force=t["have"])
                    if res in ("ok", "ok-anilist", "ok-wiki"):
                        found += 1
                    elif res == "TMDB에서 못 찾음":   # 못 찾은 것도 적어 두어 AUTO_TMDB_MISS 뒤에 다시
                        telegram_src.meta_put(s["id"], t["mkey"], t["kind"], None, None)
                    elif res.startswith("TMDB 오류"):
                        left = True
                        break
                    await asyncio.sleep(0.25)   # TMDB에 너무 빨리 묻지 않게
                if not left and sig:
                    self._tmdb_done[(s["id"], ch)] = sig
                if tried >= AUTO_TMDB_MAX:
                    self._auto_tmdb_at = now - AUTO_TMDB_SEC + 120   # 남은 것은 2분 뒤에 이어서
                    return found
        if found:
            log.info("텔레그램 작품 정보: %d개를 TMDB에서 찾아 두었습니다", found)
        return found

    async def fill_channel_tmdb(self, sid, channel, limit=150, budget=50.0):
        """[목록 새로 고침]: 이 채널에서 작품 정보(TMDB)가 없는 영상을 지금 찾는다 - 예전에 못 찾은 것도 다시.
        budget초 안에서 limit개까지. 돌려주는 값: {"found", "tried", "left", "missing": [못 찾은 제목], "error"}"""
        out = {"found": 0, "tried": 0, "left": 0, "missing": [], "error": ""}
        if not self._tmdb_key(sid):
            out["error"] = "TMDB 키가 없습니다 (설정 > 소스 > 텔레그램)."
            return out
        # 아직 못 찾은 것 + 찾았지만 포스터가 없는 것 (직접 고른 것은 그대로)
        todo = [t for t in await asyncio.to_thread(telegram_src.tmdb_targets, sid, int(channel))
                if not t["manual"] and not (t["have"] and t.get("poster", True))]
        end = time.time() + budget
        for i, t in enumerate(todo):
            if out["tried"] >= limit or time.time() > end:
                out["left"] = len(todo) - i
                break
            out["tried"] += 1
            res = await self._lookup_poster(sid, t, force=True)
            if res in OK:
                out["found"] += 1
            elif res == "TMDB에서 못 찾음":
                telegram_src.meta_put(sid, t["mkey"], t["kind"], None, None)
                out["missing"].append(" / ".join(x for x in t.get("titles") or [] if x) or t["mkey"])
            elif res == "TMDB에 포스터 없음":
                out["missing"].append((" / ".join(x for x in t.get("titles") or [] if x) or t["mkey"]) + " (포스터 없음)")
            else:   # 키 오류·연결 실패 - 더 해도 같다
                out["error"] = res
                out["left"] = len(todo) - i - 1
                break
            await asyncio.sleep(0.2)
        self._tmdb_done.pop((sid, int(channel)), None)
        if out["found"]:
            log.info("텔레그램 작품 정보 (새로 고침, 채널 %s): %d개 찾음, 못 찾음 %d", channel, out["found"], len(out["missing"]))
        return out

    async def loop(self):
        await asyncio.sleep(30)
        while True:
            try:
                await self.auto_tmdb()
            except Exception as e:  # noqa: BLE001 - 포스터는 덤
                log.info("텔레그램 작품 정보 찾기 실패: %s", e)
            await asyncio.sleep(LOOP_SEC)
