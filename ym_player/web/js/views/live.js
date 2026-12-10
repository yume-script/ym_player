// 라이브 TV. 두 가지 보기 (이 브라우저에 기억 - yp_live_view):
//  - 'tv'(기본): 왼쪽 채널 목록(번호·로고·이름·지금 방송·진행 막대·즐겨찾기·출처 고르기) + 오른쪽 영상 (재생기를 그 칸에 넣는다).
//    영상 아래에는 지금 트는 채널의 편성 (지금 방송부터 시간 순서로 카드)
//    좁은 화면에서는 틀고 있으면 영상만 (채널은 재생기의 [채널 목록]·위아래 키로, 끄면 다시 목록)
//  - 'guide': 편성표 (Plex Live TV 가이드처럼) - 왼쪽 채널 열 + 가로 시간축 위에 방송 칸
// 채널이 수천 개인 공개 재생목록도 있어서 줄은 80개씩 스크롤할 때 이어 붙인다.
import { h, icon, clear, fmtHM, normalizeName, debounce, toast, storeGet, storeSet, modal } from '../util.js';
import { registry } from '../providers/index.js';
import { player } from '../player.js';
import { channelHealth, isFavorite, toggleFavorite, channelSources, pickedSource, setPickedSource } from '../providers/iptv.js';
import { emptyState, loading } from '../cards.js';
import { iptvM3uDialog } from '../extapp.js';
import { DVR_BACK_KEY, canRecord, dvrCached, loadDvr, onDvrChange, programDialog, recMark } from '../dvr.js';

const PX_PER_MIN = 6;
const SLOT_MIN = 30;
const HOURS = 8;
const BATCH = 80;

/** 채널 칸 아랫줄: (소스가 여럿이면 소스 이름 ·) 지금 쓰는 주소가 온 곳 (alive · 내장 KBS · 멀티캐스트 · 파일 이름…) + 예비 주소 수 */
function viaLine(provider, channel, showProvider, onPick) {
    const all = channelSources(channel);
    const alts = all.length - 1;
    const pick = pickedSource(channel);
    const cur = pick ? all.find((x) => x.url === pick) : all[0];
    const via = cur.via || '';
    if (!showProvider && !via && !alts) return null;
    const title = [via && `재생 주소: ${via}${pick ? ' (직접 고름)' : ''}`,
        ...all.filter((x) => x !== cur).map((a, i) => `예비 ${i + 1}: ${a.via || hostOf(a.url)}`),
        alts ? '\n눌러서 재생할 출처 고르기' : ''].filter(Boolean).join('\n');
    const parts = [
        showProvider ? `${provider.name}${via ? ' · ' : ''}` : '',
        via ? h('span', { class: `via-tag${via.startsWith('내장') ? ' builtin' : ''}${pick ? ' picked' : ''}`, text: via }) : null,
        alts ? h('span', { class: 'via-alts' }, ` +${alts} `, icon('caret-down')) : null];
    if (!alts) return h('span', { class: 'guide-via muted', title }, ...parts);
    return h('button', { class: 'guide-via via-pick muted', type: 'button', title,
        on: { click: (e) => { e.stopPropagation(); onPick(); } } }, ...parts);
}

/** 주소의 서버 이름만 (토큰·apikey가 붙은 주소를 그대로 보이지 않게) */
/** [VLC용 M3U] - 소스가 여럿이면 고르고 (extapp.js) */
function vlcButton(providers, cls) {
    const pick = () => {
        if (providers.length === 1) return iptvM3uDialog(providers[0]);
        const dlg = modal('VLC용 M3U - 소스 고르기', h('div', { class: 'src-pick-list' }, providers.map((p) => h('button', {
            class: 'src-pick', on: { click: () => { dlg.close(); iptvM3uDialog(p); } } }, icon('tower-broadcast'), h('b', { text: p.name })))));
        return dlg;
    };
    return h('button', { class: `${cls} ext-m3u`, title: 'VLC·IPTV 앱에서 여는 채널 목록(M3U) 받기', on: { click: pick } }, icon('list'), ' VLC');
}

/** [녹화] - 녹화 목록(#/dvr)으로. 녹화 중인 게 있으면 개수를 붙인다. 돌아올 곳으로 지금 화면을 기억해 둔다 */
function dvrButton(cls, ctx) {
    const badge = h('span', { class: 'dvr-count' });
    const paint = () => {
        const n = ((dvrCached() || {}).recs || []).filter((r) => r.status === 'recording').length;
        badge.textContent = n ? `● ${n}` : '';
        badge.hidden = !n;
    };
    paint();
    ctx.onLeave(onDvrChange(paint));
    return h('a', { class: `${cls} dvr-link`, href: '#/dvr', title: '녹화 중 / 예약 / 녹화한 것 / 매회 녹화',
        on: { click: () => { try { sessionStorage.setItem(DVR_BACK_KEY, location.hash); } catch (e) { /* 없어도 됨 */ } } } },
    icon('circle-dot'), ' 녹화', badge);
}

function hostOf(url) {
    if (String(url || '').startsWith('/')) return '이 서버';
    try { return new URL(url).host || url; } catch (e) { return String(url || '').split('?')[0]; }
}

/** 채널의 출처(재생 주소) 고르기 - 고르면 바로 그 출처로 틀고, 이 채널은 다음에도 그 출처부터 */
function chooseSource(provider, channel, playlist, refresh) {
    const all = channelSources(channel);
    const cur = pickedSource(channel) || all[0].url;
    let dlg = null;
    const pickOne = (s, i) => {
        setPickedSource(channel, i === 0 ? '' : s.url);
        dlg.close();
        refresh();
        player.playChannel(provider, channel, playlist);
    };
    const list = h('div', { class: 'src-pick-list' }, ...all.map((s, i) => h('button', {
        class: `src-pick${s.url === cur ? ' on' : ''}`, type: 'button', on: { click: () => pickOne(s, i) } },
        icon(s.url === cur ? 'circle-dot' : 'circle'),
        h('span', { class: `via-tag${String(s.via || '').startsWith('내장') ? ' builtin' : ''}`, text: s.via || '출처 모름' }),
        h('span', { class: 'muted src-pick-host', text: hostOf(s.url) }),
        i === 0 ? h('span', { class: 'muted src-pick-note', text: '기본 (출처 우선순위)' }) : null)));
    dlg = modal(`${channel.name} - 재생할 출처`, h('div', {},
        h('p', { class: 'muted', text: '고른 출처로 바로 틉니다. 이 채널은 다음에도 그 출처부터 쓰고, 안 나오면 다른 출처로 넘어갑니다. [기본]을 고르면 설정의 출처 우선순위대로.' }),
        list));
}

export async function renderLive(main, [onlyPid], _query, ctx) {
    const providers = registry.ofKind('iptv').filter((p) => !onlyPid || p.id === onlyPid);
    if (!providers.length) {
        main.appendChild(emptyState('tower-broadcast', 'IPTV 소스가 없습니다', 'M3U 재생목록을 추가하면 편성표가 보입니다.',
            h('a', { class: 'btn btn-accent', href: '#/settings' }, icon('plus'), ' 소스 추가')));
        return;
    }
    main.appendChild(loading('채널 목록을 불러오는 중...'));

    // 1) 채널 목록
    const all = [];
    const results = await Promise.allSettled(providers.map((p) => p.loadChannels()));
    if (!ctx.alive()) return;
    results.forEach((r, i) => {
        if (r.status === 'fulfilled') r.value.forEach((channel) => all.push({ provider: providers[i], channel }));
        else toast(`${providers[i].name}: ${r.reason.message}`, 'error', 6000);
    });
    clear(main);
    if (!all.length) {
        main.appendChild(emptyState('tower-broadcast', '채널이 없습니다', 'M3U 주소가 맞는지 설정에서 확인해 주세요.'));
        return;
    }

    // 2) 시간축: 지금이 들어있는 30분 칸 하나 전부터 HOURS시간
    const now = Date.now() / 1000;
    const t0 = Math.floor(now / (SLOT_MIN * 60)) * SLOT_MIN * 60 - SLOT_MIN * 60;
    const t1 = t0 + HOURS * 3600;
    const width = ((t1 - t0) / 60) * PX_PER_MIN;
    // 채널 열 너비는 CSS(--guide-ch-w, 좁은 화면에선 더 좁음)와 맞춘다
    const chW = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--guide-ch-w'), 10) || 220;
    const x = (t) => ((Math.min(Math.max(t, t0), t1) - t0) / 60) * PX_PER_MIN;

    // 3) 필터
    const pref = storeGet('yp_live_filter', { group: '', favOnly: false, hideOffline: false });
    const groups = [...new Set(all.map((c) => c.channel.group).filter(Boolean))].sort();
    const groupSel = h('select', { class: 'select' },
        h('option', { value: '', text: `전체 그룹 (${groups.length})` }),
        groups.map((g) => h('option', { value: g, text: g, selected: g === pref.group })));
    const searchIn = h('input', { class: 'input', type: 'search', placeholder: '채널 / 프로그램 찾기' });
    const favChk = h('input', { type: 'checkbox', checked: !!pref.favOnly });
    const offChk = h('input', { type: 'checkbox', checked: !!pref.hideOffline });
    const countEl = h('span', { class: 'muted' });
    const epgEl = h('span', { class: 'muted' }, icon('circle-notch', 'fa-spin'), ' 편성표 불러오는 중');
    const reload = () => { providers.forEach((p) => p.loadChannels(true)); ctx.rerender(); };
    const setView = (v) => { storeSet('yp_live_view', v); ctx.rerender(); };
    if (storeGet('yp_live_view', 'tv') !== 'guide') {
        return renderTv(main, { all, providers, onlyPid, ctx, pref, groupSel, searchIn, favChk, offChk, countEl, epgEl, reload, setView });
    }

    const ticks = [];
    for (let t = t0; t < t1; t += SLOT_MIN * 60) {
        ticks.push(h('div', { class: 'guide-tick', style: { left: `${x(t)}px`, width: `${SLOT_MIN * PX_PER_MIN}px` }, text: fmtHM(t) }));
    }
    const nowLine = h('div', { class: 'guide-now' });
    const rowsEl = h('div', { class: 'guide-rows' });
    const sentinel = h('div', { class: 'sentinel' });
    const scroller = h('div', { class: 'guide-scroll' },
        h('div', { class: 'guide-inner', style: { width: `${width + chW}px` } },
            h('div', { class: 'guide-header' },
                h('div', { class: 'guide-corner', text: '채널' }),
                h('div', { class: 'guide-ticks', style: { width: `${width}px` } }, ticks)),
            h('div', { class: 'guide-body' }, rowsEl, nowLine),
            sentinel));

    main.appendChild(h('div', { class: 'page live' },
        h('div', { class: 'page-head' },
            h('h1', {}, icon('tower-broadcast'), onlyPid ? ` ${providers[0].name}` : ' 라이브 TV'),
            h('div', { class: 'toolbar' },
                searchIn, groupSel,
                h('label', { class: 'check' }, favChk, ' ⭐ 즐겨찾기만'),
                h('label', { class: 'check' }, offChk, ' 안 나온 채널 숨기기'),
                h('button', { class: 'btn', title: '채널 목록 + 영상으로 보기', on: { click: () => setView('tv') } }, icon('table-columns'), ' 채널 + 영상'),
                h('button', { class: 'btn', title: '재생목록/편성표 다시 받기', on: { click: reload } }, icon('rotate-right')),
                dvrButton('btn', ctx),
                vlcButton(providers, 'btn'),
                countEl, epgEl)),
        scroller));

    // 4) 줄 그리기
    let filtered = [];
    let drawn = 0;

    const filter = () => {
        const q = normalizeName(searchIn.value);
        filtered = all.filter(({ provider, channel }) => {
            if (groupSel.value && channel.group !== groupSel.value) return false;
            if (favChk.checked && !isFavorite(channel)) return false;
            if (offChk.checked && channelHealth.get(channel.id) === 'offline') return false;
            if (!q) return true;
            if (normalizeName(channel.name).includes(q)) return true;
            const cur = provider.nowNext(channel).cur;
            return cur && normalizeName(cur[2]).includes(q);
        });
        // 즐겨찾기를 맨 위로 (나머지는 재생목록 순서 그대로)
        filtered.sort((a, b) => Number(isFavorite(b.channel)) - Number(isFavorite(a.channel)));
        countEl.textContent = `채널 ${filtered.length.toLocaleString()}개`;
        storeSet('yp_live_filter', { group: groupSel.value, favOnly: favChk.checked, hideOffline: offChk.checked });
        clear(rowsEl);
        drawn = 0;
        drawMore();
    };

    const progsFor = (provider, channel) => {
        const box = h('div', { class: 'guide-progs', style: { width: `${width}px` } });
        const list = provider.programmesFor(channel).filter((pg) => pg[0] < t1 && (pg[1] || pg[0] + 3600) > t0);
        if (!list.length) {
            box.appendChild(h('div', { class: 'guide-prog empty', style: { left: '0', width: `${width}px` }, text: channel.name }));
            return box;
        }
        for (const pg of list) {
            const [start, stopRaw, title, desc, cat] = pg;
            const stop = stopRaw || start + 3600;
            const left = x(start), w = Math.max(2, x(stop) - left);
            const isNow = start <= now && stop > now;
            const past = stop <= now;
            // 앞으로 할 프로그램을 누르면 (관리자) 녹화 예약 창 - 지금 방송은 누르면 채널을 튼다 (녹화는 재생기의 녹화 단추)
            const recEl = recMark(provider, channel, start);
            box.appendChild(h('div', {
                class: `guide-prog${isNow ? ' now' : ''}${past ? ' past' : ''}${recEl ? ' has-rec' : ''}`,
                style: { left: `${left}px`, width: `${w}px` },
                title: `${fmtHM(start)} ~ ${fmtHM(stop)}  ${title}${cat ? ` [${cat}]` : ''}${desc ? `\n\n${desc}` : ''}${!isNow && !past && canRecord() ? '\n\n누르면 녹화 예약' : ''}`,
                on: !isNow && !past && (canRecord() || recEl) ? { click: (e) => { e.stopPropagation(); programDialog(provider, channel, pg, null); } } : {},
            }, h('b', {}, recEl, title), h('span', { text: `${fmtHM(start)} ~ ${fmtHM(stop)}` })));
        }
        return box;
    };

    const rowFor = ({ provider, channel }) => {
        const fav = isFavorite(channel);
        const star = h('button', { class: `star${fav ? ' on' : ''}`, title: '즐겨찾기' }, icon('star'));
        star.addEventListener('click', (e) => {
            e.stopPropagation();
            const on = toggleFavorite(channel);
            star.classList.toggle('on', on);
        });
        const logo = channel.logo
            ? h('img', { src: channel.logo, alt: '', loading: 'lazy', on: { error: (e) => { e.target.replaceWith(icon('tv')); } } })
            : icon('tv');
        const play = () => player.playChannel(provider, channel, filtered);
        let viaEl = null;
        const refreshVia = () => { const n = viaLine(provider, channel, providers.length > 1, pickIt); if (viaEl && n) viaEl.replaceWith(n); viaEl = n; };
        const pickIt = () => chooseSource(provider, channel, filtered, refreshVia);
        refreshVia();
        const offline = channelHealth.get(channel.id) === 'offline';
        return h('div', { class: `guide-row${offline ? ' offline' : ''}`, on: { click: play } },
            h('div', { class: 'guide-ch', title: `${channel.name}${channel.group ? ` · ${channel.group}` : ''}` },
                h('div', { class: 'ch-logo' }, logo),
                h('div', { class: 'guide-ch-name' },
                    channel.chno ? h('span', { class: 'chno', text: channel.chno }) : null,
                    h('b', { text: channel.name }),
                    channel.drm ? h('span', { class: 'ch-drm', title: 'DRM(복제 방지) 채널 - 누르면 웨이브에서 엽니다' }, icon('lock')) : null,
                    channel.web_only ? h('span', { class: 'ch-drm', title: `누르면 ${channel.group || '그 서비스'} 사이트에서 엽니다` }, icon('arrow-up-right-from-square')) : null,
                    viaEl),
                star),
            progsFor(provider, channel));
    };

    const drawMore = () => {
        const frag = document.createDocumentFragment();
        const end = Math.min(filtered.length, drawn + BATCH);
        for (let i = drawn; i < end; i++) frag.appendChild(rowFor(filtered[i]));
        rowsEl.appendChild(frag);
        drawn = end;
    };

    const placeNow = () => { nowLine.style.left = `${chW + x(Date.now() / 1000)}px`; };
    placeNow();
    const timer = setInterval(placeNow, 30000);

    const io = new IntersectionObserver((entries) => {
        if (entries.some((e) => e.isIntersecting) && drawn < filtered.length) drawMore();
    }, { root: scroller, rootMargin: '800px' });
    io.observe(sentinel);
    ctx.onLeave(() => { io.disconnect(); clearInterval(timer); });

    searchIn.addEventListener('input', debounce(filter, 200));
    [groupSel, favChk, offChk].forEach((el) => el.addEventListener('change', filter));
    filter();

    // 5) 편성표는 뒤에서 받아서 오면 다시 그린다
    const epgs = await Promise.all(providers.map((p) => p.loadEpg()));
    if (!ctx.alive()) return;
    const okCount = epgs.filter(Boolean).length;
    const wanted = providers.filter((p) => p.hasEpg).length;
    clear(epgEl).append(wanted ? `편성표 ${okCount}/${wanted}개 적용` : '편성표 없음');
    if (okCount) filter();
    // 녹화 예약 표시 (● 녹화 중 / ◷ 예약) - 예약을 바꾸면 다시 그린다
    ctx.onLeave(onDvrChange(() => { if (ctx.alive()) filter(); }));
    loadDvr().catch(() => {});
}

/** 지금 방송 [시작, 끝, 제목] 과 진행 비율(0~1) */
function nowOf(provider, channel, now) {
    const cur = provider.nowNext(channel).cur;
    if (!cur) return { cur: null, pct: 0 };
    const stop = cur[1] || cur[0] + 3600;
    return { cur, pct: Math.min(1, Math.max(0, (now - cur[0]) / Math.max(60, stop - cur[0]))) };
}

/** 남은 시간 → "5분 후" / "1시간 20분 후" */
function untilText(sec) {
    const m = Math.max(1, Math.round(sec / 60));
    if (m < 60) return `${m}분 후`;
    return `${Math.floor(m / 60)}시간${m % 60 ? ` ${m % 60}분` : ''} 후`;
}

/** 오늘이 아니면 "내일" / "12/10(수)" */
function dayLabel(t) {
    const d = new Date(t * 1000);
    const today = new Date();
    const diff = Math.round((new Date(d.getFullYear(), d.getMonth(), d.getDate()) - new Date(today.getFullYear(), today.getMonth(), today.getDate())) / 86400000);
    if (diff === 0) return '';
    if (diff === 1) return '내일 ';
    if (diff === -1) return '어제 ';
    return `${d.getMonth() + 1}/${d.getDate()}(${'일월화수목금토'[d.getDay()]}) `;
}

/** 영상 아래 편성: 왼쪽 [지금 방송] 제목·진행 막대·시간·분류, 오른쪽 [다음 방송] 시각 + 제목 몇 줄 */
const SCHED_NEXT = 6;
function schedView(list, now, provider, channel) {
    const live = list.length && list[0][0] <= now ? list[0] : null;
    const next = (live ? list.slice(1) : list).slice(0, SCHED_NEXT);
    const tip = (pg) => {
        const [start, stopRaw, title, desc, cat] = pg;
        return `${dayLabel(start)}${fmtHM(start)} ~ ${fmtHM(stopRaw || start + 3600)}  ${title}${cat ? ` [${cat}]` : ''}${desc ? `\n\n${desc}` : ''}`;
    };
    let nowCol;
    if (live) {
        const [start, stopRaw, title, desc, cat] = live;
        const stop = stopRaw || start + 3600;
        const pct = Math.min(100, Math.max(0, ((now - start) / Math.max(60, stop - start)) * 100));
        const left = Math.max(0, Math.round((stop - now) / 60));
        const recEl = recMark(provider, channel, start);
        nowCol = h('div', { class: 'ltv-now', title: tip(live) },
            h('div', { class: 'ltv-sched-label' }, '지금 방송', recEl,
                canRecord() || recEl ? h('button', { class: 'btn btn-sm ltv-rec', title: '녹화 (R)', on: { click: () => programDialog(provider, channel, live, null) } },
                    icon('circle-dot'), recEl ? ' 녹화 중' : ' 녹화') : null),
            h('b', { class: 'ltv-now-title', text: title || '(제목 없음)' }),
            h('div', { class: 'ltv-now-bar' }, h('i', { style: { width: `${pct}%` } })),
            h('div', { class: 'ltv-now-meta muted', text: [`${fmtHM(start)} ~ ${fmtHM(stop)}`, cat, left ? `${left}분 남음` : ''].filter(Boolean).join(' · ') }),
            desc ? h('div', { class: 'ltv-now-desc muted', text: desc }) : null);
    } else {
        nowCol = h('div', { class: 'ltv-now' },
            h('div', { class: 'ltv-sched-label', text: '지금 방송' }),
            h('span', { class: 'muted', text: next.length ? `편성 없음 · 다음 방송 ${untilText(next[0][0] - now)}` : '편성 없음' }));
    }
    const nextCol = h('div', { class: 'ltv-next' },
        h('div', { class: 'ltv-sched-label', text: '다음 방송' }),
        next.length
            ? h('ol', { class: 'ltv-next-list' }, ...next.map((pg) => h('li', {
                title: `${tip(pg)}${canRecord() ? '\n\n누르면 녹화 예약' : ''}`, class: canRecord() ? 'can-rec' : '',
                on: canRecord() ? { click: () => programDialog(provider, channel, pg, null) } : {} },
                h('span', { class: 'ltv-next-time' }, recMark(provider, channel, pg[0]), `${dayLabel(pg[0])}${fmtHM(pg[0])}`),
                h('span', { class: 'ltv-next-title', text: pg[2] || '(제목 없음)' }),
                pg[4] ? h('span', { class: 'ltv-next-cat muted', text: pg[4] }) : null)))
            : h('span', { class: 'muted', text: '이후 편성 정보가 없습니다' }));
    return [nowCol, nextCol];
}

/** 'tv' 보기: 왼쪽 채널 목록 + 오른쪽 영상 (재생기를 오른쪽 칸에 넣는다 - player.embed) + 영상 아래 편성 */
async function renderTv(main, o) {
    const { all, providers, onlyPid, ctx, groupSel, searchIn, favChk, offChk, countEl, epgEl, reload, setView } = o;
    groupSel.firstChild.textContent = `전체 그룹 (${all.length.toLocaleString()})`;
    searchIn.placeholder = '채널 / 프로그램 찾기';
    const curEl = h('span', { class: 'ltv-cur' });
    const listEl = h('div', { class: 'ltv-list' });
    const sentinel = h('div', { class: 'sentinel' });
    const scroller = h('div', { class: 'ltv-scroll' }, listEl, sentinel);
    const slot = h('div', { class: 'ltv-player' });
    const stage = h('section', { class: 'ltv-stage' },
        h('div', { class: 'ltv-empty' }, icon('tv'), h('b', { text: '채널을 고르세요' }),
            h('span', { class: 'muted', text: '위아래 화살표 키로 채널을 바꿀 수 있어요' })),
        slot);
    const side = h('aside', { class: 'ltv-side' },
        h('div', { class: 'ltv-title' },
            h('h1', {}, icon('tower-broadcast'), onlyPid ? ` ${providers[0].name}` : ' 라이브 TV'),
            h('button', { class: 'btn btn-sm', title: '시간표(편성표)로 보기', on: { click: () => setView('guide') } }, icon('calendar-days'), ' 편성표'),
            h('button', { class: 'btn btn-sm', title: '재생목록/편성표 다시 받기', on: { click: reload } }, icon('rotate-right')),
            dvrButton('btn btn-sm', ctx),
            vlcButton(providers, 'btn btn-sm')),
        h('label', { class: 'ltv-search' }, icon('magnifying-glass'), searchIn),
        groupSel,
        h('div', { class: 'ltv-checks' },
            h('label', { class: 'check' }, favChk, ' ⭐ 즐겨찾기만'),
            h('label', { class: 'check' }, offChk, ' 안 나온 채널 숨기기')),
        h('div', { class: 'ltv-count' }, countEl, curEl),
        scroller,
        h('div', { class: 'ltv-epg' }, epgEl));
    const sched = h('section', { class: 'ltv-sched' });
    const right = h('div', { class: 'ltv-right' }, stage, sched);
    const page = h('div', { class: 'page live live-tv' }, side, right);
    main.appendChild(page);
    player.embed(slot);

    let filtered = [];
    let drawn = 0;
    let cards = [];   // [{el, provider, channel, progEl, barEl}]
    const playingId = () => (player.pb && player.pb.live && player.pb.channel ? String(player.pb.channel.id) : '');

    const fillProg = (c, now) => {
        const { cur, pct } = nowOf(c.provider, c.channel, now);
        c.progEl.textContent = cur ? cur[2] : (c.channel.group || '');
        c.progEl.title = cur ? `${fmtHM(cur[0])} ~ ${fmtHM(cur[1] || cur[0] + 3600)}  ${cur[2]}` : '';
        c.barEl.parentNode.classList.toggle('hidden', !cur);
        c.barEl.style.width = `${Math.round(pct * 100)}%`;
    };

    const cardFor = ({ provider, channel }) => {
        const star = h('button', { class: `star${isFavorite(channel) ? ' on' : ''}`, title: '즐겨찾기' }, icon('star'));
        star.addEventListener('click', (e) => { e.stopPropagation(); star.classList.toggle('on', toggleFavorite(channel)); });
        const logo = channel.logo
            ? h('img', { src: channel.logo, alt: '', loading: 'lazy', on: { error: (e) => { e.target.replaceWith(icon('tv')); } } })
            : icon('tv');
        let viaEl = null;
        const refreshVia = () => {
            const n = viaLine(provider, channel, providers.length > 1, pickIt);
            if (viaEl && n) viaEl.replaceWith(n);
            viaEl = n;
        };
        const pickIt = () => chooseSource(provider, channel, filtered, refreshVia);   // 출처(재생 주소) 고르기 - 편성표 보기와 같음
        refreshVia();
        const progEl = h('div', { class: 'ltv-prog' });
        const barEl = h('i');
        const offline = channelHealth.get(channel.id) === 'offline';
        const el = h('div', {
            class: `ltv-ch${offline ? ' offline' : ''}${String(channel.id) === playingId() ? ' on' : ''}`, tabindex: '0',
            title: `${channel.name}${channel.group ? ` · ${channel.group}` : ''}`, dataset: { cid: String(channel.id) },
            on: {
                click: () => { player.playChannel(provider, channel, filtered); mark(); },
                keydown: (e) => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); el.click(); } },
            },
        },
            h('span', { class: 'ltv-no', text: channel.chno || '' }),
            h('div', { class: 'ltv-main' },
                h('div', { class: 'ltv-name' },
                    h('span', { class: 'ltv-logo' }, logo),
                    h('b', { text: channel.name }),
                    channel.drm ? h('span', { class: 'ch-drm', title: 'DRM(복제 방지) 채널 - 누르면 웨이브에서 엽니다' }, icon('lock')) : null,
                    channel.web_only ? h('span', { class: 'ch-drm', title: `누르면 ${channel.group || '그 서비스'} 사이트에서 엽니다` }, icon('arrow-up-right-from-square')) : null),
                progEl,
                h('div', { class: 'ltv-bar' }, barEl),
                viaEl),
            star);
        const c = { el, provider, channel, progEl, barEl };
        fillProg(c, Date.now() / 1000);
        cards.push(c);
        return el;
    };

    const drawMore = () => {
        const frag = document.createDocumentFragment();
        const end = Math.min(filtered.length, drawn + BATCH);
        for (let i = drawn; i < end; i++) frag.appendChild(cardFor(filtered[i]));
        listEl.appendChild(frag);
        drawn = end;
    };

    let epgReady = false;
    let schedKey = null;
    const renderSched = (force = false) => {   // 지금 트는 채널의 편성 (채널이 바뀌거나 방송이 넘어가면 다시, 30초마다 막대)
        const pb = player.pb;
        const ch = pb && pb.live && pb.channel;
        const prov = ch && pb.provider;
        const now = Date.now() / 1000;
        const list = prov && prov.programmesFor
            ? prov.programmesFor(ch).filter((pg) => (pg[1] || pg[0] + 3600) > now).slice(0, SCHED_NEXT + 1) : [];
        const key = `${ch ? ch.id : ''}|${epgReady}|${list.length}|${list.length ? list[0][0] : ''}`;
        if (!force && key === schedKey) return;
        schedKey = key;
        sched.classList.toggle('empty', !ch || !list.length);
        if (!ch) clear(sched).append(h('p', { class: 'muted ltv-sched-empty', text: '채널을 틀면 지금 방송과 다음 방송이 여기에 보입니다.' }));
        else if (!list.length) {
            clear(sched).append(h('p', { class: 'muted ltv-sched-empty',
                text: !epgReady && providers.some((p) => p.hasEpg) ? '편성표 불러오는 중...' : `${ch.name}: 편성 정보가 없습니다 (EPG에 없는 채널).` }));
        } else clear(sched).append(...schedView(list, now, prov, ch));
    };

    let lastMark = null;
    const mark = () => {   // 지금 트는 채널: 목록에 표시 + 위쪽에 "번호 이름", 좁은 화면이면 영상만
        const id = playingId();
        const playing = !!(player.pb && player.embedded && !player.root.classList.contains('hidden'));
        page.classList.toggle('playing', playing);
        if (id === lastMark) return;
        lastMark = id;
        renderSched();
        cards.forEach((c) => c.el.classList.toggle('on', String(c.channel.id) === id));
        const ch = id && player.pb.channel;
        curEl.textContent = ch ? `${ch.chno ? `${ch.chno} ` : ''}${ch.name}` : '';
        const on = listEl.querySelector('.ltv-ch.on');
        if (on) on.scrollIntoView({ block: 'nearest' });
    };

    const filter = () => {
        const q = normalizeName(searchIn.value);
        filtered = all.filter(({ provider, channel }) => {
            if (groupSel.value && channel.group !== groupSel.value) return false;
            if (favChk.checked && !isFavorite(channel)) return false;
            if (offChk.checked && channelHealth.get(channel.id) === 'offline') return false;
            if (!q) return true;
            if (normalizeName(channel.name).includes(q)) return true;
            const cur = provider.nowNext(channel).cur;
            return cur && normalizeName(cur[2]).includes(q);
        });
        filtered.sort((a, b) => Number(isFavorite(b.channel)) - Number(isFavorite(a.channel)));
        countEl.textContent = `${filtered.length.toLocaleString()} / ${all.length.toLocaleString()}개 채널`;
        storeSet('yp_live_filter', { group: groupSel.value, favOnly: favChk.checked, hideOffline: offChk.checked });
        clear(listEl);
        cards = [];
        drawn = 0;
        lastMark = null;
        drawMore();
        mark();
    };

    const io = new IntersectionObserver((entries) => {
        if (entries.some((e) => e.isIntersecting) && drawn < filtered.length) drawMore();
    }, { root: scroller, rootMargin: '600px' });
    io.observe(sentinel);
    const markTimer = setInterval(() => { mark(); renderSched(); }, 1000);   // 재생기에서 채널을 바꾸거나(위아래 키·채널 목록) 끄면 따라간다
    const progTimer = setInterval(() => { const now = Date.now() / 1000; cards.forEach((c) => fillProg(c, now)); renderSched(true); }, 30000);
    ctx.onLeave(() => { io.disconnect(); clearInterval(markTimer); clearInterval(progTimer); player.unembed(slot); });

    searchIn.addEventListener('input', debounce(filter, 200));
    [groupSel, favChk, offChk].forEach((el) => el.addEventListener('change', filter));
    filter();

    // 편성표는 뒤에서 받아서 오면 지금 방송을 다시 채운다
    const epgs = await Promise.all(providers.map((p) => p.loadEpg()));
    if (!ctx.alive()) return;
    const okCount = epgs.filter(Boolean).length;
    const wanted = providers.filter((p) => p.hasEpg).length;
    clear(epgEl).append(wanted ? `편성표 ${okCount}/${wanted}개 적용` : '편성표 없음');
    if (okCount) { const now = Date.now() / 1000; cards.forEach((c) => fillProg(c, now)); }
    epgReady = true;
    renderSched(true);
    ctx.onLeave(onDvrChange(() => { if (ctx.alive()) renderSched(true); }));   // 녹화를 걸거나 멈추면 표시를 다시
    loadDvr().catch(() => {});
}
