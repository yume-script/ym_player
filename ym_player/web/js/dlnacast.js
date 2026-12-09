// 네트워크 리시버 (DLNA / UPnP) - 재생 중인 소리를 집 안의 AV 리시버·네트워크 스피커로 (서버 dlna.py)
// 서버의 ffmpeg가 재생 주소를 MP3로 바꿔 리시버에 보내고, 리시버가 직접 받아 재생한다.
// 이 모듈은 고른 리시버를 기억하고 재생기의 재생·멈춤·탐색·채널 변경에 맞춰 서버에 알린다.
import { api } from './util.js';

let receivers = null;      // [{id, name, model}] (null: 아직 안 찾음)
let chosen = null;         // 고른 리시버 {id, name}
let session = null;        // 서버가 보내는 중인 것 (null: 멈춤)
let sentKey = '';          // 보낸 주소 (같은 주소면 다시 안 보냄)
let seq = 0;

export function state() {
    return { receivers, chosen, session };
}

/** 리시버 목록 - refresh면 다시 찾는다 (서버가 1분 동안 기억) */
export async function find(refresh = false) {
    const r = await api(`/api/cast/receivers${refresh ? '?refresh=1' : ''}`);
    receivers = r.receivers || [];
    session = r.session || null;
    if (session && !chosen) chosen = { id: session.receiver.id, name: session.receiver.name };
    return receivers;
}

export function active() {
    return !!chosen;
}

/** 이 리시버로 보내기 시작 (src: {url, start, live, title}) */
export async function choose(rec, src) {
    chosen = { id: rec.id, name: rec.name };
    sentKey = '';
    if (src) await send(src);
}

/** 지금 재생을 리시버로 (이전 것은 서버가 멈춤) */
export async function send(src) {
    if (!chosen || !src || !src.url) return null;
    const my = ++seq;
    sentKey = src.url;
    const r = await api('/api/cast/start', { method: 'POST',
        json: { receiver: chosen.id, url: src.url, start: src.start || 0, live: !!src.live, title: src.title || '' } });
    if (my === seq) session = r.session;
    return session;
}

/** 같은 주소를 이미 보내는 중인지 */
export function sending(url) {
    return !!session && sentKey === url;
}

/** 잠깐 멈춤 (고른 리시버는 기억 - 다시 재생하면 이어서) */
export async function pause() {
    seq++;
    if (!session) return;
    session = null;
    sentKey = '';
    try { await api('/api/cast/stop', { method: 'POST' }); } catch (e) { /* 무시 */ }
}

/** 끊기 - 리시버를 잊는다 */
export async function off() {
    chosen = null;
    await pause();
}

export async function volume(v) {
    const r = await api('/api/cast/volume', v === undefined ? {} : { method: 'POST', json: { volume: v } });
    return r.volume;
}
