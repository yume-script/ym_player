// 설정: 소스(Plex 서버, IPTV 재생목록) 추가/수정/삭제. 저장하면 서버의 data/config.json에 들어간다.
// Plex는 토큰을 직접 넣거나, plex.tv PIN 로그인으로 서버 목록을 받아 고를 수 있다.
import { h, icon, clear, api, toast, modal, storeGet, storeSet } from '../util.js';
import { registry } from '../providers/index.js';
import { PlexProvider } from '../providers/plex.js';
import { applyBranding } from '../brand.js';
import { setGithubInfo, showGithubUpdate } from '../notice.js';
import { ownThemeLabel, setDefaults, themePicker, useDefaultTheme } from '../theme.js';
import { CHANGELOG, CREDITS, REPO } from '../credits.js';

function field(label, input, hint) {
    return h('label', { class: 'field' }, h('span', { class: 'field-label', text: label }), input,
        hint ? h('span', { class: 'field-hint', text: hint }) : null);
}

export async function renderSettings(main, _params, query, ctx) {
    let drafts = registry.config.sources.map((s) => ({ ...s, token: '' }));
    // 저장할 때 바뀌지 않은 소스는 {id, keep}만 보낸다 - 라디오 방송국 목록 등으로 요청이 수십 KB가 되면
    // 앞단 프록시(nginx 등)가 큰 본문을 못 받아 저장이 통째로 실패하는 경우가 있어서
    const snapshot = (list) => new Map(list.map((s) => [s.id, JSON.stringify(s)]));
    let pristine = snapshot(drafts);
    let dirty = false;

    const list = h('div', { class: 'src-list' });
    const saveBtn = h('button', { class: 'btn btn-accent', on: { click: save } }, icon('check'), ' 저장');
    // 소스는 종류마다 하위 탭으로 (한 화면에 다 늘어놓으면 너무 길어서). [저장]은 모든 탭 공통
    const SRC_TYPES = [
        ['plex', 'server', 'Plex', () => [
            h('button', { class: 'btn', on: { click: plexLogin } }, icon('right-to-bracket'), ' Plex 계정으로 추가'),
            h('button', { class: 'btn', on: { click: () => add({ type: 'plex', name: 'Plex', url: '', enabled: true, verify_ssl: true }) } },
                icon('server'), ' Plex 직접 입력')],
        'Plex 토큰은 이 서버(data/config.json)에만 저장되고 브라우저로는 내려오지 않습니다. 토큰 칸을 비워두고 저장하면 기존 토큰을 그대로 씁니다.'],
        ['iptv', 'tower-broadcast', 'IPTV', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'iptv', name: 'IPTV', m3u: '', epg: '', enabled: true }) } },
                icon('tower-broadcast'), ' IPTV 추가')],
        'M3U·EPG 주소는 한 줄에 하나씩 여러 개를 넣으면 하나로 합쳐집니다.'],
        ['telegram', 'paper-plane', '텔레그램', () => [
            h('button', {
                class: 'btn',
                on: { click: () => {
                    // 계정을 더 넣을 때: 다른 텔레그램 소스의 API ID를 미리 채운다 (Hash는 비워 두면 서버가 같은 값을 같이 씀)
                    const other = registry.config.sources.find((s) => s.type === 'telegram' && s.api_id);
                    const n = registry.config.sources.filter((s) => s.type === 'telegram').length;
                    add({ type: 'telegram', name: n ? `Telegram ${n + 1}` : 'Telegram', api_id: other ? other.api_id : '', api_hash: '', phone: '', channels: [], enabled: true });
                } },
            }, icon('paper-plane'), ' 텔레그램 추가')],
        '텔레그램 계정을 여러 개 넣을 수 있습니다 (소스 하나 = 계정 하나, 계정마다 따로 로그인). 두 번째 계정부터는 API ID/Hash를 비워 두면 '
            + '먼저 넣은 계정의 값을 같이 씁니다. 자동 올리기 규칙마다 올릴 계정을 고르면 계정마다 따로 동시에 올립니다. API Hash는 이 서버에만 저장됩니다.'],
        ['radio', 'radio', '라디오', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'radio', name: '라디오', enabled: true }) } },
                icon('radio'), ' 라디오 추가')],
        ''],
        ['podcast', 'podcast', '팟캐스트', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'podcast', name: '팟캐스트', feeds: [], enabled: true }) } },
                icon('podcast'), ' 팟캐스트 추가')],
        'RSS 피드는 서버가 30분마다 새로 받습니다. 에피소드 오디오도 서버를 거쳐 재생되고, 들은 위치는 사용자마다 따로 기억합니다.'],
        ['cctv', 'video', 'CCTV', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'cctv', name: '도로 CCTV', roads: ['ex', 'its'], region: 'all', cctv_type: '1', enabled: true }) } },
                icon('video'), ' 도로 CCTV 추가')],
        '국가교통정보센터(ITS) 오픈 API의 고속도로·국도 CCTV. 영상은 서버를 거쳐 재생됩니다.'],
        ['brunch', 'mug-hot', '브런치', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'brunch', name: '브런치 연재', enabled: true }) } },
                icon('mug-hot'), ' 브런치 연재 추가')],
        '브런치(brunch.co.kr) 브런치북 오리지널 연재를 요일별로 보고 YMPlayer 안에서 읽습니다. 멤버십 글은 앞부분만 보입니다.'],
        ['recipe', 'utensils', '레시피', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'recipe', name: '만개의레시피', enabled: true }) } },
                icon('utensils'), ' 만개의레시피 추가')],
        '만개의레시피(10000recipe.com)의 인기 랭킹·분류·검색. 레시피를 누르면 재료와 만드는 순서를 한 페이지로 봅니다.'],
        ['kradio', 'tower-cell', '공중파 라디오', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'kradio', name: '공중파 라디오', enabled: true }) } },
                icon('tower-cell'), ' 공중파 라디오 추가')],
        '한국 지상파·지역 라디오(KBS·MBC·SBS와 지역국, EBS, CBS, TBN, 공동체 라디오 등)를 지역별 채널로. 채널 목록과 방송 주소는 공개 저장소 '
            + 'BSofDeath/radio.bsod.kr에서 하루에 한 번 받아 오고, 접속할 때마다 주소가 바뀌는 방송(KBS·MBC·SBS 등)은 서버가 방송사에 물어 받습니다.'],
        ['bookoasis', 'book', 'BookOasis', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'bookoasis', name: 'BookOasis', url: '', username: '', password: '',
                sessions: ['general', 'audiobook', 'video'], verify_ssl: true, enabled: true }) } },
                icon('book'), ' BookOasis 추가')],
        'BookOasis 서재의 책·오디오북·영상을 YMPlayer에서 봅니다. 이 서버가 아래 계정으로 BookOasis에 로그인해 이어 주고(비밀번호는 이 서버에만 저장), '
            + '보던 위치는 BookOasis의 그 계정에 남습니다. YMPlayer 전용 BookOasis 계정을 따로 만들어 쓰는 것을 권합니다.'],
        ['shyni', 'star', 'Shyni', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'shyni', name: 'Shyni', url: '', username: '', password: '',
                play_mode: 'auto', verify_ssl: true, enabled: true }) } },
                icon('star'), ' Shyni 추가')],
        'Shyni 서버의 영화·TV·음악을 YMPlayer에서 봅니다. 이 서버가 아래 계정으로 Shyni에 로그인해 이어 주고(비밀번호는 이 서버에만 저장), '
            + '보던 위치는 Shyni의 그 계정에 남습니다. Shyni에서 친구로 초대한 YMPlayer 전용 계정(2단계 인증 없이)을 권합니다 - 그 계정이 볼 수 있는 라이브러리만 나옵니다.'],
    ];
    let srcType = storeGet('yp_settings_srctype', '');
    if (!SRC_TYPES.some(([t]) => t === srcType)) srcType = (drafts[0] && drafts[0].type) || 'plex';
    const srcTabs = h('div', { class: 'tabs src-tabs', role: 'tablist' });
    const addBar = h('div', { class: 'toolbar pane-toolbar' });
    const srcNote = h('p', { class: 'muted settings-note' });
    const showSrcType = (t) => {
        srcType = t;
        storeSet('yp_settings_srctype', t);
        const [, , , buttons, note] = SRC_TYPES.find(([x]) => x === t);
        clear(addBar).append(...buttons(), saveBtn);
        srcNote.textContent = note;
        srcNote.classList.toggle('hidden', !note);
        draw();
    };
    const panes = {
        sources: h('div', { class: 'settings-pane' }, srcTabs, addBar, srcNote, list),
        general: h('div', { class: 'settings-pane' }),
        users: h('div', { class: 'settings-pane' }, usersBox()),
        status: h('div', { class: 'settings-pane' }),
        cache: h('div', { class: 'settings-pane' }),
        look: h('div', { class: 'settings-pane' }),
        backup: h('div', { class: 'settings-pane' }),
        mcp: h('div', { class: 'settings-pane' }),
        discord: h('div', { class: 'settings-pane' }),
        mirror: h('div', { class: 'settings-pane' }),
        logs: h('div', { class: 'settings-pane' }),
        thanks: h('div', { class: 'settings-pane' }),
    };
    //const TABS = [['sources', 'layer-group', '소스'], ['general', 'sliders', '공통'], ['users', 'users', '사용자'], ['status', 'heart-pulse', '상태'], ['cache', 'hard-drive', '캐시'], ['look', 'palette', '화면'], ['backup', 'box-archive', '백업'], ['mcp', 'robot', 'MCP'], ['discord', 'comment-dots', '디스코드'], ['mirror', 'cloud-arrow-up', '자동 올리기'], ['logs', 'file-lines', '로그'], ['thanks', 'heart', 'Thanks to']];
    const HIDE_MIRROR = true; // 자동 올리기 탭 숨김 (false로 바꾸면 다시 보임)
    const TABS = [['sources', 'layer-group', '소스'], ['general', 'sliders', '공통'], ['users', 'users', '사용자'], ['status', 'heart-pulse', '상태'], ['cache', 'hard-drive', '캐시'], ['look', 'palette', '화면'], ['backup', 'box-archive', '백업'], ['mcp', 'robot', 'MCP'], ['discord', 'comment-dots', '디스코드'], ['mirror', 'cloud-arrow-up', '자동 올리기'], ['logs', 'file-lines', '로그'], ['thanks', 'heart', 'Thanks to']]
        .filter(([key]) => !(HIDE_MIRROR && key === 'mirror'));
    
    const tabBar = h('div', { class: 'tabs', role: 'tablist' });
    const showTab = (key) => {
        if (!panes[key]) key = 'sources';
        storeSet('yp_settings_tab', key);
        tabBar.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === key));
        Object.entries(panes).forEach(([k, el]) => el.classList.toggle('hidden', k !== key));
        if (key === 'status') renderStatus(panes.status);
        if (key === 'general') renderGeneral(panes.general);
        if (key === 'cache') renderCache(panes.cache);
        if (key === 'look') renderLook(panes.look);
        if (key === 'backup' && !panes.backup.firstChild) renderBackup(panes.backup);
        if (key === 'thanks' && !panes.thanks.firstChild) renderThanks(panes.thanks);
        if (key === 'mcp') renderMcp(panes.mcp);
        if (key === 'discord') renderDiscord(panes.discord);
        if (key === 'mirror') renderMirror(panes.mirror);
        if (key === 'logs') renderLogs(panes.logs);
    };
    TABS.forEach(([key, ic, label]) => tabBar.appendChild(h('button', {
        class: 'tab', role: 'tab', dataset: { tab: key }, on: { click: () => showTab(key) },
    }, icon(ic), ` ${label}`)));
    const page = h('div', { class: 'page settings' },
        h('div', { class: 'page-head' }, h('h1', {}, icon('gear'), ' 설정')),
        tabBar, Object.values(panes));
    main.appendChild(page);

    window.onbeforeunload = () => (dirty ? true : undefined);
    ctx.onLeave(() => { window.onbeforeunload = null; });

    /** 사용자 관리 (바로 적용 - 아래 소스의 [저장]과 상관없음) */
    function usersBox() {
        const box = h('div', { class: 'src-card users-box' });
        const draw = async () => {
            clear(box);
            let users = [];
            try { users = (await api('/api/users')).users; } catch (e) { box.appendChild(h('p', { class: 'muted error', text: e.message })); return; }
            const me = registry.user.username;
            for (const u of users) {
                const roleSel = h('select', { class: 'select' },
                    h('option', { value: 'admin', text: '관리자', selected: u.role === 'admin' }),
                    h('option', { value: 'user', text: '사용자', selected: u.role === 'user' }));
                roleSel.addEventListener('change', async () => {
                    try {
                        await api(`/api/users/${encodeURIComponent(u.username)}`, { method: 'PUT', json: { role: roleSel.value } });
                        toast(`${u.username}: ${roleSel.value === 'admin' ? '관리자' : '사용자'}로 바꿨습니다.`, 'success');
                    } catch (e) { toast(e.message, 'error'); }
                    draw();
                });
                const pwBtn = h('button', { class: 'btn btn-sm', title: '이 사용자의 비밀번호를 새로 정하기' }, icon('key'), ' 비밀번호');
                pwBtn.addEventListener('click', async () => {
                    const pw = prompt(`${u.username}의 새 비밀번호 (6자 이상)`);
                    if (!pw) return;
                    try {
                        await api(`/api/users/${encodeURIComponent(u.username)}`, { method: 'PUT', json: { password: pw } });
                        toast('비밀번호를 바꿨습니다. 그 사용자의 기존 로그인은 끊깁니다.', 'success');
                    } catch (e) { toast(e.message, 'error'); }
                });
                const accBtn = h('button', {
                    class: 'btn btn-sm', disabled: u.role === 'admin',
                    title: u.role === 'admin' ? '관리자는 항상 전부 봅니다' : '이 사용자가 볼 수 있는 소스와 라이브러리',
                }, icon('eye'), u.role === 'admin' || !u.access ? ' 전부 보기' : ` ${u.access.sources.length}개 소스만`);
                accBtn.addEventListener('click', () => accessDialog(u, draw));
                const delBtn = h('button', { class: 'icon-btn danger', title: '삭제', disabled: u.username === me }, icon('trash'));
                delBtn.addEventListener('click', async () => {
                    if (!confirm(`사용자 "${u.username}"를 지울까요?`)) return;
                    try { await api(`/api/users/${encodeURIComponent(u.username)}`, { method: 'DELETE' }); toast('지웠습니다.'); } catch (e) { toast(e.message, 'error'); }
                    draw();
                });
                box.appendChild(h('div', { class: 'user-row' },
                    h('span', { class: 'uname' }, icon(u.role === 'admin' ? 'user-shield' : 'user'), ` ${u.username}`,
                        u.username === me ? h('span', { class: 'me', text: '나' }) : null),
                    roleSel, accBtn, pwBtn, delBtn));
            }
            const nameIn = h('input', { class: 'input', placeholder: '새 아이디', autocomplete: 'off' });
            const pwIn = h('input', { class: 'input', type: 'password', placeholder: '비밀번호 (6자 이상)', autocomplete: 'new-password' });
            const roleIn = h('select', { class: 'select' }, h('option', { value: 'user', text: '사용자' }), h('option', { value: 'admin', text: '관리자' }));
            const addBtn = h('button', { class: 'btn btn-accent' }, icon('user-plus'), ' 추가');
            addBtn.addEventListener('click', async () => {
                try {
                    await api('/api/users', { method: 'POST', json: { username: nameIn.value.trim(), password: pwIn.value, role: roleIn.value } });
                    toast(`${nameIn.value.trim()} 사용자를 추가했습니다.`, 'success');
                    draw();
                } catch (e) { toast(e.message, 'error'); }
            });
            box.append(h('div', { class: 'user-add' }, nameIn, pwIn, roleIn, addBtn),
                h('p', { class: 'field-hint', text: '사용자는 보기만 할 수 있고 이 설정 화면에는 들어올 수 없습니다. [전부 보기]를 눌러 볼 수 있는 소스·라이브러리를 줄일 수 있습니다 (예: 아이 계정).' }));
        };
        draw();
        return box;
    }

    /**
     * 사용자가 볼 수 있는 범위. 서버가 지키므로 고르지 않은 소스/라이브러리는 주소를 알아도 열리지 않는다.
     * access = null(전부) | { sources: [id], libraries: { plexId: [섹션key] } } (libraries에 없는 Plex 소스는 라이브러리 전부)
     */
    function accessDialog(u, done) {
        const sources = registry.config.sources;
        const acc = u.access || { sources: sources.map((s) => s.id), libraries: {} };
        const chosen = new Set(acc.sources);
        const libs = Object.fromEntries(Object.entries(acc.libraries || {}).map(([k, v]) => [k, new Set(v)]));
        const allIn = h('input', { type: 'radio', name: 'acc-mode', checked: !u.access });
        const someIn = h('input', { type: 'radio', name: 'acc-mode', checked: !!u.access });
        const listBox = h('div', { class: 'acc-list' });
        const sync = () => listBox.classList.toggle('disabled', allIn.checked);
        allIn.addEventListener('change', sync);
        someIn.addEventListener('change', sync);

        sources.forEach((src) => {
            const chk = h('input', { type: 'checkbox', checked: chosen.has(src.id) });
            const sub = h('div', { class: 'acc-libs' });
            chk.addEventListener('change', () => { if (chk.checked) chosen.add(src.id); else chosen.delete(src.id); sub.classList.toggle('hidden', !chk.checked); });
            sub.classList.toggle('hidden', !chk.checked);
            const hasItems = src.type === 'plex' || src.type === 'telegram' || src.type === 'radio' || src.type === 'podcast';
            const srcIcon = { plex: 'server', telegram: 'paper-plane', radio: 'radio', podcast: 'podcast' }[src.type] || 'tower-broadcast';
            listBox.appendChild(h('div', { class: 'acc-src' },
                h('label', { class: 'check' }, chk, icon(srcIcon), ` ${src.name}`),
                hasItems ? sub : null));
            if (!hasItems) return;
            // 그 소스 안에서 볼 것: Plex는 라이브러리, 텔레그램은 설정에서 고른 채널, 라디오는 방송국
            const what = { plex: '라이브러리', telegram: '채널', radio: '방송국', podcast: '프로그램' }[src.type];
            const fill = (items) => {
                clear(sub);
                if (!items.length) { sub.appendChild(h('span', { class: 'muted', text: `고를 ${what}이 없습니다.` })); return; }
                const everyIn = h('input', { type: 'checkbox', checked: !libs[src.id] });
                const box = h('div', { class: 'acc-lib-items' });
                const paint = () => box.classList.toggle('hidden', everyIn.checked);
                everyIn.addEventListener('change', () => {
                    if (everyIn.checked) delete libs[src.id]; else libs[src.id] = new Set();
                    box.querySelectorAll('input').forEach((x) => { x.checked = false; });
                    paint();
                });
                items.forEach((it) => {
                    const c = h('input', { type: 'checkbox', checked: !!(libs[src.id] && libs[src.id].has(it.id)) });
                    c.addEventListener('change', () => {
                        libs[src.id] = libs[src.id] || new Set();
                        if (c.checked) libs[src.id].add(it.id); else libs[src.id].delete(it.id);
                    });
                    box.appendChild(h('label', { class: 'check lib-check' }, c, icon(it.icon), ` ${it.title}`, it.chat ? [' ', chatIdTag(it.chat)] : null));
                });
                sub.append(h('label', { class: 'check' }, everyIn, ` 모든 ${what} (새로 추가하는 것 포함)`), box);
                paint();
            };
            if (src.type === 'telegram') {
                fill((src.channels || []).map((c) => ({ id: String(c.id), title: c.name || c.title, icon: 'bullhorn', chat: c.id })));
                return;
            }
            if (src.type === 'radio') {
                fill((src.stations || []).map((st) => ({ id: st.id, title: st.name, icon: 'radio' })));
                return;
            }
            if (src.type === 'podcast') {
                fill((src.feeds || []).map((f) => ({ id: f.id, title: f.title || f.url, icon: 'podcast' })));
                return;
            }
            sub.appendChild(h('span', { class: 'muted' }, icon('circle-notch', 'fa-spin'), ' 라이브러리 불러오는 중...'));
            new PlexProvider(src, registry.config.client_id).getLibraries({ all: true }).then(fill)
                .catch((e) => { clear(sub).appendChild(h('span', { class: 'muted error', text: `라이브러리 목록 실패: ${e.message}` })); });
        });
        sync();

        const saveAcc = h('button', { class: 'btn btn-accent' }, icon('check'), ' 저장');
        const m = modal(`${u.username} - 볼 수 있는 범위`, h('div', { class: 'acc-dialog' },
            h('label', { class: 'check' }, allIn, ' 전부 (나중에 추가하는 소스도)'),
            h('label', { class: 'check' }, someIn, ' 고른 것만'),
            listBox,
            h('p', { class: 'field-hint', text: '고르지 않은 소스, Plex 라이브러리, 텔레그램 채널, 라디오 방송국, 팟캐스트 프로그램은 이 사용자의 사이드바·홈·검색·이어보기에 안 나오고, 서버도 열어 주지 않습니다.' })),
        [saveAcc]);
        saveAcc.addEventListener('click', async () => {
            const access = allIn.checked ? null : {
                sources: [...chosen],
                libraries: Object.fromEntries(Object.entries(libs).filter(([k]) => chosen.has(k)).map(([k, v]) => [k, [...v]])),
            };
            try {
                await api(`/api/users/${encodeURIComponent(u.username)}`, { method: 'PUT', json: { access } });
                toast(`${u.username}: 볼 수 있는 범위를 저장했습니다.`, 'success');
                m.close();
                done();
            } catch (e) { toast(e.message, 'error'); }
        });
    }

    function touch() { dirty = true; saveBtn.classList.add('pulse'); }

    function add(src) {
        drafts.push(src);
        touch();
        if (src.type !== srcType) showSrcType(src.type); else draw();
        list.lastElementChild && list.lastElementChild.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }

    /**
     * 라디오 방송국 목록: 한 줄에 하나 "이름 | 스트림 주소 | 설명 | 홈페이지" (설명/홈페이지는 빼도 됨).
     * 비워 두고 저장하면 서버가 기본 재즈 방송국 3개를 넣는다.
     */
    function stationEditor(src) {
        // 한 줄에 하나: 이름 | 스트림 주소 | 설명 | 홈페이지 | 분류(지역 등). 뒤쪽 빈 칸은 줄인다
        const toText = (list) => (list || []).map((s) => {
            const cols = [s.name, s.url, s.subtitle || '', s.homepage || '', s.group || ''];
            while (cols.length > 2 && !cols[cols.length - 1]) cols.pop();
            return cols.join(' | ');
        }).join('\n');
        const area = h('textarea', {
            class: 'input url-list', rows: Math.min(14, Math.max(3, (src.stations || []).length + 1)), spellcheck: false, text: toText(src.stations),
            placeholder: '이름 | 스트림 주소 | 설명 | 홈페이지 | 분류\n비워 두고 저장하면 기본 재즈 방송국 3개(RelaxingJazz, Radio Swiss Jazz, Jazz24)를 넣습니다.',
        });
        const parse = () => {
            const old = new Map((src.stations || []).map((s) => [s.name, s.id]));
            src.stations = area.value.split('\n').map((line) => line.split('|').map((x) => x.trim()))
                .filter(([name, url]) => name && url)
                .map(([name, url, subtitle = '', homepage = '', group = '']) => ({ id: old.get(name), name, url, subtitle, homepage, group }));
            touch();
        };
        area.addEventListener('input', parse);
        return h('div', {},
            field('방송국', area, 'MP3/AAC/Ogg(Icecast/SHOUTcast)·HLS 인터넷 라디오 주소. 곡 정보를 보내는 방송국은 지금 나오는 곡과 앨범 표지가 보입니다. '
                + '분류를 적으면 방송국 화면에서 분류별로 골라 볼 수 있습니다. 한국 지상파·지역 라디오는 소스 종류 [공중파 라디오]를 쓰세요.'));
    }

    /**
     * 팟캐스트 프로그램(RSS 피드) 목록: RSS 주소를 넣거나, 이름으로 찾아서(iTunes 검색) 더한다. OPML로 한꺼번에 넣고 뺄 수 있다.
     * 넣기 전에 서버가 피드를 받아 보고 이름을 채운다 (/api/admin/podcast/probe)
     */
    function feedEditor(src) {
        src.feeds = src.feeds || [];
        const listBox = h('div', { class: 'feed-list' });
        const paint = () => {
            clear(listBox);
            if (!src.feeds.length) listBox.appendChild(h('span', { class: 'muted', text: '아직 프로그램이 없습니다. 아래에서 찾거나 RSS 주소를 넣으세요.' }));
            src.feeds.forEach((f, i) => {
                const swap = (d) => {
                    const j = i + d;
                    if (j < 0 || j >= src.feeds.length) return;
                    [src.feeds[i], src.feeds[j]] = [src.feeds[j], src.feeds[i]];
                    touch(); paint();
                };
                listBox.appendChild(h('div', { class: 'feed-row' },
                    icon('podcast'),
                    h('div', { class: 'feed-name' }, h('b', { text: f.title || '(이름 모름)' }), h('small', { class: 'muted', text: f.url })),
                    h('button', { class: 'icon-btn', type: 'button', title: '위로', on: { click: () => swap(-1) } }, icon('arrow-up')),
                    h('button', { class: 'icon-btn', type: 'button', title: '아래로', on: { click: () => swap(1) } }, icon('arrow-down')),
                    h('button', { class: 'icon-btn danger', type: 'button', title: '빼기', on: { click: () => {
                        if (!confirm(`"${f.title || f.url}" 프로그램을 뺄까요? (저장하면 들은 기록은 남고 목록에서만 빠집니다)`)) return;
                        src.feeds.splice(i, 1); touch(); paint();
                    } } }, icon('xmark'))));
            });
        };
        const have = (url) => src.feeds.some((f) => f.url === url);
        const addFeed = async (url, btn) => {
            url = (url || '').trim();
            if (!url) return false;
            if (have(url)) { toast('이미 들어 있는 프로그램입니다.'); return false; }
            if (btn) btn.disabled = true;
            try {
                const r = await api('/api/admin/podcast/probe', { method: 'POST', json: { url } });
                if (have(r.url)) { toast('이미 들어 있는 프로그램입니다.'); return false; }
                src.feeds.push({ url: r.url, title: r.title });
                touch(); paint();
                toast(`"${r.title}" (에피소드 ${r.count}개)를 넣었습니다. [저장]을 누르면 적용됩니다.`);
                return true;
            } catch (e) {
                toast(`넣지 못했습니다: ${e.message}`, 'error', 6000);
                return false;
            } finally {
                if (btn) btn.disabled = false;
            }
        };

        // RSS 주소로 넣기
        const urlIn = h('input', { class: 'input', placeholder: 'https://…/rss (RSS 주소 또는 프로그램 웹 페이지 주소)', spellcheck: false });
        const urlBtn = h('button', { class: 'btn btn-sm', type: 'button' }, icon('plus'), ' 넣기');
        const byUrl = async () => { if (await addFeed(urlIn.value, urlBtn)) urlIn.value = ''; };
        urlBtn.addEventListener('click', byUrl);
        urlIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); byUrl(); } });

        // 이름으로 찾기 (iTunes 팟캐스트 검색)
        const qIn = h('input', { class: 'input', type: 'search', placeholder: '프로그램 이름으로 찾기 (예: 김혜리의 필름클럽)' });
        const qBtn = h('button', { class: 'btn btn-sm', type: 'button' }, icon('magnifying-glass'), ' 찾기');
        const results = h('div', { class: 'feed-results' });
        const search = async () => {
            const q = qIn.value.trim();
            if (!q) return;
            qBtn.disabled = true;
            clear(results).appendChild(h('span', { class: 'muted' }, icon('circle-notch', 'fa-spin'), ' 찾는 중...'));
            try {
                const r = await api(`/api/admin/podcast/search?${new URLSearchParams({ q })}`);
                clear(results);
                if (!r.results.length) { results.appendChild(h('span', { class: 'muted', text: '찾은 프로그램이 없습니다.' })); return; }
                r.results.forEach((x) => {
                    const b = h('button', { class: 'btn btn-sm', type: 'button', disabled: have(x.url) }, have(x.url) ? '들어 있음' : '넣기');
                    b.addEventListener('click', async () => { if (await addFeed(x.url, b)) { b.textContent = '들어 있음'; b.disabled = true; } });
                    results.appendChild(h('div', { class: 'feed-row', title: `RSS: ${x.url}` },
                        x.image ? h('img', { class: 'feed-art', src: x.image, alt: '', loading: 'lazy' }) : icon('podcast'),
                        h('div', { class: 'feed-name' }, h('b', { text: x.title }),
                            h('small', { class: 'muted', text: [x.author, x.genre, x.count ? `에피소드 ${x.count}개` : ''].filter(Boolean).join(' · ') }),
                            h('small', { class: 'muted feed-url', text: x.url })),
                        b));
                });
            } catch (e) {
                clear(results).appendChild(h('span', { class: 'muted error', text: `찾기 실패: ${e.message}` }));
            } finally {
                qBtn.disabled = false;
            }
        };
        qBtn.addEventListener('click', search);
        qIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); search(); } });

        // OPML (다른 팟캐스트 앱의 구독 목록) 가져오기·내보내기
        const opmlIn = h('input', { type: 'file', accept: '.opml,.xml,text/xml,application/xml', class: 'hidden' });
        opmlIn.addEventListener('change', async () => {
            const file = opmlIn.files[0];
            opmlIn.value = '';
            if (!file) return;
            const doc = new DOMParser().parseFromString(await file.text(), 'text/xml');
            const outs = [...doc.querySelectorAll('outline[xmlUrl], outline[xmlurl]')]
                .map((o) => ({ url: (o.getAttribute('xmlUrl') || o.getAttribute('xmlurl') || '').trim(), title: o.getAttribute('title') || o.getAttribute('text') || '' }))
                .filter((x) => /^https?:\/\//.test(x.url) && !have(x.url));
            if (!outs.length) { toast('OPML에서 새로 넣을 프로그램을 찾지 못했습니다.'); return; }
            src.feeds.push(...outs);
            touch(); paint();
            toast(`OPML에서 ${outs.length}개를 넣었습니다. [저장]을 누르면 적용됩니다.`);
        });
        const exportOpml = () => {
            const esc = (v) => String(v).replace(/[<>&"]/g, (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;' }[c]));
            const body = src.feeds.map((f) => `    <outline type="rss" text="${esc(f.title || f.url)}" title="${esc(f.title || f.url)}" xmlUrl="${esc(f.url)}"/>`).join('\n');
            const xml = `<?xml version="1.0" encoding="UTF-8"?>\n<opml version="2.0">\n  <head><title>${esc(src.name || '팟캐스트')}</title></head>\n  <body>\n${body}\n  </body>\n</opml>\n`;
            const a = h('a', { href: URL.createObjectURL(new Blob([xml], { type: 'text/x-opml' })), download: 'podcasts.opml' });
            document.body.appendChild(a); a.click(); a.remove();
        };

        paint();
        return h('div', {},
            h('div', { class: 'field' }, h('span', { class: 'field-label', text: '프로그램' }), listBox),
            h('div', { class: 'field' }, h('span', { class: 'field-label', text: '찾아서 넣기' }),
                h('div', { class: 'row-inline' }, qIn, qBtn), results,
                h('span', { class: 'field-hint', text: 'Apple 팟캐스트 목록(iTunes 검색)에서 찾습니다. 팟빵·스포티파이 전용 프로그램은 RSS 주소를 직접 넣어 주세요.' })),
            h('div', { class: 'field' }, h('span', { class: 'field-label', text: 'RSS 주소로 넣기' }), h('div', { class: 'row-inline' }, urlIn, urlBtn),
                h('span', { class: 'field-hint', text: '프로그램 웹 페이지(팟빵 채널 페이지 등) 주소를 넣어도 그 페이지에 있는 RSS 링크를 찾아 봅니다. 찾은 결과의 RSS가 없는 주소(404)여도 그 프로그램 페이지에서 새 RSS를 찾아 봅니다.' })),
            h('div', { class: 'toolbar' },
                h('button', { class: 'btn btn-sm', type: 'button', on: { click: () => opmlIn.click() } }, icon('file-import'), ' OPML 가져오기'),
                h('button', { class: 'btn btn-sm', type: 'button', disabled: !src.feeds.length, on: { click: exportOpml } }, icon('file-export'), ' OPML 내보내기'),
                opmlIn,
                h('span', { class: 'field-hint', text: '다른 팟캐스트 앱의 구독 목록(OPML)을 한꺼번에 넣거나 꺼냅니다.' })));
    }

    /** 도로 CCTV: 국가교통정보센터 인증키 + 도로 종류 + 지역 + 영상 주소 종류 */
    function cctvEditor(src) {
        src.roads = src.roads || ['ex', 'its'];
        const roadChk = (road, label) => {
            const c = h('input', { type: 'checkbox', checked: src.roads.includes(road) });
            c.addEventListener('change', () => {
                src.roads = ['ex', 'its'].filter((r) => (r === road ? c.checked : src.roads.includes(r)));
                touch();
            });
            return h('label', { class: 'check' }, c, ` ${label}`);
        };
        const regions = [['all', '전국'], ['seoul', '서울'], ['gyeonggi', '경기·인천'], ['gangwon', '강원'], ['chungcheong', '충청·대전·세종'],
            ['jeolla', '전라·광주'], ['gyeongsang', '경상·부산·대구·울산'], ['jeju', '제주'], ['custom', '직접 지정 (경도·위도 범위)']];
        const regionSel = h('select', { class: 'select' }, regions.map(([v, label]) => h('option', { value: v, text: label, selected: (src.region || 'all') === v })));
        const boxIn = h('input', { class: 'input', value: src.box || '', placeholder: '최소경도, 최대경도, 최소위도, 최대위도 (예: 126.9, 127.1, 37.4, 37.6)' });
        const boxRow = h('div', { class: regionSel.value === 'custom' ? '' : 'hidden' }, boxIn);
        regionSel.addEventListener('change', () => { src.region = regionSel.value; boxRow.classList.toggle('hidden', regionSel.value !== 'custom'); touch(); });
        boxIn.addEventListener('input', () => { src.box = boxIn.value; touch(); });
        const typeSel = h('select', { class: 'select' }, [['1', '실시간 스트리밍 (HLS)'], ['4', '실시간 스트리밍 (HLS, https 주소)']]
            .map(([v, label]) => h('option', { value: v, text: label, selected: String(src.cctv_type || '1') === v })));
        typeSel.addEventListener('change', () => { src.cctv_type = typeSel.value; touch(); });
        return h('div', {},
            field('인증키 (국가교통정보센터 오픈데이터)', bindInput(src, 'api_key', h('input', {
                class: 'input', type: 'password', value: '', autocomplete: 'off',
                placeholder: src.has_api_key ? '저장된 키 사용 중 (바꿀 때만 입력)' : 'its.go.kr에서 발급받은 인증키',
            })), 'its.go.kr 회원가입 → 오픈데이터 → CCTV 정보에서 무료로 신청합니다. 키는 이 서버에만 저장되고 브라우저로 내려오지 않습니다.'),
            h('div', { class: 'field' }, h('span', { class: 'field-label', text: '도로' }),
                h('div', { class: 'row-inline' }, roadChk('ex', '고속도로'), roadChk('its', '국도'))),
            field('지역', regionSel, '고른 지역 안의 CCTV만 가져옵니다. 전국은 수천 개라 목록이 깁니다 (도로별로 골라 볼 수 있음).'),
            boxRow,
            field('영상 종류', typeSel, '영상이 안 나오면 https 주소 쪽으로 바꿔 보세요. 영상 주소는 몇 분마다 새로 받습니다.'));
    }

    /**
     * 북마크 [채팅 주소 보내기]: 서버가 사이트를 열 수 없을 때(망에서 막힘 등), 내 브라우저로 연 사이트 페이지에서 채팅 주소
     * (채팅 호스트가 들어간 iframe src, 없으면 페이지 HTML에서)를 찾아 이 YMPlayer의 #/chat-set으로 넘긴다
     */
    function chatBookmarklet(src) {
        const saved = registry.config.sources.find((x) => x.id === src.id);
        const host = (saved && saved.chat_host) || '';
        const wrap = h('div', { class: 'field' }, h('span', { class: 'field-label', text: '북마크로 채팅 주소 보내기' }));
        if (!saved || !host) {
            wrap.appendChild(h('span', { class: 'field-hint', text: '채팅 주소의 호스트를 넣고 [저장]하면 여기에 북마크 버튼이 나옵니다.' }));
            return wrap;
        }
        const code = `(()=>{const H=${JSON.stringify(host)},B=${JSON.stringify(location.origin)},S=${JSON.stringify(src.id)};`
            + 'const ok=(u)=>{try{const x=new URL(u,location.href);return /^https?:$/.test(x.protocol)&&(x.hostname===H||x.hostname.endsWith("."+H))?x.href:""}catch(e){return ""}};'
            + 'let u="";for(const f of document.querySelectorAll("iframe[src]")){u=ok(f.getAttribute("src"));if(u)break}'
            + 'if(!u){for(const m of document.documentElement.innerHTML.replace(/&amp;/g,"&").matchAll(/https?:\\/\\/[^\\s"\\x27<>\\\\]+/g)){u=ok(m[0]);if(u)break}}'
            + 'if(!u){alert("이 페이지에서 "+H+" 채팅 주소를 찾지 못했습니다.");return}'
            + 'window.open(B+"/#/chat-set?sid="+encodeURIComponent(S)+"&url="+encodeURIComponent(u),"_blank")})()';
        const link = h('a', { class: 'btn btn-sm chat-bookmarklet', href: `javascript:${encodeURIComponent(code)}`, draggable: 'true',
            title: '북마크바로 끌어다 놓으세요', on: { click: (e) => { e.preventDefault(); toast('이 버튼을 브라우저 북마크바로 끌어다 놓은 뒤, 채팅이 있는 사이트 페이지에서 누르세요.'); } } },
        icon('bookmark'), ` 채팅 주소 보내기 (${src.name || 'IPTV'})`);
        const sent = h('span', { class: 'field-hint' });
        wrap.append(link, h('span', { class: 'field-hint', text: '이 버튼을 북마크바로 끌어다 놓고, 채팅이 보이는 사이트 페이지를 내 브라우저로 연 채 누르면 '
            + '그 페이지에서 채팅 주소를 찾아 이 YMPlayer에 저장합니다 (서버가 그 사이트에 접속할 수 없을 때 - 서버는 사이트를 열지 않음). '
            + '채팅 주소가 바뀌면 다시 누르세요. 보낸 주소는 서버가 찾은 것보다 새것이면 그것을 씁니다.' }), sent);
        return wrap;
    }

    function bindInput(src, key, input, kind = 'value') {
        input.addEventListener(kind === 'checked' ? 'change' : 'input', () => { src[key] = input[kind]; touch(); });
        return input;
    }

    /**
     * 가져올 라이브러리 체크 목록. 서버에 저장된 소스만 목록을 받아올 수 있다(토큰이 서버에 있어서).
     * 체크를 끈 것만 hidden_libraries에 남기므로 나중에 Plex에 생긴 새 라이브러리는 기본으로 보인다.
     */
    function libraryPicker(src) {
        const box = h('div', { class: 'lib-picker' });
        // field()는 <label>이라 안에 체크박스 여러 개를 넣으면 제목을 눌러도 첫 체크박스가 바뀐다 -> div로
        const wrap = h('div', { class: 'field' },
            h('span', { class: 'field-label', text: '가져올 라이브러리' }), box,
            h('span', { class: 'field-hint', text: '체크를 끈 라이브러리는 사이드바·홈·검색에 나오지 않습니다.' }));
        const saved = registry.config.sources.some((s) => s.id === src.id);
        if (!saved) {
            box.appendChild(h('span', { class: 'muted', text: '먼저 [저장]하면 이 서버의 라이브러리 목록이 나옵니다.' }));
            return wrap;
        }
        box.appendChild(h('span', { class: 'muted' }, icon('circle-notch', 'fa-spin'), ' 라이브러리 목록을 불러오는 중...'));
        new PlexProvider(src, registry.config.client_id).getLibraries({ all: true }).then((libs) => {
            clear(box);
            if (!libs.length) {
                box.appendChild(h('span', { class: 'muted', text: '볼 수 있는 라이브러리(영화/TV/음악)가 없습니다.' }));
                return;
            }
            const hidden = new Set((src.hidden_libraries || []).map(String));
            libs.forEach((lib) => {
                const chk = h('input', { type: 'checkbox', checked: !hidden.has(lib.id) });
                chk.addEventListener('change', () => {
                    if (chk.checked) hidden.delete(lib.id); else hidden.add(lib.id);
                    src.hidden_libraries = [...hidden];
                    touch();
                });
                box.appendChild(h('label', { class: 'check lib-check' }, chk, icon(lib.icon), ` ${lib.title}`));
            });
        }).catch((e) => {
            clear(box).appendChild(h('span', { class: 'muted error', text: `라이브러리 목록을 못 불러왔습니다: ${e.message}` }));
        });
        return wrap;
    }

    /**
     * 텔레그램 로그인 + 볼 채널 고르기. 서버에 저장된 소스(API ID/Hash가 서버에 있음)만 가능.
     * 로그인: [인증 코드 받기] -> 텔레그램 앱으로 온 코드 입력 -> (2단계 인증이면) 비밀번호
     */
    function telegramLogin(src) {
        const box = h('div', { class: 'tg-login' });
        const wrap = h('div', { class: 'field' }, h('span', { class: 'field-label', text: '로그인과 채널' }), box);
        if (!registry.config.sources.some((x) => x.id === src.id)) {
            box.appendChild(h('span', { class: 'muted', text: 'API ID/Hash를 넣고 먼저 [저장]하면 여기서 로그인할 수 있습니다.' }));
            return wrap;
        }
        const base = `/api/tg/${encodeURIComponent(src.id)}`;
        const say = (text, cls = 'muted') => h('span', { class: cls, text });

        const showChannels = async () => {
            const list = h('div', { class: 'lib-picker' }, say('채널 목록을 불러오는 중...'));
            box.appendChild(h('div', { class: 'field' },
                h('span', { class: 'field-label', text: '볼 채널 (체크한 채널이 라이브러리처럼 보입니다)' }), list));
            try {
                const { channels } = await api(`${base}/channels`);
                clear(list);
                if (!channels.length) { list.appendChild(say('들어가 있는 채널/그룹이 없습니다.')); return; }
                const chosen = new Map((src.channels || []).map((c) => [String(c.id), c]));
                channels.forEach((c) => {
                    const id = String(c.id);
                    const chk = h('input', { type: 'checkbox', checked: chosen.has(id) });
                    // 채널 종류: 영상만 보이게(사진 숨김) / 사진만 / 웹툰(zip·cbz 압축 파일을 웹툰 보기로) / 책(PDF·EPUB만) / 영상+사진
                    // / 영상+mp4 주소(영상 파일과, mp4 주소만 적은 글 - 서버가 그 주소를 중계해 재생)
                    const kindSel = h('select', { class: 'select select-sm', title: '이 채널에서 보여 줄 것' },
                        [['', '영상+사진'], ['video', '영상만'], ['image', '사진만'], ['webtoon', '웹툰(압축 파일)'], ['doc', '책(PDF·EPUB)'], ['music', '음악(mp3·flac 등)'], ['videolink', '영상+mp4 주소']].map(([v, label]) =>
                            h('option', { value: v, text: label, selected: ((chosen.get(id) || {}).kind || '') === v })));
                    // 시리즈(회차 묶음) 상세의 회차 순서
                    const orderSel = h('select', { class: 'select select-sm', title: '시리즈 회차 목록 순서' },
                        [['asc', '1화부터'], ['desc', '최신 회차부터']].map(([v, label]) =>
                            h('option', { value: v, text: label, selected: ((chosen.get(id) || {}).ep_order || 'asc') === v })));
                    // 화면에 보일 이름 (사이드바·홈·라이브러리). 비우면 텔레그램 채널 이름 그대로
                    const nameIn = h('input', { class: 'input input-sm tg-ch-name', value: (chosen.get(id) || {}).name || '',
                        placeholder: c.title, maxlength: 200, title: '화면에 보일 이름 (비우면 텔레그램 채널 이름)' });
                    // 숨김: 라이브러리 칩·홈·검색에 안 보이고, Plex·Shyni에서 재생할 곳 고를 때(같은 영상)에만 쓰인다
                    const hideChk = h('input', { type: 'checkbox', checked: !!(chosen.get(id) || {}).hidden });
                    const hideBox = h('label', { class: 'check tg-ch-hide', title: '숨김 - 라이브러리 목록·홈·검색에 안 보이고, 재생할 곳 고르기에만 쓰입니다' },
                        hideChk, ' 숨김');
                    const lock = () => { kindSel.disabled = orderSel.disabled = nameIn.disabled = hideChk.disabled = !chk.checked; };
                    lock();
                    const save = () => {
                        if (chk.checked) {
                            const name = nameIn.value.trim();
                            chosen.set(id, { id: c.id, title: c.title, ...(name && name !== c.title ? { name } : {}),
                                ...(kindSel.value ? { kind: kindSel.value } : {}),
                                ...(orderSel.value === 'desc' ? { ep_order: 'desc' } : {}),
                                ...(hideChk.checked ? { hidden: true } : {}) });
                        } else chosen.delete(id);
                        lock();
                        src.channels = [...chosen.values()];
                        touch();
                    };
                    chk.addEventListener('change', save);
                    kindSel.addEventListener('change', save);
                    orderSel.addEventListener('change', save);
                    hideChk.addEventListener('change', save);
                    nameIn.addEventListener('input', save);
                    list.appendChild(h('div', { class: 'lib-check-row' },
                        h('label', { class: 'check lib-check', title: c.username ? `@${c.username}` : '' },
                            chk, icon(c.kind === 'group' ? 'users' : 'bullhorn'), ` ${c.title}`),
                        chatIdTag(c.id), nameIn, kindSel, orderSel, hideBox));
                });
            } catch (e) {
                clear(list).appendChild(say(`채널 목록 실패: ${e.message}`, 'muted error'));
            }
        };

        const render = async () => {
            clear(box).appendChild(say('상태 확인 중...'));
            let st;
            try { st = await api(`${base}/status`); } catch (e) { st = { authorized: false, error: e.message }; }
            clear(box);
            if (st.fast_crypto === false) {
                box.appendChild(say('서버에 cryptg가 없어 텔레그램 영상이 느립니다. 서버에서 '
                    + '`.venv/bin/pip install -r requirements.txt` 후 재시작하세요.', 'muted error'));
            }
            if (st.authorized) {
                box.appendChild(h('div', { class: 'row-inline' },
                    h('span', { class: 'tg-status ok' }, icon('circle-check'), ` ${st.name || '로그인됨'} (으)로 로그인됨`),
                    h('button', {
                        class: 'btn btn-sm',
                        on: { click: async () => {
                            if (!confirm('이 서버의 텔레그램 로그인을 끊을까요? (텔레그램 "활성 세션"에서도 빠집니다)')) return;
                            try { await api(`${base}/logout`, { method: 'POST' }); } catch (e) { toast(e.message, 'error'); }
                            render();
                        } },
                    }, icon('right-from-bracket'), ' 로그아웃')));
                showChannels();
                return;
            }
            if (st.error) box.appendChild(say(st.error, 'muted error'));
            const phoneIn = h('input', { class: 'input', value: src.phone || st.phone || '', placeholder: '+821012345678' });
            const codeIn = h('input', { class: 'input', placeholder: '텔레그램 앱으로 온 인증 코드', inputmode: 'numeric', autocomplete: 'one-time-code' });
            const pwIn = h('input', { class: 'input', type: 'password', placeholder: '2단계 인증 비밀번호', autocomplete: 'current-password' });
            const codeRow = h('div', { class: 'row-inline hidden' }, codeIn);
            const pwRow = h('div', { class: 'row-inline hidden' }, pwIn);
            const run = async (btn, fn) => {
                btn.disabled = true;
                try { await fn(); } catch (e) { toast(e.message, 'error', 6000); } finally { btn.disabled = false; }
            };
            const sendBtn = h('button', { class: 'btn btn-sm', text: '인증 코드 받기' });
            sendBtn.addEventListener('click', () => run(sendBtn, async () => {
                await api(`${base}/code`, { method: 'POST', json: { phone: phoneIn.value.trim() } });
                codeRow.classList.remove('hidden');
                codeIn.focus();
                toast('텔레그램 앱(또는 SMS)으로 인증 코드를 보냈습니다.');
            }));
            const signBtn = h('button', { class: 'btn btn-sm btn-accent', text: '로그인' });
            signBtn.addEventListener('click', () => run(signBtn, async () => {
                const res = await api(`${base}/sign-in`, { method: 'POST', json: { code: codeIn.value.trim() } });
                if (res.password_required) { pwRow.classList.remove('hidden'); pwIn.focus(); toast('2단계 인증 비밀번호를 넣어 주세요.'); return; }
                toast('텔레그램에 로그인했습니다.', 'success');
                render();
            }));
            const pwBtn = h('button', { class: 'btn btn-sm btn-accent', text: '확인' });
            pwBtn.addEventListener('click', () => run(pwBtn, async () => {
                await api(`${base}/sign-in`, { method: 'POST', json: { password: pwIn.value } });
                toast('텔레그램에 로그인했습니다.', 'success');
                render();
            }));
            codeRow.appendChild(signBtn);
            pwRow.appendChild(pwBtn);
            box.append(h('div', { class: 'row-inline' }, phoneIn, sendBtn), codeRow, pwRow,
                say('비밀번호는 이 서버를 거쳐 텔레그램으로 바로 넘어가고 저장되지 않습니다. 로그인 세션만 서버에 남습니다.'));
        };
        render();
        return wrap;
    }

    function draw() {
        clear(list);
        // 하위 탭 (소스 수와 함께)
        clear(srcTabs).append(...SRC_TYPES.map(([t, ic, label]) => {
            const n = drafts.filter((d) => d.type === t).length;
            return h('button', {
                class: `tab${t === srcType ? ' active' : ''}`, role: 'tab', on: { click: () => showSrcType(t) },
            }, icon(ic), ` ${label}`, n ? h('span', { class: 'tab-count', text: String(n) }) : null);
        }));
        if (!drafts.some((d) => d.type === srcType)) {
            const label = SRC_TYPES.find(([t]) => t === srcType)[2];
            list.appendChild(h('div', { class: 'empty small' }, h('p', { text: `${label} 소스가 없습니다. 위 버튼으로 추가하세요.` })));
        }
        drafts.forEach((src, i) => {
            if (src.type !== srcType) return;
            const isPlex = src.type === 'plex';
            const isTg = src.type === 'telegram';
            const isRadio = src.type === 'radio';
            const isPod = src.type === 'podcast';
            const isCctv = src.type === 'cctv';
            const isReading = src.type === 'brunch' || src.type === 'recipe';
            const isKr = src.type === 'kradio';
            const isBo = src.type === 'bookoasis';
            const fields = src.type === 'shyni' ? shyniFields(src) : isBo ? bookoasisFields(src) : isKr ? [kradioLogos(src)] : isReading ? [h('p', { class: 'field-hint', text: src.type === 'brunch'
                ? '설정할 것이 없습니다. 브런치 연재 목록과 글은 서버가 brunch.co.kr에서 받아 보여 줍니다 (서버에서 인터넷 연결 필요).'
                : '설정할 것이 없습니다. 레시피는 서버가 www.10000recipe.com에서 받아 보여 줍니다 (서버에서 인터넷 연결 필요).' })]
                : isCctv ? [cctvEditor(src)] : isPod ? [feedEditor(src)] : isRadio ? [stationEditor(src)] : isTg ? [
                h('div', { class: 'row-2' },
                    field('API ID', bindInput(src, 'api_id', h('input', { class: 'input', value: src.api_id || '', placeholder: '숫자', inputmode: 'numeric' }))),
                    field('API Hash', bindInput(src, 'api_hash', h('input', {
                        class: 'input', type: 'password', value: src.api_hash || '', autocomplete: 'off',
                        placeholder: src.has_api_hash ? '저장된 값 사용 중 (바꿀 때만 입력)' : '32자리',
                    })))),
                h('span', { class: 'field-hint' }, 'my.telegram.org → API development tools에서 발급합니다. 바꾼 뒤에는 먼저 [저장]하세요.'),
                field('전화번호', bindInput(src, 'phone', h('input', { class: 'input', value: src.phone || '', placeholder: '+821012345678 (국가번호 포함)' }))),
                field('작품 정보 - TMDB API 키 (선택)', bindInput(src, 'tmdb_key', h('input', {
                    class: 'input', type: 'password', value: '', autocomplete: 'off',
                    placeholder: src.has_tmdb_key ? '저장된 키 사용 중 (바꿀 때만 입력)' : 'API 키(32자) 또는 읽기 액세스 토큰',
                })), 'themoviedb.org 가입 → 설정 > API에서 무료로 발급. 넣으면 영상·시리즈 상세에 포스터·줄거리·출연진·회차 제목을 붙입니다.'),
                telegramLogin(src),
            ] : isPlex ? [
                field('서버 주소', bindInput(src, 'url', h('input', { class: 'input', value: src.url || '', placeholder: 'http://192.168.0.10:32400' }))),
                field('토큰 (X-Plex-Token)', bindInput(src, 'token', h('input', {
                    class: 'input', type: 'password', value: src.token || '', autocomplete: 'off',
                    placeholder: src.has_token ? '저장된 토큰 사용 중 (바꿀 때만 입력)' : 'Plex 토큰',
                }))),
                h('label', { class: 'check' }, bindInput(src, 'verify_ssl', h('input', { type: 'checkbox', checked: src.verify_ssl !== false }), 'checked'),
                    ' HTTPS 인증서 확인 (자체 서명 인증서면 끄기)'),
                libraryPicker(src),
            ] : [
                field('M3U 주소', bindInput(src, 'm3u', h('textarea', {
                    class: 'input url-list', rows: Math.max(2, (src.m3u || '').split('\n').length), spellcheck: false, text: src.m3u || '',
                    placeholder: 'https://iptv-org.github.io/iptv/countries/kr.m3u\n(여러 개면 한 줄에 하나씩)',
                })), '여러 개를 넣으면 한 채널 목록으로 합칩니다. 같은 채널은 위 주소의 것을 쓰고, 아래 주소는 예비로 둡니다.'),
                field('EPG(XMLTV) 주소', bindInput(src, 'epg', h('textarea', {
                    class: 'input url-list', rows: Math.max(1, (src.epg || '').split('\n').length), spellcheck: false, text: src.epg || '',
                    placeholder: '선택 - .xml 또는 .xml.gz (여러 개면 한 줄에 하나씩)',
                })), '편성표 채널 매칭: tvg-id → 채널 표시명 순서로 찾습니다.'),
                h('div', { class: 'row-2' },
                    field('채팅 패널 주소 (선택)', bindInput(src, 'chat_url', h('input', { class: 'input', value: src.chat_url || '', placeholder: 'https://… (공개 채팅 페이지)', spellcheck: false })),
                        '넣으면 아래 접두어로 시작하는 채널을 볼 때 재생 화면 오른쪽에 이 페이지를 띄웁니다 (보는 사람의 브라우저가 바로 엶).'),
                    field('적용할 채널 접두어', bindInput(src, 'chat_prefix', h('input', { class: 'input', value: src.chat_prefix || '', placeholder: '예: [스포츠] (비우면 모든 채널)' })),
                        '채널 이름이 이 글자로 시작할 때만. 비우면 이 소스의 모든 채널.')),
                h('details', { class: 'chat-find', open: !!(src.chat_site || src.chat_notice || src.chat_host) },
                    h('summary', { text: '채팅 주소가 자주 바뀌면: 사이트에서 찾기' }),
                    h('p', { class: 'field-hint', text: '위 "채팅 패널 주소"를 비워 두고 아래를 넣으면, 서버가 공지 채널의 최신 글에서 사이트 주소를 찾고 그 사이트 페이지에서 '
                        + '채팅 주소(아래 호스트가 들어간 주소)를 찾아 띄웁니다 (10분 기억, 패널의 새로고침 버튼은 다시 찾기). 사이트의 영상은 받지 않고, 찾은 채팅은 브라우저가 바로 엽니다.' }),
                    h('div', { class: 'row-2' },
                        field('주소 공지 텔레그램 채널', bindInput(src, 'chat_notice', h('input', { class: 'input', value: src.chat_notice || '', placeholder: 'https://t.me/s/채널이름', spellcheck: false }))),
                        field('채팅을 찾을 사이트 주소', bindInput(src, 'chat_site', h('input', { class: 'input', value: src.chat_site || '', placeholder: 'https://… (공지에서 못 찾으면 이 주소)', spellcheck: false })))),
                    field('채팅 주소의 호스트', bindInput(src, 'chat_host', h('input', { class: 'input', value: src.chat_host || '', placeholder: '예: bizchataicloud.com', spellcheck: false })),
                        '사이트 페이지에서 이 호스트가 들어간 주소만 채팅으로 띄웁니다.'),
                    chatBookmarklet(src)),
            ];
            // 같은 종류끼리만 자리를 바꾼다 (다른 탭의 소스를 건너뛰고 가장 가까운 같은 종류와)
            const move = (d) => {
                let j = i + d;
                while (j >= 0 && j < drafts.length && drafts[j].type !== src.type) j += d;
                if (j < 0 || j >= drafts.length) return;
                [drafts[i], drafts[j]] = [drafts[j], drafts[i]]; touch(); draw();
            };
            list.appendChild(h('div', { class: `src-card${src.enabled ? '' : ' disabled'}` },
                h('div', { class: 'src-head' },
                    h('span', { class: `src-type ${src.type}` },
                        icon(src.type === 'recipe' ? 'utensils' : src.type === 'brunch' ? 'mug-hot' : isKr ? 'tower-cell' : isBo ? 'book' : isCctv ? 'video' : isPod ? 'podcast' : isRadio ? 'radio' : isTg ? 'paper-plane' : isPlex ? 'server' : 'tower-broadcast'),
                        src.type === 'recipe' ? ' 레시피' : src.type === 'brunch' ? ' 브런치' : isKr ? ' 공중파 라디오' : isBo ? ' BookOasis' : isCctv ? ' CCTV' : isPod ? ' 팟캐스트' : isRadio ? ' 라디오' : isTg ? ' 텔레그램' : isPlex ? ' Plex' : ' IPTV'),
                    bindInput(src, 'name', h('input', { class: 'input src-name', value: src.name || '', placeholder: '이름' })),
                    sourceLook(src),
                    h('label', { class: 'check' }, bindInput(src, 'enabled', h('input', { type: 'checkbox', checked: !!src.enabled }), 'checked'), ' 사용'),
                    h('button', { class: 'icon-btn', title: '위로', on: { click: () => move(-1) } }, icon('arrow-up')),
                    h('button', { class: 'icon-btn', title: '아래로', on: { click: () => move(1) } }, icon('arrow-down')),
                    h('button', {
                        class: 'icon-btn danger', title: '삭제',
                        on: { click: () => { if (confirm(`"${src.name}" 소스를 지울까요?`)) { drafts.splice(i, 1); touch(); draw(); } } },
                    }, icon('trash'))),
                h('div', { class: 'src-fields' }, fields)));
        });
    }

    /** 소스 아이콘·색 (사이드바·화면 제목) - 비우면 소스 종류의 기본 아이콘·글자색 */
    function sourceLook(src) {
        const prev = h('span', { class: 'src-look-prev' });
        const paint = () => {
            prev.replaceChildren(icon(src.icon || 'shapes'));
            prev.style.color = src.color || '';
            prev.title = src.icon ? `아이콘: ${src.icon}` : '아이콘: 종류별 기본';
        };
        const sel = h('select', { class: 'select', title: '사이드바·화면 제목에 쓸 아이콘' },
            [['', '아이콘: 기본'], ...SOURCE_ICONS].map(([v, t]) => h('option', { value: v, text: t, selected: (src.icon || '') === v })));
        sel.addEventListener('change', () => { src.icon = sel.value; paint(); touch(); });
        const col = h('input', { type: 'color', value: src.color || '#e5a00d', title: '아이콘 색' });
        col.addEventListener('input', () => { src.color = col.value; paint(); touch(); });
        const reset = h('button', { class: 'icon-btn', type: 'button', title: '색 지우기 (기본 글자색)',
            on: { click: () => { src.color = ''; paint(); touch(); } } }, icon('eraser'));
        paint();
        return h('span', { class: 'src-look' }, prev, sel, col, reset);
    }

    /** 공중파 라디오: 채널 로고 (한 줄에 "채널 이름 | 그림 주소"). 없는 채널은 방송사 글자 로고를 그린다 */
    function kradioLogos(src) {
        const toText = (list) => (list || []).map((l) => `${l.name} | ${l.url}`).join('\n');
        const area = h('textarea', {
            class: 'input url-list', rows: Math.min(10, Math.max(3, (src.logos || []).length + 1)), spellcheck: false, text: toText(src.logos),
            placeholder: 'MBC FM4U | https://…/fm4u.png\n(채널 이름은 방송국 화면의 이름 그대로)',
        });
        area.addEventListener('input', () => {
            src.logos = area.value.split('\n').map((line) => line.split('|').map((x) => x.trim()))
                .filter(([name, url]) => name && /^https?:\/\//.test(url || '')).map(([name, url]) => ({ name, url }));
            touch();
        });
        const toNames = (list) => (list || []).map((n) => `${n.from} = ${n.to}`).join('\n');
        const names = h('textarea', {
            class: 'input url-list', rows: Math.min(10, Math.max(3, (src.names || []).length + 1)), spellcheck: false, text: toNames(src.names),
            placeholder: '광주MBC FM4U = 광주MBC FM4U 91.5\n(원래 이름 = 보여 줄 이름)',
        });
        names.addEventListener('input', () => {
            src.names = names.value.split('\n').map((line) => line.split('=').map((x) => x.trim()))
                .filter(([a, b]) => a && b && a !== b).map(([a, b]) => ({ from: a, to: b }));
            touch();
        });
        return h('div', {},
            h('p', { class: 'field-hint', text: '채널 목록은 서버가 github.com의 BSofDeath/radio.bsod.kr 저장소에서 받아 옵니다 (서버에서 인터넷 연결 필요). '
                + '방송국 화면 위쪽 단추로 지역과 즐겨찾기를 고르고, 카드의 별로 즐겨찾기를 넣고 뺍니다.' }),
            field('채널 이름 바꾸기 (선택)', names, '한 줄에 하나 "원래 이름 = 보여 줄 이름". 지역 방송의 주파수를 붙일 때 (예: 광주MBC FM4U = 광주MBC FM4U 91.5). '
                + '방송국 화면에서 카드의 연필(관리자)로도 바꿉니다. 주파수는 로고에도 나옵니다.'),
            field('채널 로고 (선택)', area, '한 줄에 하나 "채널 이름 | 그림 주소". 적지 않은 채널은 방송사 글자 로고(예: MBC FM4U 91.9)를 그립니다.'));
    }

    /** BookOasis 소스: 주소·계정·보여 줄 서재 + 연결 확인 */
    function bookoasisFields(src) {
        const SESSIONS = [['general', '책'], ['audiobook', '오디오북'], ['video', '영상'], ['adult', '성인 서재']];
        if (!Array.isArray(src.sessions)) src.sessions = ['general', 'audiobook', 'video'];
        const result = h('span', { class: 'field-hint' });
        const testBtn = h('button', { class: 'btn', type: 'button', on: { click: async () => {
            testBtn.disabled = true;
            result.textContent = '확인 중...';
            try {
                const r = await api('/api/admin/bookoasis/test', { method: 'POST', json: { id: src.id, url: src.url, username: src.username, password: src.password,
                    sessions: src.sessions, verify_ssl: src.verify_ssl !== false } });
                result.textContent = `연결됨 - ${SESSIONS.filter(([k]) => k in r.libraries)
                    .map(([k, label]) => `${label}: ${r.libraries[k] == null ? '볼 수 없음 (계정 권한 확인)' : `서재 ${r.libraries[k]}개`}`).join(', ')}`;
            } catch (e) {
                result.textContent = `실패: ${e.message}`;
            } finally {
                testBtn.disabled = false;
            }
        } } }, icon('plug'), ' 연결 확인');
        return [
            field('BookOasis 주소', bindInput(src, 'url', h('input', { class: 'input', value: src.url || '', placeholder: 'http://192.168.0.10:5050', spellcheck: false })),
                '이 서버(YMPlayer)에서 닿는 주소. 같은 기기면 http://127.0.0.1:포트'),
            h('div', { class: 'row-2' },
                field('계정', bindInput(src, 'username', h('input', { class: 'input', value: src.username || '', autocomplete: 'off', spellcheck: false }))),
                field('비밀번호', bindInput(src, 'password', h('input', {
                    class: 'input', type: 'password', value: src.password || '', autocomplete: 'new-password',
                    placeholder: src.has_password ? '저장된 비밀번호 사용 중 (바꿀 때만 입력)' : 'BookOasis 비밀번호',
                })))),
            h('div', { class: 'field' }, h('span', { class: 'field-label', text: '보여 줄 서재' }),
                h('div', { class: 'row-inline' }, SESSIONS.map(([key, label]) => h('label', { class: 'check' },
                    h('input', { type: 'checkbox', checked: src.sessions.includes(key), on: { change: (e) => {
                        src.sessions = SESSIONS.map(([k]) => k).filter((k) => (k === key ? e.target.checked : src.sessions.includes(k)));
                        touch();
                    } } }), ` ${label}`))),
                h('span', { class: 'field-hint', text: '그 계정이 BookOasis에서 볼 수 있는 것만 나옵니다. 성인 서재는 켰을 때만, 그리고 이 소스를 허락받은 YMPlayer 사용자 모두에게 보입니다.' })),
            h('label', { class: 'check' }, bindInput(src, 'verify_ssl', h('input', { type: 'checkbox', checked: src.verify_ssl !== false }), 'checked'),
                ' HTTPS 인증서 확인 (자체 서명 인증서면 끄기)'),
            h('div', { class: 'toolbar' }, testBtn, result),
        ];
    }

    /** Shyni 소스: 주소·계정·재생 방식 + 연결 확인 */
    function shyniFields(src) {
        const result = h('span', { class: 'field-hint' });
        const KIND = { movie: '영화', tv: 'TV', music: '음악', book: '책' };
        const saved = () => registry.config.sources.some((s) => s.id === src.id);
        // 2단계 인증: 인증 앱 코드를 한 번 넣으면 "이 기기 신뢰"로 로그인해 서버가 세션을 저장 (다음부터 안 물음)
        const code = h('input', { class: 'input shyni-code', inputmode: 'numeric', maxlength: 8, autocomplete: 'one-time-code', placeholder: '인증 코드 6자리' });
        const codeBox = h('span', { class: 'shyni-code-box', hidden: true }, code);   // (2단계 인증을 물으면 나타남)
        let pickerReload = null;
        const testBtn = h('button', { class: 'btn', type: 'button', on: { click: async () => {
            testBtn.disabled = true;
            result.textContent = '확인 중...';
            try {
                const r = await api('/api/admin/shyni/test', { method: 'POST', json: { id: src.id, url: src.url, username: src.username, password: src.password,
                    play_mode: src.play_mode, verify_ssl: src.verify_ssl !== false, totp_secret: src.totp_secret || '', totp_code: code.value.trim() } });
                result.textContent = `연결됨${r.version ? ` (Shyni ${r.version})` : ''} - 라이브러리 ${r.libraries}개`
                    + (Object.keys(r.kinds || {}).length ? ` (${Object.entries(r.kinds).map(([k, n]) => `${KIND[k] || k} ${n}`).join(', ')})` : '')
                    + (code.value.trim() && saved() ? ' · 2단계 인증 완료, 이 서버가 로그인을 유지합니다' : '');
                code.value = '';
                if (pickerReload) pickerReload();
            } catch (e) {
                const need = /2단계 인증 코드가 필요/.test(e.message);
                if (need) {
                    codeBox.hidden = false;
                    code.focus();
                    result.textContent = saved() ? '2단계 인증을 쓰는 계정입니다 - 인증 앱의 6자리 코드를 넣고 [연결 확인]을 다시 누르세요.'
                        : '2단계 인증을 쓰는 계정입니다 - 먼저 [저장]한 뒤 인증 앱의 코드를 넣고 [연결 확인]을 누르세요.';
                } else {
                    result.textContent = `실패: ${e.message}`;
                }
            } finally {
                testBtn.disabled = false;
            }
        } } }, icon('plug'), ' 연결 확인');
        code.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); testBtn.click(); } });
        const mode = h('select', { class: 'select', on: { change: (e) => { src.play_mode = e.target.value; touch(); } } },
            [['auto', '원본 먼저 (브라우저가 못 열면 Shyni 변환)'], ['hls', '항상 Shyni 변환 (HLS)']]
                .map(([v, label]) => h('option', { value: v, selected: (src.play_mode || 'auto') === v }, label)));
        return [
            field('Shyni 주소', bindInput(src, 'url', h('input', { class: 'input', value: src.url || '', placeholder: 'https://shyni.example.com', spellcheck: false })),
                '이 서버(YMPlayer)에서 닿는 주소. 같은 기기면 http://127.0.0.1:8000 처럼'),
            h('div', { class: 'row-2' },
                field('아이디', bindInput(src, 'username', h('input', { class: 'input', value: src.username || '', autocomplete: 'off', spellcheck: false }))),
                field('비밀번호', bindInput(src, 'password', h('input', {
                    class: 'input', type: 'password', value: src.password || '', autocomplete: 'new-password',
                    placeholder: src.has_password ? '저장된 비밀번호 사용 중 (바꿀 때만 입력)' : 'Shyni 비밀번호',
                })))),
            field('재생 방식', mode, '원본은 서버 부담이 없고 화질 그대로, 변환은 Shyni가 소리를 바꿔(영상은 그대로) 브라우저가 못 여는 파일도 재생합니다.'),
            h('label', { class: 'check' }, bindInput(src, 'verify_ssl', h('input', { type: 'checkbox', checked: src.verify_ssl !== false }), 'checked'),
                ' HTTPS 인증서 확인 (자체 서명 인증서면 끄기)'),
            h('details', { class: 'shyni-2fa', open: src.has_totp_secret ? true : null },
                h('summary', {}, '2단계 인증 (선택)'),
                h('p', { class: 'field-hint', text: '2단계 인증을 쓰는 계정이면 [연결 확인] 때 인증 앱의 6자리 코드를 한 번 넣으세요 - "이 기기 신뢰"로 로그인하고 '
                    + '이 서버가 로그인을 유지합니다(서버를 다시 켜도). Shyni에서 이 세션을 로그아웃시키면 그때 한 번 더 넣으면 됩니다.' }),
                field('TOTP 비밀 키 (선택)', bindInput(src, 'totp_secret', h('input', {
                    class: 'input', type: 'password', value: '', autocomplete: 'off', spellcheck: false,
                    placeholder: src.has_totp_secret ? '저장된 비밀 키 사용 중 (바꿀 때만 입력)' : '예: JBSWY3DPEHPK3PXP 또는 otpauth://… 주소',
                })), '2단계 인증을 켤 때 받은 비밀 키(QR의 secret)를 넣어 두면 코드를 이 서버가 스스로 만들어 언제든 다시 로그인합니다. '
                    + '비밀 키는 이 서버에만 저장되고 브라우저로는 안 나옵니다.'),
                src.has_totp_secret ? h('label', { class: 'check' }, bindInput(src, 'totp_secret_clear', h('input', { type: 'checkbox' }), 'checked'),
                    ' 저장된 비밀 키 지우기') : null,
                src.has_session ? h('p', { class: 'field-hint' }, icon('circle-check'), ' 이 서버가 Shyni 로그인을 유지하고 있습니다.') : null),
            h('div', { class: 'toolbar' }, testBtn, codeBox, result),
            shyniLibraryPicker(src, (fn) => { pickerReload = fn; }),
        ];
    }

    /** Shyni 가져올 라이브러리 (Plex와 같게: 체크를 끈 것만 hidden_libraries에 - 나중에 생긴 라이브러리는 기본으로 보인다) */
    function shyniLibraryPicker(src, onReload) {
        const ICON = { movie: 'film', tv: 'tv', show: 'tv', music: 'music', artist: 'music' };
        const box = h('div', { class: 'lib-picker' });
        const wrap = h('div', { class: 'field' },
            h('span', { class: 'field-label', text: '가져올 라이브러리' }), box,
            h('span', { class: 'field-hint', text: '체크를 끈 라이브러리는 사이드바·홈·검색에 나오지 않고 서버도 이어 주지 않습니다. 순서는 Shyni에서 정한 순서(영화·TV·음악만).' }));
        if (!registry.config.sources.some((s) => s.id === src.id)) {
            box.appendChild(h('span', { class: 'muted', text: '먼저 [저장]하면 이 Shyni의 라이브러리 목록이 나옵니다.' }));
            return wrap;
        }
        const load = () => {
        clear(box).appendChild(h('span', { class: 'muted' }, icon('circle-notch', 'fa-spin'), ' 라이브러리 목록을 불러오는 중...'));
        api('/api/admin/shyni/test', { method: 'POST', json: { id: src.id, url: src.url, username: src.username, password: src.password || '',
            verify_ssl: src.verify_ssl !== false } }).then((r) => {
            clear(box);
            const all0 = (r.list || []).filter((l) => ICON[String(l.type).toLowerCase()]);
            const feeds = all0.filter((l) => l.home_feed);
            const libs = all0.filter((l) => !l.home_feed);
            if (!libs.length) { box.appendChild(h('span', { class: 'muted', text: '볼 수 있는 라이브러리(영화/TV/음악)가 없습니다.' })); return; }
            const hidden = new Set((src.hidden_libraries || []).map(String));
            const all = h('label', { class: 'check lib-check lib-check-all' });
            const checks = libs.map((lib) => {
                const chk = h('input', { type: 'checkbox', checked: !hidden.has(lib.id) });
                chk.addEventListener('change', () => {
                    if (chk.checked) hidden.delete(lib.id); else hidden.add(lib.id);
                    src.hidden_libraries = [...hidden];
                    touch();
                });
                box.appendChild(h('label', { class: 'check lib-check' }, chk, icon(ICON[String(lib.type).toLowerCase()]), ` ${lib.name}`));
                return [lib.id, chk];
            });
            // 한 번에 모두 켜기·끄기
            const allChk = h('input', { type: 'checkbox', checked: checks.every(([, c]) => c.checked), on: { change: (e) => {
                checks.forEach(([id, c]) => { c.checked = e.target.checked; if (c.checked) hidden.delete(id); else hidden.add(id); });
                src.hidden_libraries = [...hidden];
                touch();
            } } });
            all.append(allChk, ' 모두');
            box.prepend(all);
            if (feeds.length) {
                box.appendChild(h('div', { class: 'muted lib-feed-note' }, icon('house'),
                    ` 홈 화면 전용 (Shyni 홈 섹션이 쓰는 보기 - 라이브러리에는 안 보이고 홈 줄로만): ${feeds.map((l) => l.name).join(', ')}`));
            }
        }).catch((e) => {
            clear(box).appendChild(h('span', { class: 'muted error', text: /2단계 인증 코드가 필요/.test(e.message)
                ? '2단계 인증을 쓰는 계정입니다 - 위에서 인증 앱의 코드를 넣고 [연결 확인]을 누르면 목록이 나옵니다.'
                : `라이브러리 목록을 못 불러왔습니다: ${e.message}` }));
        });
        };
        load();
        if (onReload) onReload(load);
        return wrap;
    }

    async function save() {
        saveBtn.disabled = true;
        try {
            const sources = drafts.map((s) => (pristine.get(s.id) === JSON.stringify(s) ? { id: s.id, type: s.type, keep: true } : s));
            const cfg = await api('/api/config', { method: 'PUT', json: { sources } });
            registry.config = cfg;
            drafts = cfg.sources.map((s) => ({ ...s, token: '' }));
            pristine = snapshot(drafts);
            await ctx.reloadProviders();
            dirty = false;
            saveBtn.classList.remove('pulse');
            toast('저장했습니다.', 'success');
            draw();
        } catch (e) {
            toast(`저장 실패: ${e.message}`, 'error', 6000);
        } finally {
            saveBtn.disabled = false;
        }
    }

    async function plexLogin() {
        let pin;
        try {
            pin = await api('/api/plex-auth/pin', { method: 'POST' });
        } catch (e) {
            return toast(`plex.tv 연결 실패: ${e.message}`, 'error');
        }
        const win = window.open(pin.auth_url, 'plexauth', 'width=600,height=720');
        const status = h('p', {}, icon('circle-notch', 'fa-spin'), ' 열린 창에서 Plex에 로그인하고 허용을 눌러 주세요...');
        const body = h('div', {}, status,
            h('p', { class: 'muted' }, '창이 안 열렸으면 ', h('a', { href: pin.auth_url, target: '_blank', rel: 'noopener', text: '여기를 눌러' }), ' 직접 여세요.'));
        const m = modal('Plex 계정으로 추가', body);
        const startedAt = Date.now();
        while (document.body.contains(m.el) && Date.now() - startedAt < 5 * 60 * 1000) {
            await new Promise((r) => setTimeout(r, 2000));
            let res;
            try { res = await api(`/api/plex-auth/pin/${pin.id}`); } catch (e) { continue; }
            if (!res.done) continue;
            if (win && !win.closed) win.close();
            clear(body);
            if (!res.servers.length) {
                body.appendChild(h('p', { text: '이 계정에서 접근할 수 있는 Plex 서버가 없습니다.' }));
                return;
            }
            body.appendChild(h('p', { text: '추가할 서버와 접속 주소를 고르세요. (같은 집 네트워크면 "로컬" 주소가 빠릅니다)' }));
            for (const sv of res.servers) {
                body.appendChild(h('div', { class: 'pick-server' },
                    h('b', {}, icon('server'), ` ${sv.name}`, sv.owned ? '' : ' (공유받음)'),
                    sv.connections.map((c) => h('button', {
                        class: 'btn btn-sm',
                        on: { click: () => {
                            add({ type: 'plex', name: sv.name, url: c.uri, token: sv.token, enabled: true, verify_ssl: true });
                            m.close();
                            toast('추가했습니다. [저장]을 눌러야 적용됩니다.');
                        } },
                    }, c.relay ? '릴레이' : c.local ? '로컬' : '원격', ` · ${c.uri}`))));
            }
            return;
        }
        if (document.body.contains(m.el)) { clear(body).appendChild(h('p', { text: '시간이 지나 로그인을 취소했습니다. 다시 시도해 주세요.' })); }
    }

    showSrcType(srcType);
    showTab((query && query.get('tab')) || storeGet('yp_settings_tab', 'sources'));
}

// 텔레그램 채널 id(목록에 쓰는 양수) -> Bot API·다른 프로그램에서 쓰는 chat_id (채널·슈퍼그룹은 -100을 붙인다)
const tgChatId = (id) => { const s = String(id || ''); return /^-/.test(s) ? s : `-100${s}`; };
function chatIdTag(id) {
    const cid = tgChatId(id);
    const el = h('code', { class: 'tg-chat-id', title: '클릭하면 chat_id 복사', text: cid });
    el.addEventListener('click', async (ev) => {
        ev.preventDefault(); ev.stopPropagation();
        try { await navigator.clipboard.writeText(cid); toast(`chat_id ${cid} 복사함`, 'success'); } catch (e) { toast(cid, 'info', 6000); }
    });
    return el;
}

const TYPE_ICON = { plex: 'server', iptv: 'tower-broadcast', telegram: 'paper-plane', radio: 'radio', podcast: 'podcast', cctv: 'video', brunch: 'mug-hot', recipe: 'utensils', bookoasis: 'book', kradio: 'tower-cell', shyni: 'star' };

function fmtUptime(sec) {
    const d = Math.floor(sec / 86400), hh = Math.floor((sec % 86400) / 3600), mm = Math.floor((sec % 3600) / 60);
    return d ? `${d}일 ${hh}시간` : hh ? `${hh}시간 ${mm}분` : `${mm}분`;
}

/** 상태 점검: 소스마다 실제로 연결해 보고 결과, 서버 정보, 최근 경고 */
async function renderStatus(pane) {
    const refresh = h('button', { class: 'btn btn-sm', on: { click: () => renderStatus(pane) } }, icon('rotate'), ' 다시 점검');
    clear(pane).append(h('div', { class: 'toolbar pane-toolbar' }, refresh),
        h('div', { class: 'loading' }, icon('circle-notch', 'fa-spin'), h('span', { text: '소스마다 연결해 보는 중...' })));
    let st;
    try { st = await api('/api/admin/status'); } catch (e) {
        pane.lastChild.replaceWith(h('p', { class: 'muted error', text: e.message }));
        return;
    }
    const sv = st.server;
    const rows = st.sources.map((s) => h('div', { class: `status-row ${s.ok === true ? 'ok' : s.ok === false ? 'bad' : 'off'}` },
        icon(s.ok === true ? 'circle-check' : s.ok === false ? 'circle-xmark' : 'circle-minus', 'status-icon'),
        h('span', { class: 'status-name' }, icon(TYPE_ICON[s.type] || 'circle'), ` ${s.name}`),
        h('span', { class: 'status-detail', text: s.detail }),
        s.ms ? h('span', { class: 'status-ms', text: `${s.ms}ms` }) : null));
    const facts = [
        ['버전', sv.version || '-'],
        ['가동 시간', fmtUptime(sv.uptime)],
        ['Python', sv.python],
        ['사용자', `${sv.users}명 (관리자 ${sv.admins})`],
        ['텔레그램', sv.telethon ? (sv.cryptg ? 'Telethon + cryptg (빠름)' : 'Telethon (cryptg 없음 - 느림)') : 'Telethon 없음'],
        ['동영상 캐시', sv.cache ? (sv.cache.enabled ? `${fmtBytes(sv.cache.bytes)} / ${fmtBytes(sv.cache.max_bytes)} · 영상 ${sv.cache.files}개` : '꺼 둠') : '-'],
        ['서버 변환 (ffmpeg)', sv.ffmpeg ? `있음 · 지금 ${sv.transcoding}개 변환 중` : '없음 - 텔레그램의 mkv·HEVC·AC-3 영상이 안 나올 수 있음 (sudo apt install ffmpeg)'],
        ['데이터 폴더', sv.data_dir],
    ];
    pane.lastChild.replaceWith(h('div', {},
        h('h3', { class: 'pane-title', text: '소스' }),
        h('div', { class: 'src-card status-list' }, rows.length ? rows : h('p', { class: 'muted', text: '소스가 없습니다.' })),
        h('h3', { class: 'pane-title', text: '서버' }),
        h('div', { class: 'src-card facts' }, facts.map(([k, v]) => h('div', { class: 'fact' }, h('span', { text: k }), h('b', { text: v })))),
        h('h3', { class: 'pane-title', text: '느린 요청 TOP 10' }),
        slowBox(st.slow || [], st.slow_since),
        h('h3', { class: 'pane-title', text: '업데이트 (GitHub)' }),
        updateBox(),
        selfUpdateBox(),
        h('h3', { class: 'pane-title', text: `최근 경고 (${st.warnings.length})` }),
        h('div', { class: 'src-card warn-list' }, st.warnings.length
            ? st.warnings.map((w) => h('div', { class: `warn-row ${w.level.toLowerCase()}` },
                h('span', { class: 'warn-time', text: new Date(w.time * 1000).toLocaleString() }),
                h('span', { class: 'warn-msg', text: w.message, title: w.logger })))
            : h('p', { class: 'muted', text: '서버를 켠 뒤로 경고가 없습니다.' }))));
}

/** 서버 로그: 최근 로그(메모리, 접속 기록 빼고)를 수준·찾을 말로 걸러 보기, 5초마다 새 줄, 파일로 받기 */
async function renderLogs(pane) {
    const state = { level: storeGet('yp_log_level', ''), q: '', last: 0, rows: [], live: true, timer: 0 };
    const levelSel = h('select', { class: 'select', on: { change: () => { state.level = levelSel.value; storeSet('yp_log_level', state.level); reload(); } } },
        [['', '전체 (INFO 이상)'], ['WARNING', '경고 이상'], ['ERROR', '오류만']].map(([v, t]) => h('option', { value: v, text: t, selected: v === state.level })));
    let qTimer = 0;
    const qInput = h('input', { class: 'input', type: 'search', placeholder: '찾을 말 (내용·모듈)', on: { input: () => {
        clearTimeout(qTimer); qTimer = setTimeout(() => { state.q = qInput.value.trim(); reload(); }, 300);
    } } });
    const liveBtn = h('button', { class: 'btn btn-sm', on: { click: () => { state.live = !state.live; drawLive(); } } });
    const drawLive = () => clear(liveBtn).append(icon(state.live ? 'pause' : 'play'), state.live ? ' 실시간 (5초)' : ' 멈춤');
    drawLive();
    const meta = h('span', { class: 'muted log-meta' });
    const list = h('div', { class: 'src-card log-list' });
    clear(pane).append(
        h('div', { class: 'toolbar pane-toolbar log-tools' }, levelSel, qInput, liveBtn,
            h('button', { class: 'btn btn-sm', on: { click: () => reload() } }, icon('rotate'), ' 새로고침'),
            h('a', { class: 'btn btn-sm', href: '/api/admin/logs/download', download: '' }, icon('download'), ' 파일 받기')),
        meta, list);
    const fmtTime = (t) => { const d = new Date(t * 1000); return `${d.toLocaleDateString()} ${d.toLocaleTimeString()}`; };
    const row = (it) => h('div', { class: `log-row ${it.level.toLowerCase()}` },
        h('span', { class: 'log-time', text: fmtTime(it.time) }),
        h('span', { class: 'log-level', text: it.level }),
        h('span', { class: 'log-logger', text: it.logger }),
        h('span', { class: 'log-msg', text: it.message }));
    const draw = (fresh, keep) => {
        meta.textContent = `서버를 켠 뒤 최근 ${keep}줄까지 보관 · 요청마다 찍히는 접속 기록은 빼고 · 새 줄이 위`;
        if (!state.rows.length) { clear(list).append(h('p', { class: 'muted', text: '보여 줄 로그가 없습니다.' })); return; }
        if (fresh === null) { clear(list).append(...state.rows.slice().reverse().map(row)); return; }
        if (list.querySelector('p.muted')) clear(list);
        fresh.forEach((it) => list.prepend(row(it)));
        while (list.childElementCount > 1500) list.lastChild.remove();
    };
    const fetchRows = async (after) => api(`/api/admin/logs?after=${after}&limit=1500&level=${encodeURIComponent(state.level)}&q=${encodeURIComponent(state.q)}`);
    async function reload() {
        try {
            const res = await fetchRows(0);
            state.rows = res.items; state.last = res.last; draw(null, res.keep);
        } catch (e) { clear(list).append(h('p', { class: 'muted error', text: e.message })); }
    }
    clearInterval(pane._logTimer);
    pane._logTimer = setInterval(async () => {
        if (!pane.isConnected || pane.classList.contains('hidden')) { clearInterval(pane._logTimer); return; }
        if (!state.live || document.hidden) return;
        try {
            const res = await fetchRows(state.last);
            state.last = res.last;
            if (res.items.length) { state.rows.push(...res.items); state.rows = state.rows.slice(-1500); draw(res.items, res.keep); }
        } catch { /* 다음 번에 다시 */ }
    }, 5000);
    await reload();
}

/** 서버가 응답을 만드는 데 오래 걸린 요청 (경로마다 평균이 큰 순, 서버를 켠 뒤로 - 영상·그림·화면 파일은 빼고) */
function slowBox(rows, since) {
    const fmt = (ms) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)}초` : `${ms}ms`);
    return h('div', { class: 'src-card slow-list' },
        rows.length ? [
            h('div', { class: 'slow-row slow-head' }, h('span', { text: '경로' }), h('span', { text: '평균' }), h('span', { text: '최대' }),
                h('span', { text: '횟수' }), h('span', { text: '1초 넘음' })),
            ...rows.map((r) => h('div', { class: `slow-row${r.avg_ms >= 1000 ? ' bad' : r.avg_ms >= 300 ? ' warn' : ''}` },
                h('span', { class: 'slow-route', text: r.route, title: r.route }), h('span', { text: fmt(r.avg_ms) }),
                h('span', { text: fmt(r.max_ms), title: r.max_at ? new Date(r.max_at * 1000).toLocaleString() : '' }),
                h('span', { text: String(r.count) }), h('span', { text: String(r.slow) }))),
            h('p', { class: 'field-hint', text: `${since ? new Date(since * 1000).toLocaleString() : '서버를 켠'} 뒤로 모은 것 · 재생 스트림·그림·화면 파일은 빼고 서버가 응답을 만드는 데 걸린 시간` }),
        ] : h('p', { class: 'muted', text: '아직 모은 것이 없습니다.' }));
}

/** GitHub에 새 버전이 있는지 (서버가 6시간마다 확인, [지금 확인]으로 바로) */
function updateBox() {
    const box = h('div', { class: 'src-card update-box' });
    const draw = (u, busy = false) => {
        const when = u.checked_at ? new Date(u.checked_at * 1000).toLocaleString() : '아직 확인 안 함';
        const state = u.error ? h('span', { class: 'error', text: `확인 실패: ${u.error}` })
            : !u.latest ? h('span', { class: 'muted', text: '아직 확인하지 않았습니다.' })
                : u.newer ? h('b', { class: 'update-new', text: `새 버전 ${u.latest}이(가) 있습니다` })
                    : h('span', { class: 'ok', text: '최신 버전입니다' });
        clear(box).append(
            h('div', { class: 'update-line' }, icon(u.newer ? 'circle-up' : 'code-branch'), ' ', state),
            h('div', { class: 'muted update-meta', text: `이 서버 ${u.current} · GitHub ${u.latest || '-'} · 마지막 확인 ${when}`
                + (u.enabled ? ' · 6시간마다 자동 확인' : ' · 자동 확인 꺼짐 (MP_UPDATE_CHECK=0)') }),
            h('div', { class: 'toolbar' },
                h('button', { class: 'btn btn-sm', disabled: busy, on: { click: async () => {
                    draw(u, true);
                    try { u = await api('/api/admin/update/check', { method: 'POST' }); setGithubInfo(u); } catch (e) { u = { ...u, error: e.message }; }
                    draw(u);
                } } }, icon(busy ? 'circle-notch' : 'rotate', busy ? 'fa-spin' : ''), busy ? ' 확인 중...' : ' 지금 확인'),
                u.newer ? h('button', { class: 'btn btn-sm btn-accent', on: { click: () => showGithubUpdate(u) } }, icon('download'), ' 업데이트 방법') : null,
                h('a', { class: 'btn btn-sm', href: u.repo || 'https://github.com/yume-script/ym_player', target: '_blank', rel: 'noopener' },
                    icon('arrow-up-right-from-square'), ' 저장소')));
    };
    box.appendChild(h('p', { class: 'muted', text: '불러오는 중...' }));
    api('/api/admin/update').then((u) => draw(u)).catch((e) => clear(box).appendChild(h('p', { class: 'muted error', text: e.message })));
    return box;
}

/**
 * 화면에서 업데이트 (venv/systemd 설치): 받을 변경 보기 · [지금 업데이트](git pull + 필요하면 pip + 새 코드 점검, 실패하면 되돌림
 * → 스스로 다시 시작) · [이전 버전으로]. 도커·git이 아닌 설치는 이유와 직접 할 명령을 보여 준다 (서버 selfupdate.py)
 */
function selfUpdateBox() {
    const box = h('div', { class: 'src-card selfupdate-box' }, h('p', { class: 'muted', text: '확인 중...' }));
    let timer = 0, wasRunning = false, waiting = false;
    const stop = () => { clearTimeout(timer); timer = 0; };
    const btn = (text, cls, onClick) => h('button', { class: `btn btn-sm${cls ? ` ${cls}` : ''}`, type: 'button', on: { click: onClick } }, text);
    const waitBack = (from) => {   // 다시 시작하는 동안 서버가 잠깐 끊긴다 - 돌아오면 새로고침
        if (waiting) return;
        waiting = true;
        const t0 = Date.now();
        let sawDown = false;
        const poll = () => {
            if (!document.body.contains(box)) return;
            fetch('/api/admin/update', { credentials: 'same-origin' }).then((r) => (r.ok ? r.json() : null)).then((u) => {
                if (u && u.current && u.current !== from) { toast(`${u.current}(으)로 다시 시작했습니다.`, 'success'); setTimeout(() => location.reload(), 800); return; }
                if (u && sawDown) { location.reload(); return; }
                if (!u) sawDown = true;
                if (Date.now() - t0 > 240000) { toast('다시 시작을 기다리다 멈췄습니다 - 서비스 상태를 확인하세요.', 'error'); return; }
                setTimeout(poll, 3000);
            }, () => { sawDown = true; setTimeout(poll, 3000); });
        };
        poll();
    };
    let current = '';
    api('/api/admin/update').then((u) => { current = u.current || ''; }).catch(() => {});
    const draw = (st) => {
        stop();
        clear(box);
        if (st.blocked) {
            box.append(h('p', { class: 'muted', text: `화면에서 업데이트할 수 없음: ${st.blocked}` }),
                h('p', { class: 'field-hint', text: '직접 하려면: cd 설치폴더 && git pull && sudo systemctl restart ym_player' }));
            return;
        }
        const behind = st.behind || [];
        box.append(h('div', { class: 'update-line' }, icon(behind.length ? 'circle-up' : 'code-branch'), ' ',
            st.fetch_error ? h('span', { class: 'error', text: 'GitHub 확인 실패' })
                : behind.length ? h('b', { class: 'update-new', text: `받을 변경 ${behind.length}개` }) : h('span', { class: 'ok', text: '받을 변경 없음 (최신)' })),
        h('div', { class: 'muted update-meta', text: `지금 코드 ${st.branch || ''} @ ${st.current || ''}`
            + (st.last && st.last.at ? ` · 마지막 화면 업데이트 ${new Date(st.last.at * 1000).toLocaleString()} (${st.last.result === 'ok' ? `${st.last.from || ''} → ${st.last.to || ''}` : st.last.result || ''})` : '') }));
        if (st.fetch_error) box.append(h('p', { class: 'muted error', text: st.fetch_error }));
        if (behind.length) {
            box.append(h('ul', { class: 'selfupdate-commits' }, ...behind.slice(0, 15).map((c) => h('li', {}, h('code', { text: c.sha }), ` ${c.title}`)),
                behind.length > 15 ? h('li', { class: 'muted', text: `... 외 ${behind.length - 15}개` }) : null));
        }
        if (st.dirty && st.dirty.length) box.append(h('p', { class: 'muted error', text: `설치 폴더에 직접 고친 파일이 있어 업데이트할 수 없습니다: ${st.dirty.join(', ')}` }));
        if (st.ahead) box.append(h('p', { class: 'muted', text: `GitHub에 없는 커밋 ${st.ahead}개가 있습니다 - 빨리 감기(ff)가 안 되면 업데이트하지 않습니다.` }));
        if ((st.busy || []).length && !st.running) box.append(h('p', { class: 'muted', text: `지금 하는 일 (업데이트하면 끊김): ${st.busy.join(' · ')}` }));
        if (st.running || st.restart || (st.log || []).length) box.append(h('pre', { class: 'selfupdate-log', text: (st.log || []).join('\n') || st.phase || '' }));
        const bar = h('div', { class: 'toolbar' });
        if (st.running || st.restart) bar.append(h('span', { class: 'muted', text: st.restart ? '다시 시작하는 중...' : '진행 중...' }));
        else {
            bar.append(btn('새 변경 확인', '', () => load(true)));
            if (behind.length && !(st.dirty || []).length) {
                bar.append(btn('지금 업데이트', 'btn-accent', () => {
                    let msg = `변경 ${behind.length}개를 받아 적용하고 YMPlayer를 다시 시작합니다 (잠깐 끊김).`;
                    if ((st.busy || []).length) msg += `\n\n지금 하는 일이 끊깁니다:\n- ${st.busy.join('\n- ')}`;
                    if (window.confirm(`${msg}\n\n계속할까요?`)) start('update');
                }));
            }
            if (st.prev) {
                bar.append(btn('이전 버전으로', '', () => {
                    if (window.confirm(`바로 전 버전(${st.prev_title || st.prev.slice(0, 7)})으로 되돌리고 다시 시작할까요?`)) start('rollback');
                }));
            }
        }
        box.append(bar);
        wasRunning = !!(st.running || st.restart);
        if (st.restart) { waitBack(current); return; }
        if (st.running) timer = setTimeout(() => load(false), 1500);
    };
    const start = (action) => api('/api/admin/selfupdate', { method: 'POST', json: { action } }).then(() => load(false), (e) => toast(e.message, 'error'));
    const load = (fetchNew) => api(`/api/admin/selfupdate${fetchNew ? '?fetch=1' : ''}`).then(draw, (e) => {
        if (wasRunning) { waitBack(current); return; }   // 다시 시작하느라 서버가 끊김
        draw({ blocked: e.message });
    });
    load(true);
    return box;
}

function fmtBytes(n) {
    if (!n) return '0';
    const gb = n / 1024 ** 3;
    return gb >= 1 ? `${gb.toFixed(gb >= 100 ? 0 : 1)}GB` : `${Math.max(1, Math.round(n / 1024 ** 2))}MB`;
}

/** 동영상 캐시: 텔레그램/Plex 원본 재생 파일의 본 조각을 디스크에 남기고, 재생 중 앞쪽을 미리 받는다 */
/** 모든 사용자에게 적용되는 설정 (바꾸면 바로 저장) */
async function renderGeneral(pane) {
    let st;
    try { st = (await api('/api/admin/general')).settings; } catch (e) { clear(pane).appendChild(h('p', { class: 'muted error', text: e.message })); return; }
    const set = async (patch, chk) => {
        chk.disabled = true;
        try {
            st = (await api('/api/admin/general', { method: 'PUT', json: patch })).settings;
            toast('저장했습니다.', 'success');
        } catch (e) {
            toast(e.message, 'error');
            chk.checked = !chk.checked;
        } finally { chk.disabled = false; }
    };
    const blChk = h('input', { type: 'checkbox', checked: st.hide_bl_gl, on: { change: () => set({ hide_bl_gl: blChk.checked }, blChk) } });
    const tgChk = h('input', { type: 'checkbox', checked: st.prefer_tg !== false, on: { change: () => set({ prefer_tg: tgChk.checked }, tgChk) } });
    const mp4Chk = h('input', { type: 'checkbox', checked: st.plex_mp4 !== false, on: { change: () => set({ plex_mp4: mp4Chk.checked }, mp4Chk) } });
    clear(pane).append(h('div', { class: 'src-card' },
        h('h3', { class: 'pane-title' }, icon('sliders'), ' 공통'),
        h('label', { class: 'check' }, blChk, ' 웹툰 목록에서 BL·GL 작품 숨기기'),
        h('p', { class: 'field-hint', text: '작품 정보 파일(웹툰명.yaml)의 장르·태그나 회차의 제목·캡션·파일 이름에 BL / GL 표시(#BL, [GL], 보이즈러브, 걸즈러브, 백합 …)가 있으면 '
            + '그 작품 전체를 웹툰 목록·검색·홈·이어보기에서 뺍니다. 모든 사용자에게 적용됩니다. 처음 켜면 작품 정보 파일을 뒤에서 한 번씩 읽느라 '
            + '모두 가려지기까지 잠깐 걸릴 수 있습니다.' }),
        h('label', { class: 'check' }, tgChk, ' Plex 영상을 재생할 때 텔레그램에 같은 영상이 있으면 텔레그램으로 재생'),
        h('p', { class: 'field-hint', text: '볼 수 있는 텔레그램 채널 어디에 있든 찾습니다: 자동 올리기 사본은 올릴 때 남긴 Plex 항목 번호로, '
            + '다른 채널의 영상은 작품 정보(TMDB) 번호가 같거나, 파일 이름·캡션의 작품 이름·연도(영화) / 작품 이름·시즌·회차(TV)가 같고 재생 길이가 비슷한 것. Plex 서버의 변환·업로드 부담을 덜고, 본 위치와 다 봄은 Plex에도 같이 남깁니다. '
            + '사본이 있으면 재생 전에 텔레그램 / Plex를 고르는 창이 뜹니다 (사람마다 사이드바 [테마] 창에서 "매번 묻기 / 텔레그램 / Plex"로 정할 수 있음). '
            + '재생 화면 아래 표시가 "텔레그램 · …"이면 텔레그램 사본으로 재생 중입니다. 텔레그램 쪽 재생 준비가 안 되면 Plex로 재생합니다.' }),
        h('label', { class: 'check' }, mp4Chk, ' Plex 영상을 MP4로 바꿔서 재생 (MKV 등)'),
        h('p', { class: 'field-hint', text: '브라우저가 그대로 못 여는 Plex 원본(MKV 안의 H.264, 아이폰·아이패드는 HEVC도)을 이 서버가 다시 압축하지 않고 MP4 파일로 바꿔 둔 뒤 원본처럼 틉니다. '
            + '처음 한 번은 바꾸는 동안 기다리지만(진행률 표시) Plex HLS 변환보다 끊김이 적고 탐색이 빠릅니다. 바꾼 파일은 MP4 보관함(기본 20GB)에 두고 다시 쓰고, 12GB보다 큰 원본은 바꾸지 않습니다. '
            + '끄면 모든 사용자가 예전처럼 Plex 원본 그대로 또는 Plex 서버 변환(HLS)으로 봅니다 (서버 디스크·CPU를 쓰지 않음). '
            + '켜 있어도 사람마다 사이드바 [테마] 창의 "MKV 등은 HLS 대신 MP4로 바꿔서 재생"을 끄면 그 브라우저에서는 쓰지 않습니다. 텔레그램 영상의 MP4 변환은 이 설정과 상관없습니다.' })));
}

async function renderCache(pane) {
    clear(pane).appendChild(h('div', { class: 'loading' }, icon('circle-notch', 'fa-spin'), h('span', { text: '불러오는 중...' })));
    let data;
    try { data = await api('/api/admin/cache'); } catch (e) { clear(pane).appendChild(h('p', { class: 'muted error', text: e.message })); return; }
    const { settings: st, stats } = data;
    const enabledIn = h('input', { type: 'checkbox', checked: st.enabled });
    const dirIn = h('input', { class: 'input', value: st.dir || '', placeholder: `${stats.dir} (기본)` });
    const maxIn = h('input', { class: 'input', type: 'number', min: '0.5', step: '0.5', value: String(st.max_gb) });
    const aheadIn = h('input', { class: 'input', type: 'number', min: '0', max: '30', step: '1', value: String(st.ahead_min) });
    const pct = stats.max_bytes ? Math.min(100, (stats.bytes / stats.max_bytes) * 100) : 0;
    const save = h('button', { class: 'btn btn-accent' }, icon('check'), ' 저장');
    const wipe = h('button', { class: 'btn' }, icon('trash'), ' 캐시 비우기');
    save.addEventListener('click', async () => {
        save.disabled = true;
        try {
            await api('/api/admin/cache', { method: 'PUT', json: { enabled: enabledIn.checked, dir: dirIn.value.trim(), max_gb: Number(maxIn.value), ahead_min: Number(aheadIn.value) } });
            toast('캐시 설정을 저장했습니다.', 'success');
            renderCache(pane);
        } catch (e) { toast(e.message, 'error', 6000); } finally { save.disabled = false; }
    });
    wipe.addEventListener('click', async () => {
        if (!confirm('캐시에 저장된 동영상 조각을 모두 지울까요? (보던 영상은 다시 받아옵니다)')) return;
        try { await api('/api/admin/cache', { method: 'DELETE' }); toast('캐시를 비웠습니다.', 'success'); } catch (e) { toast(e.message, 'error'); }
        renderCache(pane);
    });
    clear(pane).append(
        h('div', { class: 'src-card cache-card' },
            h('h3', { class: 'pane-title' }, icon('hard-drive'), ' 사용량'),
            h('div', { class: 'cache-bar' }, h('div', { style: { width: `${pct}%` } })),
            h('p', { class: 'muted', text: `${fmtBytes(stats.bytes)} / ${fmtBytes(stats.max_bytes)} 사용 · 영상 ${stats.files}개 · ${stats.dir}` }),
            wipe),
        h('div', { class: 'src-card cache-card' },
            h('h3', { class: 'pane-title' }, icon('sliders'), ' 설정'),
            h('label', { class: 'check' }, enabledIn, ' 본 부분을 디스크에 남기기'),
            field('캐시 폴더', dirIn, '비워 두면 데이터 폴더 안 cache. 큰 디스크로 옮기려면 그 경로를 넣으세요 (서버가 쓸 수 있어야 함).'),
            h('div', { class: 'row-2' },
                field('최대 용량 (GB)', maxIn, '넘치면 가장 오래 안 본 영상부터 지웁니다.'),
                field('미리 받기 (분)', aheadIn, '재생 중 지금 위치보다 이만큼 앞까지 미리 받습니다. 0이면 끔.')),
            h('p', { class: 'field-hint', text: '텔레그램 영상과 Plex 원본 재생(변환 없이 보는 파일)에 쓰입니다. Plex 변환(HLS) 재생과 IPTV 라이브는 캐시하지 않습니다. 캐시를 꺼도 텔레그램은 앞쪽 미리 받기를 메모리로 합니다.' }),
            save));
    renderCloudPlay(pane);
}

/** 설정 > 캐시 아래: 클라우드 직접 재생 (Plex MP4 -> 구글 드라이브 임시 폴더의 복사본을 브라우저가 바로) - cloudplay.py */
async function renderCloudPlay(pane) {
    const card = h('div', { class: 'src-card cache-card cloud-card' }, h('p', { class: 'muted', text: '불러오는 중...' }));
    pane.appendChild(card);
    let d;
    try { d = await api('/api/admin/cloud-play'); } catch (e) { clear(card).appendChild(h('p', { class: 'muted error', text: e.message })); return; }
    const st = d.settings;
    const onIn = h('input', { type: 'checkbox', checked: st.enabled });
    // rclone.conf: 돌고 있는 rclone mount의 --config·흔한 위치에서 찾은 후보를 고를 수 있게 (직접 적어도 됨)
    const confList = h('datalist', { id: 'cloud-conf-list' }, ...(d.config_candidates || []).map((c) => h('option', { value: c })));
    const confIn = h('input', { class: 'input cloud-conf', value: st.rclone_config || '', list: 'cloud-conf-list', spellcheck: false,
        placeholder: d.config_detected ? `비우면 ${d.config_detected}` : '예: /mnt/ff/db/rclone.conf' });
    const remoteList = h('datalist', { id: 'cloud-remote-list' }, ...(d.remotes || []).map((r) => h('option', { value: r })));
    const tempIn = h('input', { class: 'input', value: st.temp_dir || '', placeholder: '예: gds2:YMP_tmp', spellcheck: false, list: 'cloud-remote-list' });
    const viewerIn = h('input', { class: 'input', value: st.viewer_remote || '', placeholder: '비우면 임시 폴더의 원격 (예: ymp_viewer:)', spellcheck: false, list: 'cloud-remote-list' });
    const remotesNote = d.remotes && d.remotes.length ? `이 설정 파일의 원격: ${d.remotes.join(' ')}`
        : `원격을 읽지 못했습니다${d.remotes_note ? `: ${d.remotes_note}` : ''}`;
    const keepIn = h('input', { class: 'input', type: 'number', min: '1', max: '72', step: '1', value: String(st.keep_hours) });
    const warmIn = h('input', { type: 'checkbox', checked: !!st.warm_cache });
    const warmMaxIn = h('input', { class: 'input', type: 'number', min: '0.5', max: '500', step: '0.5', value: String(st.warm_max_gb) });
    const upRows = (d.uploads || []).slice(0, 5).map((u) => h('li', { text: `${u.state === '만드는 중' ? 'MP4 만드는 중 (다 되면 내 드라이브로)' : `내 드라이브로 ${u.state}`} · ${u.name}${u.note ? ` - ${u.note}` : ''}` }));
    const warmRows = (d.warm || []).slice(0, 5).map((w) => h('li', { text: `${w.state} · ${w.name}${w.state === '받는 중' && w.size ? ` (${Math.round(w.done * 100 / w.size)}%)` : ''}${w.note ? ` - ${w.note}` : ''}` }));
    const auto = (d.mounts || []).map((m) => `${m.path} = ${m.remote}`).join('\n');
    const mapIn = h('textarea', { class: 'input', rows: 3, spellcheck: false, placeholder: auto ? `비우면 이 서버의 rclone mount를 씀:\n${auto}` : '/mnt/gds2 = gds2:' });
    mapIn.value = st.path_map || '';
    const out = h('div', { class: 'cloud-test' });
    const body = () => ({ enabled: onIn.checked, rclone_config: confIn.value.trim(), temp_dir: tempIn.value.trim(), viewer_remote: viewerIn.value.trim(), path_map: mapIn.value, keep_hours: Number(keepIn.value),
        warm_cache: warmIn.checked, warm_max_gb: Number(warmMaxIn.value) });
    const save = h('button', { class: 'btn btn-accent' }, icon('check'), ' 저장');
    const test = h('button', { class: 'btn' }, icon('plug'), ' 연결 시험');
    save.addEventListener('click', async () => {
        save.disabled = true;
        try {
            await api('/api/admin/cloud-play', { method: 'PUT', json: body() });
            toast('클라우드 직접 재생 설정을 저장했습니다. (Plex 화면은 새로고침하면 반영)', 'success');
            card.remove();
            renderCloudPlay(pane);   // 바꾼 rclone.conf의 원격 목록으로 다시
        } catch (e) { toast(e.message, 'error', 6000); } finally { save.disabled = false; }
    });
    test.addEventListener('click', async () => {
        test.disabled = true;
        clear(out).appendChild(h('p', { class: 'muted' }, icon('circle-notch', 'fa-spin'), ' 시험 중...'));
        try {
            const r = await api('/api/admin/cloud-play/test', { method: 'POST', json: body() });
            clear(out).append(...r.steps.map((x) => h('p', { class: x.ok ? 'cloud-ok' : 'error' }, icon(x.ok ? 'circle-check' : 'circle-xmark'), ` ${x.step}: ${x.note}`)));
        } catch (e) { clear(out).appendChild(h('p', { class: 'error', text: e.message })); } finally { test.disabled = false; }
    });
    clear(card).append(
        h('h3', { class: 'pane-title' }, icon('cloud'), ' 클라우드 직접 재생 (Plex MP4·MKV)'),
        h('p', { class: 'field-hint', text: 'Plex 영상이 구글 드라이브(rclone mount)에 있고 MP4(H.264)면 - 크롬·엣지 등 크롬 계열에서는 H.264 영상의 MKV도(소리 AAC·MP3·Opus·FLAC, 브라우저가 지원하면 AC3·EAC3도 - 실제로 소리가 안 나면 보던 자리에서 Plex로. 브라우저가 못 내는 소리(EAC3 등)면 이 서버가 소리만 AAC로 바꾼 MP4를 만들어 올려 두고 다음부터 그것으로 - 집 회선으로 한 번 올림) - 재생할 곳 고르기 창에 [드라이브에서 바로 재생]이 나옵니다. '
            + '원본을 아래 임시 폴더로 복사(드라이브 안에서 복사 - 이 서버로 받지 않음)하고, 브라우저가 구글에서 바로 받습니다. 이 서버와 집 회선을 거치지 않습니다.' }),
        h('label', { class: 'check' }, onIn, ' 켜기'),
        confList, remoteList,
        field('rclone.conf 위치', confIn, `이 서버(YMP가 도는 곳)에서 본 경로. 칸을 누르면 찾은 후보(돌고 있는 rclone mount의 --config 등)가 나옵니다. ${remotesNote}`),
        field('임시 폴더 (rclone 원격 경로)', tempIn, '쓸 수 있는 내 드라이브의 전용 폴더 (맨 위 말고 - 보관 시간이 지난 파일을 지웁니다, 복사본은 그 계정의 저장 용량을 씀). '
            + '그 계정이 원본을 읽을 수 있으면 드라이브 안에서 바로 복사하고, 못 읽으면(남의 드라이브 등) 이 서버의 mount 경로에서 뒤에서 올립니다 - 올리는 동안은 Plex로, 다 올리면 다음부터 드라이브에서. 이때 받은 원본은 rclone 캐시에도 남습니다.'),
        field('재생용 계정 (rclone 원격, 권장)', viewerIn, '브라우저에 이 계정의 접근 토큰(1시간)이 갑니다. 임시 폴더만 공유(뷰어)받은 별도 구글 계정을 rclone에 등록해 적으면 그 토큰으로는 임시 폴더만 볼 수 있습니다. 비우면 임시 폴더 계정의 토큰 - 그 계정의 드라이브 전체에 쓸 수 있으니 믿는 사람만 쓰는 서버에서만.'),
        h('div', { class: 'row-2' },
            field('보관 시간 (시간)', keepIn, '이보다 오래된 복사본은 지웁니다 (휴지통에 안 넣음). 같은 영상을 다시 틀면 그 안에서는 복사 없이 바로.'),
            field('경로 대응 (Plex 경로 = rclone 원격)', mapIn, 'Plex가 보는 경로와 rclone 원격이 다를 때 한 줄에 하나씩. 비우면 이 서버의 rclone mount 목록으로 찾습니다.')),
        h('label', { class: 'check' }, warmIn, ' 로컬 rclone 캐시에도 받기 (두 곳에: 드라이브 임시 폴더 + 이 서버의 rclone 캐시)'),
        field('로컬 캐시에 받을 최대 크기 (GB)', warmMaxIn, '드라이브에서 바로 재생을 고르면 같은 원본을 rclone mount 경로로 뒤에서 끝까지 읽어 rclone 캐시(--vfs-cache-mode full)에 남깁니다. '
            + '그 뒤 Plex 재생(드라이브가 안 될 때·다른 기기)과 텔레그램 인코딩이 캐시에서 바로 읽습니다. 집 회선의 받기만 쓰고 올리기는 쓰지 않습니다. '
            + 'rclone의 --vfs-cache-max-size보다 크면 받은 뒤 밀려날 수 있습니다.'),
        ...(warmRows.length || upRows.length ? [h('ul', { class: 'cloud-warm' }, ...upRows, ...warmRows)] : []),
        h('div', { class: 'row-gap' }, save, test), out);
}

/** 왼쪽 위 이름과 아이콘 (로그인 화면, 브라우저 탭에도 쓰임) */
async function renderLook(pane) {
    let b;
    try { b = await api('/api/branding'); } catch (e) { clear(pane).appendChild(h('p', { class: 'muted error', text: e.message })); return; }
    const mark = h('span', { class: 'brand-mark' });
    const name = h('span', { class: 'brand-name' });
    const preview = h('div', { class: 'brand-preview' }, mark, name);
    const show = (info) => {
        b = info;
        applyBranding(info); // 미리보기도 .brand-mark/.brand-name이라 같이 바뀐다
    };
    const titleIn = h('input', { class: 'input', value: b.title, maxlength: '40', placeholder: 'YMPlayer' });
    const saveTitle = h('button', { class: 'btn btn-accent' }, icon('check'), ' 이름 저장');
    saveTitle.addEventListener('click', async () => {
        try { show(await api('/api/admin/branding', { method: 'PUT', json: { title: titleIn.value.trim() } })); toast('이름을 바꿨습니다.', 'success'); } catch (e) { toast(e.message, 'error'); }
    });
    const fileIn = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/gif,image/webp,image/x-icon,.ico', class: 'hidden' });
    const upload = h('button', { class: 'btn', on: { click: () => fileIn.click() } }, icon('upload'), ' 아이콘 올리기');
    const reset = h('button', { class: 'btn' }, icon('rotate-left'), ' 기본 아이콘');
    fileIn.addEventListener('change', async () => {
        const f = fileIn.files[0];
        fileIn.value = '';
        if (!f) return;
        if (f.size > 512 * 1024) return toast('아이콘 파일은 512KB까지 올릴 수 있습니다.', 'error');
        try {
            show(await api('/api/admin/branding/icon', { method: 'PUT', body: f, headers: { 'Content-Type': f.type || 'application/octet-stream' } }));
            toast('아이콘을 바꿨습니다.', 'success');
        } catch (e) { toast(e.message, 'error'); }
    });
    reset.addEventListener('click', async () => {
        try { show(await api('/api/admin/branding/icon', { method: 'DELETE' })); toast('기본 아이콘으로 되돌렸습니다.'); } catch (e) { toast(e.message, 'error'); }
    });
    // 관리자가 사이드바 [테마]에서 자기 테마를 따로 골라 두었으면 기본값을 바꿔도 내 화면은 그대로다 -> 알려 준다
    const ownNote = h('div', { class: 'theme-own-note hidden' });
    const paintOwnNote = () => {
        const label = ownThemeLabel();
        ownNote.classList.toggle('hidden', !label);
        if (!label) return;
        clear(ownNote).append(icon('circle-info'),
            h('span', { text: ` 지금 이 화면은 내가 따로 고른 테마(${label})를 쓰고 있어서, 기본 테마를 바꿔도 내 화면은 그대로입니다.` }),
            h('button', { class: 'btn btn-sm', on: { click: async () => { await useDefaultTheme(); paintOwnNote(); toast('기본 테마를 따릅니다.'); } } },
                '기본 테마 쓰기'));
    };
    paintOwnNote();
    clear(pane).append(h('div', { class: 'src-card brand-card' },
        h('h3', { class: 'pane-title' }, icon('palette'), ' 이름과 아이콘'),
        preview,
        field('이름', titleIn, '왼쪽 위, 로그인 화면, 브라우저 탭에 나옵니다. 비우면 YMPlayer.'),
        saveTitle,
        h('div', { class: 'brand-row' }, upload, reset, fileIn),
        h('p', { class: 'field-hint', text: 'PNG, JPG, GIF, WebP, ICO 그림 (512KB까지). 정사각형 그림이 잘 맞습니다. 브라우저 탭 아이콘(favicon)으로도 쓰입니다.' }),
        h('label', { class: 'check' }, h('input', {
            type: 'checkbox', id: 'brandShowVersion', checked: b.show_version !== false,
            on: { change: async (e) => {
                try { show(await api('/api/admin/branding', { method: 'PUT', json: { show_version: e.target.checked } })); } catch (err) { toast(err.message, 'error'); }
            } },
        }), ` 아이콘에 버전 표시 (지금 ${b.version || '?'})`)),
    h('div', { class: 'src-card brand-card' },
        h('h3', { class: 'pane-title' }, icon('swatchbook'), ' 기본 테마'),
        h('p', { class: 'field-hint', text: '모든 사용자와 로그인 화면의 기본 테마입니다. 사용자는 사이드바 아래 [테마] 버튼으로 자기 테마를 따로 고를 수 있습니다.' }),
        ownNote,
        themePicker({
            admin: true, value: { theme: b.theme, accent: b.accent },
            onPick: async (v) => {
                try {
                    const info = await api('/api/admin/branding', { method: 'PUT', json: v });
                    setDefaults(info);
                    toast(ownThemeLabel() ? '기본 테마를 바꿨습니다. 지금 화면은 내 테마를 쓰고 있어 그대로입니다.' : '기본 테마를 바꿨습니다.', 'success');
                    paintOwnNote();
                } catch (e) { toast(e.message, 'error'); }
            },
        })));
    show(b);
}

/** 백업 내려받기 / 백업 파일로 되돌리기 */
/** 참고한 저장소, 쓰는 라이브러리, 변경 이력 (credits.js) */
function renderThanks(pane) {
    const linkRow = (it) => h('li', { class: 'thanks-item' },
        h('div', { class: 'thanks-name' },
            it.url ? h('a', { href: it.url, target: '_blank', rel: 'noopener', text: it.name }) : h('b', { text: it.name }),
            it.url ? h('span', { class: 'thanks-url', text: it.url.replace(/^https?:\/\//, '') }) : null),
        h('p', { class: 'thanks-note', text: it.note }));
    // 변경 이력은 날짜별로 묶는다 (새것이 위)
    const byDate = [];
    for (const e of CHANGELOG) {
        const last = byDate[byDate.length - 1];
        if (last && last.date === e.date) last.items.push(e); else byDate.push({ date: e.date, items: [e] });
    }
    clear(pane).append(
        h('div', { class: 'src-card thanks-card thanks-people' },
            h('h3', { class: 'pane-title' }, icon('hand-holding-heart'), ' 특별히 고마운 분'),
            (CREDITS.people || []).map((p) => h('div', { class: 'thanks-person' },
                h('div', { class: 'thanks-name' }, h('b', { text: p.name }), h('span', { class: 'thanks-url', text: p.role })),
                h('p', { class: 'thanks-note', text: p.note })))),
        h('div', { class: 'src-card thanks-card' },
            h('h3', { class: 'pane-title' }, icon('heart'), ' 참고한 저장소'),
            h('p', { class: 'field-hint', text: 'YMPlayer는 아래 프로젝트에서 출발했거나 아이디어를 얻었습니다. 고맙습니다.' }),
            h('ul', { class: 'thanks-list' }, CREDITS.sources.map(linkRow))),
        h('div', { class: 'src-card thanks-card' },
            h('h3', { class: 'pane-title' }, icon('cubes'), ' 쓰고 있는 오픈소스'),
            h('ul', { class: 'thanks-list' }, CREDITS.libraries.map(linkRow))),
        h('div', { class: 'src-card thanks-card' },
            h('h3', { class: 'pane-title' }, icon('clock-rotate-left'), ' 변경 이력'),
            h('p', { class: 'field-hint' }, '저장소: ', h('a', { href: REPO, target: '_blank', rel: 'noopener', text: REPO.replace(/^https?:\/\//, '') })),
            byDate.map((g) => h('section', { class: 'changelog-day' },
                h('h4', { text: g.date }),
                h('ul', { class: 'changelog' }, g.items.map((e) => h('li', {},
                    h('a', { class: 'changelog-pr', href: `${REPO}/pull/${e.pr}`, target: '_blank', rel: 'noopener', text: `#${e.pr}` }),
                    h('span', {}, e.version ? h('span', { class: 'changelog-ver', text: `v${e.version}` }) : null, e.title))))))));
}

/** 복사 버튼이 붙은 한 줄 (명령·주소) */
function copyLine(text) {
    const code = h('code', { text });
    return h('div', { class: 'cmd-box' }, code, h('button', { class: 'btn btn-sm', on: { click: async () => {
        try { await navigator.clipboard.writeText(text); toast('복사했습니다.'); }
        catch (e) { getSelection().selectAllChildren(code); toast('복사하지 못했습니다. 선택된 글자를 직접 복사해 주세요.', 'error'); }
    } } }, icon('copy'), ' 복사'));
}

/** MCP: Claude 같은 AI 앱이 YMPlayer를 도구로 쓰게 하는 토큰 (사용자마다, 그 사용자가 볼 수 있는 것만) */
async function renderMcp(pane) {
    clear(pane);
    let data, users;
    try {
        [data, users] = await Promise.all([api('/api/admin/mcp'), api('/api/users').then((r) => r.users)]);
    } catch (e) {
        pane.appendChild(h('p', { class: 'muted error', text: e.message }));
        return;
    }
    const fmt = (t) => (t ? new Date(t * 1000).toLocaleString() : '쓴 적 없음');
    const nameIn = h('input', { class: 'input', placeholder: '이름 (예: 내 Claude)', maxlength: 60 });
    const userSel = h('select', { class: 'select' },
        users.map((u) => h('option', { value: u.username, text: `${u.username} (${u.role === 'admin' ? '관리자' : '사용자'})`,
            selected: u.username === registry.user.username })));
    const create = async () => {
        try {
            const r = await api('/api/admin/mcp', { method: 'POST', json: { name: nameIn.value, user: userSel.value } });
            showMcpToken(r);
            renderMcp(pane);
        } catch (e) { toast(e.message, 'error'); }
    };
    const rows = data.tokens.length
        ? h('div', { class: 'mcp-tokens' }, data.tokens.map((t) => h('div', { class: 'mcp-token' },
            h('div', { class: 'mcp-token-info' },
                h('b', { text: t.name }),
                h('span', { class: 'muted', text: ` · ${t.user} · …${t.hint} · 만든 때 ${fmt(t.created)} · 마지막 사용 ${fmt(t.last_used)}` })),
            h('button', { class: 'btn btn-sm', on: { click: async () => {
                if (!confirm(`"${t.name}" 토큰을 지울까요? 이 토큰을 쓰는 앱은 더 이상 연결되지 않습니다.`)) return;
                try { await api(`/api/admin/mcp/${encodeURIComponent(t.id)}`, { method: 'DELETE' }); renderMcp(pane); }
                catch (e) { toast(e.message, 'error'); }
            } } }, icon('trash'), ' 지우기'))))
        : h('p', { class: 'muted', text: '아직 만든 토큰이 없습니다.' });
    pane.append(
        h('div', { class: 'src-card' },
            h('h3', { class: 'pane-title' }, icon('robot'), ' MCP 서버'),
            h('p', { text: 'Claude 같은 AI 앱에 YMPlayer를 연결하면 "호프 찾아서 링크 줘", "이어볼 거 뭐 있어?", "재즈 라디오 지금 무슨 곡이야?"처럼 물어볼 수 있습니다. '
                + '찾기 · 이어보기 · 최근 추가 · 라이브러리 목록 · 라디오 지금 나오는 곡 · 상태를 읽기만 합니다 (기록이나 설정은 바꾸지 않음).' }),
            h('p', { class: 'field-hint', text: '토큰은 사용자마다 만들고, 그 사용자가 볼 수 있는 소스·라이브러리만 보입니다. 서버 주소:' }),
            copyLine(data.url)),
        h('div', { class: 'src-card' },
            h('h3', { class: 'pane-title' }, icon('key'), ' 토큰'),
            rows,
            h('div', { class: 'toolbar mcp-new' }, nameIn, userSel, h('button', { class: 'btn btn-accent', on: { click: create } }, icon('plus'), ' 토큰 만들기'))));
}

/** 디스코드 채널의 새 글을 화면 아래쪽에 흘리기 (서버: discord_feed.py, 화면: ticker.js) */
async function renderDiscord(pane) {
    let data;
    try { data = await api('/api/admin/discord'); } catch (e) { clear(pane).appendChild(h('p', { class: 'muted error', text: e.message })); return; }
    const st = data.settings;
    const enabledIn = h('input', { type: 'checkbox', checked: st.enabled });
    const tokenIn = h('input', { class: 'input', type: 'password', autocomplete: 'off',
        placeholder: st.has_token ? '저장됨 (바꿀 때만 입력)' : '봇 토큰' });
    const chanIn = h('textarea', { class: 'input', rows: '3', placeholder: '채널 ID (한 줄에 하나, 채널 링크를 붙여 넣어도 됨)' });
    chanIn.value = st.channels.join('\n');
    const num = (v, min, max) => h('input', { class: 'input', type: 'number', min: String(min), max: String(max), value: String(v) });
    const intervalIn = num(st.interval, 10, 600), repeatIn = num(st.repeat, 1, 5), speedIn = num(st.speed, 30, 300);
    const statusBox = h('div', { class: 'discord-status' });
    const paint = (s) => {
        const chans = Object.entries(s.channels || {});
        statusBox.replaceChildren(
            s.error ? h('p', { class: 'muted error', text: s.error })
                : h('p', { class: 'muted', text: s.checked ? `마지막 확인 ${new Date(s.checked * 1000).toLocaleTimeString()}` : (st.enabled ? '아직 확인 전' : '꺼져 있음') }),
            ...chans.map(([id, c]) => h('p', { class: c.error ? 'muted error' : 'muted' },
                icon(c.error ? 'triangle-exclamation' : 'check'), ` ${c.name || id}${c.error ? ` - ${c.error}` : ' 지켜보는 중'}`)));
    };
    paint(data.status);
    const save = h('button', { class: 'btn btn-accent' }, icon('check'), ' 저장');
    save.addEventListener('click', async () => {
        save.disabled = true;
        try {
            const r = await api('/api/admin/discord', { method: 'PUT', json: {
                enabled: enabledIn.checked, token: tokenIn.value.trim(), channels: chanIn.value,
                interval: Number(intervalIn.value), repeat: Number(repeatIn.value), speed: Number(speedIn.value) } });
            toast('디스코드 설정을 저장했습니다.', 'success');
            tokenIn.value = '';
            Object.assign(st, r.settings);
            tokenIn.placeholder = st.has_token ? '저장됨 (바꿀 때만 입력)' : '봇 토큰';
            chanIn.value = st.channels.join('\n');
            paint(r.status);
        } catch (e) { toast(e.message, 'error', 6000); } finally { save.disabled = false; }
    });
    const test = h('button', { class: 'btn', on: { click: async () => {
        try { await api('/api/admin/discord/test', { method: 'POST' }); toast('몇 초 안에 아래쪽에 시험 글이 흐릅니다.'); } catch (e) { toast(e.message, 'error'); }
    } } }, icon('play'), ' 시험 글 흘리기');
    const refresh = h('button', { class: 'btn', on: { click: () => renderDiscord(pane) } }, icon('rotate-right'), ' 상태 새로 보기');
    clear(pane).append(
        h('div', { class: 'src-card' },
            h('h3', { class: 'pane-title' }, icon('comment-dots'), ' 디스코드 새 글 흘리기'),
            h('p', { text: '정한 디스코드 채널에 새 글이 올라오면 모든 사용자의 화면 아래쪽에 글이 흘러갑니다 (재생 중에도, 전체화면에서도). '
                + '마우스를 올리면 멈추고, 사용자는 사이드바 [테마]에서 자기 브라우저만 끌 수 있습니다.' }),
            h('label', { class: 'check' }, enabledIn, ' 켜기'),
            field('봇 토큰', tokenIn, 'Discord Developer Portal > 내 앱 > Bot에서 [Reset Token]으로 받은 값. 서버에만 저장되고 브라우저로는 다시 보내지 않습니다.'),
            field('채널', chanIn, '디스코드 설정 > 고급 > 개발자 모드를 켜고 채널을 오른쪽 클릭 > [채널 ID 복사]. 10개까지.'),
            h('div', { class: 'row-3' },
                field('확인 간격 (초)', intervalIn, '10~600'),
                field('글마다 흘리는 횟수', repeatIn, '1~5'),
                field('흐르는 속도 (px/초)', speedIn, '30~300')),
            h('div', { class: 'toolbar' }, save, test, refresh)),
        h('div', { class: 'src-card' },
            h('h3', { class: 'pane-title' }, icon('heart-pulse'), ' 상태'),
            statusBox,
            h('p', { class: 'field-hint', text: '봇 준비: ① Developer Portal에서 앱을 만들고 Bot 메뉴에서 MESSAGE CONTENT INTENT를 켭니다 (안 켜면 글 내용이 비어 옵니다). '
                + '② OAuth2 > URL Generator에서 scope "bot", 권한 "View Channels"와 "Read Message History"를 골라 나온 주소로 봇을 그 서버에 초대합니다. '
                + '③ 위에 토큰과 채널 ID를 넣고 저장. 켠 뒤에 올라온 글부터 보입니다 (예전 글은 흘리지 않음).' })));
}

/** 자동 올리기 폴더 고르기: rclone mount 폴더·rclone 원격에서 시작해 하위 폴더로 들어가 [이 폴더로] */
function folderParent(path) {
    if (!path || path === '/') return '';
    const colon = path.indexOf(':');
    if (!path.startsWith('/') && colon >= 0) {
        const rest = path.slice(colon + 1).replace(/\/+$/, '');
        if (!rest) return '';
        const cut = rest.lastIndexOf('/');
        return path.slice(0, colon + 1) + (cut > 0 ? rest.slice(0, cut) : '');
    }
    const cut = path.replace(/\/+$/, '').lastIndexOf('/');
    return cut > 0 ? path.slice(0, cut) : '/';
}

function folderJoin(path, name) {
    return path.endsWith(':') || path.endsWith('/') ? path + name : `${path}/${name}`;
}

function pickFolder(input) {
    const body = h('div', { class: 'folder-pick' });
    const useBtn = h('button', { class: 'btn btn-accent' }, icon('check'), ' 이 폴더로');
    const m = modal('폴더 고르기', body, [useBtn]);
    let current = '';
    useBtn.addEventListener('click', () => { if (current) { input.value = current; m.close(); } });
    const entry = (ic, text, sub, go) => h('button', { class: 'folder-pick-item', type: 'button', on: { click: go } },
        icon(ic), h('span', { text }), sub ? h('span', { class: 'muted', text: ` ${sub}` }) : null);
    async function show(path) {
        current = path;
        useBtn.disabled = !path;
        clear(body).append(h('div', { class: 'loading' }, icon('circle-notch', 'fa-spin'), h('span', { text: '불러오는 중...' })));
        let d;
        try { d = await api(`/api/admin/plex-tg/folders?path=${encodeURIComponent(path)}`); } catch (e) {
            clear(body).append(h('p', { class: 'muted error', text: e.message }), entry('arrow-up', '위로', '', () => show(folderParent(path))));
            return;
        }
        clear(body);
        if (!path) {
            const items = [
                ...d.mounts.map((x) => entry('hard-drive', x.path, `rclone ${x.remote}`, () => show(x.path))),
                ...d.remotes.map((x) => entry('cloud', x, 'rclone 원격', () => show(x))),
                entry('folder', '/mnt', '이 컴퓨터', () => show('/mnt')), entry('folder', '/', '이 컴퓨터', () => show('/'))];
            body.append(h('p', { class: 'field-hint', text: d.mounts.length || d.remotes.length
                ? 'rclone 드라이브를 고른 뒤 올릴 하위 폴더로 들어가 [이 폴더로]를 누르세요.' : (d.note || 'rclone 드라이브를 찾지 못했습니다.') }), ...items);
            return;
        }
        body.append(h('p', { class: 'folder-pick-path', text: path }), entry('arrow-up', '위로', '', () => show(folderParent(path))),
            ...d.dirs.map((n) => entry('folder', n, '', () => show(folderJoin(path, n)))));
        if (!d.dirs.length) body.append(h('p', { class: 'muted', text: '하위 폴더가 없습니다.' }));
    }
    const start = input.value.trim();
    show(start);
}

/** Plex 라이브러리에 새로 들어온 동영상을 텔레그램 채널에 자동으로 올리기 (서버: plex_to_tg.py) */
async function renderMirror(pane) {
    clear(pane).appendChild(h('div', { class: 'loading' }, icon('circle-notch', 'fa-spin'), h('span', { text: '불러오는 중...' })));
    let data, opts;
    try {
        [data, opts] = await Promise.all([api('/api/admin/plex-tg'), api('/api/admin/plex-tg/options')]);
    } catch (e) { clear(pane).appendChild(h('p', { class: 'muted error', text: e.message })); return; }
    const st = data.settings;
    const channelCache = {};
    const loadChannels = (sid) => (channelCache[sid] = channelCache[sid]
        || api(`/api/tg/${encodeURIComponent(sid)}/channels`).then((r) => r.channels).catch((e) => { delete channelCache[sid]; throw e; }));
    const intervalIn = h('input', { class: 'input', type: 'number', min: '2', max: '1440', value: String(st.interval) });
    const hw = opts.encoders || {};
    const encSel = h('select', { class: 'select mirror-encoder' }, [['auto', `자동 (${['nvenc', 'qsv', 'vaapi'].filter((n) => hw[n]).map((n) => ({ nvenc: 'NVIDIA', qsv: 'Intel Quick Sync', vaapi: 'VAAPI' })[n])[0] || '그래픽 인코더 없음 - CPU'})`],
        ['cpu', 'CPU (libx264)'], ['nvenc', `NVIDIA NVENC${hw.nvenc ? '' : ' (안 됨)'}`], ['qsv', `Intel Quick Sync${hw.qsv ? '' : ' (안 됨)'}`],
        ['vaapi', `VAAPI (Intel·AMD)${hw.vaapi ? '' : ' (안 됨)'}`]].map(([v, t]) => h('option', { value: v, text: t, selected: (st.encoder || 'auto') === v })));
    const hoursSel = h('select', { class: 'select mirror-hours' }, [['', '언제나'], ['1-7', '새벽 1시~7시'], ['0-8', '밤 12시~아침 8시'], ['22-7', '밤 10시~아침 7시'], ['9-18', '낮 9시~6시']].map(([v, t]) =>
        h('option', { value: v, text: t, selected: (st.hours || '') === v })));
    const presetSel = h('select', { class: 'select mirror-preset' }, [['veryfast', '보통 (veryfast)'], ['superfast', '빠르게 (superfast)'], ['ultrafast', '가장 빠르게 (ultrafast, 파일이 큼)']].map(([v, t]) =>
        h('option', { value: v, text: t, selected: (st.cpu_preset || 'superfast') === v })));
    const maxSel = h('select', { class: 'select' }, [[0, '자동 (프리미엄 계정이면 4GB, 아니면 2GB)'], [2, '2GB로 고정 (일반 계정)'], [4, '4GB로 고정 (텔레그램 프리미엄)']].map(([v, t]) =>
        h('option', { value: String(v), text: t, selected: st.max_gb === v })));
    const slotSel = h('select', { class: 'select mirror-slots' }, [[1, '1개 (서버 부하 적게, 기본)'], [2, '2개'], [3, '3개 (CPU·그래픽 카드가 넉넉할 때)'], [4, '4개']].map(([v, t]) =>
        h('option', { value: String(v), text: t, selected: (st.encode_slots || 1) === v })));
    const excludeIn = h('textarea', { class: 'input mirror-exclude', rows: '3', placeholder: 'S101\nS201', spellcheck: false });
    excludeIn.value = (st.exclude || []).join('\n');
    const acctName = (tg) => (opts.telegram.find((t) => t.id === tg) || {}).name || tg || '규칙 없음';
    let histFilter = '';   // 기록을 볼 계정 ('' = 전체)
    const rulesBox = h('div', { class: 'mirror-rules' });
    const rows = [];
    const opt = (v, t, sel, name) => h('option', { value: v, text: t, selected: sel, dataset: { name: name || t } });

    const addRule = (r = {}) => {
        const enabledIn = h('input', { type: 'checkbox', checked: r.enabled !== false });
        const kindSel = h('select', { class: 'select mirror-kind' }, opt('plex', 'Plex 라이브러리', r.kind !== 'folder'),
            opt('folder', 'rclone 드라이브 · 폴더', r.kind === 'folder'));
        const folderIn = h('input', { class: 'input mirror-folder', placeholder: '/mnt/gdrive/영화 또는 gdrive:영화', value: r.folder || '' });
        const pickBtn = h('button', { class: 'btn mirror-pick-folder', type: 'button', on: { click: () => pickFolder(folderIn) } }, icon('folder-open'), ' 고르기');
        const heightSel = h('select', { class: 'select mirror-height' }, [[720, '720p'], [480, '480p'], [1080, '1080p'], [0, '원본 그대로']].map(([v, t]) =>
            h('option', { value: String(v), text: t, selected: (r.height ?? 720) === v })));
        const plexSel = h('select', { class: 'select' }, opt('', 'Plex 라이브러리 고르기', !r.section),
            ...opts.plex.flatMap((p) => p.sections.map((sec) => opt(`${p.id}|${sec.key}`, `${p.name} · ${sec.title} (${sec.type === 'show' ? 'TV' : '영화'})`,
                r.plex === p.id && r.section === sec.key, sec.title))));
        const tgSel = h('select', { class: 'select' }, opts.telegram.map((t) => opt(t.id, t.name, r.tg === t.id)));
        const chSel = h('select', { class: 'select' }, r.channel ? opt(r.channel, r.channel_title || r.channel, true) : opt('', '채널 고르기', true));
        const waitIn = h('input', { type: 'checkbox', checked: r.wait_subs !== false });
        const burnIn = h('input', { type: 'checkbox', checked: r.burn_subs !== false });
        const hoursIn = h('input', { class: 'input input-sm mirror-days', type: 'number', min: '0', max: '525600', step: '10',
            value: String(r.wait_min ?? (r.wait_hours !== undefined ? r.wait_hours * 60 : 720)) });
        // 같이 올릴 다른 계정 (놀고 있는 계정이 가져가고, 한 계정에 문제가 생기면 다른 계정이 이어 올림)
        const altChecks = {};
        const altBox = h('div', { class: 'toolbar mirror-alt' });
        const fillAlt = () => {
            const keep = new Set(Object.keys(altChecks).length ? Object.entries(altChecks).filter(([, c]) => c.checked).map(([k]) => k) : (r.tg_alt || []));
            Object.keys(altChecks).forEach((k) => delete altChecks[k]);
            const ids = opts.telegram.map((t) => t.id).filter((id) => id !== tgSel.value);
            altBox.replaceChildren(...(ids.length ? ids.map((id) => {
                altChecks[id] = h('input', { type: 'checkbox', checked: keep.has(id) });
                return h('label', { class: 'check' }, altChecks[id], ` ${acctName(id)}`);
            }) : [h('span', { class: 'muted', text: '다른 텔레그램 소스가 없습니다.' })]));
        };
        const capIn = h('textarea', { class: 'input', rows: '3', placeholder: '{name}\n\n{summary}' });
        capIn.value = r.caption || '{name}\n\n{summary}';
        const fillChannels = async () => {
            if (!tgSel.value) return;
            const keep = chSel.value;
            try {
                const list = await loadChannels(tgSel.value);
                clear(chSel).append(opt('', '채널 고르기', !keep),
                    ...list.map((c) => opt(String(c.id), `${c.title}${c.kind === 'group' ? ' (그룹)' : ''}`, String(c.id) === keep, c.title)));
            } catch (e) { toast(`텔레그램 채널 목록을 못 받았습니다: ${e.message}`, 'error'); }
        };
        tgSel.addEventListener('change', () => { chSel.value = ''; fillChannels(); fillAlt(); });
        fillAlt();
        chSel.addEventListener('focus', fillChannels, { once: true });
        const test = h('button', { class: 'btn btn-sm', title: '저장한 뒤에 쓰세요', on: { click: async () => {
            try { const t = await api('/api/admin/plex-tg/test', { method: 'POST', json: { rule: row.id } }); toast(`"${t.title}"을(를) 올리기 시작합니다. 아래 상태에서 진행을 보세요.`); setTimeout(paintStatus, 1500); }
            catch (e) { toast(e.message, 'error', 6000); }
        } } }, icon('paper-plane'), ' 가장 최근 것 하나 올려 보기');
        const del = h('button', { class: 'btn btn-sm', on: { click: () => { rows.splice(rows.indexOf(row), 1); card.remove(); } } }, icon('trash'), ' 지우기');
        const plexField = field('Plex 라이브러리', plexSel);
        const folderField = field('폴더', h('div', { class: 'toolbar mirror-folder-row' }, folderIn, pickBtn),
            '[고르기]에서 rclone 드라이브를 고르거나, rclone mount로 붙인 폴더(/로 시작) 또는 rclone 원격 "이름:경로"를 적으세요. 하위 폴더까지 봅니다.'
            + (opts.rclone_note ? ` (${opts.rclone_note})` : ''));
        const encText = h('span', { class: 'muted' });
        const encBox = h('div', { class: 'mirror-wait mirror-enc' }, h('span', { class: 'muted', text: '화질:' }), heightSel, encText);
        const syncKind = () => {
            const folder = kindSel.value === 'folder';
            plexField.classList.toggle('hidden', folder);
            folderField.classList.toggle('hidden', !folder);
            encText.textContent = folder ? '보다 높은 영상은 용량과 상관없이 줄여서, 텔레그램에서 바로 재생되는 H.264/AAC mp4로 올림 (이미 그 모양이면 그대로)'
                : '보다 높은 영상은 용량과 상관없이 줄여서 H.264 mp4로 다시 인코딩해 올림';
            burnText.textContent = folder ? ' 자막 파일(SRT 등)이나 파일 안의 자막을 화면에 입혀 인코딩 (텔레그램 앱에서도 자막이 보임)'
                : ' 영상 안에 자막이 없으면 외부 자막을 화면에 입혀 다시 인코딩 (텔레그램 앱에서도 자막이 보임)';
        };
        const burnText = h('span', {});
        kindSel.addEventListener('change', syncKind);
        const card = h('div', { class: 'mirror-rule' },
            h('div', { class: 'toolbar' }, h('label', { class: 'check' }, enabledIn, ' 켜기'), kindSel),
            h('div', { class: 'row-2 mirror-pick' }, plexField, folderField, field('올릴 텔레그램', h('div', { class: 'toolbar' }, tgSel, chSel))),
            encBox,
            h('div', { class: 'mirror-wait' }, h('label', { class: 'check' }, waitIn, ' 자막이 생길 때까지 기다렸다가 올리기'),
                h('span', { class: 'muted', text: ' 최대' }), hoursIn, h('span', { class: 'muted', text: '분 (0이면 계속 기다림. 파일 안에 자막이 있으면 바로. 하드섭은 상태 표에서 [지금 올리기])' })),
            opts.telegram.length > 1 ? field('같이 올릴 다른 계정', altBox, '고른 계정도 이 채널에 글을 쓸 수 있어야 합니다. 놀고 있는 계정이 앞에서부터 가져가고, 한 계정에 문제가 생기면 다른 계정이 이어 올립니다.') : null,
            h('label', { class: 'check', title: '다시 인코딩하느라 시간이 걸립니다.' }, burnIn, burnText),
            field('캡션', capIn, '{name} 제목(영화 "제목 (연도)", 에피소드 "작품 S01E02 - 제목") · {summary} 줄거리 · {title} {year} {show} {season} {episode} {code} {genres} {tags}(#장르) {library} {filename}'),
            h('div', { class: 'toolbar' }, test, del));
        syncKind();
        const row = { id: r.id, get: () => {
            const [plex, section] = plexSel.value.split('|');
            return { id: row.id, enabled: enabledIn.checked, kind: kindSel.value, folder: folderIn.value.trim(),
                height: Number(heightSel.value), plex, section, section_title: ((plexSel.selectedOptions[0] || {}).dataset || {}).name || '',
                tg: tgSel.value, channel: chSel.value, channel_title: ((chSel.selectedOptions[0] || {}).dataset || {}).name || '', caption: capIn.value,
                wait_subs: waitIn.checked, wait_min: Math.max(0, Math.round(Number(hoursIn.value) || 0)), burn_subs: burnIn.checked,
                tg_alt: Object.entries(altChecks).filter(([, c]) => c.checked).map(([k]) => k) };
        } };
        rows.push(row);
        rulesBox.appendChild(card);
        if (r.channel) fillChannels();
    };
    st.rules.forEach(addRule);

    const save = h('button', { class: 'btn btn-accent' }, icon('check'), ' 저장');
    save.addEventListener('click', async () => {
        save.disabled = true;
        try {
            const r = await api('/api/admin/plex-tg', { method: 'PUT', json: { interval: Number(intervalIn.value), max_gb: Number(maxSel.value), max_gb_v: 1, encoder: encSel.value, cpu_preset: presetSel.value, hours: hoursSel.value, encode_slots: Number(slotSel.value), exclude: excludeIn.value.split('\n').map((x) => x.trim()).filter(Boolean), rules: rows.map((x) => x.get()) } });
            r.settings.rules.forEach((x, i) => { if (rows[i]) rows[i].id = x.id; });
            toast('저장했습니다. 새 규칙은 지금 있는 것 다음부터 올립니다.', 'success', 5000);
            setTimeout(paintStatus, 1500);
        } catch (e) { toast(e.message, 'error', 6000); } finally { save.disabled = false; }
    });
    const check = h('button', { class: 'btn', on: { click: async () => { await api('/api/admin/plex-tg/check', { method: 'POST' }); toast('지금 확인합니다.'); setTimeout(paintStatus, 2000); } } }, icon('rotate-right'), ' 지금 확인');
    const statusBox = h('div', { class: 'mirror-status' });
    const fmtB = (n) => (n >= 1024 ** 3 ? `${(n / 1024 ** 3).toFixed(2)}GB` : `${Math.round(n / 1024 ** 2)}MB`);
    const fmtDur = (sec) => {
        sec = Math.max(0, Math.round(sec || 0));
        const hh = Math.floor(sec / 3600), mm = Math.floor((sec % 3600) / 60);
        return hh ? `${hh}시간 ${mm}분` : mm ? `${mm}분 ${sec % 60}초` : `${sec}초`;
    };
    async function paintStatus() {
        if (!statusBox.isConnected && pane.isConnected === false) return;
        let s;
        try { s = (await api('/api/admin/plex-tg')).status; } catch (e) { return; }
        const lanes = s.lanes || (s.current ? [{ tg: '', current: s.current }] : []);
        const cur = lanes.find((l) => l.current) ? lanes.find((l) => l.current).current : null;
        const many = Object.keys(s.accounts || {}).length > 1 || lanes.length > 1;
        const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '');
        const chip = (cls, text) => h('span', { class: `mirror-chip ${cls}`, text });
        const row = (title, status, subs, note, extra = null) => h('div', { class: 'mirror-row', role: 'row' },
            h('span', { class: 'mirror-title', title, text: title }), h('span', {}, status, extra), h('span', { class: 'mirror-subs', text: subs }),
            h('span', { class: 'mirror-note muted', title: note, text: note }));
        const head = () => h('div', { class: 'mirror-row mirror-head', role: 'row' },
            h('span', { text: '제목' }), h('span', { text: '상태' }), h('span', { text: '자막' }), h('span', { text: '비고' }));
        // 진행: 지금 올리는 것 -> 올릴 차례 -> 자막 기다리는 것 (자막을 기다리는 것은 확인할 때마다 대기열에 다시 들어가므로 한 줄로)
        const waitKeys = new Map((s.waiting || []).map((w) => [`${w.rule}/${w.key}`, w]));
        const live = [];
        const shown = new Set();
        const laneRows = [];
        // 계정마다 지금 올리는 것 (같은 계정은 차례로, 다른 계정은 동시에)
        for (const l of lanes) {
            const c = l.current;
            if (!c) continue;
            const pct = c.total ? Math.min(100, (c.done / c.total) * 100) : 0;
            const flood = l.flood_until && /요청 제한/.test(c.phase || '');
            const r = row(c.title, chip(flood ? 'wait' : 'run', flood ? '계정 대기' : '올리는 중'), '',
                `${many ? `[${acctName(l.tg)}] ` : ''}${c.elapsed ? `${fmtDur(c.elapsed)} 지남 · ` : ''}${c.phase}${c.speed && /인코딩/.test(c.phase) ? ` · ${c.speed}` : ''}${c.total && /올리는|받는/.test(c.phase) ? ` · ${fmtB(c.done)} / ${fmtB(c.total)}` : ''}${flood ? ` · ${when(l.flood_until)}까지` : ''}`,
                h('div', { class: 'cache-bar mirror-bar' }, h('div', { style: { width: `${pct}%` } })));
            live.push(r);
            laneRows.push([r, c]);
            shown.add(`${c.rule}/${c.key}`);
        }
        // 항목 단추: 자막 기다림은 [지금 올리기]/[빼기], 나머지는 [취소] (다시 들어오지 않게)
        const act = (w, action, label, ask, more = {}) => h('button', { class: `btn btn-sm${action === 'cancel' ? ' danger' : ''}`, title: more.title, on: { click: async (e) => {
            if (ask && !confirm(ask)) return;
            e.currentTarget.disabled = true;
            try {
                await api('/api/admin/plex-tg/item', { method: 'POST', json: { rule: w.rule, key: w.key, action, ...more.body } });
                if (action !== 'move') toast(action === 'upload' ? `"${w.title}"을(를) 지금 올립니다.` : action === 'cancel' ? `"${w.title}"을(를) 취소했습니다.` : `"${w.title}"을(를) 뺐습니다.`);
            } catch (err) { toast(err.message, 'error'); }
            paintStatus();
        } } }, label);
        const cancelBtn = (w, running) => act(w, 'cancel', '취소',
            running ? `지금 올리는 "${w.title}"을(를) 멈추고 취소할까요? (다시 올리지 않음)` : null);
        for (const [r, c] of laneRows) if (c.rule) r.lastChild.append(h('span', { class: 'mirror-actions' }, cancelBtn({ rule: c.rule, key: c.key, title: c.title }, true)));
        for (const q of s.queue) {
            const k = `${q.rule}/${q.key}`;
            if (shown.has(k) || waitKeys.has(k)) continue;
            shown.add(k);
            const who = q.pin ? `${acctName(q.pin)} (직접 고름)` : (q.tgs || [q.tg]).map(acctName).join(' / ');
            const r = row(q.title, chip('queue', '올릴 차례'), '확인 전', [many ? who : '', q.added ? `${fmtDur(Date.now() / 1000 - q.added)} 기다림` : ''].filter(Boolean).join(' · '));
            const accSel = opts.telegram.length > 1 ? h('select', { class: 'select select-sm', title: '올릴 계정 고르기' },
                h('option', { value: '', text: '계정: 자동', selected: !q.pin }), ...opts.telegram.map((t) => h('option', { value: t.id, text: `계정: ${t.name}`, selected: q.pin === t.id }))) : null;
            if (accSel) accSel.addEventListener('change', async () => {
                try { await api('/api/admin/plex-tg/item', { method: 'POST', json: { rule: q.rule, key: q.key, action: 'assign', account: accSel.value } }); } catch (err) { toast(err.message, 'error'); }
                paintStatus();
            });
            r.lastChild.append(h('span', { class: 'mirror-actions' }, act(q, 'move', '⤒', null, { title: '맨 앞으로', body: { where: 'top' } }),
                act(q, 'move', '↑', null, { title: '위로', body: { where: 'up' } }), act(q, 'move', '↓', null, { title: '아래로', body: { where: 'down' } }), accSel, cancelBtn(q)));
            live.push(r);
        }
        for (const [k, w] of waitKeys) {
            if (shown.has(k)) continue;
            const r = row(w.title, chip('wait', '자막 기다림'), '없음', `${when(w.since)}부터`);
            // 하드섭인지 사람이 보고 판단하게: 10분 지점 장면 (누르면 크게). 서버가 뒤에서 미리 만들어 둔 것만 보여 준다
            // (v=만든 시각 - 브라우저가 한 번 받은 그림은 다시 받지 않는다)
            const shotUrl = `/api/admin/plex-tg/shot?${new URLSearchParams({ rule: w.rule, key: w.key, v: w.shot || 0 })}`;
            const shot = w.shot ? h('img', { class: 'mirror-shot', src: shotUrl, alt: '', loading: 'lazy', title: '10분 지점 장면 (누르면 크게)',
                on: { error: (e) => e.target.classList.add('failed'),
                    click: () => modal(`${w.title} - 10분 지점`, h('img', { class: 'mirror-shot-big', src: shotUrl, alt: '' })) } })
                : h('span', { class: `mirror-shot mirror-shot-wait${w.shot_error ? ' failed' : ''}`,
                    title: w.shot_error ? `장면을 뽑지 못했습니다 (6시간 뒤 다시): ${w.shot_error}` : '장면을 만드는 중 (잠시 뒤 나타남)' },
                icon(w.shot_error ? 'image' : 'hourglass-half'));
            r.firstChild.replaceWith(h('span', { class: 'mirror-title-shot' }, shot, h('span', { class: 'mirror-title', title: w.title, text: w.title })));
            r.lastChild.append(h('span', { class: 'mirror-actions' }, act(w, 'upload', '지금 올리기'),
                act(w, 'drop', '빼기', `"${w.title}"을(를) 올리지 않고 뺄까요?`)));
            live.push(r);
        }
        // 실패해서 다시 해 볼 것 (10분 -> 30분 -> 2시간 뒤, 3번까지)
        for (const x of s.retry || []) {
            const k = `${x.rule}/${x.key}`;
            if (shown.has(k)) continue;
            const r = row(x.title, chip('queue', '다시 시도 대기'), '', `${x.at > Date.now() / 1000 ? `${when(x.at)}에` : '곧'} 다시 (${Math.max(1, x.tries)}/3)`);
            r.lastChild.append(h('span', { class: 'mirror-actions' }, cancelBtn(x)));
            live.push(r);
        }
        const hist = s.history.filter((x) => !histFilter || (x.tg || '') === histFilter).map((x) => row(x.title,
            x.ok ? chip('ok', '완료') : x.handed ? chip('wait', '계정 넘김') : /^건너뜀: 중복/.test(x.note || '') ? chip('skip', '중복 건너뜀')
                : /^건너뜀: 제외/.test(x.note || '') ? chip('skip', '제외') : String(x.note || '').startsWith('건너뜀') ? chip('skip', '건너뜀') : chip('fail', '실패'),
            x.subs || (x.ok ? '' : '-'),
            // 자막 이야기는 자막 칸에 있으니 비고에서는 뺀다
            [when(x.at), x.elapsed ? `걸린 시간 ${fmtDur(x.elapsed)}` : '', x.times ? ['받기', '인코딩', '나누기', '올리기', '대기'].filter((k) => x.times[k]).map((k) => `${k} ${fmtDur(x.times[k])}`).join(' · ') : '', many && x.tg !== undefined ? acctName(x.tg) : '', x.channel ? `→ ${x.channel}` : '', x.again ? '다시 올림' : '',
                ...String(x.note || '').split(', ').filter((n) => n && !(x.subs && /^(자막 파일 \d+개 첨부|내장 자막|자막 없음|자막 입혀 인코딩)$/.test(n)))]
                .filter(Boolean).join(' · ')));
        statusBox.replaceChildren(...[
            s.error ? h('p', { class: 'muted error', text: s.error }) : null,
            ...(s.offline || []).map((o) => h('p', { class: 'muted error', text: `원본 드라이브 ${o.drive}에 닿지 못합니다 (${new Date(o.since * 1000).toLocaleTimeString()}부터, ${o.count}번) - `
                + 'rclone 마운트·네트워크 드라이브가 연결됐는지 확인하세요. 5분마다 다시 시도하며 실패로 세지 않습니다.' })),
            s.off_hours ? h('p', { class: 'muted', text: `지금은 올리기 시간대(${s.off_hours.replace('-', '시~')}시)가 아니라 쉬는 중 - 줄에 쌓아 두었다가 그 시간에 올립니다.` }) : null,
            h('p', { class: 'muted', text: s.last_check ? `마지막 확인 ${new Date(s.last_check * 1000).toLocaleString()}` : '아직 확인 전' }),
            h('div', { class: 'mirror-live-head' }, h('h4', { text: `진행 (${live.length})` }),
                live.length > 1 ? h('button', { class: 'btn btn-sm danger', on: { click: async (e) => {
                    if (!confirm(`진행 목록 ${live.length}개를 모두 취소할까요? (지금 올리는 것도 멈추고, 취소한 것은 다시 올리지 않음)`)) return;
                    e.currentTarget.disabled = true;
                    try {
                        const r = await api('/api/admin/plex-tg/item', { method: 'POST', json: { action: 'cancel_all' } });
                        toast(`${r.count}개를 취소했습니다.`);
                    } catch (err) { toast(err.message, 'error'); }
                    paintStatus();
                } } }, icon('ban'), ' 전체 취소') : null),
            live.length ? h('div', { class: 'mirror-table', role: 'table' }, head(), ...live) : h('p', { class: 'muted', text: '올릴 것이 없습니다.' }),
            accountsBox(s),
            againBox(s),
            postersBox(s),
            h('div', { class: 'mirror-live-head' }, h('h4', { text: '최근 기록' }), histTabs(s)),
            hist.length ? h('div', { class: 'mirror-table', role: 'table' }, head(), ...hist) : h('p', { class: 'muted', text: '아직 올린 것이 없습니다.' }),
        ].filter(Boolean));
        clearTimeout(pane._mirrorTimer);
        const busy = cur || s.queue.length || (s.poster && s.poster.running);
        if (pane.isConnected && !pane.classList.contains('hidden')) pane._mirrorTimer = setTimeout(paintStatus, busy ? 2000 : 15000);
    }

    // 계정별 현황: 대기·성공·실패 (계정이 둘 이상일 때)
    function accountsBox(s) {
        const acc = Object.entries(s.accounts || {});
        if (acc.length < 2) return null;
        return h('div', { class: 'mirror-accounts' }, acc.map(([tg, a]) => {
            const lane = (s.lanes || []).find((l) => l.tg === tg && l.current);
            const flood = lane && lane.flood_until;
            return h('span', { class: 'mirror-acct' }, h('b', { text: acctName(tg) }),
                ` ${flood ? '요청 제한으로 대기' : lane ? '올리는 중' : '쉬는 중'} · 대기 ${a.queued || 0} · 성공 ${a.ok || 0} · 실패 ${a.fail || 0}`);
        }));
    }
    function histTabs(s) {
        const tgs = [...new Set((s.history || []).map((x) => x.tg || ''))];
        if (tgs.length < 2) return null;
        return h('div', { class: 'toolbar mirror-hist-tabs' }, [['', '전체'], ...tgs.map((t) => [t, acctName(t)])].map(([v, t]) =>
            h('button', { class: `btn btn-sm${histFilter === v ? ' btn-accent' : ''}`, type: 'button', text: t,
                on: { click: () => { histFilter = v; paintStatus(); } } })));
    }
    // 취소·건너뛴 항목 다시 올리기 (이미 올린 같은 파일·회차는 빼고)
    function againBox(s) {
        if (!s.skipped) return null;
        const daysSel = h('select', { class: 'select select-sm' }, [['7', '최근 7일'], ['30', '최근 30일'], ['0', '전체']].map(([v, t]) => h('option', { value: v, text: t })));
        const go = h('button', { class: 'btn btn-sm', type: 'button' }, icon('rotate-left'), ' 다시 올리기');
        go.addEventListener('click', async () => {
            go.disabled = true;
            try {
                const r = await api('/api/admin/plex-tg/requeue', { method: 'POST', json: { days: Number(daysSel.value) } });
                toast(`${r.queued.length}개를 다시 올릴 차례에 넣었습니다${r.excluded.length ? ` (${r.excluded.length}개는 이미 올라가 있어 뺌)` : ''}.`, 'success', 6000);
                if (r.excluded.length) {
                    modal('다시 올리지 않은 것', h('div', { class: 'mirror-excluded' }, r.excluded.slice(0, 200).map((x) =>
                        h('div', {}, h('b', { text: x.title }), h('span', { class: 'muted', text: ` - ${x.reason}` })))));
                }
            } catch (e) { toast(e.message, 'error'); } finally { go.disabled = false; }
            paintStatus();
        });
        return h('div', { class: 'mirror-wait' }, h('span', { class: 'muted', text: `취소·건너뛴 항목 ${s.skipped}개:` }), daysSel, go,
            h('span', { class: 'muted', text: '이미 올린 같은 회차는 빼고 바로 올릴 차례에 넣습니다.' }));
    }
    // rclone(폴더) 규칙의 TMDB 포스터: 복구 진행 · 못 찾은 것 직접 고르기
    function postersBox(s) {
        const chip = (cls, text) => h('span', { class: `mirror-chip ${cls}`, text });
        const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '');
        const hasFolder = st.rules.some((r) => r.kind === 'folder');
        const miss = s.poster_missing || [];
        if (!hasFolder && !miss.length) return null;
        const p = s.poster;
        const btn = h('button', { class: 'btn btn-sm', type: 'button', disabled: !!(p && p.running) }, icon('image'), ' 포스터 복구');
        btn.addEventListener('click', async () => {
            btn.disabled = true;
            try { await api('/api/admin/plex-tg/posters', { method: 'POST', json: { action: 'backfill' } }); toast('rclone으로 올린 영상의 포스터를 TMDB에서 찾습니다.'); }
            catch (e) { toast(e.message, 'error', 6000); }
            paintStatus();
        });
        const prog = p ? (p.running ? `찾는 중 ${p.done}/${p.total} (찾음 ${p.found} · 못 찾음 ${p.missing})`
            : `마지막 복구: ${p.total}개 중 ${p.found}개 찾음${p.missing ? ` · ${p.missing}개 못 찾음` : ''}${p.error ? ` · ${p.error}` : ''}`) : '';
        const list = miss.map((m) => {
            const pick = h('button', { class: 'btn btn-sm', type: 'button' }, icon('magnifying-glass'), ' 직접 고르기');
            pick.addEventListener('click', () => pickPoster(m));
            return h('div', { class: 'mirror-row' }, h('span', { class: 'mirror-title', title: m.title, text: m.title }),
                h('span', {}, chip(m.gave_up ? 'fail' : 'wait', m.gave_up ? '못 찾음' : '다시 찾을 예정')), h('span', { text: m.kind === 'tv' ? '드라마' : '영화' }),
                h('span', { class: 'mirror-note muted', text: `${m.error || ''}${!m.gave_up && m.at ? ` · ${when(m.at)}에 다시` : ''}` }, h('span', { class: 'mirror-actions' }, pick)));
        });
        return h('div', { class: 'mirror-posters' },
            h('div', { class: 'mirror-wait' }, h('span', { class: 'muted', text: 'rclone 업로드 포스터(TMDB):' }), btn, h('span', { class: 'muted', text: prog || '예전에 올린 것 중 포스터가 없는 작품을 한꺼번에 찾습니다.' })),
            list.length ? h('div', { class: 'mirror-table', role: 'table' }, ...list) : null);
    }
    function pickPoster(m) {
        const kindSel = h('select', { class: 'select select-sm' }, [['tv', '드라마·TV'], ['movie', '영화']].map(([v, t]) => h('option', { value: v, text: t, selected: m.kind === v })));
        const qIn = h('input', { class: 'input', value: (m.titles || [])[0] || m.title || '' });
        const yIn = h('input', { class: 'input input-sm', placeholder: '연도', value: m.year || '', style: { width: '5rem' } });
        const out = h('div', { class: 'mirror-pick-list' });
        const choose = async (id, label) => {
            try {
                await api('/api/admin/plex-tg/posters', { method: 'POST', json: { action: 'set', tg: m.tg, mkey: m.mkey, kind: kindSel.value, tmdb_id: id } });
                toast(id ? `"${label}"(으)로 정했습니다.` : '작품 정보 없음으로 정했습니다.', 'success');
                dlg.close(); paintStatus();
            } catch (e) { toast(e.message, 'error'); }
        };
        const search = async () => {
            clear(out).appendChild(h('span', { class: 'muted', text: '찾는 중...' }));
            try {
                const r = await api('/api/admin/plex-tg/posters', { method: 'POST', json: { action: 'search', tg: m.tg, kind: kindSel.value, q: qIn.value, year: yIn.value } });
                clear(out);
                if (!r.results.length) out.appendChild(h('span', { class: 'muted', text: '결과가 없습니다. 이름을 바꿔 찾아 보세요.' }));
                for (const x of r.results) {
                    out.appendChild(h('button', { class: 'mirror-pick-item', type: 'button', on: { click: () => choose(x.id, x.title) } },
                        x.poster ? h('img', { src: x.poster, alt: '', loading: 'lazy' }) : h('span', { class: 'mirror-pick-noimg' }, icon('image')),
                        h('span', {}, h('b', { text: `${x.title}${x.year ? ` (${x.year})` : ''}` }), h('small', { class: 'muted', text: x.original && x.original !== x.title ? x.original : '' }))));
                }
            } catch (e) { clear(out).appendChild(h('span', { class: 'muted error', text: e.message })); }
        };
        const dlg = modal(`포스터 고르기 - ${m.title}`, h('div', { class: 'mirror-pick-dlg' },
            h('div', { class: 'toolbar' }, kindSel, qIn, yIn, h('button', { class: 'btn btn-accent', type: 'button', on: { click: search } }, icon('magnifying-glass'), ' 찾기')), out),
            [h('button', { class: 'btn', on: { click: () => choose(0, '') } }, '작품 정보 없음으로')]);
        search();
    }
    const plexErr = opts.plex.filter((p) => p.error).map((p) => h('p', { class: 'muted error', text: `${p.name}: ${p.error}` }));
    clear(pane).append(
        h('div', { class: 'src-card' },
            h('h3', { class: 'pane-title' }, icon('cloud-arrow-up'), ' 텔레그램 자동 올리기 (Plex · rclone 드라이브)'),
            h('p', { class: 'mirror-also' }, icon('circle-info'), ' 같은 기능이 ',
                h('a', { href: 'https://github.com/yume-script/bookoasis_assistant', target: '_blank', rel: 'noopener', text: 'BookOasis Assistant' }),
                '에도 있습니다 (사이드바 "텔레그램 자동 올리기"). 같은 채널에 둘 다 켜면 두 번 올라가니 한쪽에서만 켜세요.'),
            h('p', { text: '고른 Plex 라이브러리에 새 동영상(영화·에피소드)이 들어오면, 로그인해 둔 텔레그램 계정으로 고른 채널에 파일을 올립니다. '
                + '규칙을 처음 저장할 때 이미 있던 것은 올리지 않고 그 뒤에 들어온 것부터 올립니다. 같은 텔레그램 계정은 하나씩 차례로, 다른 계정은 동시에 올리고(한 계정이 요청 제한에 걸려도 다른 계정은 계속), 실패하면 다음 확인 때 다시(3번까지). '
                + '드라마는 작품·시즌·회차가 같으면(ST/SW 태그, mp4/mkv, 해상도와 상관없이) 이미 올린 것으로 보고 건너뜁니다. '
                + '한도를 넘는 파일은 ffmpeg로 시간을 나눠 "이름_0000", "이름_0001"…로 올리고(YMPlayer에서 이어서 재생), 외부 자막 파일도 같이 올립니다. '
                + 'Plex의 포스터·줄거리·장르·출연·회차 정보를 같이 남겨 텔레그램 화면에서 Plex처럼 보입니다. '
                + '규칙을 "rclone 드라이브 · 폴더"로 바꾸면 그 폴더에 새로 올라온 동영상을 텔레그램에서 바로 재생되는 mp4(H.264/AAC)로 바꿔 올립니다 '
                + '(큰 파일은 720p로 줄이고, 같은 이름의 SRT 자막이 있으면 화면에 입힘). rclone 업로드는 Plex 정보가 없어서 파일 이름으로 TMDB에서 작품을 찾아 포스터를 붙입니다(같은 드라마는 처음 찾은 것을 그대로).' }),
            ...(opts.telegram.length ? [] : [h('p', { class: 'muted error', text: '텔레그램 소스(로그인까지)가 있어야 합니다.' })]),
            ...plexErr,
            h('div', { class: 'row-2' }, field('확인 간격 (분)', intervalIn, '2~1440'), field('파일 크기 한도', maxSel, '넘는 파일은 한도의 몇 배인지만큼 같은 길이로 나눠 올립니다 (2배까지는 반씩, 서버에 ffmpeg 필요). 자동은 규칙마다 올리는 텔레그램 계정을 봅니다.')),
            h('div', { class: 'row-2' }, field('인코더', encSel, '그래픽 카드로 인코딩하면 CPU보다 몇 배 빠릅니다. 자동은 이 서버에서 실제로 되는 것을 골라 쓰고, 실패하면 CPU로 다시 합니다.'),
                field('CPU 인코딩 빠르기', presetSel, 'CPU로 할 때만. 빠를수록 같은 화질에 파일이 조금 커집니다.')),
            field('동시 인코딩', slotSel, '텔레그램 계정이 여럿이면 계정마다 따로 동시에 올립니다(같은 계정은 차례로). 인코딩은 CPU를 많이 써서 이만큼만 동시에 하고, 나머지는 차례를 기다립니다.'),
            field('제외할 파일 (정규식, 한 줄에 하나)', excludeIn, '파일 이름·제목·경로에 맞으면 올리지 않고 기록에 "제외"로 남깁니다. 예: S101, S201, Featurettes 폴더 아래는 (?i)(^|[\\\\/])featurettes[\\\\/] (대소문자 무시는 앞에 (?i)).'),
            field('올리기 시간대', hoursSel, '받기·인코딩·올리기를 이 시간에만 합니다 (사람들이 보는 시간에 서버를 쉬게). 새 항목 찾기는 늘 하고, 줄에 쌓아 두었다가 이 시간에 올립니다. 시험 올리기도 이 시간에만.'),
            rulesBox,
            h('div', { class: 'toolbar' }, h('button', { class: 'btn', on: { click: () => addRule() } }, icon('plus'), ' 규칙 추가'), save, check),
            h('p', { class: 'field-hint', text: '올리려면 그 채널에 글을 쓸 수 있어야 합니다(채널 관리자). Plex 서버가 이 컴퓨터에 있고 원본 파일 경로가 보이면 그대로 올리고, '
                + '아니면 Plex에서 데이터 폴더의 임시 폴더로 받은 뒤 올리고 지웁니다(파일 크기만큼 빈 공간 필요). mp4는 텔레그램 앱에서 바로 재생되고, mkv 등은 파일로 올라갑니다(YMPlayer에서는 재생됨).' })),
        h('div', { class: 'src-card' }, h('h3', { class: 'pane-title' }, icon('heart-pulse'), ' 상태'), statusBox));
    paintStatus();
}

function showMcpToken(r) {
    const name = 'ymplayer';
    const body = h('div', { class: 'whats-new mcp-made' },
        h('p', { class: 'muted error', text: '토큰은 지금 한 번만 보입니다. 잃어버리면 지우고 새로 만드세요.' }),
        h('h4', { text: '토큰' }), copyLine(r.token),
        h('h4', { text: 'Claude Code' }), copyLine(`claude mcp add --transport http ${name} ${r.url} --header "Authorization: Bearer ${r.token}"`),
        h('h4', { text: 'Claude 앱 (설정 > 커넥터 > 사용자 지정 커넥터 추가) · 헤더를 못 넣는 앱' }), copyLine(r.url_with_token),
        h('p', { class: 'field-hint', text: 'Claude 앱(claude.ai)의 커넥터는 Anthropic 서버에서 접속하므로 인터넷에서 열리는 https 주소여야 합니다. '
            + '집 안에서만 열리는 주소면 Claude Code나 Claude 데스크톱처럼 같은 네트워크에서 도는 앱을 쓰세요. 주소에 토큰이 들어 있으니 남에게 보여 주지 마세요.' }),
        h('h4', { text: '다른 MCP 앱 (JSON 설정)' }),
        copyLine(JSON.stringify({ mcpServers: { [name]: { type: 'http', url: r.url, headers: { Authorization: `Bearer ${r.token}` } } } })));
    const m = modal(`MCP 토큰 - ${r.item.name}`, body, [h('button', { class: 'btn btn-accent', on: { click: () => m.close() } }, '닫기')]);
}

function renderBackup(pane) {
    const fileIn = h('input', { type: 'file', accept: '.json,application/json', class: 'hidden' });
    const restoreBtn = h('button', { class: 'btn', on: { click: () => fileIn.click() } }, icon('upload'), ' 백업 파일로 복원');
    fileIn.addEventListener('change', async () => {
        const f = fileIn.files[0];
        fileIn.value = '';
        if (!f) return;
        let data;
        try { data = JSON.parse(await f.text()); } catch (e) { return toast('JSON 파일이 아닙니다.', 'error'); }
        const when = data.created ? new Date(data.created * 1000).toLocaleString() : '?';
        const n = (data.config && data.config.sources || []).length, u = (data.users || []).length;
        if (!confirm(`${when}에 만든 백업(소스 ${n}개, 사용자 ${u}명)으로 지금 설정과 사용자를 모두 바꿀까요?`)) return;
        restoreBtn.disabled = true;
        try {
            const res = await api('/api/admin/restore', { method: 'POST', json: data });
            toast(`복원했습니다 (소스 ${res.sources}개, 사용자 ${res.users}명). 다시 불러옵니다...`, 'success');
            setTimeout(() => { location.href = res.still_logged_in ? '/' : '/login'; }, 1200);
        } catch (e) {
            toast(`복원 실패: ${e.message}`, 'error', 7000);
        } finally {
            restoreBtn.disabled = false;
        }
    });
    pane.append(h('div', { class: 'src-card backup-card' },
        h('h3', { class: 'pane-title' }, icon('download'), ' 백업 내려받기'),
        h('p', { text: '소스 설정(Plex 토큰, 텔레그램 API Hash 포함), 사용자 계정(비밀번호는 해시), 사용자별 즐겨찾기를 JSON 파일 하나로 받습니다.' }),
        h('p', { class: 'muted error', text: '토큰이 들어 있으니 안전한 곳에 보관하세요. 텔레그램 로그인 세션과 영상 색인/이어보기는 들어가지 않습니다 (다른 서버로 옮기면 텔레그램은 다시 로그인).' }),
        h('a', { class: 'btn btn-accent', href: '/api/admin/backup', download: '' }, icon('download'), ' 백업 파일 받기')),
    h('div', { class: 'src-card backup-card' },
        h('h3', { class: 'pane-title' }, icon('upload'), ' 복원'),
        h('p', { text: '백업 파일의 내용으로 지금 설정과 사용자 목록을 통째로 바꿉니다. 내 계정이 백업에 없거나 관리자가 아니면 로그인 화면으로 갑니다.' }),
        restoreBtn, fileIn));
}

// 소스 아이콘 고르기 (Font Awesome solid 이름, 화면에 보일 이름)
const SOURCE_ICONS = [
    ['server', '서버'], ['film', '영화'], ['tv', 'TV'], ['clapperboard', '클래퍼'], ['video', '비디오'], ['paper-plane', '텔레그램'],
    ['tower-broadcast', '방송'], ['satellite-dish', '위성'], ['radio', '라디오'], ['podcast', '팟캐스트'], ['music', '음악'],
    ['headphones', '헤드폰'], ['microphone', '마이크'], ['book', '책'], ['book-open', '펼친 책'], ['newspaper', '신문'],
    ['face-laugh', '예능'], ['masks-theater', '드라마'], ['dragon', '애니'], ['child', '어린이'], ['futbol', '축구'],
    ['baseball', '야구'], ['basketball', '농구'], ['gamepad', '게임'], ['earth-asia', '해외'], ['star', '별'], ['heart', '하트'],
    ['fire', '인기'], ['bolt', '번개'], ['crown', '왕관'], ['folder', '폴더'], ['box-archive', '보관함'], ['house', '집'],
    ['mug-hot', '커피'], ['utensils', '요리'], ['camera', '카메라'], ['image', '사진'], ['circle-play', '재생'],
];
