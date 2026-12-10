"""애니 작품 정보 (AniList) - 제목의 시즌·파트로 맞는 작품 고르기, 한글 이름은 위키백과 영어 이름으로도 찾기."""
import asyncio

import pytest

from ym_player import anilist, season_identity, wiki

pytest.importorskip("aiohttp")


@pytest.mark.parametrize("text, want", [
    ("진격의 거인 3기", (3, None)),
    ("Shingeki no Kyojin Season 3 Part 2", (3, 2)),
    ("Kusuriya no Hitorigoto 2nd Season", (2, None)),
    ("Mushoku Tensei Season Two", (2, None)),
    ("Re:Zero Second Season Part II", (2, 2)),
    ("作品 第2期 第2クール", (2, 2)),
    ("약사의 혼잣말 시즌 2 파트 2", (2, 2)),
    ("예제 3기 2쿨", (3, 2)),
    ("작품 후반부", (None, 2)),
    ("Show S2", (2, None)),
    ("Show S02E01", (None, None)),          # 회차 표시는 시즌 표시가 아님 (이 줄은 회차 쪽이 다룬다)
    ("나 혼자만 레벨업", (None, None)),
    ("기동전사 건담", (None, None)),
    ("Steins;Gate 0", (None, None)),
])
def test_parse(text, want):
    assert season_identity.parse(text) == want


def test_parse_several_and_strip():
    assert season_identity.parse("진격의 거인", "Attack on Titan Season 3 Part 2") == (3, 2)
    assert season_identity.strip("진격의 거인 3기") == "진격의 거인"
    assert season_identity.strip("Shingeki no Kyojin Season 3 Part 2") == "Shingeki no Kyojin"
    assert season_identity.strip("Kusuriya no Hitorigoto 2nd Season (2025)") == "Kusuriya no Hitorigoto"
    assert season_identity.strip("Nodame Cantabile: Paris-hen Season 2") == "Nodame Cantabile: Paris-hen"   # 부제는 그대로


def media(mid, romaji, english="", synonyms=(), year=2020):
    return {"id": mid, "title": {"romaji": romaji, "english": english, "native": ""}, "synonyms": list(synonyms),
            "seasonYear": year, "format": "TV", "genres": ["Action"], "averageScore": 85, "coverImage": {"large": f"p{mid}"}}


AOT = [media(1, "Shingeki no Kyojin", "Attack on Titan", year=2013),
       media(2, "Shingeki no Kyojin Season 2", "Attack on Titan Season 2", year=2017),
       media(3, "Shingeki no Kyojin Season 3", "Attack on Titan Season 3", year=2018),
       media(4, "Shingeki no Kyojin Season 3 Part 2", "Attack on Titan Season 3 Part 2", year=2019)]


def test_pick_by_season_and_part():
    assert anilist.pick(AOT, "Attack on Titan")["id"] == 1                  # 표시가 없으면 첫 시즌
    assert anilist.pick(AOT, "Attack on Titan", season=2)["id"] == 2
    assert anilist.pick(AOT, "Attack on Titan", season=3)["id"] == 3
    assert anilist.pick(AOT, "Attack on Titan", season=3, part=2)["id"] == 4
    assert anilist.pick(list(reversed(AOT)), "Attack on Titan")["id"] == 1   # 순서와 상관없이
    assert anilist.pick(AOT, "Totally Different Show", season=2) is None      # 이름이 다르면 시즌이 맞아도 안 받음


def _fake(monkeypatch, results, wiki_titles=None):
    asked, wiki_asked = [], []

    async def search(http, query):
        asked.append(query)
        return results.get(query, [])

    async def en_titles(http, query, limit=3):
        wiki_asked.append(query)
        return (wiki_titles or {}).get(query, [])
    monkeypatch.setattr(anilist, "search", search)
    monkeypatch.setattr(wiki, "en_titles", en_titles)
    return asked, wiki_asked


def test_find_korean_title_with_season(monkeypatch):
    """'진격의 거인 3기': 한글로는 AniList가 못 찾음 -> 위키백과 영어 이름으로, 시즌 3을 고르고 제목은 한국어 문서 이름 + 시즌"""
    asked, wiki_asked = _fake(monkeypatch, {"Attack on Titan": AOT}, {"진격의 거인": [("Attack on Titan", "진격의 거인")]})
    meta = asyncio.run(anilist.find(None, ["진격의 거인 3기"], kind="tv"))
    assert meta["anilist_id"] == 3 and meta["title"] == "진격의 거인 시즌 3" and meta["source"] == "anilist"
    assert asked[:2] == ["진격의 거인", "Attack on Titan"] and wiki_asked == ["진격의 거인"]
    assert len(asked) <= anilist.MAX_SEARCHES


def test_find_romaji_season_part(monkeypatch):
    asked, wiki_asked = _fake(monkeypatch, {"Shingeki no Kyojin": AOT})
    # (telegram_src.meta_target_for가 주는 모양: 다듬은 이름, 원래 이름)
    meta = asyncio.run(anilist.find(None, ["Shingeki no Kyojin Part 2", "Shingeki no Kyojin Season 3 Part 2 - 01"]))
    assert meta["anilist_id"] == 4 and meta["title"] == "Attack on Titan Season 3 Part 2"
    assert asked[0] == "Shingeki no Kyojin" and wiki_asked == []          # 한글이 없으면 위키백과는 안 물음


def test_find_keeps_korean_synonym(monkeypatch):
    kusuri = [media(10, "Kusuriya no Hitorigoto", "The Apothecary Diaries", ["약사의 혼잣말"], 2023),
              media(11, "Kusuriya no Hitorigoto 2nd Season", "The Apothecary Diaries Season 2", ["약사의 혼잣말 2기"], 2025)]
    _fake(monkeypatch, {"약사의 혼잣말": kusuri})
    meta = asyncio.run(anilist.find(None, ["약사의 혼잣말 2기"]))
    assert meta["anilist_id"] == 11 and meta["title"] == "약사의 혼잣말 2기"
    meta = asyncio.run(anilist.find(None, ["약사의 혼잣말"]))
    assert meta["anilist_id"] == 10


def test_find_wiki_failure_falls_back(monkeypatch):
    asked = []

    async def search(http, query):
        asked.append(query)
        return []

    async def broken(http, query, limit=3):
        raise RuntimeError("위키백과 HTTP 503")
    monkeypatch.setattr(anilist, "search", search)
    monkeypatch.setattr(wiki, "en_titles", broken)
    assert asyncio.run(anilist.find(None, ["진격의 거인 3기"])) is None
    assert asked == ["진격의 거인", "진격의 거인 3기"]


def test_wiki_en_titles(monkeypatch):
    """한국어 위키백과: 문서 이름이 찾는 이름을 품는 것만, 똑같은 문서 먼저, 영어 이름의 '(TV series)' 꼬리는 뗌"""
    from aiohttp import ClientSession, web
    from aiohttp.test_utils import TestServer

    seen = {}

    async def api(request):
        seen.update(request.query)
        return web.json_response({"query": {"pages": {
            "1": {"title": "진격의 거인 (애니메이션)", "index": 2, "langlinks": [{"lang": "en", "*": "Attack on Titan (TV series)"}]},
            "2": {"title": "진격의 거인", "index": 1, "langlinks": [{"lang": "en", "*": "Attack on Titan"}]},
            "3": {"title": "진격의 거인 등장인물 목록", "index": 3, "langlinks": [{"lang": "en", "*": "List of Attack on Titan characters"}]},
            "4": {"title": "거인", "index": 4, "langlinks": [{"lang": "en", "*": "Giant"}]},
        }}})

    async def main():
        app = web.Application()
        app.router.add_get("/w/api.php", api)
        srv = TestServer(app)
        await srv.start_server()
        monkeypatch.setattr(wiki, "API", str(srv.make_url("")).rstrip("/"))
        try:
            async with ClientSession() as http:
                return await real(http, "진격의 거인")
        finally:
            await srv.close()
    monkeypatch.undo()   # (conftest가 막아 둔 en_titles를 진짜로)
    real = wiki.en_titles
    out = asyncio.run(main())
    assert out == [("Attack on Titan", "진격의 거인")]
    assert seen["generator"] == "search" and seen["lllang"] == "en" and seen["gsrsearch"] == "진격의 거인"
