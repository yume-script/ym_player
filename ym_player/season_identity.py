"""애니 제목의 시즌·파트 표시 읽기 - AniList는 시즌마다 다른 작품으로 올라가 있어서, 제목에 적힌 시즌·파트로 맞는 것을 고른다.

- parse("진격의 거인 3기") -> (3, None), parse("Shingeki no Kyojin Season 3 Part 2") -> (3, 2),
  parse("약사의 혼잣말 2nd Season") -> (2, None), parse("作品 第2期 第2クール") -> (2, 2). 적혀 있지 않으면 None (짐작하지 않음)
- strip("진격의 거인 3기") -> "진격의 거인" - 검색어에서 시즌·파트 표시만 뗀다 (부제는 그대로)
(북오아시스 AniViewer 플러그인의 season_identity를 참고해 새로 작성)
"""
import re
import unicodedata

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9,
        "tenth": 10, "final": None}
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}
_N = r"(\d{1,2})"
_W = "|".join(_WORDS)
_O = "|".join(k for k in _ORD if _ORD[k])
_R = "|".join(sorted(_ROMAN, key=len, reverse=True))
_A = r"(?<![A-Za-z0-9])"     # 앞이 글자·숫자가 아님
_Z = r"(?![A-Za-z0-9])"      # 뒤가 글자·숫자가 아님

_SEASON = [
    re.compile(_A + r"season[\s._-]*" + _N + _Z, re.I),                  # Season 2
    re.compile(_A + _N + r"(?:st|nd|rd|th)[\s._-]*season" + _Z, re.I),   # 2nd Season
    re.compile(_A + r"season[\s._-]+(" + _W + r")" + _Z, re.I),           # Season Two
    re.compile(_A + r"(" + _O + r")[\s._-]+season" + _Z, re.I),           # Second Season
    re.compile(_A + r"S" + _N + r"(?![A-Za-z0-9])", re.I),                 # S2 (S02E01은 회차 표시라 뒤가 E면 안 맞음)
    re.compile(r"(?<!\d)" + _N + r"\s*기(?![가-힣])"),                     # 2기
    re.compile(r"시즌\s*" + _N + r"(?!\d)"),                               # 시즌 2
    re.compile(r"第\s*" + _N + r"\s*(?:期|シーズン)"),                      # 第2期
    re.compile(r"(?<!\d)" + _N + r"\s*期"),                                # 2期
]
_PART = [
    re.compile(_A + r"(?:part|cour)[\s._-]*" + _N + _Z, re.I),             # Part 2, Cour 2
    re.compile(_A + _N + r"(?:st|nd|rd|th)[\s._-]*(?:part|cour)" + _Z, re.I),
    re.compile(_A + r"(?:part|cour)[\s._-]+(" + _W + r")" + _Z, re.I),
    re.compile(_A + r"(" + _O + r")[\s._-]+(?:part|cour)" + _Z, re.I),
    re.compile(_A + r"(?:part|cour)[\s._-]*(" + _R + r")" + _Z, re.I),     # Part II
    re.compile(r"파트\s*" + _N + r"(?!\d)"),                               # 파트 2
    re.compile(r"(?<!\d)" + _N + r"\s*쿨(?![가-힣])"),                     # 2쿨
    re.compile(r"第\s*" + _N + r"\s*クール"),                               # 第2クール
]
_LATER = re.compile(r"후반부?|후편|後半|後編")     # (파트 2)
_EARLIER = re.compile(r"전반부?|전편|前半|前編")   # (파트 1)
# 뗄 것: 위 표시 + 연도 괄호
_STRIP = [*_SEASON, *_PART, re.compile(r"\((?:19|20)\d{2}\)")]


def _clean(text):
    return unicodedata.normalize("NFKC", str(text or ""))


def _number(token):
    t = str(token).strip().lower()
    if t.isdigit():
        return int(t)
    return _WORDS.get(t) or _ORD.get(t) or _ROMAN.get(t)


def _first(patterns, text):
    for rx in patterns:
        m = rx.search(text)
        if m:
            n = _number(m.group(1))
            if n:
                return n
    return None


def parse(*texts):
    """(시즌, 파트) - 적힌 것만, 없으면 None. 여러 이름이 오면 처음 찾은 것"""
    season = part = None
    for text in texts:
        t = _clean(text)
        if not t:
            continue
        season = season or _first(_SEASON, t)
        if part is None:
            part = _first(_PART, t)
            if part is None and _LATER.search(t):
                part = 2
            elif part is None and _EARLIER.search(t):
                part = 1
        if season and part:
            break
    return season, part


def strip(text):
    """검색어에서 시즌·파트·연도 표시 떼기 ('진격의 거인 3기' -> '진격의 거인'). 부제('파리 편' 등)는 그대로"""
    t = _clean(text)
    for rx in _STRIP:
        t = rx.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip(" -_:·,.()[]")
