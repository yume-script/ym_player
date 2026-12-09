"""IPTV 쪽 순수 함수 모음 - M3U 재생목록, XMLTV 편성표, HLS 재생목록 주소 바꾸기.

네트워크나 aiohttp에 기대지 않아서 테스트에서 그대로 부를 수 있다.
북오아시스 M3U 플레이어 플러그인(script.js)의 parseM3U/parseXMLTV를 서버 쪽으로 옮긴 것이다.
편성표를 서버에서 미리 풀어두면 수십 MB짜리 XML을 브라우저가 통째로 받지 않아도 된다.
"""
import gzip
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin

_ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
_XMLTV_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})?(?:\s*([+-])(\d{2}):?(\d{2}))?")
_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')

# 오프셋이 안 적힌 XMLTV 시간은 한국 방송 기준(KST)으로 본다 - 원래 플러그인과 같은 규칙
DEFAULT_TZ = timezone(timedelta(hours=9))


def normalize_name(name):
    """채널명 비교용: 공백을 다 빼고 소문자로 ("MBC ", "m b c" -> "mbc")."""
    return re.sub(r"\s+", "", str(name or "")).lower()


def maybe_gunzip(data: bytes) -> bytes:
    """.xml.gz 편성표가 흔해서, gzip 머리(1f 8b)가 보이면 풀어준다."""
    if data[:2] == b"\x1f\x8b":
        return gzip.decompress(data)
    return data


def decode_text(data: bytes) -> str:
    data = maybe_gunzip(data)
    for enc in ("utf-8-sig", "cp949"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _clean_logo(value):
    """tvg-logo="None"(파이썬 None을 그대로 찍은 재생목록) 같은 값이나 상대 주소는 버린다.
    그대로 두면 브라우저가 이 앱 기준 주소(/None)로 받으려 해서 404만 쌓인다."""
    value = (value or "").strip()
    if value.lower() in ("none", "null", "undefined", "nan"):
        return ""
    return value if value.startswith(("http://", "https://", "data:image/")) else ""


def parse_m3u(text, source_name="IPTV", source_id=""):
    """#EXTINF 줄과 바로 다음 주소 줄을 묶어 채널 목록으로 만든다.

    tvg-id가 없으면 '소스_채널명'으로 임시 id를 만든다(EPG는 이름으로 다시 찾는다).
    #EXTVLCOPT의 user-agent/referrer는 프록시가 그대로 실어 보낼 수 있게 남긴다.
    """
    channels = []
    cur = None
    opts = {}
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            attrs = dict((k.lower(), v) for k, v in _ATTR_RE.findall(line))
            name = line.rsplit(",", 1)[1].strip() if "," in line else ""
            name = name or attrs.get("tvg-name") or "이름 없는 채널"
            cur = {
                "tvg_id": attrs.get("tvg-id", "").strip(),
                "name": name,
                "logo": _clean_logo(attrs.get("tvg-logo", "")),
                "group": attrs.get("group-title", "") or "기타",
                "chno": attrs.get("tvg-chno", ""),
            }
            opts = {}
        elif line.startswith("#EXTVLCOPT:") and cur is not None:
            key, _, val = line[len("#EXTVLCOPT:"):].partition("=")
            key = key.strip().lower()
            if key == "http-user-agent":
                opts["ua"] = val.strip()
            elif key == "http-referrer":
                opts["referer"] = val.strip()
        elif not line.startswith("#") and cur is None and line.lower().startswith(("udp://", "rtp://")):
            # 셋톱박스용 멀티캐스트 목록은 #EXTINF 없이 주소만 늘어놓기도 한다 -> 주소를 이름으로
            cur = {"tvg_id": "", "name": line.split("://", 1)[1].lstrip("@").split("?")[0], "logo": "", "group": "멀티캐스트", "chno": ""}
            opts = {}
            cur["url"] = line
            cur["source"] = source_name
            cur["source_id"] = source_id
            cur["id"] = f"{source_id}:{cur['name']}"
            channels.append(cur)
            cur = None
        elif not line.startswith("#") and cur is None and _looks_like_stream_line(line):
            # #EXTINF 없이 주소만 (또는 "이름 | 주소") 적은 줄 -> 그 주소 하나가 채널
            name, url = split_entry(line)
            channels.append(direct_channel(url, name, source_name, source_id))
        elif not line.startswith("#") and cur is not None:
            cur["url"] = line
            cur.update(opts)
            cur["source"] = source_name
            cur["source_id"] = source_id
            cur["id"] = f"{source_id}:{cur['tvg_id'] or cur['name']}"
            channels.append(cur)
            cur = None
            opts = {}
    return channels


# iptv-org(https://github.com/iptv-org/iptv) 공개 목록: 이름 뒤에 화질·상태 꼬리표가 붙고 분류가 영어라서 정리한다
IPTV_ORG_GROUPS = {
    "general": "종합", "news": "뉴스", "religious": "종교", "shop": "홈쇼핑", "education": "교육", "kids": "어린이",
    "music": "음악", "movies": "영화", "sports": "스포츠", "entertainment": "예능·드라마", "documentary": "다큐",
    "culture": "문화", "business": "경제", "lifestyle": "생활", "legislative": "국회·공공", "public": "공공",
    "animation": "애니메이션", "series": "시리즈", "comedy": "코미디", "classic": "클래식", "cooking": "요리",
    "travel": "여행", "outdoor": "야외", "family": "가족", "science": "과학", "weather": "날씨", "auto": "자동차",
    "relax": "휴식", "interactive": "인터랙티브", "xxx": "성인", "undefined": "기타",
}
_IPTV_ORG_TAIL = re.compile(r"\s*(?:\(\d{3,4}[pi]\)|\[(?:not 24/7|geo-blocked)\])\s*$", re.I)
_IPTV_ORG_COUNTRY = re.compile(r"\s*\((?:[A-Z][a-z]+)(?: [A-Z][a-z]+){0,3}\)\s*$")   # "(South Korea)" 같은 나라 이름


def is_iptv_org(url):
    return "iptv-org" in str(url or "").lower()


def tidy_iptv_org(channels):
    """iptv-org 목록 채널: "EBS 1TV (400p) [Not 24/7]" -> "EBS 1TV" (다른 목록의 같은 채널과 이름으로 합쳐지게),
    "BBS TV (South Korea)" -> "BBS TV", 분류 "General;News" -> 첫 분류를 한국어로 ("종합").
    채널 id는 tvg-id 그대로라 이름을 바꿔도 즐겨찾기가 안 깨진다"""
    for ch in channels:
        name = ch.get("name") or ""
        prev = None
        while prev != name:
            prev = name
            name = _IPTV_ORG_TAIL.sub("", name)
        name = _IPTV_ORG_COUNTRY.sub("", name).strip()
        if name:
            ch["name"] = name
        first = str(ch.get("group") or "").split(";")[0].strip()
        if first:
            ch["group"] = IPTV_ORG_GROUPS.get(first.lower(), first)
    return channels


# ---- 방송 주소를 바로 넣기 (M3U 목록이 아니라 .m3u8 스트림·영상 파일 주소 하나) ----
DIRECT_EXTS = (".mp4", ".m4v", ".mkv", ".webm", ".mov", ".ts", ".mpd", ".flv", ".mp3", ".aac", ".m4a", ".ogg", ".opus", ".wav")
_GENERIC_PARTS = {"playlist", "index", "master", "chunklist", "live", "stream", "manifest", "mono", "main", "hls", "video", "tracks-v1a1"}


def split_entry(line):
    """"이름 | 주소" -> (이름, 주소). 이름이 없으면 ("", 주소)"""
    line = str(line or "").strip()
    if " | " in line:
        name, _, url = line.partition(" | ")
        return name.strip()[:80], url.strip()
    return "", line


def _looks_like_stream_line(line):
    return split_entry(line)[1].lower().startswith(("http://", "https://"))


def is_direct_url(url):
    """받아 보지 않아도 목록이 아니라 방송·영상 주소 하나인 것 (확장자로)"""
    from urllib.parse import urlsplit
    path = urlsplit(str(url or "")).path.lower()
    return str(url or "").lower().startswith(("http://", "https://")) and path.endswith(DIRECT_EXTS)


def is_hls_stream(text):
    """받은 내용이 채널 목록이 아니라 HLS 방송 그 자체(#EXT-X-…)인지"""
    head = str(text or "")[:4000]
    return head.lstrip().startswith("#EXTM3U") and "#EXT-X-" in head


def name_from_url(url):
    """주소에서 채널 이름 짐작: 경로의 마지막 의미 있는 조각 (playlist·index 같은 것은 건너뜀), 없으면 호스트"""
    from urllib.parse import unquote, urlsplit
    parts = urlsplit(str(url or ""))
    for seg in reversed([unquote(x) for x in parts.path.split("/") if x]):
        stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", seg.split(":")[-1])
        stem = re.sub(r"\.smil$", "", stem)
        if stem and stem.lower() not in _GENERIC_PARTS and not re.fullmatch(r"[\d_.-]+", stem):
            return stem[:80]
    return (parts.hostname or "방송").removeprefix("www.")


def kind_from_type(ctype):
    """확장자 없는 스트림 주소의 Content-Type -> 재생 방식 (화면의 detectKind가 주소로 못 고를 때)"""
    ctype = str(ctype or "").lower()
    if "mp2t" in ctype:
        return "ts"
    if "dash" in ctype:
        return "dash"
    return "direct"


def direct_channel(url, name="", source_name="IPTV", source_id="", ctype=""):
    """방송 주소 하나 -> 채널 (id는 주소로 - 이름을 바꿔도 즐겨찾기가 안 깨지게).
    ctype: 받아 본 Content-Type (video/ · audio/) - 있으면 재생 방식(kind)을 정해 둔다"""
    ch = {"tvg_id": "", "name": name or name_from_url(url), "logo": "", "group": "직접 넣은 주소", "chno": "",
          "url": url, "source": source_name, "source_id": source_id, "id": f"{source_id}:{url}"}
    if ctype:
        ch["kind"] = kind_from_type(ctype)
    return ch


def sniff_kind(content_type, url, head: bytes):
    """스트림 앞부분(몇 KB)과 Content-Type으로 재생 방식 짐작: hls · dash · ts · direct ('' = 모름).
    확장자 없는 주소(셋톱 http://…/stream/868 등)를 주소만 보고 HLS로 열다 실패하지 않게"""
    ctype = str(content_type or "").lower()
    head = head or b""
    text = head[:64].lstrip(b"\xef\xbb\xbf \t\r\n")
    if text.startswith(b"#EXTM3U") or "mpegurl" in ctype:
        return "hls"
    if b"<MPD" in head[:2048] or "dash" in ctype:
        return "dash"
    if head[:1] == b"\x47" and (len(head) <= 188 or head[188:189] == b"\x47"):
        return "ts"
    if "mp2t" in ctype or "mpegts" in ctype:
        return "ts"
    if (head[4:8] == b"ftyp" or head[:4] in (b"\x1aE\xdf\xa3", b"OggS", b"RIFF", b"fLaC") or head[:3] == b"ID3"
            or ctype.startswith(("video/", "audio/"))):
        return "direct"
    return ""


def merge_key(name):
    """채널을 합칠 때 쓰는 이름 키: 공백·대소문자를 빼고, 숫자 뒤의 TV도 뺀다 ("KBS 2TV" = "KBS2", "EBS 1TV" = "EBS1")"""
    return re.sub(r"(?<=\d)tv$", "", normalize_name(name))


IDENTITY_KEYS = ("id", "name", "tvg_id", "logo", "chno", "group")


def merge_channels(lists):
    """여러 M3U에서 읽은 채널 목록을 하나로. 앞 목록이 우선이다.

    뒤 목록의 채널이 앞 목록에 이미 있으면(같은 tvg-id, 이름(merge_key)이 같음, 또는 같은 스트림 주소)
    따로 늘어놓지 않고 그 주소를 alts(예비 주소)로 붙여, 첫 주소가 안 나오면 재생기가 차례로 시도하게 한다.
    한 목록 안의 채널끼리는 채널 id가 같을 때만 합친다 (id가 같으면 즐겨찾기·재생 중 표시가 둘을 구분하지 못하니까).
    alive 목록의 채널이 합쳐지면 채널 id·이름·tvg-id·로고·자리는 alive 것을 쓴다 (편성표·즐겨찾기를 alive 기준으로).
    """
    merged, by_url, by_tvg, by_name, by_id = [], {}, {}, {}, {}
    for channels in lists:
        added = []
        for ch in channels:
            url = ch.get("url", "")
            tvg = ch.get("tvg_id", "").strip().lower()
            name = merge_key(ch.get("name"))
            hit = ((tvg and by_tvg.get(tvg)) or (name and by_name.get(name)) or by_url.get(url)
                   or (ch.get("id") and by_id.get(ch["id"])))
            if hit is None:
                hit = dict(ch, alts=[])
                merged.append(hit)
                added.append(hit)
                if hit.get("id"):
                    by_id[hit["id"]] = hit   # (같은 목록 안에서도 - id가 같은 채널)
                continue
            if url != hit["url"] and all(url != a["url"] for a in hit["alts"]):
                hit["alts"].append({k: ch[k] for k in ("url", "ua", "referer", "kind", "relay", "via") if ch.get(k)})
            if ch.get("via") == "alive" and not hit.get("_alive_id") and hit.get("via") != "alive":
                # alive 기준: 채널 id·이름·tvg-id·로고·자리를 alive 것으로 (주소 순서는 apply_priority가 출처 순서로)
                for k in IDENTITY_KEYS:
                    if ch.get(k):
                        hit[k] = ch[k]
                hit["_alive_id"] = True
                added.append(hit)
                if hit.get("id"):
                    by_id[hit["id"]] = hit
                continue
            if not hit.get("logo") and ch.get("logo"):
                hit["logo"] = ch["logo"]
            if not hit.get("tvg_id") and ch.get("tvg_id"):
                hit["tvg_id"] = ch["tvg_id"]  # 편성표 매칭용 (id는 그대로 둔다 - 즐겨찾기가 안 깨지게)
        for hit in added:  # 다음 목록부터 찾을 수 있게
            by_url.setdefault(hit["url"], hit)
            if hit["tvg_id"]:
                by_tvg.setdefault(hit["tvg_id"].strip().lower(), hit)
            by_name.setdefault(merge_key(hit["name"]), hit)
    for hit in merged:
        hit.pop("_alive_id", None)
    return merged


# 같은 채널에 주소가 여럿일 때(여러 M3U·내장 라이브) 어느 출처의 주소를 먼저 쓸지 - 설정 > 소스 > IPTV > [공통]
ORIGINS = {
    "builtin": "내장 라이브 (KBS·MBC·SBS)",
    "alive": "alive",
    "mcast": "멀티캐스트 (집 안 IPTV)",
    "m3u": "그 밖의 M3U (주소·파일·붙여 넣은 목록)",
}
DEFAULT_PRIORITY = ["builtin", "mcast", "alive", "m3u"]
ADDR_KEYS = ("url", "ua", "referer", "kind", "relay", "via", "_mcast")


def clean_priority(raw):
    """출처 순서 목록 -> 알려진 것만, 빠진 것은 기본 순서대로 뒤에"""
    got = [x for x in (raw if isinstance(raw, list) else []) if x in ORIGINS]
    out = list(dict.fromkeys(got))
    return out + [x for x in DEFAULT_PRIORITY if x not in out]


def origin_of(entry):
    """채널 주소 하나의 출처 (ORIGINS의 키)"""
    url = str(entry.get("url") or "")
    parts = url.split("/")
    if len(parts) == 7 and parts[1:3] == ["api", "iptv"] and parts[4] == "live":
        return "builtin"
    if entry.get("_mcast") or entry.get("via") == "멀티캐스트" or url.lower().startswith(("udp://", "rtp://")):
        return "mcast"
    if entry.get("via") == "alive":
        return "alive"
    return "m3u"


def apply_priority(channels, priority=None):
    """채널마다 [첫 주소, 예비 주소…]를 출처 순서대로 다시 줄 세운다 (같은 출처끼리는 원래 순서 - M3U를 넣은 순서).
    채널 id·이름·로고·자리는 그대로 (즐겨찾기가 안 깨지게)"""
    rank = {k: i for i, k in enumerate(clean_priority(priority))}
    for ch in channels:
        alts = ch.get("alts") or []
        if not alts:
            continue
        cands = [{k: ch[k] for k in ADDR_KEYS if k in ch}, *alts]
        order = sorted(cands, key=lambda e: rank[origin_of(e)])   # (sorted는 같은 순위끼리 순서를 지킨다)
        if order[0] is cands[0] and order == cands:
            continue
        for k in ADDR_KEYS:
            ch.pop(k, None)
        ch.update(order[0])
        ch["alts"] = order[1:]
    return channels


def merge_epg(parsed_list):
    """parse_xmltv 결과 여러 개를 하나로. 같은 채널이 여러 편성표에 있으면 앞 편성표 것을 쓴다."""
    out = {"names": {}, "icons": {}, "programmes": {}}
    for parsed in parsed_list:
        for key in ("names", "icons", "programmes"):
            for k, v in (parsed.get(key) or {}).items():
                out[key].setdefault(k, v)
    return out


def parse_xmltv_date(value):
    """'20261014093000 +0900' -> 유닉스 초. 오프셋이 없으면 KST로 본다. 못 읽으면 None."""
    m = _XMLTV_DATE_RE.match(str(value or "").strip())
    if not m:
        return None
    y, mo, d, h, mi, s, sign, oh, om = m.groups()
    if sign:
        mins = int(oh) * 60 + int(om)
        tz = timezone(timedelta(minutes=-mins if sign == "-" else mins))
    else:
        tz = DEFAULT_TZ
    dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(s or 0), tzinfo=tz)
    return int(dt.timestamp())


def _text(el, tag):
    child = el.find(tag)
    return (child.text or "").strip() if child is not None and child.text else ""


def parse_xmltv(data, window_start=None, window_end=None):
    """XMLTV를 {'names': {정규화이름: 채널id}, 'programmes': {채널id: [[시작, 끝, 제목, 설명, 분류]]}}로.

    window_start/window_end(유닉스 초)를 주면 그 사이에 걸친 방송만 남긴다(응답 크기 줄이기).
    iterparse로 한 요소씩 읽고 바로 버려서 큰 파일도 메모리를 많이 안 쓴다.
    """
    import io

    if isinstance(data, str):
        data = data.encode("utf-8")
    data = maybe_gunzip(data)
    names = {}
    icons = {}
    programmes = {}
    try:
        for _, el in ET.iterparse(io.BytesIO(data), events=("end",)):
            if el.tag == "channel":
                cid = el.get("id")
                if cid:
                    for dn in el.findall("display-name"):
                        key = normalize_name(dn.text)
                        if key and key not in names:
                            names[key] = cid
                    icon = el.find("icon")
                    if icon is not None and icon.get("src"):
                        icons[cid] = icon.get("src")
                el.clear()
            elif el.tag == "programme":
                cid = el.get("channel")
                start = parse_xmltv_date(el.get("start"))
                stop = parse_xmltv_date(el.get("stop")) if el.get("stop") else None
                if cid and start is not None:
                    end = stop or start + 3600
                    if (window_end is None or start < window_end) and (window_start is None or end > window_start):
                        programmes.setdefault(cid, []).append([
                            start, stop, _text(el, "title") or "제목 없음",
                            _text(el, "desc")[:500], _text(el, "category"),
                        ])
                el.clear()
    except ET.ParseError as e:
        if not programmes:
            raise ValueError(f"XMLTV 파싱 실패 (응답이 잘렸거나 형식이 다릅니다): {e}") from e
    for lst in programmes.values():
        lst.sort(key=lambda p: p[0])
    return {"names": names, "icons": icons, "programmes": programmes}


def rewrite_m3u8(text, base_url, make_url):
    """HLS 재생목록 안의 주소(세그먼트/하위 목록/키)를 make_url(절대주소)로 바꾼다.

    상대 주소는 base_url 기준으로 먼저 절대주소로 만든다. make_url은 보통 서버의
    /api/stream?url=... 프록시 주소를 돌려준다.
    """
    out = []
    for line in str(text).splitlines():
        s = line.strip()
        if not s:
            out.append(line)
        elif s.startswith("#"):
            if 'URI="' in s:
                line = _URI_ATTR_RE.sub(lambda m: f'URI="{make_url(urljoin(base_url, m.group(1)))}"', line)
            out.append(line)
        else:
            out.append(make_url(urljoin(base_url, s)))
    return "\n".join(out) + "\n"


def looks_like_m3u8(content_type, url, head: bytes):
    ct = (content_type or "").lower()
    if "mpegurl" in ct:
        return True
    path = url.split("?", 1)[0].lower()
    if path.endswith(".m3u8"):
        return True
    return head.lstrip()[:7] == b"#EXTM3U"


def looks_like_mpd(content_type, url, head: bytes):
    """MPEG-DASH 매니페스트(.mpd)일 것 같으면 True (끝까지 읽어서 <MPD가 있는지 다시 본다)."""
    if "dash+xml" in (content_type or "").lower():
        return True
    if url.split("?", 1)[0].lower().endswith(".mpd"):
        return True
    return head.lstrip()[:4] in (b"<MPD", b"<?xm")


_MPD_OPEN_RE = re.compile(r"<MPD\b[^>]*>", re.S)
_BASEURL_RE = re.compile(r"(<BaseURL\b[^>]*>)(.*?)(</BaseURL>)", re.S)


def rewrite_mpd(text, base_url):
    """중계로 받은 MPD의 기준 주소(BaseURL)를 원본 서버의 절대 주소로.

    재생기는 매니페스트를 /api/stream?url=... 로 받기 때문에 조각 주소(상대 주소)를 그 기준으로 풀면 틀린다.
    MPD 바로 아래 BaseURL을 원본 기준 절대 주소로 바꾸고(없으면 넣고), 그 아래 단계의 상대 BaseURL은 그대로 둔다.
    재생기(dash.js)는 이렇게 나온 원본 절대 주소를 다시 중계 주소로 감싸서 요청한다.
    """
    m = _MPD_OPEN_RE.search(text)
    if not m:
        return text
    first_period = text.find("<Period", m.end())
    top = _BASEURL_RE.search(text, m.end(), first_period if first_period >= 0 else len(text))
    if top:
        absolute = urljoin(base_url, top.group(2).strip())
        return text[:top.start(2)] + _xml_escape(absolute) + text[top.end(2):]
    return text[:m.end()] + f"<BaseURL>{_xml_escape(base_url)}</BaseURL>" + text[m.end():]


def _xml_escape(value):
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def stream_proxy_url(target, ua="", referer="", cookie=""):
    url = "/api/stream?url=" + quote(target, safe="")
    if ua:
        url += "&ua=" + quote(ua, safe="")
    if referer:
        url += "&ref=" + quote(referer, safe="")
    if cookie:   # (웨이브처럼 재생목록·조각을 쿠키로 허락하는 곳)
        url += "&ck=" + quote(cookie, safe="")
    return url
