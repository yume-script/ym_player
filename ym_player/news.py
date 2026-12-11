"""신문·RSS 소스 - 언론사 RSS와 직접 넣은 RSS·Atom 피드를 받아 기사 목록으로 보여 준다.

소스 설정
    신문: {"type": "news", "outlets": [언론사 id...], "cats": [분야...], "feeds": [{"id", "url", "title"}]}
        분류(통신사·종합일간지·경제지·방송사·인터넷·시사)마다 라이브러리 하나 - 위쪽 단추로 [전체]·언론사·"언론사 · 분야".
        [최신 뉴스]는 고른 언론사의 기본 피드를 모두 섞어 최신순. 분야(cats)는 분야 피드가 있는 언론사(연합뉴스·SBS 등)만.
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
CATEGORIES = [("all", "전체"), ("headline", "주요"), ("politics", "정치"), ("economy", "경제"), ("industry", "산업"),
              ("society", "사회"), ("world", "국제"), ("sports", "스포츠"), ("entertainment", "연예")]
CAT_NAMES = dict(CATEGORIES)

# 언론사 분류 (라이브러리 하나씩, 이 순서로)
GROUPS = [("wire", "통신사"), ("daily", "종합일간지"), ("econ", "경제지"), ("broadcast", "방송사"), ("online", "인터넷·시사")]
GROUP_NAMES = dict(GROUPS)


def _sbs(section):
    return f"https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId={section}&plink=RSSREADER"


# 언론사가 공개한 RSS 주소. feeds["all"]이 기본 피드 (그 밖의 분야는 있는 곳만)
OUTLETS = {
    # 통신사
    "yna": {"group": "wire", "name": "연합뉴스", "feeds": {
        "all": "https://www.yna.co.kr/rss/news.xml",
        "economy": "https://www.yna.co.kr/rss/economy.xml",
        "industry": "https://www.yna.co.kr/rss/industry.xml",
        "world": "https://www.yna.co.kr/rss/international.xml"}},
    "yna_en": {"group": "wire", "name": "연합뉴스 영문", "feeds": {"all": "https://en.yna.co.kr/RSS/news.xml"}},
    "newsis": {"group": "wire", "name": "뉴시스", "feeds": {"all": "https://www.newsis.com/RSS/sokbo.xml"}},
    # 종합일간지
    "chosun": {"group": "daily", "name": "조선일보", "feeds": {"all": "https://www.chosun.com/arc/outboundfeeds/rss/?outputType=xml"}},
    "donga": {"group": "daily", "name": "동아일보", "feeds": {"all": "https://rss.donga.com/total.xml"}},
    "hani": {"group": "daily", "name": "한겨레", "feeds": {"all": "https://www.hani.co.kr/rss/"}},
    "khan": {"group": "daily", "name": "경향신문", "feeds": {"all": "https://www.khan.co.kr/rss/rssdata/total_news.xml"}},
    "kmib": {"group": "daily", "name": "국민일보", "feeds": {"all": "https://www.kmib.co.kr/rss/data/kmibRssAll.xml"}},
    "seoul": {"group": "daily", "name": "서울신문", "feeds": {"all": "https://www.seoul.co.kr/xml/rss/google_plan.xml"}},
    "segye": {"group": "daily", "name": "세계일보", "feeds": {"all": "http://www.segye.com/Articles/RSSList/segye_recent.xml"}},
    # 경제지
    "hankyung": {"group": "econ", "name": "한국경제", "feeds": {"all": "https://www.hankyung.com/feed/all-news"}},
    "mk": {"group": "econ", "name": "매일경제", "feeds": {
        "all": "https://www.mk.co.kr/rss/40300001/",
        "headline": "https://www.mk.co.kr/rss/30000001/"}},
    "mt": {"group": "econ", "name": "머니투데이", "feeds": {"all": "http://rss.mt.co.kr/mt_news.xml"}},
    "sedaily": {"group": "econ", "name": "서울경제", "feeds": {"all": "https://www.sedaily.com/rss/newsall"}},
    "edaily": {"group": "econ", "name": "이데일리", "feeds": {"all": "http://rss.edaily.co.kr/edaily_news.xml"}},
    "fnnews": {"group": "econ", "name": "파이낸셜뉴스", "feeds": {"all": "https://www.fnnews.com/rss/r20/fn_realnews_all.xml"}},
    "asiae": {"group": "econ", "name": "아시아경제", "feeds": {"all": "https://view.asiae.co.kr/rss/all.htm"}},
    "herald": {"group": "econ", "name": "헤럴드경제", "feeds": {"all": "https://biz.heraldcorp.com/rss/google/newsAll"}},
    "chosunbiz": {"group": "econ", "name": "조선비즈", "feeds": {"all": "https://biz.chosun.com/arc/outboundfeeds/rss/?outputType=xml"}},
    "etoday": {"group": "econ", "name": "이투데이", "feeds": {"all": "https://rss.etoday.co.kr/eto/etoday_news_all.xml"}},
    "ajunews": {"group": "econ", "name": "아주경제", "feeds": {"all": "https://www.ajunews.com/rss/sokbo.xml"}},
    # 방송사
    "sbs": {"group": "broadcast", "name": "SBS", "feeds": {
        "all": "https://news.sbs.co.kr/news/newsflashRssFeed.do?plink=RSSREADER",
        "headline": "https://news.sbs.co.kr/news/headlineRssFeed.do?plink=RSSREADER",
        "politics": _sbs("01"), "economy": _sbs("02"), "society": _sbs("03"), "world": _sbs("07"),
        "sports": _sbs("09"), "entertainment": _sbs("14")}},
    "jtbc": {"group": "broadcast", "name": "JTBC", "feeds": {"all": "https://fs.jtbc.co.kr/RSS/newsflash.xml"}},
    "tvchosun": {"group": "broadcast", "name": "TV조선", "feeds": {"all": "https://news.tvchosun.com/site/data/rss/rss.xml"}},
    "yonhaptv": {"group": "broadcast", "name": "연합뉴스TV", "feeds": {"all": "https://www.yonhapnewstv.co.kr/browse/feed/"}},
    "mbn": {"group": "broadcast", "name": "MBN 정치", "feeds": {"all": "https://www.mbn.co.kr/rss/politics/"}},
    # 인터넷·시사
    "ohmynews": {"group": "online", "name": "오마이뉴스", "feeds": {"all": "http://rss.ohmynews.com/rss/ohmynews.xml"}},
    "nocut": {"group": "online", "name": "노컷뉴스", "feeds": {"all": "https://rss.nocutnews.co.kr/news/news.xml"}},
    "pressian": {"group": "online", "name": "프레시안", "feeds": {"all": "https://www.pressian.com/api/v3/site/rss/news"}},
    "sisain": {"group": "online", "name": "시사IN", "feeds": {"all": "https://www.sisain.co.kr/rss/allArticle.xml"}},
    "sisajournal": {"group": "online", "name": "시사저널", "feeds": {"all": "https://www.sisajournal.com/rss/allArticle.xml"}},
    "mediatoday": {"group": "online", "name": "미디어오늘", "feeds": {"all": "http://www.mediatoday.co.kr/rss/allArticle.xml"}},
}
# 처음 넣을 때 고른 언론사 (나머지는 설정에서 켠다 - 한꺼번에 30곳을 받지 않게)
DEFAULT_OUTLETS = ["yna", "chosun", "donga", "hani", "khan", "hankyung", "mk", "sbs", "jtbc", "ohmynews"]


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
    names = {_norm(gname): (gid, gname) for gid, gname in GROUPS}
    close = difflib.get_close_matches(key, list(names), n=1, cutoff=0.8)
    if close:
        return names[close[0]]
    return "c-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:8], name


def clean_settings(stype, raw):
    """설정 저장 때: 신문은 언론사·분야·직접 넣는 RSS, RSS는 피드 목록"""
    feeds = clean_feeds(raw.get("feeds"))
    if stype == "rss":
        return {"feeds": feeds}
    outlets = raw.get("outlets")
    outlets = list(DEFAULT_OUTLETS) if outlets is None else [o for o in OUTLETS if o in {str(x) for x in outlets if isinstance(x, str)}]
    cats = raw.get("cats")
    cats = [c for c, _ in CATEGORIES] if cats is None else ["all"] + [c for c, _ in CATEGORIES[1:] if c in {str(x) for x in cats if isinstance(x, str)}]
    if not outlets and not feeds:
        raise ValueError("언론사를 하나 이상 고르거나 RSS 주소를 넣어 주세요.")
    return {"outlets": outlets, "cats": cats, "feeds": feeds}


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
