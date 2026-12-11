// Plex 소스. 모든 요청은 서버의 /api/plex/{id}/... 중계를 거친다 (토큰은 서버가 붙임).
//
// 화면이 쓰는 공통 모양(다른 소스도 같은 모양을 돌려준다):
//   item   = { pid, id, type, title, subtitle, thumb, wide, progress, watched, unwatched, route }
//   detail = { ...item, art, poster, metaLine[], summary, tagline, genres[], directors[], cast[],
//              playable, viewOffset, duration, children[], childrenTitle, childrenStyle, parent }
//   playback = { url, kind, live, startTime, title, subtitle, poster, audioOnly,
//                onProgress(state, sec), onStop(sec), getNext() }
import { api, h, toast, fmtDuration, uuid, storeGet, storeSet, deviceTag, IS_SAFARI, IS_IOS, dataSaver, startMp4, waitMp4 } from '../util.js';
import { registry } from './index.js';
import { findCopies, askPlace, playElsewhere } from '../copies.js';

const PRODUCT = 'YMPlayer';
// Plex 영상에 텔레그램 사본이 있을 때: 'ask' 매번 묻기 / 'telegram' / 'plex' (이 브라우저에 기억 - 사이드바 아래 [테마] 창)
export const PLEX_TG_CHOICE_KEY = 'yp_plex_tg_choice';
const LIB_ICONS = { movie: 'film', show: 'tv', artist: 'music' };
// 클라우드 직접 재생(설정 > 캐시)이 켜져 있나 - 한 번 물어 기억 (서버 설정을 바꾸면 새로고침해야 반영)
let cloudOn = null;
const cloudInfo = () => (cloudOn = cloudOn || api('/api/cloud-play').catch(() => ({ enabled: false, why: '서버에 물어보지 못함' })));
// 크롬 계열(크롬·엣지·삼성 인터넷 등, 아이폰·아이패드 제외 - 거기선 모두 Safari 엔진)은 H.264 영상의 MKV도 그대로 연다
const IS_CHROMIUM = typeof navigator !== 'undefined' && !IS_SAFARI && !IS_IOS && /Chrome\/|Chromium\//.test(navigator.userAgent);
// 돌비 소리(AC3·EAC3): 브라우저마다 다르다 (크롬은 운영체제 디코더를 빌릴 때만, 엣지(윈도우)·Safari는 대체로 됨) -> 브라우저에 직접 묻는다
const DOLBY = { ac3: 'ac-3', eac3: 'ec-3' };
const dolbyCache = {};
function canDolby(a) {
    if (!DOLBY[a]) return false;
    if (!(a in dolbyCache)) {
        let ok = false;
        try { ok = !!document.createElement('video').canPlayType(`video/mp4; codecs="${DOLBY[a]}"`); } catch (e) { /* 무시 */ }
        dolbyCache[a] = ok;
    }
    return dolbyCache[a];
}
/** 클라우드 직접 재생으로 브라우저가 그대로 열 수 있나: MP4(H.264) + 크롬 계열이면 MKV(H.264, 소리 AAC·MP3·Opus·FLAC)도.
 *  소리가 AC3·EAC3면 브라우저가 낼 수 있다고 할 때만 (재생기가 실제로 소리가 나는지 확인하고 아니면 Plex로 - checkAudio) */
function cloudPlayable(media) {
    if (!media) return false;
    const c = (media.container || '').toLowerCase();
    const v = (media.videoCodec || '').toLowerCase(), a = (media.audioCodec || '').toLowerCase();
    if (['mp4', 'm4v', 'mov'].includes(c)) return canDirectPlay(media, false) || (v === 'h264' && canDolby(a));
    return IS_CHROMIUM && c === 'mkv' && v === 'h264' && (!a || ['aac', 'mp3', 'opus', 'flac'].includes(a) || canDolby(a));
}
/** 그대로는 못 열지만(소리가 EAC3 등, Safari의 MKV) 영상이 H.264면: 서버가 소리만 AAC로 바꾼 MP4를 만들어 드라이브에 올려 두고 그것으로 */
function cloudAacCandidate(media) {
    if (!media || cloudPlayable(media)) return false;
    const c = (media.container || '').toLowerCase(), v = (media.videoCodec || '').toLowerCase();
    return v === 'h264' && ['mkv', 'mp4', 'm4v', 'mov'].includes(c);
}
/** cloudPlayable이 아닐 때 그 이유 (재생할 곳 고르기 창에 보여 줌) */
function cloudFormatWhy(media) {
    const c = (media.container || '').toLowerCase(), v = (media.videoCodec || '').toLowerCase(), a = (media.audioCodec || '').toLowerCase();
    const what = [c, v, a].filter(Boolean).map((x) => x.toUpperCase()).join(' · ');
    if (['mp4', 'm4v', 'mov'].includes(c)) {
        return `${what} - MP4지만 이 브라우저가 그대로 못 여는 코덱 (영상 H.264 + 소리 ${IS_SAFARI ? 'AAC만 - Safari' : 'AAC·MP3'}, 브라우저가 지원하면 AC3·EAC3도 됨)`;
    }
    if (c === 'mkv') {
        if (v !== 'h264') return `${what} - MKV는 영상이 H.264일 때만 됨 (HEVC 등은 브라우저가 못 엶)`;
        if (!IS_CHROMIUM) return `${what} - MKV는 크롬·엣지 등 크롬 계열 브라우저에서만 됨 (아이폰·아이패드·Safari·파이어폭스는 MP4만)`;
        return `${what} - MKV의 소리가 ${a.toUpperCase()}라 이 브라우저가 못 냄 (AAC·MP3·Opus·FLAC, 브라우저가 지원하면 AC3·EAC3도 됨)`;
    }
    return `${what || '형식 모름'} - MP4(H.264) 또는 H.264 영상의 MKV만 됨`;
}
const PLAYABLE = new Set(['movie', 'episode', 'track', 'clip']);
const CONTINUE_HUBS = new Set(['home.continue', 'home.ondeck']);
// 랜덤 재생 때 라이브러리 종류별로 뽑는 항목 종류 (Plex type 번호: 1 영화, 4 에피소드, 10 곡)
const RANDOM_TYPES = { movie: 1, show: 4, artist: 10 };

// 서버(/api/plex-sub)가 WebVTT로 바꿔 줄 수 있는 외부 자막 형식 (ym_player/subtitles.py TEXT_CODECS와 같게)
const TEXT_SUB_CODECS = new Set(['srt', 'subrip', 'smi', 'sami', 'ass', 'ssa', 'vtt', 'webvtt']);

/**
 * Plex 파일(Part)의 자막 목록. streamType 3이 자막이다.
 * text=true  : 외부 텍스트 자막 파일 -> 브라우저 자막(<track>)으로 띄움, 원본 재생에서도 나옴
 * text=false : 파일 안에 든 자막이나 이미지 자막(PGS/VobSub) -> Plex 변환으로 영상에 입혀야 함
 */
export function subtitleStreams(part) {
    return ((part && part.Stream) || []).filter((st) => st.streamType === 3).map((st) => {
        const codec = String(st.codec || st.format || '').toLowerCase();
        return {
            id: String(st.id),
            label: st.extendedDisplayTitle || st.displayTitle || st.title || st.language || '자막',
            lang: st.languageCode || '',
            codec,
            key: st.key || '',
            text: !!st.key && TEXT_SUB_CODECS.has(codec),
            selected: !!st.selected,
            forced: !!st.forced,
        };
    });
}

/** 음성 트랙 (streamType 2). def=파일의 기본 트랙 - 원본 재생(브라우저)은 이것만 틀 수 있다 */
export function audioStreams(part) {
    const list = ((part && part.Stream) || []).filter((st) => st.streamType === 2);
    const hasDefault = list.some((st) => st.default);
    return list.map((st, i) => ({
        id: String(st.id),
        label: st.extendedDisplayTitle || st.displayTitle || st.title || st.language || `음성 ${i + 1}`,
        selected: !!st.selected,
        def: hasDefault ? !!st.default : i === 0,
    }));
}

// 화질: 원본(되면 변환 없이) 또는 Plex 변환 비트레이트 상한. 마지막 고른 것을 기억한다
export const QUALITIES = [
    { id: 'original', label: '원본', note: '되면 변환 없이' },
    { id: '20000', label: '1080p 20Mbps', res: '1920x1080' },
    { id: '8000', label: '1080p 8Mbps', res: '1920x1080' },
    { id: '4000', label: '720p 4Mbps', res: '1280x720' },
    { id: '2000', label: '720p 2Mbps', res: '1280x720' },
    { id: '1000', label: '480p 1Mbps', res: '854x480' },
];
const QUALITY_KEY = 'yp_plex_quality';
// 끊김이 잦아 재생기가 자동으로 낮춘 화질 - 이 탭에서만 기억 (다음 화도 그 화질로. 화질을 직접 고르면 잊음, 저장한 화질은 그대로)
let autoQuality = null;

// 브라우저 <video>로 그대로 틀 수 있는 조합이면 트랜스코딩 없이 원본 파일을 바로 준다
function canDirectPlay(media, audioOnly) {
    if (!media) return false;
    const c = (media.container || '').toLowerCase();
    const a = (media.audioCodec || '').toLowerCase();
    if (audioOnly) return ['mp3', 'aac', 'flac', 'ogg', 'opus', 'm4a', 'wav'].includes(c) || ['mp3', 'aac', 'flac'].includes(a);
    const v = (media.videoCodec || '').toLowerCase();
    // Safari는 MP4 안의 MP3 소리를 처음 몇 초 못 내고 WebM은 믿기 어렵다 -> H.264 + AAC만 원본으로 (util.js IS_SAFARI)
    if (IS_SAFARI) return ['mp4', 'mov', 'm4v'].includes(c) && v === 'h264' && (!a || a === 'aac');
    if (['mp4', 'mov', 'm4v'].includes(c)) return v === 'h264' && (!a || ['aac', 'mp3'].includes(a));
    if (c === 'webm') return ['vp8', 'vp9', 'av1'].includes(v) && (!a || ['opus', 'vorbis'].includes(a));
    return false;
}

// 재생 전 찾아보기(텔레그램·Shyni 사본, 드라이브 확인)가 늦으면 기다리지 않고 없던 것으로 - 재생 시작이 그만큼 늦어지지 않게
function within(p, ms, fallback) {
    let t;
    return Promise.race([p, new Promise((r) => { t = setTimeout(() => r(fallback), ms); })]).finally(() => clearTimeout(t));
}

export class PlexProvider {
    constructor(src, clientId) {
        this.id = src.id;
        this.name = src.name;
        this.kind = 'plex';
        this.hero = src.hero !== false;   // 영화·TV 라이브러리 위쪽 배경 배너 (소스 설정)
        // 설정에서 체크를 끈(가져오지 않을) 라이브러리 섹션 key
        this.hidden = new Set((src.hidden_libraries || []).map(String));
        // 기기마다 다른 Plex 클라이언트 ID - 모두 같은 ID면 Plex는 한 기기로 보고, 다른 곳에서 트랜스코드를
        // 새로 시작할 때 보던 곳의 트랜스코드를 끊는다. 서버의 ID 뒤에 이 기기 꼬리표를 붙인다.
        this.clientId = `${clientId}-${deviceTag()}`;
        this.base = `/api/plex/${encodeURIComponent(src.id)}`;
        this._meta = new Map();    // confirmPlay가 받은 항목 정보 -> 바로 뒤 getPlayback이 한 번 쓰고 지움 (Plex에 두 번 묻지 않게)
        this._shows = new Map();   // 작품(시리즈) 정보 - 텔레그램·Shyni 사본 찾기가 같이 쓴다 (잠깐만)
        this._route = new Map();   // Plex 항목 id -> 재생 전에 고른 곳 {via: 'telegram'|'plex', hit} (getPlayback이 한 번 쓰고 지움)
    }

    // 이번에 고른 곳 - 자동으로 이어지는 재생(다음 화, 새로고침 뒤 이어 틀기)도 그쪽으로 (탭을 닫으면 잊음)
    get _lastVia() { try { return sessionStorage.getItem('yp_plex_tg_last') || ''; } catch (e) { return ''; } }
    set _lastVia(v) { try { sessionStorage.setItem('yp_plex_tg_last', v); } catch (e) { /* 사생활 보호 모드 등 */ } }

    url(path, params) {
        const qs = params ? new URLSearchParams(params).toString() : '';
        return this.base + path + (qs ? (path.includes('?') ? '&' : '?') + qs : '');
    }

    async req(path, params) {
        const res = await fetch(this.url(path, params), { headers: { Accept: 'application/json' } });
        if (!res.ok) {
            let msg = `Plex HTTP ${res.status}`;
            try { const j = await res.json(); if (j.error) msg = j.error; } catch (e) { /* XML/빈 본문 */ }
            throw new Error(msg);
        }
        const j = await res.json();
        return j.MediaContainer || {};
    }

    // 응답 본문이 필요 없는 알림용 요청 (timeline/scrobble/stop)
    ping(path, params) {
        return fetch(this.url(path, params), { headers: { Accept: 'application/json' }, keepalive: true }).catch(() => {});
    }

    img(path, w, hgt) {
        if (!path) return '';
        return this.url('/photo/:/transcode', { width: w, height: hgt, minSize: 1, upscale: 1, url: path });
    }

    toItem(m) {
        const t = m.type;
        let title = m.title, subtitle = m.year ? String(m.year) : '', thumb = m.thumb;
        if (t === 'episode') {
            title = m.grandparentTitle || m.title;
            subtitle = `S${m.parentIndex ?? '?'} · E${m.index ?? '?'}  ${m.title}`;
            thumb = m.grandparentThumb || m.parentThumb || m.thumb;
        } else if (t === 'season') {
            subtitle = m.parentTitle || '';
            thumb = m.thumb || m.parentThumb;
        } else if (t === 'album') {
            subtitle = m.parentTitle || subtitle;
        } else if (t === 'track') {
            subtitle = m.grandparentTitle || '';
            thumb = m.parentThumb || m.grandparentThumb;
        }
        const square = ['artist', 'album', 'track'].includes(t);
        return {
            pid: this.id,
            id: String(m.ratingKey),
            type: t,
            title,
            subtitle,
            thumb: this.img(thumb, square ? 300 : 240, square ? 300 : 360),
            wideThumb: this.img(t === 'episode' ? (m.thumb || m.art) : (m.art || m.grandparentArt || m.thumb), 400, 225),
            // 큰 배너(홈·라이브러리 위쪽)의 배경 - 배경 그림(art)이 있을 때만 크게
            heroArt: t !== 'episode' && (m.art || m.grandparentArt) ? this.img(m.art || m.grandparentArt, 1600, 900) : '',
            shape: square ? 'square' : 'poster',
            progress: m.viewOffset && m.duration ? m.viewOffset / m.duration : 0,
            watched: PLAYABLE.has(t) && m.viewCount > 0,
            unwatched: m.leafCount ? Math.max(0, m.leafCount - (m.viewedLeafCount || 0)) : 0,
            route: `#/item/${this.id}/${m.ratingKey}`,
            // 홈의 통합 이어보기 줄 정렬용 (마지막으로 본 시각, 초)
            ts: m.lastViewedAt || 0,
            raw: m,
        };
    }

    /** all=true면 설정 화면용으로 숨긴 라이브러리까지 전부 */
    async getLibraries({ all = false } = {}) {
        const mc = await this.req('/library/sections');
        return (mc.Directory || [])
            .filter((d) => LIB_ICONS[d.type] && (all || !this.hidden.has(String(d.key))))
            .map((d) => ({ id: String(d.key), title: d.title, type: d.type, icon: LIB_ICONS[d.type] }));
    }

    // 숨긴 라이브러리의 항목은 홈 허브/검색 결과에서도 뺀다 (허브 하나가 여러 라이브러리를 섞어 담기도 해서 항목 단위로)
    visible(m) {
        return m.librarySectionID === undefined || !this.hidden.has(String(m.librarySectionID));
    }

    hubsToRows(hubs, suffix = '') {
        return (hubs || [])
            .map((hub) => ({ hub, items: (hub.Metadata || []).filter((m) => this.visible(m)) }))
            .filter(({ items }) => items.length)
            .map(({ hub, items }) => ({
                title: `${hub.title}${suffix}`, source: suffix ? undefined : this.name, items: items.map((m) => this.toItem(m)),
                // 이어보기/다음 볼 에피소드는 홈 맨 위의 통합 "이어보기" 줄로 모은다
                continue: !suffix && CONTINUE_HUBS.has(hub.hubIdentifier),
                // 최근 추가된 영화·TV는 홈의 "새로 올라온 것" 한 줄로 (텔레그램 새 영상과 합쳐 날짜순)
                // ("최근 재생"(…recent.played 등)은 새로 들어온 것이 아니므로 뺀다)
                recent: !suffix && !CONTINUE_HUBS.has(hub.hubIdentifier) && /\.recent/i.test(hub.hubIdentifier || '')
                    && !/played/i.test(hub.hubIdentifier || ''),
            }));
    }

    async getHomeHubs() {
        const mc = await this.req('/hubs', { count: 18 });
        const rows = this.hubsToRows(mc.Hub);
        // 홈 허브(/hubs)에는 음악의 "최근 추가"가 없어서(최근 재생 목록 정도만) 음악 라이브러리는 따로 받아 붙인다
        let music = [];
        try { music = await this.musicRecentRows(rows); } catch (e) { console.warn(`[홈] ${this.name} 음악 최근 추가:`, e.message); }
        return [...rows, ...music];
    }

    /**
     * 음악 라이브러리의 최근 추가 앨범 (추가된 날짜순). 홈 허브에 이미 음악 최근 추가가 있으면 그대로 두고 안 받는다.
     * 홈에서는 "Plex 최근 추가" 줄로 들어간다 (영상 위주인 "새로 올라온 것" 합친 줄에는 안 섞음 - music).
     * (tjeodjq/ym_player 포크에서 가져옴)
     */
    async musicRecentRows(rows) {
        const MUSIC = new Set(['artist', 'album', 'track']);
        if (rows.some((r) => r.recent && r.items.some((it) => MUSIC.has(it.type)))) return [];
        const libs = (await this.getLibraries()).filter((l) => l.type === 'artist');
        if (!libs.length) return [];
        const got = await Promise.all(libs.map(async (lib) => {
            try {
                const mc = await this.req(`/library/sections/${lib.id}/all`,
                    { type: 9, sort: 'addedAt:desc', 'X-Plex-Container-Start': 0, 'X-Plex-Container-Size': 18 });
                return (mc.Metadata || []).filter((m) => this.visible(m)).map((m) => this.toItem(m));
            } catch (e) {
                return [];
            }
        }));
        const items = got.flat().sort((a, b) => (b.raw.addedAt || 0) - (a.raw.addedAt || 0)).slice(0, 18);
        return items.length ? [{ title: '최근 추가된 음악', source: this.name, items, recent: true, music: true }] : [];
    }

    /** 홈 "최근 추가"에 쓸 그 라이브러리의 최근 추가 (음악은 앨범, 그 밖은 Plex의 최근 추가 - TV는 새 회차) */
    async recentOfLibrary(libId) {
        const lib = (await this.getLibraries()).find((l) => String(l.id) === String(libId));   // (설정에서 숨긴 라이브러리는 없음)
        if (!lib) return [];
        const mc = lib.type === 'artist'
            ? await this.req(`/library/sections/${libId}/all`, { type: 9, sort: 'addedAt:desc', 'X-Plex-Container-Start': 0, 'X-Plex-Container-Size': 18 })
            : await this.req(`/library/sections/${libId}/recentlyAdded`, { 'X-Plex-Container-Start': 0, 'X-Plex-Container-Size': 18 });
        return (mc.Metadata || []).filter((m) => this.visible(m)).map((m) => this.toItem(m));
    }

    async getLibraryHubs(libId) {
        const mc = await this.req(`/hubs/sections/${libId}`, { count: 18 });
        return (mc.Hub || [])
            .filter((hub) => hub.Metadata && hub.Metadata.length)
            .map((hub) => ({ title: hub.title, items: hub.Metadata.map((m) => this.toItem(m)) }));
    }

    /** 정렬 (Plex 웹과 같은 항목 - [값, 이름, 기본 방향]). 같은 항목을 다시 누르면 방향이 바뀐다. TV는 보지 않음·최근 에피소드 날짜 */
    librarySorts(_libId, lib) {
        const show = lib && lib.type === 'show';
        return [
            ['titleSort', '제목', 'asc'],
            ['year', '년도', 'desc'],
            ['originallyAvailableAt', '개봉일', 'desc'],
            ['rating', '평점', 'desc'],
            ['audienceRating', '관객 평점', 'desc'],
            ['userRating', '별점', 'desc'],
            ['contentRating', '컨텐츠 등급', 'asc'],
            ...(show ? [['unviewedLeafCount', '보지 않음', 'desc'], ['episode.addedAt', '최근 에피소드 날짜', 'desc']]
                : [['duration', '길이', 'desc'], ['viewCount', '재생 횟수', 'desc']]),
            ['addedAt', '추가된 날짜', 'desc'],
            ['lastViewedAt', '감상한 날짜', 'desc'],
            ['random', '무작위로'],
        ];
    }

    librarySearchHint() { return '이 라이브러리에서 찾기 (제목)'; }

    async getLibraryItems(libId, { start = 0, size = 60, sort = 'titleSort', unwatched = false, q = '' } = {}) {
        const params = { sort, 'X-Plex-Container-Start': start, 'X-Plex-Container-Size': size };
        if (unwatched) params.unwatched = 1;
        if (q) params.title = q;   // (Plex 필터: title=글자 - 제목에 그 글자가 들어 있는 것)
        const mc = await this.req(`/library/sections/${libId}/all`, params);
        const items = (mc.Metadata || []).map((m) => this.toItem(m));
        return { items, total: mc.totalSize ?? mc.size ?? items.length };
    }

    /**
     * 랜덤 재생할 항목 하나. 영화 라이브러리는 영화, TV는 에피소드, 음악은 곡 중에서.
     * libId가 없으면 음악을 뺀 모든 라이브러리에서 (항목 수에 비례해 라이브러리를 고름).
     * exclude: 이번 랜덤 재생에서 이미 튼 "pid/id"들. 반환 {pid, id, title} 또는 null
     */
    async randomPick(libId, { unwatched = false, exclude = new Set() } = {}) {
        const libs = (await this.getLibraries())
            .filter((l) => (libId ? l.id === String(libId) : l.type !== 'artist') && RANDOM_TYPES[l.type]);
        const base = (lib) => {
            const p = { type: RANDOM_TYPES[lib.type] };
            if (unwatched) p.unwatched = 1;
            return p;
        };
        // 라이브러리마다 개수만 먼저 (항목은 받지 않음)
        const counts = await Promise.all(libs.map(async (lib) => {
            try {
                const mc = await this.req(`/library/sections/${lib.id}/all`,
                    { ...base(lib), 'X-Plex-Container-Start': 0, 'X-Plex-Container-Size': 0 });
                return { lib, total: Number(mc.totalSize ?? mc.size ?? 0) };
            } catch (e) {
                if (libId) throw e;
                return { lib, total: 0 };
            }
        }));
        const all = counts.reduce((n, c) => n + c.total, 0);
        if (!all) return null;
        let best = null;
        for (let tries = 0; tries < 4; tries++) {
            let r = Math.floor(Math.random() * all), c = counts[0];
            for (c of counts) { if (r < c.total) break; r -= c.total; }
            const mc = await this.req(`/library/sections/${c.lib.id}/all`,
                { ...base(c.lib), 'X-Plex-Container-Start': r, 'X-Plex-Container-Size': 1 });
            const m = (mc.Metadata || [])[0];
            if (!m) continue;
            const it = this.toItem(m);
            best = { pid: this.id, id: it.id, title: m.type === 'episode' ? `${it.title} ${it.subtitle}` : it.title };
            if (!exclude.has(`${this.id}/${it.id}`)) break;
        }
        return best;
    }

    async getDetail(id) {
        const mc = await this.req(`/library/metadata/${id}`, { includeOnDeck: 1 });
        const m = (mc.Metadata || [])[0];
        if (!m) throw new Error('항목을 찾을 수 없습니다.');
        const item = this.toItem(m);
        const media = (m.Media || [])[0] || {};

        const metaLine = [];
        if (m.type === 'episode') metaLine.push(`시즌 ${m.parentIndex} · ${m.index}화`);
        if (m.year) metaLine.push(String(m.year));
        if (m.contentRating) metaLine.push(m.contentRating);
        if (m.duration && PLAYABLE.has(m.type)) metaLine.push(fmtDuration(m.duration));
        if (m.type === 'show' && m.childCount) metaLine.push(`시즌 ${m.childCount}개`);
        if (media.videoResolution) metaLine.push(/^\d+$/.test(media.videoResolution) ? `${media.videoResolution}p` : media.videoResolution.toUpperCase());

        const detail = {
            ...item,
            title: m.title,
            subtitle: m.type === 'episode' ? m.grandparentTitle : (m.type === 'season' ? m.parentTitle : (m.originalTitle || '')),
            poster: this.img(m.type === 'episode' ? m.thumb : (m.thumb || m.parentThumb), m.type === 'episode' ? 480 : 300, m.type === 'episode' ? 270 : 450),
            posterShape: m.type === 'episode' ? 'wide' : item.shape,
            art: this.img(m.art || m.grandparentArt || m.parentArt, 1600, 900),
            metaLine,
            rating: m.audienceRating || m.rating || null,
            summary: m.summary || '',
            tagline: m.tagline || '',
            genres: (m.Genre || []).map((g) => g.tag),
            directors: (m.Director || []).map((d) => d.tag),
            cast: (m.Role || []).slice(0, 20).map((r) => ({ name: r.tag, role: r.role || '', thumb: this.img(r.thumb, 160, 160) })),
            playable: PLAYABLE.has(m.type),
            viewOffset: m.viewOffset || 0,
            duration: m.duration || 0,
            subtitles: subtitleStreams(((media.Part || [])[0])).map((st) => st.label),
            parent: null,
            children: [],
            onDeck: null,
        };
        if (m.type === 'episode' && m.grandparentRatingKey) {
            detail.parent = { label: m.grandparentTitle, route: `#/item/${this.id}/${m.grandparentRatingKey}` };
        } else if (m.type === 'season' && m.parentRatingKey) {
            detail.parent = { label: m.parentTitle, route: `#/item/${this.id}/${m.parentRatingKey}` };
        } else if (m.type === 'album' && m.parentRatingKey) {
            detail.parent = { label: m.parentTitle, route: `#/item/${this.id}/${m.parentRatingKey}` };
        }
        if (m.OnDeck && m.OnDeck.Metadata) detail.onDeck = this.toItem(m.OnDeck.Metadata);

        if (['show', 'season', 'artist', 'album'].includes(m.type)) {
            const c = await this.req(`/library/metadata/${id}/children`);
            detail.children = (c.Metadata || []).map((x) => this.toItem(x));
            detail.childrenTitle = { show: '시즌', season: '에피소드', artist: '앨범', album: '트랙' }[m.type];
            detail.childrenStyle = { show: 'poster', season: 'episode', artist: 'poster', album: 'track' }[m.type];
            // 시즌이 하나뿐인 쇼는 Plex처럼 바로 에피소드를 보여준다
            if (m.type === 'show' && detail.children.length === 1) {
                const only = await this.req(`/library/metadata/${detail.children[0].id}/children`);
                detail.children = (only.Metadata || []).map((x) => this.toItem(x));
                detail.childrenTitle = '에피소드';
                detail.childrenStyle = 'episode';
            }
        }
        return detail;
    }

    async search(query) {
        const mc = await this.req('/hubs/search', { query, limit: 20 });
        return this.hubsToRows(mc.Hub, ` · ${this.name}`);
    }

    async setWatched(id, watched) {
        await this.ping(watched ? '/:/scrobble' : '/:/unscrobble', { identifier: 'com.plexapp.plugins.library', key: id });
    }

    // Plex에 이 파일의 자막 선택을 저장한다 (Plex 앱의 선택과 같아지게). '0'이면 끄기
    setSubtitle(partId, streamId) {
        return fetch(this.url(`/library/parts/${partId}`, { subtitleStreamID: streamId, allParts: 1 }), {
            method: 'PUT', headers: { Accept: 'application/json' },
        }).then((r) => { if (!r.ok) throw new Error(`자막 선택 저장 실패 (HTTP ${r.status})`); });
    }

    // 음성 선택도 Plex에 저장한다 (Plex 앱과 같아지게, 변환할 때 Plex가 이 트랙을 쓴다)
    setAudio(partId, streamId) {
        return fetch(this.url(`/library/parts/${partId}`, { audioStreamID: streamId, allParts: 1 }), {
            method: 'PUT', headers: { Accept: 'application/json' },
        }).then((r) => { if (!r.ok) throw new Error(`음성 선택 저장 실패 (HTTP ${r.status})`); });
    }

    subtitleTrack(id, st) {
        if (!st || !st.text) return null;
        const p = new URLSearchParams({ path: st.key, codec: st.codec });
        return { id: st.id, src: `/api/plex-sub/${encodeURIComponent(this.id)}?${p}`, lang: st.lang, label: st.label };
    }

    /**
     * opts.fromStart  처음부터
     * opts.startAt    이 위치(초)부터 - 자막을 바꾸느라 다시 불러올 때
     * opts.subtitleId 이 자막으로 ('0'=끄기). 없으면 Plex에 저장된 선택을 따른다
     * opts.audioId    이 음성 트랙으로. 없으면 Plex에 저장된 선택
     * opts.quality    QUALITIES의 id. 없으면 지난번 고른 것
     */
    async getPlayback(id, { fromStart = false, startAt = null, subtitleId, audioId, quality, plexOnly = false, forceHls = false, auto = false } = {}) {
        const t0 = performance.now();
        const pre = this._meta.get(String(id));
        this._meta.delete(String(id));
        const m = pre && performance.now() - pre.at < 30000 ? pre.m
            : ((await this.req(`/library/metadata/${id}`, { includeGuids: 1 })).Metadata || [])[0];
        const media = m && (m.Media || [])[0];
        const part = media && (media.Part || [])[0];
        if (!part) throw new Error('재생할 파일이 없습니다.');
        // 텔레그램에 같은 영상이 있으면(자동 올리기로 올린 것) 그쪽으로 - Plex 서버의 부담(변환·업로드 대역)을 덜게.
        // 음성·화질·자막을 Plex 식으로 바꾸려 할 때(subtitleId/audioId/quality)와 설정 > 공통에서 끈 경우는 Plex로
        // 재생 전에 고른 곳(confirmPlay: 텔레그램 / Plex). 고른 적이 없으면(바로 불린 경우) 예전처럼 텔레그램 사본이 있으면 그쪽으로
        const route = this._route.get(String(id));
        this._route.delete(String(id));
        if (!plexOnly && route && route.via === 'other') {   // Shyni 등 다른 소스의 같은 영상 (고르기 창에서 고름)
            const other = await this._viaOther(m, { fromStart, startAt }, route.place);
            if (other) return other;
        }
        if (!plexOnly && (!route || route.via === 'telegram') && (m.type === 'movie' || m.type === 'episode')
            && subtitleId === undefined && audioId === undefined && quality === undefined) {
            const hit = route ? route.hit : await this._findCopy(m);
            const viaTg = hit ? await this._viaTelegram(m, { fromStart, startAt }, hit) : null;
            if (viaTg) return viaTg;
        }

        const audioOnly = m.type === 'track';
        let subs = audioOnly ? [] : subtitleStreams(part);
        const plexChoice = subs.find((st) => st.selected);
        if (subtitleId !== undefined && subtitleId !== (plexChoice ? plexChoice.id : '0')) {
            await this.setSubtitle(part.id, subtitleId);
            subs = subs.map((st) => ({ ...st, selected: st.id === subtitleId }));
        }
        const chosen = subs.find((st) => st.selected) || null;
        // 브라우저가 못 그리는 자막(내장/이미지)을 골랐으면 원본 재생 대신 Plex가 영상에 입혀서 보내게 한다
        const burn = !!chosen && !chosen.text;

        let audios = audioStreams(part);
        if (audioId !== undefined && audios.some((a) => a.id === audioId) && !audios.some((a) => a.id === audioId && a.selected)) {
            await this.setAudio(part.id, audioId);
            audios = audios.map((a) => ({ ...a, selected: a.id === audioId }));
        }
        const audio = audios.find((a) => a.selected) || audios.find((a) => a.def) || null;
        // 브라우저는 파일 안의 다른 음성 트랙을 고를 수 없다 -> 기본 트랙이 아니면 Plex 변환으로
        const otherAudio = !!audio && !audio.def && audios.length > 1;

        if (quality !== undefined && auto) autoQuality = quality;   // 자동으로 낮춤: 이 탭에서만
        else if (quality !== undefined) { storeSet(QUALITY_KEY, quality); autoQuality = null; }
        // 화질을 직접 고른 적이 없으면 원본, 데이터 절약이 켜져 있으면 720p 2Mbps (자동으로 낮춘 화질이 그보다 낮으면 그것)
        const pick = quality ?? (storeGet(QUALITY_KEY, '') || (dataSaver() ? '2000' : 'original'));
        const qi = (x) => QUALITIES.findIndex((y) => y.id === x);
        const q = QUALITIES[Math.max(qi(pick), autoQuality ? qi(autoQuality) : -1)] || QUALITIES[0];

        const session = uuid();
        // 상세 화면의 [이어보기] 버튼과 같은 기준: 30초 넘게 봤고 거의 끝까지 보진 않았을 때만 이어서
        const vo = m.viewOffset || 0;
        const resumable = vo > 30000 && (!m.duration || vo < m.duration * 0.95);
        const startTime = startAt != null ? startAt : (!fromStart && resumable ? vo / 1000 : 0);
        let url, kind, mp4 = null, mp4Job = null, cloud = false;
        // forceHls: 원본(또는 MP4)을 브라우저가 못 열어 다시 부를 때 - 처음부터 Plex 변환(HLS)으로
        const original = !burn && !otherAudio && q.id === 'original' && !forceHls;
        // 클라우드 직접 재생을 골랐으면: 드라이브 임시 폴더의 복사본을 브라우저가 바로 (못 하면 아래 Plex 재생으로)
        let cloudAac = false;
        if (!plexOnly && route && route.via === 'cloud' && original && !audioOnly && (cloudPlayable(media) || cloudAacCandidate(media))) {
            cloudAac = !cloudPlayable(media);
            const cu = await this._cloudUrl(id, cloudAac);
            if (cu) { url = cu; kind = 'direct'; cloud = true; }
        }
        // 브라우저가 그대로 못 여는 원본(MKV 안의 H.264 등)은 HLS 변환보다 서버가 MP4로 바꿔 둔 파일로
        // (다시 압축하지 않아 빠르고, 원본처럼 탐색돼 아이패드 Safari에서도 끊기지 않는다). 못 바꾸는 형식이면 예전처럼 HLS.
        // 이미 바꿔 둔 파일이 있으면 바로 그것으로, 아직이면 기다리지 않고 지금은 Plex(HLS)로 틀고 뒤에서 바꾸다가
        // 다 되면 보던 자리에서 MP4로 갈아탄다 (재생기 upgrade)
        if (!cloud && !(canDirectPlay(media, audioOnly) && original) && original && !audioOnly) {
            const j = await startMp4(`/api/mp4/plex/${encodeURIComponent(this.id)}`, { id });
            if (j && j.state === 'done') mp4 = j;
            else if (j) mp4Job = j;
        }
        if (cloud) {
            // (url·kind는 위에서)
        } else if (mp4) {
            url = mp4.url;
            kind = 'direct';
        } else if (canDirectPlay(media, audioOnly) && original) {
            url = this.base + part.key;
            kind = 'direct';
        } else {
            kind = 'hls';
            url = this.url('/video/:/transcode/universal/start.m3u8', {
                hasMDE: 1,
                path: `/library/metadata/${id}`,
                mediaIndex: 0,
                partIndex: 0,
                protocol: 'hls',
                fastSeek: 1,
                directPlay: 0,
                directStream: 1,
                directStreamAudio: 1,
                // 원본 시각을 그대로 유지 (Plex 웹 플레이어와 같은 값). 없으면 영상은 복사(앞 키프레임부터)하고
                // 음성만 변환할 때 두 트랙의 시작 시각이 어긋나, hls.js가 그 틈을 무음으로 채워
                // 재생 첫 몇 초 동안 소리가 안 나왔다.
                copyts: 1,
                videoQuality: 100,
                videoResolution: q.res || '1920x1080',
                maxVideoBitrate: q.res ? Number(q.id) : 20000,
                subtitleSize: 100,
                audioBoost: 100,
                // 텍스트 자막은 브라우저가 따로 띄우므로 입히지 않는다
                subtitles: burn ? 'burn' : 'none',
                location: 'lan',
                session,
                'X-Plex-Session-Identifier': session,
                'X-Plex-Client-Identifier': this.clientId,
                'X-Plex-Product': PRODUCT,
                'X-Plex-Platform': 'Chrome',
                'X-Plex-Client-Profile-Extra':
                    'add-transcode-target(type=videoProfile&context=streaming&protocol=hls&container=mpegts&videoCodec=h264&audioCodec=aac,mp3)',
            });
        }

        const timeline = (state, sec) => this.ping('/:/timeline', {
            ratingKey: id, key: `/library/metadata/${id}`, state,
            time: Math.round((sec || 0) * 1000), duration: m.duration || 0, hasMDE: 1,
            'X-Plex-Session-Identifier': session,
            'X-Plex-Client-Identifier': this.clientId,
        });

        let title = m.title, subtitle = m.year ? String(m.year) : '';
        if (m.type === 'episode') { title = m.grandparentTitle; subtitle = `S${m.parentIndex} · E${m.index}  ${m.title}`; }
        if (m.type === 'track') { subtitle = [m.grandparentTitle, m.parentTitle].filter(Boolean).join(' — '); }
        console.info(`[재생 준비] Plex ${cloud ? '드라이브' : mp4 ? 'MP4' : kind} 주소까지 ${Math.round(performance.now() - t0)}ms`);

        return {
            url, kind, live: false, startTime, title, subtitle, audioOnly,
            poster: this.img(audioOnly ? (m.parentThumb || m.thumb) : (m.art || m.grandparentArt), 1280, audioOnly ? 1280 : 720),
            durationHint: (m.duration || 0) / 1000,
            subtitles: subs,
            activeSubtitle: chosen ? chosen.id : '0',
            subtitleBurned: burn,
            textTrack: this.subtitleTrack(id, chosen),
            /**
             * 재생 중 자막 바꾸기. Plex에도 선택을 저장한다.
             * 텍스트 자막끼리/끄기는 그 자리에서 <track>만 바꾸고 ({track}),
             * 영상에 입혀야 하는 자막으로 가거나 입힌 자막을 떼야 하면 그 위치부터 다시 불러온다 ({reload}).
             */
            audios: audioOnly ? [] : audios,
            activeAudio: audio ? audio.id : '',
            qualities: audioOnly ? [] : QUALITIES,
            activeQuality: q.id,
            transcoding: kind === 'hls',
            // 원본·MP4를 브라우저가 못 열면(정보는 H.264/AAC인데 10비트·프로필 등으로 실제로는 못 여는 파일) 보던 자리에서 Plex 변환으로
            // (클라우드 직접 재생이 안 되면(토큰 거절·복사본 없음) 보던 자리에서 Plex로 - 원본이 되면 원본, 아니면 변환)
            fallback: cloud ? async (at) => this.getPlayback(id, { startAt: at, plexOnly: true })
                : kind === 'direct' && !audioOnly ? async (at) => this.getPlayback(id, { startAt: at, plexOnly: true, forceHls: true }) : null,
            cloud,   // (구글 드라이브 직접 재생 - 아이패드에서 화면 속 화면이 거절되면 재생기가 Plex로 바꾼다)
            ...(cloud ? { engineNote: cloudAac ? '구글 드라이브 · 소리 AAC로 바꾼 MP4 (이 서버를 거치지 않음)' : '구글 드라이브 · 원본 (이 서버를 거치지 않음)' } : {}),
            // 돌비 소리를 브라우저가 낸다고 해서 드라이브로 틀었으면: 실제로 소리가 안 나면 재생기가 보던 자리에서 Plex로
            ...(cloud && !cloudAac && DOLBY[(media.audioCodec || '').toLowerCase()] ? { checkAudio: true,
                silenceNote: `이 브라우저가 ${(media.audioCodec || '').toUpperCase()} 소리를 내지 못해 이어서 Plex로 재생합니다.` } : {}),
            ...(mp4 ? { engineNote: `MP4로 바꿔 재생 (${{ remux: '포장만', audio: '음성 AAC', hevc: 'HEVC 그대로' }[mp4.mode] || '다시 압축 안 함'})` } : {}),
            ...(mp4Job ? {
                altNote: 'MP4 준비 중 - 다 되면 바꿔 재생',
                // 재생기가 부른다: 뒤에서 만드는 MP4가 다 되면 그 자리부터 MP4로 다시 불러올 재생 정보 (그만두거나 실패하면 null)
                upgrade: async (isCurrent, atSec) => {
                    const done = await waitMp4(mp4Job, isCurrent, null, 3000);
                    if (!done || !isCurrent()) return null;
                    return this.getPlayback(id, { startAt: atSec(), plexOnly: true });
                },
            } : {}),
            // 음성/화질을 바꾸면 그 위치부터 다시 불러온다 (자막 선택은 Plex에 저장돼 있어 그대로)
            selectAudio: async (aid, atSec) => ({ reload: await this.getPlayback(id, { startAt: atSec, audioId: aid }) }),
            selectQuality: async (qid, atSec) => ({ reload: await this.getPlayback(id, { startAt: atSec, quality: qid }) }),
            // 재생기가 끊김이 잦을 때 부른다: 한 단계 낮은 화질로 그 자리부터 (저장하지 않고 이 탭에서만 기억)
            lowerQuality: async (qid, atSec) => ({ reload: await this.getPlayback(id, { startAt: atSec, quality: qid, auto: true }) }),
            selectSubtitle: async (subId, atSec) => {
                const st = subs.find((x) => x.id === subId) || null;
                const needsBurn = !!st && !st.text;
                if (needsBurn || burn) {
                    return { reload: await this.getPlayback(id, { startAt: atSec, subtitleId: subId }) };
                }
                await this.setSubtitle(part.id, subId);
                return { track: this.subtitleTrack(id, st) };
            },
            onProgress: (state, sec) => timeline(state, sec),
            onStop: (sec) => {
                timeline('stopped', sec);
                if (kind === 'hls') this.ping('/video/:/transcode/universal/stop', { session, 'X-Plex-Client-Identifier': this.clientId });
            },
            getNext: (m.type === 'episode' || m.type === 'track') ? () => this.nextSibling(m) : null,
            getPrev: (m.type === 'episode' || m.type === 'track') ? () => this.nextSibling(m, -1) : null,
        };
    }

    /** 작품(시리즈) 정보 (원제·TMDB 번호) - 1분 동안 기억 (텔레그램·Shyni 사본 찾기가 동시에 물어도 한 번만) */
    _show(key) {
        const c = this._shows.get(key);
        if (c && performance.now() - c.at < 60000) return c.p;
        const p = this.req(`/library/metadata/${key}`, { includeGuids: 1 }).then((x) => (x.Metadata || [])[0] || null).catch(() => null);
        this._shows.set(key, { p, at: performance.now() });
        if (this._shows.size > 50) this._shows.delete(this._shows.keys().next().value);
        return p;
    }

    /** 이 Plex 항목과 같은 영상이 텔레그램에 있는지 ({tg, channel, msg, title, how} 또는 null). 설정 > 공통에서 끄면 늘 null */
    async _findCopy(m) {
        if (!m || (m.type !== 'movie' && m.type !== 'episode')) return null;
        let hit;
        try {
            const tmdbOf = (x) => ((x && x.Guid) || []).map((g) => String(g.id || '')).find((g) => g.startsWith('tmdb://'))?.slice(7) || '';
            // TV는 작품(시리즈)의 원제·TMDB 번호로 찾는다 - 회차 정보에는 없어서 작품 정보를 한 번 더 받는다
            let show = null;
            if (m.type === 'episode' && m.grandparentRatingKey) {
                show = await this._show(m.grandparentRatingKey);
            }
            const q = new URLSearchParams({ type: m.type, title: m.title || '', original: m.originalTitle || '', year: m.year || '',
                show: m.grandparentTitle || '', show_original: (show && show.originalTitle) || '',
                season: m.parentIndex ?? '', ep: m.index ?? '', tmdb: tmdbOf(m), show_tmdb: tmdbOf(show),
                duration: Math.round((m.duration || 0) / 1000) });
            hit = await api(`/api/plex-tg/${encodeURIComponent(this.id)}/${encodeURIComponent(m.ratingKey)}?${q}`);
            this._tgMs = hit && hit.ms != null ? hit.ms : null;
        } catch (e) {
            return null;
        }
        const tg = hit && hit.found ? registry.byId(hit.tg) : null;
        return tg && tg.kind === 'telegram' ? hit : null;
    }

    /**
     * 재생 직전: 텔레그램에 같은 영상이 있으면 어디서 틀지 묻는다 (텔레그램 / Plex).
     * "다음부터 묻지 않기"를 고르면 이 브라우저에 기억 (사이드바 아래 [테마] 창에서 바꿈). 자동으로 이어지는 재생(다음 화, 새로고침 뒤 이어 틀기)은
     * 묻지 않고 기억한 선택이나 이번에 고른 쪽으로. 취소하면 null (재생 안 함)
     */
    async confirmPlay(id, opts = {}) {
        this._route.delete(String(id));
        if (opts.plexOnly) return id;
        let m;
        const t0 = performance.now();
        try { m = ((await this.req(`/library/metadata/${id}`, { includeGuids: 1 })).Metadata || [])[0]; } catch (e) { return id; }
        if (m) this._meta.set(String(id), { m, at: performance.now() });
        // 텔레그램 사본(자동 올리기 기록 등 - 서버)과 Shyni의 같은 영화·회차, 드라이브에서 바로 재생을 같이 찾는다.
        // 늦게 답하는 쪽(바깥 Shyni 서버, 드라이브 확인)은 몇 초만 기다린다 - 재생 시작이 그 뒤로 밀리지 않게
        const took = {};
        let logged = false;
        const t1 = performance.now();   // (항목 정보를 받은 뒤부터 - 각 찾기에 걸린 시간만)
        const timed = (name, p) => p.finally(() => {
            took[name] = Math.round(performance.now() - t1);
            // 제한에 걸려 건너뛴 것도 끝나면 얼마나 걸렸는지 남긴다 (어디가 느린지 알 수 있게)
            if (logged) console.info(`[재생 준비] 늦게 끝남: ${name} ${took[name]}ms${this._tgMs != null && name === '텔레그램' ? ` (서버 ${this._tgMs}ms)` : ''}`);
        });
        const [hit, others, cloud] = await Promise.all([
            within(timed('텔레그램', this._findCopy(m)), 3000, null),
            within(timed('Shyni', this._findOthers(m).catch(() => [])), 3000, []),
            within(timed('드라이브', this._cloudCheck(id, m)), 4000, { ok: false, why: '확인이 오래 걸려 이번엔 건너뜀' })]);
        // 실제로 찾은 곳만 (Shyni 소스가 없거나 꺼져 있으면 찾지 않으므로 빼고, 텔레그램은 설정 > 공통에서 끄면 서버가 바로 없음)
        const ran = ['텔레그램', ...(registry.providers.some((p) => p.kind === 'shyni') ? ['Shyni'] : []), '드라이브'];
        const parts = ran.map((k) => `${k} ${took[k] ?? '>제한'}ms`).join(', ');
        console.info(`[재생 준비] 사본·드라이브 찾기 ${Math.round(performance.now() - t0)}ms (항목 정보 ${Math.round(t1 - t0)}ms, ${parts})`);
        logged = true;
        const tgPlaces = (hit ? (hit.all && hit.all.length ? hit.all : [hit]) : []).map((x) => {
            const tg = registry.byId(x.tg);
            return tg && tg.kind === 'telegram' ? { kind: 'telegram', pid: tg.id, id: `${x.channel}:${x.msg}`, hit: x,
                label: tg.channelTitle ? tg.channelTitle(x.channel) : tg.name, sub: [tg.name, x.how].filter(Boolean).join(' · ') || x.title || '' } : null;
        }).filter(Boolean);
        const md = m.Media[0], C = (md.container || '').toUpperCase(), A = (md.audioCodec || '').toUpperCase();
        const cloudPlaces = !cloud.ok ? [] : [{ kind: 'cloud', pid: this.id, id: String(id), label: '구글 드라이브',
            sub: !cloud.aac ? `${C} 원본 · 집 서버·회선을 거치지 않음 (처음엔 복사하느라 몇 초)`
                : cloud.ready ? `소리를 AAC로 바꾼 MP4 (준비됨) · 집 서버·회선을 거치지 않음`
                : `${C}·${A} → 소리를 AAC로 바꾼 MP4를 만들어 내 드라이브에 올림 · 이번엔 Plex로, 다 올리면 다음부터 드라이브에서` }];
        const places = [...cloudPlaces, ...tgPlaces, ...others];
        if (!places.length) return id;
        const pref = storeGet(PLEX_TG_CHOICE_KEY, 'ask');
        const byKind = (k) => places.find((x) => x.kind === k) || null;
        let place = null, plex = false;
        if (pref === 'plex') plex = true;
        // 텔레그램 사본이 두 곳 이상이면(채널·계정이 다름) '텔레그램으로'를 기억해 뒀어도 어느 곳에서 틀지 고르게 한다
        else if (pref === 'telegram' && tgPlaces.length && (tgPlaces.length === 1 || opts.auto)) place = tgPlaces[0];
        else if (pref === 'shyni' && byKind('shyni')) place = byKind('shyni');
        else if (pref === 'cloud' && byKind('cloud')) place = byKind('cloud');
        if (!plex && !place && opts.auto) {   // 자동으로 이어지는 재생: 이번에 고른 쪽(없으면 텔레그램)으로, 그쪽에 없으면 Plex
            const k = this._lastVia || 'telegram';
            if (k === 'plex') plex = true; else place = byKind(k);
            if (!place) plex = true;
        }
        if (!plex && !place) {
            const name = m.type === 'episode' ? `${m.grandparentTitle} S${m.parentIndex} · E${m.index}` : `${m.title}${m.year ? ` (${m.year})` : ''}`;
            const remember = h('input', { type: 'checkbox' });
            // 드라이브에서 바로 재생이 안 나오면 그 이유를 아래에 (영화·회차만 - 꺼 둔 경우도 알려 줌)
            const why = !cloud.ok && cloud.why ? h('p', { class: 'field-hint source-why' },
                h('b', { text: '구글 드라이브에서 바로 재생 안 됨: ' }), cloud.why) : null;
            const rememberEl = pref === 'telegram' ? null : h('label', { class: 'check' }, remember,
                ' 다음부터 묻지 않기 (이 브라우저, 사이드바 [테마] 창에서 바꿈 - 텔레그램이 여러 곳이면 그래도 물음)');
            const ans = await askPlace(name, places, { kind: 'plex', name: 'Plex', note: `${this.name} · 음성·화질·자막을 Plex에서 고를 수 있음` },
                why || rememberEl ? h('div', { class: 'source-extra' }, why, rememberEl) : null);
            if (!ans) return null;
            if (ans.kind === 'self') plex = true; else place = ans;
            if (remember.checked) storeSet(PLEX_TG_CHOICE_KEY, plex ? 'plex' : place.kind);
        }
        this._lastVia = plex ? 'plex' : place.kind;
        this._route.set(String(id), plex ? { via: 'plex', hit: null }
            : place.kind === 'telegram' ? { via: 'telegram', hit: place.hit } : place.kind === 'cloud' ? { via: 'cloud' } : { via: 'other', place });
        return id;
    }

    /**
     * 이 항목을 구글 드라이브에서 바로 재생할 수 있나 -> {ok} 또는 {ok: false, why: 이유} (영화·회차가 아니면 why 없음).
     * 순서: 서버 설정(꺼짐·임시 폴더) -> 형식·코덱(이 브라우저) -> 서비스 워커 -> 서버가 파일의 드라이브 위치를 아는지(복사는 안 함)
     */
    async _cloudCheck(id, m) {
        const media = m && (m.Media || [])[0];
        if (!['movie', 'episode', 'clip'].includes(m && m.type) || !media) return { ok: false, why: '' };
        const info = await cloudInfo();
        if (!info.enabled) return { ok: false, why: info.why || '꺼져 있음' };
        // 아이패드·아이폰 Safari는 서비스 워커가 받아 주는 영상에서 화면 속 화면(단추·홈 화면으로 갈 때 자동)을 거절한다 ->
        // 관리자가 "아이패드·아이폰 재생 방식"을 켜 두면 서비스 워커 없이(/api/cloud-play/go/ - 서버가 구글 주소로 넘김), 아니면 Plex로
        if (IS_IOS && !info.ios) return { ok: false, why: '아이패드·아이폰에서는 꺼져 있음 (설정 > 캐시 > 클라우드 직접 재생의 "아이패드·아이폰 재생 방식")' };
        const aac = cloudAacCandidate(media);   // 소리만 AAC로 바꾼 MP4를 올려서 (처음 한 번은 만들고 올리느라 Plex로)
        if (!cloudPlayable(media) && !aac) return { ok: false, why: cloudFormatWhy(media) };
        // 드라이브에서 바로 재생은 서비스 워커가 받아 준다 - 이 페이지를 서비스 워커가 맡고 있을 때만
        const sw = typeof navigator !== 'undefined' && navigator.serviceWorker;
        if (!IS_IOS && (!sw || !sw.controller)) {
            const secure = typeof window === 'undefined' || window.isSecureContext;
            return { ok: false, why: !secure ? 'HTTPS 주소(또는 localhost)로 열어야 됨 - 지금 주소에선 서비스 워커를 못 씀'
                : !sw ? '이 브라우저는 서비스 워커를 지원하지 않음'
                : '서비스 워커가 아직 이 페이지를 맡지 않음 - 새로고침(F5) 후 다시' };
        }
        try {
            // 드라이브를 고를 수 있으면(물어보거나 드라이브로 기억) 고르는 동안 서버가 미리 복사를 시작한다 (큰 파일은 수십 초)
            const pre = !aac && ['ask', 'cloud'].includes(storeGet(PLEX_TG_CHOICE_KEY, 'ask'));
            const r = await api(`/api/cloud-play/${encodeURIComponent(this.id)}`, { method: 'POST',
                json: { id: String(id), check: true, ...(aac ? { aac: true } : {}), ...(pre ? { prefetch: true } : {}) } });
            return aac ? { ok: true, aac: true, ready: !!r.ready } : { ok: true };
        } catch (e) {
            return { ok: false, why: e.message };
        }
    }

    /** 클라우드 직접 재생 준비 (서버가 드라이브 임시 폴더로 복사) -> 재생 주소, 못 하면 null (Plex로) */
    async _cloudUrl(id, aac = false) {
        try {
            const r = await api(`/api/cloud-play/${encodeURIComponent(this.id)}`, { method: 'POST',
                json: { id: String(id), ...(aac ? { aac: true } : {}), ...(IS_IOS ? { direct: true } : {}) } });
            return r.url || null;
        } catch (e) {
            console.warn('[Plex] 클라우드 직접 재생 준비 실패, Plex로:', e.message);
            // (내 드라이브로 올리는 중이면 알려 준다 - 다 올리면 다음부터 드라이브에서)
            toast(/올리/.test(e.message) ? e.message : `드라이브에서 바로 재생하지 못해 Plex로 재생합니다: ${e.message}`, 'info', 7000);
            return null;
        }
    }

    /** Shyni에 같은 영화·회차가 있는지 (copies.js) -> [place] */
    async _findOthers(m) {
        if (!m || (m.type !== 'movie' && m.type !== 'episode')) return [];
        if (!registry.providers.some((p) => p.kind === 'shyni')) return [];
        let show = null;
        if (m.type === 'episode' && m.grandparentRatingKey) {
            show = await this._show(m.grandparentRatingKey);
        }
        return findCopies({ type: m.type, title: m.title, original: m.originalTitle, year: m.year, show: m.grandparentTitle,
            showOriginal: show && show.originalTitle, season: m.parentIndex, ep: m.index, duration: (m.duration || 0) / 1000 }, ['shyni'], this.id);
    }

    /** 다른 소스(Shyni)의 같은 영상으로 재생 - Plex 제목·포스터, Plex의 본 위치·다 봄도 같이 맞춘다 (못 쓰면 null -> Plex로) */
    async _viaOther(m, { fromStart, startAt }, place) {
        const vo = m.viewOffset || 0;
        const plexResume = vo > 30000 && (!m.duration || vo < m.duration * 0.95) ? vo / 1000 : null;
        const duration = (m.duration || 0) / 1000;
        let title = m.title, subtitle = m.year ? String(m.year) : '';
        if (m.type === 'episode') { title = m.grandparentTitle; subtitle = `S${m.parentIndex} · E${m.index}  ${m.title}`; }
        return playElsewhere(place, { fromStart, startAt: startAt != null ? startAt : (!fromStart && plexResume ? plexResume : null) }, {
            title, subtitle, poster: this.img(m.art || m.grandparentArt, 1280, 720),
            onProgress: (sec) => {
                if (!duration || !sec) return;
                if (sec >= duration * 0.9) this.ping('/:/scrobble', { identifier: 'com.plexapp.plugins.library', key: m.ratingKey });
                else this.ping('/:/progress', { identifier: 'com.plexapp.plugins.library', key: m.ratingKey, time: Math.round(sec * 1000), state: 'stopped' });
            },
        });
    }

    /** 이 Plex 항목의 텔레그램 사본(hit)으로 재생 (못 쓰면 null -> Plex로). Plex의 본 위치·다 봄도 같이 맞춘다 */
    async _viaTelegram(m, { fromStart, startAt }, hit) {
        const tg = registry.byId(hit.tg);
        if (!tg || tg.kind !== 'telegram') return null;
        const tid = `${hit.channel}:${hit.msg}`;
        // 이어보기: 텔레그램 쪽에서 본 위치가 없으면 Plex에서 본 위치부터
        const vo = m.viewOffset || 0;
        const plexResume = vo > 30000 && (!m.duration || vo < m.duration * 0.95) ? vo / 1000 : null;
        let begin = startAt;
        if (begin == null && !fromStart && plexResume) {
            try { const v = await tg._video(tid); if (!(v.position > 30)) begin = plexResume; } catch (e) { /* 텔레그램 쪽에서 오류를 보여 줌 */ }
        }
        let pb;
        try {
            pb = await tg.getPlayback(tid, { fromStart, startAt: begin });
        } catch (e) {
            console.warn('[Plex] 텔레그램 사본 재생 준비 실패, Plex로:', e.message);
            return null;
        }
        const duration = (m.duration || 0) / 1000;
        const plexProgress = (sec) => {
            if (!duration || !sec) return;
            if (sec >= duration * 0.9) this.ping('/:/scrobble', { identifier: 'com.plexapp.plugins.library', key: m.ratingKey });
            else this.ping('/:/progress', { identifier: 'com.plexapp.plugins.library', key: m.ratingKey, time: Math.round(sec * 1000), state: 'stopped' });
        };
        let title = m.title, subtitle = m.year ? String(m.year) : '';
        if (m.type === 'episode') { title = m.grandparentTitle; subtitle = `S${m.parentIndex} · E${m.index}  ${m.title}`; }
        // 텔레그램 재생(탐색·서버 변환으로 바꿔 다시 불러오기 포함)에 Plex 제목·본 위치 알리기를 씌운다
        const wrap = (p) => ({
            ...p,
            sourceKind: 'telegram',   // (화면 속 화면의 소스 표시·재생 현황은 실제로 트는 텔레그램으로)
            title, subtitle,
            poster: this.img(m.art || m.grandparentArt, 1280, 720) || p.poster,
            engineNote: `텔레그램 · ${p.engineNote || '원본'}`,
            onProgress: (state, sec) => { if (p.onProgress) p.onProgress(state, sec); if (state !== 'playing') plexProgress(sec); },
            onStop: (sec) => { if (p.onStop) p.onStop(sec); plexProgress(sec); },
            // 나눠 올린 파일의 다음 조각은 텔레그램에서, 그 밖에는 Plex의 다음 화 (다시 텔레그램 사본이 있으면 그쪽으로)
            getNext: p.nextIsPart ? p.getNext : (m.type === 'episode' ? () => this.nextSibling(m) : null),
            getPrev: p.prevIsPart ? p.getPrev : (m.type === 'episode' ? () => this.nextSibling(m, -1) : null),
            reloadAt: p.reloadAt ? async (sec) => wrap(await p.reloadAt(sec)) : undefined,
            fallback: p.fallback ? async (at) => wrap(await p.fallback(at)) : null,
        });
        return wrap(pb);
    }

    // 다음 화/다음 곡 (dir -1이면 이전) - 같은 시즌(앨범) 안에서만 찾는다
    async nextSibling(m, dir = 1) {
        if (!m.parentRatingKey) return null;
        const c = await this.req(`/library/metadata/${m.parentRatingKey}/children`);
        // 쇼 설정이 "최신 회차 먼저"면 Plex가 거꾸로 준다 -> 회차(곡) 번호 순으로 다시 정렬 (번호가 겹치면(여러 디스크 등) 받은 순서 그대로)
        let list = c.Metadata || [];
        const nums = list.map((x) => Number(x.index));
        if (nums.every((n) => Number.isFinite(n)) && new Set(nums).size === nums.length) list = list.slice().sort((a, b) => a.index - b.index);
        const idx = list.findIndex((x) => String(x.ratingKey) === String(m.ratingKey));
        const next = idx >= 0 ? list[idx + dir] : null;
        return next ? { pid: this.id, id: String(next.ratingKey), title: next.title } : null;
    }
}
