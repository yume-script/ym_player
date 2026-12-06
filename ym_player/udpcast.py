"""멀티캐스트 IPTV 소스 - 집 안 IPTV(셋톱박스용) 멀티캐스트 방송을 받아 HTTP(MPEG-TS)로 보내기.

예전에 따로 돌리던 uproxy(UDP-to-HTTP 프록시, FastAPI)를 YMPlayer 소스로 옮긴 것이다.
- 채널 목록: 관리자가 설정에 붙여 넣은 M3U (udp://@239.x.x.x:포트 / rtp://@239.x.x.x:포트 줄)
- 재생: GET /api/udp/{소스}/live/{채널} -> 서버가 그 멀티캐스트 그룹에 들어가(IGMP join) 받은 TS를 그대로 흘려 준다.
  화면은 IPTV와 같은 재생기(mpegts.js)로 연다. 같은 채널을 여럿이 보면 받기는 한 번만 하고 나눠 준다.
  마지막 사람이 나가면 잠깐(LINGER초) 기다렸다가 그룹에서 나온다 (채널을 다시 열 때 다시 들어가지 않게).
- RTP는 RTP 머리(12바이트 + CSRC + 확장)를 떼고 TS만 보낸다. 첫 바이트가 TS 동기 바이트(0x47)면 UDP로 본다
  (M3U에 rtp/udp가 잘못 적혀 있어도 그대로 나오게).
- 변환(선택, ffmpeg): 브라우저가 못 여는 소리(AC-3·MPEG 오디오)나 영상(MPEG-2·HEVC)이면
    audio : 영상은 그대로, 소리만 AAC로 (CPU 거의 안 씀)
    video : H.264 720p로 다시 압축 + AAC (CPU/GPU 많이 씀. 하드웨어 가속 vaapi/qsv를 고를 수 있음)
  변환할 때는 ffmpeg가 직접 멀티캐스트를 받는다 (uproxy의 transcoder와 같은 방식).
- 보안: 설정의 M3U에 있는 채널만 열 수 있고(주소를 요청에서 받지 않음), 멀티캐스트 주소(224.0.0.0/4)만 받는다.
"""
import asyncio
import hashlib
import ipaddress
import logging
import re
import socket
import struct

from . import iptv, transcode

log = logging.getLogger(__name__)

MODES = ("off", "audio", "video")              # 변환: 그대로 / 소리만 AAC / 영상까지 H.264
HWACCELS = ("none", "vaapi", "qsv")            # 영상 변환 가속: CPU(libx264) / VA-API / Intel QSV
HEIGHTS = (0, 480, 720, 1080)                  # 영상 변환 세로 크기 (0 = 원본 크기)
DEFAULT_DEVICE = "/dev/dri/renderD128"
M3U_MAX = 512 * 1024                           # 붙여 넣는 M3U 크기
QUEUE_MAX = 4000                               # 보는 사람마다 쌓아 둘 조각 수 (UDP 조각 하나 ~1.3KB -> 약 5MB). 넘치면 오래된 것부터 버림
FLUSH_BYTES = 256 * 1024                       # 한 번에 브라우저로 보낼 최대 크기
FIRST_DATA_SEC = 8                             # 이 안에 아무것도 안 오면 신호 없음 (변환은 ffmpeg가 분석하느라 더 기다림)
FIRST_DATA_SEC_FFMPEG = 25
LINGER = 5                                     # 마지막 사람이 나간 뒤 그룹에서 나오기까지 (초)
RCVBUF = 8 * 1024 * 1024
MCAST = ipaddress.ip_network("224.0.0.0/4")

_URL_RE = re.compile(r"^(udp|rtp)://@?([0-9.]+):(\d{1,5})(?:[/?].*)?$", re.I)


# ---------------------------------------------------------------------------
# 채널 목록·설정
# ---------------------------------------------------------------------------
def channel_key(proto, ip, port):
    """채널 주소 키 (재생 주소에 쓴다 - 관리자가 M3U 순서를 바꿔도 같은 채널은 같은 키)"""
    return hashlib.sha1(f"{proto}://{ip}:{port}".encode()).hexdigest()[:10]


def parse_target(url):
    """'udp://@239.1.1.1:1234' -> ('udp', '239.1.1.1', 1234). 멀티캐스트 주소가 아니면 None"""
    m = _URL_RE.match(str(url or "").strip())
    if not m:
        return None
    proto, ip, port = m.group(1).lower(), m.group(2), int(m.group(3))
    try:
        if ipaddress.ip_address(ip) not in MCAST or not 0 < port < 65536:
            return None
    except ValueError:
        return None
    return proto, ip, port


def parse_m3u(text, source_id=""):
    """#EXTINF 다음의 udp:// · rtp:// 줄을 채널로. IPTV 채널과 같은 모양(id·name·logo·group·tvg_id)에
    proto·ip·port·key를 더한다. 같은 주소가 두 번 나오면 앞의 것만."""
    channels, seen = [], set()
    cur = None
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            attrs = dict((k.lower(), v) for k, v in iptv._ATTR_RE.findall(line))
            name = line.rsplit(",", 1)[1].strip() if "," in line else ""
            cur = {
                "tvg_id": attrs.get("tvg-id", "").strip(),
                "name": name or attrs.get("tvg-name") or "",
                "logo": iptv._clean_logo(attrs.get("tvg-logo", "")),
                "group": attrs.get("group-title", "") or "멀티캐스트",
                "chno": attrs.get("tvg-chno", ""),
            }
            continue
        if line.startswith("#"):
            continue
        target = parse_target(line)
        if target:
            proto, ip, port = target
            key = channel_key(proto, ip, port)
            if key not in seen:
                seen.add(key)
                ch = dict(cur or {"tvg_id": "", "name": "", "logo": "", "group": "멀티캐스트", "chno": ""})
                ch["name"] = ch["name"] or f"{ip}:{port}"
                ch.update(proto=proto, ip=ip, port=port, key=key, url=f"{proto}://@{ip}:{port}")
                ch["id"] = f"{source_id}:{ch['tvg_id'] or ch['name']}"
                channels.append(ch)
        cur = None
    return channels


def clean_settings(raw, old=None):
    """설정 > 소스 > 멀티캐스트 칸 검사. 틀리면 ValueError"""
    from .config_store import url_list
    m3u = str(raw.get("m3u") or "").replace("\r\n", "\n").strip()
    if len(m3u.encode("utf-8")) > M3U_MAX:
        raise ValueError(f"채널 목록(M3U)이 너무 깁니다 (최대 {M3U_MAX // 1024}KB).")
    if not parse_m3u(m3u):
        raise ValueError("채널 목록(M3U)에 udp://@239.x.x.x:포트 또는 rtp://@… 형식의 멀티캐스트 채널이 없습니다.")
    iface = str(raw.get("iface") or "").strip()
    if iface:
        try:
            ipaddress.IPv4Address(iface)
        except ValueError:
            raise ValueError("받을 네트워크 카드 IP는 192.168.0.20 같은 IPv4 주소로 넣어 주세요 (비우면 기본 경로).")
    mode = str(raw.get("transcode") or "off")
    hwaccel = str(raw.get("hwaccel") or "none")
    try:
        height = int(raw.get("height", 720))
    except (TypeError, ValueError):
        height = 720
    device = str(raw.get("device") or DEFAULT_DEVICE).strip()
    if not re.fullmatch(r"/dev/dri/[A-Za-z0-9_]+", device):
        raise ValueError("그래픽 장치는 /dev/dri/renderD128 같은 경로로 넣어 주세요.")
    return {
        "m3u": m3u,
        "epg": "\n".join(url_list(raw.get("epg"))),
        "iface": iface,
        "transcode": mode if mode in MODES else "off",
        "hwaccel": hwaccel if hwaccel in HWACCELS else "none",
        "height": height if height in HEIGHTS else 720,
        "device": device,
    }


# ---------------------------------------------------------------------------
# RTP
# ---------------------------------------------------------------------------
def rtp_payload(data):
    """RTP 묶음에서 TS만. 이미 TS(0x47로 시작)거나 RTP 머리가 아니면 그대로"""
    if not data or data[0] == 0x47 or len(data) < 12 or data[0] >> 6 != 2:
        return data
    off = 12 + 4 * (data[0] & 0x0F)
    if data[0] & 0x10:   # 확장 머리
        if len(data) < off + 4:
            return b""
        off += 4 + 4 * struct.unpack_from("!H", data, off + 2)[0]
    end = len(data)
    if data[0] & 0x20 and end > off:   # 끝 채움
        end -= data[-1]
    return data[off:end] if end > off else b""


# ---------------------------------------------------------------------------
# 받기 (그룹 하나 = Relay 하나, 보는 사람마다 큐 하나)
# ---------------------------------------------------------------------------
class _Base:
    def __init__(self, hub, key, label):
        self.hub, self.key, self.label = hub, key, label
        self.queues = set()
        self.bytes = 0
        self.error = ""
        self._linger = None

    def _push(self, data):
        if not data:
            return
        self.bytes += len(data)
        for q in list(self.queues):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(data)

    def _finish(self, error=""):
        """받기가 끝남 - 보는 사람 모두에게 끝을 알린다"""
        self.error = self.error or error
        for q in list(self.queues):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(None)
        self.hub._forget(self)

    async def join(self):
        if self._linger:
            self._linger.cancel()
            self._linger = None
        q = asyncio.Queue(maxsize=QUEUE_MAX)
        self.queues.add(q)
        if len(self.queues) == 1 and not self.running():
            await self.start()
        return q

    def leave(self, q):
        self.queues.discard(q)
        if not self.queues and self.running() and not self._linger:
            self._linger = asyncio.get_running_loop().call_later(LINGER, self._linger_done)

    def _linger_done(self):
        self._linger = None
        if not self.queues:
            self.stop()
            self.hub._forget(self)


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, relay):
        self.relay = relay

    def datagram_received(self, data, addr):
        self.relay._push(rtp_payload(data) if self.relay.rtp_ok else data)

    def error_received(self, exc):
        log.warning("[멀티캐스트] %s 받기 오류: %s", self.relay.label, exc)


class Relay(_Base):
    """멀티캐스트 그룹에 들어가 받은 TS를 그대로 나눠 준다"""

    def __init__(self, hub, key, ch, iface):
        super().__init__(hub, key, f"{ch['ip']}:{ch['port']}")
        self.ip, self.port, self.iface = ch["ip"], int(ch["port"]), iface or "0.0.0.0"
        self.rtp_ok = True   # (RTP 머리 떼기 - TS로 시작하면 그대로 두므로 udp에도 켜 둔다)
        self.transport = None

    def running(self):
        return self.transport is not None

    async def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RCVBUF)
            except OSError:
                pass
            # 그룹 주소로 bind - 같은 포트를 쓰는 다른 그룹의 묶음이 섞이지 않게 (리눅스)
            try:
                sock.bind((self.ip, self.port))
            except OSError:
                sock.bind(("", self.port))
            mreq = struct.pack("4s4s", socket.inet_aton(self.ip), socket.inet_aton(self.iface))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            sock.setblocking(False)
            self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: _Proto(self), sock=sock)
        except OSError as e:
            sock.close()
            raise RuntimeError(f"멀티캐스트 {self.label}에 들어가지 못했습니다: {e}") from e
        log.info("[멀티캐스트] 받기 시작 %s (인터페이스 %s)", self.label, self.iface)

    def stop(self):
        if self.transport:
            self.transport.close()   # (소켓을 닫으면 그룹에서도 나온다)
            self.transport = None
            log.info("[멀티캐스트] 받기 끝 %s (%.1fMB)", self.label, self.bytes / 1e6)


def ffmpeg_args(ffmpeg, ch, mode, iface="", hwaccel="none", height=720, device=DEFAULT_DEVICE):
    """ffmpeg가 멀티캐스트를 직접 받아 바꾼 MPEG-TS를 stdout으로 내는 명령"""
    if ch["proto"] == "rtp":
        url = f"rtp://{ch['ip']}:{ch['port']}"
    else:
        url = f"udp://@{ch['ip']}:{ch['port']}?fifo_size=1000000&overrun_nonfatal=1"
    if iface:
        url += ("&" if "?" in url else "?") + f"localaddr={iface}"
    args = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "warning"]
    video = []
    if mode == "video":
        if hwaccel == "vaapi":
            args += ["-init_hw_device", f"vaapi=va:{device}", "-filter_hw_device", "va"]
            scale = f"scale=-2:{height}," if height else ""
            video = ["-vf", f"{scale}format=nv12,hwupload", "-c:v", "h264_vaapi", "-qp", "25"]
        elif hwaccel == "qsv":
            args += ["-init_hw_device", f"qsv=hw:{device}", "-filter_hw_device", "hw"]
            scale = f"scale=-2:{height}," if height else ""
            video = ["-vf", f"{scale}format=nv12,hwupload=extra_hw_frames=64", "-c:v", "h264_qsv", "-global_quality", "25"]
        else:
            video = (["-vf", f"scale=-2:{height}"] if height else []) + [
                "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-crf", "23", "-maxrate", "4M", "-bufsize", "8M",
                "-pix_fmt", "yuv420p"]
        video += ["-g", "60"]
    else:
        video = ["-c:v", "copy"]
    args += ["-fflags", "+genpts+discardcorrupt", "-i", url, "-map", "0:v:0?", "-map", "0:a:0?"]
    args += video + ["-c:a", "aac", "-b:a", "160k", "-ac", "2", "-f", "mpegts", "-muxdelay", "0", "pipe:1"]
    return args


class FfmpegRelay(_Base):
    """ffmpeg로 바꾼 TS를 나눠 준다 (채널마다 ffmpeg 하나)"""

    def __init__(self, hub, key, ch, src):
        super().__init__(hub, key, f"{ch['ip']}:{ch['port']} ({src.get('transcode')})")
        self.args = ffmpeg_args(transcode.ffmpeg_path() or "ffmpeg", ch, src.get("transcode"), src.get("iface", ""),
                                src.get("hwaccel", "none"), int(src.get("height", 720)), src.get("device") or DEFAULT_DEVICE)
        self.proc = None
        self.tail = []

    def running(self):
        return self.proc is not None and self.proc.returncode is None

    async def start(self):
        if not transcode.ffmpeg_path():
            raise RuntimeError("변환하려면 서버에 ffmpeg가 있어야 합니다 (sudo apt install ffmpeg) - 설정에서 변환을 끄면 그대로 보냅니다.")
        self.proc = await asyncio.create_subprocess_exec(*self.args, stdin=asyncio.subprocess.DEVNULL,
                                                         stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        log.info("[멀티캐스트] 변환 시작 %s (pid %s)", self.label, self.proc.pid)
        asyncio.ensure_future(self._read_err(self.proc))
        asyncio.ensure_future(self._read_out(self.proc))

    async def _read_err(self, proc):
        while True:
            line = await proc.stderr.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").strip()
            if text:
                self.tail = (self.tail + [text])[-5:]

    async def _read_out(self, proc):
        try:
            while True:
                data = await proc.stdout.read(64 * 1024)
                if not data:
                    break
                self._push(data)
        finally:
            code = await proc.wait()
            if self.proc is proc:
                self.proc = None
                err = "" if code in (0, -15, 255) and not self.queues else f"ffmpeg가 멈췄습니다 ({code}): {' / '.join(self.tail[-2:])}"
                if err:
                    log.warning("[멀티캐스트] %s %s", self.label, err)
                self._finish(err)

    def stop(self):
        proc, self.proc = self.proc, None
        if proc and proc.returncode is None:
            proc.kill()
            log.info("[멀티캐스트] 변환 끝 %s (%.1fMB)", self.label, self.bytes / 1e6)


class Hub:
    """지금 받고 있는 그룹들 (소스·채널·변환 방식마다 하나)"""

    def __init__(self):
        self.relays = {}

    def _forget(self, relay):
        if self.relays.get(relay.key) is relay:
            del self.relays[relay.key]

    def get(self, src, ch):
        mode = src.get("transcode") or "off"
        key = (src["id"], ch["key"], mode, src.get("iface", ""), src.get("hwaccel", ""), src.get("height"), src.get("device", ""))
        relay = self.relays.get(key)
        if relay is None:
            relay = (FfmpegRelay(self, key, ch, src) if mode in ("audio", "video") else Relay(self, key, ch, src.get("iface", "")))
            self.relays[key] = relay
        return relay

    def active(self):
        return [{"channel": r.label, "viewers": len(r.queues), "mb": round(r.bytes / 1e6, 1)} for r in self.relays.values()]

    def close(self):
        for r in list(self.relays.values()):
            r.stop()
        self.relays.clear()


async def first_chunk(q, timeout):
    """처음 조각 (없으면 None). 끝 표시(None)도 None"""
    try:
        return await asyncio.wait_for(q.get(), timeout)
    except asyncio.TimeoutError:
        return None


def drain(q, first):
    """큐에 쌓인 것을 FLUSH_BYTES까지 이어 붙인다. (붙인 것, 끝났는지)"""
    parts, size = [first], len(first)
    while size < FLUSH_BYTES:
        try:
            nxt = q.get_nowait()
        except asyncio.QueueEmpty:
            break
        if nxt is None:
            return b"".join(parts), True
        parts.append(nxt)
        size += len(nxt)
    return b"".join(parts), False


def ffmpeg_missing_note(src):
    if (src.get("transcode") or "off") != "off" and not transcode.ffmpeg_path():
        return "변환이 켜져 있지만 ffmpeg가 없습니다"
    return ""


def iface_ok(iface):
    """이 서버에 그 IP가 있는지 (상태 점검용, 확실히 모르면 True)"""
    if not iface:
        return True
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind((iface, 0))
        return True
    except OSError:
        return False
    finally:
        s.close()

