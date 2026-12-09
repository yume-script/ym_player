"""네트워크 리시버 (DLNA / UPnP MediaRenderer) - 재생 중인 소리를 집 안의 네트워크 리시버(AV 리시버·네트워크 스피커)로 보낸다.

- 찾기: SSDP M-SEARCH (멀티캐스트 239.255.255.250:1900 + 설정에 적은 주소로 직접). 도커 bridge 네트워크에서는 멀티캐스트가
  밖으로 안 나가므로 network_mode: host 로 띄우거나 설정에 리시버 주소(IP 또는 설명서 주소)를 적는다.
- 보내기: 재생기가 트는 주소를 이 서버의 ffmpeg가 받아 MP3(기본 320k)로 바꿔 /cast/{토큰}.mp3 로 내보내고,
  리시버에 SetAVTransportURI + Play (UPnP AVTransport) 로 그 주소를 알려 준다. 리시버가 직접 받아 재생한다.
- 소리 크기: RenderingControl SetVolume / GetVolume.
- 리시버는 로그인할 수 없으므로 /cast/{토큰}.mp3 는 로그인 없이 열린다 - 토큰은 보낼 때마다 새로 만들고 끊으면 지운다.
"""
import asyncio
import logging
import re
import secrets
import socket
import time
import xml.etree.ElementTree as ET
from html import escape
from urllib.parse import urljoin, urlparse

import aiohttp

log = logging.getLogger(__name__)

SSDP_ADDR = ("239.255.255.250", 1900)
ST_RENDERER = "urn:schemas-upnp-org:device:MediaRenderer:1"
AVT = "urn:schemas-upnp-org:service:AVTransport:1"
RC = "urn:schemas-upnp-org:service:RenderingControl:1"
DISCOVER_CACHE_SEC = 60
DLNA_FEATURES = "DLNA.ORG_PN=MP3;DLNA.ORG_OP=00;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"
BITRATES = (128, 192, 256, 320)


def clean_settings(raw):
    """설정 > 네트워크 리시버: receivers(직접 적은 주소들), base_url(리시버가 이 서버를 부를 주소), bitrate"""
    raw = raw if isinstance(raw, dict) else {}
    recv = raw.get("receivers") or []
    if isinstance(recv, str):
        recv = re.split(r"[\s,]+", recv)
    out = []
    for r in recv:
        r = str(r or "").strip()[:300]
        if not r:
            continue
        if not re.match(r"^(https?://[^\s]+|[\w.-]+(:\d+)?)$", r):
            raise ValueError(f"리시버 주소는 IP(예: 192.168.0.50) 또는 http://… 설명서 주소로: {r}")
        if r not in out:
            out.append(r)
    base = str(raw.get("base_url") or "").strip().rstrip("/")[:300]
    if base and not re.match(r"^https?://[^\s/]+$", base):
        raise ValueError("리시버가 부를 YMP 주소는 http://IP:포트 형식으로 (예: http://192.168.0.31:8899)")
    try:
        br = int(raw.get("bitrate") or 320)
    except (TypeError, ValueError):
        br = 320
    return {"receivers": out[:30], "base_url": base, "bitrate": br if br in BITRATES else 320}


# ---------------------------------------------------------------------------
# 찾기 (SSDP) + 설명서
# ---------------------------------------------------------------------------
class _Ssdp(asyncio.DatagramProtocol):
    def __init__(self):
        self.found = {}

    def datagram_received(self, data, addr):
        m = re.search(rb"^location:\s*(\S+)", data, re.I | re.M)
        if m:
            self.found.setdefault(m.group(1).decode("utf-8", "replace").strip(), addr[0])


async def ssdp_search(hosts=(), timeout=2.0, multicast=True):
    """M-SEARCH (멀티캐스트 + hosts에 직접) -> 설명서 주소(LOCATION) 목록"""
    loop = asyncio.get_running_loop()
    proto = _Ssdp()
    transport, _ = await loop.create_datagram_endpoint(lambda: proto, family=socket.AF_INET, local_addr=("0.0.0.0", 0))
    try:
        sock = transport.get_extra_info("socket")
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        except OSError:
            pass
        msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
               f"ST: {ST_RENDERER}\r\n\r\n").encode()
        dests = ([SSDP_ADDR] if multicast else []) + [(h, p) for h, p in hosts]
        for _ in range(2):
            for d in dests:
                try:
                    transport.sendto(msg, d)
                except OSError as e:
                    log.debug("[리시버] M-SEARCH %s 실패: %s", d, e)
            await asyncio.sleep(timeout / 2)
    finally:
        transport.close()
    return list(proto.found)


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _child_text(el, name):
    for c in el:
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def parse_description(text, location):
    """UPnP 설명서(XML) -> {id, name, model, location, avt, rc} (AVTransport가 없으면 None)"""
    root = ET.fromstring(text)
    base = location
    for el in root.iter():
        if _local(el.tag) == "URLBase" and (el.text or "").strip():
            base = el.text.strip()
    devices = [el for el in root.iter() if _local(el.tag) == "device"]
    if not devices:
        return None
    dev = next((d for d in devices if "MediaRenderer" in _child_text(d, "deviceType")), devices[0])
    avt = rc = ""
    for d in [dev] + devices:
        for el in d.iter():
            if _local(el.tag) != "service":
                continue
            st, ctl = _child_text(el, "serviceType"), _child_text(el, "controlURL")
            if not ctl:
                continue
            if st.startswith("urn:schemas-upnp-org:service:AVTransport:") and not avt:
                avt = urljoin(base, ctl)
            elif st.startswith("urn:schemas-upnp-org:service:RenderingControl:") and not rc:
                rc = urljoin(base, ctl)
    if not avt:
        return None
    name = _child_text(dev, "friendlyName") or urlparse(location).hostname or location
    model = " ".join(x for x in (_child_text(dev, "manufacturer"), _child_text(dev, "modelName")) if x)
    return {"id": _child_text(dev, "UDN") or location, "name": name, "model": model, "location": location, "avt": avt, "rc": rc}


async def describe(session, location, timeout=5):
    async with session.get(location, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
        r.raise_for_status()
        return parse_description(await r.text(errors="replace"), location)


def _host_targets(entries):
    """설정의 리시버 주소 -> (직접 M-SEARCH 할 (ip, 1900) 목록, 바로 읽을 설명서 주소 목록)"""
    hosts, locs = [], []
    for e in entries:
        if e.startswith(("http://", "https://")):
            locs.append(e)
        else:
            h, _, p = e.partition(":")
            hosts.append((h, int(p) if p.isdigit() else 1900))
    return hosts, locs


# ---------------------------------------------------------------------------
# 제어 (SOAP)
# ---------------------------------------------------------------------------
async def soap(session, url, service, action, args, timeout=8):
    inner = "".join(f"<{k}>{escape(str(v), quote=False)}</{k}>" for k, v in args.items())
    body = ('<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            f'<s:Body><u:{action} xmlns:u="{service}">{inner}</u:{action}></s:Body></s:Envelope>')
    headers = {"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{service}#{action}"'}
    async with session.post(url, data=body.encode("utf-8"), headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
        text = await r.text(errors="replace")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        root = None
    if r.status >= 400:
        desc = ""
        if root is not None:
            desc = next((el.text for el in root.iter() if _local(el.tag) in ("errorDescription", "faultstring") and el.text), "")
        raise RuntimeError(f"리시버가 {action}을 거절했습니다 ({r.status}{' ' + desc if desc else ''})")
    out = {}
    if root is not None:
        for el in root.iter():
            if _local(el.tag) == f"{action}Response":
                out = {_local(c.tag): (c.text or "") for c in el}
    return out


def didl(url, title, mime="audio/mpeg"):
    """SetAVTransportURI에 같이 보내는 곡 정보 (DIDL-Lite)"""
    return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            f'<item id="ymp" parentID="0" restricted="1"><dc:title>{escape(title or "YM Player")}</dc:title>'
            '<upnp:class>object.item.audioItem.musicTrack</upnp:class>'
            f'<res protocolInfo="http-get:*:{mime}:{DLNA_FEATURES}">{escape(url)}</res></item></DIDL-Lite>')


def lan_ip_towards(host):
    """host(리시버)로 나가는 이 서버의 IP (UDP connect - 실제로 보내지는 않음)"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host, 1900))
            return s.getsockname()[0]
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# 보내기 (사용자마다 한 리시버)
# ---------------------------------------------------------------------------
class CastManager:
    def __init__(self):
        self.found = {}          # id -> 리시버
        self.found_at = 0
        self.sessions = {}       # 토큰 -> 보내는 중
        self.by_user = {}        # 사용자명 -> 토큰
        self._lock = asyncio.Lock()

    async def discover(self, settings, refresh=False, timeout=2.0, multicast=True):
        async with self._lock:
            if not refresh and self.found and time.time() - self.found_at < DISCOVER_CACHE_SEC:
                return list(self.found.values())
            hosts, locs = _host_targets(settings.get("receivers") or [])
            try:
                locs += await ssdp_search(hosts, timeout, multicast)
            except OSError as e:
                log.info("[리시버] 찾기 실패: %s", e)
            found = {}
            async with aiohttp.ClientSession() as s:
                res = await asyncio.gather(*(describe(s, loc) for loc in dict.fromkeys(locs)), return_exceptions=True)
            for loc, r in zip(dict.fromkeys(locs), res):
                if isinstance(r, Exception) or not r:
                    log.info("[리시버] %s 설명서를 읽지 못했습니다: %s", loc, r)
                    continue
                found[r["id"]] = r
            self.found, self.found_at = found, time.time()
            return list(found.values())

    def session_of(self, user):
        tok = self.by_user.get(user)
        return self.sessions.get(tok) if tok else None

    async def start(self, user, receiver, src, headers, start, live, title, base_url, bitrate):
        """receiver(dict)로 src를 보내기 시작 - 이전 것은 정리. -> 세션"""
        await self.stop(user, tell=False)
        tok = secrets.token_urlsafe(18)
        url = f"{base_url}/cast/{tok}.mp3"
        sess = {"token": tok, "user": user, "receiver": receiver, "src": src, "headers": headers or {},
                "start": max(0.0, float(start or 0)) if not live else 0.0, "live": bool(live), "title": title or "YM Player",
                "bitrate": bitrate, "url": url, "since": time.time(), "error": "", "procs": set()}
        self.sessions[tok] = sess
        self.by_user[user] = tok
        try:
            async with aiohttp.ClientSession() as s:
                try:
                    await soap(s, receiver["avt"], AVT, "Stop", {"InstanceID": 0}, timeout=4)
                except Exception:  # noqa: BLE001 - 멈춰 있으면 거절하는 리시버도 있다
                    pass
                await soap(s, receiver["avt"], AVT, "SetAVTransportURI",
                           {"InstanceID": 0, "CurrentURI": url, "CurrentURIMetaData": didl(url, sess["title"])})
                await soap(s, receiver["avt"], AVT, "Play", {"InstanceID": 0, "Speed": 1})
        except Exception:
            self._drop(tok)
            raise
        return sess

    def _drop(self, tok):
        sess = self.sessions.pop(tok, None)
        if not sess:
            return
        if self.by_user.get(sess["user"]) == tok:
            self.by_user.pop(sess["user"], None)
        for p in list(sess["procs"]):
            if p.returncode is None:
                try:
                    p.kill()
                except ProcessLookupError:
                    pass

    async def stop(self, user, tell=True):
        sess = self.session_of(user)
        if not sess:
            return False
        self._drop(sess["token"])
        if tell:
            try:
                async with aiohttp.ClientSession() as s:
                    await soap(s, sess["receiver"]["avt"], AVT, "Stop", {"InstanceID": 0}, timeout=5)
            except Exception as e:  # noqa: BLE001
                log.info("[리시버] 멈추기 실패: %s", e)
        return True

    async def volume(self, user, value=None):
        """value가 있으면 소리 크기를 바꾸고, 지금 값(0~100)을 돌려준다"""
        sess = self.session_of(user)
        if not sess or not sess["receiver"].get("rc"):
            raise RuntimeError("소리 크기를 바꿀 수 없는 리시버입니다")
        rc = sess["receiver"]["rc"]
        async with aiohttp.ClientSession() as s:
            if value is not None:
                v = max(0, min(100, int(value)))
                await soap(s, rc, RC, "SetVolume", {"InstanceID": 0, "Channel": "Master", "DesiredVolume": v})
                return v
            r = await soap(s, rc, RC, "GetVolume", {"InstanceID": 0, "Channel": "Master"})
            try:
                return int(r.get("CurrentVolume", "0"))
            except ValueError:
                return 0

    def ffmpeg_args(self, ffmpeg, sess):
        args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
        if sess["headers"]:
            args += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in sess["headers"].items())]
        if sess["live"]:
            args += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
        elif sess["start"] > 0:
            args += ["-ss", f"{sess['start']:.2f}"]
        args += ["-protocol_whitelist", "http,https,tcp,tls,crypto,httpproxy", "-i", sess["src"], "-vn", "-sn", "-dn", "-ac", "2", "-ar", "44100",
                 "-c:a", "libmp3lame", "-b:a", f"{sess['bitrate']}k", "-f", "mp3", "pipe:1"]
        return args

    def public(self, sess):
        if not sess:
            return None
        r = sess["receiver"]
        return {"receiver": {"id": r["id"], "name": r["name"], "model": r.get("model", "")}, "title": sess["title"],
                "since": int(sess["since"]), "error": sess["error"], "volume": bool(r.get("rc"))}
