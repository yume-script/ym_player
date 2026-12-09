// 소리 출력 장치 - 재생기 소리만 고른 장치(헤드폰·HDMI·USB DAC·블루투스 …)로 보낸다 (이 브라우저에 기억 - yp_audio_sink).
// - 재생기와 스피커 사이의 "출력 래퍼": <video> 소리는 그대로 두고 나가는 곳만 바꾼다. 효과(EQ·서라운드)는 출력 장치가 한다.
// - <video>는 HTMLMediaElement.setSinkId, 라디오 시각화처럼 소리를 AudioContext로 끌어간 경우는 AudioContext.setSinkId.
// - 크롬·엣지·파이어폭스(데스크톱). 아이폰·아이패드 Safari는 안 됨 (메뉴가 안 보임).
// - 장치 이름은 브라우저 허락(마이크 권한 또는 파이어폭스의 장치 고르기 창)을 받아야 보인다. 허락 전에는 "장치 1, 2 …".
// - 두 번째 출력(함께 듣기): 재생 중인 <video>의 소리를 captureStream으로 복사해 따로 만든 AudioContext로 다른 장치에도
//   보낸다 (예: 에어팟 두 개). 소리 크기·음소거는 재생기를 따르고, 블루투스처럼 늦게 나오는 장치에 맞추도록 지연(ms)을 줄 수 있다.
//   크롬·엣지만 (AudioContext.setSinkId). 다른 사이트에서 CORS 없이 바로 받는 영상은 브라우저가 복사를 막아 조용하다.
import { storeGet, storeSet } from './util.js';

const KEY = 'yp_audio_sink';
const targets = new Set();   // 소리를 내보내는 것들 (<video>, AudioContext)
let sink = storeGet(KEY, '') || '';

export const supported = () => typeof HTMLMediaElement !== 'undefined' && 'setSinkId' in HTMLMediaElement.prototype
    && !!(navigator.mediaDevices && navigator.mediaDevices.enumerateDevices);

export const current = () => sink;

async function applyTo(t) {
    if (!t || typeof t.setSinkId !== 'function') return;
    // AudioContext는 기본 장치를 ''로, 그 밖은 id 문자열로 받는다
    if ((t.sinkId || '') === sink) return;
    await t.setSinkId(sink);
}

/** 소리를 내는 것(<video>/AudioContext)을 등록하고 고른 장치로 맞춘다 (처음 한 번) */
export function track(t) {
    if (!t || !supported()) return;
    targets.add(t);
    if (sink) applyTo(t).catch((e) => console.warn('[소리 출력] 장치를 바꾸지 못했습니다:', e.message));
    if (t instanceof HTMLMediaElement) {   // 두 번째 출력은 마지막 <video>를 따라간다
        lastEl = t;
        if (second.on && secondSupported()) _bind(t);
    }
}

export function untrack(t) { targets.delete(t); }

/** 출력 장치 목록 [{id, label}] - 첫 줄은 시스템 기본. 이름이 비면 "장치 N" */
export async function list() {
    if (!supported()) return [];
    const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'audiooutput');
    const out = [{ id: '', label: '시스템 기본 장치' }];
    let n = 0;
    for (const d of devs) {
        if (d.deviceId === 'default' || d.deviceId === '') continue;   // (크롬의 "기본" 항목은 위 줄과 같음)
        n += 1;
        out.push({ id: d.deviceId, label: d.label || `장치 ${n}` });
    }
    return out;
}

/** 장치 이름이 보이는지 (허락을 받았는지) */
export async function hasLabels() {
    if (!supported()) return false;
    const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'audiooutput');
    return devs.some((d) => d.label);
}

/** 장치 이름을 보려고 허락을 받는다 - 파이어폭스는 장치 고르기 창(고른 장치를 돌려줌), 크롬은 마이크 권한 */
export async function askPermission() {
    const md = navigator.mediaDevices;
    if (md.selectAudioOutput) {
        const d = await md.selectAudioOutput();
        return d && d.deviceId;
    }
    const stream = await md.getUserMedia({ audio: true });
    stream.getTracks().forEach((t) => t.stop());
    return null;
}

/** 출력 장치를 바꾸고 기억한다. 실패하면 예전 장치로 되돌리고 오류를 던진다 */
export async function choose(id) {
    const prev = sink;
    sink = id || '';
    try {
        for (const t of targets) await applyTo(t);
        storeSet(KEY, sink);
    } catch (e) {
        sink = prev;
        for (const t of targets) await applyTo(t).catch(() => {});
        throw e;
    }
}

// 고른 장치를 뺐으면(블루투스 꺼짐 등) 브라우저가 기본 장치로 내보낸다. 다시 꽂으면 그 장치로.
if (supported() && navigator.mediaDevices.addEventListener) {
    navigator.mediaDevices.addEventListener('devicechange', () => {
        if (sink) for (const t of targets) applyTo(t).catch(() => {});
    });
}


// ---------------------------------------------------------------------------
// 두 번째 출력 (함께 듣기)
// ---------------------------------------------------------------------------
const KEY2 = 'yp_audio_sink2';
const DELAY_MAX = 1000;
let second = { on: false, id: '', delay: 0, ...(storeGet(KEY2, {}) || {}) };
let lastEl = null;   // 마지막으로 등록한 <video> (두 번째 출력이 따라감)
const s2 = { ctx: null, src: null, track: null, delay: null, gain: null, analyser: null, el: null, stream: null };

export const secondSupported = () => supported() && typeof AudioContext !== 'undefined'
    && 'setSinkId' in AudioContext.prototype && 'captureStream' in HTMLMediaElement.prototype;

export const secondState = () => ({ ...second });

function _save2() { storeSet(KEY2, { on: second.on, id: second.id, delay: second.delay }); }

function _syncGain() {
    if (s2.gain && s2.el) s2.gain.gain.value = s2.el.muted ? 0 : s2.el.volume;
}

/** 지금 <video>의 소리 줄(track)이 바뀌었으면 다시 문다 (채널을 바꾸면 줄이 바뀜) */
function _rewire() {
    if (!s2.ctx || !s2.el) return;
    if (s2.ctx.state === 'suspended') s2.ctx.resume().catch(() => {});
    if (!s2.stream) {
        try { s2.stream = s2.el.captureStream(); } catch (e) { console.warn('[두 번째 출력] 소리를 복사하지 못했습니다:', e.message); return; }
        s2.stream.addEventListener('addtrack', _rewire);
        s2.stream.addEventListener('removetrack', _rewire);
    }
    const t = s2.stream.getAudioTracks()[0] || null;
    if (t === s2.track) return;
    if (s2.src) { try { s2.src.disconnect(); } catch (e) { /* 이미 끊김 */ } s2.src = null; }
    s2.track = t;
    if (!t) return;
    s2.src = s2.ctx.createMediaStreamSource(new MediaStream([t]));
    s2.src.connect(s2.delay);
}

function _unbind() {
    if (s2.el) {
        s2.el.removeEventListener('volumechange', _syncGain);
        s2.el.removeEventListener('playing', _rewire);
    }
    if (s2.stream) {
        s2.stream.removeEventListener('addtrack', _rewire);
        s2.stream.removeEventListener('removetrack', _rewire);
    }
    if (s2.src) { try { s2.src.disconnect(); } catch (e) { /* 이미 끊김 */ } }
    Object.assign(s2, { src: null, track: null, el: null, stream: null });
}

/** 두 번째 출력을 이 <video>에 문다 (켜 있을 때) */
function _ensureCtx() {
    if (!s2.ctx) {
        s2.ctx = new AudioContext();
        s2.delay = s2.ctx.createDelay(DELAY_MAX / 1000 + 0.1);
        s2.gain = s2.ctx.createGain();
        s2.analyser = s2.ctx.createAnalyser();
        s2.delay.connect(s2.gain);
        s2.gain.connect(s2.analyser);
        s2.analyser.connect(s2.ctx.destination);
        if (second.id) s2.ctx.setSinkId(second.id).catch((e) => console.warn('[두 번째 출력] 장치를 바꾸지 못했습니다:', e.message));
    }
    s2.delay.delayTime.value = second.delay / 1000;
    // (새로고침 뒤 처음엔 브라우저가 소리를 막아 둘 수 있다 - 재생할 때마다 다시 깨운다)
    if (s2.ctx.state === 'suspended') s2.ctx.resume().catch(() => {});
}

function _bind(el) {
    if (!second.on || !secondSupported() || !el) return;
    _ensureCtx();
    if (s2.el !== el) {
        _unbind();
        s2.el = el;
        el.addEventListener('volumechange', _syncGain);
        el.addEventListener('playing', _rewire);
    }
    _syncGain();
    _rewire();
}

async function _stop2() {
    _unbind();
    if (s2.ctx) { const c = s2.ctx; s2.ctx = null; await c.close().catch(() => {}); }
}

/** 두 번째 출력 켜기/장치 바꾸기 (id: 장치, '' = 시스템 기본) */
export async function chooseSecond(id) {
    if (!secondSupported()) throw new Error('이 브라우저는 두 번째 출력을 지원하지 않습니다 (크롬·엣지)');
    const prev = { ...second };
    second = { ...second, on: true, id: id || '' };
    try {
        _ensureCtx();   // (재생 전이어도 장치는 맞춰 둔다)
        if ((s2.ctx.sinkId || '') !== second.id) await s2.ctx.setSinkId(second.id);
        _bind(lastEl);
        _save2();
    } catch (e) {
        second = prev;
        if (!prev.on) await _stop2();
        throw e;
    }
}

export async function stopSecond() {
    second = { ...second, on: false };
    _save2();
    await _stop2();
}

/** 두 번째 출력 지연 (ms) - 늦게 나오는 장치(블루투스)와 맞출 때 */
export function setSecondDelay(ms) {
    second.delay = Math.max(0, Math.min(DELAY_MAX, Math.round(Number(ms) || 0)));
    if (s2.delay) s2.delay.delayTime.value = second.delay / 1000;
    _save2();
}

/** 두 번째 출력에서 지금 나가는 소리 크기 (0~1, 시험·표시용) */
export function secondLevel() {
    if (!s2.analyser) return 0;
    const d = new Uint8Array(s2.analyser.fftSize);
    s2.analyser.getByteTimeDomainData(d);
    let mx = 0;
    for (const x of d) mx = Math.max(mx, Math.abs(x - 128));
    return mx / 128;
}

export const SECOND_DELAY_MAX = DELAY_MAX;


// ---------------------------------------------------------------------------
// 네트워크 기기 (AirPlay · Chromecast) - 브라우저가 가진 기기 고르기 창을 띄운다.
// Safari(아이폰·맥)는 AirPlay 수신기(AirPlay 2 리시버·HomePod·애플 TV), 안드로이드 크롬은 Chromecast.
// 브라우저가 영상 주소를 그 기기에 넘겨 기기가 직접 받는다. (hls.js 같은 MSE 재생은 기기로 못 넘길 수 있다)
// ---------------------------------------------------------------------------
export function remoteSupported(el) {
    const v = el || (typeof HTMLVideoElement !== 'undefined' ? HTMLVideoElement.prototype : null);
    return !!v && (typeof v.webkitShowPlaybackTargetPicker === 'function' || ('remote' in v));
}

export const remoteKind = () => (typeof HTMLVideoElement !== 'undefined'
    && typeof HTMLVideoElement.prototype.webkitShowPlaybackTargetPicker === 'function' ? 'AirPlay' : 'Chromecast');

/** 기기 고르기 창 (AirPlay / Remote Playback). 사용자가 누른 그 순간에 불러야 한다 */
export async function promptRemote(el) {
    if (!el) throw new Error('재생 중인 영상이 없습니다');
    el.disableRemotePlayback = false;
    if (typeof el.webkitShowPlaybackTargetPicker === 'function') { el.webkitShowPlaybackTargetPicker(); return; }
    if (el.remote && el.remote.prompt) { await el.remote.prompt(); return; }
    throw new Error('이 브라우저는 네트워크 기기로 보내기를 지원하지 않습니다');
}

/** 지금 네트워크 기기로 재생 중인지 */
export function remoteConnected(el) {
    if (!el) return false;
    if (el.webkitCurrentPlaybackTargetIsWireless) return true;
    return !!(el.remote && el.remote.state === 'connected');
}
