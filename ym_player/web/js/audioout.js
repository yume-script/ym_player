// 소리 출력 장치 - 재생기 소리만 고른 장치(헤드폰·HDMI·USB DAC·블루투스 …)로 보낸다 (이 브라우저에 기억 - yp_audio_sink).
// - 재생기와 스피커 사이의 "출력 래퍼": <video> 소리는 그대로 두고 나가는 곳만 바꾼다. 효과(EQ·서라운드)는 출력 장치가 한다.
// - <video>는 HTMLMediaElement.setSinkId, 라디오 시각화처럼 소리를 AudioContext로 끌어간 경우는 AudioContext.setSinkId.
// - 크롬·엣지·파이어폭스(데스크톱). 아이폰·아이패드 Safari는 안 됨 (메뉴가 안 보임).
// - 장치 이름은 브라우저 허락(마이크 권한 또는 파이어폭스의 장치 고르기 창)을 받아야 보인다. 허락 전에는 "장치 1, 2 …".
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
