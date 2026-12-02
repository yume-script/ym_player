"""텔레그램 채널 영상 포스터 찾기 (tg_posters.py - 자동 올리기에서 떼어 남긴 것)"""
import asyncio

from ym_player import config_store, telegram_src, tg_posters


def test_fill_and_auto(monkeypatch, tmp_path):
    monkeypatch.setattr(config_store, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_store, "DATA_DIR", str(tmp_path))
    cfg = config_store.load()
    cfg["sources"] = [{"id": "tg", "type": "telegram", "name": "T", "api_id": "1", "api_hash": "h", "channels": []}]
    config_store.save(cfg)
    p = tg_posters.TgPosters(lambda sid: type("Tg", (), {"channels": [-100]})(), lambda: None)
    out = asyncio.run(p.fill_channel_tmdb("tg", -100))
    assert out["error"].startswith("TMDB 키가 없습니다") and out["tried"] == 0
    assert asyncio.run(p.auto_tmdb(force=True)) == 0          # TMDB 키가 없으면 훑지 않음
    cfg = config_store.load()
    cfg["sources"][0]["tmdb_key"] = "K"
    config_store.save(cfg)
    targets = [{"mkey": "m1", "kind": "movie", "titles": ["엘리오"], "year": "2025", "have": False, "manual": False, "fetched": 0}]
    monkeypatch.setattr(telegram_src, "tmdb_targets", lambda sid, ch: targets)
    monkeypatch.setattr(telegram_src, "channel_sig", lambda sid, ch: (1, 1))
    looked = []

    async def fake_lookup(tg_id, tgt, force=False):
        looked.append((tg_id, tgt["mkey"], force))
        return "ok"
    monkeypatch.setattr(p, "_lookup_poster", fake_lookup)
    assert asyncio.run(p.auto_tmdb(force=True)) == 1 and looked == [("tg", "m1", False)]
    assert asyncio.run(p.auto_tmdb()) == 0                    # 10분 안에는 다시 안 훑음
    out = asyncio.run(p.fill_channel_tmdb("tg", -100))
    assert out["found"] == 1 and looked[-1] == ("tg", "m1", True)
