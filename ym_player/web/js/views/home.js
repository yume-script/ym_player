// 홈: 맨 위에 모든 소스를 합친 이어보기, 그 아래 소스마다 허브(최근 추가, 지금 방송 중...)를 가로 줄로 쌓는다.
import { h, icon, clear, api, modal, toast } from '../util.js';
import { registry, randomAcross } from '../providers/index.js';
import { player } from '../player.js';
import { hubRow, emptyState, skeletonRow, heroBanner } from '../cards.js';

export async function renderHome(main, _params, _query, ctx) {
    const providers = registry.providers;
    if (!providers.length) {
        main.appendChild(emptyState('photo-film', '아직 연결된 소스가 없습니다',
            'Plex 서버나 IPTV(M3U) 재생목록을 추가하면 여기에 보입니다.',
            h('a', { class: 'btn btn-accent', href: '#/settings' }, icon('plus'), ' 소스 추가')));
        return;
    }

    const page = h('div', { class: 'page home' });
    main.appendChild(page);

    // 고르기 귀찮을 때: Plex·텔레그램 전체에서 안 본 것 위주로 아무거나 계속 재생
    // (이어보기 줄 제목 옆에 - 이어보기가 없으면 맨 위에)
    const randomSources = registry.randomProviders();
    const randomBtn = randomSources.length ? h('button', {
        class: 'row-action', title: `${randomSources.map((p) => p.name).join(', ')}에서 아무거나 골라 계속 재생`,
        on: { click: () => player.playRandom(randomAcross(randomSources)) },
    }, icon('shuffle'), ' 랜덤 재생') : null;
    const actions = h('div', { class: 'home-actions' }, randomBtn);
    // 맨 위 큰 배너: 이어볼 것 첫째(없으면 새로 올라온 것 첫째) - 넓은 그림이 있는 것을 먼저
    const heroSlot = h('div', { class: 'home-hero' });
    page.appendChild(heroSlot);
    if (randomBtn) page.appendChild(actions);
    let heroKey = '';
    const drawHero = () => {
        const pick = (list, label) => {
            // (신문 로고처럼 그림 대신 그린 것은 진짜 그림이 없을 때만)
            const arts = list.filter((it) => it.wideThumb || it.thumb);
            const withArt = arts.some((it) => !it.logoArt) ? arts.filter((it) => !it.logoArt) : arts;
            const it = withArt.find((x) => x.shape === 'wide' || (x.wideThumb && x.wideThumb !== x.thumb)) || withArt[0];
            return it ? { ...it, heroLabel: label } : null;
        };
        const it = pick(contItems, '이어보기') || pick(recentItems, '새로 올라옴');
        if (!it || `${it.pid}/${it.id}` === heroKey) return;
        heroKey = `${it.pid}/${it.id}`;
        actions.remove();
        clear(heroSlot).appendChild(heroBanner(it, randomBtn ? [randomBtn] : []));
    };

    // 맨 위: 모든 소스의 이어보기를 최근에 본 순서로 한 줄에 (각 소스의 이어보기 줄은 따로 안 그린다)
    const contSlot = h('div', { class: 'home-slot' });
    page.appendChild(contSlot);
    const contItems = [];
    const hiddenNow = hiddenSet();
    const showCont = !hiddenNow.has(ROW_CONTINUE), showRecent = !hiddenNow.has(ROW_RECENT);
    const showPlexRecent = !hiddenNow.has(ROW_RECENT_PLEX), showTgRecent = !hiddenNow.has(ROW_RECENT_TG);
    const showShyniRecent = !hiddenNow.has(ROW_RECENT_SHYNI);
    const addContinue = (items) => {
        if (!showCont) return;   // [홈에 보일 소스]에서 끈 줄 (배너에도 안 씀)
        const seen = new Set(contItems.map((it) => `${it.pid}/${it.id}`));
        items.forEach((it) => { if (!seen.has(`${it.pid}/${it.id}`)) { seen.add(`${it.pid}/${it.id}`); contItems.push(it); } });
        contItems.sort((a, b) => (b.ts || 0) - (a.ts || 0));
        clear(contSlot).appendChild(hubRow({ title: '이어보기', items: contItems.slice(0, 40), wide: true }));
        drawHero();
    };

    // 그 아래: Plex 최근 추가와 텔레그램 새 영상을 합친 "새로 올라온 것" 한 줄 (올라온 날짜순, 소스마다의 그 줄은 따로 안 그린다)
    // + 그 아래에 종류별 두 줄 "Plex 최근 추가" · "텔레그램 새 영상" (각각 [홈에 보일 소스]에서 끌 수 있음)
    const recentSlot = h('div', { class: 'home-slot' });
    page.appendChild(recentSlot);
    const recentItems = [];
    // 같은 것을 소스 종류별로도: "Plex 최근 추가" / "Shyni 최근 추가" / "텔레그램 새 영상" (합친 줄은 그대로 두고 그 아래에 따로)
    const plexSlot = h('div', { class: 'home-slot' }), shyniSlot = h('div', { class: 'home-slot' }), tgSlot = h('div', { class: 'home-slot' });
    page.append(plexSlot, shyniSlot, tgSlot);
    // 라이브러리마다 따로 한 줄 ([홈에 보일 소스]에서 "따로 한 줄"을 켠 라이브러리 - 합친 줄과 별개로)
    const libRowsSlot = h('div', { class: 'home-lib-rows' });
    page.appendChild(libRowsSlot);
    const byKind = { plex: { slot: plexSlot, items: [], title: 'Plex 최근 추가', on: showPlexRecent },
                     shyni: { slot: shyniSlot, items: [], title: 'Shyni 최근 추가', on: showShyniRecent },
                     telegram: { slot: tgSlot, items: [], title: '텔레그램 새 영상', on: showTgRecent } };
    const mergeInto = (list, items) => {
        const seen = new Set(list.map((it) => `${it.pid}/${it.id}`));
        items.forEach((it) => { if (!seen.has(`${it.pid}/${it.id}`)) { seen.add(`${it.pid}/${it.id}`); list.push(it); } });
        list.sort((a, b) => addedAt(b) - addedAt(a));
    };
    const addRecent = (items, kind, music = false) => {
        const k = byKind[kind];
        if (k && k.on) {
            mergeInto(k.items, items);
            clear(k.slot).appendChild(hubRow({ title: k.title, items: k.items.slice(0, 40) }));
        }
        if (!showRecent || music) return;   // (음악 최근 추가는 종류별 줄에만 - 영상 위주인 합친 줄에는 안 섞음)
        mergeInto(recentItems, items);
        clear(recentSlot).appendChild(hubRow({ title: '새로 올라온 것', items: recentItems.slice(0, 40) }));
        drawHero();
    };

    // 소스마다 자리를 먼저 잡아두고 채운다 (느린 소스가 다른 소스를 막지 않게).
    // - 위쪽 몇 줄만 바로 부르고, 나머지는 화면에 가까워지면 (홈을 열 때마다 모든 소스에 요청하지 않게)
    // - 이번 방문에서 한 번 받은 줄은 기억해 두었다가 홈에 돌아오면 바로 그리고, 오래됐으면 뒤에서 새로
    const shown = providers.filter((p) => !hiddenSet().has(p.id));
    const slots = shown.map((p) => {
        const slot = h('div', { class: 'home-slot', dataset: { pid: p.id } }, skeletonRow(`${p.name} 불러오는 중`));
        page.appendChild(slot);
        return { p, slot };
    });
    shown.forEach((p) => {
        const ids = recentRowsOf(p);
        if (!ids || !ids.length) return;
        const places = ids.map((id) => { const el = h('div', { class: 'home-slot' }); libRowsSlot.appendChild(el); return [id, el]; });
        p.getLibraries().then((libs) => places.forEach(([id, el]) => {
            const lib = libs.find((l) => String(l.id) === String(id));
            if (!lib) return el.remove();
            libRecent(p, id).then((items) => {
                if (!ctx.alive()) return;
                if (!items.length) return el.remove();
                clear(el).appendChild(hubRow({ title: `${lib.title} 최근 추가`, source: p.name, items: [...items].sort((a, b) => addedAt(b) - addedAt(a)),
                    more: `#/library/${p.id}/${encodeURIComponent(id)}` }));
            });
        })).catch(() => places.forEach(([, el]) => el.remove()));
    });
    const hiddenCount = providers.length - shown.length + [showCont, showRecent, showPlexRecent, showShyniRecent, showTgRecent].filter((x) => !x).length;
    page.appendChild(h('div', { class: 'home-foot' },
        h('button', { class: 'btn btn-sm', on: { click: () => homeSourcesDialog(() => window.dispatchEvent(new HashChangeEvent('hashchange'))) } },
            icon('eye'), hiddenCount ? ` 홈에 보일 소스 (${hiddenCount}개 숨김)` : ' 홈에 보일 소스')));

    const draw = ({ p, slot }, hubs) => {
        clear(slot);
        if (!hubs.length) slot.appendChild(h('div', { class: 'home-note', text: `${p.name}: 보여줄 항목이 없습니다.` }));
        hubs.filter((hub) => hub.continue).forEach((hub) => addContinue(hub.items));
        // 최근 추가: [홈에 보일 소스]에서 라이브러리를 골라 둔 소스는 그 라이브러리들의 최근 추가로, 아니면 소스가 주는 최근 추가 줄
        const libs = recentLibsOf(p);
        if (libs) {
            recentFromLibraries(p, libs).then((groups) => {
                if (ctx.alive()) groups.forEach((g) => addRecent(g.items, p.kind, g.music));
            });
        } else {
            hubs.filter((hub) => hub.recent && !hub.continue).forEach((hub) => addRecent(hub.items, p.kind, !!hub.music));
        }
        // (keepRow: 최근 추가지만 그 소스의 줄로도 그린다 - Shyni의 "최근 추가된 TV/영화" 섹션처럼)
        const rest = hubs.filter((hub) => !hub.continue && (!hub.recent || hub.keepRow));
        if (!rest.length && hubs.length) slot.classList.add('home-slot-empty');
        rest.forEach((hub) => slot.appendChild(hubRow(hub)));
    };
    const fill = async (s) => {
        const hit = HOME_CACHE.get(s.p.id);
        if (hit) {
            draw(s, hit.hubs);
            if (Date.now() - hit.at < HOME_FRESH_MS) return;
        }
        try {
            const hubs = await s.p.getHomeHubs();
            HOME_CACHE.set(s.p.id, { hubs, at: Date.now() });
            if (!ctx.alive()) return;
            draw(s, hubs);
        } catch (e) {
            if (!ctx.alive() || hit) return;   // (기억해 둔 줄이 있으면 그대로 둔다)
            clear(s.slot).appendChild(h('div', { class: 'home-note error' },
                icon('triangle-exclamation'), ` ${s.p.name}: ${e.message}`));
        }
    };
    const later = [];
    slots.forEach((s, i) => { if (i < HOME_EAGER || HOME_CACHE.has(s.p.id)) fill(s); else later.push(s); });
    if (!later.length) return;
    const io = new IntersectionObserver((entries) => {
        if (!ctx.alive()) return io.disconnect();
        for (const e of entries) {
            if (!e.isIntersecting) continue;
            io.unobserve(e.target);
            const s = later.find((x) => x.slot === e.target);
            if (s) fill(s);
        }
    }, { rootMargin: '600px' });
    later.forEach((s) => io.observe(s.slot));
    ctx.onLeave(() => io.disconnect());
}

const HOME_EAGER = 3;               // 처음에 바로 부를 소스 줄 수 (나머지는 스크롤해서 가까워지면)
const HOME_FRESH_MS = 15 * 1000;    // 기억해 둔 줄을 다시 받지 않고 쓰는 시간 (지나면 바로 그린 뒤 뒤에서 새로 - 이어보기가 늦지 않게)
const HOME_CACHE = new Map();       // 소스 id -> { hubs, at } (이 탭에서 한 번 받은 홈 줄)

function hiddenSet() { return new Set((registry.prefs && registry.prefs.home_hidden) || []); }

/** 올라온 시각 (ms) - Plex addedAt, 텔레그램 date, Shyni 등은 added */
function addedAt(it) {
    return it.added || (it.raw && (it.raw.addedAt ? it.raw.addedAt * 1000 : Date.parse(it.raw.date || '') || 0)) || 0;
}

// ----- 홈 "최근 추가"에 쓸 라이브러리 (Plex·Shyni·텔레그램 - 사람마다 서버에 저장) -----
const RECENT_KINDS = ['plex', 'shyni', 'telegram'];
const MUSIC_TYPES = new Set(['artist', 'album', 'track']);

/** 그 소스에서 고른 라이브러리 id 목록 (고른 적이 없으면 null = 소스가 주는 최근 추가 그대로) */
function recentLibsOf(p) {
    const m = (registry.prefs && registry.prefs.home_recent_libs) || {};
    return RECENT_KINDS.includes(p.kind) && p.recentOfLibrary && Array.isArray(m[p.id]) ? m[p.id] : null;
}

/** 그 소스에서 "따로 한 줄"로 볼 라이브러리 id 목록 */
function recentRowsOf(p) {
    const m = (registry.prefs && registry.prefs.home_recent_rows) || {};
    return RECENT_KINDS.includes(p.kind) && p.recentOfLibrary && Array.isArray(m[p.id]) ? m[p.id] : null;
}

const LIB_RECENT = new Map();   // "소스/라이브러리" -> { at, items } (홈을 오갈 때마다, 합친 줄과 따로 줄이 같은 라이브러리를 다시 묻지 않게)
const RECENT_FRESH_MS = 60 * 1000;

/** 그 라이브러리의 최근 추가 (1분 기억, 실패하면 빈 목록) */
function libRecent(p, id) {
    const key = `${p.id}/${id}`;
    const hit = LIB_RECENT.get(key);
    if (hit && Date.now() - hit.at < RECENT_FRESH_MS) return hit.items;
    const items = p.recentOfLibrary(id).catch((e) => {
        console.warn(`[홈] ${p.name} 라이브러리 ${id} 최근 추가:`, e.message);
        LIB_RECENT.delete(key);
        return [];
    });
    LIB_RECENT.set(key, { at: Date.now(), items });
    return items;
}

/** 고른 라이브러리들의 최근 추가를 합쳐 [{items, music}] (영상과 음악은 따로 - 음악은 합친 "새로 올라온 것"에 안 섞음) */
async function recentFromLibraries(p, libs) {
    const got = await Promise.all(libs.map((id) => libRecent(p, id)));
    const all = got.flat().sort((a, b) => addedAt(b) - addedAt(a));
    const music = all.filter((it) => MUSIC_TYPES.has(it.type));
    const video = all.filter((it) => !MUSIC_TYPES.has(it.type));
    return [{ items: video.slice(0, 40), music: false }, { items: music.slice(0, 40), music: true }].filter((g) => g.items.length);
}

// 소스가 아닌 홈의 줄 (home_hidden에 소스 id와 같이 적는다 - "@"로 시작해 소스 id와 겹치지 않음)
const ROW_CONTINUE = '@continue', ROW_RECENT = '@recent', ROW_RECENT_PLEX = '@recent-plex', ROW_RECENT_TG = '@recent-tg', ROW_RECENT_SHYNI = '@recent-shyni';
const HOME_ROWS = [[ROW_CONTINUE, '이어보기 (모든 소스를 합친 줄)'], [ROW_RECENT, '새로 올라온 것 (Plex·Shyni 최근 추가 + 텔레그램 새 영상)'],
    [ROW_RECENT_PLEX, 'Plex 최근 추가 (Plex 소스들을 합친 줄)'], [ROW_RECENT_SHYNI, 'Shyni 최근 추가 (Shyni 소스들의 최근 추가 섹션을 합친 줄)'],
    [ROW_RECENT_TG, '텔레그램 새 영상 (텔레그램 소스들을 합친 줄)']];

/** 홈에 보일 소스 고르기 (사람마다 서버에 저장 - 다른 기기에서도 같게). 숨겨도 사이드바·검색에서는 그대로 */
function homeSourcesDialog(onSaved) {
    const hidden = hiddenSet();
    const rows = HOME_ROWS.map(([id, name]) => {
        const c = h('input', { type: 'checkbox', checked: !hidden.has(id) });
        return { p: { id, name }, c, row: h('label', { class: 'check home-src-row' }, c, ` ${name}`) };
    });
    const sources = registry.providers.map((p) => {
        const c = h('input', { type: 'checkbox', checked: !hidden.has(p.id) });
        return { p, c, row: h('label', { class: 'check home-src-row' }, c, ` ${p.name}`) };
    });
    const checks = [...rows, ...sources];
    // 최근 추가에 쓸 라이브러리 (Plex·Shyni·텔레그램): 소스마다 라이브러리 목록을 받아 체크 (다 켜 두면 소스가 주는 최근 추가 그대로)
    const chosen = { ...((registry.prefs && registry.prefs.home_recent_libs) || {}) };
    const ownRows = { ...((registry.prefs && registry.prefs.home_recent_rows) || {}) };
    const libBoxes = [];   // { p, checks: [{ id, c: 합친 줄 input, r: 따로 한 줄 input, row }] } (창에 보이는 순서)
    const libArea = h('div', { class: 'home-recent-libs' });
    registry.providers.filter((p) => RECENT_KINDS.includes(p.kind) && p.recentOfLibrary).forEach((p) => {
        const box = h('div', { class: 'home-lib-box' }, h('div', { class: 'home-lib-name', text: p.name }),
            h('span', { class: 'muted', text: '라이브러리 목록을 불러오는 중...' }));
        libArea.appendChild(box);
        p.getLibraries().then((libs) => {
            clear(box).appendChild(h('div', { class: 'home-lib-name', text: p.name }));
            const sel = Array.isArray(chosen[p.id]) ? new Set(chosen[p.id].map(String)) : null;
            const own = new Set((ownRows[p.id] || []).map(String));
            const entry = { p, checks: [] };
            // 따로 한 줄로 고른 라이브러리를 저장된 순서대로 먼저, 나머지는 소스가 준 순서대로. 위·아래 버튼으로 순서를 바꾼다 (홈의 따로 한 줄 순서)
            const ownOrder = (ownRows[p.id] || []).map(String);
            const rank = (l) => { const i = ownOrder.indexOf(String(l.id)); return i < 0 ? ownOrder.length : i; };
            const ordered = libs.map((l, i) => [l, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([l]) => l);
            const move = (item, dir) => {
                const i = entry.checks.indexOf(item), j = i + dir;
                if (j < 0 || j >= entry.checks.length) return;
                const other = entry.checks[j];
                entry.checks[i] = other; entry.checks[j] = item;
                if (dir < 0) box.insertBefore(item.row, other.row); else box.insertBefore(other.row, item.row);
            };
            ordered.forEach((l) => {
                const c = h('input', { type: 'checkbox', class: 'lib-merge', checked: !sel || sel.has(String(l.id)) });
                const r = h('input', { type: 'checkbox', class: 'lib-own', checked: own.has(String(l.id)) });
                const item = { id: String(l.id), c, r, row: null };
                item.row = h('div', { class: 'home-lib-row', dataset: { lib: String(l.id) } }, h('span', { class: 'home-lib-title', text: l.title }),
                    h('label', { class: 'check', title: '"새로 올라온 것"과 소스 종류별 최근 추가 줄에 넣기' }, c, ' 합친 줄에'),
                    h('label', { class: 'check', title: '이 라이브러리만의 최근 추가 줄을 홈에 따로' }, r, ' 따로 한 줄'),
                    h('span', { class: 'home-lib-move' },
                        h('button', { type: 'button', class: 'btn btn-sm lib-up', title: '위로 (따로 한 줄 순서)', on: { click: () => move(item, -1) } }, icon('chevron-up')),
                        h('button', { type: 'button', class: 'btn btn-sm lib-down', title: '아래로 (따로 한 줄 순서)', on: { click: () => move(item, 1) } }, icon('chevron-down'))));
                entry.checks.push(item);
                box.appendChild(item.row);
            });
            if (!libs.length) box.appendChild(h('span', { class: 'muted', text: '라이브러리가 없습니다.' }));
            libBoxes.push(entry);
        }).catch((e) => { clear(box).append(h('div', { class: 'home-lib-name', text: p.name }), h('span', { class: 'muted error', text: `목록을 못 불러왔습니다: ${e.message}` })); });
    });
    const save = h('button', { class: 'btn btn-accent' }, icon('check'), ' 저장');
    const m = modal('홈에 보일 소스', h('div', { class: 'home-src-list' },
        h('p', { class: 'field-hint', text: '끈 줄은 홈에 안 보입니다 (맨 위 배너도 켜 둔 줄에서만 고름). 끈 소스는 홈에 줄이 안 생기고(요청도 안 함) 사이드바·검색에서는 그대로 쓸 수 있습니다. 홈이 가벼워집니다.' }),
        h('div', { class: 'home-src-head', text: '줄' }), ...rows.map((x) => x.row),
        h('div', { class: 'home-src-head', text: '소스' }), ...sources.map((x) => x.row),
        libArea.childNodes.length ? h('div', { class: 'home-src-head', text: '최근 추가에 쓸 라이브러리' }) : null,
        libArea.childNodes.length ? h('p', { class: 'field-hint', text: '[합친 줄에]: "새로 올라온 것"과 Plex·Shyni 최근 추가, 텔레그램 새 영상 줄에 넣을 라이브러리(텔레그램은 채널) - 모두 켜 두면 각 소스가 주는 최근 추가 그대로. [따로 한 줄]: 그 라이브러리만의 최근 추가 줄을 홈에 따로 (둘 다 켜도 됩니다). 위·아래 버튼으로 따로 한 줄이 홈에 나오는 순서를 바꿉니다.' }) : null,
        libArea.childNodes.length ? libArea : null), [save]);
    save.addEventListener('click', async () => {
        const home_hidden = checks.filter((x) => !x.c.checked).map((x) => x.p.id);
        // 모두 켠 소스는 고른 것을 지운다 (소스가 주는 최근 추가 그대로). 목록을 못 받은 소스는 전에 고른 것 그대로
        const home_recent_libs = { ...chosen }, home_recent_rows = { ...ownRows };
        for (const { p, checks: cs } of libBoxes) {
            const on = cs.filter((x) => x.c.checked).map((x) => x.id);
            if (on.length === cs.length) delete home_recent_libs[p.id]; else home_recent_libs[p.id] = on;
            const rowsOn = cs.filter((x) => x.r.checked).map((x) => x.id);   // 창에 보이는 순서 그대로 = 홈의 따로 한 줄 순서
            if (rowsOn.length) home_recent_rows[p.id] = rowsOn; else delete home_recent_rows[p.id];
        }
        try {
            await api('/api/me/prefs', { method: 'PUT', json: { home_hidden, home_recent_libs, home_recent_rows } });
            registry.prefs = { ...(registry.prefs || {}), home_hidden, home_recent_libs, home_recent_rows };
            LIB_RECENT.clear();
            m.close();
            onSaved();
        } catch (e) { toast(`저장하지 못했습니다: ${e.message}`, 'error'); }
    });
}
