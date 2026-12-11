// 설정: 소스(Plex 서버, IPTV 재생목록) 추가/수정/삭제. 저장하면 서버의 data/config.json에 들어간다.
// Plex는 토큰을 직접 넣거나, plex.tv PIN 로그인으로 서버 목록을 받아 고를 수 있다.
import { h, icon, clear, api, toast, modal, storeGet, storeSet } from '../util.js';
import { registry } from '../providers/index.js';
import { PlexProvider } from '../providers/plex.js';
import { applyBranding } from '../brand.js';
import { setGithubInfo, showGithubUpdate } from '../notice.js';
import { ownThemeLabel, setDefaults, themePicker, useDefaultTheme } from '../theme.js';
import { CHANGELOG, CREDITS, REPO } from '../credits.js';
import { iptvOrgDialog } from '../iptvorg.js';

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
                icon('tower-broadcast'), ' IPTV 추가'),
            h('button', { class: 'btn iptvorg-add', on: { click: () => iptvOrgDialog(({ url, name }) => add({ type: 'iptv', name, m3u: url, epg: '', enabled: true })) } },
                icon('earth-asia'), ' 공개 IPTV (iptv-org)')],
        'M3U·EPG 주소는 한 줄에 하나씩 여러 개를 넣으면 하나로 합쳐집니다. 집 안 IPTV(셋톱박스) 망의 멀티캐스트 채널(udp:// · rtp://)은 VLC 탭에서 넣습니다.'],
        ['vlc', 'circle-play', 'VLC', () => [
            h('button', { class: 'btn vlc-add', on: { click: () => add({ type: 'iptv', vlc: true, name: 'VLC', icon: 'circle-play', m3u: '', epg: '', enabled: true }) } },
                icon('circle-play'), ' VLC 추가')],
        'VLC처럼 아무 인터넷 주소나 넣어 봅니다: M3U 재생목록 주소, 방송 주소(.m3u8 · .mpd · .ts), 영상 파일 주소(.mp4 · .mkv …), '
            + 'PC의 M3U 파일. 한 줄에 하나씩, "이름 | 주소"로 적으면 그 이름으로 나옵니다. 라이브 TV 화면에서 채널처럼 열립니다. '
            + '집 안 IPTV(셋톱박스) 망의 멀티캐스트 채널(udp:// · rtp://)이 든 M3U도 붙여 넣으면 이 서버가 받아 재생기로 보내 줍니다 (아래 "멀티캐스트 채널" 설정, 이 서버가 IPTV 망에 연결되어 있어야 함).'],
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
            + '먼저 넣은 계정의 값을 같이 씁니다. API Hash는 이 서버에만 저장됩니다.'],
        ['radio', 'radio', '라디오', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'radio', name: '라디오', enabled: true }) } },
                icon('radio'), ' 라디오 추가'),
            h('button', { class: 'btn', on: { click: () => add({ type: 'kradio', name: '공중파 라디오', enabled: true }) } },
                icon('tower-cell'), ' 공중파 라디오 추가')],
        '라디오는 직접 넣은 방송 주소 목록, 공중파 라디오는 한국 지상파·지역 라디오(KBS·MBC·SBS와 지역국, EBS, CBS, TBN, 공동체 라디오 등)를 지역별 채널로 보여 줍니다. '
            + '공중파 채널 목록과 방송 주소는 공개 저장소 BSofDeath/radio.bsod.kr에서 하루에 한 번 받아 오고, 접속할 때마다 주소가 바뀌는 방송(KBS·MBC·SBS 등)은 서버가 방송사에 물어 받습니다.'],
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
        ['news', 'newspaper', '신문·RSS', () => [
            h('button', { class: 'btn', on: { click: () => add({ type: 'news', name: '신문', feeds: [], enabled: true }) } },
                icon('newspaper'), ' 신문 추가')],
        '고른 언론사의 RSS를 분류(종합·경제·방송·통신·인터넷·IT·과학·해외·영문)별로 보고 [최신 뉴스]로 섞어 봅니다. 다른 언론사·블로그는 아래 "직접 넣는 RSS"에 분류와 함께 적습니다. '
            + '피드는 서버가 10분마다 새로 받고, 기사를 누르면 피드에 든 본문을 읽은 뒤 [원문]으로 기사 페이지를 엽니다.'],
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
    // 설정에서 한 탭으로 묶는 종류 (공중파 라디오는 라디오 탭 안의 항목 탭으로)
    const GROUP = { kradio: 'radio', rss: 'news' };
    const groupOf = (t) => GROUP[t] || t;
    const grp = (src) => (src.type === 'iptv' && src.vlc ? 'vlc' : groupOf(src.type));   // VLC: IPTV 소스지만 탭은 따로
    let srcType = groupOf(storeGet('yp_settings_srctype', ''));
    if (!SRC_TYPES.some(([t]) => t === srcType)) srcType = drafts[0] ? grp(drafts[0]) : 'plex';
    const srcTabs = h('div', { class: 'tabs src-tabs', role: 'tablist' });
    const addBar = h('div', { class: 'toolbar pane-toolbar' });
    const srcNote = h('p', { class: 'muted settings-note' });
    const epgBox = h('div', { class: 'hidden' });   // IPTV 탭의 "공통": 출처 순서 + 내장 EPG (epgmaker.py)
    // 한 종류에 소스가 여럿(또는 공통 설정이 있으면): 소스마다 탭 - 한 화면에 카드를 다 늘어놓으면 알아보기 어려워서
    const itemTabs = h('div', { class: 'tabs item-tabs', role: 'tablist' });
    const COMMON = { iptv: '공통' };
    // 항목이 하나여도 탭을 보이는 종류 (여러 개 넣는 일이 많은 것들)
    const ALWAYS_TABS = new Set(['plex', 'iptv', 'vlc', 'telegram', 'radio']);   // 종류별 공통 설정 탭 (IPTV: 내장 EPG)
    const itemSel = storeGet('yp_settings_item', {}) || {};
    const newKeys = new WeakMap();   // 아직 저장 안 한 소스(id 없음)의 탭 키
    const keyOf = (src) => src.id || newKeys.get(src) || (newKeys.set(src, `new-${Math.random().toString(36).slice(2)}`), newKeys.get(src));
    const showSrcType = (t) => {
        srcType = t;
        storeSet('yp_settings_srctype', t);
        const [, , , buttons, note] = SRC_TYPES.find(([x]) => x === t);
        clear(addBar).append(...buttons(), itemTabs, saveBtn);
        srcNote.textContent = note;
        srcNote.classList.toggle('hidden', !note);
        if (t === 'iptv' && !epgBox.firstChild) renderIptvCommon(epgBox);
        draw();
    };
    const panes = {
        sources: h('div', { class: 'settings-pane' }, srcTabs, addBar, srcNote, epgBox, list),
        general: h('div', { class: 'settings-pane' }),
        users: h('div', { class: 'settings-pane' }, usersBox()),
        status: h('div', { class: 'settings-pane' }),
        cache: h('div', { class: 'settings-pane' }),
        look: h('div', { class: 'settings-pane' }),
        backup: h('div', { class: 'settings-pane' }),
        mcp: h('div', { class: 'settings-pane' }),
        discord: h('div', { class: 'settings-pane' }),
        logs: h('div', { class: 'settings-pane' }),
        thanks: h('div', { class: 'settings-pane' }),
    };
    // (텔레그램 자동 올리기 탭은 없앴다 - 따로 설치하는 tgup: https://github.com/yume-script/tgup)
    const TABS = [['sources', 'layer-group', '소스'], ['general', 'sliders', '공통'], ['users', 'users', '사용자'], ['status', 'heart-pulse', '상태'], ['cache', 'hard-drive', '캐시'], ['look', 'palette', '화면'], ['backup', 'box-archive', '백업'], ['mcp', 'robot', 'MCP'], ['discord', 'comment-dots', '디스코드'], ['logs', 'file-lines', '로그'], ['thanks', 'heart', 'Thanks to']];
    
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
        itemSel[grp(src)] = keyOf(src);   // 새로 넣은 소스의 탭으로
        touch();
        if (grp(src) !== srcType) showSrcType(grp(src)); else draw();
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

    /** VLC 소스: 주소 칸 (M3U · 방송 · 영상 주소) + M3U 파일 불러오기 + (선택) 편성표 */
    function vlcFields(src) {
        return [
            m3uUrlField(src, 'vlc'),
            m3uTextField(src, 'vlc'),
            field('EPG(XMLTV) 주소 (선택)', bindInput(src, 'epg', h('textarea', {
                class: 'input url-list', rows: Math.max(1, (src.epg || '').split('\n').length), spellcheck: false, text: src.epg || '',
                placeholder: '편성표가 있으면 - .xml 또는 .xml.gz (여러 개면 한 줄에 하나씩)',
            }))),
            mcastFields(src),
        ];
    }

    /** M3U 주소 칸 + [공개 IPTV(iptv-org)에서 고르기] (고른 주소를 맨 아래 줄에 더한다) */
    function m3uUrlField(src, mode = '') {
        const box = field(mode === 'vlc' ? '주소 (M3U · 방송 · 영상)' : 'M3U 주소 · 방송 주소', bindInput(src, 'm3u', h('textarea', {
            class: 'input url-list', rows: Math.max(mode === 'vlc' ? 4 : 2, (src.m3u || '').split('\n').length), spellcheck: false, text: src.m3u || '',
            placeholder: mode === 'vlc'
                ? '아리랑 | https://…/playlist.m3u8\n영화 | https://…/movie.mp4\nhttps://…/list.m3u\n(한 줄에 하나 - "이름 | 주소" 또는 주소만)'
                : 'https://iptv-org.github.io/iptv/countries/kr.m3u\n/home/me/iptv/my.m3u (이 서버 안의 파일)\n아리랑 | https://…/playlist.m3u8 (방송 주소 하나 - "이름 | 주소")\n(여러 개면 한 줄에 하나씩)',
        })), 'M3U 목록 주소뿐 아니라 방송·영상 주소 하나(.m3u8 · .mpd · .mp4 · .ts …)도 넣을 수 있습니다 - 그 주소가 채널 하나가 됩니다 ("이름 | 주소"로 적으면 그 이름, 아니면 주소에서 짐작). '
            + '여러 개를 넣으면 한 채널 목록으로 합칩니다. 같은 채널은 위 주소의 것을 쓰고, 아래 주소는 예비로 둡니다. '
            + '이 서버 안의 파일은 경로를 그대로 넣습니다 (/경로/파일.m3u, file:///경로, 또는 데이터 폴더 기준 상대 경로 - 도커면 컨테이너 안의 경로). 파일을 고치면 다음에 열 때 새로 읽습니다.');
        const area = box.querySelector('textarea');
        const pick = h('button', { type: 'button', class: 'btn btn-sm iptvorg-pick', on: { click: (e) => {
            e.preventDefault();
            iptvOrgDialog(({ url }) => {
                const lines = (area.value || '').split('\n').map((x) => x.trim()).filter(Boolean);
                if (!lines.includes(url)) lines.push(url);
                area.value = lines.join('\n');
                area.rows = Math.max(2, lines.length);
                area.dispatchEvent(new Event('input'));
            }, '주소에 넣기');
        } } }, icon('earth-asia'), ' 공개 IPTV (iptv-org)에서 고르기');
        return h('div', { class: 'm3u-url-field' }, box, pick);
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

    /** 지금 종류의 소스 탭을 그리고 고른 탭 키를 돌려준다 (탭이 없으면 '' - 카드를 다 보임) */
    function drawItemTabs() {
        const mine = drafts.filter((d) => grp(d) === srcType);
        const common = COMMON[srcType];
        if (!common && mine.length < (ALWAYS_TABS.has(srcType) ? 1 : 2)) { clear(itemTabs).classList.add('hidden'); return ''; }
        const keys = [...(common ? ['common'] : []), ...mine.map(keyOf)];
        let sel = itemSel[srcType];
        if (!keys.includes(sel)) sel = keys[0];
        itemSel[srcType] = sel;
        storeSet('yp_settings_item', Object.fromEntries(Object.entries(itemSel).filter(([, v]) => !String(v).startsWith('new-'))));
        const pick = (k) => { itemSel[srcType] = k; draw(); };
        itemTabs.classList.remove('hidden');
        clear(itemTabs).append(
            ...(common ? [h('button', { class: `tab${sel === 'common' ? ' active' : ''}`, role: 'tab', on: { click: () => pick('common') } }, icon('sliders'), ` ${common}`)] : []),
            ...mine.map((src) => h('button', {
                class: `tab${keyOf(src) === sel ? ' active' : ''}${src.enabled ? '' : ' off'}`, role: 'tab', title: src.enabled ? '' : '꺼 둠',
                on: { click: () => pick(keyOf(src)) },
            }, icon(src.icon || TYPE_ICON[src.type] || 'circle'), ` ${src.name || '(이름 없음)'}`)));
        return sel;
    }

    function draw() {
        clear(list);
        // 하위 탭 (소스 수와 함께)
        clear(srcTabs).append(...SRC_TYPES.map(([t, ic, label]) => {
            const n = drafts.filter((d) => grp(d) === t).length;
            return h('button', {
                class: `tab${t === srcType ? ' active' : ''}`, role: 'tab', on: { click: () => showSrcType(t) },
            }, icon(ic), ` ${label}`, n ? h('span', { class: 'tab-count', text: String(n) }) : null);
        }));
        const sel = drawItemTabs();
        epgBox.classList.toggle('hidden', !(srcType === 'iptv' && sel === 'common'));
        if (!drafts.some((d) => grp(d) === srcType) && sel !== 'common') {
            const label = SRC_TYPES.find(([t]) => t === srcType)[2];
            list.appendChild(h('div', { class: 'empty small' }, h('p', { text: `${label} 소스가 없습니다. 위 버튼으로 추가하세요.` })));
        }
        drafts.forEach((src, i) => {
            if (grp(src) !== srcType) return;
            if (sel && keyOf(src) !== sel) return;   // (탭이 있으면 고른 소스만)
            const isPlex = src.type === 'plex';
            const isTg = src.type === 'telegram';
            const isRadio = src.type === 'radio';
            const isPod = src.type === 'podcast';
            const isCctv = src.type === 'cctv';
            const isReading = src.type === 'brunch' || src.type === 'recipe';
            const isKr = src.type === 'kradio';
            const isBo = src.type === 'bookoasis';
            const isVlc = src.type === 'iptv' && !!src.vlc;
            const isNews = src.type === 'news' || src.type === 'rss';
            const fields = isNews ? newsFields(src) : isVlc ? vlcFields(src) : src.type === 'shyni' ? shyniFields(src) : isBo ? bookoasisFields(src) : isKr ? [kradioLogos(src)] : isReading ? [h('p', { class: 'field-hint', text: src.type === 'brunch'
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
                h('label', { class: 'check' }, bindInput(src, 'hero', h('input', { type: 'checkbox', checked: src.hero !== false }), 'checked'),
                    ' 영화·TV 라이브러리 위쪽에 배경 그림 배너 (최근 추가된 작품을 넘겨 보기)'),
                libraryPicker(src),
            ] : [
                m3uUrlField(src),
                m3uTextField(src),
                field('EPG(XMLTV) 주소', bindInput(src, 'epg', h('textarea', {
                    class: 'input url-list', rows: Math.max(1, (src.epg || '').split('\n').length), spellcheck: false, text: src.epg || '',
                    placeholder: '선택 - .xml 또는 .xml.gz (여러 개면 한 줄에 하나씩)',
                })), '편성표 채널 매칭: tvg-id → 채널 표시명 순서로 찾습니다. 이 서버 안의 파일(.xml · .xml.gz)도 경로로 넣을 수 있습니다.'),
                h('label', { class: 'check' }, bindInput(src, 'epg_builtin', h('input', { type: 'checkbox', checked: !!src.epg_builtin }), 'checked'),
                    ' 내장 EPG 사용 (위 "내장 EPG"가 이 소스의 채널 이름으로 만든 편성표를 합침)'),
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
                liveFields(src),
            ];
            // 같은 종류끼리만 자리를 바꾼다 (다른 탭의 소스를 건너뛰고 가장 가까운 같은 종류와)
            const move = (d) => {
                let j = i + d;
                while (j >= 0 && j < drafts.length && grp(drafts[j]) !== grp(src)) j += d;
                if (j < 0 || j >= drafts.length) return;
                [drafts[i], drafts[j]] = [drafts[j], drafts[i]]; touch(); draw();
            };
            list.appendChild(h('div', { class: `src-card${src.enabled ? '' : ' disabled'}` },
                h('div', { class: 'src-head' },
                    h('span', { class: `src-type ${src.type}` },
                        icon(src.type === 'news' ? 'newspaper' : src.type === 'rss' ? 'rss' : isVlc ? 'circle-play' : src.type === 'recipe' ? 'utensils' : src.type === 'brunch' ? 'mug-hot' : isKr ? 'tower-cell' : isBo ? 'book' : isCctv ? 'video' : isPod ? 'podcast' : isRadio ? 'radio' : isTg ? 'paper-plane' : isPlex ? 'server' : 'tower-broadcast'),
                        src.type === 'news' ? ' 신문' : src.type === 'rss' ? ' RSS' : isVlc ? ' VLC' : src.type === 'recipe' ? ' 레시피' : src.type === 'brunch' ? ' 브런치' : isKr ? ' 공중파 라디오' : isBo ? ' BookOasis' : isCctv ? ' CCTV' : isPod ? ' 팟캐스트' : isRadio ? ' 라디오' : isTg ? ' 텔레그램' : isPlex ? ' Plex' : ' IPTV'),
                    bindInput(src, 'name', h('input', { class: 'input src-name', value: src.name || '', placeholder: '이름', on: { input: () => setTimeout(drawItemTabs), change: () => setTimeout(drawItemTabs) } })),
                    sourceLook(src),
                    h('label', { class: 'check' }, bindInput(src, 'enabled', h('input', { type: 'checkbox', checked: !!src.enabled, on: { change: () => setTimeout(drawItemTabs) } }), 'checked'), ' 사용'),
                    h('button', { class: 'icon-btn', title: '위로', on: { click: () => move(-1) } }, icon('arrow-up')),
                    h('button', { class: 'icon-btn', title: '아래로', on: { click: () => move(1) } }, icon('arrow-down')),
                    h('button', {
                        class: 'icon-btn danger', title: '삭제',
                        on: { click: () => { if (confirm(`"${src.name}" 소스를 지울까요?`)) { drafts.splice(i, 1); touch(); draw(); } } },
                    }, icon('trash'))),
                h('div', { class: 'src-fields' }, fields)));
        });
    }

    /** 신문: 언론사·분야 고르기 + 직접 넣는 RSS / RSS: 피드 주소 ("주소 | 이름" 한 줄에 하나) */
    function newsFields(src) {
        src.feeds = src.feeds || [];
        const toText = (list) => (list || []).map((f) => (src.type === 'rss' ? [f.url, f.title] : [f.url, f.group || '', f.title])
            .join(' | ').replace(/( \| )+$/, '')).join('\n');
        const area = h('textarea', {
            class: 'input url-list', rows: Math.min(12, Math.max(3, src.feeds.length + 1)), spellcheck: false, text: toText(src.feeds),
            placeholder: src.type === 'rss' ? 'https://example.com/rss | 이름 (한 줄에 하나, 이름은 선택)'
                : 'http://www.ddanzi.com/rss/s/news | 통신·인터넷 | 딴지일보\nhttps://blog.example.com/rss | 블로그 | 내 블로그',
        });
        area.addEventListener('input', () => {
            src.feeds = area.value.split('\n').map((line) => line.split('|').map((x) => x.trim()))
                .filter(([url]) => /^https?:\/\/\S+$/.test(url || ''))
                .map((p) => (src.type !== 'rss' && p.length >= 3 ? { url: p[0], group: p[1], title: p.slice(2).join(' | ') } : { url: p[0], title: p[1] || '' }));
            touch();
        });
        // 로고: 그림 없는 기사의 카드에는 언론사·사이트 홈페이지의 로고 - 다른 그림을 쓰려면 "이름 | 그림 주소"
        const logoArea = h('textarea', {
            class: 'input url-list', rows: Math.min(10, Math.max(2, (src.logos || []).length + 1)), spellcheck: false,
            text: (src.logos || []).map((l) => `${l.name} | ${l.url}`).join('\n'),
            placeholder: src.type === 'rss' ? '내 블로그 | https://example.com/cover.jpg' : '연합뉴스 | https://example.com/yna.png\n내 블로그 | https://example.com/cover.jpg',
        });
        logoArea.addEventListener('input', () => {
            src.logos = logoArea.value.split('\n').map((line) => { const i = line.lastIndexOf('|'); return i < 0 ? [] : [line.slice(0, i).trim(), line.slice(i + 1).trim()]; })
                .filter(([name, url]) => name && /^https?:\/\/\S+$/.test(url || '')).map(([name, url]) => ({ name, url }));
            touch();
        });
        const logoField = field('로고 · 대표 그림 (선택)', logoArea, '그림이 없는 기사의 카드에는 언론사·사이트 홈페이지의 로고를 그립니다 (서버가 찾아 받아 둠). '
            + '다른 그림을 쓰려면 한 줄에 하나 "이름 | 그림 주소" - 이름은 언론사 이름(예: 연합뉴스) 또는 RSS에 적은 이름. 넣은 그림은 카드의 그림 자리를 채웁니다.');
        if (src.type === 'rss') {
            return [field('RSS·Atom 주소', area, '블로그·사이트·언론사의 RSS 또는 Atom 주소. 이름을 비우면 주소로 보입니다. '
                + '사이드바의 이 항목에서 [최신 글]은 모든 피드를 섞어 최신순으로, 피드마다 따로도 봅니다.'), logoField];
        }
        const outletsBox = h('div', { class: 'news-groups' }, h('span', { class: 'muted', text: '불러오는 중...' }));
        const catsBox = h('div', { class: 'row-inline news-checks' });
        api('/api/admin/news/outlets').then((d) => {
            if (!Array.isArray(src.outlets)) src.outlets = d.defaults.slice();
            if (!Array.isArray(src.cats)) src.cats = d.categories.map(([c]) => c);
            const ids = d.outlets.map((o) => o.id);
            const set = (oid, on) => { src.outlets = ids.filter((k) => (k === oid ? on : src.outlets.includes(k))); touch(); };
            outletsBox.replaceChildren(...d.groups.map(([gid, gname]) => {
                const mine = d.outlets.filter((o) => o.group === gid);
                const boxes = mine.map((o) => h('input', { type: 'checkbox', checked: src.outlets.includes(o.id), on: { change: (e) => set(o.id, e.target.checked) } }));
                // 분류 이름의 체크: 그 분류 언론사를 한꺼번에 켜고 끄기
                const all = h('input', { type: 'checkbox', checked: mine.every((o) => src.outlets.includes(o.id)), on: { change: (e) => {
                    mine.forEach((o, i) => { boxes[i].checked = e.target.checked; set(o.id, e.target.checked); });
                } } });
                boxes.forEach((b) => b.addEventListener('change', () => { all.checked = boxes.every((x) => x.checked); }));
                return h('div', { class: 'news-group' },
                    h('label', { class: 'check news-group-name' }, all, h('b', { text: ` ${gname}` })),
                    h('div', { class: 'row-inline news-checks' }, mine.map((o, i) => h('label', { class: 'check' }, boxes[i],
                        ` ${o.name}${o.cats.length > 1 ? ` (+${o.cats.length - 1} 분야)` : ''}`))));
            }));
            catsBox.replaceChildren(...d.categories.filter(([c]) => c !== 'all').map(([c, label]) => h('label', { class: 'check' },
                h('input', { type: 'checkbox', checked: src.cats.includes(c), on: { change: (e) => {
                    src.cats = d.categories.map(([k]) => k).filter((k) => k === 'all' || (k === c ? e.target.checked : src.cats.includes(k)));
                    touch();
                } } }), ` ${label}`)));
        }).catch((e) => outletsBox.replaceChildren(h('span', { class: 'muted error', text: `언론사 목록을 받지 못했습니다: ${e.message}` })));
        return [
            h('div', { class: 'field' }, h('span', { class: 'field-label', text: '언론사' }), outletsBox,
                h('span', { class: 'field-hint', text: '분류(종합·경제·방송·통신·인터넷·IT·과학·해외·영문)마다 라이브러리 하나 - 그 화면 위쪽 단추로 언론사를 고릅니다. '
                    + '[최신 뉴스]는 고른 언론사의 기사를 모두 섞어 최신순으로 보여 줍니다.' })),
            h('div', { class: 'field' }, h('span', { class: 'field-label', text: '분야 피드' }), catsBox,
                h('span', { class: 'field-hint', text: '분야 피드가 있는 언론사(조선·동아·한겨레·경향 정치·경제·사회·국제·문화·스포츠·오피니언, 국민일보·세계일보 일부)는 '
                    + '고른 분야를 "언론사 · 분야" 단추로 따로 보여 줍니다.' })),
            field('직접 넣는 RSS (선택)', area, '한 줄에 하나 "주소 | 분류 | 이름". 분류가 위의 분류(종합·경제·방송·통신·인터넷·IT·과학·해외·영문)면 그 안에 언론사처럼 들어가고, '
                + '없던 이름이면 그 이름의 분류가 새로 생깁니다. 분류를 비우거나 "주소 | 이름"만 적으면 "기타" 분류로 갑니다.'),
            logoField,
        ];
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
        // 플러그인 뷰어: BookOasis 사이드바의 플러그인 화면 가운데 YMPlayer에서 열 것 (관리자가 고른 것만)
        if (!Array.isArray(src.plugins)) src.plugins = [];
        const plugBox = h('div', { class: 'row-inline' });
        const plugHint = h('span', { class: 'field-hint' });
        const paintPlugs = (found) => {
            const byId = new Map(found.map((x) => [x.id, x]));
            const rows = [...found, ...src.plugins.filter((x) => !byId.has(x.id)).map((x) => ({ ...x, gone: found.length > 0 }))];
            if (!rows.length) { plugBox.replaceChildren(h('span', { class: 'muted', text: '[플러그인 목록 불러오기]를 누르면 BookOasis의 플러그인 화면이 나옵니다.' })); return; }
            plugBox.replaceChildren(...rows.map((x) => h('label', { class: 'check', title: x.id },
                h('input', { type: 'checkbox', checked: src.plugins.some((y) => y.id === x.id), on: { change: (e) => {
                    const rest = src.plugins.filter((y) => y.id !== x.id);
                    src.plugins = e.target.checked ? [...rest, { id: x.id, title: x.title, icon: x.icon || '', sessions: x.sessions || [] }] : rest;
                    touch();
                } } }), ` ${x.title || x.id}`, x.gone ? h('span', { class: 'muted', text: ' (지금 목록에 없음)' }) : null,
                x.hidden ? h('span', { class: 'muted', text: ' (사이드바에 없음 - 플러그인 허브 등)' }) : null)));
        };
        paintPlugs([]);
        const plugBtn = h('button', { class: 'btn', type: 'button', on: { click: async () => {
            plugBtn.disabled = true;
            plugHint.textContent = '불러오는 중...';
            try {
                const r = await api('/api/admin/bookoasis/plugins', { method: 'POST', json: { id: src.id, url: src.url, username: src.username, password: src.password,
                    sessions: src.sessions, verify_ssl: src.verify_ssl !== false } });
                paintPlugs(r.plugins || []);
                plugHint.textContent = r.plugins && r.plugins.length ? `플러그인 화면 ${r.plugins.length}개` : '이 계정이 볼 수 있는 플러그인 화면이 없습니다.';
            } catch (e) {
                plugHint.textContent = `실패: ${e.message}`;
            } finally {
                plugBtn.disabled = false;
            }
        } } }, icon('puzzle-piece'), ' 플러그인 목록 불러오기');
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
            h('div', { class: 'field' }, h('span', { class: 'field-label', text: '플러그인 뷰어' }), plugBox,
                h('div', { class: 'toolbar' }, plugBtn, plugHint),
                h('span', { class: 'field-hint', text: '고른 플러그인 화면만 이 소스의 라이브러리로 열립니다 (BookOasis 사이드바의 플러그인 화면과 같은 것). '
                    + '플러그인 화면은 이 소스를 허락받은 YMPlayer 사용자 모두에게 보이고, 이 YMPlayer 주소 안에서 돌아가므로 믿을 수 있는 플러그인만 고르세요. '
                    + 'BookOasis 화면에 기대는 기능(책 열기 등)은 안 될 수 있습니다.' })),
        ];
    }

    /** Shyni 소스: 주소·계정·재생 방식 + 연결 확인 */
    /** IPTV: 주소로 받을 수 없는 M3U (셋톱박스용 멀티캐스트 목록 등) - 붙여 넣거나 파일로 */
    function m3uTextField(src, mode = '') {
        const ta = bindInput(src, 'm3u_text', h('textarea', {
            class: 'input url-list', rows: Math.min(14, Math.max(2, (src.m3u_text || '').split('\n').length)), spellcheck: false, text: src.m3u_text || '',
            placeholder: '#EXTM3U\n#EXTINF:-1 tvg-id="KBS1" group-title="지상파",KBS1\nudp://@239.192.67.100:49220\n뉴스 | https://…/live.m3u8',
        }));
        const file = h('input', { type: 'file', accept: '.m3u,.m3u8,.txt,audio/x-mpegurl,application/vnd.apple.mpegurl', hidden: true });
        file.addEventListener('change', async () => {
            const f = file.files && file.files[0];
            if (!f) return;
            ta.value = (await f.text()).replace(/\r\n/g, '\n').trim();
            ta.dispatchEvent(new Event('input', { bubbles: true }));
            ta.dispatchEvent(new Event('change', { bubbles: true }));
            file.value = '';
        });
        return h('div', {},
            field('M3U 내용 붙여 넣기 (선택)', ta, 'M3U 주소 대신, 또는 주소와 함께. 위 주소 목록 뒤에 합칩니다. #EXTINF 없이 주소만 (또는 "이름 | 주소") 한 줄에 하나씩 적어도 됩니다. '
                + (mode === 'vlc'
                    ? '멀티캐스트 채널(udp:// · rtp://, 앞의 @는 있어도 없어도 됨)은 이 서버가 받아 보냅니다 - 아래 "멀티캐스트 채널" 설정.'
                    : '멀티캐스트 채널(udp:// · rtp://)은 VLC 소스에 넣으세요 (받을 네트워크 카드·변환 설정이 거기 있습니다).')),
            h('button', { class: 'btn btn-sm', type: 'button', on: { click: () => file.click() } }, icon('file-arrow-up'), ' M3U 파일 불러오기'),
            file);
    }

    /** VLC: M3U에 멀티캐스트(udp:// · rtp://) 채널이 있을 때 - 받을 네트워크 카드, 변환 (udpcast.py) */
    /** 내장 라이브 (livetv.py): KBS·MBC·SBS 온에어를 이 소스의 채널로 */
    function liveFields(src) {
        const pick = (p) => {
            const box = h('input', { type: 'checkbox', checked: (src.live || []).includes(p) });
            box.addEventListener('change', () => {
                const on = new Set(src.live || []);
                if (box.checked) on.add(p); else on.delete(p);
                src.live = ['kbs', 'mbc', 'sbs', 'wavve', 'tving'].filter((x) => on.has(x));
                touch();
                if (p === 'wavve') wv.classList.toggle('hidden', !box.checked);
            });
            return h('label', { class: 'check', title: p === 'tving' ? '티빙 편성표만 - 누르면 티빙 사이트에서 엽니다 (로그인·재생은 티빙에서)' : '' },
                box, ` ${p === 'wavve' ? '웨이브' : p === 'tving' ? '티빙 (편성표·티빙에서 보기)' : p.toUpperCase()}`);
        };
        // 웨이브: 내 웨이브 계정으로 로그인해 라이브 채널을 넣는다 (DRM 채널은 "웨이브에서 보기"로)
        const wv = h('div', { class: `wavve-login${(src.live || []).includes('wavve') ? '' : ' hidden'}` },
            h('div', { class: 'row-2' },
                field('웨이브 아이디', bindInput(src, 'wavve_id', h('input', { class: 'input', value: src.wavve_id || '', autocomplete: 'off', spellcheck: false, placeholder: '웨이브 로그인 아이디(이메일)' }))),
                field('웨이브 비밀번호', bindInput(src, 'wavve_password', h('input', {
                    class: 'input', type: 'password', value: '', autocomplete: 'new-password',
                    placeholder: src.has_wavve_password ? '저장된 비밀번호 사용 중 (바꿀 때만 입력)' : '웨이브 비밀번호',
                })))),
            h('p', { class: 'field-hint', text: '웨이브 계정으로 로그인해 이용권으로 볼 수 있는 라이브 채널을 넣습니다. DRM(복제 방지)이 걸린 채널은 YMP에서 재생하지 않고 '
                + '[웨이브에서 보기]로 웨이브 사이트를 엽니다. 비밀번호는 서버에만 저장되고 이 화면에는 다시 보이지 않습니다. 웨이브도 한국 밖 서버는 막습니다. '
                + '(웨이브 간편 로그인(카카오·네이버 등) 계정은 웨이브에서 비밀번호를 따로 만들어야 합니다.)' }));
        return h('details', { class: 'live-builtin', open: !!(src.live && src.live.length) },
            h('summary', { text: '내장 라이브 (KBS·MBC·SBS 온에어 · 웨이브 · 티빙)' }),
            h('p', { class: 'field-hint', text: '방송사 홈페이지의 무료 실시간 방송을 이 소스의 채널로 넣습니다 (M3U 없이도 됨). 이 서버가 방송사에 그때그때 방송 주소를 물어 '
                + '중계합니다. 방송사들이 한국 밖에서 오는 요청은 막으므로 서버가 한국에 있어야 하고, 저작권 때문에 온에어를 막은 방송(스포츠 중계 등)은 나오지 않습니다. '
                + 'M3U(예: alive가 만든 목록)에 같은 이름의 채널이 있으면 내장 라이브 주소가 먼저, M3U 주소는 예비가 됩니다 (채널 자리·즐겨찾기는 그대로). '
                + '티빙은 편성표만 보여 주고, 채널을 누르면 티빙 사이트의 그 채널을 새 탭으로 엽니다 (로그인·재생은 티빙에서, 이용권대로).' }),
            h('div', { class: 'row-gap live-providers' }, pick('kbs'), pick('mbc'), pick('sbs'), pick('wavve'), pick('tving'),
                h('label', { class: 'check' }, bindInput(src, 'live_radio', h('input', { type: 'checkbox', checked: !!src.live_radio }), 'checked'), ' 라디오 채널도')),
            wv);
    }

    function mcastFields(src) {
        const sel = (key, opts, def) => bindInput(src, key, h('select', { class: 'select' },
            opts.map(([v, label]) => h('option', { value: v, text: label, selected: String(src[key] ?? def) === v }))));
        const hw = h('div', { class: 'row-2' },
            field('영상 변환 가속', sel('hwaccel', [['none', 'CPU (libx264)'], ['vaapi', 'VA-API (Intel·AMD 그래픽)'], ['qsv', 'Intel Quick Sync (QSV)']], 'none')),
            field('영상 크기', sel('height', [['720', '720p'], ['1080', '1080p'], ['480', '480p'], ['0', '원본 크기']], '720')));
        const dev = field('그래픽 장치', bindInput(src, 'device', h('input', { class: 'input', value: src.device || '/dev/dri/renderD128', spellcheck: false })),
            'VA-API·QSV를 쓸 때만. 도커는 이 장치를 컨테이너에 넘겨야 합니다 (devices: /dev/dri).');
        const mode = sel('transcode', [['off', '그대로 보내기 (변환 안 함)'], ['audio', '소리만 AAC로 (AC-3·MPEG 오디오가 안 들릴 때)'],
            ['video', '영상까지 H.264로 (MPEG-2·HEVC 채널, CPU/GPU 많이 씀)']], 'off');
        const sync = () => { hw.classList.toggle('hidden', mode.value !== 'video'); dev.classList.toggle('hidden', mode.value !== 'video'); };
        mode.addEventListener('change', sync);
        sync();
        const used = /^\s*(udp|rtp):\/\//im.test(`${src.m3u_text || ''}`) || !!src.iface || (src.transcode && src.transcode !== 'off');
        return h('details', { class: 'chat-find', open: used },
            h('summary', { text: '멀티캐스트 채널 (udp:// · rtp://)' }),
            h('p', { class: 'field-hint', text: 'M3U에 집 안 IPTV(셋톱박스) 망의 멀티캐스트 주소가 있으면 이 서버가 그 그룹에 들어가 받아 재생기로 보냅니다 (예전 uproxy). '
                + '이 서버가 IPTV 망에 연결되어 있어야 합니다. 멀티캐스트 주소는 보는 사람의 브라우저로 보내지 않습니다.' }),
            field('받을 네트워크 카드 IP (선택)', bindInput(src, 'iface', h('input', { class: 'input', value: src.iface || '', placeholder: '예: 192.168.0.20 (비우면 기본 경로)', spellcheck: false })),
                'IPTV 셋톱박스 쪽 망에 붙은 이 서버의 IP. 랜카드가 여러 개면 넣으세요. 도커는 network_mode: host여야 멀티캐스트를 받습니다.'),
            field('변환', mode, '브라우저(mpegts.js)는 H.264 영상 + AAC·MP3 소리만 엽니다. 변환은 서버에 ffmpeg가 있어야 합니다.'),
            hw, dev);
    }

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
            h('label', { class: 'check' }, bindInput(src, 'hero', h('input', { type: 'checkbox', checked: src.hero !== false }), 'checked'),
                ' 영화·TV 라이브러리 위쪽에 배경 그림 배너 (최근 추가된 작품을 넘겨 보기)'),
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
            const libs = all0;     // 홈 섹션이 쓰는 보기(home_feed)도 라이브러리로 - 끄고 켤 수 있게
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
                box.appendChild(h('label', { class: 'check lib-check', title: lib.home_feed ? 'Shyni 홈 섹션에도 쓰이는 보기' : '' }, chk,
                    icon(ICON[String(lib.type).toLowerCase()]), ` ${lib.name}`, lib.home_feed ? h('span', { class: 'muted lib-feed-tag' }, ' ', icon('house')) : null));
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

const TYPE_ICON = { plex: 'server', iptv: 'tower-broadcast', telegram: 'paper-plane', radio: 'radio', podcast: 'podcast', cctv: 'video', brunch: 'mug-hot', recipe: 'utensils', bookoasis: 'book', kradio: 'tower-cell', shyni: 'star', news: 'newspaper', rss: 'rss' };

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
    renderCast(pane);
}

/** 설정 > 공통 아래: 네트워크 리시버 (DLNA) - dlna.py */
async function renderCast(pane) {
    const card = h('div', { class: 'src-card cast-card' }, h('p', { class: 'muted', text: '불러오는 중...' }));
    pane.appendChild(card);
    let d;
    try { d = await api('/api/admin/cast'); } catch (e) { clear(card).appendChild(h('p', { class: 'muted error', text: e.message })); return; }
    const st = d.settings;
    const recvIn = h('textarea', { class: 'input mono cast-receivers', rows: 3, spellcheck: false,
        placeholder: '선택 - 한 줄에 하나: 192.168.0.50 또는 http://192.168.0.50:49152/description.xml' });
    recvIn.value = (st.receivers || []).join('\n');
    const baseIn = h('input', { class: 'input mono cast-base', value: st.base_url || '', placeholder: '선택 - 예: http://192.168.0.31:8899', spellcheck: false });
    const brIn = h('select', { class: 'select cast-bitrate' }, d.bitrates.map((b) => h('option', { value: String(b), text: `MP3 ${b}kbps`, selected: st.bitrate === b })));
    const out = h('div', { class: 'cloud-test cast-found' });
    const body = () => ({ receivers: recvIn.value, base_url: baseIn.value.trim(), bitrate: Number(brIn.value) });
    const save = h('button', { class: 'btn btn-accent' }, icon('check'), ' 저장');
    const find = h('button', { class: 'btn cast-find' }, icon('magnifying-glass'), ' 찾아보기');
    save.addEventListener('click', async () => {
        save.disabled = true;
        try { d = await api('/api/admin/cast', { method: 'PUT', json: body() }); toast('네트워크 리시버 설정을 저장했습니다.', 'success'); } catch (e) { toast(e.message, 'error', 6000); } finally { save.disabled = false; }
    });
    find.addEventListener('click', async () => {
        find.disabled = true;
        clear(out).append(h('p', { class: 'muted' }, icon('circle-notch', 'fa-spin'), ' 찾는 중...'));
        try {
            await api('/api/admin/cast', { method: 'PUT', json: body() });
            const r = await api('/api/cast/receivers?refresh=1');
            clear(out).append(...(r.receivers.length
                ? r.receivers.map((x) => h('p', { class: 'cloud-ok' }, icon('circle-check'), ` ${x.name}${x.model ? ` (${x.model})` : ''}`))
                : [h('p', { class: 'error' }, icon('circle-xmark'), ' 찾은 리시버가 없습니다. 리시버의 DLNA(네트워크 재생) 기능이 켜져 있는지, 도커라면 host 네트워크인지 보세요. 안 되면 위에 리시버 IP를 적어 보세요.')]));
        } catch (e) { clear(out).append(h('p', { class: 'error', text: e.message })); } finally { find.disabled = false; }
    });
    clear(card).append(
        h('h3', { class: 'pane-title' }, icon('tower-broadcast'), ' 네트워크 리시버 (DLNA)'),
        h('p', { class: 'field-hint', text: '재생기의 [소리 출력 장치]에서 집 안의 DLNA/UPnP 리시버(AV 리시버, 네트워크 스피커, 스마트 TV)를 고르면, 이 서버가 재생 중인 소리를 MP3로 바꿔 '
            + '리시버로 보냅니다. 리시버가 이 서버에서 직접 받아 재생하므로 같은 집 네트워크에 있어야 하고, 서버에 ffmpeg가 있어야 합니다'
            + (d.ffmpeg ? '.' : ' (지금 서버에 ffmpeg가 없습니다).') + ' 리시버 소리는 화면보다 몇 초 늦게 나옵니다.' }),
        field('리시버 주소 (직접)', recvIn, '리시버는 보통 저절로 찾습니다 (SSDP). 도커를 bridge 네트워크로 띄웠으면 찾기 신호가 밖으로 나가지 않으니 network_mode: host로 띄우거나 '
            + '여기에 리시버 IP를 적으세요. 그래도 안 되면 리시버의 설명서 주소(http://…/description.xml)를 적습니다.'),
        field('리시버가 부를 YMP 주소', baseIn, '비워 두면 리시버 쪽으로 나가는 이 서버의 IP와 포트를 씁니다. 도커 bridge·리버스 프록시 뒤라 리시버가 그 주소로 못 오면 '
            + '집 네트워크에서 YMP를 여는 주소를 적으세요 (https가 아닌 http 권장 - 리시버는 인증서를 잘 못 다룹니다).'),
        field('음질', brIn),
        h('div', { class: 'row-gap' }, save, find), out);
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

/** 설정 > 소스 > IPTV 위: 내장 EPG - epg2xml로 IPTV 채널의 편성표를 이 서버가 만든다 (epgmaker.py, 예전 myepg 플러그인) */
/** IPTV [공통] 탭: 출처 순서 + 내장 EPG */
function renderIptvCommon(box) {
    const prio = h('div');
    const epg = h('div');
    clear(box).append(prio, epg);
    renderIptvPriority(prio);
    renderEpgMaker(epg);
}

/** 같은 채널에 주소가 여럿일 때(여러 M3U·내장 라이브) 먼저 쓸 출처 순서 - 모든 IPTV 소스에 */
async function renderIptvPriority(box) {
    const card = h('div', { class: 'src-card cache-card iptv-priority' }, h('p', { class: 'muted', text: '불러오는 중...' }));
    clear(box).appendChild(card);
    let d;
    try { d = await api('/api/admin/iptv-priority'); } catch (e) { clear(card).appendChild(h('p', { class: 'muted error', text: e.message })); return; }
    let order = [...d.priority];
    const saved = () => order.join() === d.priority.join();
    const list = h('ol', { class: 'prio-list' });
    const saveBtn = h('button', { class: 'btn btn-accent', on: { click: async () => {
        try {
            d = await api('/api/admin/iptv-priority', { method: 'PUT', json: { priority: order } });
            order = [...d.priority];
            toast('출처 순서를 저장했습니다. 채널 목록을 다시 열면 바뀐 순서로 재생합니다.', 'success');
            draw();
        } catch (e) { toast(e.message, 'error'); }
    } } }, icon('check'), ' 저장');
    const move = (i, dir) => { const j = i + dir; if (j < 0 || j >= order.length) return; [order[i], order[j]] = [order[j], order[i]]; draw(); };
    function draw() {
        clear(list).append(...order.map((k, i) => h('li', { class: 'prio-item' },
            h('span', { class: 'prio-no', text: String(i + 1) }),
            h('span', { class: 'prio-name', text: d.origins[k] || k }),
            h('button', { class: 'icon-btn', title: '위로', disabled: i === 0, on: { click: () => move(i, -1) } }, icon('arrow-up')),
            h('button', { class: 'icon-btn', title: '아래로', disabled: i === order.length - 1, on: { click: () => move(i, 1) } }, icon('arrow-down')))));
        saveBtn.classList.toggle('pulse', !saved());
    }
    draw();
    clear(card).append(
        h('h3', {}, icon('arrow-down-short-wide'), ' 출처 우선순위'),
        h('p', { class: 'muted', text: '같은 이름의 채널이 여러 곳(M3U 여러 개, 내장 라이브)에 있으면 한 채널로 합치고, 위에 있는 출처의 주소를 먼저 재생합니다. '
            + '안 나오면 다음 출처로 넘어갑니다. 같은 출처끼리는 소스 설정에 넣은 순서대로입니다. 모든 IPTV 소스에 적용되고, 채널 자리·즐겨찾기는 바뀌지 않습니다. '
            + '편성표 채널 칸에 지금 쓰는 출처가 보입니다.' }),
        list,
        h('div', { class: 'row-gap' }, saveBtn));
}

async function renderEpgMaker(box) {
    const card = h('div', { class: 'src-card cache-card epg-maker' }, h('p', { class: 'muted', text: '불러오는 중...' }));
    clear(box).appendChild(card);
    let d;
    try { d = await api('/api/admin/epg-maker'); } catch (e) { clear(card).appendChild(h('p', { class: 'muted error', text: e.message })); return; }
    const st = d.settings;
    const NAMES = { WAVVE: '웨이브', TVING: '티빙', SPOTV: 'SPOTV', KT: 'KT', LG: 'LG U+', SK: 'SK Btv', DAUM: '다음', NAVER: '네이버' };
    const onIn = h('input', { type: 'checkbox', checked: st.enabled });
    const modeIn = h('select', { class: 'select' }, [['match', 'IPTV 채널 이름에 맞는 채널만 (권장)'], ['all', '고른 제공자의 모든 채널 (오래 걸림)']]
        .map(([v, label]) => h('option', { value: v, text: label, selected: st.mode === v })));
    const provIns = d.providers.map((p) => [p, h('input', { type: 'checkbox', checked: st.providers.includes(p) })]);
    const cronIn = h('input', { class: 'input mono', value: st.cron || '0 4 * * *', placeholder: '0 4 * * *', spellcheck: false, list: 'epg-cron-presets' });
    const cronPresets = h('datalist', { id: 'epg-cron-presets' }, [['0 4 * * *', '매일 4시'], ['0 4,16 * * *', '매일 4시·16시'],
        ['0 */6 * * *', '6시간마다'], ['30 3 * * 1-5', '평일 3시 30분']].map(([v, label]) => h('option', { value: v, label })));
    const nextOut = h('div', { class: 'muted small epg-next' });
    const proxyIn = h('input', { class: 'input', value: st.proxy || '', placeholder: '선택 - http://… 또는 socks5://… (해외 서버에서 웨이브가 막힐 때)', spellcheck: false });
    const timeoutIn = h('input', { class: 'input', type: 'number', min: '10', max: '360', step: '5', value: String(st.timeout ?? 60) });
    const body = () => ({ enabled: onIn.checked, mode: modeIn.value, providers: provIns.filter(([, c]) => c.checked).map(([p]) => p),
        cron: cronIn.value.trim(), timeout: Number(timeoutIn.value), proxy: proxyIn.value.trim() });
    const out = h('div', { class: 'cloud-test' });
    const when = (t) => (t ? new Date(t * 1000).toLocaleString() : '');
    const showStatus = (x) => {
        const s = x.status || {};
        clear(nextOut).append((x.next_runs || []).length ? `다음: ${x.next_runs.map(when).join(' · ')}` : '');
        const rows = [];
        if (x.running) rows.push(h('p', { class: 'muted' }, icon('circle-notch', 'fa-spin'), ' 만드는 중...', ...(x.log || []).slice(-3).map((l) => h('div', { class: 'muted small', text: l }))));
        if (s.at) rows.push(h('p', { class: 'cloud-ok' }, icon('circle-check'), ` 마지막으로 만든 편성표: ${when(s.at)} · 채널 ${s.matched ?? '?'}개 · 프로그램 ${s.programmes ?? 0}개`));
        if (s.error) rows.push(h('p', { class: 'error' }, icon('circle-xmark'), ` ${when(s.finished)} 실패: ${s.error}`, ...(s.log || []).slice(-3).map((l) => h('div', { class: 'muted small', text: l }))));
        if (s.unmatched && s.unmatched.length) rows.push(h('details', {}, h('summary', { text: `편성표를 못 찾은 채널 ${s.unmatched.length}개` }), h('p', { class: 'muted small', text: s.unmatched.join(', ') })));
        if (!rows.length) rows.push(h('p', { class: 'muted', text: '아직 만든 편성표가 없습니다.' }));
        clear(out).append(...rows);
    };
    let poll = 0;
    const refresh = async () => {
        clearTimeout(poll);
        if (!card.isConnected) return;
        try { d = await api('/api/admin/epg-maker'); } catch (e) { return; }
        showStatus(d);
        if (d.running) poll = setTimeout(refresh, 3000);
    };
    const save = h('button', { class: 'btn btn-accent' }, icon('check'), ' 저장');
    const run = h('button', { class: 'btn' }, icon('rotate'), ' 지금 만들기');
    save.addEventListener('click', async () => {
        save.disabled = true;
        try { d = await api('/api/admin/epg-maker', { method: 'PUT', json: body() }); toast('내장 EPG 설정을 저장했습니다.', 'success'); showStatus(d); } catch (e) { toast(e.message, 'error', 6000); } finally { save.disabled = false; }
    });
    run.addEventListener('click', async () => {
        run.disabled = true;
        try {
            await api('/api/admin/epg-maker', { method: 'PUT', json: body() });
            d = await api('/api/admin/epg-maker/run', { method: 'POST' });
            showStatus(d);
            if (d.running) poll = setTimeout(refresh, 3000);
        } catch (e) { toast(e.message, 'error', 6000); } finally { run.disabled = false; }
    });
    clear(card).append(
        h('h3', { class: 'pane-title' }, icon('calendar-days'), ' 내장 EPG (epg2xml)'),
        h('p', { class: 'field-hint', text: 'KT·LG U+·SK Btv·다음·네이버·티빙·웨이브·SPOTV의 편성표를 이 서버가 받아 XMLTV로 만듭니다 (epg2xml, 예전 myepg 플러그인). '
            + '아래 IPTV 소스에서 "내장 EPG 사용"을 켜면 그 소스의 채널 이름에 맞는 채널을 위 순서(웨이브 → … → 네이버)로 찾아 편성표에 합칩니다. '
            + '정한 때(crontab)마다 새로 만들고, 다른 프로그램에서는 /api/epg/xmltv.xml (로그인 필요)로 받을 수 있습니다.' }),
        h('label', { class: 'check' }, onIn, ' 켜기 (정한 때마다 자동으로 만들기)'),
        field('만들 채널', modeIn),
        field('만들 때 (crontab: 분 시 일 월 요일)', h('div', {}, cronIn, cronPresets, nextOut),
            '예: 0 4 * * * = 매일 4시 · 0 4,16 * * * = 매일 4시와 16시 · 0 */6 * * * = 6시간마다 · 30 3 * * 1-5 = 평일 3시 30분. 시각은 서버 TZ (없으면 한국 시간).'),
        field('시간 제한 (분)', timeoutIn, '편성표를 받는 데 이보다 오래 걸리면 멈추고 실패로 칩니다 (10~360분). 채널이 많거나 "모든 채널"이면 넉넉하게.'),
        field('편성표를 받을 곳 (위가 먼저)', h('div', { class: 'row-gap epg-providers' },
            ...provIns.map(([p, c]) => h('label', { class: 'check' }, c, ` ${NAMES[p] || p}`)))),
        field('웨이브 프록시', proxyIn, '웨이브는 해외(오라클 등) 서버에서 막힙니다. 프록시가 없으면 웨이브를 끄세요.'),
        h('div', { class: 'row-gap' }, save, run), out);
    showStatus(d);
    if (d.running) poll = setTimeout(refresh, 3000);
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
    // 아이패드·아이폰: 서비스 워커로 받으면 Safari가 화면 속 화면을 거절해서 - 서버가 구글 주소로 넘기는 방식 (cloudplay.py ios_mode)
    const iosIn = h('select', { class: 'select' }, [['off', '쓰지 않음 - Plex로 재생 (기본)'], ['token', '① 토큰을 주소에 붙여서'],
        ['public', '② 복사본을 공개 링크로']].map(([v, label]) => h('option', { value: v, text: label, selected: (st.ios_mode || 'off') === v })));
    const keyIn = h('input', { class: 'input', type: 'password', autocomplete: 'off', spellcheck: false,
        placeholder: st.has_api_key ? '저장된 키 사용 중 (바꿀 때만 입력)' : '선택 - AIza… (비우면 drive.usercontent.google.com)' });
    const keyRow = field('구글 API 키 (② 공개 링크일 때, 선택)', keyIn, 'Google Cloud 콘솔에서 Drive API를 켜고 만든 API 키. 넣으면 공개 링크를 Drive API로 받고(범위 요청이 확실함), 비우면 drive.usercontent.google.com 다운로드 주소로.');
    const syncIos = () => keyRow.classList.toggle('hidden', iosIn.value !== 'public');
    iosIn.addEventListener('change', syncIos);
    syncIos();
    const upRows = (d.uploads || []).slice(0, 5).map((u) => h('li', { text: `${u.state === '만드는 중' ? 'MP4 만드는 중 (다 되면 내 드라이브로)' : `내 드라이브로 ${u.state}`} · ${u.name}${u.note ? ` - ${u.note}` : ''}` }));
    const warmRows = (d.warm || []).slice(0, 5).map((w) => h('li', { text: `${w.state} · ${w.name}${w.state === '받는 중' && w.size ? ` (${Math.round(w.done * 100 / w.size)}%)` : ''}${w.note ? ` - ${w.note}` : ''}` }));
    const auto = (d.mounts || []).map((m) => `${m.path} = ${m.remote}`).join('\n');
    const mapIn = h('textarea', { class: 'input', rows: 3, spellcheck: false, placeholder: auto ? `비우면 이 서버의 rclone mount를 씀:\n${auto}` : '/mnt/gds2 = gds2:' });
    mapIn.value = st.path_map || '';
    const out = h('div', { class: 'cloud-test' });
    const body = () => ({ enabled: onIn.checked, rclone_config: confIn.value.trim(), temp_dir: tempIn.value.trim(), viewer_remote: viewerIn.value.trim(), path_map: mapIn.value, keep_hours: Number(keepIn.value),
        warm_cache: warmIn.checked, warm_max_gb: Number(warmMaxIn.value), ios_mode: iosIn.value, api_key: keyIn.value.trim() });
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
        field('아이패드·아이폰 재생 방식', iosIn, '아이패드·아이폰 Safari는 위 방식(서비스 워커)으로 받은 영상에서 화면 속 화면이 안 돼서, 이 기기들은 따로 정합니다. '
            + '①·②는 이 서버가 범위 요청마다 구글 주소로 넘겨 주고 영상은 구글에서 바로 받습니다 (화면 속 화면 됨). '
            + '① 토큰을 주소에: 재생용 계정의 1시간 토큰이 주소에 들어감 - 구글이 "automated queries"로 막을 수 있음. '
            + '② 공개 링크: 복사본만 "링크가 있는 모든 사용자"로 공유 - 보관 시간 동안 그 링크(무작위 이름)를 아는 사람은 누구나 받을 수 있음. '
            + '[연결 시험]이 마지막 복사본으로 고른 방식을 시험합니다 (이 서버에서 받아 보는 것이라 아이패드와 다를 수 있음).'),
        keyRow,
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
    ['headphones', '헤드폰'], ['microphone', '마이크'], ['book', '책'], ['book-open', '펼친 책'], ['newspaper', '신문'], ['rss', 'RSS'],
    ['face-laugh', '예능'], ['masks-theater', '드라마'], ['dragon', '애니'], ['child', '어린이'], ['futbol', '축구'],
    ['baseball', '야구'], ['basketball', '농구'], ['gamepad', '게임'], ['earth-asia', '해외'], ['star', '별'], ['heart', '하트'],
    ['fire', '인기'], ['bolt', '번개'], ['crown', '왕관'], ['folder', '폴더'], ['box-archive', '보관함'], ['house', '집'],
    ['mug-hot', '커피'], ['utensils', '요리'], ['camera', '카메라'], ['image', '사진'], ['circle-play', '재생'],
];
