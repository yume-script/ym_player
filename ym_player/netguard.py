"""스트림 중계(/api/stream)가 이 서버 안쪽(127.0.0.1·집 안 네트워크·클라우드 메타데이터)을 대신 열어 주지 않게.

- 관리자가 아닌 사용자·외부 앱 재생 토큰(?xt=)으로 온 중계는 공인 주소만 연다.
- 다만 관리자가 소스로 넣은 주소(설정의 http(s) 주소, IPTV 채널 목록의 주소)의 호스트:포트와
  MP_STREAM_ALLOW(쉼표로 호스트 또는 호스트:포트)는 집 안 주소여도 연다 (집 안 tvheadend·라디오 같은 것).
- 두 곳에서 막는다: 주소에 IP가 바로 적혔으면 요청 전에(check_url - aiohttp는 IP 주소에는 DNS 조회를 하지 않음),
  호스트 이름이면 연결할 때 DNS 결과로(GuardResolver - 검사 뒤 DNS 답을 바꾸는 수법도 막힘). 리다이렉트도 한 단계마다.
"""
import ipaddress
import os
from urllib.parse import urlsplit

from aiohttp.abc import AbstractResolver
from aiohttp.resolver import DefaultResolver


class Blocked(Exception):
    """열지 않는 안쪽 주소"""


def ip_blocked(ip):
    """공인 주소가 아니면 True (사설·루프백·링크 로컬·예약·멀티캐스트·모양이 틀린 것)"""
    try:
        addr = ipaddress.ip_address(str(ip).split("%", 1)[0])
    except ValueError:
        return True
    if addr.version == 6:
        if addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        elif addr.sixtofour:
            addr = addr.sixtofour
        elif addr.teredo:
            addr = addr.teredo[1]
    return not addr.is_global or addr.is_multicast


def _norm_host(host):
    return str(host or "").strip().strip("[]").lower().rstrip(".")


def host_port(url):
    """http(s) 주소 -> (호스트, 포트) 또는 None"""
    try:
        p = urlsplit(str(url))
        if p.scheme not in ("http", "https") or not p.hostname:
            return None
        return _norm_host(p.hostname), p.port or (443 if p.scheme == "https" else 80)
    except ValueError:
        return None


def env_allowed(raw=None):
    """MP_STREAM_ALLOW -> {(호스트, 포트 또는 None)}"""
    raw = os.environ.get("MP_STREAM_ALLOW", "") if raw is None else raw
    out = set()
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        hp = host_port(part if "://" in part else "http://" + part)
        if not hp:
            continue
        explicit = "://" in part or (":" in part.rsplit("]", 1)[-1])
        out.add((hp[0], hp[1] if explicit else None))
    return out


class Policy:
    """allowed: (호스트, 포트) 집합을 돌려주는 함수 (포트가 None이면 그 호스트의 모든 포트)"""

    def __init__(self, allowed):
        self._allowed = allowed

    def allowed(self, host, port):
        host = _norm_host(host)
        hosts = self._allowed()
        return (host, int(port)) in hosts or (host, None) in hosts

    def check_url(self, url):
        """요청 전에: 주소의 호스트가 IP이고 안쪽이면 Blocked (호스트 이름은 GuardResolver가 연결할 때 본다)"""
        hp = host_port(url)
        if not hp:
            raise Blocked("http(s) 주소만 중계합니다.")
        host, port = hp
        try:
            ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            if host == "localhost" or host.endswith(".localhost"):
                if not self.allowed(host, port):
                    raise Blocked(f"이 서버 안쪽 주소({host})는 관리자만 중계할 수 있습니다.")
            return
        if ip_blocked(host) and not self.allowed(host, port):
            raise Blocked(f"집 안·서버 안쪽 주소({host})는 관리자만 중계할 수 있습니다.")


class GuardResolver(AbstractResolver):
    """DNS 결과에 안쪽 주소가 섞여 있으면 연결하지 않는다 (소스로 넣은 호스트:포트는 그대로)"""

    def __init__(self, policy, inner=None):
        self._policy = policy
        self._inner = inner or DefaultResolver()

    async def resolve(self, host, port=0, *args, **kwargs):
        infos = await self._inner.resolve(host, port, *args, **kwargs)
        if self._policy.allowed(host, port):
            return infos
        bad = [i["host"] for i in infos if ip_blocked(i["host"])]
        if bad:
            raise OSError(f"{host}가 집 안·서버 안쪽 주소({bad[0]})를 가리켜 중계하지 않습니다 (관리자만 됨).")
        return infos

    async def close(self):
        await self._inner.close()
