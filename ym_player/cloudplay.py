"""클라우드 직접 재생: Plex의 MP4 영상을 구글 드라이브에서 브라우저가 바로 받게 한다 (이 서버·집 회선을 거치지 않음).

1. Plex 파일 경로(예: /mnt/gds2/영화/x.mp4)를 rclone 원격 경로(gds2:영화/x.mp4)로 바꾼다
   (설정의 경로 대응 > 이 서버의 rclone mount 목록).
2. 원본을 설정의 임시 폴더(예: gds2:YMP_tmp)로 rclone copyto - 같은 드라이브(계정) 안이면 구글 서버 안에서 복사되어
   크기와 상관없이 빠르고, 이 서버로 받지 않는다. 복사본마다 다운로드 한도가 따로라 원본의 한도도 아낀다.
3. 재생기는 /api/cloud-play/sw/{키}를 연다 -> 브라우저의 서비스 워커(server.py _SW_JS)가 가로채 /api/cloud-play/auth/{키}에서
   재생용 계정의 접근 토큰(1시간)을 받아 Authorization 헤더로 붙여 구글에서 범위대로 받는다 (영상은 이 서버를 안 거침).
   토큰을 주소(access_token=)에 붙이면 구글이 "automated queries" 403을 준다 (2026-11 확인) - 그래서 헤더로.
   토큰이 만료되어 401이면 서비스 워커가 새 토큰을 받아 한 번 더.
4. 보관 시간이 지난 복사본은 지운다 (휴지통에 넣지 않음 - 용량을 바로 돌려받게).

아이패드·아이폰 (ios_mode): Safari는 서비스 워커가 받아 준 영상에서 화면 속 화면을 거절해서, 서비스 워커 없이
재생기가 /api/cloud-play/go/{키}를 바로 연다 -> 이 서버가 구글 주소로 넘긴다(302, 요청마다 - 영상은 이 서버를 안 거침):
    token  : 토큰을 주소에 (access_token=). 구글이 "automated queries" 403을 줄 수 있다 (2026-11 서비스 워커에서는 그랬음) - 연결 시험으로 확인
    public : 복사본만 "링크가 있는 모든 사용자"로 공유하고(rclone link) 토큰 없이 받는다 (API 키를 넣으면 drive API, 아니면
             drive.usercontent.google.com). 보관 시간 동안 링크를 아는 사람은 누구나 받을 수 있다 (복사본 이름은 무작위 키)
    off    : 아이패드·아이폰에서는 드라이브 직접 재생을 쓰지 않음 (Plex로)

재생용 계정(viewer_remote)을 따로 두면(임시 폴더만 공유받은 계정) 브라우저에 가는 토큰으로는 그 폴더만 볼 수 있다.
비우면 임시 폴더 원격의 토큰을 쓴다 - 그 계정의 드라이브 전체에 1시간 동안 쓸 수 있는 토큰이므로 믿는 사람만 쓰는 서버에서만.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote

from . import config_store, folder_watch

log = logging.getLogger("ym_player.cloudplay")

DEFAULTS = {"enabled": False, "rclone_config": "", "temp_dir": "", "viewer_remote": "", "path_map": "", "keep_hours": 6,
            "warm_cache": False, "warm_max_gb": 30.0, "ios_mode": "off", "api_key": ""}
IOS_MODES = ("off", "token", "public")
USERCONTENT = "https://drive.usercontent.google.com/download"
WARM_CHUNK = 4 * 1024 * 1024
WARM_KEEP = 50                # 기억해 둘 로컬 캐시 채우기 기록 수
MP4_EXT = (".mp4", ".m4v", ".mov")
DRIVE_FILE = "https://www.googleapis.com/drive/v3/files/"
TOKEN_MARGIN = 300          # 만료 5분 전이면 새로 받는다
SWEEP_EVERY = 1800          # 30분마다 지난 복사본 정리
COPY_TIMEOUT = 900
SERVER_COPY_TIMEOUT = 180   # 드라이브 안의 복사(원본을 그 계정이 읽을 수 있을 때)는 크기와 상관없이 금방
UPLOAD_TIMEOUT = 6 * 3600   # 이 서버를 거쳐 올리기 (mount 경로 -> 임시 폴더)

_REMOTE_RE = re.compile(r"^[\w.\- ]+:")


class CloudError(Exception):
    pass


class CloudPending(CloudError):
    """드라이브 안에서 복사할 수 없어 이 서버를 거쳐 올리는 중 - 이번에는 Plex로, 다 올리면 다음부터 드라이브에서"""


def clean_remote(remote):
    """rclone mount가 /proc/mounts에 적는 이름의 {…}(실행 옵션으로 바꾼 원격 표시, 예: gds2{YRXYK}:)를 뺀다 -> gds2:"""
    return re.sub(r"\{[^}]*\}(?=:)", "", str(remote or ""))


def config_candidates(proc="/proc"):
    """rclone.conf 후보: 돌고 있는 rclone(mount 등)의 --config 값 + 흔한 위치. 읽을 수 있는 것만, 중복 없이"""
    found = []
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        pids = []
    for pid in pids:
        try:
            with open(os.path.join(proc, pid, "cmdline"), "rb") as f:
                args = [a.decode("utf-8", "replace") for a in f.read().split(b"\0") if a]
        except OSError:
            continue
        if not args or "rclone" not in os.path.basename(args[0]):
            continue
        for i, a in enumerate(args):
            if a == "--config" and i + 1 < len(args):
                found.append(args[i + 1])
            elif a.startswith("--config="):
                found.append(a.split("=", 1)[1])
    import glob
    found += [os.environ.get("MP_RCLONE_CONFIG"), os.environ.get("RCLONE_CONFIG"),
              os.path.expanduser("~/.config/rclone/rclone.conf"), "/root/.config/rclone/rclone.conf",
              *sorted(glob.glob("/home/*/.config/rclone/rclone.conf")), "/etc/rclone/rclone.conf", "/etc/rclone.conf"]
    out = []
    for c in found:
        if c and c.startswith("/") and c not in out and os.path.isfile(c) and os.access(c, os.R_OK):
            out.append(c)
    return out


def _remote_name(path):
    m = _REMOTE_RE.match(path or "")
    return m.group(0) if m else ""


def parse_path_map(text):
    """"로컬 경로 = 원격:경로" 줄들 -> [(로컬, 원격)] (긴 로컬 경로 먼저). 잘못된 줄은 ValueError"""
    out = []
    for n, line in enumerate(str(text or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"경로 대응 {n}번째 줄: '로컬 경로 = 원격:경로' 모양으로 적어 주세요.")
        local, remote = (x.strip() for x in line.split("=", 1))
        if not local.startswith("/"):
            raise ValueError(f"경로 대응 {n}번째 줄: 로컬 경로는 /로 시작해야 합니다 ({local}).")
        remote = clean_remote(remote)
        if not _remote_name(remote):
            raise ValueError(f"경로 대응 {n}번째 줄: 원격은 gds2: 처럼 '이름:'으로 시작해야 합니다 ({remote}).")
        out.append((local.rstrip("/") or "/", remote.rstrip("/")))
    return sorted(out, key=lambda x: -len(x[0]))


def clean_settings(raw):
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    out["enabled"] = bool(raw.get("enabled"))
    conf = str(raw.get("rclone_config") or "").strip()
    if conf and not conf.startswith("/"):
        raise ValueError("rclone.conf 위치는 /로 시작하는 경로로 적어 주세요 (예: /mnt/ff/db/rclone.conf).")
    out["rclone_config"] = conf
    temp = str(raw.get("temp_dir") or "").strip().rstrip("/")
    if temp:
        name = _remote_name(temp)
        if not name:
            raise ValueError("임시 폴더는 rclone 원격 경로로 적어 주세요 (예: gds2:YMP_tmp).")
        if not temp[len(name):].strip("/"):
            raise ValueError("임시 폴더는 드라이브 맨 위가 아니라 그 안의 폴더여야 합니다 (예: gds2:YMP_tmp) - 지난 파일을 지우기 때문.")
    out["temp_dir"] = temp
    viewer = str(raw.get("viewer_remote") or "").strip()
    if viewer:
        if not _remote_name(viewer):
            raise ValueError("재생용 계정은 rclone 원격 이름으로 적어 주세요 (예: ymp_viewer:).")
        viewer = _remote_name(viewer)
    out["viewer_remote"] = viewer
    out["path_map"] = str(raw.get("path_map") or "").strip()
    parse_path_map(out["path_map"])
    try:
        out["keep_hours"] = max(1, min(72, int(raw.get("keep_hours") or DEFAULTS["keep_hours"])))
    except (TypeError, ValueError):
        out["keep_hours"] = DEFAULTS["keep_hours"]
    out["warm_cache"] = bool(raw.get("warm_cache"))
    try:
        out["warm_max_gb"] = max(0.5, min(500.0, float(raw.get("warm_max_gb") or DEFAULTS["warm_max_gb"])))
    except (TypeError, ValueError):
        out["warm_max_gb"] = DEFAULTS["warm_max_gb"]
    mode = str(raw.get("ios_mode") or "off")
    out["ios_mode"] = mode if mode in IOS_MODES else "off"
    key = str(raw.get("api_key") or "").strip()
    if key and not re.fullmatch(r"[A-Za-z0-9_\-]{20,100}", key):
        raise ValueError("구글 API 키는 AIza…로 시작하는 영문·숫자 키를 그대로 넣어 주세요.")
    out["api_key"] = key
    if out["enabled"] and not temp:
        raise ValueError("클라우드 직접 재생을 켜려면 임시 폴더를 적어 주세요.")
    return out


def load_settings():
    try:
        return clean_settings(config_store.load().get("cloud_play"))
    except ValueError:
        return dict(DEFAULTS)


def to_remote(local_path, settings, mounts=None):
    """Plex가 본 파일 경로 -> rclone 원격 경로. 못 바꾸면 "" """
    p = str(local_path or "")
    if not p.startswith("/"):
        return ""
    pairs = parse_path_map(settings.get("path_map"))
    if mounts is None:
        mounts = folder_watch.rclone_mounts()
    mounts = [{**m, "remote": clean_remote(m.get("remote"))} for m in mounts]
    pairs += sorted(((m["path"].rstrip("/") or "/", m["remote"]) for m in mounts if _remote_name(m.get("remote"))),
                    key=lambda x: -len(x[0]))
    for local, remote in pairs:
        if p == local or p.startswith(local.rstrip("/") + "/"):
            rest = p[len(local):].lstrip("/")
            base = remote if remote.endswith(":") else remote.rstrip("/") + "/"
            return base + rest
    return ""


def is_mp4(path, container=""):
    c = str(container or "").lower()
    return c in ("mp4", "m4v", "mov") or (not c and os.path.splitext(str(path or ""))[1].lower() in MP4_EXT)


def cloud_ok(path, container="", video_codec=""):
    """클라우드 직접 재생 대상: MP4, 또는 H.264 영상의 MKV (크롬 계열 브라우저만 고르기 창에 내놓음 - 브라우저가 판단)"""
    c = str(container or "").lower() or os.path.splitext(str(path or ""))[1].lower().lstrip(".")
    return is_mp4(path, container) or (c == "mkv" and str(video_codec or "").lower() == "h264")


def _parse_expiry(text):
    """rclone 토큰의 expiry("2026-11-30T12:34:56.789+09:00") -> 유닉스 초 (모르면 0)"""
    s = str(text or "").strip()
    if not s:
        return 0
    s = re.sub(r"(\.\d{6})\d+", r"\1", s).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def google_error(body):
    """구글 API 오류 응답(JSON) -> "reason: message" (아니면 앞부분 글자)"""
    try:
        e = json.loads(body.decode("utf-8", "replace") if isinstance(body, bytes) else body).get("error") or {}
        reasons = ", ".join(str(x.get("reason")) for x in e.get("errors") or [] if x.get("reason"))
        return f"{reasons or e.get('status') or ''}: {e.get('message') or ''}".strip(": ")
    except (ValueError, AttributeError):
        t = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t)).strip()[:200]


def drive_url(file_id, token):
    return (f"{DRIVE_FILE}{quote(file_id, safe='')}?alt=media&supportsAllDrives=true"
            f"&access_token={quote(token, safe='')}")


class CloudPlay:
    """복사본(키 -> {id, remote, at, size}) · 토큰 캐시 · 정리"""

    def __init__(self, run=None):
        self._run = run or folder_watch._run
        self.copies = {}
        self._token = {}          # 원격 이름 -> (토큰, 만료 시각)
        self._locks = {}
        self._token_lock = asyncio.Lock()
        self._last_sweep = 0.0
        self.uploads = {}          # 키 -> {state: 올리는 중|실패, name, at, note} (드라이브 안 복사가 안 돼 이 서버를 거쳐 올리기)
        self._no_server_copy = set()   # 드라이브 안 복사가 안 되는 (원본 원격, 임시 폴더 원격) - 다음부터 바로 올리기로
        self.conf = ""             # rclone.conf (설정 > 비우면 folder_watch가 찾은 것)
        self.warm = {}             # 로컬 경로 -> {state: 대기|받는 중|끝|건너뜀|실패, size, done, note, at}
        self._warm_q = None
        self._warm_task = None
        self.api_copy = run is None   # (시험에서 가짜 rclone을 쓸 때는 끔 - 진짜 구글로 나가지 않게)
        self.http = None           # aiohttp 세션 (server가 넣음) - 있으면 드라이브 안 복사를 rclone 대신 드라이브 API로 바로
        self._ids = {}             # rclone 경로 -> 드라이브 ID (원본·임시 폴더 - 바뀌지 않으니 기억)

    def use(self, settings):
        """이번 작업에 쓸 rclone.conf. 바뀌면 기억한 토큰을 버린다 (다른 설정 파일의 같은 이름일 수 있음)"""
        conf = (settings or {}).get("rclone_config") or ""
        if conf != self.conf:
            self.conf = conf
            self._token.clear()
            self._ids.clear()
        return self

    def _cmd(self, *args):
        cfg = self.conf or folder_watch.rclone_config()
        return [folder_watch.rclone_path(), *(["--config", cfg] if cfg else []), *args]

    async def list_remotes(self, settings):
        """설정 화면용: 이 rclone.conf의 원격 이름들, 못 읽으면 ([], 이유)"""
        self.use(settings)
        try:
            out = await self._rclone("listremotes", timeout=20)
        except CloudError as e:
            return [], str(e)
        return [x.strip() for x in out.decode("utf-8", "replace").splitlines() if x.strip().endswith(":")][:100], ""

    # -- rclone --
    async def _rclone(self, *args, timeout=120):
        if not folder_watch.rclone_path():
            raise CloudError("서버에서 rclone을 찾지 못했습니다 (PATH에 없음 - MP_RCLONE에 경로를 적을 수 있습니다).")
        if self.conf and not os.path.isfile(self.conf):
            raise CloudError(f"rclone.conf가 없습니다: {self.conf}")
        try:
            code, out, err = await self._run(*self._cmd(*args), timeout=timeout)
        except folder_watch.FolderError as e:
            raise CloudError(str(e)) from e
        if code != 0:
            raise CloudError(f"rclone {args[0]} 실패: {(err or '').strip()[-300:]}")
        return out

    async def _remote_conf(self, name):
        dump = json.loads((await self._rclone("config", "dump", timeout=30)).decode("utf-8", "replace") or "{}")
        conf = dump.get(name.rstrip(":"))
        if not isinstance(conf, dict):
            raise CloudError(f"rclone 설정에 '{name}' 원격이 없습니다.")
        return conf

    async def token(self, name):
        """name 원격(구글 드라이브)의 접근 토큰. 곧 만료면 rclone이 새로 받게 한 번 부르고 다시 읽는다"""
        async with self._token_lock:
            tok, exp = self._token.get(name, ("", 0))
            if tok and exp - time.time() > TOKEN_MARGIN:
                return tok
            for refresh in (False, True):
                if refresh:   # rclone은 요청할 때 만료된 토큰을 새로 받아 설정 파일에 저장한다
                    await self._rclone("lsjson", "--max-depth", "1", "--dirs-only", "--no-modtime", name, timeout=60)
                conf = await self._remote_conf(name)
                if conf.get("type") != "drive":
                    raise CloudError(f"'{name}'은(는) 구글 드라이브 원격이 아닙니다 (type={conf.get('type')}).")
                try:
                    t = json.loads(conf.get("token") or "{}")
                except ValueError:
                    t = {}
                tok, exp = str(t.get("access_token") or ""), _parse_expiry(t.get("expiry"))
                if tok and exp - time.time() > TOKEN_MARGIN:
                    self._token[name] = (tok, exp)
                    return tok
            raise CloudError(f"'{name}' 원격의 접근 토큰을 읽지 못했습니다 (서비스 계정·암호화된 설정은 지원하지 않음).")

    async def _id_of(self, path):
        if path not in self._ids:
            self._ids[path] = await self._stat_id(path)
            if len(self._ids) > 5000:
                self._ids.pop(next(iter(self._ids)))
        return self._ids[path]

    async def _api_copy(self, settings, remote_src, dst):
        """드라이브 API files.copy로 원본을 임시 폴더에 복사 -> 새 파일 ID (구글 서버 안에서 복사, 이 서버로 안 받음).
        세션이 없거나 실패하면 None (rclone copyto로). 임시 폴더 계정의 토큰으로 하므로 그 계정이 원본을 읽을 수 있어야 한다"""
        if self.http is None or not self.api_copy:
            return None
        t0 = time.time()
        try:
            src_id = await self._id_of(remote_src)
            parent = await self._id_of(settings["temp_dir"])
            tok = await self.token(_remote_name(settings["temp_dir"]))
            async with self.http.post(f"{DRIVE_FILE}{quote(src_id, safe='')}/copy",
                                      params={"supportsAllDrives": "true", "fields": "id"},
                                      json={"name": dst.rsplit("/", 1)[-1], "parents": [parent]},
                                      headers={"Authorization": f"Bearer {tok}"}, timeout=SERVER_COPY_TIMEOUT) as r:
                body = await r.read()
                if r.status != 200:
                    raise CloudError(f"HTTP {r.status}: {google_error(body)}")
                fid = str(json.loads(body.decode("utf-8", "replace") or "{}").get("id") or "")
            if not fid:
                raise CloudError("새 파일 ID가 없습니다")
            log.info("클라우드 재생: 드라이브 API로 복사 %.1f초", time.time() - t0)
            return fid
        except Exception as e:  # noqa: BLE001 - rclone으로 다시
            self._ids.pop(remote_src, None)
            log.info("클라우드 재생: 드라이브 API 복사 실패, rclone으로 (%s)", str(e)[-200:])
            return None

    async def _stat_id(self, path):
        rows = json.loads((await self._rclone("lsjson", "--stat", "--no-modtime", "--no-mimetype", path, timeout=60))
                          .decode("utf-8", "replace") or "{}")
        fid = (rows or {}).get("ID") if isinstance(rows, dict) else ""
        if not fid and isinstance(rows, dict) and rows.get("IsDir"):
            fid = await self._dir_id(path)   # (폴더를 바로 가리키면 rclone이 ID를 안 준다 - 위 폴더 목록에서)
        if not fid:
            raise CloudError(f"드라이브 ID를 알 수 없습니다: {path}")
        return fid

    async def _dir_id(self, path):
        """폴더의 드라이브 ID - 위 폴더를 나열해서 이름으로 찾는다 (gds2:a/b -> gds2:a 에서 b)"""
        name = _remote_name(path)
        rest = path[len(name):].strip("/")
        if not rest:
            return ""
        parent, _, leaf = rest.rpartition("/")
        rows = json.loads((await self._rclone("lsjson", "--dirs-only", "--no-modtime", "--no-mimetype", name + parent, timeout=60))
                          .decode("utf-8", "replace") or "[]")
        hit = next((r for r in rows if isinstance(r, dict) and r.get("Name") == leaf and r.get("IsDir")), None)
        return (hit or {}).get("ID") or ""

    # -- 복사 --
    @staticmethod
    def key_of(remote_src, size):
        return hashlib.sha1(f"{remote_src}|{size}".encode("utf-8")).hexdigest()[:20]

    async def prepare(self, settings, remote_src, size=0, local_path=""):
        """원본을 임시 폴더로 복사(이미 있으면 그대로) -> 키.
        1) 드라이브 안의 복사 (임시 폴더 계정이 원본을 읽을 수 있으면 - 같은 계정·공유받은 원본) - 금방, 이 서버로 안 받음
        2) 안 되면(남의 드라이브라 그 계정이 못 읽는 등) 이 서버의 mount 경로(local_path)에서 임시 폴더로 뒤에서 올린다
           - 받는 것은 rclone mount가 하므로 rclone 캐시에도 남는다 (두 곳에). 올리는 동안은 CloudPending (이번엔 Plex로)"""
        self.use(settings)
        key = self.key_of(remote_src, size)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            if await self.ready(settings, key):
                return key
            up = self.uploads.get(key)
            if up and up["state"] == "올리는 중":
                raise CloudPending(f"내 드라이브로 올리는 중입니다 ({up['name']}) - 이번에는 Plex로 재생하고, 다 올리면 다음부터 드라이브에서 바로 재생합니다.")
            ext = os.path.splitext(remote_src)[1].lower() or ".mp4"
            dst = f"{settings['temp_dir']}/{key}{ext}"
            pair = (_remote_name(remote_src), _remote_name(settings["temp_dir"]))
            t0 = time.time()
            err = None
            fid = None
            if pair not in self._no_server_copy:
                # 드라이브 API로 바로 (rclone을 두 번 - 복사, 새 ID 확인 - 띄우는 것보다 몇 초~십몇 초 빠르다). 안 되면 rclone으로
                fid = await self._api_copy(settings, remote_src, dst)
                if fid is None:
                    try:
                        await self._rclone("copyto", "--drive-server-side-across-configs", "--no-traverse", remote_src, dst,
                                           timeout=SERVER_COPY_TIMEOUT)
                    except CloudError as e:
                        err = e
                        if pair[0] != pair[1]:   # 다른 계정: 임시 폴더 계정이 원본을 못 읽음 -> 다음부터 바로 올리기로
                            self._no_server_copy.add(pair)
            else:
                err = CloudError("드라이브 안의 복사가 안 되는 원본")
            if err is None:
                fid = fid or await self._stat_id(dst)
                log.info("클라우드 재생 복사본 준비(드라이브 안 복사): %s (%.1f초)", os.path.basename(remote_src), time.time() - t0)
                self.copies[key] = {"id": fid, "path": dst, "temp": settings["temp_dir"], "at": time.time(), "src": remote_src,
                                    "size": int(size or 0), "checked": time.time()}
            elif local_path and os.path.isfile(local_path):
                self.uploads[key] = {"state": "올리는 중", "name": os.path.basename(local_path), "at": time.time(), "note": "",
                                     "size": int(size or 0)}
                asyncio.ensure_future(self._upload(settings, key, local_path, dst, remote_src))
                raise CloudPending(f"드라이브 안에서 복사할 수 없어({str(err)[-120:]}) 이 서버를 거쳐 내 드라이브로 올리기 시작했습니다 - "
                                   "이번에는 Plex로 재생하고, 다 올리면 다음부터 드라이브에서 바로 재생합니다.")
            else:
                raise err
        asyncio.ensure_future(self.sweep(settings))
        return key

    def prefetch(self, settings, remote_src, size=0, sid=""):
        """재생할 곳을 고르는 동안 미리 복사를 시작한다 (드라이브 안의 복사 - 큰 파일은 수십 초). 고르고 나서 prepare를 부르면
        같은 잠금을 기다렸다가 그 복사본을 쓴다. 드라이브 안에서 복사가 안 되는 원본(이 서버를 거쳐 올려야 함)은 하지 않는다"""
        self.use(settings)
        key = self.key_of(remote_src, size)
        if key in self.copies or (_remote_name(remote_src), _remote_name(settings["temp_dir"])) in self._no_server_copy:
            return
        lock = self._locks.get(key)
        if lock is not None and lock.locked():
            return

        async def run():
            try:
                k = await self.prepare(settings, remote_src, size)
                if sid and k in self.copies:
                    self.copies[k].setdefault("sid", sid)
            except Exception as e:  # noqa: BLE001 - 미리 하는 것이라 실패해도 그만 (재생할 때 다시)
                log.info("클라우드 재생 미리 복사 실패 (재생할 때 다시): %s", str(e)[-200:])
        asyncio.ensure_future(run())

    async def ready(self, settings, key, quick=False):
        """임시 폴더에 쓸 수 있는 복사본이 있나 (보관 시간이 1시간 넘게 남았고 드라이브에 그대로 있음).
        드라이브에 그대로 있는지는 rclone으로 묻는데(1~2초), 1분 안에 확인했으면 다시 묻지 않는다 (quick: 고르기 창용 - 10분)"""
        self.use(settings)
        c = self.copies.get(key)
        if c and time.time() - c["at"] < settings["keep_hours"] * 3600 - 3600 and c["temp"] == settings["temp_dir"]:
            # 방금 확인했으면(만든 직후 포함) 다시 묻지 않는다 - 고르기 창용(quick)은 10분, 실제 재생 전에는 1분
            if time.time() - c.get("checked", 0) < (600 if quick else 60):
                return True
            try:   # (드라이브에서 지워졌으면 - 직접 지움·예전 정리 - 다시)
                if await self._stat_id(c["path"]) == c["id"]:
                    c["checked"] = time.time()
                    return True
            except CloudError:
                pass
            self.copies.pop(key, None)
        return False

    async def prepare_file(self, settings, key, local_path, name, wait=None, note=""):
        """이 서버에서 만든 파일(소리를 AAC로 바꾼 MP4 등)을 임시 폴더로 올린다 -> 키 (이미 올라가 있으면 바로).
        아직이면 뒤에서 (wait가 있으면 파일이 다 만들어지길 기다렸다가) 올리기 시작하고 CloudPending (이번엔 Plex로)"""
        self.use(settings)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            if await self.ready(settings, key):
                return key
            up = self.uploads.get(key)
            if not (up and up["state"] in ("올리는 중", "만드는 중")):
                ext = os.path.splitext(local_path)[1].lower() or ".mp4"
                up = self.uploads[key] = {"state": "만드는 중" if wait else "올리는 중", "name": name, "at": time.time(),
                                          "note": note, "size": 0}
                asyncio.ensure_future(self._make_then_upload(settings, key, local_path, f"{settings['temp_dir']}/{key}{ext}", name, wait))
            what = "만드는 중이고 다 되면 내 드라이브로 올리기" if up["state"] == "만드는 중" else "내 드라이브로 올리는 중"
            raise CloudPending(f"{note or name}: {what}입니다 - 이번에는 Plex로 재생하고, 다 올리면 다음부터 드라이브에서 바로 재생합니다.")

    async def _make_then_upload(self, settings, key, local_path, dst, name, wait):
        up = self.uploads[key]
        if wait is not None:
            try:
                ok = await wait()
            except Exception as e:  # noqa: BLE001
                ok, up["note"] = False, str(e)[-200:]
            if not ok or not os.path.isfile(local_path):
                up.update(state="실패", note=up.get("note") or "파일을 만들지 못함", at=time.time())
                log.warning("클라우드 재생: 올릴 파일을 만들지 못함: %s", name)
                return
            up.update(state="올리는 중", at=time.time())
        await self._upload(settings, key, local_path, dst, name)

    async def _upload(self, settings, key, local_path, dst, remote_src):
        up, t0 = self.uploads[key], time.time()
        try:
            await self._rclone("copyto", "--no-traverse", local_path, dst, timeout=UPLOAD_TIMEOUT)
            fid = await self._stat_id(dst)
            try:   # (올린 파일의 실제 크기 - AAC로 바꾼 MP4는 원본과 다름. 서비스 워커가 범위 요청에 씀)
                size = os.path.getsize(local_path)
            except OSError:
                size = up.get("size", 0)
            self.copies[key] = {"id": fid, "path": dst, "temp": settings["temp_dir"], "at": time.time(), "src": remote_src,
                                "size": size}
            self.uploads.pop(key, None)
            log.info("클라우드 재생 복사본 준비(이 서버를 거쳐 올림): %s (%.0f초)", up["name"], time.time() - t0)
        except CloudError as e:
            up.update(state="실패", note=str(e)[-200:], at=time.time())
            log.warning("클라우드 재생 복사본 올리기 실패: %s: %s", up["name"], e)

    def upload_status(self):
        return sorted(({"key": k, **v} for k, v in self.uploads.items()), key=lambda x: -x["at"])[:10]

    async def token_exp(self, name):
        tok = await self.token(name)
        return tok, self._token.get(name, ("", 0))[1]

    async def auth_for(self, settings, key):
        """서비스 워커용: 구글 주소(토큰 없이)와 토큰(헤더로 붙임)·크기·형식·남은 시간"""
        self.use(settings)
        c = self.copies.get(key)
        if not c:
            raise CloudError("복사본이 없습니다 (정리됐거나 서버가 다시 시작됨). 다시 재생해 주세요.")
        tok, exp = await self.token_exp(settings["viewer_remote"] or _remote_name(c["temp"]))
        ext = os.path.splitext(c["path"])[1].lower()
        return {"url": f"{DRIVE_FILE}{quote(c['id'], safe='')}?alt=media&supportsAllDrives=true", "token": tok,
                "size": c.get("size") or 0, "type": "video/webm" if ext == ".mkv" else "video/mp4",
                "expires_in": max(60, int(exp - time.time()))}

    async def url_for(self, settings, key):
        self.use(settings)
        c = self.copies.get(key)
        if not c:
            raise CloudError("복사본이 없습니다 (정리됐거나 서버가 다시 시작됨). 다시 재생해 주세요.")
        viewer = settings["viewer_remote"] or _remote_name(c["temp"])
        return drive_url(c["id"], await self.token(viewer))

    async def direct_url(self, settings, key):
        """아이패드·아이폰용: 서비스 워커 없이 브라우저가 바로 열 구글 주소 (ios_mode에 따라)"""
        self.use(settings)
        c = self.copies.get(key)
        if not c:
            raise CloudError("복사본이 없습니다 (정리됐거나 서버가 다시 시작됨). 다시 재생해 주세요.")
        if settings.get("ios_mode") == "public":
            return await self.public_url(settings, c)
        return await self.url_for(settings, key)

    async def public_url(self, settings, c):
        if not c.get("public"):
            # "링크가 있는 모든 사용자 - 뷰어"로 공유 (rclone link). 복사본은 보관 시간이 지나면 지워진다
            await self._rclone("link", c["path"], timeout=60)
            c["public"] = True
        fid = quote(c["id"], safe="")
        if settings.get("api_key"):
            return f"{DRIVE_FILE}{fid}?alt=media&supportsAllDrives=true&key={quote(settings['api_key'], safe='')}"
        return f"{USERCONTENT}?id={fid}&export=download&confirm=t"

    # -- 정리 --
    async def sweep(self, settings, force=False):
        if not settings.get("temp_dir") or (not force and time.time() - self._last_sweep < SWEEP_EVERY):
            return
        self._last_sweep = time.time()
        self.use(settings)
        keep = settings["keep_hours"]
        try:
            # (--drive-use-created-date: 복사본은 원본의 수정 시각을 물려받아 며칠 전으로 보인다 - 만든 시각으로 재야 방금 만든 것을 안 지운다)
            await self._rclone("delete", "--drive-use-trash=false", "--drive-use-created-date", "--min-age", f"{keep}h",
                               settings["temp_dir"], timeout=300)
        except CloudError as e:
            log.warning("클라우드 재생 임시 폴더 정리 실패: %s", e)
        cut = time.time() - keep * 3600
        for k in [k for k, c in self.copies.items() if c["at"] < cut]:
            self.copies.pop(k, None)
            self._locks.pop(k, None)

    async def loop(self):
        while True:
            await asyncio.sleep(SWEEP_EVERY)
            s = load_settings()
            if s["enabled"]:
                await self.sweep(s, force=True)

    # -- 연결 시험 --
    async def test(self, settings, http):
        """임시 폴더 만들기 -> 그 폴더의 ID -> 재생용 계정의 토큰을 주소에 붙여 구글에 물어봄. [(단계, 성공, 내용)]"""
        steps = []
        self.use(settings)
        conf = self.conf or folder_watch.rclone_config()
        if self.conf and not os.path.isfile(self.conf):
            return [("rclone.conf", False, f"파일이 없습니다: {self.conf}")]
        steps.append(("rclone.conf", True, conf or "rclone 기본 위치"))
        if not settings.get("temp_dir"):
            return [("설정", False, "임시 폴더가 비어 있습니다.")]
        try:
            await self._rclone("mkdir", settings["temp_dir"], timeout=60)
            fid = await self._stat_id(settings["temp_dir"])
            steps.append(("임시 폴더", True, f"{settings['temp_dir']} (ID {fid[:8]}…)"))
        except CloudError as e:
            return steps + [("임시 폴더", False, str(e))]
        viewer = settings["viewer_remote"] or _remote_name(settings["temp_dir"])
        try:
            tok = await self.token(viewer)
            steps.append(("재생용 계정 토큰", True, viewer + ("" if settings["viewer_remote"] else " (임시 폴더와 같은 계정 - 브라우저에 그 계정의 토큰이 감)")))
        except CloudError as e:
            return steps + [("재생용 계정 토큰", False, str(e))]
        url = f"{DRIVE_FILE}{quote(fid, safe='')}?fields=id,name&supportsAllDrives=true"
        try:
            async with http.get(url, headers={"Authorization": f"Bearer {tok}"}, timeout=20) as r:
                body = (await r.text())[:300]
                if r.status == 200:
                    steps.append(("임시 폴더 보기", True, "재생용 계정이 임시 폴더를 볼 수 있습니다."))
                elif r.status == 404:
                    steps.append(("임시 폴더 보기", False, f"재생용 계정({viewer})이 임시 폴더를 못 봅니다 - 드라이브에서 그 폴더를 이 계정에 공유(뷰어)해 주세요."))
                elif r.status in (401, 403):
                    steps.append(("임시 폴더 보기", False, f"구글이 토큰을 거절했습니다 (HTTP {r.status}): {google_error(body)}"))
                else:
                    steps.append(("임시 폴더 보기", False, f"HTTP {r.status}: {google_error(body)}"))
        except Exception as e:  # noqa: BLE001
            steps.append(("임시 폴더 보기", False, f"구글에 연결하지 못했습니다: {e}"))
        steps += await self._test_media(settings, http, tok)
        if settings.get("ios_mode") in ("token", "public"):
            steps += await self._test_ios(settings, http)
        return steps

    async def _test_ios(self, settings, http):
        """아이패드·아이폰 방식으로 마지막 복사본 앞 1KB를 받아 본다 (헤더 없이 주소만 - 재생기가 넘겨받는 주소와 같게).
        이 서버에서 받아 보는 것이라 브라우저와 다를 수 있다 (구글은 받는 쪽 IP 등으로 자동 요청을 거른다)"""
        mode = settings["ios_mode"]
        name = f"아이패드·아이폰 ({'토큰을 주소에' if mode == 'token' else '공개 링크' + (' + API 키' if settings.get('api_key') else '')})"
        latest = max((c for c in self.copies.values() if c.get("temp") == settings["temp_dir"]), key=lambda c: c["at"], default=None)
        if not latest:
            return [(name, True, "아직 복사본이 없어 건너뜀 - 드라이브에서 바로 재생을 한 번 고른 뒤 다시 시험하세요.")]
        try:
            url = await self.public_url(settings, latest) if mode == "public" else drive_url(
                latest["id"], await self.token(settings["viewer_remote"] or _remote_name(latest["temp"])))
        except CloudError as e:
            return [(name, False, str(e))]
        try:
            async with http.get(url, headers={"Range": "bytes=0-1023"}, timeout=20) as r:
                st, ctype, body = r.status, r.headers.get("Content-Type", ""), (await r.read())[:1500]
        except Exception as e:  # noqa: BLE001
            return [(name, False, f"구글에 연결하지 못했습니다: {e}")]
        if st in (200, 206) and "json" not in ctype and "html" not in ctype:
            note = f"HTTP {st} · {ctype or '형식 모름'} - 받을 수 있습니다."
            if "video" not in ctype and "mp4" not in ctype:
                note += " (영상 형식으로 오지 않아 Safari가 못 열 수도 있음 - 아이패드에서 직접 틀어 확인)"
            return [(name, True, note)]
        why = google_error(body)
        if "automated" in why.lower() or "unusual traffic" in why.lower():
            why += " - 구글이 자동 요청으로 막음. 다른 방식(공개 링크)을 써 보세요." if mode == "token" else " - 구글이 자동 요청으로 막음."
        return [(name, False, f"HTTP {st}: {why}")]

    async def _test_media(self, settings, http, tok):
        """마지막 복사본의 앞부분(1KB)을 재생과 같은 방식(토큰을 Authorization 헤더로 - 브라우저의 서비스 워커가 이렇게 받는다)으로
        받아 본다. 안 되면 구글이 보낸 이유(reason·message)를 그대로"""
        name = "영상 받기 (마지막 복사본 앞 1KB)"
        latest = max((c for c in self.copies.values() if c.get("temp") == settings["temp_dir"]), key=lambda c: c["at"], default=None)
        if not latest:
            return [(name, True, "아직 복사본이 없어 건너뜀 - 드라이브에서 바로 재생을 한 번 고른 뒤 다시 시험하세요.")]
        url = f"{DRIVE_FILE}{quote(latest['id'], safe='')}?alt=media&supportsAllDrives=true"
        try:
            async with http.get(url, headers={"Range": "bytes=0-1023", "Authorization": f"Bearer {tok}"}, timeout=20) as r:
                st, ctype, body = r.status, r.headers.get("Content-Type", ""), (await r.read())[:1500]
        except Exception as e:  # noqa: BLE001
            return [(name, False, f"구글에 연결하지 못했습니다: {e}")]
        if st in (200, 206) and "json" not in ctype:
            return [(name, True, f"HTTP {st} · {ctype or '형식 모름'} - 받을 수 있습니다.")]
        hint = " - 복사본이 지워졌습니다. 다시 재생하면 새로 복사합니다." if st == 404 else ""
        return [(name, False, f"HTTP {st}: {google_error(body)}{hint}")]

    def warm_local(self, settings, local_path, size=0):
        """원본(mount 경로)을 로컬 캐시 채우기 줄에 넣는다. 넣었으면 True"""
        if not settings.get("warm_cache"):
            return False
        p = str(local_path or "")
        cur = self.warm.get(p)
        if cur and cur["state"] in ("대기", "받는 중", "끝"):
            return False
        size = int(size or 0)
        rec = {"state": "대기", "size": size, "done": 0, "note": "", "at": time.time(), "name": os.path.basename(p)}
        if not p.startswith("/") or not os.path.isfile(p):
            rec.update(state="건너뜀", note="이 서버에서 그 경로가 안 보임 (rclone mount 경로가 다름)")
        elif size and size > settings["warm_max_gb"] * 1024 ** 3:
            rec.update(state="건너뜀", note=f"{size / 1024 ** 3:.1f}GB - 최대 {settings['warm_max_gb']:g}GB보다 큼")
        self.warm[p] = rec
        self._trim_warm()
        if rec["state"] != "대기":
            return False
        if self._warm_q is None:
            self._warm_q = asyncio.Queue()
        self._warm_q.put_nowait(p)
        if self._warm_task is None or self._warm_task.done():
            self._warm_task = asyncio.ensure_future(self._warm_worker())
        return True

    def _trim_warm(self):
        old = sorted(self.warm, key=lambda k: self.warm[k]["at"])
        for k in old[:max(0, len(old) - WARM_KEEP)]:
            if self.warm[k]["state"] not in ("대기", "받는 중"):
                self.warm.pop(k, None)

    async def _warm_worker(self):
        while self._warm_q is not None and not self._warm_q.empty():
            p = await self._warm_q.get()
            rec = self.warm.get(p)
            if not rec or rec["state"] != "대기":
                continue
            rec["state"], t0 = "받는 중", time.time()
            try:
                await asyncio.to_thread(self._read_through, p, rec)
                rec.update(state="끝", note=f"{rec['done'] / 1024 ** 3:.2f}GB, {time.time() - t0:.0f}초")
                log.info("로컬 rclone 캐시 채움: %s (%s)", rec["name"], rec["note"])
            except OSError as e:
                rec.update(state="실패", note=str(e)[:200])
                log.warning("로컬 rclone 캐시 채우기 실패: %s: %s", rec["name"], e)
            rec["at"] = time.time()

    @staticmethod
    def _read_through(path, rec):
        with open(path, "rb", buffering=0) as f:
            while True:
                b = f.read(WARM_CHUNK)
                if not b:
                    break
                rec["done"] += len(b)

    def warm_status(self):
        return sorted(({"path": k, **v} for k, v in self.warm.items()), key=lambda x: -x["at"])[:20]


CLOUD = CloudPlay()
