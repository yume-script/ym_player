// 라이브 TV 녹화 (서버 dvr.py). 편성표·재생기에서 녹화를 걸고, 녹화한 것(녹화 중인 것도)을 튼다.
// 녹화 중인 것을 틀면 지금까지 받은 데까지를 한 편처럼 열고, 끝까지 보면 더 받은 데까지 다시 불러 이어 본다 (타임시프트).
import { api, h, icon, toast, modal, fmtHM } from './util.js';
import { registry } from './providers/index.js';

/** 녹화 화면에서 [편성표]로 돌아갈 곳 (sessionStorage 키) - [녹화]를 누른 IPTV 화면 */
export const DVR_BACK_KEY = 'ym.dvr.back';

let cache = null;          // 마지막으로 받은 /api/dvr
let loading = null;
const listeners = new Set();

/** 녹화 목록 (maxAge ms 안에 받은 것이 있으면 그것) */
export function loadDvr(maxAge = 15000) {
    if (cache && Date.now() - cache.at < maxAge) return Promise.resolve(cache.data);
    if (!loading) {
        loading = api('/api/dvr')
            .then((j) => { cache = { at: Date.now(), data: j }; listeners.forEach((fn) => fn(j)); return j; })
            .finally(() => { loading = null; });
    }
    return loading;
}

export function dvrCached() { return cache ? cache.data : null; }
export function onDvrChange(fn) { listeners.add(fn); return () => listeners.delete(fn); }
export function refreshDvr() { cache = null; return loadDvr().catch(() => null); }

export function canRecord() { return registry.isAdmin(); }

/** 이 채널·시작 시각의 예약/녹화 (없으면 null) */
export function recFor(provider, channel, start) {
    const d = dvrCached();
    if (!d) return null;
    return (d.recs || []).find((r) => r.sid === provider.id && r.ch_id === String(channel.id)
        && (start == null ? r.status === 'recording' : r.start === start) && (r.status === 'scheduled' || r.status === 'recording')) || null;
}

/** 이 채널에서 지금 녹화 중인 것 */
export function recordingOf(provider, channel) { return recFor(provider, channel, null); }

/** 이 채널의 편성에 걸린 매회 녹화 규칙 */
function ruleFor(provider, channel, title) {
    const d = dvrCached();
    const norm = (s) => String(s || '').replace(/\s+/g, '').toLowerCase();
    return ((d && d.rules) || []).find((r) => r.sid === provider.id && r.ch_id === String(channel.id) && norm(title).includes(norm(r.keyword))) || null;
}

/** 지금 채널 녹화 (지금 프로그램이 끝날 때까지 - 편성이 없으면 서버 설정의 분만큼) */
export async function recordNow(provider, channel) {
    const { cur } = provider.nowNext ? provider.nowNext(channel) : {};
    const j = await api('/api/dvr/recs', { method: 'POST', json: {
        sid: provider.id, ch_id: String(channel.id), now: true,
        title: cur ? cur[2] : channel.name, desc: cur ? cur[3] || '' : '', end: cur && cur[1] ? cur[1] : 0 } });
    await refreshDvr();
    toast(`녹화 시작: ${channel.name} · ${j.rec.title} (~${fmtHM(j.rec.end)})`, 'info', 5000);
    return j.rec;
}

export async function stopRec(rid) {
    const j = await api(`/api/dvr/recs/${rid}/stop`, { method: 'POST' });
    await refreshDvr();
    return j.rec;
}

export async function deleteRec(rid) {
    await api(`/api/dvr/recs/${rid}`, { method: 'DELETE' });
    await refreshDvr();
}

/** 녹화(녹화 중인 것도) 틀기. fromStart: 처음부터 (아니면 녹화 중인 것은 지금에 가깝게) */
export async function playRec(rec, { fromStart = true } = {}) {
    const { player } = await import('./player.js');
    const base = `/api/dvr/recs/${rec.id}/index.m3u8`;
    const pb = (startTime, n = 0) => ({
        url: `${base}?v=${Date.now()}`,
        kind: 'hls',
        live: false,
        title: rec.title || rec.ch_name,
        subtitle: `${rec.ch_name} · ${dayText(rec.start)} ${fmtHM(rec.start)}${rec.status === 'recording' ? ' · 녹화 중' : ''}`,
        poster: rec.logo || '',
        startTime,
        dvr: rec.id,
        // 녹화 중이면: 끝까지 보면 그 뒤로 더 받은 데까지 다시 불러 이어 본다
        extend: rec.status === 'recording' ? async (atSec) => {
            for (let i = 0; i < 6; i++) {
                const d = await refreshDvr();
                const now = d && (d.recs || []).find((r) => r.id === rec.id);
                if (!now) return null;
                if (now.duration > atSec + 2) {
                    rec = now;
                    return pb(Math.max(0.1, atSec - 0.5), n + 1);
                }
                if (now.status !== 'recording') return null;
                await new Promise((r) => setTimeout(r, 4000));
            }
            return null;
        } : null,
    });
    // 녹화를 막 시작해 아직 받은 조각이 없으면 첫 조각까지 기다린다 (조각 하나 6초)
    if (rec.status === 'recording' && !(rec.duration > 0)) {
        const note = toast('녹화를 막 시작했습니다 - 첫 부분을 받는 중…', 'info', 20000);
        try {
            for (let i = 0; i < 12 && !(rec.duration > 0); i++) {
                await new Promise((r) => setTimeout(r, 2000));
                const d = await refreshDvr();
                const now = d && (d.recs || []).find((r) => r.id === rec.id);
                if (!now) return null;
                rec = now;
            }
        } finally { if (note && note.close) note.close(); }
        if (!(rec.duration > 0)) throw new Error(rec.error || '아직 받은 방송이 없습니다 - 채널이 나오는지 확인해 주세요.');
    }
    // 녹화 중인 것을 "지금에 가깝게" - 받은 데의 30초 전부터
    const at = fromStart || rec.status !== 'recording' ? 0.1 : Math.max(0.1, (rec.duration || 0) - 30);
    player.ref = null;
    return player.start(pb(at));
}

function dayText(t) {
    const d = new Date(t * 1000);
    return `${d.getMonth() + 1}/${d.getDate()}(${'일월화수목금토'[d.getDay()]})`;
}

/**
 * 편성표의 프로그램 하나 [시작, 끝, 제목, 설명] - 녹화 예약 / 매회 녹화 / (지금 방송이면) 지금 녹화·처음부터 보기
 * onPlay: 채널 틀기 (창 아래 버튼)
 */
export async function programDialog(provider, channel, pg, onPlay) {
    const [start, stopRaw, title, desc] = pg;
    const stop = stopRaw || start + 3600;
    const now = Date.now() / 1000;
    const live = start <= now && stop > now;
    try { await loadDvr(); } catch (e) { /* 목록을 못 받아도 예약은 해 본다 */ }
    const rec = recFor(provider, channel, start) || (live ? recordingOf(provider, channel) : null);
    const rule = ruleFor(provider, channel, title);
    let dlg = null;
    const run = (fn) => async () => {
        try { await fn(); dlg.close(); } catch (e) { toast(e.message, 'error', 6000); }
    };
    const btns = [];
    if (canRecord()) {
        if (rec && rec.status === 'recording') {
            btns.push(h('button', { class: 'btn btn-accent', on: { click: run(() => playRec(rec)) } }, icon('backward-fast'), ' 처음부터 보기'));
            btns.push(h('button', { class: 'btn', on: { click: run(async () => { await stopRec(rec.id); toast('녹화를 멈췄습니다 (받은 데까지 남김).'); }) } }, icon('stop'), ' 녹화 멈추기'));
        } else if (rec) {
            btns.push(h('button', { class: 'btn', on: { click: run(async () => { await deleteRec(rec.id); toast('예약을 지웠습니다.'); }) } }, icon('calendar-xmark'), ' 예약 지우기'));
        } else if (live) {
            btns.push(h('button', { class: 'btn btn-accent', on: { click: run(() => recordNow(provider, channel)) } }, icon('circle-dot'), ' 지금 녹화'));
        } else if (stop > now) {
            btns.push(h('button', { class: 'btn btn-accent', on: { click: run(async () => {
                await api('/api/dvr/recs', { method: 'POST', json: { sid: provider.id, ch_id: String(channel.id), title, desc: desc || '', start, end: stop } });
                await refreshDvr();
                toast(`녹화 예약: ${dayText(start)} ${fmtHM(start)} ${title}`);
            }) } }, icon('circle-dot'), ' 녹화 예약'));
        }
        if (!rule && stop > now) {
            btns.push(h('button', { class: 'btn', title: '편성표에 이 제목이 보일 때마다 알아서 예약합니다', on: { click: run(async () => {
                const kw = prompt('매회 녹화 - 이 글자가 들어간 제목을 녹화합니다 (회차 번호 등은 빼 주세요)', baseTitle(title));
                if (!kw) throw new Error('취소했습니다.');
                const j = await api('/api/dvr/rules', { method: 'POST', json: { sid: provider.id, ch_id: String(channel.id), keyword: kw } });
                await refreshDvr();
                toast(`매회 녹화: "${j.rule.keyword}" (지금 ${j.added}편 예약)`);
            }) } }, icon('repeat'), ' 매회 녹화'));
        }
    } else if (rec && rec.status === 'recording') {
        btns.push(h('button', { class: 'btn btn-accent', on: { click: run(() => playRec(rec)) } }, icon('backward-fast'), ' 처음부터 보기'));
    }
    if (onPlay && live) btns.push(h('button', { class: 'btn', on: { click: () => { dlg.close(); onPlay(); } } }, icon('play'), ' 채널 보기'));
    const state = rec ? (rec.status === 'recording' ? '● 녹화 중' : '◷ 녹화 예약됨') : (rule ? `매회 녹화 "${rule.keyword}"` : '');
    dlg = modal(title || '(제목 없음)', h('div', { class: 'dvr-prog' },
        h('p', { class: 'muted' }, `${channel.name} · ${dayText(start)} ${fmtHM(start)} ~ ${fmtHM(stop)}`,
            state ? h('b', { class: `dvr-state ${rec && rec.status === 'recording' ? 'rec' : ''}`, text: ` ${state}` }) : null),
        desc ? h('p', { class: 'dvr-desc', text: desc }) : null,
        !canRecord() && !rec ? h('p', { class: 'muted', text: '녹화는 관리자만 걸 수 있습니다.' }) : null), btns);
    return dlg;
}

/** "런닝맨 123회 (재)" -> "런닝맨" (매회 녹화 글자 기본값) */
export function baseTitle(title) {
    return String(title || '')
        .replace(/[([<〈【][^)\]>〉】]*[)\]>〉】]/g, ' ')
        .replace(/\s*(제?\s*\d+\s*(회|화|부)|ep?\.?\s*\d+|시즌\s*\d+|s\d+e\d+).*$/i, '')
        .replace(/\s+/g, ' ').trim() || String(title || '').trim();
}

/** 편성 칸에 붙일 표시 (● 녹화 중 / ◷ 예약) */
export function recMark(provider, channel, start) {
    const r = recFor(provider, channel, start);
    if (!r) return null;
    return h('span', { class: `dvr-mark ${r.status === 'recording' ? 'rec' : ''}`, title: r.status === 'recording' ? '녹화 중' : '녹화 예약됨' },
        icon(r.status === 'recording' ? 'circle' : 'clock'));
}
