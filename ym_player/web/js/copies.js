// 같은 영상을 다른 소스에서 찾기 (Plex ↔ Shyni ↔ 텔레그램) + 재생할 곳 고르기 창.
// Plex에서 고르면 텔레그램·Shyni에, Shyni에서 고르면 Plex·텔레그램에 같은 영화/회차가 있는지 보고 어디서 틀지 묻는다.
// 찾는 방법: Plex·Shyni는 그 서버의 검색(제목) -> 영화는 제목(원제)·연도, TV는 작품 이름으로 작품을 찾고 시즌·회차 번호로 회차.
// 텔레그램은 서버(/api/copies/tg - 자동 올리기 기록·TMDB·파일 이름). 설정 > 공통의 '다른 곳에 같은 영상이 있으면'을 끄면 찾지 않는다.
import { h, icon, api, modal } from './util.js';
import { registry } from './providers/index.js';

const norm = (s) => String(s || '').toLowerCase().replace(/\(\d{4}\)/g, '').replace(/[\s\p{P}\p{S}]+/gu, '');
const names = (...xs) => new Set(xs.map(norm).filter(Boolean));
const meets = (a, b) => [...a].some((x) => b.has(x));
const yearOk = (want, got) => !want || !got || Math.abs(Number(want) - Number(got)) <= 1;

/** 텔레그램 사본 (서버) -> {enabled, place|null} */
async function telegramPlace(info, only) {
    const q = new URLSearchParams({ type: info.type, title: info.title || '', original: info.original || '', year: info.year || '',
        show: info.show || '', show_original: info.showOriginal || '', season: info.season ?? '', ep: info.ep ?? '',
        tmdb: info.tmdb || '', show_tmdb: info.showTmdb || '', duration: Math.round(info.duration || 0), ...(only ? { only_enabled: 1 } : {}) });
    try {
        const r = await api(`/api/copies/tg?${q}`);
        const tg = r.found ? registry.byId(r.tg) : null;
        if (!tg || tg.kind !== 'telegram') return { enabled: r.enabled !== false, place: null };
        return { enabled: true, place: { kind: 'telegram', pid: tg.id, id: `${r.channel}:${r.msg}`, hit: r,
            label: tg.channelTitle ? tg.channelTitle(r.channel) : tg.name, sub: [tg.name, r.how].filter(Boolean).join(' · ') } };
    } catch (e) {
        return { enabled: true, place: null };
    }
}

/** Plex 소스 하나에서 찾기 -> place|null */
async function plexPlace(p, info) {
    const movie = info.type === 'movie';
    const want = movie ? names(info.title, info.original) : names(info.show, info.showOriginal);
    const query = movie ? (info.title || info.original) : (info.show || info.showOriginal);
    if (!query || !want.size) return null;
    const mc = await p.req('/hubs/search', { query, limit: 20 });
    const metas = (mc.Hub || []).flatMap((hb) => hb.Metadata || []).filter((m) => p.visible(m));
    if (movie) {
        const m = metas.find((x) => x.type === 'movie' && meets(want, names(x.title, x.originalTitle)) && yearOk(info.year, x.year));
        return m ? { kind: 'plex', pid: p.id, id: String(m.ratingKey), label: `${m.title}${m.year ? ` (${m.year})` : ''}`, sub: p.name } : null;
    }
    const show = metas.find((x) => x.type === 'show' && meets(want, names(x.title, x.originalTitle)));
    if (!show) return null;
    const leaves = (await p.req(`/library/metadata/${show.ratingKey}/allLeaves`)).Metadata || [];
    const e = leaves.find((x) => Number(x.parentIndex) === Number(info.season) && Number(x.index) === Number(info.ep));
    return e ? { kind: 'plex', pid: p.id, id: String(e.ratingKey), label: `${show.title} S${e.parentIndex} · E${e.index}`, sub: p.name } : null;
}

/** Shyni 소스 하나에서 찾기 -> place|null */
async function shyniPlace(p, info) {
    const movie = info.type === 'movie';
    const want = movie ? names(info.title, info.original) : names(info.show, info.showOriginal);
    const query = movie ? (info.title || info.original) : (info.show || info.showOriginal);
    if (!query || !want.size) return null;
    const rows = await p._get('search', { q: query, limit: 30 });
    const list = Array.isArray(rows) ? rows : (rows.items || rows.results || []);
    const kindOf = (r) => Number(r.metadata_type) || ({ movie: 1, tv: 2 }[String(r.library_type || '').toLowerCase()] || 0);
    const libOf = (r) => r.library_id ?? r.library_view_id;
    if (movie) {
        const r = list.find((x) => kindOf(x) === 1 && meets(want, names(x.title, x.original_title, x.card_title)) && yearOk(info.year, x.year));
        if (!r) return null;
        const it = p.movieItem(libOf(r), r);
        return { kind: 'shyni', pid: p.id, id: it.id, label: `${it.title}${r.year ? ` (${r.year})` : ''}`, sub: p.name };
    }
    const r = list.find((x) => kindOf(x) === 2 && meets(want, names(x.title, x.original_title, x.show_title, x.card_title)));
    if (!r) return null;
    const { items, title } = await p._episodes(libOf(r), r.id ?? r.show_id);
    const e = items.find((x) => Number(x.raw.season_number || 1) === Number(info.season) && Number(x.raw.episode_number) === Number(info.ep));
    return e ? { kind: 'shyni', pid: p.id, id: e.id, label: `${title} S${info.season} · E${info.ep}`, sub: p.name } : null;
}

/**
 * 같은 영상이 있는 다른 곳들 [{kind: plex|shyni|telegram, pid, id, label, sub, hit?}] (못 찾으면 []).
 * info: {type: movie|episode, title, original, year, show, showOriginal, season, ep, tmdb, showTmdb, duration(초)}
 * kinds: 찾을 종류 (예: ['shyni'] - Plex는 텔레그램을 따로 찾으므로). self: 지금 소스 id (빼고)
 */
export async function findCopies(info, kinds, self) {
    if (!info || (info.type !== 'movie' && info.type !== 'episode')) return [];
    const want = new Set(kinds);
    const tg = await telegramPlace(info, !want.has('telegram'));
    if (!tg.enabled) return [];
    const finders = registry.providers.filter((p) => p.id !== self && want.has(p.kind) && (p.kind === 'plex' || p.kind === 'shyni'))
        .map((p) => (p.kind === 'plex' ? plexPlace(p, info) : shyniPlace(p, info)).catch(() => null));
    const found = (await Promise.all(finders)).filter(Boolean);
    return [...(want.has('telegram') && tg.place ? [tg.place] : []), ...found];
}

const KIND = { telegram: ['paper-plane', '텔레그램', '텔레그램으로 재생'], plex: ['server', 'Plex', 'Plex로 재생'], shyni: ['star', 'Shyni', 'Shyni로 재생'],
    cloud: ['cloud', '구글 드라이브', '드라이브에서 바로 재생'] };

/** 재생할 곳 고르기 창 -> 고른 place, 이 소스로 틀면 {kind: 'self'}, 취소하면 null.
 *  here: {kind, name, note} (지금 소스 - 맨 아래 단추), extra: 창 아래에 붙일 것(예: 다음부터 묻지 않기) */
export function askPlace(name, places, here, extra = null) {
    // 이미 떠 있는 고르기 창은 닫는다 (같은 영상을 두 번 눌러 창이 겹치면, 하나를 골라도 밑의 창이 남아 안 닫히는 것처럼 보였다)
    document.querySelectorAll('.modal .source-ask').forEach((el) => { const m = el.closest('.modal'); if (m) m.remove(); });
    return new Promise((resolve) => {
        let answer = null;
        const pick = (x) => { if (answer) return; answer = x; dlg.close(); };
        const btn = (x, ic, label, sub, accent) => h('button', { class: `btn source-pick${accent ? ' btn-accent' : ''}`, on: { click: () => pick(x) } },
            icon(ic), h('span', { class: 'source-pick-text' }, h('b', { text: label }), h('small', { text: sub || '' })));
        const where = [...new Set(places.map((x) => KIND[x.kind][1]))].join('·');
        const body = h('div', { class: 'source-ask' },
            h('p', { text: `"${name}"은(는) ${where}에도 있습니다. 어디서 재생할까요?` }),
            h('div', { class: 'source-picks' },
                ...places.map((x, i) => btn(x, KIND[x.kind][0], `${KIND[x.kind][2]} · ${x.label}`, x.sub, i === 0)),
                btn({ kind: 'self' }, KIND[here.kind][0], KIND[here.kind][2], here.note || '', false)),
            extra);
        const dlg = modal('재생할 곳 고르기', body);
        document.dispatchEvent(new Event('yp-ask-open'));   // ("재생 준비 중" 안내를 닫게 - player.js)
        new MutationObserver((_, obs) => { if (!dlg.el.isConnected) { obs.disconnect(); resolve(answer); } })
            .observe(document.body, { childList: true });
        const first = dlg.el.querySelector('.btn-accent');
        if (first) first.focus();
    });
}

/** 고른 곳(place)에서 재생 정보를 받아, 원래 항목의 제목·포스터를 씌운다 (못 하면 null) */
export async function playElsewhere(place, opts, { title, subtitle, poster, onProgress } = {}) {
    const p = registry.byId(place.pid);
    if (!p) return null;
    let pb;
    try { pb = await p.getPlayback(place.id, opts); } catch (e) { console.warn(`[재생] ${KIND[place.kind][1]} 사본 재생 준비 실패:`, e.message); return null; }
    const wrap = (x) => ({
        ...x, sourceKind: place.kind, title: title || x.title, subtitle: subtitle ?? x.subtitle, poster: poster || x.poster,
        engineNote: `${KIND[place.kind][1]} · ${x.engineNote || '원본'}`,
        onProgress: (state, sec) => { if (x.onProgress) x.onProgress(state, sec); if (onProgress && state !== 'playing') onProgress(sec); },
        onStop: (sec) => { if (x.onStop) x.onStop(sec); if (onProgress) onProgress(sec); },
        reloadAt: x.reloadAt ? async (sec) => wrap(await x.reloadAt(sec)) : undefined,
        fallback: x.fallback ? async (at) => wrap(await x.fallback(at)) : null,
    });
    return wrap(pb);
}
