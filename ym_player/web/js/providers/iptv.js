// IPTV(M3U + XMLTV) 소스. 재생목록/편성표는 서버가 받아서 JSON으로 풀어준다.
// 재생은 브라우저가 원본 주소로 먼저 시도하고, 막히면(CORS 등) /api/stream 중계로 다시 시도한다.
// M3U의 멀티캐스트(udp:// · rtp://) 채널은 서버가 받아 MPEG-TS로 보내는 주소로 온다 (udpcast.py).
import { api, normalizeName, storeGet, storeSet, toast } from '../util.js';

// 즐겨찾기는 사용자마다 서버(/api/me/prefs)에 둔다. 예전 브라우저 저장분(yp_fav_channels)은 처음 한 번 옮긴다
const FAV_KEY = 'yp_fav_channels';
const favorites = new Set();

/** 즐겨찾기를 불러오고 받은 사용자 설정 전체를 돌려준다 (테마도 여기 들어 있어서 한 번만 받게) */
export async function loadFavorites() {
    let list, prefs;
    try { prefs = (await api('/api/me/prefs')).prefs; } catch (e) { return null; }
    list = prefs.fav_channels;
    const local = storeGet(FAV_KEY, null);
    if (list === undefined && Array.isArray(local) && local.length) {
        list = local;
        saveFavorites(list);
    }
    if (local !== null) storeSet(FAV_KEY, null);
    favorites.clear();
    (list || []).forEach((id) => favorites.add(id));
    return prefs;
}

function saveFavorites(list) {
    api('/api/me/prefs', { method: 'PUT', json: { fav_channels: list } })
        .catch((e) => toast(`즐겨찾기 저장 실패: ${e.message}`, 'error'));
}

// 재생해보고 안 된 채널 (이번 탭 동안만 기억)
export const channelHealth = new Map();

export function isFavorite(ch) { return favorites.has(ch.id); }
export function toggleFavorite(ch) {
    if (favorites.has(ch.id)) favorites.delete(ch.id); else favorites.add(ch.id);
    saveFavorites([...favorites]);
    return favorites.has(ch.id);
}

function urlPath(raw) {
    try {
        const u = new URL(raw, location.href);
        return { path: u.pathname.toLowerCase(), params: u.searchParams };
    } catch (e) {
        return { path: String(raw).split('?')[0].toLowerCase(), params: null };
    }
}

// 원래 플러그인과 같은 규칙: .ts/output=ts -> mpegts.js, 확실한 동영상 파일 -> <video>, 나머지 -> hls.js
export function detectKind(raw) {
    const { path, params } = urlPath(raw);
    if (params && (params.get('output') || '').toLowerCase() === 'ts') return 'ts';
    if (path.endsWith('.ts')) return 'ts';
    if (path.endsWith('.mpd') || (params && /^(mpd|dash)$/i.test(params.get('type') || params.get('format') || ''))) return 'dash';
    if (/\.(mp4|m4v|webm|mov|mkv|ogg|mp3|aac)$/.test(path)) return 'direct';
    return 'hls';
}

export function streamProxyUrl(target, ua, referer) {
    const p = new URLSearchParams({ url: target });
    if (ua) p.set('ua', ua);
    if (referer) p.set('ref', referer);
    return `/api/stream?${p}`;
}

export class IptvProvider {
    constructor(src) {
        this.id = src.id;
        this.name = src.name;
        this.kind = 'iptv';
        this.hasEpg = !!(src.epg || src.epg_builtin || src.has_epg);   // (내장 EPG - epgmaker.py)
        // 채팅 패널 (관리자가 정한 공개 채팅 페이지): 채널 이름이 접두어로 시작하면 재생 화면 오른쪽에 (player.js _syncChat)
        this.chatUrl = src.chat_url || '';
        this.chatPrefix = src.chat_prefix || '';
        // 채팅 주소(토큰)가 자주 바뀌는 곳: 서버가 사이트·공지 채널에서 그때그때 찾는다 (/api/iptv/{id}/chat-url, chatfind.py)
        this.chatAuto = !!src.chat_auto || !!src.chat_host;   // (북마크로 보내 온 주소도 이 길로)
        this.channels = null;
        this.epg = null;
        this.api = `/api/iptv/${encodeURIComponent(this.id)}`;
        this._channelsPromise = null;
        this._epgPromise = null;
    }

    loadChannels(refresh = false) {
        if (refresh) { this._channelsPromise = null; this._epgPromise = null; this.epg = null; }
        if (!this._channelsPromise) {
            this._channelsPromise = api(`${this.api}/channels${refresh ? '?refresh=1' : ''}`)
                .then((j) => {
                    // 여러 M3U 중 일부만 못 받았으면 나머지로 보여 주고 콘솔에만 남긴다 (설정 > 상태에서도 보임)
                    for (const err of j.errors || []) console.warn(`[IPTV] ${this.name} M3U 일부 실패:`, err);
                    this.channels = j.channels || [];
                    return this.channels;
                })
                .catch((e) => { this._channelsPromise = null; throw e; });
        }
        return this._channelsPromise;
    }

    loadEpg() {
        if (!this.hasEpg) return Promise.resolve(null);
        if (!this._epgPromise) {
            this._epgPromise = api(`${this.api}/epg`)
                .then((j) => { this.epg = j; return j; })
                .catch((e) => { console.warn(`[IPTV] ${this.name} EPG 실패:`, e.message); this._epgPromise = null; return null; });
        }
        return this._epgPromise;
    }

    // [시작, 끝, 제목, 설명, 분류] 목록. tvg-id -> 표시명 -> 채널명 순으로 찾는다
    programmesFor(ch) {
        const epg = this.epg;
        if (!epg || !ch) return [];
        const P = epg.programmes || {};
        if (ch.tvg_id && P[ch.tvg_id]) return P[ch.tvg_id];
        const mapped = (epg.names || {})[normalizeName(ch.name)];
        if (mapped && P[mapped]) return P[mapped];
        return P[ch.name] || [];
    }

    nowNext(ch, now = Date.now() / 1000) {
        const list = this.programmesFor(ch);
        const idx = list.findIndex((p) => p[0] <= now && (p[1] || p[0] + 3600) > now);
        const cur = idx >= 0 ? list[idx] : null;
        const next = idx >= 0 ? list[idx + 1] || null : list.find((p) => p[0] > now) || null;
        let progress = 0;
        if (cur && cur[1]) progress = Math.min(1, Math.max(0, (now - cur[0]) / (cur[1] - cur[0])));
        return { cur, next, progress };
    }

    toItem(ch) {
        const { cur, progress } = this.nowNext(ch);
        return {
            pid: this.id,
            id: ch.id,
            type: 'channel',
            title: ch.name,
            subtitle: cur ? cur[2] : (ch.group || ''),
            // 카드 셋째 줄: 지금 프로그램이 언제까지·남은 시간 (편성표가 있을 때)
            timeLine: cur && cur[1] ? `~${new Date(cur[1] * 1000).toTimeString().slice(0, 5)} · ${Math.max(1, Math.round((cur[1] - Date.now() / 1000) / 60))}분 남음` : '',
            logo: ch.logo,
            shape: 'channel',
            progress,
            channel: ch,
        };
    }

    async getLibraries() {
        return [{ id: 'live', title: this.name, type: 'live', icon: 'tower-broadcast' }];
    }

    async getHomeHubs() {
        const chans = await this.loadChannels();
        // 편성표는 홈 화면을 오래 붙잡지 않게 잠깐만 기다린다
        await Promise.race([this.loadEpg(), new Promise((r) => setTimeout(r, 3000))]);
        const favs = chans.filter(isFavorite);
        const hubs = [];
        if (favs.length) hubs.push({ title: '즐겨찾는 채널', source: this.name, items: favs.map((c) => this.toItem(c)), live: true });
        const rest = chans.filter((c) => !isFavorite(c) && channelHealth.get(c.id) !== 'offline').slice(0, 24);
        if (rest.length) hubs.push({ title: '지금 방송 중', source: this.name, items: rest.map((c) => this.toItem(c)), live: true });
        return hubs;
    }

    async search(query) {
        const q = normalizeName(query);
        const chans = await this.loadChannels();
        const hits = chans.filter((c) => {
            if (normalizeName(c.name).includes(q)) return true;
            const { cur } = this.nowNext(c);
            return cur && normalizeName(cur[2]).includes(q);
        }).slice(0, 40);
        return hits.length ? [{ title: `채널 · ${this.name}`, items: hits.map((c) => this.toItem(c)), live: true }] : [];
    }

    /**
     * alt번째 주소로 재생. 0은 원래 주소, 1부터는 여러 M3U를 합칠 때 붙은 예비 주소(ch.alts).
     * 이 주소가 끝내 안 나오면 재생기가 alternate()로 다음 예비 주소를 시도한다.
     */
    /** 이 채널에 띄울 채팅 페이지 주소 (없으면 '', 서버가 찾아야 하면 'auto' - findChat) */
    chatFor(ch) {
        if ((!this.chatUrl && !this.chatAuto) || !ch) return '';
        if (this.chatPrefix && !String(ch.name || '').startsWith(this.chatPrefix)) return '';
        return this.chatUrl || 'auto';
    }

    /** 서버가 찾은 채팅 주소 (force: 기억한 것 말고 다시 찾기) */
    async findChat(force = false) {
        const j = await api(`/api/iptv/${encodeURIComponent(this.id)}/chat-url${force ? '?refresh=1' : ''}`);
        return j.url;
    }

    getPlayback(ch, alt = 0) {
        const { cur } = this.nowNext(ch);
        // 편성표에서 출처를 직접 고른 채널은 그 주소부터 (안 나오면 나머지를 우선순위대로)
        const all = channelSources(ch);
        const pick = pickedSource(ch);
        const urls = pick ? [all.find((x) => x.url === pick), ...all.filter((x) => x.url !== pick)] : all;
        const u = urls[alt] || urls[0];
        return {
            url: u.url,
            // 멀티캐스트(udp:// · rtp://) 채널은 이미 이 서버가 받아 보내는 주소 (/api/iptv/…/mcast/…) - 다시 중계할 것이 없다
            proxyUrl: u.relay ? '' : streamProxyUrl(u.url, u.ua, u.referer),
            kind: u.kind || detectKind(u.url),
            live: true,
            title: ch.name,
            subtitle: cur ? cur[2] : (ch.group || ''),
            channel: ch,
            provider: this,
            altNote: alt ? `예비 주소 ${alt}/${urls.length - 1}${u.via ? ` (${u.via})` : ''}`
                : (pick ? `고른 출처${u.via ? ` (${u.via})` : ''}` : ''),
            alternate: alt + 1 < urls.length ? () => this.getPlayback(ch, alt + 1) : null,
        };
    }
}


// ----- 편성표에서 고른 출처 (이 브라우저에 채널마다 기억) -----
const PICK_KEY = 'yp_iptv_pick';

/** 채널의 재생 주소들 [기본(우선순위 1번), 예비…] - {url, ua, referer, kind, relay, via} */
export function channelSources(ch) {
    return [{ url: ch.url, ua: ch.ua, referer: ch.referer, kind: ch.kind, relay: ch.relay, via: ch.via }, ...(ch.alts || [])];
}

/** 사용자가 고른 주소 (기본 주소를 골랐거나, 고른 주소가 목록에서 빠졌으면 '') */
export function pickedSource(ch) {
    const want = (storeGet(PICK_KEY, {}) || {})[ch.id];
    const all = channelSources(ch);
    return want && want !== all[0].url && all.some((x) => x.url === want) ? want : '';
}

/** 이 채널은 url부터 틀기 ('' = 기본 순서로 되돌리기) */
export function setPickedSource(ch, url) {
    const m = { ...(storeGet(PICK_KEY, {}) || {}) };
    if (url && url !== ch.url) m[ch.id] = url; else delete m[ch.id];
    storeSet(PICK_KEY, m);
}
