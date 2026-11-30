"""서비스 워커(sw.js)의 클라우드 직접 재생: /api/cloud-play/sw/<키>를 가로채 토큰을 헤더로 붙여 구글에서 범위대로 받는다 (node로)"""
import json
import shutil
import subprocess

import pytest

from ym_player import server

HARNESS = r"""
const handlers = {};
globalThis.self = { addEventListener: (t, f) => { handlers[t] = f; }, location: { origin: 'https://y.example' },
                    skipWaiting() {}, clients: { claim() {} } };
globalThis.caches = { keys: async () => [], open: async () => ({ match: async () => null, put() {} }), delete: async () => true };
const calls = [];
let tokens = ['T1', 'T2'], authN = 0, failFirst = false;
globalThis.fetch = async (url, init = {}) => {
  url = String(url);
  calls.push({ url, headers: init.headers || {} });
  if (url.startsWith('/api/cloud-play/auth/')) {
    const tok = tokens[Math.min(authN++, tokens.length - 1)];
    return new Response(JSON.stringify({ url: 'https://www.googleapis.com/drive/v3/files/F?alt=media&supportsAllDrives=true',
      token: tok, size: 1000, type: 'video/mp4', expires_in: 3600 }), { status: 200 });
  }
  if (url.startsWith('https://www.googleapis.com/')) {
    if (failFirst && init.headers.Authorization === 'Bearer T1') return new Response('{}', { status: 401 });
    if (init.headers.Authorization === 'Bearer BAD') return new Response('{}', { status: 403 });
    const m = /bytes=(\d+)-(\d+)/.exec(init.headers.Range);
    return new Response('x'.repeat(Number(m[2]) - Number(m[1]) + 1), { status: 206 });
  }
  return new Response('nope', { status: 404 });
};
SW_SOURCE
async function hit(path, range) {
  let p = null;
  const headers = range ? { Range: range } : {};
  handlers.fetch({ request: new Request('https://y.example' + path, { headers }), respondWith: (x) => { p = x; } });
  if (!p) return null;
  const r = await p;
  return { status: r.status, range: r.headers.get('Content-Range'), len: r.headers.get('Content-Length'),
           type: r.headers.get('Content-Type'), body: (await r.text()).length };
}
(async () => {
  const K = '/api/cloud-play/sw/0123456789abcdef0123';
  const out = {};
  out.open = await hit(K, 'bytes=0-');
  out.mid = await hit(K, 'bytes=100-199');
  out.past = await hit(K, 'bytes=900-5000');
  out.full = await hit(K, '');
  out.beyond = await hit(K, 'bytes=2000-');
  out.other = await hit('/api/other', '');
  out.google = calls.filter((c) => c.url.startsWith('https://')).map((c) => [c.headers.Authorization, c.headers.Range]);
  out.auths = calls.filter((c) => c.url.startsWith('/api/cloud-play/auth/')).length;
  // 토큰이 만료돼 401 -> 새 토큰으로 한 번 더
  failFirst = true; tokens = ['T1', 'T2']; authN = 0; calls.length = 0;
  const K2 = '/api/cloud-play/sw/aaaaaaaaaaaaaaaaaaaa';
  out.retry = await hit(K2, 'bytes=0-9');
  out.retryAuth = calls.filter((c) => c.url.startsWith('https://')).map((c) => c.headers.Authorization);
  // 구글이 거부 -> 502 (재생기가 Plex로)
  tokens = ['BAD']; authN = 0;
  out.denied = await hit('/api/cloud-play/sw/bbbbbbbbbbbbbbbbbbbb', 'bytes=0-9');
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_sw_cloud_range(tmp_path):
    js = tmp_path / "sw_test.mjs"
    js.write_text(HARNESS.replace("SW_SOURCE", server._SW_JS.replace("__TOKEN__", "T")), encoding="utf-8")
    out = json.loads(subprocess.run(["node", str(js)], capture_output=True, text=True, timeout=30, check=True).stdout)
    assert out["open"] == {"status": 206, "range": "bytes 0-999/1000", "len": "1000", "type": "video/mp4", "body": 1000}
    assert out["mid"] == {"status": 206, "range": "bytes 100-199/1000", "len": "100", "type": "video/mp4", "body": 100}
    assert out["past"]["range"] == "bytes 900-999/1000" and out["past"]["body"] == 100        # 파일 끝까지로 줄임
    assert out["full"]["status"] == 200 and out["full"]["range"] is None and out["full"]["len"] == "1000"
    assert out["beyond"]["status"] == 416 and out["beyond"]["range"] == "bytes */1000"
    assert out["other"] is None                                                                  # 다른 주소는 안 건드림
    assert out["google"][0] == ["Bearer T1", "bytes=0-999"] and out["google"][1] == ["Bearer T1", "bytes=100-199"]
    assert out["auths"] == 1                                                                     # 토큰은 기억
    assert out["retry"]["status"] == 206 and out["retryAuth"] == ["Bearer T1", "Bearer T2"]
    assert out["denied"]["status"] == 502
