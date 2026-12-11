// Plex 라이브러리: [추천] 탭(섹션 허브) / [라이브러리] 탭(정렬 가능한 포스터 격자, 스크롤하면 더 불러옴)
import { h, icon, clear, storeGet, storeSet } from '../util.js';
import { registry } from '../providers/index.js';
import { player } from '../player.js';
import { hubRow, heroCarousel, posterCard, channelCard, listItem, playlistOf, emptyState, loading } from '../cards.js';
import { getViewMode } from '../viewmode.js';

const PAGE = 60;

/** 검색을 따로 못 하는 소스: 받은 항목을 제목·부제·설명에 검색어가 들어 있는지로 거른다 (띄어 쓴 낱말은 모두 들어 있어야) */
export function localFilter(items, q) {
    const words = String(q || '').toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return items;
    return items.filter((it) => {
        const text = [it.title, it.subtitle, it.summary, it.raw && (it.raw.title || it.raw.name)].filter(Boolean).join(' ').toLowerCase();
        return words.every((w) => text.includes(w));
    });
}

export async function renderLibrary(main, [pid, libId], query, ctx) {
    const p = registry.byId(pid);
    if (!p) return main.appendChild(emptyState('circle-question', '소스를 찾을 수 없습니다'));
    if (p.kind === 'iptv') { location.hash = `#/live/${pid}`; return; }

    const libs = await p.getLibraries().catch(() => []);
    if (!ctx.alive()) return;
    const lib = libs.find((l) => l.id === libId) || { title: '라이브러리', type: 'movie' };
    if (p.prepareLibrary) await p.prepareLibrary(libId);   // (도로 CCTV: 분류 목록을 알려면 먼저 받아야 함)
    if (!ctx.alive()) return;
    // 추천 탭은 섹션 허브가 있는 소스(Plex)만
    const tab = p.getLibraryHubs ? (query.get('tab') || 'library') : 'library';

    const tabLink = (id, label) => h('a', {
        class: `tab${tab === id ? ' active' : ''}`, href: `#/library/${pid}/${libId}?tab=${id}`, text: label,
    });
    const body = h('div', { class: 'lib-body' });
    // 같은 소스의 다른 라이브러리(텔레그램 채널 등)는 위쪽 칩으로 - 사이드바에는 소스만 (메뉴 순서 바꾸기의 순서대로)
    // (사이드바에 따로 줄이 있는 라이브러리 - BookOasis 플러그인 뷰어 - 는 칩에 넣지 않고, 소스 줄의 "마지막으로 연 곳"도 되지 않게)
    if (!lib.navSeparate) storeSet(`yp_last_lib_${pid}`, libId);
    const chipLibs = lib.navSeparate ? [] : libs.filter((l) => !l.navSeparate);
    const libOrder = ((registry.prefs && registry.prefs.nav_order) || {}).libs || {};
    const rank = new Map((libOrder[pid] || []).map((k, i) => [String(k), i]));
    const chips = chipLibs.length > 1 ? h('nav', { class: 'lib-chips', 'aria-label': `${p.name} 라이브러리` },
        chipLibs.map((l, i) => [l, rank.has(String(l.id)) ? rank.get(String(l.id)) : 1e6 + i]).sort((a, b) => a[1] - b[1]).map(([l]) => h('a', {
            class: `lib-chip${l.id === libId ? ' active' : ''}`, href: `#/library/${pid}/${l.id}`, title: l.title,
        }, icon(l.icon || 'film'), h('span', { text: l.title })))) : null;
    const chipBar = chips ? chipScroller(chips) : null;
    if (chips) requestAnimationFrame(() => { const a = chips.querySelector('.active'); if (a) a.scrollIntoView({ inline: 'center', block: 'nearest' }); });
    const page = h('div', { class: 'page library' },
        h('div', { class: 'page-head' },
            // 소스 › 라이브러리 (이름이 같으면 한 번만 - 만개의레시피 등 라이브러리가 하나인 소스)
            h('h1', { style: p.color ? `--src-color: ${p.color}` : null, class: p.color ? 'has-src-color' : null },
                icon(libs.length > 1 || lib.navSeparate ? lib.icon || 'film' : p.icon || lib.icon || 'film'),
                p.name && p.name !== lib.title ? [h('span', { class: 'crumb-src', text: p.name }), h('span', { class: 'crumb-sep', text: '›' })] : null,
                h('span', { class: 'crumb-title', text: lib.title })),
            p.getLibraryHubs ? h('div', { class: 'tabs' }, tabLink('recommended', '추천'), tabLink('library', '라이브러리')) : null),
        chipBar,
        body);
    main.appendChild(page);
    // 목록이 아닌 화면을 직접 그리는 라이브러리 (BookOasis 플러그인 뷰어 등)
    if (p.renderLibraryBody && await p.renderLibraryBody(libId, body, ctx)) return;

    if (tab === 'recommended') {
        body.appendChild(loading());
        try {
            const hubs = await p.getLibraryHubs(libId);
            if (!ctx.alive()) return;
            clear(body);
            if (!hubs.length) body.appendChild(emptyState('film', '추천 항목이 없습니다'));
            hubs.forEach((hub) => body.appendChild(hubRow(hub)));
        } catch (e) {
            clear(body).appendChild(emptyState('triangle-exclamation', '불러오지 못했습니다', e.message));
        }
        return;
    }

    // 정렬/필터는 라이브러리마다 기억해둔다
    const prefKey = `yp_lib_${pid}_${libId}`;
    const pref = storeGet(prefKey, { sort: 'titleSort', unwatched: false, kind: '' });
    // 정렬: [값, 이름, 기본 방향('asc'|'desc' - 있으면 Plex처럼 같은 항목을 다시 눌러 방향을 뒤집는다)]
    const sortOpts = p.librarySorts(libId, lib);
    const sortDirs = new Map(sortOpts.filter((o) => o[2]).map((o) => [o[0], o[2]]));
    const sortSel = h('select', { class: 'select hidden' },
        sortOpts.map(([v, label]) => h('option', { value: v, text: label, selected: v === pref.sort })));
    let sortDir = pref.dir || sortDirs.get(sortSel.value) || '';
    const sortValue = () => (sortDirs.has(sortSel.value) ? `${sortSel.value}:${sortDir || sortDirs.get(sortSel.value)}` : sortSel.value);
    const unwatchedChk = h('input', { type: 'checkbox', checked: !!pref.unwatched });
    // 텔레그램: 영상/사진 골라 보기 (관리자가 "영상만/사진만"으로 정한 채널은 없음)
    const kindOpts = p.libraryKinds ? p.libraryKinds(libId) : null;
    const kindSel = kindOpts ? h('select', { class: 'select' },
        kindOpts.map(([v, label]) => h('option', { value: v, text: label,
            selected: v === (pref.kind || (p.libraryKindDefault ? p.libraryKindDefault(libId) : '')) }))) : null;
    // 분류를 위쪽 단추 줄로 보여 주는 소스 (공중파 라디오의 지역): 단추가 위 select의 값을 바꾼다
    const kindChips = kindSel && p.libraryKindStyle && p.libraryKindStyle(libId) === 'chips' ? h('div', { class: 'kind-chips', role: 'tablist' }) : null;
    const drawChips = () => {
        if (!kindChips) return;
        clear(kindChips);
        kindOpts.forEach(([v, label]) => kindChips.appendChild(h('button', {
            class: `chip${v === kindSel.value ? ' active' : ''}`, type: 'button', role: 'tab', 'aria-selected': String(v === kindSel.value), text: label,
            on: { click: () => { if (kindSel.value === v) return; kindSel.value = v; drawChips(); kindSel.dispatchEvent(new Event('change')); } },
        })));
    };
    drawChips();
    // 소스 안에서 찾기 (만개의레시피 등 - 소스가 librarySearchHint를 주면 검색창). 검색어는 주소(?q=)에도 남겨 뒤로 가기로 돌아와도 그대로
    // 검색을 따로 못 하는 소스(라디오·CCTV·팟캐스트·브런치 등)도 받은 목록을 제목으로 걸러 찾는다 (localFilter)
    const ownSearch = !!p.librarySearchHint;
    const searchHint = (ownSearch && p.librarySearchHint(libId)) || '이 라이브러리에서 찾기 (제목)';
    const searchBox = searchHint ? h('input', {
        type: 'search', class: 'input lib-search', placeholder: searchHint, value: query.get('q') || '', enterkeyhint: 'search',
    }) : null;
    const countEl = h('span', { class: 'lib-count' });
    // 고르기 귀찮을 때: 이 라이브러리(채널)에서 아무거나 틀고, 끝나면 또 아무거나 (Plex는 [안 본 것만]을 따름)
    const randomBtn = p.randomPick && (!p.canRandom || p.canRandom(libId)) ? h('button', {
        class: 'btn', title: '이 라이브러리에서 아무거나 골라 계속 재생',
        on: { click: () => player.playRandom((exclude) => p.randomPick(libId, { unwatched: unwatchedChk.checked, exclude }), lib.title) },
    }, icon('shuffle'), ' 랜덤 재생') : null;
    const gridClass = `grid${lib.type === 'artist' || String(lib.type).startsWith('podcast') ? ' grid-square' : ''}${lib.type === 'telegram' ? ' grid-wide' : ''}${lib.type === 'radio' || lib.type === 'cctv' ? ' grid-channels' : ''}`;
    const grid = h('div', { class: gridClass });
    const sentinel = h('div', { class: 'sentinel' });
    // 보기 방식 (위쪽 [보기] 메뉴): 그리드 / 세부 / 테이블 (라디오 방송국도 - 테이블은 분류·LIVE 칸)
    let loaded = [];
    let mode = 'grid';
    const tableHead = () => h('div', { class: 'table-row table-head', role: 'row' },
        h('span'), h('span', { text: { radio: '방송국', cctv: 'CCTV' }[lib.type] || '제목' }),
        h('span', { class: 'table-cell', text: lib.type === 'radio' || lib.type === 'cctv' ? '분류' : '연도·날짜' }),
        h('span', { class: 'table-cell', text: lib.type === 'radio' || lib.type === 'cctv' ? '' : '길이' }), h('span', { text: '상태' }));
    const setMode = () => {
        mode = getViewMode();
        grid.className = mode === 'grid' ? gridClass : (mode === 'detail' ? 'item-list' : 'item-table');
    };
    const draw = (items) => {
        const playlist = playlistOf(loaded);
        for (const it of items) {
            if (mode === 'table' && !grid.firstChild) grid.appendChild(tableHead());
            grid.appendChild(mode !== 'grid' ? listItem(it, mode, playlist) : it.type === 'channel' ? channelCard(it, playlist) : posterCard(it));
        }
    };
    setMode();
    const onView = () => {
        setMode();
        clear(grid);
        draw(loaded);
        if (!loaded.length && start >= total) grid.appendChild(emptyState('film', '항목이 없습니다'));
    };
    window.addEventListener('yp-view', onView);
    ctx.onLeave(() => window.removeEventListener('yp-view', onView));
    // (append는 null을 "null" 글자로 넣는다 - 단추 줄이 없는 소스는 빼고)
    // Plex처럼 왼쪽에 [분류 ▾] [안 본 것 ▾] [정렬 ▴] [개수] - 오른쪽에 검색·랜덤·소스 단추
    const watchedLabel = p.kind === 'podcast' ? '안 들은 것' : '안 본 것';
    const watchMenu = p.kind === 'plex' || p.kind === 'podcast' ? libMenu(
        () => (unwatchedChk.checked ? watchedLabel : '전체'),
        () => [['all', '전체', !unwatchedChk.checked], ['unwatched', watchedLabel, unwatchedChk.checked]],
        (v) => { unwatchedChk.checked = v === 'unwatched'; unwatchedChk.dispatchEvent(new Event('change')); }) : null;
    const kindMenu = kindSel && !kindChips ? libMenu(
        () => (kindSel.selectedOptions[0] || {}).text || '',
        () => [...kindSel.options].map((o) => [o.value, o.text, o.value === kindSel.value]),
        (v) => { if (kindSel.disabled || kindSel.value === v) return; kindSel.value = v; kindSel.dispatchEvent(new Event('change')); }) : null;
    const sortMenu = sortSel.options.length > 1 ? libMenu(
        () => `${(sortSel.selectedOptions[0] || {}).text || ''}${sortDirs.has(sortSel.value) ? '별로' : ''}`,
        () => [...sortSel.options].map((o) => [o.value, o.text, o.value === sortSel.value,
            o.value === sortSel.value && sortDirs.has(o.value) ? (sortDir === 'asc' ? 'arrow-up' : 'arrow-down') : '']),
        (v) => {
            if (v === sortSel.value) {
                if (!sortDirs.has(v)) return;
                sortDir = sortDir === 'asc' ? 'desc' : 'asc';   // 같은 항목을 다시 누르면 방향을 뒤집는다 (Plex처럼)
            } else {
                sortSel.value = v;
                sortDir = sortDirs.get(v) || '';
            }
            sortSel.dispatchEvent(new Event('change'));
        }, () => (sortDirs.has(sortSel.value) ? (sortDir === 'asc' ? 'caret-up' : 'caret-down') : 'caret-down')) : null;
    // 영화·TV 라이브러리 위쪽: 최근 추가된 작품을 큰 배경 그림으로 넘겨 보기 (소스 설정 "배경 그림 배너"로 끔 - Plex·Shyni)
    const heroSlot = h('div', { class: 'lib-hero' });
    const recentSort = p.hero && (lib.type === 'movie' || lib.type === 'show') ? sortOpts.find((o) => o[0] === 'addedAt' || o[0] === 'added') : null;
    if (recentSort) {
        p.getLibraryItems(libId, { start: 0, size: 24, sort: recentSort[2] ? `${recentSort[0]}:${recentSort[2]}` : recentSort[0], kind: kindSel ? kindSel.value : '' })
            .then((res) => {
                if (!ctx.alive()) return;
                // 배경 그림(넓은 그림)이 있는 것을 먼저 - 셋도 안 되면 포스터만 있는 것도 (흐린 배경 + 포스터로 그려짐)
                const arts = res.items.filter((it) => it.heroArt || (it.wideThumb && it.wideThumb !== it.thumb));
                const pick = (arts.length >= 3 ? arts : res.items.filter((it) => it.wideThumb || it.thumb)).slice(0, 6);
                if (pick.length) heroSlot.appendChild(heroCarousel(pick, '새로 올라옴'));
            })
            .catch(() => { /* 배너는 없어도 된다 */ });
        // 찾는 중에는 배너를 접는다 (찾은 것이 바로 보이게)
        if (searchBox) {
            const fold = () => { heroSlot.hidden = !!searchBox.value.trim(); };
            searchBox.addEventListener('input', fold);
            fold();
        }
    }
    body.append(heroSlot, ...[kindChips].filter(Boolean),
        h('div', { class: 'toolbar lib-toolbar' },
            h('div', { class: 'lib-filters' }, kindMenu, watchMenu, sortMenu, countEl),
            searchBox,
            randomBtn,
            // 소스가 내는 단추 (공중파 라디오의 [편집] 등) - 누른 뒤 목록을 다시 그리게 reset을 넘긴다
            ...(p.libraryTools ? p.libraryTools(libId, () => reset()) : [])),
        grid, sentinel);
    const redrawMenus = () => [kindMenu, watchMenu, sortMenu].forEach((m) => m && m.redraw());

    let start = 0, total = Infinity, busy = false, gen = 0;
    const loadMore = async () => {
        if (busy || start >= total || !ctx.alive()) return;
        busy = true;
        const myGen = gen;
        try {
            const q = searchBox ? searchBox.value.trim() : '';
            const res = await p.getLibraryItems(libId, {
                start, size: PAGE, sort: sortValue(), unwatched: unwatchedChk.checked, kind: kindSel ? kindSel.value : '',
                q, search: q,
            });
            if (q && !ownSearch) {   // 다음 쪽 위치는 거르기 전 개수로 (걸러서 0개여도 다음 쪽으로 넘어가게)
                if (res.nextStart == null) res.nextStart = start + res.items.length;
                res.items = localFilter(res.items, q);
                res.count = res.shown = loaded.length + res.items.length;   // 찾은 수 (아직 다 안 봤으면 "N+")
                res.approx = res.nextStart < res.total;
            }
            if (myGen !== gen || !ctx.alive()) return;
            total = res.total;
            // nextStart: 다음 쪽을 어디서부터 (텔레그램 - 나눠 올린 조각을 한 카드로 합쳐 카드 수보다 앞으로 더 간다)
            const nextStart = res.nextStart != null ? res.nextStart : start + res.items.length;
            const moved = nextStart > start;
            start = nextStart;
            if (!res.items.length && (!moved || res.nextStart == null)) total = start;
            // 텔레그램처럼 오래된 쪽을 아직 다 훑지 않은 소스는 "지금까지 찾은 수+"로
            countEl.textContent = res.approx ? `${(res.shown || 0).toLocaleString()}+` : (res.count != null ? res.count : total).toLocaleString();
            // 라디오 방송국처럼 채널이면 채널 카드 (누르면 바로 재생, 위/아래로 다른 방송국)
            loaded = loaded.concat(res.items);
            draw(res.items);
            if (!loaded.length && start >= total) grid.appendChild(searchBox && searchBox.value.trim()
                ? emptyState('magnifying-glass', `"${searchBox.value.trim()}" 검색 결과가 없습니다`) : emptyState('film', '항목이 없습니다'));
        } catch (e) {
            if (myGen === gen) grid.appendChild(emptyState('triangle-exclamation', '불러오지 못했습니다', e.message));
            total = start;
        } finally {
            busy = false;
        }
        // 화면이 아직 안 찼으면 계속
        if (myGen === gen && sentinel.getBoundingClientRect().top < window.innerHeight + 400) loadMore();
    };
    const reset = () => {
        storeSet(prefKey, { sort: sortSel.value, dir: sortDir, unwatched: unwatchedChk.checked, kind: kindSel ? kindSel.value : '' });
        redrawMenus();
        gen++; start = 0; total = Infinity; busy = false; loaded = [];
        clear(grid);
        loadMore();
    };
    sortSel.addEventListener('change', reset);
    unwatchedChk.addEventListener('change', reset);
    if (kindSel) kindSel.addEventListener('change', reset);
    if (searchBox) {
        // 글자를 칠 때마다가 아니라 잠깐 멈추거나 Enter를 누르면 (원본 사이트에 매번 묻지 않게)
        let timer = 0, last = searchBox.value.trim();
        if (kindSel) kindSel.disabled = !!last && ownSearch;   // 소스가 찾을 때는 분류를 쓰지 않는다 (받은 목록을 거를 때는 그 분류 안에서)
        const go = () => {
            clearTimeout(timer);
            const q = searchBox.value.trim();
            if (q === last) return;
            last = q;
            if (kindSel) kindSel.disabled = !!q && ownSearch;
            if (kindChips) kindChips.classList.toggle('disabled', !!q && ownSearch);
            if (kindMenu) kindMenu.classList.toggle('disabled', !!q && ownSearch);
            const params = new URLSearchParams(query);
            if (q) params.set('q', q); else params.delete('q');
            const qs = params.toString();
            history.replaceState(null, '', `#/library/${pid}/${libId}${qs ? `?${qs}` : ''}`);
            reset();
        };
        searchBox.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(go, 600); });
        searchBox.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); go(); } });
        searchBox.addEventListener('search', go);   // (검색창의 지우기 ×)
        ctx.onLeave(() => clearTimeout(timer));
    }

    const io = new IntersectionObserver((entries) => {
        if (!ctx.alive()) return io.disconnect();
        if (entries.some((e) => e.isIntersecting)) loadMore();
    }, { rootMargin: '600px' });
    io.observe(sentinel);
    ctx.onLeave(() => io.disconnect());
    loadMore();
}

/**
 * Plex처럼 생긴 메뉴 단추: "이름 ▾"를 누르면 아래로 항목 목록 (고른 것은 강조, 정렬은 방향 화살표).
 * label(): 단추 글자, items(): [[값, 이름, 고름?, 화살표 아이콘]], pick(값), caret(): 단추 옆 아이콘 이름
 */
function libMenu(label, items, pick, caret = () => 'caret-down') {
    const text = h('span');
    const car = h('i');
    const btn = h('button', { type: 'button', class: 'lib-menu-btn', 'aria-haspopup': 'menu' }, text, car);
    const menu = h('div', { class: 'view-menu lib-menu hidden', role: 'menu' });
    const box = h('div', { class: 'lib-menu-box' }, btn, menu);
    const close = () => menu.classList.add('hidden');
    const draw = () => {
        text.textContent = label();
        car.className = `fa-solid fa-${caret()} lib-menu-caret`;
        menu.replaceChildren(...items().map(([v, name, on, arrow]) => h('button', {
            type: 'button', class: `view-item${on ? ' active' : ''}`, role: 'menuitemradio', 'aria-checked': String(!!on),
            on: { click: (e) => { e.stopPropagation(); close(); pick(v); draw(); } },
        }, h('span', { class: 'lib-menu-name', text: name }), arrow ? icon(arrow) : null)));
    };
    btn.addEventListener('click', (e) => {
        e.stopPropagation();
        if (box.classList.contains('disabled')) return;
        const opening = menu.classList.contains('hidden');
        document.querySelectorAll('.lib-menu-box .view-menu').forEach((m) => m.classList.add('hidden'));
        if (opening) { draw(); menu.classList.remove('hidden'); }
    });
    const outside = (e) => {
        if (!box.isConnected) { document.removeEventListener('click', outside); document.removeEventListener('keydown', esc); return; }
        if (!box.contains(e.target)) close();
    };
    const esc = (e) => { if (e.key === 'Escape') close(); };
    document.addEventListener('click', outside);
    document.addEventListener('keydown', esc);
    box.redraw = draw;
    draw();
    return box;
}


/**
 * 라이브러리 칩 줄이 넘치면 양옆에 < > 단추 (누르면 한 화면씩 넘김, 끝이면 숨김).
 * 키보드: 칩에서 ←/→ 로 이전·다음 칩으로 (Home/End 처음·끝, Enter로 열기). 마우스 휠(세로)도 옆으로 넘긴다.
 */
function chipScroller(chips) {
    const scroll = (dir) => chips.scrollBy({ left: dir * Math.max(200, chips.clientWidth * 0.7), behavior: 'smooth' });
    const left = h('button', { class: 'lib-chips-arrow left', type: 'button', title: '이전 라이브러리들', 'aria-label': '왼쪽으로 넘기기',
        on: { click: () => scroll(-1) } }, icon('chevron-left'));
    const right = h('button', { class: 'lib-chips-arrow right', type: 'button', title: '다음 라이브러리들', 'aria-label': '오른쪽으로 넘기기',
        on: { click: () => scroll(1) } }, icon('chevron-right'));
    const wrap = h('div', { class: 'lib-chips-wrap' }, left, chips, right);
    const update = () => {
        const max = chips.scrollWidth - chips.clientWidth;
        wrap.classList.toggle('can-left', chips.scrollLeft > 2);
        wrap.classList.toggle('can-right', chips.scrollLeft < max - 2);
    };
    chips.addEventListener('scroll', update, { passive: true });
    window.addEventListener('resize', update);
    const ro = new ResizeObserver(update);   // (칩 줄과 칩마다 - 글꼴이 늦게 와서 칩이 넓어져도)
    ro.observe(chips);
    chips.querySelectorAll('.lib-chip').forEach((c) => ro.observe(c));
    requestAnimationFrame(update);
    chips.addEventListener('wheel', (e) => {
        if (Math.abs(e.deltaY) <= Math.abs(e.deltaX) || chips.scrollWidth <= chips.clientWidth) return;
        e.preventDefault();
        chips.scrollBy({ left: e.deltaY });
    }, { passive: false });
    chips.addEventListener('keydown', (e) => {
        if (document.body.classList.contains('tv-mode')) return;   // (TV 모드는 tvnav.js가 방향키로 칸을 옮긴다)
        const all = [...chips.querySelectorAll('.lib-chip')];
        const i = all.indexOf(document.activeElement);
        if (i < 0) return;
        const to = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: all.length - 1 }[e.key];
        if (to === undefined || !all[to]) return;
        e.preventDefault();
        all[to].focus();
        all[to].scrollIntoView({ inline: 'nearest', block: 'nearest', behavior: 'smooth' });
    });
    return wrap;
}

