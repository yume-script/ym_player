// 녹화 (#/dvr) - 녹화 중 / 예약 / 녹화한 것 / 매회 녹화 규칙. 녹화는 서버(dvr.py)가 ffmpeg로 한다.
// 녹화 중인 것도 [처음부터]로 바로 볼 수 있다 (타임시프트 - dvr.js playRec)
import { h, icon, clear, api, toast, modal, fmtHM, fmtClock } from '../util.js';
import { emptyState, loading } from '../cards.js';
import { DVR_BACK_KEY, refreshDvr, playRec, stopRec, deleteRec } from '../dvr.js';
import { registry } from '../providers/index.js';

const DAY = '일월화수목금토';

function when(rec) {
    const d = new Date(rec.start * 1000);
    return `${d.getMonth() + 1}/${d.getDate()}(${DAY[d.getDay()]}) ${fmtHM(rec.start)} ~ ${fmtHM(rec.end)}`;
}

function size(n) {
    if (!n) return '';
    if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)}GB`;
    return `${Math.max(1, Math.round(n / 1024 ** 2))}MB`;
}

function logoOf(rec) {
    return h('span', { class: 'dvr-logo' }, rec.logo
        ? h('img', { src: rec.logo, alt: '', loading: 'lazy', on: { error: (e) => e.target.replaceWith(icon('tv')) } })
        : icon('tv'));
}

/** 돌아갈 IPTV 화면 - [녹화]를 누른 곳 (없으면 첫 IPTV 소스) */
function backHash() {
    let back = '';
    try { back = sessionStorage.getItem(DVR_BACK_KEY) || ''; } catch (e) { /* 없어도 됨 */ }
    if (back.startsWith('#/live')) return back;
    const p = registry.ofKind('iptv')[0];
    return p ? `#/live/${p.id}` : '#/live';
}

export async function renderRecordings(main, _params, _query, ctx) {
    main.appendChild(loading('녹화 목록을 불러오는 중...'));
    let data;
    try { data = await refreshDvr(); } catch (e) { data = null; }
    if (!ctx.alive()) return;
    clear(main);
    if (!data) {
        main.appendChild(emptyState('triangle-exclamation', '녹화 목록을 불러오지 못했습니다', null));
        return;
    }
    const admin = !!data.can_record;
    const body = h('div', { class: 'dvr-body' });
    main.appendChild(h('div', { class: 'page dvr-page' },
        h('div', { class: 'page-head' },
            h('h1', {}, icon('circle-dot'), ' 녹화'),
            h('div', { class: 'toolbar' },
                h('a', { class: 'btn', href: backHash(), title: '편성표로 돌아가기' }, icon('arrow-left'), ' 편성표'),
                h('button', { class: 'btn', title: '다시 불러오기', on: { click: () => ctx.rerender() } }, icon('rotate-right')),
                admin ? h('button', { class: 'btn', on: { click: () => settingsDialog(data, ctx) } }, icon('gear'), ' 녹화 설정') : null)),
        body));

    const draw = (d) => {
        clear(body);
        if (!d.ffmpeg) body.appendChild(h('p', { class: 'notice error' }, icon('triangle-exclamation'), ' 서버에 ffmpeg가 없어 녹화할 수 없습니다 (설치 가이드 참고).'));
        const recs = d.recs || [];
        const by = (st) => recs.filter((r) => st.includes(r.status));
        const section = (title, list, empty) => h('section', { class: 'dvr-sec' },
            h('h2', {}, title, h('span', { class: 'muted', text: ` ${list.length}` })),
            list.length ? h('div', { class: 'dvr-list' }, list.map((r) => row(r))) : h('p', { class: 'muted', text: empty }));

        const row = (r) => {
            const btns = [];
            const act = (fn) => async (e) => {
                e.stopPropagation();
                try { await fn(); } catch (err) { toast(err.message, 'error', 6000); }
                draw(await refreshDvr());
            };
            if (r.status === 'recording') {
                btns.push(h('button', { class: 'btn btn-sm btn-accent', title: '녹화 중인 것을 처음부터 (타임시프트)', on: { click: act(() => playRec(r)) } }, icon('backward-fast'), ' 처음부터'));
                btns.push(h('button', { class: 'btn btn-sm', title: '받은 데의 30초 전부터', on: { click: act(() => playRec(r, { fromStart: false })) } }, icon('forward'), ' 지금 가까이'));
                if (admin) btns.push(h('button', { class: 'btn btn-sm', title: '지금 녹화를 끝내기 (받은 데까지 남김)', on: { click: act(() => stopRec(r.id)) } }, icon('stop'), ' 멈추기'));
            } else if (r.status === 'done') {
                btns.push(h('button', { class: 'btn btn-sm btn-accent', on: { click: act(() => playRec(r)) } }, icon('play'), ' 보기'));
                btns.push(h('a', { class: 'btn btn-sm', href: `/api/dvr/recs/${r.id}/download`, title: '하나의 .ts 파일로 받기 (VLC 등)', download: '' }, icon('download')));
                if (admin) {
                    btns.push(h('button', { class: `btn btn-sm${r.keep ? ' on' : ''}`, title: r.keep ? '지키기 끄기' : '지키기 (용량이 넘쳐도 지우지 않음)',
                        on: { click: act(() => api(`/api/dvr/recs/${r.id}/keep`, { method: 'POST', json: { keep: !r.keep } })) } }, icon('thumbtack')));
                }
            }
            if (admin) {
                const what = r.status === 'scheduled' ? '예약을 지울까요?' : r.status === 'recording' ? '녹화를 멈추고 지금까지 받은 것도 지울까요?' : '녹화한 파일을 지울까요?';
                btns.push(h('button', { class: 'btn btn-sm', title: r.status === 'scheduled' ? '예약 지우기' : '지우기',
                    on: { click: act(async () => { if (confirm(`${r.title}\n${what}`)) await deleteRec(r.id); }) } }, icon('trash')));
            }
            const meta = [r.ch_name, when(r)];
            if (r.status === 'recording') meta.push(`${fmtClock(r.duration || 0)} 받음${r.size ? ` · ${size(r.size)}` : ''}`);
            if (r.status === 'done') meta.push(`${fmtClock(r.duration || 0)} · ${size(r.size)}`);
            if (r.rule) meta.push('매회 녹화');
            const badge = r.status === 'recording'
                ? h('span', { class: `dvr-badge rec${r.connected === false ? ' warn' : ''}`, text: r.connected === false ? '다시 붙는 중' : '● 녹화 중' })
                : r.status === 'failed' ? h('span', { class: 'dvr-badge fail', text: '실패' }) : null;
            return h('div', { class: `dvr-row ${r.status}`, dataset: { rid: r.id } },
                logoOf(r),
                h('div', { class: 'dvr-info' },
                    h('div', { class: 'dvr-title' }, badge, h('b', { text: r.title || r.ch_name }), r.keep ? icon('thumbtack', 'dvr-keep') : null),
                    h('div', { class: 'muted dvr-meta', text: meta.filter(Boolean).join(' · ') }),
                    r.error ? h('div', { class: 'dvr-error', text: r.error }) : null),
                h('div', { class: 'dvr-btns' }, btns));
        };

        const live = by(['recording']);
        if (live.length) body.appendChild(section('녹화 중', live, ''));
        body.appendChild(section('예약', by(['scheduled']), admin
            ? '라이브 TV의 편성표에서 프로그램을 누르거나, 채널을 보다가 재생기의 녹화 단추(R)로 녹화합니다.' : '예약된 녹화가 없습니다.'));
        body.appendChild(section('녹화한 것', by(['done', 'failed']), '아직 녹화한 것이 없습니다.'));
        if (admin) {
            const rules = d.rules || [];
            body.appendChild(h('section', { class: 'dvr-sec' },
                h('h2', {}, '매회 녹화', h('span', { class: 'muted', text: ` ${rules.length}` })),
                rules.length ? h('div', { class: 'dvr-list' }, rules.map((r) => h('div', { class: 'dvr-row rule' },
                    logoOf(r),
                    h('div', { class: 'dvr-info' },
                        h('div', { class: 'dvr-title' }, icon('repeat'), h('b', { text: ` "${r.keyword}"` })),
                        h('div', { class: 'muted dvr-meta', text: `${r.ch_name} · ${r.source} · 편성표에 이 글자가 들어간 제목이 보이면 예약` })),
                    h('div', { class: 'dvr-btns' }, h('button', { class: 'btn btn-sm', title: '규칙 지우기 (아직 안 한 예약도)', on: { click: async () => {
                        if (!confirm(`매회 녹화 "${r.keyword}"를 지울까요? (아직 시작 안 한 예약도 지웁니다)`)) return;
                        try { await api(`/api/dvr/rules/${r.id}`, { method: 'DELETE' }); } catch (e) { toast(e.message, 'error'); }
                        draw(await refreshDvr());
                    } } }, icon('trash')))))) : h('p', { class: 'muted', text: '편성표에서 프로그램을 누르고 [매회 녹화]를 고르면 그 제목이 나올 때마다 알아서 예약합니다.' })));
        }
    };
    draw(data);
    // 녹화 중이면 10초마다 받은 길이·크기를 새로
    const timer = setInterval(async () => {
        const cur = await refreshDvr();
        if (cur && ctx.alive() && (cur.recs || []).some((r) => r.status === 'recording' || r.status === 'scheduled')) draw(cur);
    }, 10000);
    ctx.onLeave(() => clearInterval(timer));
}

function settingsDialog(data, ctx) {
    const s = data.settings || {};
    const num = (v, min, max) => h('input', { class: 'input', type: 'number', min, max, value: v });
    const dir = h('input', { class: 'input', type: 'text', value: s.dir || '', placeholder: data.root || '' });
    const maxGb = num(s.max_gb, 1, 100000);
    const before = num(s.pad_before, 0, 30);
    const after = num(s.pad_after, 0, 120);
    const nowMin = num(s.now_min, 5, 720);
    const audio = h('select', { class: 'select' },
        h('option', { value: 'aac', text: 'AAC로 바꾸기 (어느 브라우저에서나 소리 나옴, 권장)', selected: s.audio !== 'copy' }),
        h('option', { value: 'copy', text: '원본 그대로 (AC-3·MP2 소리는 브라우저에서 안 나올 수 있음)', selected: s.audio === 'copy' }));
    const field = (label, el, note) => h('label', { class: 'field' }, h('span', { text: label }), el, note ? h('small', { class: 'muted', text: note }) : null);
    let dlg = null;
    const save = async () => {
        try {
            await api('/api/dvr/settings', { method: 'PUT', json: {
                dir: dir.value.trim(), max_gb: Number(maxGb.value), pad_before: Number(before.value), pad_after: Number(after.value),
                now_min: Number(nowMin.value), audio: audio.value } });
            toast('녹화 설정을 저장했습니다.');
            dlg.close();
            ctx.rerender();
        } catch (e) { toast(e.message, 'error', 6000); }
    };
    const free = data.disk_free != null ? ` (남은 공간 ${(data.disk_free / 1024 ** 3).toFixed(0)}GB)` : '';
    dlg = modal('녹화 설정', h('div', { class: 'form dvr-settings' },
        field('녹화 폴더', dir, `비우면 ${data.root || 'data/recordings'}${free}. 바꾸면 그 뒤의 녹화부터 새 폴더에 남습니다.`),
        field('최대 용량 (GB)', maxGb, '넘치면 오래된 녹화부터 지웁니다 (📌 지키기 한 것은 남김).'),
        field('시작 전 여유 (분)', before, '예약 녹화를 편성 시각보다 일찍 시작'),
        field('끝난 뒤 여유 (분)', after, '방송이 늦게 끝나도 잘리지 않게'),
        field('[지금 녹화] 길이 (분)', nowMin, '편성표가 없는 채널을 지금 녹화할 때'),
        field('소리', audio)), [
        h('button', { class: 'btn', on: { click: () => dlg.close() } }, '취소'),
        h('button', { class: 'btn btn-accent', on: { click: save } }, icon('floppy-disk'), ' 저장')]);
}
