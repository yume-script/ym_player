"""텔레그램 채널 동영상 소스 (Telethon).

북오아시스 bookoasis_telegram_video 플러그인에서 동영상 부분만 옮겨 왔다. 그 플러그인은 Flask 위에서
요청마다 이벤트 루프를 새로 만들어 Telethon을 돌렸는데, 여기 서버(aiohttp)는 원래 asyncio라
소스마다 TelegramClient 하나를 계속 연결해 두고 같이 쓴다.

- 로그인: 전화번호 -> 인증 코드 -> (2단계 인증이면) 비밀번호. 세션은 data/telegram_<소스id>.session
- 채널 목록: 내가 들어가 있는 채널/그룹 (설정에서 골라서 저장)
- 색인: 채널의 동영상 메시지를 SQLite(data/telegram.db)에 기록. 화면을 열 때 최신 것을 먼저
  (LATEST_SYNC_SEC마다 한 번), 목록을 끝까지 내리면 더 오래된 것을 SCAN_BATCH개씩 채운다
- 재생: 브라우저의 Range 요청을 iter_download(offset=...)로 그대로 이어 준다 (탐색 가능)
- 썸네일: 메시지의 작은 미리보기를 한 번만 받아 data/telegram_thumbs/에 저장
- 이어보기: 재생 위치를 이 서버의 SQLite에 저장 (텔레그램엔 시청 기록이 없어서)
"""
import asyncio
import base64
import hashlib
import io
import binascii
import json
import logging
import os
import quopri
import re
import shutil
import functools
import sqlite3
import threading
import time
import unicodedata
import zipfile
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote

from . import config_store, media_cache, transcode

log = logging.getLogger("ym_player.telegram")

STREAM_CHUNK = 512 * 1024
LATEST_SYNC_SEC = 120
SCAN_BATCH = 400          # 한 번에 훑는 메시지 수 (동영상이 아닌 글/사진도 섞여 있다)
OLDER_BATCHES_PER_PAGE = 3
MSG_CACHE_SIZE = 3000     # 훑으면서 받은 메시지 객체를 기억 -> 썸네일/재생 때 다시 요청하지 않음
THUMB_CONCURRENCY = 4     # 썸네일 동시 다운로드 수 (텔레그램 요청 제한에 안 걸리게)
THUMB_PREFETCH = 60       # 새로 색인한 영상 중 미리 받아 둘 썸네일 수 (채널마다, 한 번 훑을 때)
DOWNLOAD_CONCURRENCY = 8  # 텔레그램에 동시에 거는 파일 조각 요청 (재생 + 미리 받기, 모든 영상 합쳐서)
WARM_HEAD_BYTES = 4 * 1024 * 1024   # 다음 회차를 미리 준비할 때 받아 둘 앞부분


NO_GZIP_OVER = 16 * 1024   # 이보다 큰 요청은 gzip을 시도하지 않는다 (파일 조각 512KB 등)


def skip_gzip_for_big_requests():
    """Telethon은 512바이트가 넘는 요청을 모두 gzip(9단계)으로 압축해 보고 작아질 때만 보낸다.
    올리는 파일 조각(512KB, 영상·압축 파일)은 압축해도 거의 안 작아져서 매번 버려지는데, 조각마다 십수~수십 ms씩
    CPU를 쓴다 (업로드 중 프로세스 CPU의 대부분). 큰 요청은 압축하지 않고 그대로 보낸다 (gzip은 선택이라 서버는 둘 다 받음)."""
    try:
        from telethon.tl.core.gzippacked import GzipPacked
    except ImportError:
        return False
    orig = GzipPacked.__dict__.get("gzip_if_smaller")
    orig = getattr(orig, "__func__", orig)
    if getattr(orig, "_skip_big", False):
        return True

    def gzip_if_smaller(content_related, data):
        if len(data) > NO_GZIP_OVER:
            return data
        return orig(content_related, data)
    gzip_if_smaller._skip_big = True
    GzipPacked.gzip_if_smaller = staticmethod(gzip_if_smaller)
    return True


def fast_crypto():
    """cryptg(C 암호화 모듈)가 있으면 Telethon이 알아서 쓴다. 없으면 순수 파이썬 AES라 큰 파일이 느리다."""
    import importlib.util
    return importlib.util.find_spec("cryptg") is not None


def available():
    """Telethon이 설치돼 있는지."""
    import importlib.util
    return importlib.util.find_spec("telethon") is not None

VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".mpeg", ".mpg", ".ts"}
# 브라우저 <video>에 넘길 Content-Type. mkv는 Chrome의 webm(Matroska) 파서가 대개 읽어서 webm으로 알린다
MIME_FOR_BROWSER = {"video/x-matroska": "video/webm", "video/quicktime": "video/mp4", "video/x-m4v": "video/mp4",
                    "audio/x-flac": "audio/flac", "audio/x-m4a": "audio/mp4", "audio/mp3": "audio/mpeg", "audio/x-wav": "audio/wav"}


class TgError(Exception):
    """화면에 그대로 보여줄 수 있는 오류."""


class ChannelLost(TgError):
    """더 이상 들어갈 수 없는 채널 (나갔음, 비공개로 바뀜, 쫓겨남/차단) - 목록에서 뺀다"""

    def __init__(self, channel, reason=""):
        self.channel = int(channel)
        self.reason = reason
        super().__init__("이 채널에 더 이상 들어갈 수 없습니다 (채널에서 나갔거나, 비공개로 바뀌었거나, 차단됨). 채널 목록에서 뺐습니다.")


# 텔레그램이 "이 채널은 볼 수 없다"고 할 때의 오류 이름 (Telethon errors.*)
_LOST_ERRORS = {"ChannelPrivateError", "ChannelInvalidError", "ChannelPublicGroupNaError", "ChatForbiddenError",
                "ChannelBannedError", "ChatIdInvalidError", "PeerIdInvalidError"}


def is_access_lost(e):
    return isinstance(e, ChannelLost) or type(e).__name__ in _LOST_ERRORS


# ---------------------------------------------------------------------------
# 순수 함수 (테스트 대상)
# ---------------------------------------------------------------------------
def parse_range(value, size):
    """bytes=a-b 하나만. 반환 (start, end, partial). 잘못되면 ValueError (-> 416)."""
    if size <= 0:
        raise ValueError("empty media")
    raw = str(value or "").strip()
    if not raw:
        return 0, size - 1, False
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", raw)
    if not m or "," in raw or (not m.group(1) and not m.group(2)):
        raise ValueError("invalid Range")
    left, right = m.groups()
    if not left:
        start, end = max(0, size - int(right)), size - 1
    else:
        start = int(left)
        end = min(int(right), size - 1) if right else size - 1
        if start >= size or end < start:
            raise ValueError("Range out of bounds")
    return start, end, True


def _attr_name(attr):
    return attr.__class__.__name__


_PCT_RE = re.compile(r"%[0-9A-Fa-f]{2}")
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
# cp1252가 0x80~0x9F 자리에 넣는 글자들 (깨진 글자 안에 섞여 있어도 원래 바이트로 되돌릴 수 있다)
_CP1252_EXTRA = set(bytes(range(0x80, 0xA0)).decode("cp1252", errors="ignore"))


# 메일 머리글 방식 인코딩(RFC 2047): =?utf-8?B?6rCc7JmA...?=  (파일명에 그대로 남아 오는 경우가 있다)
_EW_RE = re.compile(r"=\?([\w.-]+)\?([bq])\?([^?]*)\?=", re.I)
# 파일명에 ?를 못 써서 공백/_로 바뀐 모양: "= utf-8 B 6rCc7JmA... ="
_EW_LOOSE_RE = re.compile(r"=[\s?_]*(utf-?8|euc-?kr|cp949|ks_c_5601-1987)[\s?_]+([bq])[\s?_]+"
                          r"([A-Za-z0-9+/=_-]+)(?:[\s?_]*=(?![A-Za-z0-9]))?", re.I)
_EW_GAP_RE = re.compile(r"\x00\s*\x00")


def _decode_word(charset, kind, payload):
    charset = {"utf8": "utf-8", "euckr": "euc-kr", "ks_c_5601-1987": "cp949"}.get(charset.lower().replace("-", ""), charset)
    try:
        if kind.upper() == "B":
            p = payload.replace("-", "+").replace("_", "/").rstrip("=")
            if len(p) % 4 == 1:  # 파일명이 잘려 남은 한 글자는 바이트가 못 된다
                p = p[:-1]
            raw = base64.b64decode(p + "=" * (-len(p) % 4))
        else:
            raw = quopri.decodestring(payload.replace("_", " ").encode("ascii", "ignore"), header=True)
        text = raw.decode(charset, errors="ignore")  # 파일명이 잘려 끝 글자가 반쯤이면 그것만 버린다
    except (LookupError, ValueError, binascii.Error):
        return None
    return text or None


def _decode_words(s):
    """=?utf-8?B?...?= (와 ?가 빠진 모양)를 풀어서 글자로. 이어진 조각 사이의 공백은 없앤다 (RFC 2047)."""
    if "=" not in s:
        return s

    def sub(m):
        text = _decode_word(m.group(1), m.group(2), m.group(3))
        return m.group(0) if text is None else f"\x00{text}\x00"
    out = _EW_RE.sub(sub, s)
    out = _EW_LOOSE_RE.sub(sub, out)
    return _EW_GAP_RE.sub("", out).replace("\x00", "")


def fix_text(value):
    """텔레그램 제목/파일명을 사람이 읽을 수 있는 UTF-8 글자로.

    - "%EC%98%81%ED%99%94" 같은 주소 인코딩 -> 풀기
    - UTF-8/CP949(EUC-KR) 바이트를 Latin-1로 잘못 읽어 깨진 글자("ì˜í™”", "¿µÈ­") -> 원래대로
    - macOS에서 올린 파일명의 풀어 쓴 한글(NFD, ㅇㅕㅇㅎㅘ처럼 보임) -> 모아 쓴 한글(NFC)
    - 메일 머리글 방식 "=?utf-8?B?6rCc7JmA...?=" (?가 공백으로 바뀐 "= utf-8 B ..." 포함) -> 풀기
    """
    s = str(value or "")
    if not s:
        return s
    s = _decode_words(s)
    if len(_PCT_RE.findall(s)) >= 2:
        try:
            s = unquote(s, errors="strict")
        except UnicodeDecodeError:
            pass
    if any(0x80 <= ord(c) <= 0xFF or c in _CP1252_EXTRA for c in s) and all(ord(c) < 0x100 or c in _CP1252_EXTRA for c in s):
        # 글자 하나씩 원래 바이트로: cp1252 특수 글자(˜ ™ …)는 그 바이트, 나머지는 Latin-1 그대로
        raw = bytes(c.encode("cp1252")[0] if c in _CP1252_EXTRA else ord(c) for c in s)
        if raw:
            try:
                s = raw.decode("utf-8")
            except UnicodeDecodeError:
                try:
                    fixed = raw.decode("cp949")
                    if _HANGUL_RE.search(fixed):  # 진짜 한글이 나올 때만 (é 같은 라틴 글자는 그대로)
                        s = fixed
                except UnicodeDecodeError:
                    pass
    return unicodedata.normalize("NFC", s)


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".heic", ".heif"}
SUB_EXTS = {".srt", ".smi", ".sami", ".ass", ".ssa", ".vtt"}   # 영상 옆에 올린 자막 파일 (영상에 자동으로 붙임)
SUB_MAX_BYTES = 5 * 1024 * 1024
IMAGE_MAX_BYTES = 40 * 1024 * 1024   # 뷰어로 열 이미지 파일 크기 한도 (그보다 크면 썸네일만)
# 웹툰/만화 압축 파일 (그림 묶음). 채널 종류를 "웹툰"으로 정한 채널에서만 목록에 보인다
BOOK_EXTS = {".zip", ".cbz"}
BOOK_MIMES = {"application/zip", "application/x-zip-compressed", "application/x-cbz", "application/vnd.comicbook+zip"}
BOOK_MAX_BYTES = 1024 * 1024 * 1024
# 전자책·문서 (PDF / EPUB): 책 보기(docreader.js)로 연다. 영상+사진 채널, 웹툰 채널, "책" 채널에 보인다
DOC_EXTS = {".pdf": "application/pdf", ".epub": "application/epub+zip"}
DOC_MAX_BYTES = 2 * 1024 * 1024 * 1024
# 작품 정보 파일: 채널에 "웹툰명.yaml"(.yml)로 올린 것 -> 같은 이름의 작품(시리즈) 상세 화면에 보여 준다 (목록에는 안 나옴)
META_EXTS = {".yaml", ".yml"}
# 음악 (채널 종류 "음악"에서 보임) - 텔레그램 오디오 속성(제목·아티스트) + BookOasis Assistant가 붙이는 캡션("이름: 값" 줄)
AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".wma", ".ape", ".aiff", ".aif", ".alac"}
META_MAX_BYTES = 8 * 1024 * 1024   # 첫 회차 표지(base64)가 들어 있어 클 수 있다


def _caption_title(msg, file_name, fallback):
    caption = fix_text(getattr(msg, "message", "") or "").strip()
    first_line = caption.splitlines()[0].strip() if caption else ""
    return caption, (first_line or os.path.splitext(file_name)[0] or fallback)[:300]


def _photo_item(msg, photo):
    """사진 메시지 (텔레그램이 압축해서 올린 사진). 가장 큰 크기를 원본으로 친다."""
    best_w = best_h = best_size = 0
    for size in getattr(photo, "sizes", None) or []:
        w, h = int(getattr(size, "w", 0) or 0), int(getattr(size, "h", 0) or 0)
        nbytes = getattr(size, "size", 0) or max(getattr(size, "sizes", None) or [0])
        if w * h >= best_w * best_h:
            best_w, best_h, best_size = w, h, int(nbytes or 0)
    caption, title = _caption_title(msg, "", "사진")
    date = getattr(msg, "date", None)
    return {"msg": int(msg.id), "kind": "image", "title": title, "caption": caption[:4000], "file_name": "",
            "mime": "image/jpeg", "duration": 0, "size": best_size, "width": best_w, "height": best_h,
            "date": date.isoformat() if date else "", "has_thumb": 1}


# mp4 주소만 적은 글 (채널 종류 "영상+mp4 주소"에서 영상처럼 보임 - 재생은 서버가 그 주소를 중계).
# X 영상 파일(video.twimg.com)의 mp4만 - 다른 주소(다른 사이트의 mp4, 페이지 주소 등)는 모두 무시
MP4_LINK_RE = re.compile(r"https?://video\.twimg\.com/[^\s<>\"']+?\.mp4(?:\?[^\s<>\"']*)?(?![^\s<>\"'])", re.I)
ANY_URL_RE = re.compile(r"https?://\S+", re.I)


def message_links(msg):
    """글에 든 mp4 주소들 (본문의 주소 + 글자에 숨긴 링크), 나온 순서·같은 것은 한 번"""
    text = str(getattr(msg, "message", "") or "")
    found = MP4_LINK_RE.findall(text)
    for ent in getattr(msg, "entities", None) or []:
        url = str(getattr(ent, "url", "") or "")
        if url and MP4_LINK_RE.fullmatch(url):
            found.append(url)
    return list(dict.fromkeys(u for u in found if u.lower().startswith(("http://", "https://"))))


def _no_urls(line):
    """한 줄에서 주소를 모두 빼고 남은 글 (주소 앞 표시 🔗·구분 기호만 남으면 빈 줄)"""
    line = re.sub(r"\s{2,}", " ", ANY_URL_RE.sub(" ", line)).strip()
    return "" if not line.strip(" \t-·|:🔗▶️") else line


def _link_title(text, url):
    """제목: 글에서 주소를 뺀 첫 줄, 없으면 X 영상 번호(video.twimg.com) 또는 파일 이름"""
    for line in fix_text(text or "").splitlines():
        line = _no_urls(line)
        if line:
            return line[:300]
    path = url.split("?", 1)[0]
    m = re.search(r"video\.twimg\.com/.*?/(\d{8,25})(?:/|$)", path)
    if m:
        return f"X 영상 {m.group(1)}"
    return (os.path.splitext(path.rsplit("/", 1)[-1])[0] or "mp4 영상")[:300]


def _link_item(msg):
    """미디어 없이 mp4 주소만 적은 글 -> kind "link" (첫 주소). 아니면 None"""
    links = message_links(msg)
    if not links:
        return None
    url = links[0][:2000]
    text = str(getattr(msg, "message", "") or "")
    date = getattr(msg, "date", None)
    m = re.search(r"/(\d{2,5})x(\d{2,5})/", url)
    caption = "\n".join(_no_urls(x) for x in fix_text(text).splitlines() if _no_urls(x))   # 주소는 빼고
    return {"msg": int(msg.id), "kind": "link", "title": _link_title(text, url), "caption": caption[:4000],
            "file_name": url.split("?", 1)[0].rsplit("/", 1)[-1][:300], "mime": "video/mp4", "duration": 0, "size": 0,
            "width": int(m.group(1)) if m else 0, "height": int(m.group(2)) if m else 0,
            "date": date.isoformat() if date else "", "has_thumb": 1, "url": url}   # 미리보기는 서버가 영상에서 한 장 떠서


def message_to_media(msg):
    """색인할 메시지면 dict (kind = video | image), 아니면 None.
    움짤/스티커/둥근 영상 메시지는 뺀다. 사진은 압축 사진과 이미지 파일(문서) 둘 다."""
    photo = getattr(msg, "photo", None)
    if photo is not None:
        return _photo_item(msg, photo)
    doc = getattr(msg, "document", None) or getattr(msg, "video", None)
    if doc is None:
        return _link_item(msg)
    mime = str(getattr(doc, "mime_type", "") or "").lower()
    file_name, duration, width, height, is_video = "", 0, 0, 0, False
    audio = None
    for attr in getattr(doc, "attributes", None) or []:
        name = _attr_name(attr)
        if name in ("DocumentAttributeAnimated", "DocumentAttributeSticker"):
            return None
        if name == "DocumentAttributeAudio":
            if getattr(attr, "voice", False):   # 음성 메시지는 음악이 아님
                return None
            audio = {"title": fix_text(getattr(attr, "title", "") or ""), "performer": fix_text(getattr(attr, "performer", "") or ""),
                     "duration": int(getattr(attr, "duration", 0) or 0)}
        if name == "DocumentAttributeVideo":
            if getattr(attr, "round_message", False):
                return None
            is_video = True
            duration = max(duration, int(getattr(attr, "duration", 0) or 0))
            width, height = int(getattr(attr, "w", 0) or 0), int(getattr(attr, "h", 0) or 0)
        if getattr(attr, "file_name", None):
            file_name = fix_text(attr.file_name)
    ext = os.path.splitext(file_name.lower())[1]
    if not is_video and ext in SUB_EXTS and int(getattr(doc, "size", 0) or 0) <= SUB_MAX_BYTES:
        date = getattr(msg, "date", None)
        return {"msg": int(msg.id), "kind": "subtitle", "title": os.path.splitext(file_name)[0][:300],
                "caption": fix_text(getattr(msg, "message", "") or "")[:4000], "file_name": file_name,
                "mime": mime or "text/plain", "duration": 0, "size": int(getattr(doc, "size", 0) or 0),
                "width": 0, "height": 0, "date": date.isoformat() if date else "", "has_thumb": 0}
    is_image = not is_video and ((mime.startswith("image/") and mime != "image/svg+xml") or ext in IMAGE_EXTS)
    if is_image:
        for attr in getattr(doc, "attributes", None) or []:
            if _attr_name(attr) == "DocumentAttributeImageSize":
                width, height = int(getattr(attr, "w", 0) or 0), int(getattr(attr, "h", 0) or 0)
        caption, title = _caption_title(msg, file_name, "이미지")
        date = getattr(msg, "date", None)
        return {"msg": int(msg.id), "kind": "image", "title": title, "caption": caption[:4000], "file_name": file_name,
                "mime": mime or "image/jpeg", "duration": 0, "size": int(getattr(doc, "size", 0) or 0),
                "width": width, "height": height, "date": date.isoformat() if date else "",
                "has_thumb": 1 if (getattr(doc, "thumbs", None) or []) else 0}
    if not is_video and ext in META_EXTS and int(getattr(doc, "size", 0) or 0) <= META_MAX_BYTES:
        date = getattr(msg, "date", None)
        return {"msg": int(msg.id), "kind": "meta", "title": os.path.splitext(file_name)[0][:300],
                "caption": fix_text(getattr(msg, "message", "") or "")[:4000], "file_name": file_name,
                "mime": mime or "application/yaml", "duration": 0, "size": int(getattr(doc, "size", 0) or 0),
                "width": 0, "height": 0, "date": date.isoformat() if date else "", "has_thumb": 0}
    if not is_video and (ext in BOOK_EXTS or (not ext and mime in BOOK_MIMES)):
        caption, title = _caption_title(msg, file_name, "웹툰")
        date = getattr(msg, "date", None)
        return {"msg": int(msg.id), "kind": "book", "title": title, "caption": caption[:4000], "file_name": file_name,
                "mime": mime or "application/zip", "duration": 0, "size": int(getattr(doc, "size", 0) or 0),
                "width": 0, "height": 0, "date": date.isoformat() if date else "",
                "has_thumb": 1 if (getattr(doc, "thumbs", None) or []) else 0}
    doc_mime = DOC_EXTS.get(ext) or (mime if not ext and mime in DOC_EXTS.values() else "")
    if not is_video and doc_mime and int(getattr(doc, "size", 0) or 0) <= DOC_MAX_BYTES:
        caption, title = _caption_title(msg, file_name, "문서")
        date = getattr(msg, "date", None)
        return {"msg": int(msg.id), "kind": "doc", "title": title, "caption": caption[:4000], "file_name": file_name,
                "mime": doc_mime, "duration": 0, "size": int(getattr(doc, "size", 0) or 0),
                "width": 0, "height": 0, "date": date.isoformat() if date else "",
                "has_thumb": 1 if (getattr(doc, "thumbs", None) or []) else 0}
    if not is_video and (audio is not None or ext in AUDIO_EXTS or (not ext and mime.startswith("audio/"))) \
            and ext not in VIDEO_EXTS:
        return _audio_item(msg, doc, file_name, mime, audio or {})
    if not (is_video or mime.startswith("video/") or ext in VIDEO_EXTS):
        return None
    caption, title = _caption_title(msg, file_name, "제목 없음")
    date = getattr(msg, "date", None)
    return {
        "msg": int(msg.id),
        "kind": "video",
        "title": title,
        "caption": caption[:4000],
        "file_name": file_name,
        "mime": mime or "video/mp4",
        "duration": duration,
        "size": int(getattr(doc, "size", 0) or 0),
        "width": width,
        "height": height,
        "date": date.isoformat() if date else "",
        "has_thumb": 1 if (getattr(doc, "thumbs", None) or []) else 0,
    }


def _audio_item(msg, doc, file_name, mime, audio):
    """음악 파일 -> 색인용 dict (kind audio). 제목은 캡션의 '🎵 곡' > 오디오 속성 제목 > 파일 이름.
    아티스트(오디오 속성)는 캡션에 '아티스트:' 줄이 없으면 그 줄을 덧붙여 둔다 (music_info가 캡션만 읽게)"""
    caption = fix_text(getattr(msg, "message", "") or "")
    info = music_info(caption)
    title = info.get("title") or audio.get("title") or os.path.splitext(file_name)[0] or "제목 없음"
    if audio.get("performer") and not info.get("artist"):
        caption = (caption + "\n" if caption else "") + f"아티스트: {audio['performer']}"
    date = getattr(msg, "date", None)
    return {"msg": int(msg.id), "kind": "audio", "title": title[:300], "caption": caption[:4000], "file_name": file_name,
            "mime": mime or "audio/mpeg", "duration": int(audio.get("duration") or 0), "size": int(getattr(doc, "size", 0) or 0),
            "width": 0, "height": 0, "date": date.isoformat() if date else "",
            "has_thumb": 1 if (getattr(doc, "thumbs", None) or []) else 0}


# 캡션의 "이름: 값" 줄 (BookOasis Assistant 음악 규칙 - tgup/music.py의 LABELS와 같게)
MUSIC_LABELS = {"아티스트": "artist", "앨범": "album", "앨범 아티스트": "album_artist", "트랙": "track", "디스크": "disc",
                "장르": "genre", "작곡": "composer", "작사": "lyricist", "편곡": "arranger", "앨범ID": "album_id", "연도": "year"}


def music_info(caption, title=""):
    """음악 캡션 -> {title, artist, album, album_artist, track, track_total, disc, disc_total, year, genre, composer, lyricist,
    arranger, album_id}. '앨범: 이름 (2017)'의 연도는 떼어 year로. 없는 칸은 넣지 않는다"""
    out = {}
    rows = str(caption or "").splitlines()
    if rows and rows[0].startswith("🎵"):
        out["title"] = rows[0][1:].strip()
    for row in rows:
        k, sep, v = row.partition(":")
        field = MUSIC_LABELS.get(k.strip()) if sep else None
        if field and v.strip():
            out[field] = v.strip()
    if out.get("album"):
        m = re.match(r"^(.*?)\s*\((1[89]\d{2}|20\d{2})\)\s*$", out["album"])
        if m:
            out["album"] = m.group(1)
            out.setdefault("year", m.group(2))
    for f in ("track", "disc"):
        m = re.match(r"^\s*(\d{1,3})(?:\s*/\s*(\d{1,3}))?", out.get(f, ""))
        if m:
            out[f] = int(m.group(1))
            if m.group(2):
                out[f + "_total"] = int(m.group(2))
        else:
            out.pop(f, None)
    if title and not out.get("title"):
        out["title"] = title
    return out


def album_key(info):
    """같은 앨범을 묶는 키 ("m:" + 앨범ID, 없으면 앨범 아티스트|아티스트 + 앨범 + 연도). 앨범 이름이 없으면 None (낱곡)"""
    if info.get("album_id"):
        return "m:" + re.sub(r"[^0-9A-Za-z_-]", "", info["album_id"])[:64]
    if not info.get("album"):
        return None
    who = (info.get("album_artist") or info.get("artist") or "").casefold()
    base = "|".join([re.sub(r"\s+", " ", who).strip(), re.sub(r"\s+", " ", info["album"].casefold()).strip(), str(info.get("year") or "")])
    return "m:" + hashlib.sha1(base.encode("utf-8")).hexdigest()[:12]


def artist_of(info):
    """아티스트별 보기의 이름: 앨범 아티스트(컴필레이션은 'Various Artists' 등으로 한데) > 곡 아티스트"""
    return (info.get("album_artist") or info.get("artist") or "").strip()


def _audio_rows(conn, sid, channel):
    return conn.execute("SELECT * FROM videos WHERE source=? AND channel=? AND kind='audio' ORDER BY msg DESC",
                        (sid, channel)).fetchall()


def music_artists(sid, channel, q=""):
    """음악 채널의 아티스트들 [{name, albums, tracks, cover(그림 있는 최근 곡 msg), latest(최근 곡 날짜)}] - 이름 순"""
    with db() as conn:
        rows = _audio_rows(conn, sid, channel)
        albums = {r["video"]: r["skey"] for r in conn.execute(
            "SELECT video, skey FROM series WHERE source=? AND channel=? AND skey LIKE 'm:%'", (sid, channel)).fetchall()}
    out = {}
    for r in rows:
        name = artist_of(music_info(r["caption"], r["title"])) or "알 수 없는 아티스트"
        if q and q.casefold() not in name.casefold():
            continue
        a = out.setdefault(name.casefold(), {"name": name, "albums": set(), "tracks": 0, "cover": 0, "latest": ""})
        a["tracks"] += 1
        if albums.get(r["msg"]):
            a["albums"].add(albums[r["msg"]])
        if r["has_thumb"] and not a["cover"]:
            a["cover"] = r["msg"]
        a["latest"] = max(a["latest"], r["date"] or "")
    return sorted(({**a, "albums": len(a["albums"])} for a in out.values()), key=lambda a: a["name"].casefold())


def music_artist(sid, channel, name, user=""):
    """한 아티스트: {name, albums: [목록 행(앨범 카드 - series 포함)], tracks: [곡 행 - 앨범·디스크·트랙 순]}. 없으면 None"""
    want = (name or "").strip().casefold()
    with db() as conn:
        rows = [r for r in _audio_rows(conn, sid, channel)
                if (artist_of(music_info(r["caption"], r["title"])) or "알 수 없는 아티스트").casefold() == want]
        if not rows:
            return None
        msgs = [r["msg"] for r in rows]
        marks = ",".join("?" * len(msgs))
        srows = conn.execute(f"SELECT video, skey, title, season, ep, rep FROM series WHERE source=? AND channel=? AND video IN ({marks})",
                             [sid, channel, *msgs]).fetchall()
        sinfo = {s["video"]: s for s in srows}
        keys = {s["skey"] for s in srows}
        reps = [r for r in conn.execute(
            f"SELECT v.* FROM series s JOIN videos v ON v.source=s.source AND v.channel=s.channel AND v.msg=s.video "
            f"WHERE s.source=? AND s.channel=? AND s.rep=1 AND s.skey IN ({','.join('?' * len(keys)) or 'NULL'})",
            [sid, channel, *keys]).fetchall()] if keys else []
        prog, posters = _progress_map(conn, sid, rows + reps, user), _poster_map(conn, sid, rows + reps)
        series = _series_map(conn, sid, reps, user)
    albums = []
    for r in sorted(reps, key=lambda r: (str(music_info(r["caption"]).get("year") or ""), r["msg"]), reverse=True):
        d = _row(r, prog, posters)
        s = series.get((d["channel"], d["msg"]))
        if s:
            d["series"] = s
        albums.append(d)
    order = {r["msg"]: r for r in rows}

    def track_key(r):
        s = sinfo.get(r["msg"])
        return (s["title"].casefold() if s else "~", s["season"] if s else 0, s["ep"] if s else 0, r["msg"])
    tracks = [{**_row(r, prog, posters), **({"season": sinfo[r["msg"]]["season"], "ep": sinfo[r["msg"]]["ep"]} if r["msg"] in sinfo else {})}
              for r in sorted(order.values(), key=track_key)]
    return {"name": artist_of(music_info(rows[0]["caption"], rows[0]["title"])) or "알 수 없는 아티스트",
            "albums": albums, "tracks": tracks}


def message_to_video(msg):
    """동영상 메시지면 색인용 dict, 아니면 None (예전 이름 - 사진은 None)."""
    item = message_to_media(msg)
    return item if item and item["kind"] == "video" else None


def browser_mime(mime):
    return MIME_FOR_BROWSER.get((mime or "").lower(), mime or "video/mp4")


# ---------------------------------------------------------------------------
# SQLite 색인
# ---------------------------------------------------------------------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS videos(
    source TEXT, channel INTEGER, msg INTEGER, title TEXT, caption TEXT, file_name TEXT, mime TEXT,
    duration INTEGER, size INTEGER, width INTEGER, height INTEGER, date TEXT, has_thumb INTEGER,
    kind TEXT DEFAULT 'video', url TEXT DEFAULT '', PRIMARY KEY(source, channel, msg));
CREATE INDEX IF NOT EXISTS videos_by_date ON videos(source, channel, msg DESC);
CREATE INDEX IF NOT EXISTS videos_by_posted ON videos(source, channel, date DESC);
CREATE TABLE IF NOT EXISTS sync_state(
    source TEXT, channel INTEGER, newest INTEGER DEFAULT 0, oldest INTEGER DEFAULT 0,
    complete INTEGER DEFAULT 0, latest_at REAL DEFAULT 0, PRIMARY KEY(source, channel));
CREATE TABLE IF NOT EXISTS peers(source TEXT, channel INTEGER, access_hash TEXT, title TEXT,
    PRIMARY KEY(source, channel));
CREATE TABLE IF NOT EXISTS progress(source TEXT, channel INTEGER, msg INTEGER, position REAL,
    duration REAL, watched INTEGER DEFAULT 0, updated REAL, PRIMARY KEY(source, channel, msg));
CREATE TABLE IF NOT EXISTS probes(source TEXT, channel INTEGER, msg INTEGER, data TEXT,
    PRIMARY KEY(source, channel, msg));
CREATE TABLE IF NOT EXISTS user_progress(source TEXT, user TEXT, channel INTEGER, msg INTEGER, position REAL,
    duration REAL, watched INTEGER DEFAULT 0, updated REAL, PRIMARY KEY(source, user, channel, msg));
CREATE TABLE IF NOT EXISTS posters(source TEXT, channel INTEGER, video INTEGER, image INTEGER,
    PRIMARY KEY(source, channel, video));
CREATE INDEX IF NOT EXISTS posters_by_image ON posters(source, channel, image);
CREATE TABLE IF NOT EXISTS subs(source TEXT, channel INTEGER, video INTEGER, sub INTEGER,
    PRIMARY KEY(source, channel, sub));
CREATE TABLE IF NOT EXISTS series(source TEXT, channel INTEGER, video INTEGER, skey TEXT, title TEXT,
    season INTEGER, ep INTEGER, rep INTEGER DEFAULT 0, special INTEGER DEFAULT 0, PRIMARY KEY(source, channel, video));
CREATE INDEX IF NOT EXISTS series_by_key ON series(source, channel, skey);
CREATE TABLE IF NOT EXISTS dups(source TEXT, channel INTEGER, video INTEGER, PRIMARY KEY(source, channel, video));
CREATE TABLE IF NOT EXISTS meta(source TEXT, mkey TEXT, kind TEXT, tmdb_id INTEGER, data TEXT, fetched REAL,
    manual INTEGER DEFAULT 0, PRIMARY KEY(source, mkey));
CREATE TABLE IF NOT EXISTS plex_meta(source TEXT, channel INTEGER, msg INTEGER, meta TEXT, ep TEXT, PRIMARY KEY(source, channel, msg));
CREATE TABLE IF NOT EXISTS meta_flags(source TEXT, channel INTEGER, msg INTEGER, bl INTEGER, PRIMARY KEY(source, channel, msg));
CREATE TABLE IF NOT EXISTS meta_season(tmdb_id INTEGER, season INTEGER, data TEXT, fetched REAL, PRIMARY KEY(tmdb_id, season));
"""
# 이어보기는 사용자마다 따로 (user_progress). 예전 progress(사용자 구분 없음)는 처음 한 번 MIGRATE_USER 몫으로 옮긴다.
MIGRATE_USER = ""
_migrated = set()


def db():
    os.makedirs(config_store.DATA_DIR, exist_ok=True)
    # timeout: 다른 연결이 쓰는 동안 기다릴 시간. WAL이면 읽기는 쓰기를 기다리지 않는다 (예전엔 뒤에서 채널을 다시 짝짓는
    # 큰 쓰기가 끝날 때까지 목록 읽기가 같이 멈춰서, 홈의 채널 줄들이 한꺼번에 10초씩 걸렸다)
    conn = sqlite3.connect(os.path.join(config_store.DATA_DIR, "telegram.db"), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    path = config_store.DATA_DIR
    if path not in _migrated:
        _migrated.add(path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError as e:
            log.warning("telegram.db를 WAL로 바꾸지 못함: %s", e)
        if MIGRATE_USER and not conn.execute("SELECT 1 FROM user_progress LIMIT 1").fetchone():
            with conn:
                conn.execute("""INSERT OR IGNORE INTO user_progress(source,user,channel,msg,position,duration,watched,updated)
                                SELECT source,?,channel,msg,position,duration,watched,updated FROM progress""",
                             (MIGRATE_USER,))
        if conn.execute("PRAGMA user_version").fetchone()[0] < 2:
            _fix_indexed_text(conn)
            conn.execute("PRAGMA user_version = 2")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 3:
            # 사진도 색인한다 (kind). 예전에 훑은 채널은 사진을 건너뛰었으니 처음부터 다시 훑게 한다
            if "kind" not in {r[1] for r in conn.execute("PRAGMA table_info(videos)")}:
                conn.execute("ALTER TABLE videos ADD COLUMN kind TEXT DEFAULT 'video'")
            with conn:
                conn.execute("DELETE FROM sync_state")
            conn.execute("PRAGMA user_version = 3")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 6:
            # 영상 옆에 올린 포스터 사진 찾기 (예전에 색인한 채널도 한 번. 5: 시간 기준을 늘려, 6: 회차만 같아도)
            for sid, ch in conn.execute("SELECT DISTINCT source, channel FROM videos").fetchall():
                _link_posters(conn, sid, ch)
            conn.execute("PRAGMA user_version = 6")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 7:
            # 자막 파일도 색인한다 -> 예전에 훑은 채널은 자막을 건너뛰었으니 처음부터 다시 훑게
            with conn:
                conn.execute("DELETE FROM sync_state")
            conn.execute("PRAGMA user_version = 7")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 8:
            # 회차 영상을 시리즈로 묶기 (예전에 색인한 채널도 한 번)
            for sid, ch in conn.execute("SELECT DISTINCT source, channel FROM videos").fetchall():
                _link_series(conn, sid, ch)
            conn.execute("PRAGMA user_version = 8")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 9:
            # 회차 인식 규칙이 바뀜 (S102E08 같은 세 자리 시즌) -> 포스터·자막·시리즈를 한 번 다시
            for sid, ch in conn.execute("SELECT DISTINCT source, channel FROM videos").fetchall():
                _link_posters(conn, sid, ch)
                _link_subs(conn, sid, ch)
                _link_series(conn, sid, ch)
            conn.execute("PRAGMA user_version = 9")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 10:
            # 웹툰 압축 파일(zip/cbz)도 색인한다 -> 예전에 훑은 채널은 압축 파일을 건너뛰었으니 처음부터 다시 훑게
            with conn:
                conn.execute("DELETE FROM sync_state")
            conn.execute("PRAGMA user_version = 10")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 11:
            # 특별회차(특별편·외전·번외·후기·공지…)를 작품에 붙이고 회차 목록 맨 뒤로 -> 시리즈를 한 번 다시 묶는다
            if "special" not in {r[1] for r in conn.execute("PRAGMA table_info(series)")}:
                conn.execute("ALTER TABLE series ADD COLUMN special INTEGER DEFAULT 0")
            for sid, ch in conn.execute("SELECT DISTINCT source, channel FROM videos").fetchall():
                _link_series(conn, sid, ch)
            conn.execute("PRAGMA user_version = 11")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 12:
            # 작품 정보 파일(웹툰명.yaml)도 색인한다 -> 예전에 훑은 채널은 그 파일을 건너뛰었으니 처음부터 다시 훑게
            with conn:
                conn.execute("DELETE FROM sync_state")
            conn.execute("PRAGMA user_version = 12")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 13:
            # 작품 이름 다듬기가 바뀜 (해시태그 # / 끝의 작품 ID / "001.zip" 같은 번호 파일 이름) -> 시리즈를 한 번 다시 묶는다
            for sid, ch in conn.execute("SELECT DISTINCT source, channel FROM videos").fetchall():
                _link_series(conn, sid, ch)
            conn.execute("PRAGMA user_version = 13")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 14:
            # PDF / EPUB도 색인한다 -> 예전에 훑은 채널은 그 파일을 건너뛰었으니 처음부터 다시 훑게
            with conn:
                conn.execute("DELETE FROM sync_state")
            conn.execute("PRAGMA user_version = 14")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 15:
            # 음악 파일(mp3·flac…)도 색인한다 -> 예전에 훑은 채널은 그 파일을 건너뛰었으니 처음부터 다시 훑게
            with conn:
                conn.execute("DELETE FROM sync_state")
            conn.execute("PRAGMA user_version = 15")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 16:
            # 같은 회차를 여러 벌 올린 것(dups)을 찾는다 -> 예전에 색인한 채널도 시리즈를 한 번 다시 묶는다
            for sid, ch in conn.execute("SELECT DISTINCT source, channel FROM videos").fetchall():
                _link_series(conn, sid, ch)
            conn.execute("PRAGMA user_version = 16")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 17:
            # mp4 주소만 적은 글도 색인한다 (채널 종류 "영상+mp4 주소") -> 예전에 훑은 채널은 글을 건너뛰었으니 처음부터 다시 훑게
            if "url" not in {r[1] for r in conn.execute("PRAGMA table_info(videos)")}:
                conn.execute("ALTER TABLE videos ADD COLUMN url TEXT DEFAULT ''")
            with conn:
                conn.execute("DELETE FROM sync_state")
            conn.execute("PRAGMA user_version = 17")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 18:
            # mp4 주소 글은 X 영상(video.twimg.com)만 - 그 밖의 주소로 색인한 것은 지운다
            with conn:
                conn.execute("DELETE FROM videos WHERE kind='link' AND lower(url) NOT LIKE 'https://video.twimg.com/%' "
                             "AND lower(url) NOT LIKE 'http://video.twimg.com/%'")
            conn.execute("PRAGMA user_version = 18")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 19:
            # mp4 주소 글도 미리보기(서버가 영상에서 한 장 떠서 저장)를 쓴다
            with conn:
                conn.execute("UPDATE videos SET has_thumb=1 WHERE kind='link'")
            conn.execute("PRAGMA user_version = 19")
    return conn


def _fix_indexed_text(conn):
    """예전에 깨진 채로 색인된 제목/설명/파일명을 한 번 고친다 (fix_text가 생기기 전 색인)."""
    rows = conn.execute("SELECT source, channel, msg, title, caption, file_name FROM videos").fetchall()
    changes = []
    for r in rows:
        new = (fix_text(r["title"]), fix_text(r["caption"]), fix_text(r["file_name"]))
        if new != (r["title"], r["caption"], r["file_name"]):
            changes.append((*new, r["source"], r["channel"], r["msg"]))
    if changes:
        with conn:
            conn.executemany("UPDATE videos SET title=?, caption=?, file_name=? WHERE source=? AND channel=? AND msg=?", changes)
        log.info("텔레그램 색인의 깨진 제목 %d개를 고쳤습니다", len(changes))


def upsert_videos(sid, channel, items):
    if not items:
        return
    with db() as conn:
        conn.executemany(
            """INSERT INTO videos(source,channel,msg,title,caption,file_name,mime,duration,size,width,height,date,has_thumb,kind,url)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(source,channel,msg) DO UPDATE SET title=excluded.title, caption=excluded.caption,
                 file_name=excluded.file_name, mime=excluded.mime, duration=excluded.duration, size=excluded.size,
                 width=excluded.width, height=excluded.height, date=excluded.date, has_thumb=excluded.has_thumb,
                 kind=excluded.kind, url=excluded.url""",
            [(sid, channel, it["msg"], it["title"], it["caption"], it["file_name"], it["mime"], it["duration"],
              it["size"], it["width"], it["height"], it["date"], it["has_thumb"], it.get("kind", "video"), it.get("url", ""))
             for it in items])


# ---------------------------------------------------------------------------
# 포스터 짝짓기: "포스터 사진 -> 그 영상 파일" 순서로 올리는 채널이 많다.
# 영상 바로 앞(또는 뒤) 몇 개 안에, 몇 분 안에 올라온 사진이 같은 작품·회차면 그 영상의 포스터로 본다.
# 포스터가 된 사진은 [전체] 목록에서 빠지고(사진 보기에는 나옴), 영상 카드의 썸네일/상세 포스터로 쓰인다.
# ---------------------------------------------------------------------------
# 텔레그램은 파일을 다 올린 시각을 메시지 시각으로 잡는다 -> 몇 GB짜리 회차는 포스터보다 한참 뒤 시각이 된다.
# 작품 이름/회차가 맞으면 12시간까지, 연도만 맞으면(이름이 다를 때) 30분 안만.
POSTER_WINDOW_SEC = 12 * 3600
POSTER_NEAR_SEC = 30 * 60
POSTER_BEFORE = 4    # 영상 앞쪽으로 볼 메시지 수 (나눠진 조각들 사이에 끼어 있어도 찾게)
POSTER_AFTER = 2     # 영상 뒤에 포스터를 올리는 채널도 있다

_B, _E = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"   # 밑줄(_)도 구분자로 ("이름_S01E04_1080p")
# 시즌은 세 자리도 ("킬러들의_쇼핑몰_S102E08" - 업로더가 시즌 2를 S102로 적음 -> 뒤 두 자리가 시즌)
_EP_RE = re.compile(_B + r"S(\d{1,3})[\s._-]*E(\d{1,4})" + _E + "|" + _B + r"EP?(\d{1,4})" + _E
                    + r"|(\d{1,4})\s*(?:화|회)(?![가-힣A-Za-z0-9])", re.I)
_YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
# 방송일 (예능·드라마 파일 이름에 흔함): 241124 / 20241124 - 달·날이 맞는 것만 (연도 2026·해상도 1080은 아님)
_AIR_RE = re.compile(r"(?<!\d)(?:20)?(\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)")
_CUT_RE = re.compile(_B + r"S\d{1,3}[\s._-]*E\d|" + _B + r"EP?\d{1,4}" + _E + r"|\d{1,4}\s*(?:화|회)(?![가-힣A-Za-z0-9])"
                     r"|(?<!\d)(?:19|20)\d{2}(?!\d)|" + _B + r"\d{3,4}p" + _E + r"|[\[(]"
                     r"|(?<!\d)(?:20)?\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)", re.I)


def air_date(title, file_name=""):
    """제목·파일 이름의 방송일 '2024-11-24' (없으면 ""). '런닝맨.E730.241124.1080p' / '나 혼자 산다 20241122'"""
    for text in (title or "", os.path.splitext(file_name or "")[0]):
        for m in _AIR_RE.finditer(text):
            yy, mm, dd = m.groups()
            if 0 <= int(yy) <= 49:   # 2000~2049년 방송
                return f"20{yy}-{mm}-{dd}"
    return ""


# 이름 앞에 붙은 표시 "(자막) 주홍색 가면.E06…", "[더빙] …", "<한국어> …", "【자막】…" - 떼고 읽는다.
# 숫자뿐인 괄호("(500) Days of Summer")는 이름의 일부라 그대로
_LEAD_TAG_RE = re.compile(r"^\s*(?:[(\[【<〈](?!\s*\d+\s*[)\]】>〉])[^()\[\]【】<>〈〉]{1,20}[)\]】>〉][\s._-]*)+")


def _strip_lead_tags(text):
    """'(자막) 주홍색 가면.E06' -> '주홍색 가면.E06' (다 떼면 아무것도 안 남으면 그대로)"""
    rest = _LEAD_TAG_RE.sub("", text or "")
    return rest if rest.strip() else (text or "")


@functools.lru_cache(maxsize=100000)
def _media_key(title, file_name=""):
    """제목/파일명 -> (작품 이름, 회차, 연도). "로또 1등도 출근합니다.E09.261008.1080p" -> ("로또1등도출근합니다", 9, "")
    앞에 붙은 (자막)·(더빙) 같은 표시는 떼고 읽는다"""
    best = ("", None, "")
    for text in (title or "", os.path.splitext(file_name or "")[0]):
        text = _strip_lead_tags(text)
        text = _PREFIX_RE.sub("", text) or text   # 앞의 방송사·편성 표시 ("tvN 금토드라마 정년이 E12" -> "정년이 E12")
        if not text:
            continue
        m = _EP_RE.search(text)
        ep = int(next(g for g in m.groups()[1:] if g)) if m else None   # S01E09 -> 9 (시즌 번호는 안 봄)
        y = _YEAR_RE.search(text)
        cut = _CUT_RE.search(text)
        name = text[:cut.start()] if cut and cut.start() > 0 else text
        name = re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", name).casefold())
        key = (name, ep, y.group(1) if y else "")
        if not best[0] or (ep is not None and best[1] is None):
            best = (best[0] or key[0], key[1] if key[1] is not None else best[1], best[2] or key[2])
    return best


def _poster_score(img, vid):
    """0이면 짝 아님. 작품 이름이 맞으면 높게(3~4). 이름이 달라도 - 우리말 제목 / 원제 - 회차가 같거나(성난 사람들 S02E03 /
    BEEF_S02E03, 1.5) 연도가 같으면(호프 [2026] / Hope.2026, 1) 낮게 (이 둘은 바로 옆·30분 안일 때만 짝)."""
    (iname, iep, iyear), (vname, vep, vyear) = img, vid
    if iep is not None and vep is not None and iep != vep:
        return 0
    # 비슷한 이름은 숫자가 같을 때만 ("영화2" / "영화3"은 다른 작품)
    if iname and vname and (iname in vname or vname in iname
                            or (re.findall(r"\d+", iname) == re.findall(r"\d+", vname) and _similar(iname, vname) >= 0.6)):
        return 3 + (1 if iep is not None and iep == vep else 0)
    if iep is not None and iep == vep:
        return 1.5
    if iyear and iyear == vyear and iep is None:
        return 1
    return 0


def _similar(a, b):
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b).ratio()


def _ts(date):
    try:
        from datetime import datetime
        return datetime.fromisoformat(date).timestamp()
    except (TypeError, ValueError):
        return None


def _link_posters(conn, sid, channel):
    rows = conn.execute("SELECT msg, kind, title, file_name, date FROM videos WHERE source=? AND channel=? "
                        "AND kind IN ('video','image') ORDER BY msg", (sid, channel)).fetchall()
    keys = [_media_key(r["title"], r["file_name"]) for r in rows]
    times = [_ts(r["date"]) for r in rows]
    links = []
    for i, r in enumerate(rows):
        if r["kind"] != "video":
            continue
        best, best_score = None, 0
        for j in [*range(i - 1, i - 1 - POSTER_BEFORE, -1), *range(i + 1, i + 1 + POSTER_AFTER)]:
            if not 0 <= j < len(rows) or rows[j]["kind"] != "image":
                continue
            gap = abs(times[i] - times[j]) if times[i] is not None and times[j] is not None else 0
            if gap > POSTER_WINDOW_SEC:
                continue
            score = _poster_score(keys[j], keys[i])
            if score < 3 and (abs(i - j) > 2 or gap > POSTER_NEAR_SEC):    # 이름이 다르면 아주 가까울 때만
                continue
            score -= 0.01 * abs(i - j) + (0.005 if j > i else 0)   # 같으면 가깝고 앞에 있는 것
            if score > best_score:
                best, best_score = rows[j]["msg"], score
        if best is not None:
            links.append((sid, channel, r["msg"], best))
    with conn:
        conn.execute("DELETE FROM posters WHERE source=? AND channel=?", (sid, channel))
        conn.executemany("INSERT INTO posters(source,channel,video,image) VALUES(?,?,?,?)", links)
    _log_posters(rows, keys, links, channel)
    return len(links)


def _log_posters(rows, keys, links, channel):
    """짝짓기 결과를 서버 로그에 (짝을 못 찾은 사진 몇 개는 옆 영상 제목과 같이 - 규칙을 고칠 때 보려고)"""
    images = [i for i, r in enumerate(rows) if r["kind"] == "image"]
    videos = sum(r["kind"] == "video" for r in rows)
    if not images or not videos:
        return
    used = {img for *_, img in links}
    log.info("텔레그램 포스터 짝짓기: 채널 %s 영상 %d개 중 %d개에 포스터 (사진 %d개 중 %d개 사용)",
             channel, videos, len(links), len(images), len(used))
    shown = 0
    for i in images:
        if rows[i]["msg"] in used or shown >= 3:
            continue
        near = next((rows[j] for j in (i + 1, i - 1, i + 2) if 0 <= j < len(rows) and rows[j]["kind"] == "video"), None)
        if near is None:
            continue
        shown += 1
        log.info("  짝 없음: 사진 %r %s %s / 옆 영상 %r %s %s", rows[i]["title"][:60], keys[i], rows[i]["date"],
                 near["title"][:60], _media_key(near["title"], near["file_name"]), near["date"])


def link_posters(sid, channel):
    with db() as conn:
        return _link_posters(conn, sid, channel)


# ---------------------------------------------------------------------------
# 자막 짝짓기: 영상 옆에 올린 자막 파일(.srt/.smi/.ass...)을 그 영상의 자막으로.
#  1) 파일 이름이 같으면 (언어 꼬리 .ko/.kor/.en 따위는 빼고) 거리와 상관없이
#  2) 아니면 앞뒤 3개 메시지 안의 영상 중 작품 이름이나 회차가 맞는 것 (포스터 짝짓기와 같은 규칙)
# 영상 하나에 자막 여러 개(한국어/영어)도 된다.
# ---------------------------------------------------------------------------
SUB_NEAR = 3
_SUB_LANG_TAIL = re.compile(r"[._ -](?:ko|kor|korean|kr|en|eng|english|jp|jpn|ja|chs|cht|zh|한글|한국어|영어)$", re.I)


def _stem(name):
    stem = os.path.splitext(name or "")[0].strip()
    return _SUB_LANG_TAIL.sub("", stem).casefold()


def _link_subs(conn, sid, channel):
    rows = conn.execute("SELECT msg, kind, title, file_name FROM videos WHERE source=? AND channel=? "
                        "AND kind IN ('video','subtitle') ORDER BY msg", (sid, channel)).fetchall()
    by_stem = {}
    for r in rows:
        if r["kind"] == "video" and r["file_name"]:
            by_stem.setdefault(_stem(r["file_name"]), r["msg"])
    links = []
    for i, r in enumerate(rows):
        if r["kind"] != "subtitle":
            continue
        video = by_stem.get(_stem(r["file_name"]))
        if video is None:
            key = _media_key(r["title"], r["file_name"])
            best = 0
            for j in range(max(0, i - SUB_NEAR), min(len(rows), i + SUB_NEAR + 1)):
                if rows[j]["kind"] != "video":
                    continue
                score = _poster_score(key, _media_key(rows[j]["title"], rows[j]["file_name"])) - 0.01 * abs(i - j)
                if score >= 1.4 and score > best:
                    video, best = rows[j]["msg"], score
        if video is not None:
            links.append((sid, channel, video, r["msg"]))
    with conn:
        conn.execute("DELETE FROM subs WHERE source=? AND channel=?", (sid, channel))
        conn.executemany("INSERT INTO subs(source,channel,video,sub) VALUES(?,?,?,?)", links)
    return len(links)


def link_subs(sid, channel):
    with db() as conn:
        return _link_subs(conn, sid, channel)


# ---------------------------------------------------------------------------
# 시리즈(회차) 묶기: 같은 채널에서 작품 이름이 같고 회차(S01E09 / E09 / 9화)가 있는 영상이 2편 이상이면 한 시리즈.
# 목록에서는 가장 최근 회차 하나(rep)만 시리즈 카드로 보이고, 누르면 회차 목록. 회차가 끝나면 다음 회차를 이어서.
# ---------------------------------------------------------------------------
_SEASON_RE = re.compile(_B + r"S(\d{1,3})[\s._-]*E\d|시즌\s*(\d{1,2})", re.I)


@functools.lru_cache(maxsize=100000)
def _episode_info(title, file_name):
    """(작품 이름 키, 시즌, 회차) - 회차가 없으면 None"""
    name, ep, _year = _media_key(title, file_name)
    if not name or ep is None:
        return None
    season = 1
    for text in (title or "", file_name or ""):
        m = _SEASON_RE.search(text)
        if m:
            season = int(m.group(1) or m.group(2)) % 100   # S102 -> 2
            break
    return name, season, ep


# 특별회차: 작품 이름 뒤에 이런 말이 붙은 것 ("나 혼자만 레벨업 특별편", "… 외전 3화", "… 후기", "… 휴재 공지").
# 본편 회차 목록 맨 뒤로 보내고, 이어 보기도 본편을 다 본 다음에. 이름 맨 앞에 오면(작품 이름의 일부) 특별회차로 보지 않는다
_SPECIAL_RE = re.compile(r"특별\s*(?:편|회|화|판|호)?|외전|번외|후기|공지|휴재|휴간|스페셜|(?<![A-Za-z])(?:SP|special|extra|side\s*story)(?![A-Za-z])"
                         r"|작가\s*의?\s*말|Q\s*&\s*A", re.I)


@functools.lru_cache(maxsize=100000)
def _special_info(title, file_name):
    """특별회차면 (작품 이름 키, 시즌, 번호 또는 0), 아니면 None"""
    for text in (title or "", os.path.splitext(file_name or "")[0]):
        text = _strip_lead_tags(text)
        m = _SPECIAL_RE.search(text)
        if not m or m.start() == 0:
            continue
        name, _ep, _year = _media_key(text[:m.start()])
        if not name:
            continue
        _n, ep, _y = _media_key(text[m.start():])
        season = 1
        sm = _SEASON_RE.search(text)
        if sm:
            season = int(sm.group(1) or sm.group(2)) % 100
        return name, season, ep or 0
    return None


@functools.lru_cache(maxsize=100000)
def _display_title(text):
    """'로또_1등도_출근합니다_S01E04_1080p' / '로또 1등도 출근합니다 S01E09 [2026]' -> '로또 1등도 출근합니다'"""
    text = os.path.splitext(text or "")[0] if re.search(r"\.(mkv|mp4|avi|ts|mov|webm|m4v|zip|cbz)$", text or "", re.I) else (text or "")
    text = _strip_lead_tags(text.lstrip("#").strip())   # 해시태그로 붙인 이름 ("#천하제일_곤륜객잔_63646168 12화"), 앞의 (자막) 등
    cut = _CUT_RE.search(text)
    head = text[:cut.start()] if cut and cut.start() > 0 else text
    head = re.sub(r"[._]+", " ", head)
    head = re.sub(r"[\s\-]*\(?\d{6,}\)?\s*$", "", head)   # 끝의 작품 ID (63646168)
    return re.sub(r"[\s\-\[(]+$", "", head).strip()


def _link_series(conn, sid, channel):
    rows = conn.execute("SELECT msg, kind, title, file_name, caption FROM videos WHERE source=? AND channel=? "
                        "AND kind IN ('video','book','audio') ORDER BY msg", (sid, channel)).fetchall()
    posters = {p["video"]: p["image"] for p in conn.execute(
        "SELECT video, image FROM posters WHERE source=? AND channel=?", (sid, channel)).fetchall()}
    groups, specials, albums = {}, [], {}
    copies = {}   # (작품 키, 시즌, 회차) -> {올린 벌: [메시지]} - 같은 회차를 두 번 올린 것 찾기 (아래 dups)
    for r in rows:
        if r["kind"] == "audio":   # 음악: 같은 앨범의 곡을 묶는다 (시즌=디스크, 회차=트랙) - 곡 하나뿐인 앨범도
            info = music_info(r["caption"], r["title"])
            key = album_key(info)
            if key:
                albums.setdefault(key, []).append((r, info))
            continue
        prefix = "b:" if r["kind"] == "book" else ""   # 웹툰(압축 파일)은 같은 이름의 영상과 섞이지 않게 키 앞에 "b:"
        sp = _special_info(r["title"], r["file_name"])
        if sp:
            specials.append((prefix + sp[0], r, sp[1], sp[2]))
            continue
        info = _episode_info(r["title"], r["file_name"])
        if info:
            groups.setdefault(prefix + info[0], []).append((r, info[1], info[2]))
            if r["kind"] == "video":
                part = _part_key(r)   # 나눠 올린 조각들은 한 벌
                copies.setdefault(info, {}).setdefault(("p", part[0]) if part else ("m", r["msg"]), []).append(r["msg"])
    # 같은 회차를 여러 벌 올렸으면(다른 파일·다시 올림) 가장 최근 벌만 목록에 - 나머지 벌은 dups에 두고 목록(group)에서 뺀다.
    # 회차가 하나뿐인 작품은 시리즈로 묶이지 않아서 같은 회차 카드가 나란히 두 장 보였다 (시리즈 화면에는 그대로 다 보임)
    dup_rows = []
    for sets in copies.values():
        if len(sets) < 2:
            continue
        newest = max(sets.values(), key=max)
        dup_rows += [(sid, channel, m) for msgs in sets.values() if msgs is not newest for m in msgs]
    links = []
    for key, eps in groups.items():
        if len({(s, e) for _, s, e in eps}) < 2:   # 회차 하나뿐이면 묶지 않는다
            continue
        rep = max(r["msg"] for r, _, _ in eps)
        # 이름은 포스터 사진 제목(띄어쓰기가 살아 있는 경우가 많음) -> 영상 제목 -> 파일 이름 순으로
        title = ""
        for r, _, _ in sorted(eps, key=lambda x: -x[0]["msg"]):
            img = posters.get(r["msg"])
            if img:
                prow = conn.execute("SELECT title FROM videos WHERE source=? AND channel=? AND msg=?", (sid, channel, img)).fetchone()
                title = _display_title(prow["title"]) if prow else ""
                if title:
                    break
        if not title:
            cands = [_display_title(r["title"]) for r, _, _ in eps] + [_display_title(r["file_name"]) for r, _, _ in eps]
            cands = [c for c in cands if c and re.search(r"[^\W\d_]", c)]   # "001" 같은 번호뿐인 파일 이름은 빼고
            title = max(cands, key=lambda c: (c.count(" "), -len(c))) if cands else key
        for r, season, ep in eps:
            links.append((sid, channel, r["msg"], key, title, season, ep, int(r["msg"] == rep), 0))
        # 같은 작품의 특별회차는 본편 뒤에
        for skey, r, season, ep in specials:
            if skey == key:
                links.append((sid, channel, r["msg"], key, title, season, ep, 0, 1))
    for key, tracks in albums.items():
        rep = max(r["msg"] for r, _ in tracks)
        title = next((i["album"] for _, i in sorted(tracks, key=lambda x: -x[0]["msg"]) if i.get("album")), "앨범")
        # 트랙 번호가 없거나 겹치면 올라온 순서 뒤로 (다음 곡 찾기가 (디스크, 트랙)으로 하나씩 나아가게)
        seen = set()
        for n, (r, i) in enumerate(sorted(tracks, key=lambda x: (x[1].get("disc") or 1, x[1].get("track") or 999, x[0]["msg"]))):
            disc, trk = i.get("disc") or 1, i.get("track") or 0
            if not trk or (disc, trk) in seen:
                trk = 1000 + n
            seen.add((disc, trk))
            links.append((sid, channel, r["msg"], key, title, disc, trk, int(r["msg"] == rep), 0))
    with conn:
        conn.execute("DELETE FROM series WHERE source=? AND channel=?", (sid, channel))
        conn.executemany("INSERT INTO series(source,channel,video,skey,title,season,ep,rep,special) VALUES(?,?,?,?,?,?,?,?,?)", links)
        conn.execute("DELETE FROM dups WHERE source=? AND channel=?", (sid, channel))
        conn.executemany("INSERT OR IGNORE INTO dups(source,channel,video) VALUES(?,?,?)", dup_rows)
    return len({x[3] for x in links})


def link_series(sid, channel):
    with db() as conn:
        return _link_series(conn, sid, channel)


def _series_map(conn, sid, rows, user=""):
    """목록의 대표 회차 -> 시리즈 정보 {key, title, count, unwatched}"""
    reps = {(r["channel"], r["msg"]) for r in rows if r["kind"] in ("video", "book", "audio")}
    if not reps:
        return {}
    chans = {c for c, _ in reps}
    marks = ",".join("?" * len(chans))
    srows = conn.execute(f"SELECT s.channel, s.video, s.skey, s.title, s.rep, v.has_thumb FROM series s LEFT JOIN videos v "
                         f"ON v.source=s.source AND v.channel=s.channel AND v.msg=s.video WHERE s.source=? AND s.channel IN ({marks})",
                         [sid, *chans]).fetchall()
    keys = {(s["channel"], s["skey"]) for s in srows if s["rep"] and (s["channel"], s["video"]) in reps}
    if not keys:
        return {}
    watched = {(p["channel"], p["msg"]) for p in conn.execute(
        "SELECT channel, msg FROM user_progress WHERE source=? AND user=? AND watched=1", (sid, user)).fetchall()}
    info = {}
    for s in srows:
        k = (s["channel"], s["skey"])
        if k not in keys:
            continue
        d = info.setdefault(k, {"key": s["skey"], "title": s["title"], "count": 0, "unwatched": 0, "rep": None})
        d["count"] += 1
        d["unwatched"] += (s["channel"], s["video"]) not in watched
        if s["rep"]:
            d["rep"] = s["video"]
        if s["has_thumb"] and s["video"] > d.get("cover", 0):
            d["cover"] = s["video"]   # 대표 회차에 그림이 없을 때 카드에 쓸 회차 (웹툰은 한 번 열어 본 회차만 그림이 있음)
    plex = _plex_posters(conn, sid, [(s["channel"], s["video"]) for s in srows if (s["channel"], s["skey"]) in keys])
    for s in srows:
        k = (s["channel"], s["skey"])
        if k in info and (s["channel"], s["video"]) in plex and s["video"] >= info[k].get("_pv", 0):
            info[k]["plex_poster"], info[k]["_pv"] = plex[(s["channel"], s["video"])], s["video"]
    for (c, k), d in info.items():   # 앨범: 아티스트·연도 (대표 곡의 캡션)
        if k.startswith("m:") and d.get("rep"):
            r = conn.execute("SELECT caption, title FROM videos WHERE source=? AND channel=? AND msg=?", (sid, c, d["rep"])).fetchone()
            mi = music_info(r["caption"], r["title"]) if r else {}
            d["album"] = {"artist": mi.get("album_artist") or mi.get("artist") or "", "year": mi.get("year") or "",
                          "genre": mi.get("genre") or ""}
    metas = {c: _meta_names(conn, sid, c) for c in {c for c, _k in info if not _k.startswith("m:")}}
    for (c, k), d in info.items():
        m = _match_meta(metas[c], k) if metas.get(c) else None
        if m:
            d["meta"] = m   # 작품 정보 파일(웹툰명.yaml)이 있음 -> 카드 그림은 그 표지로 (/series-cover)
    return {(c, d["rep"]): {k: v for k, v in d.items() if k not in ("rep", "_pv")} for (c, _), d in info.items()}


def series_episodes(sid, channel, key, user=""):
    """시리즈의 회차들 (시즌, 회차 순, 특별회차는 맨 뒤). 없으면 None"""
    with db() as conn:
        srows = conn.execute("SELECT video, title, season, ep, special FROM series WHERE source=? AND channel=? AND skey=? "
                             "ORDER BY special, season, ep, video", (sid, channel, key)).fetchall()
        if not srows:
            return None
        rows = {r["msg"]: r for r in conn.execute(
            f"SELECT * FROM videos WHERE source=? AND channel=? AND msg IN ({','.join('?' * len(srows))})",
            [sid, channel, *[s["video"] for s in srows]]).fetchall()}
        vids = list(rows.values())
        prog, posters = _progress_map(conn, sid, vids, user), _poster_map(conn, sid, vids)
    eps = [{**_row(rows[s["video"]], prog, posters), "season": s["season"], "ep": s["ep"], "special": bool(s["special"])}
           for s in srows if s["video"] in rows]
    with db() as conn:   # 한 회차를 나눠 올린 것("… E24 (1/2)", "… (2/2)")은 회차 하나로 (첫 조각, 길이·크기는 합쳐서)
        _merge_parts(conn, sid, eps)
    return {"key": key, "title": srows[0]["title"], "channel": channel, "episodes": eps}


def series_of(sid, channel, msg):
    """이 영상이 시리즈의 회차면 {key, title, season, ep, next: {msg, title} 또는 None}"""
    with db() as conn:
        me = conn.execute("SELECT skey, title, season, ep, special FROM series WHERE source=? AND channel=? AND video=?",
                          (sid, channel, msg)).fetchone()
        if not me:
            return None
        # 순서: 본편(시즌, 회차) 다음 특별회차. 본편은 같은 회차를 두 번 올린 것을 건너뛰고, 특별회차는 번호가 없을 수 있어 메시지 순으로
        order = "(s.special, s.season, s.ep, CASE WHEN s.special THEN s.video ELSE 0 END)"
        mine = (me["special"], me["season"], me["ep"], int(msg) if me["special"] else 0)
        base = ("SELECT s.video, v.title FROM series s JOIN videos v ON v.source=s.source AND v.channel=s.channel AND v.msg=s.video "
                "WHERE s.source=? AND s.channel=? AND s.skey=? AND ")
        nxt = conn.execute(base + f"{order} > (?, ?, ?, ?) ORDER BY s.special, s.season, s.ep, s.video LIMIT 1",
                           (sid, channel, me["skey"], *mine)).fetchone()
        prv = conn.execute(base + f"{order} < (?, ?, ?, ?) ORDER BY s.special DESC, s.season DESC, s.ep DESC, s.video DESC LIMIT 1",
                           (sid, channel, me["skey"], *mine)).fetchone()
    return {"key": me["skey"], "title": me["title"], "season": me["season"], "ep": me["ep"], "special": bool(me["special"]),
            "next": {"msg": nxt["video"], "title": nxt["title"]} if nxt else None,
            "prev": {"msg": prv["video"], "title": prv["title"]} if prv else None}


# ---------------------------------------------------------------------------
# BL·GL 작품 숨기기 (설정 > 공통). 작품 정보 파일(웹툰명.yaml)의 장르·태그, 또는 회차의 제목·캡션·파일 이름에
# BL / GL 표시(#BL, [GL], 보이즈러브 …)가 있으면 그 작품 전체를 웹툰 목록·검색·홈·이어보기에서 뺀다.
# ---------------------------------------------------------------------------
HIDE_BL = False   # server.py가 설정에서 읽어 맞춘다
_BL_WORDS = {"bl", "gl", "보이즈러브", "걸즈러브", "백합", "비엘", "지엘", "boyslove", "girlslove", "yaoi", "yuri",
             "shounenai", "shoujoai", "shonenai", "shojoai"}
_BL_TEXT_RE = re.compile(r"(?<![A-Za-z0-9])(?:BL|GL)(?![A-Za-z0-9])|보이즈\s*러브|걸즈\s*러브|[#\[(]백합")


def is_bl_text(*texts):
    return any(t and _BL_TEXT_RE.search(t) for t in texts)


def is_bl_meta(meta):
    """작품 정보(parse_meta 결과)의 장르·태그에 BL/GL이 있나"""
    for x in [*(meta.get("genres") or []), *(meta.get("tags") or [])]:
        for part in re.split(r"[/,·|&]", str(x)):
            if re.sub(r"[\s'’_.\-]", "", part).casefold() in _BL_WORDS:
                return True
    return False


def set_meta_flag(sid, channel, msg, bl):
    with db() as conn:
        conn.execute("INSERT OR REPLACE INTO meta_flags(source,channel,msg,bl) VALUES(?,?,?,?)", (sid, int(channel), int(msg), int(bl)))


def meta_flags_pending(sid, channels):
    """아직 장르를 보지 않은 작품 정보 파일들 [(채널, 메시지)]"""
    if not channels:
        return []
    with db() as conn:
        return [(r[0], r[1]) for r in conn.execute(
            f"SELECT v.channel, v.msg FROM videos v WHERE v.source=? AND v.kind='meta' AND v.channel IN ({','.join('?' * len(channels))}) "
            "AND NOT EXISTS (SELECT 1 FROM meta_flags f WHERE f.source=v.source AND f.channel=v.channel AND f.msg=v.msg)",
            [sid, *channels]).fetchall()]


def _bl_checker(conn, sid, channels):
    """(채널, 메시지, 제목, 캡션, 파일 이름) -> 숨길 웹툰 회차인가. 작품(시리즈) 단위로: 회차 하나라도 표시가 있거나
    작품 정보 파일이 BL/GL이면 그 작품의 모든 회차"""
    hidden_msgs, in_series, bl_metas = set(), set(), {}
    for c in channels:
        flagged = {r[0] for r in conn.execute("SELECT msg FROM meta_flags WHERE source=? AND channel=? AND bl=1", (sid, c))}
        if flagged:
            bl_metas[c] = [(m, names) for m, names in _meta_names(conn, sid, c) if m in flagged]
        srows = conn.execute("SELECT s.skey, s.video, v.title, v.caption, v.file_name FROM series s JOIN videos v ON v.source=s.source "
                             "AND v.channel=s.channel AND v.msg=s.video WHERE s.source=? AND s.channel=? AND v.kind='book'", (sid, c)).fetchall()
        if not srows:
            continue
        keys = {r["skey"] for r in srows if is_bl_text(r["title"], r["caption"], r["file_name"])}
        if c in bl_metas:
            keys |= {k for k in {r["skey"] for r in srows} - keys if _match_meta(bl_metas[c], k)}
        hidden_msgs |= {(c, r["video"]) for r in srows if r["skey"] in keys}
        in_series |= {(c, r["video"]) for r in srows}

    def check(channel, msg, title, caption, file_name):
        if (channel, msg) in hidden_msgs or is_bl_text(title, caption, file_name):
            return True
        if channel in bl_metas and (channel, msg) not in in_series:   # 묶이지 않은 단편: 그 이름의 작품 정보 파일
            info = _episode_info(title, file_name)
            key = info[0] if info else _media_key(title or "")[0]
            return bool(key and _match_meta(bl_metas[channel], "b:" + key))
        return False
    return check


_BL_CACHE = {}   # (소스, 채널들) -> (표시, 만든 때, check) - 목록 요청마다 채널의 모든 웹툰 회차를 다시 보지 않게
BL_CACHE_TTL = 300


def _bl_function(conn, sid, channels):
    chans = tuple(sorted(int(c) for c in channels))
    marks = ",".join("?" * len(chans))
    sig = tuple(conn.execute(
        f"SELECT (SELECT COUNT(*) FROM series WHERE source=? AND channel IN ({marks})), "
        f"(SELECT COUNT(*) FROM meta_flags WHERE source=? AND channel IN ({marks}) AND bl=1), "
        f"(SELECT MAX(msg) FROM videos WHERE source=? AND channel IN ({marks}))", [sid, *chans] * 3).fetchone()) if chans else ()
    ck = (config_store.DATA_DIR, sid, chans)
    hit = _BL_CACHE.get(ck)
    if hit and hit[0] == sig and time.time() - hit[1] < BL_CACHE_TTL:
        check = hit[2]
    else:
        check = _bl_checker(conn, sid, channels)
        if len(_BL_CACHE) > 50:
            _BL_CACHE.clear()
        _BL_CACHE[ck] = (sig, time.time(), check)
    conn.create_function("ymp_bl", 5, lambda *a: 1 if check(*a) else 0, deterministic=True)


_ID_TAIL_RE = re.compile(r"\d{6,}$")   # 이름 키 끝의 작품 ID ("천하제일곤륜객잔63646168")


def series_meta_file(sid, channel, key):
    """작품(시리즈 키)과 이름이 같은 작품 정보 파일(웹툰명.yaml)의 메시지 번호 - 여러 개면 가장 최근 것. 없으면 None.
    파일 이름은 작품 ID를 뺀 이름("천하제일 곤륜객잔.yaml"), 캡션 첫 줄은 회차와 같은 해시태그("#천하제일_곤륜객잔_63646168")
    라서 둘 다 보고, 끝의 작품 ID는 있든 없든 같은 작품으로 본다"""
    with db() as conn:
        return _match_meta(_meta_names(conn, sid, channel), key)


def _meta_names(conn, sid, channel):
    """채널의 작품 정보 파일들 [(메시지, {이름 키...})] (최근 것 먼저)"""
    rows = conn.execute("SELECT msg, title, caption, file_name FROM videos WHERE source=? AND channel=? AND kind='meta' ORDER BY msg DESC",
                        (sid, channel)).fetchall()
    out = []
    for r in rows:
        texts = [os.path.splitext(r["file_name"] or "")[0], r["title"] or ""]
        texts += re.findall(r"#(\S+)", r["caption"] or "")[:3]          # 캡션의 해시태그
        out.append((r["msg"], {n for n in (_media_key(t)[0] for t in texts) if n}))
    return out


def _match_meta(metas, key):
    name = key[2:] if key.startswith("b:") else key
    want = {name, _ID_TAIL_RE.sub("", name)}
    exact = loose = None
    for msg, names in metas:
        for n in names:
            if n == name:
                exact = exact or msg
            elif n in want or _ID_TAIL_RE.sub("", n) in want:
                loose = loose or msg
    return exact or loose


_META_KEYS = {   # 파일마다 이름이 달라서 흔한 이름들을 모아 본다 (소문자, 띄어쓰기·_·- 무시)
    "title": ("title", "name", "localizedname", "seriesname", "series", "제목", "작품명", "작품", "웹툰명"),
    "authors": ("author", "authors", "writer", "writers", "personwriters", "artist", "artists", "illustrator",
                "penciller", "pencillers", "personpenciller", "작가", "글", "그림", "글그림", "저자"),
    "summary": ("summary", "description", "desc", "synopsis", "overview", "story", "줄거리", "소개", "작품소개", "설명"),
    "genres": ("genre", "genres", "category", "장르"),
    "tags": ("tag", "tags", "keyword", "keywords", "태그", "키워드"),
    "status": ("status", "state", "publicationstatus", "상태", "연재상태", "완결"),
    "platform": ("platform", "publisher", "publishers", "personpublisher", "site", "service", "연재처", "플랫폼", "출판사"),
    "day": ("day", "days", "weekday", "요일", "연재요일"),
    "age": ("age", "rating", "agerating", "연령", "등급", "연령등급", "이용가"),
    "cover": ("cover", "coverimage", "coverurl", "posterurl", "poster", "thumbnail", "thumb", "image", "표지", "썸네일"),
    "url": ("url", "link", "links", "weblink", "weblinks", "homepage", "링크", "주소"),
    "year": ("releasedate", "year", "releaseyear", "started", "start", "연재시작", "연도"),
    "language": ("language", "lang", "언어"),
}
# 보여 주지 않는 키 (다운로더 내부 정보 등)
_META_SKIP = {"action", "files", "score", "code", "month", "collections", "personcharacter", "personlocation", "personteam"}
# Kavita 숫자 코드
_KAVITA_STATUS = {"0": "연재중", "1": "휴재", "2": "완결", "3": "연재 중단", "4": "완결"}
_KAVITA_AGE = {"2": "유아", "3": "전체 이용가", "4": "전체 이용가", "5": "10세 이상", "6": "12세 이상", "7": "전체 이용가",
               "8": "15세 이상", "9": "15세 이상", "10": "17세 이상", "11": "17세 이상", "12": "18세 이상", "13": "18세 이상",
               "14": "18세 이상"}
_STATUS_WORDS = {"ongoing": "연재중", "hiatus": "휴재", "completed": "완결", "complete": "완결", "ended": "완결",
                 "cancelled": "연재 중단", "canceled": "연재 중단"}
_LANGS = {"ko": "한국어", "kr": "한국어", "en": "영어", "ja": "일본어", "jp": "일본어", "zh": "중국어"}


def _norm_key(k):
    return re.sub(r"[\s_\-]+", "", str(k)).casefold()


def _mini_yaml(text):
    """PyYAML이 없을 때: "키: 값" / 다음 줄들의 "- 항목" 목록 / 여러 줄 값(| >)만 읽는 작은 파서"""
    out, key, block = {}, None, None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if block is not None and (raw.startswith((" ", "\t")) or not line.strip()):
            out[key] = (out[key] + "\n" if out[key] else "") + line.strip()
            continue
        block = None
        m = re.match(r"^\s*-\s*(.*)$", line)
        if m and key is not None:
            if not isinstance(out.get(key), list):
                out[key] = [] if out.get(key) in ("", None) else [out[key]]
            out[key].append(m.group(1).strip().strip("'\""))
            continue
        m = re.match(r"^([^:#][^:]*):\s*(.*)$", line)
        if m:
            key, val = m.group(1).strip().strip("'\""), m.group(2).strip()
            if val in ("|", ">", "|-", ">-"):
                out[key], block = "", key
            elif val.startswith("[") and val.endswith("]"):
                out[key] = [v.strip().strip("'\"") for v in val[1:-1].split(",") if v.strip()]
            else:
                out[key] = val.strip("'\"")
    return out


def parse_meta(data):
    """작품 정보 파일 내용 -> {title, authors[], summary, genres[], tags[], status, platform, day, age, cover, url, year,
    language, extra[[키, 값]]}.
    평평한 "키: 값" 모양 말고도, 웹툰 다운로더가 만드는 모양 {meta: {Kavita 정보}, search: [{검색 결과}], files: {...}}도 읽는다
    (meta를 먼저, 빈 칸은 search로 채움. files의 첫 회차 표지(base64)는 표지 주소가 없을 때 표지로)"""
    text = data.decode("utf-8-sig", "replace") if isinstance(data, bytes) else str(data)
    try:
        import yaml
        raw = yaml.safe_load(text)
    except ImportError:
        raw = _mini_yaml(text)
    except Exception as e:
        raise TgError(f"작품 정보 파일(YAML)을 읽지 못했습니다: {e}") from e
    if isinstance(raw, list) and raw and isinstance(raw[0], dict):
        raw = raw[0]
    if not isinstance(raw, dict) or not raw:
        raise TgError("작품 정보 파일(YAML)이 '키: 값' 모양이 아닙니다.")
    sources, files = [], None
    if isinstance(raw.get("meta"), dict) or isinstance(raw.get("search"), (list, dict)):
        if isinstance(raw.get("meta"), dict):
            sources.append(raw["meta"])
        srch = raw.get("search")
        if isinstance(srch, list):
            sources += [x for x in srch[:1] if isinstance(x, dict)]
        elif isinstance(srch, dict):
            sources.append(srch)
        files = raw.get("files") if isinstance(raw.get("files"), dict) else None
    else:
        sources.append(raw)
    lookup = {}
    for field, names in _META_KEYS.items():
        for n in names:
            lookup.setdefault(_norm_key(n), field)

    def as_list(v):
        if isinstance(v, (list, tuple)):
            return [str(x).strip() for x in v if str(x).strip()]
        if isinstance(v, dict):
            return [f"{k}: {x}" for k, x in v.items()]
        return [x.strip() for x in re.split(r"[,/·]", str(v)) if x.strip()] if v not in (None, "") else []

    def as_text(v):
        return ", ".join(as_list(v)) if isinstance(v, (list, tuple, dict)) else str(v).strip()

    out, extra_keys = {"extra": []}, set()
    for src in sources:
        for k, v in src.items():
            nk = _norm_key(k)
            if v in (None, "", [], {}) or str(v).strip() == "" or nk in _META_SKIP:
                continue
            field = lookup.get(nk)
            if field == "day" and re.fullmatch(r"\d{1,2}", str(v).strip()):
                continue   # Kavita의 "Day: 02"는 연재 요일이 아니라 날짜
            if field in ("authors", "genres", "tags"):
                cur = out.setdefault(field, [])
                cur += [x for x in as_list(v) if x not in cur]
            elif field and field not in out:
                out[field] = as_text(v)
            elif not field and nk not in extra_keys and len(out["extra"]) < 20 and not isinstance(v, (list, dict)):
                extra_keys.add(nk)
                out["extra"].append([str(k)[:40], as_text(v)[:500]])
    # 숫자 코드·형식 다듬기
    st = out.get("status", "")
    out["status"] = _KAVITA_STATUS.get(st, _STATUS_WORDS.get(st.casefold(), st)) if st else ""
    if out.get("age"):
        out["age"] = _KAVITA_AGE.get(out["age"], "" if out["age"] in ("0", "1", "-1") else out["age"])
    yr = out.get("year", "")
    if re.fullmatch(r"\d{8}", yr):
        out["year"] = f"{yr[:4]}-{yr[4:6]}-{yr[6:]}"
    if out.get("language"):
        out["language"] = _LANGS.get(out["language"].casefold(), out["language"])
    if out.get("cover") and not re.match(r"^https?://", out["cover"]):
        out.pop("cover")   # 주소가 아니면 (파일 이름 등) 쓰지 않는다
    if not out.get("cover") and files:
        # 첫 회차 표지가 base64로 들어 있으면 (다른 회차는 "FIRST" 같은 표시)
        for _name, info in sorted(files.items()):
            b64 = info.get("cover") if isinstance(info, dict) else None
            if isinstance(b64, str) and 200 < len(b64) < 8_000_000 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", b64):
                kind = "png" if b64.startswith("iVBOR") else "webp" if b64.startswith("UklGR") else "jpeg"
                out["cover"] = f"data:image/{kind};base64," + re.sub(r"\s+", "", b64)
                break
    if out.get("url") and not re.match(r"^https?://", out["url"]):
        out["extra"].append(["주소", out.pop("url")])
    out = {k: v for k, v in out.items() if v not in ("", None) or k == "extra"}
    out["summary"] = re.sub(r"\n[ \t]*(?:\n[ \t]*){2,}", "\n\n", str(out.get("summary") or "").strip())[:5000]   # 빈 줄 여러 개 -> 하나
    if not out.get("day"):
        # 줄거리 첫머리의 "[매주 일요일 연재]" 같은 안내에서 연재 요일
        m = re.search(r"매주\s*((?:[월화수목금토일](?:요일)?[,·\s]*)+)", out["summary"][:200])
        if m:
            out["day"] = m.group(1).strip(" ,·")
    return out


# ---------------------------------------------------------------------------
# 작품 정보(TMDB) - 무엇을 찾을지 정하고, 찾은 결과를 저장한다 (tmdb.py가 실제 검색).
# mkey: 시리즈/회차 영상은 "tv:{작품 이름 키}", 그 밖의 영상은 "movie:{이름 키}:{연도}". 같은 소스 안에서 채널끼리 같이 쓴다.
# ---------------------------------------------------------------------------
def meta_target(sid, channel, msg=None, series_key=None):
    """{mkey, kind, titles[], year, season, ep} - 찾을 이름은 우리말 포스터 제목을 먼저"""
    with db() as conn:
        if series_key is not None:
            s = conn.execute("SELECT title FROM series WHERE source=? AND channel=? AND skey=? LIMIT 1",
                             (sid, channel, series_key)).fetchone()
            if not s:
                return None
            return {"mkey": f"tv:{series_key}", "kind": "tv", "titles": search_titles([s["title"]]), "year": "", "season": None, "ep": None}
        r = conn.execute("SELECT * FROM videos WHERE source=? AND channel=? AND msg=?", (sid, channel, msg)).fetchone()
        if not r or r["kind"] != "video":
            return None
        srow = conn.execute("SELECT skey, title, season, ep FROM series WHERE source=? AND channel=? AND video=?",
                            (sid, channel, msg)).fetchone()
        prow = conn.execute("SELECT v.title FROM posters p JOIN videos v ON v.source=p.source AND v.channel=p.channel "
                            "AND v.msg=p.image WHERE p.source=? AND p.channel=? AND p.video=?", (sid, channel, msg)).fetchone()
    poster_title = _display_title(prow["title"]) if prow else ""
    if srow:
        return {"mkey": f"tv:{srow['skey']}", "kind": "tv", "titles": search_titles([srow["title"], poster_title]),
                "year": "", "season": srow["season"], "ep": srow["ep"], "pic": bool(prow), "aired": air_date(r["title"], r["file_name"])}
    t = meta_target_for(r["title"], r["file_name"], poster_title)
    return t and {**t, "pic": bool(prow)}


# 이름 앞의 방송사·편성 표시 ("KBS2 ", "tvN 금토드라마 ", "MBC 일일드라마 ") - 대괄호로 싼 것([KBS2])은 아래 첫 줄이 뗀다
_BROADCASTERS = r"KBS\s?[12]?|MBC(?:\s?every1)?|SBS(?:\s?(?:Plus|funE))?|EBS\s?[12]?|tvN|JTBC|MBN|ENA|OCN|Mnet|TV조선|TVCHOSUN|채널\s?A|Channel\s?A|" \
                r"쿠팡플레이|티빙|TVING|넷플릭스|Netflix|웨이브|wavve|디즈니\+?|Disney\+?"
# 편성 표시는 요일·때가 붙은 것만 ("금토드라마", "일일 드라마") - "드라마 스페셜"처럼 이름의 일부인 맨 '드라마'는 그대로
_SLOTS = r"(?:월화|수목|금토|토일|일일|주말|아침|저녁)\s*(?:드라마|미니시리즈|특별기획|예능)|미니시리즈|특별기획"
_PREFIX_RE = re.compile(r"^\s*(?:(?:" + _BROADCASTERS + r")(?![A-Za-z0-9가-힣])[\s._-]*)?(?:" + _SLOTS + r"[\s._-]+)?", re.I)
_SEARCH_JUNK = [
    re.compile(r"<[^<>]*>|【[^【】]*】|\[[^\[\]]*\]|\((?:19|20)\d{2}\)"),              # <한국어/더빙>, [2023], (2018)
    _PREFIX_RE,                                                                                 # KBS2 금토드라마 …
    re.compile(r"(?<!\d)(?:20)?\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)"),         # 방송일 241124
    re.compile(r"(?<![가-힣0-9])\d부\s*$"),                                                     # 예능 1부·2부
    re.compile(r"(?<![A-Za-z0-9])(?:[FU]?HD|SD|[48]K|\d{3,4}p|x26[45]|HEVC|WEB-?DL|WEB-?Rip|BluRay|HDR|"
               r"SPE?\d*|\d{1,3}m)(?![A-Za-z0-9])", re.I),                                   # 화질·특별편·분 (FHD, SPE03, 8m)
    re.compile(r"(?:시즌|Season)\s*\d+|(?<![A-Za-z0-9])S\d{1,2}(?![A-Za-z0-9])", re.I),          # 신병 시즌 3
    re.compile(r"_?등급\s*고지|(?<![가-힣])(?:우리말|한국어|한글)?\s*(?:더빙|자막)(?:판)?(?![가-힣])"),  # 등급고지, 더빙
]


def search_title(text):
    """TMDB에 물어볼 검색어 - 화질·조각 번호·시즌·부제·기호 등을 뺀 이름 ('THE NONSENSE FHD 0000' -> 'THE NONSENSE').
    작품 키(mkey)는 그대로 두고 검색어만 다듬는다 (이미 찾아 둔 정보를 다시 찾지 않게)"""
    t = str(text or "")
    if "~" in t and t.split("~", 1)[0].strip():
        t = t.split("~", 1)[0]                                          # 킨시쵸 파라다이스 ~시부야 ↔ 킨시쵸~
    for rx in _SEARCH_JUNK:
        t = rx.sub(" ", t)
    t = "".join(c if unicodedata.category(c)[0] not in "SC" or c in "&+'" else " " for c in t)   # 이모지·화살표
    t = re.sub(r"(?<=[가-힣])-(?=[가-힣])", " ", t)                       # 고독한미식가-더무비
    t = re.sub(r"\s+0\d{0,3}$", "", re.sub(r"[_\s]+", " ", t).strip())   # 끝의 조각 번호 0000·0 ('보스 베이비 2'의 2는 그대로)
    return re.sub(r"^[\s\-:·,.]+|[\s\-:·,.]+$", "", t)


def search_titles(titles):
    """찾을 이름들 -> 다듬은 검색어 먼저, 그다음 원래 이름 (겹치는 것 빼고)"""
    out = []
    for t in titles:
        for v in (search_title(t), t):
            if v and len(v) > 1 and v not in out:
                out.append(v)
    return out


def meta_target_for(title, file_name, poster_title=""):
    """제목·파일 이름만으로 찾을 것 (색인에 아직 없는 방금 올린 영상 - 자동 올리기가 TMDB 정보를 미리 찾을 때)"""
    name, ep, year = _media_key(title, file_name)
    titles = search_titles([poster_title, _display_title(title), _display_title(file_name)])
    if not name:
        return None
    aired = air_date(title, file_name)
    info = _episode_info(title, file_name)
    if info:
        return {"mkey": f"tv:{info[0]}", "kind": "tv", "titles": titles, "year": "", "season": info[1], "ep": info[2], "aired": aired}
    if aired:   # 회차 번호 없이 방송일만 있는 예능 ("런닝맨 241124") - TV 작품으로, 회차는 방송일로 맞춘다
        return {"mkey": f"tv:{name}", "kind": "tv", "titles": titles, "year": "", "season": None, "ep": None, "aired": aired}
    return {"mkey": f"movie:{name}:{year}", "kind": "movie", "titles": titles, "year": year, "season": None, "ep": None, "aired": ""}


def channel_sig(sid, channel):
    """채널 영상의 모양 (영상 수, 마지막 메시지) - 바뀌었는지 볼 때"""
    with db() as conn:
        r = conn.execute("SELECT COUNT(*), COALESCE(MAX(msg), 0) FROM videos WHERE source=? AND channel=? AND kind='video'",
                         (sid, int(channel))).fetchone()
    return (int(r[0]), int(r[1]))


def tmdb_targets(sid, channel):
    """이 채널 영상들의 찾을 작품 (TMDB) - 같은 작품(드라마 회차들)은 하나로. Plex 정보가 붙은 영상은 뺀다.
    [{mkey, kind, titles, year, have(찾아 둔 정보가 있나), fetched, manual, pic(채널에 올린 그림이 있나)}] - 그림 없는 것 먼저"""
    with db() as conn:
        msgs = [r["msg"] for r in conn.execute(
            "SELECT v.msg FROM videos v LEFT JOIN plex_meta p ON p.source=v.source AND p.channel=v.channel AND p.msg=v.msg "
            "WHERE v.source=? AND v.channel=? AND v.kind='video' AND p.msg IS NULL ORDER BY v.msg DESC", (sid, channel)).fetchall()]
    out = {}
    for msg in msgs:
        t = meta_target(sid, channel, msg=msg)
        if t and t["mkey"] not in out:
            out[t["mkey"]] = t
        elif t and t.get("pic"):
            out[t["mkey"]]["pic"] = True
    if out:
        with db() as conn:
            for mk in list(out):
                hit = conn.execute("SELECT data, fetched, manual FROM meta WHERE source=? AND mkey=?", (sid, mk)).fetchone()
                try:
                    poster = bool(hit and hit["data"] and (json.loads(hit["data"]) or {}).get("poster"))
                except ValueError:
                    poster = False
                out[mk].update(have=bool(hit and hit["data"]), poster=poster, fetched=(hit["fetched"] if hit else 0) or 0,
                               manual=bool(hit and hit["manual"]))
    # 채널에 올린 그림도 없는(썸네일뿐인) 작품을 먼저 - 그다음은 최근 영상 순서 그대로
    return sorted(({**t, "have": t.get("have", False), "poster": t.get("poster", False), "fetched": t.get("fetched", 0),
                    "manual": t.get("manual", False), "pic": t.get("pic", False)} for t in out.values()), key=lambda t: t["pic"])


_EP_CACHE = {}   # (소스, 채널) -> (영상 수, 마지막 메시지, {(작품 키, 시즌, 회차): 제목})


def channel_episode(sid, channel, name_key, season, ep):
    """이 채널에 같은 작품·시즌·회차 영상이 이미 있으면 그 제목 (없으면 "") - 자동 올리기의 회차 중복 막기.
    태그(ST/SW)·확장자(mp4/mkv)·해상도와 상관없이 파일 이름에서 읽은 작품 이름 키·시즌·회차로 본다 (특별회차는 빼고)"""
    if not name_key or ep is None:
        return ""
    key = (sid, int(channel))
    with db() as conn:
        n, last = conn.execute("SELECT COUNT(*), COALESCE(MAX(msg), 0) FROM videos WHERE source=? AND channel=? AND kind='video'",
                               key).fetchone()
        hit = _EP_CACHE.get(key)
        if not hit or hit[0] != n or hit[1] != last:
            eps = {}
            for r in conn.execute("SELECT title, file_name FROM videos WHERE source=? AND channel=? AND kind='video' ORDER BY msg",
                                  key):
                if _special_info(r["title"], r["file_name"]):
                    continue
                info = _episode_info(r["title"], r["file_name"])
                if info:
                    eps.setdefault(info, r["title"] or r["file_name"])
            hit = _EP_CACHE[key] = (n, last, eps)
    return hit[2].get((name_key, int(season or 1), int(ep)), "")


async def refresh_channel(tg, channel):
    """자동 올리기의 중복 확인 직전: 채널에 새로 올라온 것을 색인에 바로 받는다 (다른 규칙·다른 프로그램·직접 올린 것도
    channel_episode / channel_file이 보게). 예전엔 이 함수가 없어 몇 분 묵은 색인으로 확인해서 같은 회차가 두 번 올라갔다"""
    await tg.sync_latest(int(channel), force=True)


def file_stem_key(file_name):
    """같은 파일 이름 비교용: 확장자·나눈 조각 꼬리(_0000)를 떼고 대소문자 무시 - "Show.S01E01.mkv"와 "Show.S01E01_0000.mp4"는 같다"""
    stem = os.path.splitext(os.path.basename(str(file_name or "")))[0]
    return re.sub(r"_\d{4}$", "", stem).casefold()


_FILE_CACHE = {}


def channel_file(sid, channel, file_name):
    """이 채널에 같은 이름(확장자·조각 꼬리 무시)의 영상이 이미 있으면 그 제목 (없으면 "") - 자동 올리기의 중복 막기"""
    want = file_stem_key(file_name)
    if not want:
        return ""
    key = (sid, int(channel))
    with db() as conn:
        n, last = conn.execute("SELECT COUNT(*), COALESCE(MAX(msg), 0) FROM videos WHERE source=? AND channel=? AND kind='video'",
                               key).fetchone()
        hit = _FILE_CACHE.get(key)
        if not hit or hit[0] != n or hit[1] != last:
            names = {}
            for r in conn.execute("SELECT title, file_name FROM videos WHERE source=? AND channel=? AND kind='video' ORDER BY msg", key):
                k = file_stem_key(r["file_name"])
                if k:
                    names.setdefault(k, r["title"] or r["file_name"])
            hit = _FILE_CACHE[key] = (n, last, names)
    return hit[2].get(want, "")


# ---------------------------------------------------------------------------
# Plex 작품 정보 - Plex -> 텔레그램 자동 올리기(plex_to_tg.py)가 올린 메시지에 붙여 둔 것. 있으면 TMDB보다 먼저 쓴다.
# meta는 TMDB details와 같은 모양, ep는 회차 하나 {season, ep, name, overview, still, air_date}
# ---------------------------------------------------------------------------
def plex_meta_put(sid, channel, msgs, meta, ep=None):
    with db() as conn:
        conn.executemany("INSERT OR REPLACE INTO plex_meta(source,channel,msg,meta,ep) VALUES(?,?,?,?,?)",
                         [(sid, int(channel), int(m), json.dumps(meta, ensure_ascii=False), json.dumps(ep, ensure_ascii=False) if ep else None)
                          for m in msgs])


def plex_meta_for(sid, channel, msg=None, series_key=None):
    """(meta, {"시즌": {"회차": ep}}) - 영상 하나(msg) 또는 시리즈(series_key)의 Plex 작품 정보. 없으면 None"""
    with db() as conn:
        if series_key is not None:
            rows = conn.execute("SELECT p.msg, p.meta, p.ep FROM plex_meta p JOIN series s ON s.source=p.source AND s.channel=p.channel "
                                "AND s.video=p.msg WHERE p.source=? AND p.channel=? AND s.skey=? ORDER BY p.msg DESC",
                                (sid, channel, series_key)).fetchall()
        else:
            rows = conn.execute("SELECT msg, meta, ep FROM plex_meta WHERE source=? AND channel=? AND msg=?", (sid, channel, msg)).fetchall()
    if not rows:
        return None
    episodes = {}
    for r in rows:
        ep = json.loads(r["ep"]) if r["ep"] else None
        if ep and ep.get("season") is not None and ep.get("ep") is not None:
            episodes.setdefault(str(ep["season"]), {}).setdefault(str(ep["ep"]), ep)
    meta = json.loads(rows[0]["meta"])
    if episodes:
        meta["seasons"] = sorted({int(k) for k in episodes})
    return meta, episodes


def _norm_title(v):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(v or "")).casefold())


_PIECE_RE = re.compile(r"(?:\bpart|\bcd|\bdisc)\s*0*(\d{1,2})\b", re.I)   # 이름 맞추기에서 뗄 조각 표시


def _same_length(tg_sec, plex_sec, part=False):
    """재생 길이가 비슷한지 (둘 다 알 때만 본다). 나눠 올린 조각은 원본보다 짧아도 된다"""
    if not tg_sec or not plex_sec:
        return True
    if part:
        return tg_sec <= plex_sec * 1.05 + 60
    return abs(tg_sec - plex_sec) <= max(120, plex_sec * 0.1)


_COPY_INDEX = {}             # 데이터베이스 경로 -> {"sig", "at", "max", "eps", "movies"}
_COPY_INDEX_LOCK = threading.Lock()
_COPY_INDEX_BUILDING = set()
COPY_INDEX_TTL = 3600
_COPY_SQL = "SELECT rowid, source, channel, msg, title, file_name, duration FROM videos WHERE kind='video'"


def _copy_index_add(eps, movies, rows):
    for r in rows:
        title, fname = r["title"] or "", r["file_name"] or ""
        part = bool(_PIECE_RE.search(f"{title} {fname}"))
        row = (r["source"], int(r["channel"]), int(r["msg"]), r["title"])
        # (_episode_info와 같은 판단 - 이름 분석을 영상마다 한 번만 하려고 풀어 씀. 기억(lru_cache)은 거치지 않는다: 다 훑으면 밀려나기만 함)
        name, ep_no, year = _media_key.__wrapped__(r["title"], r["file_name"])
        if name and ep_no is not None:
            season = 1
            for text in (title, fname):
                m = _SEASON_RE.search(text)
                if m:
                    season = int(m.group(1) or m.group(2)) % 100
                    break
            eps.setdefault((str(season), str(ep_no)), []).append((*row, name, r["duration"], part, r["rowid"]))
        # "영화 part1" / "Movie.2020.CD2.mkv" -> 조각 표시는 떼고 이름을 본다 (조각 표시가 없으면 위와 같은 결과)
        if part:
            name, ep_no, year = _media_key.__wrapped__(_PIECE_RE.sub(" ", title), _PIECE_RE.sub(" ", fname))
        if name and ep_no is None:
            movies.setdefault(name, []).append((*row, year, r["duration"], part, r["rowid"]))


def _copy_index_build(path):
    t0 = time.time()
    with db() as conn:
        sig = tuple(conn.execute("SELECT COUNT(*), MAX(rowid) FROM videos WHERE kind='video'").fetchone())
        eps, movies = {}, {}
        _copy_index_add(eps, movies, conn.execute(_COPY_SQL))
    got = {"sig": sig, "at": time.time(), "eps": eps, "movies": movies}
    with _COPY_INDEX_LOCK:
        _COPY_INDEX[path] = got
        _COPY_INDEX_BUILDING.discard(path)
    if time.time() - t0 > 1:
        log.info("텔레그램 사본 찾기 색인 만듦: 영상 %d개, %.1f초", sig[0], time.time() - t0)
    return got


def warm_copy_index():
    """서버를 켤 때 뒤에서 미리 만들어 둔다 (첫 재생이 기다리지 않게)"""
    path = config_store.DATA_DIR
    with _COPY_INDEX_LOCK:
        if path in _COPY_INDEX or path in _COPY_INDEX_BUILDING:
            return
        _COPY_INDEX_BUILDING.add(path)
    try:
        _copy_index_build(path)
    except Exception as e:  # noqa: BLE001
        _COPY_INDEX_BUILDING.discard(path)
        log.warning("텔레그램 사본 찾기 색인을 만들지 못함: %s", e)


def _copy_index(conn):
    """사본 찾기용으로 영상(kind=video)마다 파일 이름·캡션에서 뽑은 작품 이름을 미리 만들어 둔다:
      eps:    (시즌, 회차) -> [(소스, 채널, 메시지, 제목, 작품 키, 길이, 조각인가, rowid)]
      movies: 영화 이름 키 -> [(소스, 채널, 메시지, 제목, 연도, 길이, 조각인가, rowid)]
    예전엔 찾을 때마다 모든 영상을 정규식으로 훑어서 (이름 분석 기억이 10만 개라 그보다 큰 색인은 기억이 계속 밀려남)
    30만 개에 몇 초씩 걸렸다. 새 영상만 늘었으면 그것만 더하고, 바뀌거나 지워졌으면(또는 1시간) 뒤에서 다시 만들며
    그동안은 있던 것을 쓴다 (사본 찾기는 제안일 뿐이라 잠깐 예전 것이어도 된다). 처음 한 번만 다 만들 때까지 기다린다"""
    path = config_store.DATA_DIR
    sig = tuple(conn.execute("SELECT COUNT(*), MAX(rowid) FROM videos WHERE kind='video'").fetchone())
    with _COPY_INDEX_LOCK:
        got = _COPY_INDEX.get(path)
        if got and got["sig"] == sig and time.time() - got["at"] < COPY_INDEX_TTL:
            return got
        if got and sig[0] > got["sig"][0] and (got["sig"][1] or 0) <= (sig[1] or 0) and sig[0] - got["sig"][0] <= 20000:
            # 새 영상만 늘었는지 (마지막 번호 뒤의 개수가 늘어난 개수와 같음) -> 그것만 더한다
            new = conn.execute(_COPY_SQL + " AND rowid > ?", (got["sig"][1] or 0,)).fetchall()
            if len(new) == sig[0] - got["sig"][0]:
                _copy_index_add(got["eps"], got["movies"], new)
                got["sig"] = sig
                return got
        if got:
            if path not in _COPY_INDEX_BUILDING:
                _COPY_INDEX_BUILDING.add(path)
                threading.Thread(target=_copy_index_build, args=(path,), daemon=True, name="tg-copy-index").start()
            return got
        _COPY_INDEX_BUILDING.add(path)
    return _copy_index_build(path)


def find_plex_copy(allowed, plex_src, key, info):
    """Plex 항목과 같은 영상을 텔레그램(볼 수 있는 채널 아무 데서나)에서 찾는다.
    allowed: {텔레그램 소스 id: {볼 수 있는 채널}}
    info: {"kind": movie|episode, "title", "original", "year", "show", "show_original", "season", "ep",
           "tmdb": 영화 TMDB 번호, "show_tmdb": 작품 TMDB 번호, "duration": 초}
    찾는 순서 (앞 단계에서 찾으면 그것으로):
      1. 자동 올리기 사본 - 올릴 때 남긴 Plex 항목 번호 (번호가 있는 사본은 번호로만)
      2. 번호 없는 예전 자동 올리기 사본 - 그때 남긴 Plex 작품 정보의 제목·연도 / 작품·시즌·회차
      3. 작품 정보(TMDB)를 찾아 둔 영상 - TMDB 번호가 같고 (TV는 시즌·회차도)
      4. 그 밖의 영상 - 파일 이름·캡션에서 뽑은 작품 이름(+연도) / 작품 이름·시즌·회차, 재생 길이가 비슷한 것
    나눠진 파일은 첫 조각. 반환 {"tg", "channel", "msg", "title", "how"} 또는 None"""
    if not allowed:
        return None
    kind = info.get("kind")
    if kind not in ("movie", "episode"):
        return None
    sids = list(allowed)
    chans = sorted({int(c) for cs in allowed.values() for c in cs})
    if not chans:
        return None
    # 볼 수 있는 채널만 데이터베이스에서 거른다 (사진·음악 등 다른 채널의 행까지 파이썬으로 훑지 않게)
    marks = ",".join("?" * len(sids)) + f") AND channel IN ({','.join('?' * len(chans))}"
    src_ids, src_marks = list(sids), ",".join("?" * len(sids))   # (meta 표는 채널이 없어 소스로만)
    sids = sids + chans
    want_names = {_norm_title(info.get("title")), _norm_title(info.get("original"))} - {""}
    want_shows = {_norm_title(info.get("show")), _norm_title(info.get("show_original"))} - {""}
    year, season, ep = str(info.get("year") or ""), str(info.get("season") or ""), str(info.get("ep") or "")
    duration = float(info.get("duration") or 0)
    tmdb = str(info.get("tmdb") or "") if kind == "movie" else str(info.get("show_tmdb") or "")
    tiers = {1: [], 2: [], 3: [], 4: []}

    def ok_channel(r):
        return int(r["channel"]) in allowed.get(r["source"], ())

    with db() as conn:
        # 1·2: 자동 올리기 사본 (Plex 작품 정보가 붙은 것)
        for r in conn.execute(
                f"SELECT p.source, p.channel, p.msg, p.meta, p.ep, v.title FROM plex_meta p JOIN videos v "
                f"ON v.source=p.source AND v.channel=p.channel AND v.msg=p.msg WHERE p.source IN ({marks.replace('channel', 'p.channel')})", sids):
            if not ok_channel(r):
                continue
            try:
                meta = json.loads(r["meta"] or "{}")
                epi = json.loads(r["ep"]) if r["ep"] else None
            except ValueError:
                continue
            hit = (r["source"], int(r["channel"]), int(r["msg"]), r["title"])
            if meta.get("plex_key"):
                if str(meta.get("plex_src")) == str(plex_src) and str(meta["plex_key"]) == str(key):
                    tiers[1].append(hit)
                continue
            names = {_norm_title(meta.get("title")), _norm_title(meta.get("original"))} - {""}
            if kind == "movie" and meta.get("kind") == "movie" and names & want_names:
                if not year or not meta.get("year") or year == str(meta["year"]):
                    tiers[2].append(hit)
            elif kind == "episode" and meta.get("kind") == "tv" and names & want_shows and epi:
                if str(epi.get("season")) == season and str(epi.get("ep")) == ep:
                    tiers[2].append(hit)
        if tiers[1] or tiers[2]:
            return _first_part(tiers[1] + tiers[2], "자동 올리기 사본")
        # (Plex 작품 정보가 붙은 자동 올리기 사본은 위에서 그 정보로만 맞춘다 - 이름이 같아도 다른 판일 수 있어서)
        mirrored = {(r["source"], int(r["channel"]), int(r["msg"])) for r in conn.execute(
            f"SELECT source, channel, msg FROM plex_meta WHERE source IN ({marks})", sids)}

        # 3·4: 다른 채널의 영상 - TMDB로 찾아 둔 작품 이름 키, 파일 이름·캡션
        tmdb_keys = set()
        if tmdb:
            tmdb_keys = {(r["source"], r["mkey"]) for r in conn.execute(
                f"SELECT source, mkey FROM meta WHERE source IN ({src_marks}) AND tmdb_id=? AND kind=?",
                (*src_ids, int(tmdb) if tmdb.isdigit() else -1, "movie" if kind == "movie" else "tv"))}
        want_keys = {_media_key(n)[0] for n in (info.get("title"), info.get("original")) if n} - {""}
        want_show_keys = {_media_key(n)[0] for n in (info.get("show"), info.get("show_original")) if n} - {""}
        if kind == "episode":
            for r in conn.execute(
                    f"SELECT s.source, s.channel, s.video, s.skey, s.season, s.ep, v.title, v.duration FROM series s JOIN videos v "
                    f"ON v.source=s.source AND v.channel=s.channel AND v.msg=s.video WHERE s.source IN ({marks.replace('channel', 's.channel')}) AND v.kind='video' "
                    f"AND s.special=0", sids):
                if not ok_channel(r) or str(r["season"] or 1) != (season or "1") or str(r["ep"]) != ep \
                        or (r["source"], int(r["channel"]), int(r["video"])) in mirrored:
                    continue
                hit = (r["source"], int(r["channel"]), int(r["video"]), r["title"])
                if (r["source"], f"tv:{r['skey']}") in tmdb_keys:
                    tiers[3].append(hit)
                elif r["skey"] in want_show_keys and _same_length(r["duration"], duration):
                    tiers[4].append(hit)
        if not (tiers[3] or tiers[4]):
            # 파일 이름·캡션에서 뽑은 작품 이름 (영상마다 정규식이라, 색인이 크면 한 번 훑는 데 몇 초 -> 미리 만들어 둔 것으로)
            idx = _copy_index(conn)
            found = {3: [], 4: []}
            want_ok = lambda src, ch, msg: int(ch) in allowed.get(src, ()) and (src, ch, msg) not in mirrored  # noqa: E731
            if kind == "episode":
                for src, ch, msg, title, show_key, dur, part, rid in idx["eps"].get((season or "1", ep), ()):
                    if not want_ok(src, ch, msg):
                        continue
                    if (src, f"tv:{show_key}") in tmdb_keys:
                        found[3].append((rid, (src, ch, msg, title)))
                    elif show_key in want_show_keys and _same_length(dur, duration, part):
                        found[4].append((rid, (src, ch, msg, title)))
            else:
                names = set(want_keys) | {k.split(":", 1)[1].rsplit(":", 1)[0] for _s, k in tmdb_keys if k.startswith("movie:")}
                for name in names:
                    for src, ch, msg, title, got_year, dur, part, rid in idx["movies"].get(name, ()):
                        if not want_ok(src, ch, msg):
                            continue
                        if (src, f"movie:{name}:{got_year}") in tmdb_keys:
                            found[3].append((rid, (src, ch, msg, title)))
                        elif name in want_keys and (not year or not got_year or year == got_year) \
                                and _same_length(dur, duration, part):
                            found[4].append((rid, (src, ch, msg, title)))
            for t in (3, 4):   # (예전처럼 색인 순서대로 - 여러 채널에 있으면 먼저 색인한 채널이 앞)
                tiers[t] = [h for _rid, h in sorted(found[t])]
    if tiers[3]:
        return _first_part(tiers[3], "작품 정보(TMDB)가 같음")
    if tiers[4]:
        return _first_part(tiers[4], "제목이 같음")
    return None


def _first_part(found, how):
    """같은 채널의 첫 조각(가장 작은 메시지 번호) - 여러 채널에 있으면 처음 찾은 채널.
    all: 찾은 곳(소스·채널)마다 하나씩 [{tg, channel, msg, title, how}] - 두 곳 이상이면 재생할 곳을 고를 수 있게"""
    places = []
    for f in found:
        if (f[0], f[1]) not in places:
            places.append((f[0], f[1]))
    out = []
    for src, ch in places:
        first = min((f for f in found if f[0] == src and f[1] == ch), key=lambda f: f[2])
        out.append({"tg": first[0], "channel": first[1], "msg": first[2], "title": first[3], "how": how})
    return {**out[0], "all": out}


def _plex_posters(conn, sid, keys, titles=None):
    """{(채널, 메시지): 포스터 주소} - 목록 카드용. Plex 자동 올리기가 붙인 Plex 포스터, 없으면 찾아 둔 TMDB 포스터
    (rclone 자동 올리기는 올릴 때 TMDB에서 찾아 둔다 - 정보 고치기로 직접 고른 것도 여기로)"""
    keys = list(keys)
    if not keys:
        return {}
    out = {}
    for c in {c for c, _m in keys}:
        msgs = [m for cc, m in keys if cc == c]
        for r in conn.execute(f"SELECT msg, meta FROM plex_meta WHERE source=? AND channel=? AND msg IN ({','.join('?' * len(msgs))})",
                              [sid, c, *msgs]):
            meta = json.loads(r["meta"]) or {}
            poster = meta.get("poster")
            if poster:
                out[(c, r["msg"])] = poster
            if titles is not None and meta.get("kind") == "movie" and meta.get("title"):   # Plex의 (우리말) 영화 제목
                titles[(c, r["msg"])] = str(meta["title"])
    missing = [k for k in keys if k not in out or (titles is not None and k not in titles)]
    if missing:
        got = _tmdb_posters(conn, sid, missing, titles)
        out.update({k: v for k, v in got.items() if k not in out})
    return out


def _tmdb_posters(conn, sid, keys, titles=None):
    """{(채널, 메시지): TMDB 포스터} - 찾아 둔 작품 정보(meta 표)에서. 회차는 작품(tv:키), 그 밖은 이름·연도(movie:…).
    titles(dict)를 주면 영화는 찾아 둔 우리말 제목도 {(채널, 메시지): 제목}으로 채운다 (목록 제목)"""
    want = {}
    for c in {c for c, _m in keys}:
        msgs = [m for cc, m in keys if cc == c]
        for r in conn.execute(
                f"SELECT v.msg, v.title, v.file_name, v.kind, s.skey FROM videos v LEFT JOIN series s ON s.source=v.source "
                f"AND s.channel=v.channel AND s.video=v.msg WHERE v.source=? AND v.channel=? AND v.msg IN ({','.join('?' * len(msgs))})",
                [sid, c, *msgs]):
            if r["kind"] != "video":
                continue
            if r["skey"]:
                mk = f"tv:{r['skey']}"
            else:
                t = meta_target_for(r["title"], r["file_name"])
                mk = t["mkey"] if t else ""
            if mk:
                want[(c, r["msg"])] = mk
    if not want:
        return {}
    mks = sorted(set(want.values()))
    posters, names = {}, {}
    for i in range(0, len(mks), 400):
        part = mks[i:i + 400]
        for r in conn.execute(f"SELECT mkey, data FROM meta WHERE source=? AND data IS NOT NULL AND mkey IN ({','.join('?' * len(part))})",
                              [sid, *part]):
            data = json.loads(r["data"]) or {}
            poster = data.get("poster") or ""
            if poster:
                posters[r["mkey"]] = poster.replace("/w500/", "/w342/")
            if r["mkey"].startswith("movie:") and data.get("title"):
                names[r["mkey"]] = str(data["title"])
    if titles is not None:
        titles.update({k: names[mk] for k, mk in want.items() if mk in names and k not in titles})
    return {k: posters[mk] for k, mk in want.items() if mk in posters}


def meta_get(sid, mkey):
    with db() as conn:
        r = conn.execute("SELECT * FROM meta WHERE source=? AND mkey=?", (sid, mkey)).fetchone()
    if not r:
        return None
    return {"kind": r["kind"], "tmdb_id": r["tmdb_id"], "data": json.loads(r["data"]) if r["data"] else None,
            "fetched": r["fetched"], "manual": bool(r["manual"])}


def meta_put(sid, mkey, kind, tmdb_id, data, manual=False):
    with db() as conn:
        conn.execute("INSERT OR REPLACE INTO meta(source,mkey,kind,tmdb_id,data,fetched,manual) VALUES(?,?,?,?,?,?,?)",
                     (sid, mkey, kind, tmdb_id, json.dumps(data, ensure_ascii=False) if data else None, time.time(), int(manual)))


def season_get(tmdb_id, season):
    with db() as conn:
        r = conn.execute("SELECT data, fetched FROM meta_season WHERE tmdb_id=? AND season=?", (tmdb_id, season)).fetchone()
    return (json.loads(r["data"]), r["fetched"]) if r else (None, 0)


def season_put(tmdb_id, season, data):
    with db() as conn:
        conn.execute("INSERT OR REPLACE INTO meta_season(tmdb_id,season,data,fetched) VALUES(?,?,?,?)",
                     (tmdb_id, season, json.dumps(data, ensure_ascii=False), time.time()))


def video_subs(sid, channel, msg):
    """이 영상에 붙은 자막 파일들 [{msg, name}] (메시지 순서)"""
    with db() as conn:
        rows = conn.execute("SELECT v.msg, v.file_name FROM subs s JOIN videos v ON v.source=s.source AND v.channel=s.channel "
                            "AND v.msg=s.sub WHERE s.source=? AND s.channel=? AND s.video=? ORDER BY v.msg",
                            (sid, channel, msg)).fetchall()
    return [{"msg": r["msg"], "name": r["file_name"]} for r in rows]


def _poster_map(conn, sid, rows):
    """영상 (채널, 메시지) -> 포스터 사진 메시지"""
    chans = {r["channel"] for r in rows if r["kind"] == "video"}
    if not chans:
        return {}
    marks = ",".join("?" * len(chans))
    got = conn.execute(f"SELECT channel, video, image FROM posters WHERE source=? AND channel IN ({marks})",
                       [sid, *chans]).fetchall()
    return {(p["channel"], p["video"]): p["image"] for p in got}


_RELINK_LOCK = threading.Lock()


def sync_states(sid, channels):
    """여러 채널의 sync_state를 한 번에 {채널: state}"""
    with db() as conn:
        rows = {r["channel"]: dict(r) for r in conn.execute(
            f"SELECT * FROM sync_state WHERE source=? AND channel IN ({','.join('?' * len(channels))})", [sid, *channels])} if channels else {}
    return {c: rows.get(c) or {"newest": 0, "oldest": 0, "complete": 0, "latest_at": 0} for c in channels}


def sync_state(sid, channel):
    with db() as conn:
        row = conn.execute("SELECT * FROM sync_state WHERE source=? AND channel=?", (sid, channel)).fetchone()
    return dict(row) if row else {"newest": 0, "oldest": 0, "complete": 0, "latest_at": 0}


def save_sync_state(sid, channel, **values):
    state = {**sync_state(sid, channel), **values}
    with db() as conn:
        conn.execute(
            """INSERT INTO sync_state(source,channel,newest,oldest,complete,latest_at) VALUES(?,?,?,?,?,?)
               ON CONFLICT(source,channel) DO UPDATE SET newest=excluded.newest, oldest=excluded.oldest,
                 complete=excluded.complete, latest_at=excluded.latest_at""",
            (sid, channel, state["newest"], state["oldest"], state["complete"], state["latest_at"]))


def _row(r, prog, posters=None):
    d = dict(r)
    p = prog.get((d["channel"], d["msg"]))
    d["position"] = p["position"] if p else 0
    d["watched"] = bool(p and p["watched"])
    d["poster"] = (posters or {}).get((d["channel"], d["msg"]), 0)
    if d.get("kind") in ("book", "doc"):   # 웹툰·책: 보던 위치는 쪽(EPUB은 천분율), duration은 쪽 수 (처음 열어 봐야 앎)
        d["duration"] = p["duration"] if p else 0
    if d.get("kind") == "link":            # mp4 주소 글: 화면에는 영상으로 (재생은 서버가 주소를 중계)
        d["kind"], d["link"] = "video", True
    d.pop("url", None)                     # 주소는 서버만 (사용자 권한을 거쳐 /stream으로)
    return d


def _progress_map(conn, sid, rows, user=""):
    keys = {(r["channel"], r["msg"]) for r in rows}
    if not keys:
        return {}
    got = conn.execute("SELECT channel,msg,position,duration,watched FROM user_progress WHERE source=? AND user=?",
                       (sid, user)).fetchall()
    return {(p["channel"], p["msg"]): dict(p) for p in got if (p["channel"], p["msg"]) in keys}


CHANNEL_KINDS = ("video", "image", "webtoon", "doc", "music", "videolink")
LIST_KINDS = ("video", "image", "book", "doc", "audio")


def _channel_clause(channels, kinds, col=""):
    """채널마다 정한 종류를 지키는 WHERE 조각. kinds: {채널: "video"|"image"|"webtoon"|"doc"|""}
    웹툰 압축 파일(book)은 "웹툰" 채널에서만, 웹툰 채널에서는 압축 파일과 책(PDF·EPUB)만
    (다른 채널의 zip은 자막 묶음 따위일 수 있음)"""
    groups = {}
    for c in channels:
        groups.setdefault((kinds or {}).get(c, "") if (kinds or {}).get(c, "") in CHANNEL_KINDS else "", []).append(c)
    parts, args = [], []
    for k, chans in groups.items():
        marks = ",".join("?" * len(chans))
        if k == "webtoon":
            parts.append(f"({col}channel IN ({marks}) AND {col}kind IN ('book','doc'))")
        elif k == "music":
            parts.append(f"({col}channel IN ({marks}) AND {col}kind='audio')")
        elif k == "videolink":   # 영상 파일 + mp4 주소만 적은 글
            parts.append(f"({col}channel IN ({marks}) AND {col}kind IN ('video','link'))")
        elif k:
            parts.append(f"({col}channel IN ({marks}) AND {col}kind=?)")
        else:   # (음악은 음악 채널에서만, mp4 주소 글은 "영상+mp4 주소" 채널에서만)
            parts.append(f"({col}channel IN ({marks}) AND {col}kind NOT IN ('book','audio','link'))")
        args += [*chans, *([k] if k and k not in ("webtoon", "music", "videolink") else [])]
    return "(" + " OR ".join(parts) + ")", args


_TITLE_ORDER = {}   # (소스, 조건) -> (표시, 만든 때, [(채널, 메시지)] 보이는 제목 순)
TITLE_ORDER_TTL = 120


def title_sort_key(name):
    """제목 정렬: 대소문자·앞뒤 빈칸·따옴표 무시, 숫자는 크기대로 ("2화" < "10화")"""
    t = re.sub(r"^[\s'\"‘’“”「『\[(]+", "", str(name or "")).casefold()
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.findall(r"\d+|\D+", t)]


def _title_order(conn, sid, where, args):
    """목록 조건에 맞는 모든 행을 화면에 보이는 제목 순으로 [(채널, 메시지)] - 시리즈는 시리즈 이름, 찾아 둔 작품 정보가 있는
    영화는 그 (우리말) 제목, 그 밖은 제목. 영상이 바뀌지 않았으면 잠깐(TITLE_ORDER_TTL) 기억해 쪽마다 다시 계산하지 않는다"""
    sig = tuple(conn.execute(f"SELECT COUNT(*), MAX(msg), MAX(date) FROM videos WHERE {where}", args).fetchone())
    ck = (sid, where, tuple(args))
    hit = _TITLE_ORDER.get(ck)
    if hit and hit[0] == sig and time.time() - hit[1] < TITLE_ORDER_TTL:
        return hit[2]
    rows = conn.execute(f"SELECT channel, msg, title, (SELECT s.title FROM series s WHERE s.source=videos.source AND s.channel=videos.channel "
                        f"AND s.video=videos.msg LIMIT 1) AS stitle FROM videos WHERE {where}", args).fetchall()
    keys = [(r["channel"], r["msg"]) for r in rows]
    names = {}
    if keys:
        _plex_posters(conn, sid, [k for k, r in zip(keys, rows) if not r["stitle"]], names)
    shown = [((r["stitle"] or names.get(k) or r["title"] or ""), k) for k, r in zip(keys, rows)]
    order = [k for _t, k in sorted(shown, key=lambda x: (title_sort_key(x[0]), -x[1][1]))]
    if len(_TITLE_ORDER) > 50:
        _TITLE_ORDER.clear()
    _TITLE_ORDER[ck] = (sig, time.time(), order)
    return order


def _rows_by_keys(conn, sid, keys):
    """[(채널, 메시지)] 순서 그대로 videos 행"""
    out = {}
    for c in {c for c, _m in keys}:
        msgs = [m for cc, m in keys if cc == c]
        for r in conn.execute(f"SELECT * FROM videos WHERE source=? AND channel=? AND msg IN ({','.join('?' * len(msgs))})", [sid, c, *msgs]):
            out[(c, r["msg"])] = r
    return [out[k] for k in keys if k in out]


def query_videos(sid, channels, offset=0, limit=40, q="", sort="latest", user="", kind="", kinds=None, group=False, counts=None):
    """counts: dict를 주면 counts["raw"]에 DB에서 읽은 행 수(나눈 조각을 하나로 합치기 전)를 적는다 - 다음 쪽은 offset+raw부터
    (합친 뒤 카드 수로 넘기면 앞쪽 영상이 다시 나온다).
    kind: "video" / "image" / "book" / "doc" / "video,doc"처럼 여럿 / ""(전부 - 영상의 포스터로 짝지은 사진은 뺌).
    kinds: 채널마다 정한 종류"""
    if not channels:
        return [], 0
    clause, cargs = _channel_clause(channels, kinds)
    where = f"source=? AND {clause}"
    args = [sid, *cargs]
    want = [k for k in str(kind or "").split(",") if k in LIST_KINDS]
    if "video" in want:
        want.append("link")   # mp4 주소 글도 영상 (어느 채널에서 보일지는 _channel_clause가)
    if want:
        where += f" AND kind IN ({','.join('?' * len(want))})"
        args += want
    else:
        where += " AND kind IN ('video','link','image','book','doc','audio')"   # 자막 파일은 목록에 안 보임 (영상에 붙음). 음악은 음악 채널만(_channel_clause)
        where += (" AND NOT (kind='image' AND EXISTS (SELECT 1 FROM posters p WHERE p.source=videos.source"
                  " AND p.channel=videos.channel AND p.image=videos.msg))")
    if group and kind != "image":
        # 시리즈는 가장 최근 회차 하나만 (나머지 회차는 시리즈 화면에서)
        where += (" AND NOT EXISTS (SELECT 1 FROM series s WHERE s.source=videos.source AND s.channel=videos.channel"
                  " AND s.video=videos.msg AND s.rep=0)")
        # 같은 회차를 여러 벌 올린 것은 가장 최근 벌만
        where += (" AND NOT EXISTS (SELECT 1 FROM dups d WHERE d.source=videos.source AND d.channel=videos.channel"
                  " AND d.video=videos.msg)")
    if q:
        where += " AND (title LIKE ? OR caption LIKE ? OR file_name LIKE ?)"
        like = f"%{q}%"
        args += [like, like, like]
    if HIDE_BL:   # 설정 > 공통: 웹툰 목록에서 BL·GL 작품 빼기
        where += " AND NOT (kind='book' AND ymp_bl(channel, msg, title, caption, file_name))"
    order = {"latest": "date DESC, msg DESC", "oldest": "date ASC, msg ASC"}.get(sort, "date DESC, msg DESC")
    with db() as conn:
        if HIDE_BL:
            _bl_function(conn, sid, channels)
        total = conn.execute(f"SELECT COUNT(*) FROM videos WHERE {where}", args).fetchone()[0]
        if sort == "title":   # 화면에 보이는 제목(시리즈 이름 · 찾아 둔 우리말 영화 제목 · 그 밖은 제목) 순 - DB 제목(영어 파일 이름 등) 순이 아니라
            keys = _title_order(conn, sid, where, args)[int(offset):int(offset) + int(limit)]
            rows = _rows_by_keys(conn, sid, keys)
        else:
            rows = conn.execute(f"SELECT * FROM videos WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                                [*args, int(limit), int(offset)]).fetchall()
        if counts is not None:
            counts["raw"] = len(rows)
        prog = _progress_map(conn, sid, rows, user)
        posters = _poster_map(conn, sid, rows)
        series = _series_map(conn, sid, rows, user) if group else {}
        names = {}
        plex = _plex_posters(conn, sid, [(r["channel"], r["msg"]) for r in rows], names)
        out = [_row(r, prog, posters) for r in rows]
        if kind != "image":   # 나눠 올린 조각들은 목록에서 하나로
            dropped = _merge_parts(conn, sid, out)
            total -= dropped
            if counts is not None:
                counts["dropped"] = dropped
    for d in out:
        s = series.get((d["channel"], d["msg"]))
        if s:
            d["series"] = s
        if (d["channel"], d["msg"]) in plex:
            d["plex_poster"] = plex[(d["channel"], d["msg"])]
        if (d["channel"], d["msg"]) in names:   # 영화: 찾아 둔 작품 제목 (상세 화면과 같게 - 파일 이름·캡션 대신)
            d["meta_title"] = names[(d["channel"], d["msg"])]
    return out, total


# 큰 영상을 여러 파일로 나눠 올린 경우: "이름_0000", "이름_0001" / "이름.001" / "이름 part2" / "이름 CD2"
# / "태군노래자랑 시즌4 E24 (1/2)" "… [2／2]" "… (1 of 3)" (예능에서 흔한 모양 - 한 회차를 둘로)
# (연도 "Movie.2026"과 헷갈리지 않게 숫자만 있는 꼬리는 0으로 시작하는 3~4자리만 본다)
_PART_RE = re.compile(r"^(.*?)[\s._-]*(?:(?:part|pt|cd|disc|disk)[\s._-]*0*(\d{1,3})|[._-](0\d{2,3})"
                      r"|[(\[]\s*(\d{1,2})\s*(?:/|／|of)\s*\d{1,2}\s*[)\]])$", re.I)
_VIDEO_EXT = {".mp4", ".mkv", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".webm", ".m4v", ".flv", ".mpg", ".mpeg"}


def split_part(name):
    """"Hope.2026.1080p-KyoGo_0001.mkv" -> ("hope.2026.1080p-kyogo", 1). 조각 이름이 아니면 None."""
    stem = (name or "").strip()
    root, ext = os.path.splitext(stem)
    if ext.lower() in _VIDEO_EXT:
        stem = root
    m = _PART_RE.match(stem)
    if not m or len(m.group(1)) < 3:
        return None
    return m.group(1).casefold(), int(m.group(2) or m.group(3) or m.group(4))


# 캡션의 조각 표시: 첫 줄(제목) 바로 다음 줄이 "(2/3)" - 자동 올리기(BookOasis Assistant·YMPlayer)가 나눠 올릴 때 쓰는 모양
_CAPTION_PART_RE = re.compile(r"^\s*\((\d{1,2})\s*/\s*(\d{1,2})\)\s*$")


def split_caption_part(caption):
    """"Jurassic World (2025)\n(2/3)\n…" -> ("jurassic world (2025)|3", 1). 조각 캡션이 아니면 None.
    파일 이름이 없거나(텔레그램이 영상의 파일 이름을 안 남긴 경우) 조각 표시가 없어도 캡션으로 묶는다"""
    lines = str(caption or "").splitlines()
    if len(lines) < 2:
        return None
    m = _CAPTION_PART_RE.match(lines[1])
    title = lines[0].strip()
    if not m or len(title) < 2:
        return None
    i, n = int(m.group(1)), int(m.group(2))
    if not (1 <= i <= n and n >= 2):
        return None
    return f"{title.casefold()}|{n}", i - 1


def _part_key(r):
    try:
        caption = r["caption"]
    except (KeyError, IndexError):
        caption = ""
    return split_part(r["file_name"]) or split_part(r["title"]) or split_caption_part(caption)


_GROUPS = {}   # (소스, 채널) -> (표시, {묶음 이름: [조각 행 (번호순)]}) - 채널의 영상 수·마지막 번호가 그대로면 다시 계산하지 않는다


def _part_groups(conn, sid, channel):
    """채널의 조각 묶음들 {이름: [행(msg, file_name, title, duration, size, mime), ...] 번호순, 2개 이상만}.
    채널을 한 번 훑어 묶고 기억한다 (목록·재생 요청마다 묶음별로 표 전체를 LIKE로 훑으면 느려서)"""
    sig = tuple(conn.execute("SELECT COUNT(*), MAX(msg) FROM videos WHERE source=? AND channel=?", (sid, channel)).fetchone())
    hit = _GROUPS.get((sid, channel))
    if hit and hit[0] == sig:
        return hit[1]
    found = {}
    for r in conn.execute("SELECT msg, file_name, title, caption, duration, size, mime FROM videos WHERE source=? AND channel=? "
                          "AND kind='video' ORDER BY msg", (sid, channel)):
        k = _part_key(r)
        if k:
            found.setdefault(k[0], {})[k[1]] = r   # 같은 번호가 두 번 올라왔으면 나중 것
    groups = {k: [v[n] for n in sorted(v)] for k, v in found.items() if len(v) >= 2}
    if len(_GROUPS) > 200:
        _GROUPS.clear()
    _GROUPS[(sid, channel)] = (sig, groups)
    return groups


def warm_part_groups(sid, channels):
    """서버를 켤 때 채널마다 조각 묶음을 미리 계산해 둔다 (첫 목록·홈이 기다리지 않게)"""
    with db() as conn:
        for ch in channels:
            _part_groups(conn, sid, int(ch))


def video_parts(sid, channel, msg, user=""):
    """같은 채널에서 이 영상과 한 묶음인 조각들 (번호순). 조각이 아니거나 하나뿐이면 []."""
    with db() as conn:
        r = conn.execute("SELECT * FROM videos WHERE source=? AND channel=? AND msg=?", (sid, channel, msg)).fetchone()
        key = r and r["kind"] == "video" and _part_key(r)
        if not key:
            return []
        members = _part_groups(conn, sid, channel).get(key[0]) or []
        if len(members) < 2:
            return []
        msgs = [int(m["msg"]) for m in members]
        rows = conn.execute(f"SELECT * FROM videos WHERE source=? AND channel=? AND msg IN ({','.join('?' * len(msgs))})",
                            (sid, channel, *msgs)).fetchall()
        prog = _progress_map(conn, sid, rows, user)
    by_msg = {int(x["msg"]): x for x in rows}
    out = []
    for i, m in enumerate(msgs):
        if m not in by_msg:
            continue
        d = _row(by_msg[m], prog)
        out.append({"msg": d["msg"], "part": i + 1, "title": d["title"], "duration": d["duration"],
                    "position": d["position"], "watched": d["watched"], "size": int(d.get("size") or 0),
                    "mime": d.get("mime") or ""})
    return out if len(out) >= 2 else []


def part_base_title(title):
    """"가능한 사랑.2026.1080p_0001" -> "가능한 사랑.2026.1080p" (조각 표시를 뗀 이름, 조각이 아니면 그대로)"""
    stem = (title or "").strip()
    root, ext = os.path.splitext(stem)
    if ext.lower() in _VIDEO_EXT:
        stem = root
    m = _PART_RE.match(stem)
    return m.group(1).rstrip(" ._-") if m and len(m.group(1)) >= 3 else (title or "")


def _merge_parts(conn, sid, out):
    """목록에서 나눠 올린 조각들을 하나로: 첫 조각만 남기고(제목은 조각 표시를 떼고, 길이·크기는 합쳐서) 나머지는 뺀다.
    돌려주는 값: 뺀 개수"""
    dropped, keep, cache = 0, [], {}
    for d in out:
        key = d.get("kind") == "video" and _part_key(d)
        if not key:
            keep.append(d)
            continue
        if d["channel"] not in cache:
            cache[d["channel"]] = _part_groups(conn, sid, d["channel"])
        members = cache[d["channel"]].get(key[0]) or []
        if len(members) < 2:
            keep.append(d)
            continue
        if int(members[0]["msg"]) != int(d["msg"]):
            dropped += 1
            continue
        d["title"] = part_base_title(d["title"])
        d["duration"] = sum(int(m["duration"] or 0) for m in members)
        d["size"] = sum(int(m["size"] or 0) for m in members)
        d["parts_count"] = len(members)
        keep.append(d)
    out[:] = keep
    return dropped


# 컨테이너 머리 (파일 처음 몇 바이트). 나눈 조각의 둘째 조각이 이걸로 시작하면 조각마다 따로 재생되는 파일이고,
# 아니면 파일을 크기로 자른 것(바이트 조각) - 이어 붙여야 재생된다
def looks_like_container(head):
    head = bytes(head or b"")
    return (head[:4] == b"\x1a\x45\xdf\xa3" or head[4:8] in (b"ftyp", b"moov", b"free", b"mdat", b"wide", b"skip")
            or head[:4] == b"RIFF" or head[:3] == b"FLV" or head[:4] == b"\x00\x00\x01\xba"
            or head[:4] == b"\x30\x26\xb2\x75" or (len(head) > 188 and head[0] == 0x47 and head[188] == 0x47)
            or (len(head) > 196 and head[4] == 0x47 and head[196] == 0x47))   # (마지막 둘: MPEG-TS / M2TS 패킷)


def get_joined(sid, channel, first_msg):
    """나눈 조각 묶음이 바이트 조각(이어 붙여야 재생)인지 알아낸 결과 (모르면 None). probes 표에 -첫 메시지로 둔다"""
    with db() as conn:
        r = conn.execute("SELECT data FROM probes WHERE source=? AND channel=? AND msg=?", (sid, channel, -int(first_msg))).fetchone()
    return json.loads(r[0]).get("joined") if r else None


def save_joined(sid, channel, first_msg, joined):
    with db() as conn:
        conn.execute("INSERT OR REPLACE INTO probes(source,channel,msg,data) VALUES(?,?,?,?)",
                     (sid, channel, -int(first_msg), json.dumps({"joined": bool(joined)})))


def random_video(sid, channels, user="", unwatched=False, exclude=(), kinds=None):
    """랜덤 재생: 고른 채널들의 영상 중 하나 (사진 제외). 없으면 None.

    unwatched=True면 다 본 영상은 뺀다. exclude는 방금 틀었던 (채널, 메시지)들 (연달아 같은 게 안 나오게).
    나눠 올린 영상의 중간 조각이 뽑히면 그 묶음의 첫 조각으로 바꾼다 (다음 조각은 이어서 재생됨).
    """
    channels = [c for c in channels if (kinds or {}).get(c, "") not in ("image", "webtoon", "doc")]  # 사진/웹툰 채널은 빼고
    if not channels:
        return None
    marks = ",".join("?" * len(channels))
    links = [c for c in channels if (kinds or {}).get(c, "") == "videolink"]
    lmarks = ",".join("?" * len(links)) or "NULL"
    where = f"v.source=? AND v.channel IN ({marks}) AND (v.kind='video' OR (v.kind='link' AND v.channel IN ({lmarks})))"
    args = [user, sid, *channels, *links]
    if unwatched:
        where += " AND COALESCE(p.watched, 0)=0"
    skip = {(int(c), int(m)) for c, m in exclude}
    with db() as conn:
        rows = conn.execute(
            "SELECT v.* FROM videos v LEFT JOIN user_progress p ON p.source=v.source AND p.user=? "
            f"AND p.channel=v.channel AND p.msg=v.msg WHERE {where} ORDER BY RANDOM() LIMIT ?",
            [*args, len(skip) + 1]).fetchall()
    # 뺄 목록이 전부라면 (영상이 몇 개뿐) 그중에서라도
    pick = next((r for r in rows if (r["channel"], r["msg"]) not in skip), rows[0] if rows else None)
    if pick is None:
        return None
    parts = video_parts(sid, pick["channel"], pick["msg"], user=user)
    if parts and parts[0]["msg"] != pick["msg"]:
        return get_video(sid, pick["channel"], parts[0]["msg"], user=user)
    return get_video(sid, pick["channel"], pick["msg"], user=user)


def video_url(sid, channel, msg):
    """mp4 주소 글이면 그 주소, 아니면 "" """
    with db() as conn:
        r = conn.execute("SELECT url FROM videos WHERE source=? AND channel=? AND msg=? AND kind='link'",
                         (sid, channel, msg)).fetchone()
        return (r["url"] or "") if r else ""


def get_video(sid, channel, msg, user=""):
    with db() as conn:
        r = conn.execute("SELECT * FROM videos WHERE source=? AND channel=? AND msg=?", (sid, channel, msg)).fetchone()
        if not r:
            return None
        return _row(r, _progress_map(conn, sid, [r], user), _poster_map(conn, sid, [r]))


def continue_watching(sid, channels, limit=20, user=""):
    if not channels:
        return []
    marks = ",".join("?" * len(channels))
    with db() as conn:
        rows = conn.execute(
            f"""SELECT v.*, p.position, p.watched, p.updated, p.duration AS pages FROM user_progress p JOIN videos v
                ON v.source=p.source AND v.channel=p.channel AND v.msg=p.msg
                WHERE p.source=? AND p.user=? AND p.channel IN ({marks}) AND p.watched=0
                  AND v.kind!='audio' AND (p.position > 30 OR (v.kind IN ('book','doc') AND p.position > 0))
                ORDER BY p.updated DESC LIMIT ?""", [sid, user, *channels, limit]).fetchall()
        posters = _poster_map(conn, sid, rows)
        names = {}
        plex = _plex_posters(conn, sid, [(r["channel"], r["msg"]) for r in rows], names)
    if HIDE_BL:
        with db() as conn:
            hidden = _bl_checker(conn, sid, channels)
        rows = [r for r in rows if not (r["kind"] == "book" and hidden(r["channel"], r["msg"], r["title"], r["caption"], r["file_name"]))]
    out = []
    for r in rows:
        d = {**dict(r), "poster": posters.get((r["channel"], r["msg"]), 0)}
        pages = d.pop("pages", 0)
        if (r["channel"], r["msg"]) in plex:
            d["plex_poster"] = plex[(r["channel"], r["msg"])]
        if (r["channel"], r["msg"]) in names:
            d["meta_title"] = names[(r["channel"], r["msg"])]
        if d["kind"] in ("book", "doc"):
            d["duration"] = pages
        out.append(d)
    return out


def save_progress(sid, channel, msg, position, duration, watched=None, user=""):
    position, duration = float(position or 0), float(duration or 0)
    if watched is None:
        watched = 1 if duration and position >= duration * 0.95 else 0
    with db() as conn:
        conn.execute(
            """INSERT INTO user_progress(source,user,channel,msg,position,duration,watched,updated) VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(source,user,channel,msg) DO UPDATE SET position=excluded.position, duration=excluded.duration,
                 watched=excluded.watched, updated=excluded.updated""",
            (sid, user, channel, msg, 0 if watched else position, duration, int(bool(watched)), time.time()))


def get_probe(sid, channel, msg):
    """서버 변환 판단(ffprobe) 결과 - 파일은 안 바뀌므로 한 번 알아내면 계속 쓴다."""
    with db() as conn:
        r = conn.execute("SELECT data FROM probes WHERE source=? AND channel=? AND msg=?", (sid, channel, msg)).fetchone()
    if not r:
        return None
    data = json.loads(r[0])
    # 예전 판단에는 음성 트랙 정보가 없다 -> 한 번 다시 확인 (실패 결과는 그대로 둔다)
    if data.get("container") and ("audio_tracks" not in data or "subs" not in data):   # (영상 안 자막 목록도 없으면)
        return None
    return data


def save_probe(sid, channel, msg, data):
    with db() as conn:
        conn.execute("INSERT OR REPLACE INTO probes(source,channel,msg,data) VALUES(?,?,?,?)",
                     (sid, channel, msg, json.dumps(data, ensure_ascii=False)))


def index_counts(sid):
    """채널마다 색인한 영상 수 (상태 화면용)."""
    with db() as conn:
        rows = conn.execute("SELECT channel, COUNT(*) FROM videos WHERE source=? GROUP BY channel", (sid,)).fetchall()
    return {int(r[0]): int(r[1]) for r in rows}


def indexed_ids(sid, channel):
    """이 채널에서 색인해 둔 메시지 번호 전부 (새것부터)"""
    with db() as conn:
        return [int(r[0]) for r in conn.execute("SELECT msg FROM videos WHERE source=? AND channel=? ORDER BY msg DESC",
                                                (sid, int(channel))).fetchall()]


def forget_messages(sid, channel, msgs):
    """텔레그램에서 지워진 메시지를 색인에서 뺀다 (영상·그림·자막과 그 짝·진행 기록) - 포스터·자막·시리즈 짝은 다시 맞춘다"""
    msgs = sorted({int(m) for m in msgs})
    if not msgs:
        return 0
    channel = int(channel)
    with db() as conn:
        for i in range(0, len(msgs), 500):
            part = msgs[i:i + 500]
            marks = ",".join("?" * len(part))
            args = [sid, channel, *part]
            conn.execute(f"DELETE FROM videos WHERE source=? AND channel=? AND msg IN ({marks})", args)
            for table in ("progress", "probes", "user_progress", "plex_meta", "meta_flags"):
                conn.execute(f"DELETE FROM {table} WHERE source=? AND channel=? AND msg IN ({marks})", args)
        _link_posters(conn, sid, channel)
        _link_subs(conn, sid, channel)
        _link_series(conn, sid, channel)
    for m in msgs:
        media_cache.STORE.drop_prefix(f"tg:{sid}:{channel}:{m}:")
    return len(msgs)


def forget_source(sid):
    """소스를 지우면 그 색인/진행 기록도 지운다 (세션 파일은 TelegramSource.logout이)."""
    media_cache.STORE.drop_prefix(f"tg:{sid}:")
    with db() as conn:
        for table in ("videos", "sync_state", "peers", "progress", "user_progress", "probes", "posters", "subs", "series", "dups", "meta"):
            conn.execute(f"DELETE FROM {table} WHERE source=?", (sid,))
    shutil.rmtree(os.path.join(config_store.DATA_DIR, "telegram_images", sid), ignore_errors=True)
    shutil.rmtree(os.path.join(config_store.DATA_DIR, "telegram_books", sid), ignore_errors=True)


# ---------------------------------------------------------------------------
# 웹툰 압축 파일 (zip/cbz) - 안의 그림을 이름순(숫자는 숫자 크기로)으로 한 쪽씩
# ---------------------------------------------------------------------------
BOOK_PAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
                   ".gif": "image/gif", ".bmp": "image/bmp", ".avif": "image/avif"}
BOOK_PAGE_MAX = 50 * 1024 * 1024     # 쪽 하나 (압축을 풀었을 때) 한도


def _zip_name(info):
    """zip 안의 파일 이름. UTF-8 표시가 없는 이름은 cp437로 읽혀 있어서 우리말(cp949)로 다시 읽어 본다"""
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("cp949")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return unicodedata.normalize("NFC", name)


def _natural_key(name):
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", name.casefold()) if t]


def zip_pages(zf):
    """압축 파일 안의 그림 [(ZipInfo, 이름)] - 맥 찌꺼기(__MACOSX, ._파일)와 그림이 아닌 파일은 빼고 이름순"""
    pages = []
    for info in zf.infolist():
        name = _zip_name(info)
        base = name.rsplit("/", 1)[-1]
        if info.is_dir() or name.startswith("__MACOSX/") or base.startswith("."):
            continue
        if os.path.splitext(base.lower())[1] in BOOK_PAGE_TYPES:
            pages.append((info, name))
    pages.sort(key=lambda p: _natural_key(p[1]))
    return pages


def zip_read(zf, pages, n):
    """n번째 쪽 (bytes, mime)"""
    if not 0 <= n < len(pages):
        raise TgError("없는 쪽입니다.")
    info, name = pages[n]
    if info.file_size > BOOK_PAGE_MAX:
        raise TgError("그림이 너무 큽니다.")
    try:
        data = zf.read(info)
    except (RuntimeError, NotImplementedError, zipfile.BadZipFile) as e:   # 암호가 걸렸거나 모르는 압축 방식
        raise TgError(f"이 압축 파일의 그림을 풀지 못했습니다 ({e}).") from e
    return data, BOOK_PAGE_TYPES[os.path.splitext(name.lower())[1]]


def _open_zip(fileobj):
    try:
        return zipfile.ZipFile(fileobj)
    except (zipfile.BadZipFile, OSError) as e:
        raise TgError(f"압축 파일을 열지 못했습니다 ({e}). zip/cbz만 볼 수 있습니다.") from e


def book_pages(path):
    """(디스크의 압축 파일) 쪽 이름 목록 [(순번, 이름)]"""
    with _open_zip(path) as zf:
        return [(i, name) for i, (_info, name) in enumerate(zip_pages(zf))]


def book_page(path, n):
    with _open_zip(path) as zf:
        return zip_read(zf, zip_pages(zf), n)


# zipfile 작업은 전용 스레드에서: RemoteFile.read가 스레드를 잡은 채 이벤트 루프의 조각 받기를 기다리는데,
# 조각 캐시의 디스크 읽기도 기본 스레드 풀(asyncio.to_thread)을 쓰므로 같은 풀이면 서로 기다리다 멈출 수 있다
_ZIP_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ymp-zip")


async def _zip_job(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(_ZIP_POOL, fn, *args)


class RemoteFile(io.RawIOBase):
    """텔레그램 파일을 디스크 파일처럼 (seek/read) - zipfile이 목차(파일 맨 끝)와 필요한 그림 부분만 읽게.
    읽기는 media_cache 조각(512KB)으로 받고(받은 조각은 캐시에 남음), 앞쪽은 여러 조각씩 동시에 미리 받는다.
    zipfile은 동기 코드라 스레드에서 돌리고, 조각 받기는 이벤트 루프에 맡긴다."""

    def __init__(self, streamer, loop):
        super().__init__()
        self.st, self.loop, self.pos = streamer, loop, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset if whence == 0 else self.pos + offset if whence == 1 else self.st.size + offset
        self.pos = max(0, self.pos)
        return self.pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.st.size - self.pos
        n = max(0, min(n, self.st.size - self.pos))
        if not n:
            return b""
        data = asyncio.run_coroutine_threadsafe(self._get(self.pos, n), self.loop).result(300)
        self.pos += len(data)
        return data

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)

    async def _get(self, pos, n):
        buf = bytearray()
        async for piece in self.st.iter_range(pos, n):
            buf += piece
        return bytes(buf)


# 카드/목록 그림은 작게: 원본 표지(수 MB)나 웹툰 첫 쪽(아주 긴 그림)을 그대로 내보내면 카드가 늦게, 반쯤 그려진다
THUMB_MAX_BYTES = 300 * 1024      # 이보다 크면 줄인다
LINK_THUMB_TIMEOUT = 40          # mp4 주소에서 미리보기 한 장 뜨기 (ffmpeg) 최대 초
LINK_THUMB_RETRY_SEC = 3600      # 못 떴으면(주소 만료 등) 이만큼 뒤에 다시
_SHRINK_SEM = asyncio.Semaphore(2)


async def shrink_image(data, width=480, max_ratio=None):
    """그림을 폭 width 이하 JPEG로 (max_ratio: 높이가 폭의 이 배를 넘으면 위쪽만 잘라 씀 - 긴 웹툰 쪽).
    ffmpeg(서버 변환에 쓰는 것) 또는 Pillow로. 둘 다 없거나 실패하면 원본 그대로"""
    if not data:
        return data
    ff = transcode.ffmpeg_path()
    if ff:
        crop = f"crop=iw:'min(ih,iw*{max_ratio})':0:0," if max_ratio else ""
        vf = f"{crop}scale='min(iw,{width})':-2"
        async with _SHRINK_SEM:
            try:
                proc = await asyncio.create_subprocess_exec(
                    ff, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-vf", vf, "-frames:v", "1",
                    "-q:v", "4", "-c:v", "mjpeg", "-f", "image2", "pipe:1",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                out, err = await asyncio.wait_for(proc.communicate(data), 30)
                if proc.returncode == 0 and out.startswith(b"\xff\xd8"):
                    return out
                log.info("그림 줄이기 실패 (ffmpeg): %s", err.decode("utf-8", "replace").strip()[-200:])
            except Exception as e:
                log.info("그림 줄이기 실패 (ffmpeg): %s", e)
    try:
        from PIL import Image
    except ImportError:
        return data

    def pil():
        im = Image.open(io.BytesIO(data))
        im = im.convert("RGB")
        if max_ratio and im.height > im.width * max_ratio:
            im = im.crop((0, 0, im.width, int(im.width * max_ratio)))
        if im.width > width:
            im = im.resize((width, max(1, round(im.height * width / im.width))))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82)
        return buf.getvalue()
    try:
        return await asyncio.to_thread(pil)
    except Exception as e:
        log.info("그림 줄이기 실패 (Pillow): %s", e)
        return data


def set_has_thumb(sid, channel, msg):
    with db() as conn:
        conn.execute("UPDATE videos SET has_thumb=1 WHERE source=? AND channel=? AND msg=?", (sid, channel, msg))


# ---------------------------------------------------------------------------
# Telethon 연결
# ---------------------------------------------------------------------------
class TelegramSource:
    def __init__(self, src):
        self.sid = src["id"]
        self.api_id = str(src.get("api_id") or "").strip()
        self.api_hash = str(src.get("api_hash") or "").strip()
        self.phone = str(src.get("phone") or "").strip()
        self.on_lost = None         # 들어갈 수 없게 된 채널을 알리는 곳 (서버가 설정에서 뺀다): on_lost(sid, channel, reason)
        self.lost = {}              # 채널 -> (사유, 시각) - 다시 시도하지 않게 (설정에서 다시 체크하면 풀린다)
        self.set_channels(src)
        self.client = None
        self._connect_lock = asyncio.Lock()
        self._sync_locks = {}
        self._code_hash = None
        self._msgs = OrderedDict()  # (channel, msg) -> Message (썸네일/Range 요청마다 메시지를 다시 받지 않게)
        self._tasks = {}            # 뒤에서 도는 작업 (같은 일을 겹쳐 돌리지 않게 이름으로)
        self._thumb_sem = asyncio.Semaphore(THUMB_CONCURRENCY)
        self._thumb_inflight = {}
        self._link_thumb_fail = {}   # (채널, 메시지) -> 실패한 때 (mp4 주소 미리보기)
        self._dl_sem = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)  # 이 계정으로 동시에 받는 파일 조각 수
        self._zips = OrderedDict()  # (channel, msg) -> (열어 둔 ZipFile, 쪽 목록) - 웹툰 압축 파일
        self._zip_opening = {}      # (channel, msg) -> 여는 중 (목차 읽기, 같은 파일은 한 번만)
        self._meta_cache = OrderedDict()   # (channel, msg) -> 읽은 작품 정보 파일
        if not fast_crypto():
            log.warning("cryptg가 없어 텔레그램 암호화를 순수 파이썬으로 처리합니다 (느림): pip install cryptg")

    def set_channels(self, src):
        """설정에서 고른 채널과 채널마다 정한 종류 (영상만 "video" / 사진만 "image" / 웹툰 "webtoon" / 책 "doc" / 영상+사진 "")"""
        chans = src.get("channels") or []
        self.channels = [int(c["id"]) for c in chans]
        # 빠졌던 채널을 다시 넣었으면(다시 들어감) 풀어 준다 (방금 뺀 직후의 옛 설정으로 불린 것은 빼고)
        for c in self.channels:
            if c in self.lost and time.time() - self.lost[c][1] > 60:
                del self.lost[c]
        self.channels = [c for c in self.channels if c not in self.lost]
        self.kinds = {int(c["id"]): c.get("kind", "") for c in chans if c.get("kind") in CHANNEL_KINDS}
        # 숨긴 채널: 홈·검색·라이브러리 목록에서 빼고, 재생할 곳 고르기(Plex·Shyni의 같은 영상 찾기)에는 그대로
        self.hidden = {int(c["id"]) for c in chans if c.get("hidden")}

    def matches(self, src):
        return (str(src.get("api_id") or "").strip(), str(src.get("api_hash") or "").strip()) == (self.api_id, self.api_hash)

    @property
    def session_path(self):
        return os.path.join(config_store.DATA_DIR, f"telegram_{self.sid}.session")

    async def get_client(self):
        if not self.api_id or not self.api_hash:
            raise TgError("설정에서 Telegram API ID와 API Hash를 넣고 저장해 주세요 (my.telegram.org에서 발급).")
        if not self.api_id.isdigit():
            raise TgError("API ID는 숫자여야 합니다.")
        try:
            from telethon import TelegramClient
        except ImportError as e:
            raise TgError("서버에 telethon이 설치되어 있지 않습니다: pip install -r requirements.txt") from e
        async with self._connect_lock:
            if self.client is None:
                os.makedirs(config_store.DATA_DIR, exist_ok=True)
                skip_gzip_for_big_requests()
                self.client = TelegramClient(self.session_path, int(self.api_id), self.api_hash, receive_updates=False)
            if not self.client.is_connected():
                await self.client.connect()
                try:
                    os.chmod(self.session_path, 0o600)  # 세션 파일 = 계정 열쇠
                except OSError:
                    pass
        return self.client

    async def authorized_client(self):
        client = await self.get_client()
        if not await client.is_user_authorized():
            raise TgError("Telegram 로그인이 필요합니다. 설정에서 로그인해 주세요.")
        return client

    async def close(self):
        if self.client is not None and self.client.is_connected():
            await self.client.disconnect()

    # ----- 로그인 -----
    async def status(self):
        try:
            client = await self.get_client()
            if not await client.is_user_authorized():
                return {"authorized": False, "phone": self.phone, "fast_crypto": fast_crypto()}
            me = await client.get_me()
            name = " ".join(x for x in (getattr(me, "first_name", ""), getattr(me, "last_name", "")) if x)
            return {"authorized": True, "name": name or getattr(me, "username", "") or "", "phone": self.phone,
                    "fast_crypto": fast_crypto()}
        except TgError as e:
            return {"authorized": False, "error": str(e), "phone": self.phone, "fast_crypto": fast_crypto()}

    async def send_code(self, phone=""):
        phone = re.sub(r"[\s-]", "", phone or self.phone)
        if not phone:
            raise TgError("전화번호를 넣어 주세요 (국가번호 포함, 예: +821012345678).")
        client = await self.get_client()
        sent = await client.send_code_request(phone)
        self.phone, self._code_hash = phone, sent.phone_code_hash
        return {"code_sent": True, "phone": phone}

    async def sign_in(self, code="", password=""):
        from telethon.errors import (PasswordHashInvalidError, PhoneCodeExpiredError, PhoneCodeInvalidError,
                                     SessionPasswordNeededError)
        client = await self.get_client()
        try:
            if password:
                await client.sign_in(password=password)
            else:
                if not self._code_hash:
                    raise TgError("먼저 [인증 코드 받기]를 눌러 주세요.")
                await client.sign_in(phone=self.phone, code=re.sub(r"\s", "", code), phone_code_hash=self._code_hash)
        except SessionPasswordNeededError:
            return {"password_required": True}
        except PhoneCodeInvalidError:
            raise TgError("인증 코드가 틀렸습니다.")
        except PhoneCodeExpiredError:
            raise TgError("인증 코드가 만료됐습니다. 다시 받아 주세요.")
        except PasswordHashInvalidError:
            raise TgError("2단계 인증 비밀번호가 틀렸습니다.")
        self._code_hash = None
        return await self.status()

    async def logout(self):
        try:
            client = await self.get_client()
            if await client.is_user_authorized():
                await client.log_out()
        finally:
            await self.close()
            self.client = None
            for suffix in ("", "-journal"):
                try:
                    os.remove(self.session_path + suffix)
                except OSError:
                    pass

    # ----- 채널 -----
    async def list_channels(self):
        client = await self.authorized_client()
        items = []
        async for dialog in client.iter_dialogs():
            ent = dialog.entity
            if _attr_name(ent) != "Channel":
                continue
            items.append({"id": int(ent.id), "title": fix_text(getattr(ent, "title", "") or dialog.name),
                          "username": str(getattr(ent, "username", "") or ""),
                          "kind": "channel" if getattr(ent, "broadcast", False) else "group",
                          "access_hash": str(getattr(ent, "access_hash", 0) or 0)})
        with db() as conn:
            conn.executemany(
                """INSERT INTO peers(source,channel,access_hash,title) VALUES(?,?,?,?)
                   ON CONFLICT(source,channel) DO UPDATE SET access_hash=excluded.access_hash, title=excluded.title""",
                [(self.sid, c["id"], c["access_hash"], c["title"]) for c in items])
        items.sort(key=lambda c: c["title"].lower())
        return [{k: v for k, v in c.items() if k != "access_hash"} for c in items]

    async def peer(self, channel):
        from telethon.tl.types import InputPeerChannel
        with db() as conn:
            row = conn.execute("SELECT access_hash FROM peers WHERE source=? AND channel=?", (self.sid, channel)).fetchone()
        if not row or not int(row["access_hash"] or 0):
            await self.list_channels()
            with db() as conn:
                row = conn.execute("SELECT access_hash FROM peers WHERE source=? AND channel=?", (self.sid, channel)).fetchone()
        if not row:
            raise self._lost(channel, "대화 목록에 없음")
        return InputPeerChannel(int(channel), int(row["access_hash"]))

    def _lost(self, channel, reason):
        """채널을 이번 실행에서 빼고 서버에 알린다. 돌려준 ChannelLost를 raise하면 된다"""
        channel = int(channel)
        first = channel not in self.lost
        self.lost[channel] = (reason, time.time())
        if channel in self.channels:
            self.channels = [c for c in self.channels if c != channel]
        if first:
            log.warning("텔레그램 소스 %s: 채널 %s에 들어갈 수 없어 목록에서 뺍니다 (%s)", self.sid, channel, reason)
            if self.on_lost:
                try:
                    self.on_lost(self.sid, channel, reason)
                except Exception:
                    log.exception("텔레그램 채널 빼기 실패")
        return ChannelLost(channel, reason)

    async def _guard(self, channel, coro):
        """채널을 읽는 요청 - 들어갈 수 없다는 오류면 ChannelLost로 바꾸고 채널을 뺀다"""
        if int(channel) in self.lost:
            coro.close()
            raise ChannelLost(channel, self.lost[int(channel)][0])
        try:
            return await coro
        except ChannelLost:
            raise
        except Exception as e:
            if is_access_lost(e):
                raise self._lost(channel, type(e).__name__) from None
            raise

    # ----- 뒤에서 돌리기 -----
    def background(self, key, make_coro):
        """같은 key의 작업이 이미 돌고 있으면 새로 띄우지 않는다. 실패는 로그만."""
        task = self._tasks.get(key)
        if task and not task.done():
            return task

        async def runner():
            try:
                await make_coro()
            except ChannelLost:
                pass   # (_lost가 이미 경고를 한 번 남겼다)
            except Exception as e:
                log.warning("telegram 뒤 작업 %s 실패: %s", key, e)

        task = self._tasks[key] = asyncio.ensure_future(runner())
        return task

    # ----- 색인 -----
    def _lock(self, channel):
        return self._sync_locks.setdefault(channel, asyncio.Lock())

    def _index(self, channel, items):
        upsert_videos(self.sid, channel, items)
        if items:
            # 채널 전체를 다시 짝짓는 무거운 일 - 여러 채널이 한꺼번에 하면(서버를 켠 뒤 첫 목록 등) 파이썬 하나를 서로 나눠 써서
            # 목록 읽기까지 같이 느려진다. 한 번에 한 채널씩
            with _RELINK_LOCK:
                t0 = time.time()
                link_posters(self.sid, channel)
                link_subs(self.sid, channel)
                link_series(self.sid, channel)
                took = time.time() - t0
            if took > 1:
                log.info("telegram 채널 %s 짝짓기(포스터·자막·시리즈)가 %.1f초 걸림 (새 메시지 %d개)", channel, took, len(items))

    async def _scan(self, channel, **kwargs):
        client = await self.authorized_client()
        items, ids = [], []

        async def read():
            async for msg in client.iter_messages(await self.peer(channel), **kwargs):
                ids.append(int(msg.id))
                item = message_to_media(msg)
                if item:
                    items.append(item)
                    self._remember(channel, msg)
        await self._guard(channel, read())
        # 색인 쓰기와 포스터·자막·시리즈 짝짓기는 채널 전체를 다시 보는 무거운 일이라 따로 도는 스레드에서
        # (예전엔 이 동안 서버 전체가 멈춰서, 뒤에서 새 영상을 받는 동안 목록·재생 요청이 같이 기다렸다)
        await asyncio.to_thread(self._index, channel, items)
        # 새로 찾은 영상의 썸네일은 화면이 달라고 하기 전에 뒤에서 미리 받아 둔다
        wanted = [it["msg"] for it in items if it["has_thumb"]][:THUMB_PREFETCH]
        if wanted:
            self.background(("thumbs", channel, wanted[0]), lambda: self.prefetch_thumbs(channel, wanted))
        return items, ids

    async def prune_deleted(self, channel, batch=100):
        """색인해 둔 메시지가 텔레그램에 아직 있는지 확인해 지워진 것을 색인에서 뺀다 ([목록 새로 고침]).
        새 메시지만 받는 sync_latest로는 지운 것을 알 수 없어서 목록에 그대로 남았다. 뺀 수"""
        ids = await asyncio.to_thread(indexed_ids, self.sid, channel)
        if not ids:
            return 0
        client = await self.authorized_client()
        peer = await self.peer(channel)
        gone = []
        for i in range(0, len(ids), batch):
            part = ids[i:i + batch]

            async def get(part=part):
                return await client.get_messages(peer, ids=part)
            got = await self._guard(channel, get())
            got = list(got) if isinstance(got, (list, tuple)) else [got]
            gone += [m for m, x in zip(part, got) if x is None or type(x).__name__ == "MessageEmpty"]
        # 확인한 것이 모두 없다고 나오면(권한·연결 문제일 수 있음) 지우지 않는다 - 채널을 정말 다 비웠으면 다음에 하나씩 정리
        if len(ids) >= 20 and len(gone) == len(ids):
            log.warning("텔레그램 %s 채널 %s: 색인한 메시지가 모두 없다고 나와 지우지 않았습니다 (권한·연결 확인)", self.sid, channel)
            return 0
        if gone:
            for m in gone:
                self._msgs.pop((channel, int(m)), None)
            await asyncio.to_thread(forget_messages, self.sid, channel, gone)
            log.info("텔레그램 %s 채널 %s: 지워진 메시지 %d개를 목록에서 뺐습니다", self.sid, channel, len(gone))
        return len(gone)

    async def sync_latest(self, channel, force=False):
        """새로 올라온 것 받기 (LATEST_SYNC_SEC 안에 이미 했으면 건너뜀)."""
        async with self._lock(channel):
            st = await asyncio.to_thread(sync_state, self.sid, channel)
            if not force and time.time() - st["latest_at"] < LATEST_SYNC_SEC:
                return
            if st["newest"]:
                _, ids = await self._scan(channel, min_id=st["newest"], limit=None)
                await asyncio.to_thread(save_sync_state, self.sid, channel, newest=max(ids + [st["newest"]]), latest_at=time.time())
            else:
                _, ids = await self._scan(channel, limit=SCAN_BATCH)
                await asyncio.to_thread(save_sync_state, self.sid, channel, newest=max(ids or [0]), oldest=min(ids or [0]),
                                        complete=int(len(ids) < SCAN_BATCH), latest_at=time.time())

    async def sync_older(self, channel):
        """더 오래된 메시지 SCAN_BATCH개 훑기. 끝까지 갔으면 complete."""
        async with self._lock(channel):
            st = await asyncio.to_thread(sync_state, self.sid, channel)
            if st["complete"] or not st["oldest"]:
                return False
            _, ids = await self._scan(channel, offset_id=st["oldest"], limit=SCAN_BATCH)
            await asyncio.to_thread(save_sync_state, self.sid, channel, oldest=min(ids + [st["oldest"]]), complete=int(len(ids) < SCAN_BATCH))
            return bool(ids)

    async def videos(self, channels, offset=0, limit=40, q="", sort="latest", fill=True, user="", kind="", group=False):
        """목록. 이미 색인한 채널은 DB에서 바로 돌려주고 새 영상 받기는 뒤에서 한다 (기다리지 않음).

        - 처음 보는 채널만 첫 SCAN_BATCH개를 받을 때까지 기다린다 (보여줄 게 없으니까)
        - 채널 하나를 최신순으로 내려 보다가 이 페이지에 보여 줄 것이 하나도 없을 때만 오래된 쪽을 기다려서 채운다.
          조금이라도 있으면 바로 돌려주고 오래된 쪽은 뒤에서 훑는다 -> 다음 스크롤 때 나온다.
          (예전엔 한 페이지(60개)를 다 채울 때까지 텔레그램을 기다렸다 - 회차를 시리즈로 묶는 목록은 늘 60개보다 적어서
          채널을 끝까지 훑기 전까지는 목록을 열 때마다 몇 초씩 기다렸다)
        - fill=False(홈 줄)면 오래된 쪽은 건드리지 않는다
        """
        t0 = time.time()
        channels = [c for c in channels if c in self.channels] if self.channels else []
        syncing = False
        # (DB 읽기는 따로 도는 스레드에서 - 이벤트 루프에서 하면 DB가 바쁠 때 서버의 모든 요청이 같이 멈춘다)
        states = await asyncio.to_thread(sync_states, self.sid, channels)
        for c in channels:
            st = states[c]
            if not st["newest"]:
                try:
                    await self.sync_latest(c)
                except TgError:
                    raise
                except Exception as e:  # 네트워크 문제여도 다른 채널은 보여준다
                    log.warning("telegram 첫 색인 %s 실패: %s", c, e)
            elif time.time() - st["latest_at"] >= LATEST_SYNC_SEC:
                self.background(("latest", c), lambda c=c: self.sync_latest(c))
                syncing = True
        if HIDE_BL and await asyncio.to_thread(meta_flags_pending, self.sid, channels):
            self.background(("meta_flags",), self.scan_meta_flags)
        # 색인 조회는 따로 도는 스레드에서 (큰 채널은 수백 ms - 그동안 서버의 다른 요청이 멈추지 않게)
        counts = {}
        t_wait = time.time() - t0
        rows, total = await asyncio.to_thread(query_videos, self.sid, channels, offset, limit, q, sort, user, kind, self.kinds, group, counts)
        t_query = time.time() - t0 - t_wait
        if fill and len(channels) == 1 and not q and sort == "latest":
            ch = channels[0]
            for _ in range(OLDER_BATCHES_PER_PAGE):
                if rows:
                    break
                more = await self.sync_older(ch)
                # 더 받을 게 없다고 해도 다시 읽는다 - 뒤에서 돌던 훑기가 기다리는 사이에 채널 끝까지 채워 두었을 수 있다
                rows, total = await asyncio.to_thread(query_videos, self.sid, channels, offset, limit, q, sort, user, kind, self.kinds, group, counts)
                if not more:
                    break
        states = await asyncio.to_thread(sync_states, self.sid, channels)
        if fill and len(channels) == 1 and not q and sort == "latest":
            ahead = total - (offset + counts.get("raw", len(rows)))
            if ahead < limit * 2 and not states[channels[0]]["complete"]:
                self.background(("older", channels[0]), lambda ch=channels[0]: self.sync_older(ch))
        complete = all(states[c]["complete"] for c in channels)
        took = time.time() - t0
        if took > 2:
            log.info("telegram 목록이 %.1f초 걸림 (채널 %s, offset %s, 받은 %s개 · 첫 색인·상태 %.1f초, 목록 읽기 %.1f초, 그 밖 %.1f초)",
                     took, channels, offset, len(rows), t_wait, t_query, took - t_wait - t_query)
        # 다음 쪽은 DB에서 읽은 행 수만큼 뒤에서 (나눈 조각을 합쳐 카드가 줄어도 - 합친 카드 수로 넘기면 앞의 영화가 다시 나온다)
        raw = counts.get("raw", len(rows))
        raw_total = total + counts.get("dropped", 0)
        return {"items": rows, "total": total, "next_offset": offset + raw,
                "more": (offset + raw < raw_total) or not complete, "syncing": syncing}

    # ----- 파일 -----
    def _remember(self, channel, msg):
        if (getattr(msg, "document", None) or getattr(msg, "video", None) or getattr(msg, "photo", None)) is None:
            return
        key = (channel, int(msg.id))
        self._msgs[key] = msg
        self._msgs.move_to_end(key)
        while len(self._msgs) > MSG_CACHE_SIZE:
            self._msgs.popitem(last=False)

    async def _message(self, channel, msg, fresh=False):
        key = (channel, int(msg))
        if not fresh and key in self._msgs:
            self._msgs.move_to_end(key)
            return self._msgs[key]
        client = await self.authorized_client()

        async def get():
            return await client.get_messages(await self.peer(channel), ids=int(msg))
        m = await self._guard(channel, get())
        if not m or type(m).__name__ == "MessageEmpty":
            await asyncio.to_thread(forget_messages, self.sid, channel, [msg])   # 지워진 것 - 목록에서도 뺀다
            raise TgError("텔레그램에서 이 메시지를 찾을 수 없습니다 (지워져서 목록에서 뺐습니다).")
        self._remember(channel, m)
        return m

    async def _document(self, channel, msg, fresh=False):
        m = await self._message(channel, msg, fresh=fresh)
        doc = getattr(m, "document", None) or getattr(m, "video", None)
        if doc is None:
            raise TgError("이 메시지에 동영상 파일이 없습니다.")
        return doc

    async def iter_range(self, channel, msg, start, length):
        """[start, start+length) 바이트를 조각으로. 파일 참조가 만료되면 메시지를 다시 받아 한 번 더."""
        from telethon.errors import FileReferenceExpiredError
        client = await self.authorized_client()
        sent, fresh = 0, False
        while True:
            doc = await self._document(channel, msg, fresh=fresh)
            try:
                async for chunk in client.iter_download(doc, offset=start + sent, request_size=STREAM_CHUNK,
                                                        chunk_size=STREAM_CHUNK, file_size=int(doc.size)):
                    chunk = bytes(chunk[:length - sent])
                    sent += len(chunk)
                    yield chunk
                    if sent >= length:
                        return
                return
            except FileReferenceExpiredError:
                if fresh:
                    raise
                fresh = True

    async def iter_cached(self, channel, msg, start, length, size, duration=0):
        """iter_range와 같지만 media_cache를 거친다: 512KB 조각으로 받아 디스크에 남기고(캐시를 켰으면),
        재생 중에는 앞쪽 몇 분을 여러 조각씩 동시에 미리 받는다. 경계에 맞춘 요청이라 Telethon이 앞부분을
        버리려고 더 받는 일도 없다."""
        st = self._streamer(channel, msg, size, duration)
        async for piece in st.iter_range(start, length):
            yield piece

    async def warm_head(self, channel, msg, size, duration=0, nbytes=WARM_HEAD_BYTES):
        """앞부분 몇 MB만 받아 캐시에 둔다 (곧 이어 볼 다음 회차). 그 뒤쪽 미리 받기는 하지 않는다"""
        st = self._streamer(channel, msg, size, duration)
        last = min(st.last_block, max(0, (min(int(size), nbytes) - 1) // media_cache.BLOCK))
        await asyncio.gather(*(st.block(bi) for bi in range(last + 1)))

    def _streamer(self, channel, msg, size, duration=0):
        async def fetch(bi):
            off = bi * media_cache.BLOCK
            want = min(media_cache.BLOCK, size - off)
            buf = bytearray()
            async for chunk in self.iter_range(channel, msg, off, want):
                buf += chunk
            if len(buf) != want:
                raise TgError("텔레그램에서 파일 조각을 다 받지 못했습니다.")
            return bytes(buf)

        # 크기까지 키에 넣는다 - 메시지를 고쳐 다른 파일로 바꾸면 다른 캐시
        st = media_cache.streamer(f"tg:{self.sid}:{int(channel)}:{int(msg)}:{int(size)}", size, fetch,
                                  meta={"source": self.sid, "title": f"{channel}/{msg}"},
                                  bytes_per_sec=(size / duration) if duration else 0,
                                  concurrency=3, burst=6, limiter=self._dl_sem)
        return st

    def _thumb_path(self, channel, msg):
        return os.path.join(config_store.DATA_DIR, "telegram_thumbs", self.sid, f"{int(channel)}_{int(msg)}.jpg")

    def _sub_path(self, channel, msg):
        return os.path.join(config_store.DATA_DIR, "telegram_subs", self.sid, f"{int(channel)}_{int(msg)}.bin")

    async def subtitle_bytes(self, channel, msg):
        """자막 파일 내용 (작아서 통째로 받고 data/telegram_subs/에 둔다)"""
        path = self._sub_path(channel, msg)
        if os.path.exists(path):
            with open(path, "rb") as f:
                return f.read()
        client = await self.authorized_client()
        m = await self._message(channel, msg)
        data = await client.download_media(m, file=bytes)
        if not data:
            raise TgError("자막 파일을 받지 못했습니다.")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        os.replace(path + ".tmp", path)
        return data

    async def thumbnail(self, channel, msg):
        """썸네일 파일 경로. 같은 썸네일을 여러 요청이 동시에 달라고 해도 한 번만 받는다."""
        path = self._thumb_path(channel, msg)
        if os.path.exists(path):
            if os.path.getsize(path) > THUMB_MAX_BYTES:
                await self._shrink_file(path, width=360, max_ratio=1.5)   # 예전에 원본 그대로 넣어 둔 웹툰 첫 쪽
            return path
        key = (channel, int(msg))
        fut = self._thumb_inflight.get(key)
        if fut is None:
            fut = self._thumb_inflight[key] = asyncio.ensure_future(self._fetch_thumb(channel, msg, path))
            fut.add_done_callback(lambda _f: self._thumb_inflight.pop(key, None))
        return await asyncio.shield(fut)

    async def _fetch_thumb(self, channel, msg, path):
        async with self._thumb_sem:
            if os.path.exists(path):
                return path
            url = await asyncio.to_thread(video_url, self.sid, channel, msg)
            if url:   # mp4 주소 글: 텔레그램 썸네일이 없다 - 영상에서 한 장 떠서 저장 (다음부터는 저장한 것)
                await self._link_thumb(channel, msg, url, path)
                return path
            client = await self.authorized_client()
            m = await self._message(channel, msg)
            data = await client.download_media(m, file=bytes, thumb=-1)
            if not data:
                raise TgError("미리보기 이미지가 없습니다.")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
            return path

    async def _link_thumb(self, channel, msg, url, path):
        """mp4 주소에서 ffmpeg로 한 장(1초 지점, 짧으면 첫 장)을 떠서 가로 480으로 저장. 실패하면 한 시간 뒤에 다시"""
        from . import transcode
        key = (int(channel), int(msg))
        if time.time() - self._link_thumb_fail.get(key, 0) < LINK_THUMB_RETRY_SEC:
            raise TgError("미리보기를 만들지 못했습니다 (잠시 뒤에 다시).")
        ff = transcode.ffmpeg_path()
        if not ff:
            raise TgError("서버에 ffmpeg가 없어 mp4 미리보기를 만들 수 없습니다.")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp.jpg"
        why = ""
        for at in ("1", "0"):
            web = ["-user_agent", "Mozilla/5.0"] if url.startswith(("http://", "https://")) else []
            args = [ff, "-nostdin", "-hide_banner", "-loglevel", "error", *web,
                    "-ss", at, "-i", url, "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", "-y", tmp]
            proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            try:
                _, err = await asyncio.wait_for(proc.communicate(), LINK_THUMB_TIMEOUT)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                why = "시간 초과"
                break
            if proc.returncode == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 0:
                os.replace(tmp, path)
                self._link_thumb_fail.pop(key, None)
                return path
            why = (err or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or ["알 수 없음"]
            why = why[0][:200]
        if os.path.exists(tmp):
            os.remove(tmp)
        self._link_thumb_fail[key] = time.time()
        log.info("telegram %s/%s mp4 미리보기 실패: %s", channel, msg, why)
        raise TgError(f"미리보기를 만들지 못했습니다: {why}")

    # ----- 사진 원본 (뷰어) -----
    IMAGE_CACHE_MAX = 1024 * 1024 * 1024  # 받아 둔 사진 원본은 합쳐서 1GB까지 (넘으면 오래 안 본 것부터 지움)

    def _image_dir(self):
        return os.path.join(config_store.DATA_DIR, "telegram_images", self.sid)

    async def image(self, channel, msg, row):
        """사진 원본 파일 경로. 처음 한 번 텔레그램에서 받아 디스크에 두고, 같은 사진을 동시에 달라고 해도 한 번만."""
        ext = {"image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/bmp": ".bmp",
               "image/avif": ".avif", "image/heic": ".heic", "image/heif": ".heif"}.get(row.get("mime"), ".jpg")
        path = os.path.join(self._image_dir(), f"{int(channel)}_{int(msg)}{ext}")
        if os.path.exists(path):
            os.utime(path)  # 최근에 본 사진 (캐시 정리 순서)
            return path
        if int(row.get("size") or 0) > IMAGE_MAX_BYTES:
            raise TgError(f"이미지 파일이 너무 큽니다 ({int(row['size']) // (1024 * 1024)}MB). 텔레그램 앱에서 열어 주세요.")
        key = ("img", channel, int(msg))
        fut = self._thumb_inflight.get(key)
        if fut is None:
            fut = self._thumb_inflight[key] = asyncio.ensure_future(self._fetch_image(channel, msg, path))
            fut.add_done_callback(lambda _f: self._thumb_inflight.pop(key, None))
        return await asyncio.shield(fut)

    async def _fetch_image(self, channel, msg, path):
        from telethon.errors import FileReferenceExpiredError
        client = await self.authorized_client()
        async with self._dl_sem:
            try:
                data = await client.download_media(await self._message(channel, msg), file=bytes)
            except FileReferenceExpiredError:
                data = await client.download_media(await self._message(channel, msg, fresh=True), file=bytes)
        if not data:
            raise TgError("텔레그램에서 이미지를 받지 못했습니다.")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        await asyncio.to_thread(self._trim_images)
        return path

    def _trim_images(self):
        folder = self._image_dir()
        try:
            files = [(e.stat().st_mtime, e.stat().st_size, e.path) for e in os.scandir(folder) if e.is_file()]
        except OSError:
            return
        total = sum(f[1] for f in files)
        for _mtime, size, path in sorted(files):
            if total <= self.IMAGE_CACHE_MAX:
                break
            try:
                os.remove(path)
                total -= size
            except OSError:
                pass

    # ----- 웹툰 압축 파일 -----
    # 통째로 받지 않는다: 파일 맨 끝의 목차만 먼저 받아 쪽 목록을 만들고, 보는 쪽의 그림 부분만 받는다 (첫 쪽이 1~2초).
    # 받는 것은 media_cache 조각이라 디스크 캐시에 남고, 앞쪽은 여러 조각씩 동시에 미리 받는다 (영상 재생과 같은 길).
    ZIPS_OPEN_MAX = 12

    def book_path(self, channel, msg):
        """예전 방식으로 통째로 받아 둔 파일 (있으면 그것을 씀)"""
        return os.path.join(config_store.DATA_DIR, "telegram_books", self.sid, f"{int(channel)}_{int(msg)}.zip")

    async def book_open(self, channel, msg, row):
        """(ZipFile, 쪽 목록 [(ZipInfo, 이름)])"""
        key = (int(channel), int(msg))
        hit = self._zips.get(key)
        if hit:
            self._zips.move_to_end(key)
            return hit
        fut = self._zip_opening.get(key)
        if fut is None:
            fut = self._zip_opening[key] = asyncio.ensure_future(self._book_open(channel, msg, row))
            fut.add_done_callback(lambda _f: self._zip_opening.pop(key, None))
        return await asyncio.shield(fut)

    async def _book_open(self, channel, msg, row):
        key = (int(channel), int(msg))
        path = self.book_path(channel, msg)
        if os.path.exists(path):
            zf = await _zip_job(_open_zip, path)
        else:
            size = int(row.get("size") or 0)
            if size > BOOK_MAX_BYTES:
                raise TgError(f"압축 파일이 너무 큽니다 ({size // (1024 * 1024)}MB). 텔레그램 앱에서 받아 주세요.")
            if size <= 0:
                raise TgError("압축 파일 크기를 알 수 없습니다.")
            await self.authorized_client()
            remote = RemoteFile(self._streamer(channel, msg, size), asyncio.get_running_loop())
            zf = await _zip_job(_open_zip, remote)
        pages = zip_pages(zf)
        if not pages:
            zf.close()
            raise TgError("압축 파일 안에 그림(jpg/png/webp/gif)이 없습니다.")
        self._zips[key] = (zf, pages)
        while len(self._zips) > self.ZIPS_OPEN_MAX:
            _k, (old, _p) = self._zips.popitem(last=False)
            old.close()
        if not os.path.exists(self._thumb_path(channel, msg)):
            asyncio.ensure_future(self._book_cover(channel, msg, row))
        return zf, pages

    async def book_page(self, channel, msg, row, n):
        zf, pages = await self.book_open(channel, msg, row)
        return await _zip_job(zip_read, zf, pages, n)

    async def book_warm(self, channel, msg, row, first=3):
        """곧 볼 다음 화: 목차와 앞쪽 몇 장을 미리 받아 둔다"""
        try:
            zf, pages = await self.book_open(channel, msg, row)
            for n in range(min(first, len(pages))):
                await _zip_job(zip_read, zf, pages, n)
        except Exception as e:  # 미리 받기라 실패해도 볼 때 다시
            log.info("telegram 웹툰 %s/%s 미리 받기 실패: %s", channel, msg, e)

    async def _shrink_file(self, path, width, max_ratio=None):
        """디스크의 그림을 줄여서 바꿔 놓는다 (같은 파일을 동시에 여러 번 줄이지 않게)"""
        key = ("shrink", path)
        fut = self._thumb_inflight.get(key)
        if fut is None:
            async def run():
                with open(path, "rb") as f:
                    data = f.read()
                small = await shrink_image(data, width, max_ratio)
                if small is not data and len(small) < len(data):
                    with open(path + ".tmp", "wb") as f:
                        f.write(small)
                    os.replace(path + ".tmp", path)
            fut = self._thumb_inflight[key] = asyncio.ensure_future(run())
            fut.add_done_callback(lambda _f: self._thumb_inflight.pop(key, None))
        try:
            await asyncio.shield(fut)
        except Exception as e:
            log.info("그림 줄이기 실패 %s: %s", path, e)

    async def _book_cover(self, channel, msg, row):
        """썸네일이 없는 압축 파일은 첫 쪽(위쪽, 2:3)을 작게 줄여 카드 그림으로"""
        thumb = self._thumb_path(channel, msg)
        try:
            data, _mime = await self.book_page(channel, msg, row, 0)
        except Exception:
            return
        if os.path.exists(thumb):
            return
        data = await shrink_image(data, width=360, max_ratio=1.5)
        if len(data) > 4 * 1024 * 1024:
            return
        os.makedirs(os.path.dirname(thumb), exist_ok=True)
        with open(thumb + ".tmp", "wb") as f:
            f.write(data)
        os.replace(thumb + ".tmp", thumb)
        set_has_thumb(self.sid, channel, msg)

    async def scan_meta_flags(self):
        """BL·GL 숨기기를 켰을 때: 아직 안 읽어 본 작품 정보 파일들을 읽어 장르를 기억 (하나씩, 뒤에서)"""
        pending = meta_flags_pending(self.sid, self.channels)
        if pending:
            await self.authorized_client()   # 로그인이 안 됐으면 여기서 멈춘다 (파일을 "못 읽음"으로 적지 않게)
        for channel, msg in pending:
            try:
                await self.file_meta(channel, msg)
            except Exception as e:   # 모양이 틀린 파일 따위 - BL·GL 아님으로 적고 다음 파일로
                log.warning("작품 정보 파일 %s/%s 읽기 실패: %s", channel, msg, e)
                set_meta_flag(self.sid, channel, msg, 0)

    async def file_meta(self, channel, msg, with_cover=False):
        """작품 정보 파일을 읽은 결과 (메시지마다 한 번만 읽어 기억 - 표지 base64가 든 큰 YAML은 읽는 데 시간이 걸린다).
        with_cover=False면 base64 표지(data:)는 빼고 (화면에는 /series-cover로 작게 줄인 것을 쓴다)"""
        key = (int(channel), int(msg))
        meta = self._meta_cache.get(key)
        if meta is None:
            data = await self.subtitle_bytes(channel, msg)
            meta = await asyncio.to_thread(parse_meta, data)
            self._meta_cache[key] = meta
            set_meta_flag(self.sid, channel, msg, is_bl_meta(meta))
            while len(self._meta_cache) > 64:
                self._meta_cache.popitem(last=False)
        if not with_cover and str(meta.get("cover", "")).startswith("data:"):
            meta = {**meta, "cover": "embedded"}
        return meta

    # ----- 작품 표지 (작품 정보 파일의 표지 주소/그림) -----
    _cover_fail = {}

    def _series_cover_path(self, channel, key):
        h = hashlib.sha1(f"{int(channel)}:{key}".encode()).hexdigest()[:20]
        return os.path.join(config_store.DATA_DIR, "telegram_thumbs", self.sid, f"cover2_{h}.jpg")   # (예전 series_* 는 잘린 그림일 수 있어 안 씀)

    async def series_cover(self, http, channel, key):
        """작품 정보 파일(웹툰명.yaml)의 표지를 받아 두고 그 파일 경로. 없거나 못 받으면 None (실패는 한 시간 기억)"""
        path = self._series_cover_path(channel, key)
        if os.path.exists(path):
            return path
        fk = (self.sid, int(channel), key)
        if time.time() - self._cover_fail.get(fk, 0) < 3600:
            return None
        try:
            mmsg = series_meta_file(self.sid, channel, key)
            cover = (await self.file_meta(channel, mmsg, with_cover=True)).get("cover") if mmsg else None
            data = None
            if cover and cover.startswith("data:image/"):
                data = base64.b64decode(cover.split(",", 1)[1])
            elif cover:
                from aiohttp import ClientTimeout
                async with http.get(cover, timeout=ClientTimeout(total=30), headers={"User-Agent": "Mozilla/5.0"}) as r:
                    if r.status == 200 and r.content_type.startswith("image/"):
                        # 끝까지 다 받는다 (content.read(n)은 지금 와 있는 만큼만 돌려줘서 그림이 잘려 저장됐었다)
                        buf = bytearray()
                        async for chunk in r.content.iter_chunked(64 * 1024):
                            buf += chunk
                            if len(buf) > 8 * 1024 * 1024:
                                raise TgError("표지 그림이 너무 큽니다.")
                        if r.content_length and len(buf) != r.content_length:
                            raise TgError("표지를 끝까지 받지 못했습니다.")
                        data = bytes(buf)
            if not data:
                raise TgError("표지가 없습니다.")
            data = await shrink_image(data, width=480)   # 원본 표지는 수 MB일 수 있다 -> 카드·포스터 크기로
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".tmp", "wb") as f:
                f.write(data)
            os.replace(path + ".tmp", path)
            return path
        except Exception as e:
            log.info("telegram 작품 표지 %s/%s 받기 실패: %s", channel, key, e)
            self._cover_fail[fk] = time.time()
            return None

    async def prefetch_thumbs(self, channel, msgs):
        for mid in msgs:
            if not os.path.exists(self._thumb_path(channel, mid)):
                try:
                    await self.thumbnail(channel, mid)
                except Exception as e:  # 하나 실패해도 나머지는 계속
                    log.debug("telegram 썸네일 미리 받기 %s/%s 실패: %s", channel, mid, e)
