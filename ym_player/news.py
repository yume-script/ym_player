"""신문·RSS 소스 - 언론사 RSS와 직접 넣은 RSS·Atom 피드를 받아 기사 목록으로 보여 준다.

소스 설정
    신문: {"type": "news", "outlets": [언론사 id...], "cats": [분야...], "feeds": [{"id", "url", "title"}]}
        분류(종합·경제·방송·통신·인터넷·IT·과학·해외·영문)마다 라이브러리 하나 - 위쪽 단추로 [전체]·언론사·"언론사 · 분야".
        [최신 뉴스]는 고른 언론사의 기본 피드를 모두 섞어 최신순. 분야(cats)는 분야 피드가 있는 언론사(조선·동아·한겨레 등)만.
        feeds(직접 넣는 RSS, "주소 | 분류 | 이름")는 적은 분류에 들어간다 - 정해진 분류가 아니면 그 이름의 분류를 새로 만든다.
    RSS:  {"type": "rss", "feeds": [{"id", "url", "title"}]}
        피드마다 라이브러리 하나 + [최신 글] (모든 피드를 섞어 최신순).
피드는 서버가 받아 메모리에 FEED_TTL 동안 둔다 (받기 실패하면 예전 것을 그대로). 기사 본문은 피드에 든 요약·본문 글자만
(HTML은 글자로 바꾼다 - 원문은 [원문] 단추로 언론사 페이지를 연다).
"""
import hashlib
import html
import re
import time
from datetime import datetime, timedelta, timezone

from .podcast import NS, _parse_xml, parse_date

FEED_TTL = 10 * 60
MAX_FEEDS = 200
MAX_ITEMS = 300            # 피드 하나에서 기억할 기사 수 (최신 것부터)
SUMMARY_MAX = 6000
LIST_SUMMARY = 220         # 목록에 보일 요약 글자 수

# 분야 피드 (분류 화면 단추에서 "언론사 · 분야"로 따로). 설정에서 고른 분야만 보인다 - "all"은 언론사의 기본 피드
CATEGORIES = [("all", "전체"), ("politics", "정치"), ("economy", "경제"), ("society", "사회"), ("world", "국제"),
              ("culture", "문화"), ("sports", "스포츠"), ("opinion", "오피니언")]
CAT_NAMES = dict(CATEGORIES)

# 언론사 분류 (라이브러리 하나씩, 이 순서로)
GROUPS = [("general", "종합"), ("econ", "경제"), ("broadcast", "방송"), ("online", "통신·인터넷"), ("it", "IT·과학"), ("intl", "해외·영문")]
GROUP_NAMES = dict(GROUPS)
# 예전 분류 이름 (직접 넣는 RSS에 적어 둔 것도 새 분류로)
GROUP_ALIASES = {"통신사": "online", "종합일간지": "general", "경제지": "econ", "방송사": "broadcast", "인터넷시사": "online",
                 "인터넷": "online", "통신": "online", "it": "it", "과학": "it", "해외": "intl", "영문": "intl"}


def _o(group, name, site, all_url, **cats):
    return {"group": group, "name": name, "site": site, "feeds": {"all": all_url, **cats}}


_CHOSUN = "https://www.chosun.com/arc/outboundfeeds/rss/category/{}/?outputType=xml"
_HANI = "https://www.hani.co.kr/rss/{}/"
_KHAN = "https://www.khan.co.kr/rss/rssdata/{}.xml"
_KMIB = "https://www.kmib.co.kr/rss/data/{}.xml"
_SEGYE = "https://www.segye.com/Articles/RSSList/{}.xml"
_DONGA = "https://rss.donga.com/{}.xml"

# 언론사가 공개한 RSS 주소. feeds["all"]이 기본 피드 (그 밖의 분야는 있는 곳만)
OUTLETS = {
    # 종합
    "yna": _o("general", "연합뉴스", "https://www.yna.co.kr/", "https://www.yna.co.kr/rss/news.xml"),
    "chosun": _o("general", "조선일보", "https://www.chosun.com/", "https://www.chosun.com/arc/outboundfeeds/rss/?outputType=xml",
                 politics=_CHOSUN.format("politics"), economy=_CHOSUN.format("economy"), society=_CHOSUN.format("national"),
                 world=_CHOSUN.format("international"), culture=_CHOSUN.format("culture-life"), sports=_CHOSUN.format("sports"),
                 opinion=_CHOSUN.format("opinion")),
    "donga": _o("general", "동아일보", "https://www.donga.com/", _DONGA.format("total"),
                politics=_DONGA.format("politics"), economy=_DONGA.format("economy"), society=_DONGA.format("national"),
                world=_DONGA.format("international"), culture=_DONGA.format("culture"), sports=_DONGA.format("sports"),
                opinion=_DONGA.format("editorials")),
    "hani": _o("general", "한겨레", "https://www.hani.co.kr/", "https://www.hani.co.kr/rss/",
               politics=_HANI.format("politics"), economy=_HANI.format("economy"), society=_HANI.format("society"),
               world=_HANI.format("international"), culture=_HANI.format("culture"), sports=_HANI.format("sports"),
               opinion=_HANI.format("opinion")),
    "khan": _o("general", "경향신문", "https://www.khan.co.kr/", _KHAN.format("total_news"),
               politics=_KHAN.format("politic_news"), economy=_KHAN.format("economy_news"), society=_KHAN.format("society_news"),
               world=_KHAN.format("kh_world"), culture=_KHAN.format("culture_news"), sports=_KHAN.format("kh_sports"),
               opinion=_KHAN.format("opinion_news")),
    "kmib": _o("general", "국민일보", "https://www.kmib.co.kr/", _KMIB.format("kmibRssAll"),
               politics=_KMIB.format("kmibPolRss"), economy=_KMIB.format("kmibEcoRss"), society=_KMIB.format("kmibSocRss"),
               world=_KMIB.format("kmibIntRss"), sports=_KMIB.format("kmibSpoRss")),
    "segye": _o("general", "세계일보", "https://www.segye.com/", _SEGYE.format("segye_recent"),
                politics=_SEGYE.format("segye_politic"), economy=_SEGYE.format("segye_economy"), society=_SEGYE.format("segye_society"),
                world=_SEGYE.format("segye_international"), culture=_SEGYE.format("segye_culture"), sports=_SEGYE.format("segye_sports")),
    # 경제
    "mk": _o("econ", "매일경제", "https://www.mk.co.kr/", "https://www.mk.co.kr/rss/40300001/"),
    "sedaily": _o("econ", "서울경제", "https://www.sedaily.com/", "https://www.sedaily.com/rss/newsall"),
    "mt": _o("econ", "머니투데이", "https://www.mt.co.kr/", "http://rss.mt.co.kr/mt_news.xml"),
    "edaily": _o("econ", "이데일리", "https://www.edaily.co.kr/", "http://rss.edaily.co.kr/edaily_news.xml"),
    "fnnews": _o("econ", "파이낸셜뉴스", "https://www.fnnews.com/", "https://www.fnnews.com/rss/r20/fn_realnews_all.xml"),
    "asiae": _o("econ", "아시아경제", "https://www.asiae.co.kr/", "https://view.asiae.co.kr/rss/all.htm"),
    "herald": _o("econ", "헤럴드경제", "https://biz.heraldcorp.com/", "https://biz.heraldcorp.com/rss/google/newsAll"),
    "chosunbiz": _o("econ", "조선비즈", "https://biz.chosun.com/", "https://biz.chosun.com/arc/outboundfeeds/rss/?outputType=xml"),
    # 방송
    "sbs": _o("broadcast", "SBS 뉴스 (속보)", "https://news.sbs.co.kr/", "https://news.sbs.co.kr/news/newsflashRssFeed.do?plink=RSSREADER"),
    "jtbc": _o("broadcast", "JTBC 뉴스 (속보)", "https://news.jtbc.co.kr/", "https://fs.jtbc.co.kr/RSS/newsflash.xml"),
    "tvchosun": _o("broadcast", "TV조선", "https://news.tvchosun.com/", "https://news.tvchosun.com/site/data/rss/rss.xml"),
    "yonhaptv": _o("broadcast", "연합뉴스TV", "https://www.yonhapnewstv.co.kr/", "https://www.yonhapnewstv.co.kr/browse/feed/"),
    # 통신·인터넷
    "newsis": _o("online", "뉴시스 (속보)", "https://www.newsis.com/", "https://www.newsis.com/RSS/sokbo.xml"),
    "nocut": _o("online", "노컷뉴스", "https://www.nocutnews.co.kr/", "https://rss.nocutnews.co.kr/news/news.xml"),
    "ohmynews": _o("online", "오마이뉴스", "https://www.ohmynews.com/", "http://rss.ohmynews.com/rss/ohmynews.xml"),
    "pressian": _o("online", "프레시안", "https://www.pressian.com/", "https://www.pressian.com/api/v3/site/rss/news"),
    "sisain": _o("online", "시사IN", "https://www.sisain.co.kr/", "https://www.sisain.co.kr/rss/allArticle.xml"),
    "sisajournal": _o("online", "시사저널", "https://www.sisajournal.com/", "https://www.sisajournal.com/rss/allArticle.xml"),
    "mediatoday": _o("online", "미디어오늘", "https://www.mediatoday.co.kr/", "http://www.mediatoday.co.kr/rss/allArticle.xml"),
    # IT·과학
    "etnews": _o("it", "전자신문 (주요 기사)", "https://www.etnews.com/", "https://rss.etnews.com/Section901.xml"),
    "zdnet": _o("it", "지디넷코리아", "https://zdnet.co.kr/", "https://feeds.feedburner.com/zdkorea"),
    "bloter": _o("it", "블로터", "https://www.bloter.net/", "https://cdn.bloter.net/rss/gns_allArticle.xml"),
    "inews24": _o("it", "아이뉴스24", "https://www.inews24.com/", "https://www.inews24.com/rss/news_all.xml"),
    "itdonga": _o("it", "IT동아", "https://it.donga.com/", "https://it.donga.com/feeds/rss/"),
    "byline": _o("it", "바이라인네트워크", "https://byline.network/", "https://byline.network/feed/"),
    "boannews": _o("it", "보안뉴스", "https://www.boannews.com/", "https://www.boannews.com/media/news_rss.xml"),
    "techm": _o("it", "테크M", "https://www.techm.kr/", "https://www.techm.kr/rss/allArticle.xml"),
    # 해외·영문
    "bbc_ko": _o("intl", "BBC 코리아", "https://www.bbc.com/korean", "https://feeds.bbci.co.uk/korean/rss.xml"),
    "bbc_world": _o("intl", "BBC News World", "https://www.bbc.com/news/world", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    "nyt_world": _o("intl", "New York Times World", "https://www.nytimes.com/section/world", "https://rss.nytimes.com/services/xml/rss/nyt/World.xml"),
    "guardian": _o("intl", "The Guardian World", "https://www.theguardian.com/world", "https://www.theguardian.com/world/rss"),
    "aljazeera": _o("intl", "Al Jazeera", "https://www.aljazeera.com/", "https://www.aljazeera.com/xml/rss/all.xml"),
    "npr": _o("intl", "NPR News", "https://www.npr.org/", "https://feeds.npr.org/1001/rss.xml"),
    "koreaherald": _o("intl", "The Korea Herald", "https://www.koreaherald.com/", "https://www.koreaherald.com/rss/newsAll"),
    "koreatimes": _o("intl", "The Korea Times", "https://www.koreatimes.co.kr/", "https://feed.koreatimes.co.kr/k/allnews.xml"),
    "yna_en": _o("intl", "Yonhap News (English)", "https://en.yna.co.kr/", "https://en.yna.co.kr/RSS/news.xml"),
}
# 처음 넣을 때 고른 언론사 (나머지는 설정에서 켠다 - 한꺼번에 40곳을 받지 않게)
DEFAULT_OUTLETS = ["yna", "chosun", "donga", "hani", "khan", "kmib", "segye", "mk", "sbs"]


def feed_id(url):
    return hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:10]


def _split_line(line):
    """"주소 | 분류 | 이름" (분류·이름은 선택). 칸이 둘이면 "주소 | 이름" (분류 없음 -> 기타)"""
    parts = [x.strip() for x in line.split("|")]
    if len(parts) >= 3:
        return {"url": parts[0], "group": parts[1], "title": " | ".join(parts[2:])}
    return {"url": parts[0], "title": parts[1] if len(parts) > 1 else ""}


def clean_feeds(value):
    """직접 넣는 RSS 목록. [{"url", "group", "title"}] 또는 "주소 | 분류 | 이름" 줄들. http(s)만, 같은 주소는 하나만"""
    if isinstance(value, str):
        value = [_split_line(line) for line in value.splitlines() if line.strip()]
    out, seen = [], set()
    for f in value if isinstance(value, list) else []:
        if isinstance(f, str):
            f = {"url": f}
        if not isinstance(f, dict):
            continue
        url = str(f.get("url") or "").strip()
        if not re.match(r"^https?://\S+$", url) or len(url) > 1000:
            continue
        fid = feed_id(url)
        if fid in seen:
            continue
        seen.add(fid)
        item = {"id": fid, "url": url, "title": " ".join(str(f.get("title") or "").split())[:100]}
        group = " ".join(str(f.get("group") or "").split())[:40]
        if group:
            item["group"] = group
        out.append(item)
    return out[:MAX_FEEDS]


def _norm(name):
    return re.sub(r"[\s·・.,/_-]+", "", str(name or "")).lower()


def resolve_group(name):
    """직접 넣은 RSS의 분류 이름 -> (분류 id, 이름). 정해진 분류와 같으면(띄어쓰기·가운뎃점·오타 한 글자 정도는 봐줌) 그 분류,
    아니면 그 이름으로 새 분류 ("c-..." id). 비어 있으면 "기타" """
    import difflib
    name = " ".join(str(name or "").split()) or "기타"
    key = _norm(name)
    for gid, gname in GROUPS:
        if key in (_norm(gname), gid):
            return gid, gname
    if key in GROUP_ALIASES:
        return GROUP_ALIASES[key], GROUP_NAMES[GROUP_ALIASES[key]]
    names = {_norm(gname): (gid, gname) for gid, gname in GROUPS}
    names.update({k: (v, GROUP_NAMES[v]) for k, v in GROUP_ALIASES.items() if len(k) >= 3})
    close = difflib.get_close_matches(key, list(names), n=1, cutoff=0.8)
    if close:
        return names[close[0]]
    return "c-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:8], name


def clean_settings(stype, raw):
    """설정 저장 때: 신문은 언론사·분야·직접 넣는 RSS, RSS는 피드 목록"""
    feeds = clean_feeds(raw.get("feeds"))
    logos = clean_logos(raw.get("logos"))
    if stype == "rss":
        return {"feeds": feeds, "logos": logos}
    outlets = raw.get("outlets")
    outlets = list(DEFAULT_OUTLETS) if outlets is None else [o for o in OUTLETS if o in {str(x) for x in outlets if isinstance(x, str)}]
    cats = raw.get("cats")
    cats = [c for c, _ in CATEGORIES] if cats is None else ["all"] + [c for c, _ in CATEGORIES[1:] if c in {str(x) for x in cats if isinstance(x, str)}]
    if not outlets and not feeds:
        raise ValueError("언론사를 하나 이상 고르거나 RSS 주소를 넣어 주세요.")
    return {"outlets": outlets, "cats": cats, "feeds": feeds, "logos": logos}


# ---------------------------------------------------------------------------
# 로고: 그림 없는 기사의 카드에 언론사(사이트) 로고
# ---------------------------------------------------------------------------
MAX_LOGOS = 200
LOGO_KEY = re.compile(r"^(?:[a-z0-9_]{1,40}|f-[0-9a-f]{10})$")


def clean_logos(value):
    """설정의 로고: [{"name": 언론사·RSS 이름(또는 id), "url": 그림 주소}] 또는 "이름 | 주소" 줄들. http(s)만"""
    if isinstance(value, str):
        value = [dict(zip(("name", "url"), [x.strip() for x in line.rsplit("|", 1)])) for line in value.splitlines() if "|" in line]
    out, seen = [], set()
    for x in value if isinstance(value, list) else []:
        if not isinstance(x, dict):
            continue
        name = " ".join(str(x.get("name") or "").split())[:100]
        url = str(x.get("url") or "").strip()
        if not name or not re.match(r"^https?://\S+$", url) or len(url) > 1000 or _norm(name) in seen:
            continue
        seen.add(_norm(name))
        out.append({"name": name, "url": url})
    return out[:MAX_LOGOS]


def _host_root(url):
    m = re.match(r"^(https?://[^/?#]+)", url or "")
    return m.group(1) + "/" if m else ""


def logo_sources(src, links=None):
    """로고를 둘 수 있는 곳 {key: {"name", "site", "urls": [피드 주소...]}} - 신문은 고른 언론사 + 직접 넣은 RSS, RSS는 피드.
    links: {피드 주소: 피드의 사이트 주소} (받아 둔 피드의 <link> - 직접 넣은 RSS의 홈페이지)"""
    links = links or {}
    out = {}
    if src.get("type") != "rss":
        for oid in src.get("outlets") or []:
            o = OUTLETS.get(oid)
            if o:
                out[oid] = {"name": o["name"], "site": o.get("site") or _host_root(o["feeds"]["all"]), "urls": list(o["feeds"].values())}
    for f in src.get("feeds") or []:
        name = f.get("title") or re.sub(r"^https?://(www\.)?", "", f["url"]).split("/")[0]
        out[f"f-{f['id']}"] = {"name": name, "site": links.get(f["url"]) or _host_root(f["url"]), "urls": [f["url"]]}
    return out


def url_keys(src):
    """{피드 주소: 로고 key}"""
    return {u: k for k, v in logo_sources(src).items() for u in v["urls"]}


def custom_logo(src, key):
    """설정에서 넣은 그림 주소 ("" 없음) - 이름은 언론사 id·언론사 이름·RSS 이름·"f-피드 id"로 맞춘다"""
    logos = src.get("logos") or []
    if not logos:
        return ""
    info = logo_sources(src).get(key)
    names = {_norm(key)} | ({_norm(info["name"])} if info else set())
    for x in logos:
        if _norm(x["name"]) in names:
            return x["url"]
    return ""


def sniff_image(data):
    """그림 bytes -> MIME (모르는 형식이면 \"\")"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] in (b"\x00\x00\x01\x00", b"\x00\x00\x02\x00"):
        return "image/x-icon"
    head = data[:600].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
        return "image/svg+xml"
    return ""


_LINK_RE = re.compile(r"<link\b[^>]*>", re.I)
_META_RE = re.compile(r"<meta\b[^>]*>", re.I)


def _attr(tag, name):
    m = re.search(r"\b" + name + r"""\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", tag, re.I)
    return html.unescape(next(g for g in m.groups() if g is not None)).strip() if m else ""


def icon_candidates(page, base):
    """홈페이지 HTML -> 로고로 쓸 그림 주소들 (좋은 것부터): apple-touch-icon · 큰 icon · /favicon.ico · og:image"""
    from urllib.parse import urljoin
    found = []
    for tag in _LINK_RE.findall(page):
        rel = _attr(tag, "rel").lower().split()
        href = _attr(tag, "href")
        if not href or "mask-icon" in rel or not ({"icon", "apple-touch-icon", "apple-touch-icon-precomposed"} & set(rel)):
            continue
        sizes = [int(x) for x in re.findall(r"(\d+)x\d+", _attr(tag, "sizes"))]
        size = max(sizes) if sizes else (180 if any(r.startswith("apple-touch-icon") for r in rel) else 16)
        if href.lower().endswith(".svg") or _attr(tag, "type").lower() == "image/svg+xml":
            size = max(size, 150)
        found.append((min(size, 512), urljoin(base, href)))
    found.sort(key=lambda x: -x[0])
    out = [u for _, u in found] + [urljoin(base, "/favicon.ico")]
    for tag in _META_RE.findall(page):
        if (_attr(tag, "property").lower() in ("og:image", "og:logo") or _attr(tag, "itemprop").lower() == "logo") and _attr(tag, "content"):
            out.append(urljoin(base, _attr(tag, "content")))
    seen, res = set(), []
    for u in out:
        if re.match(r"^https?://", u) and u not in seen:
            seen.add(u)
            res.append(u)
    return res[:6]


def logo_svg(name, key, image=""):
    """카드의 그림 자리 (3:2): 이름마다 다른 어두운 바탕 + 가운데 흰 타일에 로고(image: data 주소) + 아래 이름. 로고가 없으면 이름만 크게"""
    hue = int(hashlib.sha1(key.encode("utf-8")).hexdigest()[:4], 16) % 360
    name = html.escape(name or "뉴스", quote=True)
    size = 34 if len(name) <= 8 else 28 if len(name) <= 14 else 22
    if image:
        body = (f'<rect x="250" y="100" width="100" height="100" rx="22" fill="#fff"/>'
                f'<image href="{html.escape(image, quote=True)}" x="262" y="112" width="76" height="76" preserveAspectRatio="xMidYMid meet"/>'
                f'<text x="300" y="268" font-size="{size}" text-anchor="middle" fill="#fff" fill-opacity="0.92" font-weight="600" '
                f'font-family="Pretendard, \'Noto Sans KR\', \'Apple SD Gothic Neo\', \'Malgun Gothic\', sans-serif">{name}</text>')
    else:
        body = (f'<text x="300" y="{200 + size // 3}" font-size="{size + 12}" text-anchor="middle" fill="#fff" fill-opacity="0.92" font-weight="700" '
                f'font-family="Pretendard, \'Noto Sans KR\', \'Apple SD Gothic Neo\', \'Malgun Gothic\', sans-serif">{name}</text>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 400" width="600" height="400">'
            f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="hsl({hue},32%,30%)"/>'
            f'<stop offset="1" stop-color="hsl({(hue + 40) % 360},28%,18%)"/></linearGradient></defs>'
            f'<rect width="600" height="400" fill="url(#g)"/>{body}</svg>')


def group_libs(src):
    """신문 소스의 분류 라이브러리: [{"id": "g-분류"|"c-새 분류", "title", "cats": [[단추 값, 이름]...], "feeds": {단추 값: (이름, 주소)}, "mix"}]
    단추: "@all"(그 분류를 섞어), 언론사 id, "언론사 id:분야"(설정에서 고른 분야 피드만), "f-피드 id"(직접 넣은 RSS).
    직접 넣은 RSS는 적은 분류에 들어가고, 정해진 분류가 아니면 그 이름의 분류를 뒤에 새로 만든다."""
    chosen = [o for o in src.get("outlets") or [] if o in OUTLETS]
    cats = set(src.get("cats") or [c for c, _ in CATEGORIES])
    groups = {gid: {"title": gname, "buttons": [], "feeds": {}, "mix": []} for gid, gname in GROUPS}
    order = [gid for gid, _ in GROUPS]
    for oid in chosen:
        o, g = OUTLETS[oid], groups[OUTLETS[oid]["group"]]
        g["buttons"].append([oid, o["name"]])
        g["feeds"][oid] = (o["name"], o["feeds"]["all"])
        g["mix"].append(oid)
        for c, cname in CATEGORIES[1:]:
            if c in o["feeds"] and c in cats:
                g["buttons"].append([f"{oid}:{c}", f"{o['name']} · {cname}"])
                g["feeds"][f"{oid}:{c}"] = (o["name"], o["feeds"][c])
    for f in src.get("feeds") or []:
        gid, gname = resolve_group(f.get("group"))
        if gid not in groups:
            groups[gid] = {"title": gname, "buttons": [], "feeds": {}, "mix": []}
            order.append(gid)
        g, key, name = groups[gid], f"f-{f['id']}", f.get("title") or re.sub(r"^https?://(www\.)?", "", f["url"]).split("/")[0]
        g["buttons"].append([key, name])
        g["feeds"][key] = (name, f["url"])
        g["mix"].append(key)
    out = []
    for gid in order:
        g = groups[gid]
        if not g["mix"]:
            continue
        buttons = [["@all", "전체"]] + g["buttons"]
        out.append({"id": gid if gid.startswith("c-") else f"g-{gid}", "title": g["title"],
                    "cats": buttons if len(buttons) > 2 else [], "feeds": g["feeds"], "mix": g["mix"]})
    return out


# ---------------------------------------------------------------------------
# 피드 읽기 (RSS 2.0 · RSS 1.0(RDF) · Atom)
# ---------------------------------------------------------------------------
_IMG_RE = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']""", re.I)


def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _child(el, name):
    """네임스페이스와 상관없이 이름이 name인 첫 자식"""
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _ctext(el, name):
    c = _child(el, name)
    return "".join(c.itertext()).strip() if c is not None else ""


def to_text(value, limit=SUMMARY_MAX):
    """HTML -> 문단 글자 (문단 사이 빈 줄)"""
    value = str(value or "")
    for _ in range(2):   # 태그를 &lt;img ..&gt; 처럼 한 번 더 감싸 보내는 피드 (국민일보 등) -> 먼저 풀고 태그로 지운다
        if re.search(r"&(amp;)?lt;\s*/?[a-zA-Z]", value):
            value = html.unescape(value)
    value = re.sub(r"(?is)<(script|style|figcaption)\b.*?</\1>", " ", value)
    value = re.sub(r"(?i)<br\s*/?>", "\n", value)
    value = re.sub(r"(?i)</p>|</div>|</li>|</h\d>|</blockquote>", "\n\n", value)
    value = re.sub(r"(?s)<[^>]+>", "", value)
    value = html.unescape(html.unescape(value)).replace("\xa0", " ")
    value = re.sub(r"[ \t\r\f\v]+", " ", value)
    lines = [line.strip() for line in value.split("\n")]
    value = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return value[:limit]


def parse_iso(value):
    """Atom 날짜 (2026-12-11T08:08:00+09:00) -> 유닉스 시각 (모르면 0)"""
    value = str(value or "").strip()
    if not value:
        return 0
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return 0
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone(timedelta(hours=9)))   # 시간대 없으면 한국 시각
    return int(d.timestamp())


def _date(value):
    return parse_date(value) or parse_iso(value)


def _abs_http(url):
    url = html.unescape(str(url or "").strip())
    if url.startswith("//"):
        url = "https:" + url
    return url[:1000] if re.match(r"^https?://\S+$", url) else ""


def _item_image(el, body):
    for c in el.iter():
        name = _local(c.tag)
        if name in ("content", "thumbnail") and c.tag.startswith("{" + NS["media"]):
            if name == "thumbnail" or (c.get("medium") or "image") == "image" or re.match(r"image/", c.get("type") or ""):
                url = _abs_http(c.get("url"))
                if url:
                    return url
        if name == "enclosure" and re.match(r"image/", c.get("type") or "") and _abs_http(c.get("url")):
            return _abs_http(c.get("url"))
        if name == "link" and c.get("rel") == "enclosure" and re.match(r"image/", c.get("type") or ""):
            url = _abs_http(c.get("href"))
            if url:
                return url
    m = _IMG_RE.search(html.unescape(body or ""))
    return _abs_http(m.group(1)) if m else ""


FUTURE_SLACK = 10 * 60     # 받은 시각보다 이만큼 넘게 미래인 날짜는 잘못된 것으로 본다


def parse_feed(data, now=None, known=None):
    """피드 bytes -> {"title", "link", "items": [{"id", "title", "link", "date", "author", "image", "summary", "guessed"}]} (최신 것부터)
    날짜가 없거나 읽을 수 없거나 받은 시각(now)보다 미래면 받은 시각으로 (guessed). known: 예전에 받은 피드의 {기사 id: 날짜} -
    이미 본 기사는 그때 정한 시각을 그대로 (다시 받을 때마다 맨 위로 올라오지 않게)"""
    now = int(now or time.time())
    known = known or {}
    root = _parse_xml(data)
    kind = _local(root.tag)
    if kind == "feed":                       # Atom
        ch, entries = root, [e for e in root if _local(e.tag) == "entry"]
    else:
        ch = _child(root, "channel")
        if ch is None:
            if kind == "html" or b"<html" in data[:2000].lower():
                raise ValueError("RSS 대신 웹 페이지(HTML)가 왔습니다. RSS·Atom 주소를 넣어 주세요.")
            raise ValueError("RSS 형식이 아닙니다 (<channel> 없음)")
        entries = [e for e in (ch if kind == "rss" else root) if _local(e.tag) == "item"]   # (RSS 1.0은 item이 channel 밖에)

    def link_of(el):
        if kind == "feed":
            alt = [c for c in el if _local(c.tag) == "link" and (c.get("rel") or "alternate") == "alternate"]
            return _abs_http(alt[0].get("href")) if alt else ""
        return _abs_http(_ctext(el, "link"))

    feed = {"title": to_text(_ctext(ch, "title"), 200), "link": link_of(ch), "items": []}
    seen = set()
    for it in entries:
        title = to_text(_ctext(it, "title"), 300)
        link = link_of(it)
        guid = _ctext(it, "guid") or _ctext(it, "id") or link or title
        if not guid or not (title or link):
            continue
        iid = hashlib.sha1(guid.encode("utf-8")).hexdigest()[:12]
        if iid in seen:
            continue
        seen.add(iid)
        encoded = it.find("content:encoded", NS)
        body = (encoded.text if encoded is not None else "") or _ctext(it, "content") or _ctext(it, "description") or _ctext(it, "summary")
        date = _date(_ctext(it, "pubDate") or _ctext(it, "published") or _ctext(it, "updated") or _ctext(it, "date"))
        guessed = not date or date > now + FUTURE_SLACK
        if guessed:
            date = known.get(iid) or now
        author = _ctext(it, "creator") or _ctext(it, "author")
        if kind == "feed":
            a = _child(it, "author")
            author = _ctext(a, "name") if a is not None else author
        feed["items"].append({
            "id": iid, "title": title or "제목 없음", "link": link, "date": date,
            "author": to_text(author, 100), "image": _item_image(it, body), "summary": to_text(body), "guessed": guessed,
        })
    feed["items"].sort(key=lambda x: x["date"], reverse=True)
    feed["items"] = feed["items"][:MAX_ITEMS]
    return feed


def public_item(it, origin="", full=False):
    out = {"id": it["id"], "title": it["title"], "link": it["link"], "date": it["date"], "author": it["author"],
           "image": it["image"], "origin": origin}
    s = it.get("summary") or ""
    out["summary"] = s if full else (s if len(s) <= LIST_SUMMARY else s[:LIST_SUMMARY].rstrip() + "..")
    return out
