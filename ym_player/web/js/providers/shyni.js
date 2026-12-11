// Shyni 소스 - Shyni 서버의 영화·TV·음악. 서버가 Shyni 계정으로 로그인해 이어 준다 (/api/shyni/{id}/…, shyni.py).
//   재생: 원본(/stream)을 먼저 열고 브라우저가 못 여는 형식이면 Shyni 변환(HLS)으로 (소스 설정 "재생 방식"으로 처음부터 변환도).
//   보던 위치는 Shyni에 그 계정으로 저장한다 (YMPlayer 사용자가 여럿이어도 Shyni에는 한 계정의 기록).
// 항목 id: 영화 "m:{라이브러리}:{id}", 작품 "s:{라이브러리}:{id}", 회차 "e:{라이브러리}:{작품}:{id}:{part}",
//          앨범 "a:{라이브러리}:{id}", 곡 "t:{라이브러리}:{앨범}:{id}:{part}"
import { api, fmtDuration } from '../util.js';
import { findCopies, askPlace, playElsewhere } from '../copies.js';

const KINDS = {
    movie: { list: 'movies', type: 'movie', icon: 'film', label: '영화' },
    tv: { list: 'shows', type: 'show', icon: 'tv', label: 'TV' },
    show: { list: 'shows', type: 'show', icon: 'tv', label: 'TV' },
    music: { list: 'albums', type: 'artist', icon: 'music', label: '음악' },
    artist: { list: 'albums', type: 'artist', icon: 'music', label: '음악' },
};
const LIST_TTL = 5 * 60 * 1000;
const ts = (s) => Date.parse(s || '') || 0;
/** "20시간 전" (Shyni 홈 카드처럼) */
function ago(s) {
    const t = ts(s);
    if (!t) return '';
    const m = Math.max(0, Math.floor((Date.now() - t) / 60000));
    if (m < 60) return m <= 1 ? '방금' : `${m}분 전`;
    if (m < 60 * 24) return `${Math.floor(m / 60)}시간 전`;
    if (m < 60 * 24 * 30) return `${Math.floor(m / 1440)}일 전`;
    return String(s).slice(0, 10);
}
const num = (v) => (v === null || v === undefined || v === '' ? null : Number(v));

export class ShyniProvider {
    constructor(src) {
        this.id = src.id;
        this.name = src.name;
        this.kind = 'shyni';
        this.hero = src.hero !== false;   // 영화·TV 라이브러리 위쪽 배경 배너 (소스 설정)
        this.playMode = src.play_mode === 'hls' ? 'hls' : 'auto';
        this.base = `/api/shyni/${encodeURIComponent(src.id)}`;
        this._libs = null;
        this._hidden = new Set((src.hidden_libraries || []).map(String));   // 설정에서 끈 라이브러리 (홈 섹션이 쓰는 보기는 서버가 목록에 남겨 둔다)
        this._lists = new Map();   // 라이브러리 id -> { at, rows } (목록은 한 번에 다 와서 여기서 나눠 보여 준다)
        this._eps = new Map();     // 작품 키 -> 회차 목록 (다음 회차 찾기)
    }

    _get(path, params = {}) {
        const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== ''));
        return api(`${this.base}/${path}${[...q].length ? `?${q}` : ''}`);
    }

    /** Shyni 그림 주소: 바깥 주소는 그대로, Shyni 안의 주소(/media-assets/…)는 이 서버를 거쳐 */
    img(u) {
        const s = String(u || '');
        if (!s) return '';
        if (/^https:\/\//.test(s)) return s;
        // http:// 바깥 그림은 https 화면에서 막혀서(혼합 콘텐츠) Shyni의 그림 중계(/media-assets/image)로
        if (/^http:\/\//.test(s)) return `${this.base}/media-assets/image?src=${encodeURIComponent(s)}`;
        if (s.startsWith('//')) return `https:${s}`;
        return s.startsWith('/') ? `${this.base}${s}` : `${this.base}/${s}`;
    }

    _route(id) { return `#/item/${this.id}/${encodeURIComponent(id)}`; }

    async libraries() {
        if (!this._libs) this._libs = this._get('libraries').catch((e) => { this._libs = null; throw e; });
        return this._libs;
    }

    /** 보기(view) id -> 라이브러리 id (홈·검색 항목은 보기 id만 줄 때가 있다. 보통 같은 번호) */
    async _libOfView(view) {
        try {
            const l = (await this.libraries()).find((x) => String(x.library_view_id) === String(view) || String(x.id) === String(view));
            return l ? l.id : view;
        } catch (e) { return view; }
    }

    async getLibraries() {
        const libs = await this.libraries();
        // 라이브러리는 모두 (홈 섹션이 쓰는 보기 home_feed도 - "드라마 방영중"처럼 홈에 올린 진짜 라이브러리일 수 있다). 설정에서 끈 것만 뺀다
        return libs.filter((l) => KINDS[String(l.type).toLowerCase()] && !this._hidden.has(String(l.id)))
            .sort((a, b) => (a.sort_order ?? 0) - (b.sort_order ?? 0))
            .map((l) => { const k = KINDS[String(l.type).toLowerCase()]; return { id: String(l.id), title: l.name, type: k.type, icon: k.icon }; });
    }

    librarySorts() { return [['added', '최근 추가순'], ['title', '이름'], ['year', '연도']]; }

    // ----- 카드 -----
    movieItem(lib, m) {
        const id = `m:${lib}:${m.id ?? m.metadata_item_id}`;
        const art = this.img(m.thumb_url || m.poster_url || m.art_url);
        return {
            pid: this.id, id, type: 'movie', playable: true, title: m.card_title || m.title || '', subtitle: m.card_subtitle || (m.year ? String(m.year) : ''),
            thumb: art, wideThumb: this.img(m.art_url) || art, shape: 'poster', progress: 0, route: this._route(id), ts: ts(m.added_at),
            facts: { year: m.year ? String(m.year) : '', date: String(m.added_at || '').slice(0, 10), length: '', rating: '', extra: '', summary: '' },
            raw: { ...m, addedAt: ts(m.added_at) / 1000 },
        };
    }

    showItem(lib, s) {
        const id = `s:${lib}:${s.id ?? s.show_id}`;
        const art = this.img(s.thumb_url || s.poster_url || s.art_url);
        return {
            pid: this.id, id, type: 'show', playable: true, title: s.card_title || s.show_title || s.title || '',
            subtitle: s.card_subtitle || (s.year ? String(s.year) : ''),
            thumb: art, wideThumb: this.img(s.art_url) || art, shape: 'poster', progress: 0, route: this._route(id), ts: ts(s.latest_episode_added_at || s.added_at),
            facts: { year: s.year ? String(s.year) : '', date: String(s.added_at || '').slice(0, 10), length: s.episode_count ? `${s.episode_count}화` : '', rating: '', extra: '', summary: '' },
            raw: { ...s, addedAt: ts(s.added_at) / 1000 },
        };
    }

    episodeItem(lib, show, e, showTitle = '') {
        const eid = e.id ?? e.metadata_item_id;
        const id = `e:${lib}:${show}:${eid}:${e.part_id ?? ''}`;
        const no = e.episode_number;
        const thumb = this.img(e.thumb_url || e.poster_url);
        const label = [e.season_number > 1 ? `시즌 ${e.season_number}` : '', no != null ? `${no}화` : ''].filter(Boolean).join(' ');
        const pos = num(e.position_ms) || 0;
        const dur = num(e.duration_ms) || (num(e.duration_sec) || 0) * 1000;
        return {
            pid: this.id, id, type: 'episode', playable: true, title: e.display_title && e.display_title !== e.title ? e.title : (e.title || label),
            epLabel: label, subtitle: showTitle || e.show_title || e.card_title || '',
            thumb, wideThumb: thumb, shape: 'wide', progress: dur && pos ? Math.min(1, pos / dur) : 0, watched: !!(e.watched || e.completed),
            route: this._route(id), ts: ts(e.episode_added_at || e.added_at),
            facts: { year: '', date: String(e.released_at || '').slice(0, 10), length: dur ? fmtDuration(dur) : '', rating: '', extra: showTitle, summary: e.summary || '' },
            raw: { ...e, index: no, duration: dur, addedAt: ts(e.added_at) / 1000 },
        };
    }

    albumItem(lib, a) {
        const id = `a:${lib}:${a.id ?? a.album_id}`;
        const art = this.img(a.thumb_url || a.poster_url || a.artwork_url || a.album_thumb_url);
        return {
            pid: this.id, id, type: 'album', playable: true, title: a.card_title || a.title || a.album_title || '',
            subtitle: a.card_subtitle || a.artist_title || a.artist || a.subtitle || (a.year ? String(a.year) : ''),
            thumb: art, wideThumb: art, shape: 'square', progress: 0, route: this._route(id), ts: ts(a.added_at),
            facts: { year: a.year ? String(a.year) : '', date: String(a.added_at || '').slice(0, 10), length: '', rating: '', extra: a.artist_title || a.artist || '', summary: '' },
            raw: { ...a, addedAt: ts(a.added_at) / 1000 },
        };
    }

    trackItem(lib, album, t, albumTitle = '') {
        const tid = t.id ?? t.track_id ?? t.metadata_item_id;
        const id = `t:${lib}:${album ?? t.album_id ?? 0}:${tid}:${t.part_id ?? ''}`;
        const dur = num(t.duration_ms) || (num(t.duration_sec) || 0) * 1000;
        const art = this.img(t.album_thumb_url || t.artwork_url || t.thumb_url || t.poster_url);
        return {
            pid: this.id, id, type: 'track', playable: true, title: t.title || t.card_title || '',
            subtitle: [t.artist_title || t.artist, albumTitle || t.album_title || t.album].filter(Boolean).join(' · '),
            epLabel: t.track_number ?? t.index ?? '', thumb: art, wideThumb: art, shape: 'square', cardClass: 'ep-square', progress: 0,
            route: this._route(id),   // (곡 하나를 열면 그 앨범)
            facts: { year: '', date: '', length: dur ? fmtDuration(dur) : '', rating: '', extra: t.artist_title || t.artist || '', summary: '' },
            raw: { ...t, index: t.track_number ?? null, duration: dur },
        };
    }

    /** 홈·이어보기·검색 항목 하나 (모양이 조금씩 달라 종류를 보고 나눈다) */
    async anyItem(x, libHint, { home = false } = {}) {
        const type = String(x.item_type || x.type || x.library_type || '').toLowerCase();
        const lib = libHint ?? await this._libOfView(x.library_view_id ?? x.library_id);
        if (type === 'episode') {
            const it = this.episodeItem(lib, x.show_id, { ...x, id: x.metadata_item_id ?? x.id }, x.show_title || '');
            if (!home || !x.show_id) return it;
            // 홈의 "최근 추가된 TV/애니": Shyni 홈처럼 작품 포스터 카드(작품 이름 · 올라온 때), 누르면 작품, 재생은 그 회차
            const poster = this.img(x.poster_url) || it.thumb;
            return { ...it, title: x.card_title || x.show_title || it.title, subtitle: ago(x.episode_added_at || x.added_at) || x.card_subtitle || '',
                thumb: poster, wideThumb: it.thumb || poster, shape: 'poster', epLabel: '', route: this._route(`s:${lib}:${x.show_id}`) };
        }
        if (type === 'track') return this.trackItem(lib, x.album_id, x);
        if (type === 'album') return this.albumItem(lib, x);
        if (type === 'show' || type === 'tv') return this.showItem(lib, x);
        if (type === 'movie') {
            const it = this.movieItem(lib, x);
            return home && (x.added_at || x.episode_added_at) ? { ...it, subtitle: [it.subtitle, ago(x.added_at)].filter(Boolean).join(' · ') } : it;
        }
        return null;
    }

    // ----- 라이브러리 목록 -----
    async _list(libId) {
        const hit = this._lists.get(libId);
        if (hit && Date.now() - hit.at < LIST_TTL) return hit.rows;
        const lib = (await this.libraries()).find((l) => String(l.id) === String(libId));
        const k = KINDS[String((lib || {}).type).toLowerCase()] || KINDS.movie;
        const d = await this._get(`libraries/${libId}/${k.list}`);
        const rows = Array.isArray(d) ? d : (d.items || d[k.list] || []);
        const items = rows.map((r) => (k.list === 'movies' ? this.movieItem(libId, r) : k.list === 'shows' ? this.showItem(libId, r) : this.albumItem(libId, r)));
        this._lists.set(libId, { at: Date.now(), rows: items });
        return items;
    }

    /**
     * TV 라이브러리의 "최근 추가순" = 새 회차가 올라온 순 (작품을 처음 등록한 날이 아니라 - 런닝맨처럼 오래된 작품에 오늘 회차가 오면 맨 앞).
     * 작품 id -> 순위 값(클수록 최근). Shyni의 sort=latest_episode를 먼저 쓰고, 그 정렬을 모르는 Shyni면 회차 목록으로 계산
     */
    async _latestOrder(libId, items) {
        const key = `latest:${libId}`;
        const hit = this._lists.get(key);
        if (hit && Date.now() - hit.at < LIST_TTL) return hit.rows;
        const order = new Map();
        const stamp = (r) => ts(r.latest_episode_added_at || r.last_episode_added_at || r.latest_added_at || r.episode_added_at || r.updated_at);
        try {
            const d = await this._get(`libraries/${libId}/shows`, { sort: 'latest_episode', sort_dir: 'desc' });
            const rows = Array.isArray(d) ? d : (d.items || d.shows || []);
            const ids = rows.map((r) => String(r.id ?? r.show_id));
            if (rows.some((r) => stamp(r))) {
                rows.forEach((r) => order.set(String(r.id ?? r.show_id), stamp(r) || ts(r.added_at)));
            } else {
                // 시각이 안 오면 순서로 - 다만 그냥 이름순이면(정렬을 모르는 Shyni) 못 믿는다
                const byTitle = [...rows].sort((a, b) => String(a.sort_title || a.title).localeCompare(String(b.sort_title || b.title), 'ko')).map((r) => String(r.id ?? r.show_id));
                const titleLike = ids.join() === byTitle.join() || ids.join() === [...byTitle].reverse().join() || ids.join() === items.map((x) => x.id.split(':')[2]).join();
                if (!titleLike) ids.forEach((id, i) => order.set(id, ids.length - i));
            }
        } catch (e) { console.warn('[Shyni] 최근 회차순:', e.message); }
        if (!order.size) {
            try {   // 회차 목록(최근 회차순)으로 작품마다 가장 최근 회차 시각
                const d = await this._get(`libraries/${libId}/episodes`, { sort: 'latest_episode' });
                const rows = Array.isArray(d) ? d : (d.items || d.episodes || []);
                rows.forEach((r, i) => {
                    const sid = String(r.show_id ?? r.grandparent_id ?? r.parent_show_id ?? '');
                    if (!sid) return;
                    const v = stamp(r) || ts(r.added_at) || (rows.length - i);
                    if (!order.has(sid) || order.get(sid) < v) order.set(sid, v);
                });
            } catch (e) { console.warn('[Shyni] 회차 목록:', e.message); }
        }
        this._lists.set(key, { at: Date.now(), rows: order });
        return order;
    }

    /** 홈 "최근 추가"에 쓸 그 라이브러리의 최근 추가 (TV는 새 회차가 올라온 순) */
    async recentOfLibrary(libId) {
        const { items } = await this.getLibraryItems(libId, { start: 0, size: 18, sort: 'added' });
        return items.map((it) => ({ ...it, added: it.added || it.ts || 0 }));
    }

    librarySearchHint() { return '이 라이브러리에서 찾기 (제목)'; }

    async getLibraryItems(libId, { start = 0, size = 60, sort = 'added', search = '' } = {}) {
        let items = await this._list(libId);
        const q = String(search || '').trim().toLowerCase();
        if (q) items = items.filter((it) => `${it.title} ${it.raw.original_title || ''} ${it.subtitle}`.toLowerCase().includes(q));
        const shows = items.length && items[0].type === 'show';
        const latest = shows && sort === 'added' ? await this._latestOrder(libId, await this._list(libId)) : null;
        const newest = (it) => (latest && latest.size ? (latest.get(it.id.split(':')[2]) ?? 0) : it.ts);
        const by = {
            added: (a, b) => newest(b) - newest(a) || b.ts - a.ts,
            title: (a, b) => String(a.raw.sort_title || a.title).localeCompare(String(b.raw.sort_title || b.title), 'ko'),
            year: (a, b) => (Number(b.raw.year) || 0) - (Number(a.raw.year) || 0) || b.ts - a.ts,
        }[sort] || ((a, b) => b.ts - a.ts);
        items = [...items].sort(by);
        const page = items.slice(start, start + size);
        return { items: page, total: items.length, shown: start + page.length };
    }

    // ----- 홈 -----
    async getHomeHubs() {
        const [secs, cont] = await Promise.all([
            this._get('home/sections').catch((e) => { console.warn('[Shyni] 홈:', e.message); return { sections: [] }; }),
            this._get('continue-watching', { limit: 20 }).catch(() => ({ items: [] })),
        ]);
        const hubs = [];
        const cItems = (await Promise.all(((cont && cont.items) || []).map((x) => this.anyItem(x)))).filter(Boolean);
        if (cItems.length) hubs.push({ title: '이어보기', source: this.name, items: cItems, continue: true, key: 'continue' });
        for (const sec of (secs && secs.sections) || []) {
            const items = (await Promise.all((sec.items || []).map((x) => this.anyItem(x, undefined, { home: true })))).filter(Boolean);
            // 줄 key는 섹션마다 달라야 한다 (같은 preset_key "recent_episodes"를 "최근 추가된 TV"·"최근 추가된 애니"가 같이 써서
            // 예전에는 [홈에 보일 소스]에서 한 줄로 겹쳐 보였다).
            // Shyni 홈처럼 섹션마다 한 줄 (Shyni가 정한 순서). "최근 추가" 섹션은 합친 "새로 올라온 것"에도 (keepRow: 자기 줄은 그대로)
            const recent = /^recent_/.test(sec.preset_key || '');
            if (items.length) hubs.push({ title: sec.title, source: this.name, items, key: sec.id != null ? `section-${sec.id}` : (sec.layout_key || sec.title),
                recent, keepRow: recent, music: sec.content_type === 'track' });
        }
        return hubs;
    }

    async search(query) {
        const rows = await this._get('search', { q: query, limit: 60 });
        const list = Array.isArray(rows) ? rows : (rows.items || rows.results || []);
        const groups = new Map();
        for (const r of list) {
            const t = Number(r.metadata_type);
            const kind = String(r.library_type || '').toLowerCase();
            const lib = r.library_id ?? r.library_view_id;
            let it = null;
            if (t === 1 || (kind === 'movie' && !t)) it = this.movieItem(lib, r);
            else if (t === 2 || (kind === 'tv' && !t)) it = this.showItem(lib, r);
            else if (t === 9) it = this.albumItem(lib, r);
            else if (t === 10) it = this.trackItem(lib, r.album_id ?? r.parent_id, r);
            if (!it) continue;
            const g = r.library_name || this.name;
            if (!groups.has(g)) groups.set(g, []);
            groups.get(g).push(it);
        }
        return [...groups].map(([g, items]) => ({ title: `${g} · ${this.name}`, items }));
    }

    // ----- 상세 -----
    _cast(d) {
        const sec = (d.metadata_sections || []).find((s) => s.key === 'credits');
        const group = (id) => ((sec && sec.groups) || []).find((g) => g.id === id);
        const cast = ((group('cast') || sec || {}).items || []).filter((x) => typeof x === 'object');
        const crew = ((group('crew') || {}).items || []).filter((x) => typeof x === 'object');
        return {
            cast: cast.slice(0, 20).map((p) => ({ name: p.title, role: p.subtitle || '', thumb: this.img(p.image_url) })),
            directors: crew.filter((p) => /director|감독|연출/i.test(p.subtitle || '')).map((p) => p.title),
        };
    }

    async _position(itemId, view) {
        try {
            const p = await this._get('playback/progress', { item_ids: itemId, library_view_id: view });
            const row = ((p && p.items) || []).find((x) => String(x.metadata_item_id ?? x.item_id) === String(itemId)) || ((p && p.items) || [])[0];
            return row ? { pos: num(row.position_ms) || 0, done: !!(row.completed || row.watched) } : { pos: 0, done: false };
        } catch (e) { return { pos: 0, done: false }; }
    }

    async _episodes(lib, show) {
        const key = `${lib}:${show}`;
        const [d, eps] = await Promise.all([this._get(`libraries/${lib}/shows/${show}`), this._get(`libraries/${lib}/shows/${show}/episodes`)]);
        const title = d.title || '';
        const rows = (Array.isArray(eps) ? eps : (eps.items || eps.episodes || []))
            .slice().sort((a, b) => (a.season_number - b.season_number) || (a.episode_number - b.episode_number));
        const items = rows.map((e) => this.episodeItem(lib, show, e, title));
        this._eps.set(key, items);
        return { d, items, title };
    }

    async getDetail(id) {
        const [kind, lib, a, b] = String(id).split(':');
        if (kind === 'm') {
            const d = await this._get(`libraries/${lib}/movies/${a}`);
            const { pos, done } = await this._position(a, d.library_view_id);
            const dur = (num(d.duration_sec) || 0) * 1000;
            const part = (d.parts || [])[0] || {};
            return {
                pid: this.id, id, type: 'movie', title: d.title || '', subtitle: d.original_title && d.original_title !== d.title ? d.original_title : '',
                poster: this.img(d.thumb_url), posterShape: 'poster', art: this.img(d.art_url) || this.img(d.thumb_url),
                metaLine: [d.display_year || d.year, d.content_rating_label, dur ? fmtDuration(dur) : '', part.resolution, d.studio].filter(Boolean).map(String),
                rating: null, summary: d.summary || '', tagline: d.tagline || '', genres: d.genres || [], ...this._cast(d),
                playable: true, viewOffset: done ? 0 : pos, duration: dur, watched: done,
                parent: null, children: [], onDeck: null,
            };
        }
        if (kind === 's' || kind === 'e') {
            const { d, items, title } = await this._episodes(lib, a);
            if (kind === 'e') {
                const it = items.find((x) => x.id.split(':')[3] === String(b)) || null;
                if (!it) throw new Error('회차를 찾을 수 없습니다.');
                const { pos, done } = await this._position(b, d.library_view_id);
                return {
                    ...it, subtitle: '', poster: it.thumb, posterShape: 'wide', art: this.img(d.art_url) || it.thumb,
                    metaLine: [it.epLabel, it.facts.date, it.facts.length].filter(Boolean),
                    rating: null, summary: it.raw.summary || '', tagline: '', genres: [], cast: [], directors: [],
                    playable: true, viewOffset: done ? 0 : pos, duration: it.raw.duration || 0,
                    parent: { label: title, route: this._route(`s:${lib}:${a}`) }, children: [], onDeck: null,
                };
            }
            const target = d.playback_target || {};
            const deck = (target.episode_id && items.find((x) => x.id.split(':')[3] === String(target.episode_id))) || items[0] || null;
            return {
                pid: this.id, id, type: 'show', title, subtitle: d.original_title && d.original_title !== title ? d.original_title : '',
                poster: this.img(d.thumb_url), posterShape: 'poster', art: this.img(d.art_url) || this.img(d.thumb_url),
                metaLine: [d.display_year || d.year, d.content_rating_label, d.season_count > 1 ? `시즌 ${d.season_count}개` : '',
                    `${d.episode_count || items.length}화`, d.studio].filter(Boolean).map(String),
                rating: null, summary: d.summary || '', tagline: d.tagline || '', genres: d.genres || [], ...this._cast(d),
                playable: false, viewOffset: 0, duration: 0, parent: null,
                onDeck: deck ? { ...deck, subtitle: ` ${target.has_watch_history ? '이어 보기' : '보기'}: ${deck.epLabel || deck.title}` } : null,
                childrenTitle: '회차', childrenStyle: 'episode', children: items,
            };
        }
        if (kind === 'a') {
            const [d, tr] = await Promise.all([this._get(`libraries/${lib}/albums/${a}`), this._get(`libraries/${lib}/albums/${a}/tracks`)]);
            const title = d.title || d.album_title || '';
            const rows = Array.isArray(tr) ? tr : (tr.items || tr.tracks || []);
            const children = rows.map((t) => this.trackItem(lib, a, t, title));
            const art = this.img(d.thumb_url || d.artwork_url || d.album_thumb_url) || (children[0] && children[0].thumb) || '';
            return {
                pid: this.id, id, type: 'album', title, subtitle: d.artist_title || d.artist || '',
                poster: art, posterShape: 'square', art,
                metaLine: [d.year, `${children.length}곡`].filter(Boolean).map(String),
                rating: null, summary: d.summary || '', tagline: '', genres: d.genres || [], cast: [], directors: [],
                playable: false, listen: true, viewOffset: 0, duration: 0, parent: null, onDeck: children[0] || null,
                childrenTitle: '곡', childrenStyle: 'track', children,
            };
        }
        if (kind === 't') {   // 곡 하나 (홈 "빠른 선곡" 등) - 앨범으로
            if (a && a !== '0') return this.getDetail(`a:${lib}:${a}`);
            throw new Error('앨범 정보가 없는 곡입니다.');
        }
        throw new Error('알 수 없는 항목입니다.');
    }

    async confirmPlay(id, opts = {}) {
        const [kind, lib, a] = String(id).split(':');
        if (kind === 's') {
            const d = await this.getDetail(id);
            id = d.onDeck ? d.onDeck.id : null;
        } else if (kind === 'a') {
            const d = await this.getDetail(`a:${lib}:${a}`);
            return d.children[0] ? d.children[0].id : null;
        }
        if (!id) return null;
        return this._pickPlace(id, opts);
    }

    /** 영화·회차: Plex·텔레그램에도 같은 것이 있으면 어디서 틀지 묻는다 (copies.js). 고른 곳은 getPlayback이 한 번 쓴다 */
    async _pickPlace(id, opts) {
        this._via = this._via || new Map();
        this._via.delete(String(id));
        if (opts.shyniOnly) return id;
        let info = null;
        try { info = await this._copyInfo(id); } catch (e) { return id; }
        const places = info ? await findCopies(info, ['plex', 'telegram'], this.id) : [];
        if (!places.length) return id;
        let place = null, here = false;
        if (opts.auto) {   // 자동으로 이어지는 재생(다음 화): 이번에 고른 쪽으로, 그쪽에 없으면 Shyni
            place = places.find((x) => x.kind === this._lastVia) || null;
            here = !place;
        } else {
            const name = info.type === 'episode' ? `${info.show} S${info.season} · E${info.ep}` : `${info.title}${info.year ? ` (${info.year})` : ''}`;
            const ans = await askPlace(name, places, { kind: 'shyni', name: 'Shyni', note: this.name });
            if (!ans) return null;
            if (ans.kind === 'self') here = true; else place = ans;
        }
        this._lastVia = here ? 'shyni' : place.kind;
        if (place) this._via.set(String(id), place);
        return id;
    }

    /** 같은 영상을 다른 소스에서 찾을 정보 (영화: 제목·원제·연도 / 회차: 작품 이름·시즌·회차) */
    async _copyInfo(id) {
        const [kind, lib, a, b] = String(id).split(':');
        if (kind === 'm') {
            const d = await this._get(`libraries/${lib}/movies/${a}`);
            return { type: 'movie', title: d.title, original: d.original_title, year: d.year, duration: num(d.duration_sec) || 0 };
        }
        if (kind === 'e') {
            const { d, items, title } = await this._episodes(lib, a);
            const it = items.find((x) => x.id.split(':')[3] === String(b));
            if (!it) return null;
            return { type: 'episode', show: title, showOriginal: d.original_title, season: it.raw.season_number || 1,
                ep: it.raw.episode_number, duration: (it.raw.duration || 0) / 1000 };
        }
        return null;
    }

    // ----- 재생 -----
    async getPlayback(id, { fromStart = false, startAt = null } = {}) {
        if (/^[sa]:/.test(String(id))) id = await this.confirmPlay(id, { shyniOnly: true });
        if (!id) throw new Error('재생할 것이 없습니다.');
        // 고르기 창에서 Plex·텔레그램을 골랐으면 그쪽으로 (못 쓰면 Shyni로)
        const place = this._via && this._via.get(String(id));
        if (place) {
            this._via.delete(String(id));
            const other = await playElsewhere(place, { fromStart, startAt });
            if (other) return other;
        }
        const [kind, lib, a, b, part] = String(id).split(':');
        const item = kind === 'm' ? a : b;
        if (!['m', 'e', 't'].includes(kind) || !item) throw new Error('재생할 수 없는 항목입니다.');
        const audio = kind === 't';
        let title = '', sub = '', poster = '', duration = 0, getNext = null, getPrev = null, resume = 0;
        if (kind === 'm') {
            const d = await this.getDetail(id);
            ({ title } = d); poster = d.art || d.poster; duration = d.duration / 1000; resume = d.viewOffset / 1000;
        } else if (kind === 'e') {
            const key = `${lib}:${a}`;
            if (!this._eps.has(key)) await this._episodes(lib, a);
            const items = this._eps.get(key) || [];
            const at = items.findIndex((x) => x.id.split(':')[3] === String(b));
            const it = items[at] || {};
            title = it.title || ''; sub = it.subtitle || ''; poster = it.thumb || ''; duration = (it.raw && it.raw.duration || 0) / 1000;
            if (!fromStart && startAt == null) resume = (await this._position(b)).pos / 1000;
            const next = at >= 0 ? items[at + 1] : null;
            if (next) getNext = async () => ({ pid: this.id, id: next.id, title: next.title });
            const prev = at > 0 ? items[at - 1] : null;
            if (prev) getPrev = async () => ({ pid: this.id, id: prev.id, title: prev.title });
        } else {
            const [, , album] = String(id).split(':');
            if (album && album !== '0') {
                try {
                    const d = await this.getDetail(`a:${lib}:${album}`);
                    const at = d.children.findIndex((x) => x.id === String(id));
                    const it = d.children[at] || {};
                    title = it.title || ''; sub = it.subtitle || d.title; poster = d.poster; duration = (it.raw && it.raw.duration || 0) / 1000;
                    const next = at >= 0 ? d.children[at + 1] : null;
                    if (next) getNext = async () => ({ pid: this.id, id: next.id, title: next.title });
                    const prev = at > 0 ? d.children[at - 1] : null;
                    if (prev) getPrev = async () => ({ pid: this.id, id: prev.id, title: prev.title });
                } catch (e) { /* 곡만 */ }
            }
        }
        const resumable = resume > 10 && (!duration || duration - resume > Math.min(30, duration * 0.05));
        const begin = startAt != null ? startAt : (!fromStart && resumable ? resume : 0);
        const ask = (mode, at) => api(`${this.base}/play`, { method: 'POST', json: { lib: Number(lib), item: Number(item), mode, start_ms: Math.floor(at * 1000), part: part || null } });
        let ctx = null;
        const report = (sec, state) => {
            if (!ctx) return;
            fetch(`${this.base}/progress`, {
                method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ part_id: ctx.part_id, position_ms: Math.floor(sec * 1000), duration_ms: duration ? Math.floor(duration * 1000) : null,
                    metadata_item_id: ctx.metadata_item_id, library_view_id: ctx.library_view_id, view_item_id: ctx.view_item_id, state }),
            }).catch(() => {});
        };
        const common = {
            live: false, audioOnly: audio, allowRate: true, title, subtitle: sub, poster, durationHint: duration || undefined,
            onProgress: (state, sec) => report(sec, state === 'stopped' ? (duration && sec >= duration - Math.min(30, duration * 0.05) ? 'completed' : 'stopped') : 'playing'),
            onStop: (sec) => report(sec, 'stopped'),
            getNext, getPrev, provider: this,
        };
        const withSubs = (pb, r, offsetSec) => {
            const subs = (r.subtitles || []);
            if (!subs.length || audio) return pb;
            const track = (s) => (s ? { src: `${s.url}${offsetSec ? `&start_ms=${Math.floor(offsetSec * 1000)}` : ''}`, label: s.label, lang: s.lang || 'ko' } : null);
            const def = subs.find((s) => /^ko|kor/i.test(s.lang)) || null;
            return {
                ...pb, subtitles: subs.map((s) => ({ id: s.id, label: s.label, text: true })), activeSubtitle: def ? def.id : '0', textTrack: track(def),
                selectSubtitle: async (sid) => ({ track: track(subs.find((s) => s.id === sid)) }),
            };
        };
        const viaHls = async (at) => {
            const r = await ask('hls', at);
            ctx = r;
            return withSubs({ ...common, url: r.url, kind: 'hls', startTime: 0, timeOffset: Math.floor(at), engineNote: 'Shyni 변환 · HLS',
                reloadAt: async (sec) => viaHls(sec) }, r, Math.floor(at));
        };
        if (this.playMode === 'hls' && !audio) return viaHls(begin);
        const r = await ask('direct', begin);
        ctx = r;
        return withSubs({ ...common, url: r.url, kind: 'direct', startTime: begin, engineNote: audio ? '' : 'Shyni 원본',
            fallback: audio ? null : async (at) => viaHls(at || begin) }, r, 0);
    }
}
