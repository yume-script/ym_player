// 화면 테마와 강조색. <html data-theme data-accent>만 바꾸면 app.css의 변수가 따라 바뀐다.
// 관리자 기본값은 서버가 HTML에 넣어 주고(data-default-*), 사용자가 고른 값은 서버(/api/me/prefs)에 두고
// 다음에 열 때 깜빡이지 않게 브라우저(yp_theme)에도 적어 둔다 - index.html/login.html 머리의 짧은 스크립트가 먼저 읽는다.
import { api, h, icon, modal, storeGet, storeSet, toast, DATA_SAVER_KEY, PREFER_MP4_KEY, preferMp4 } from './util.js';
import { TICKER_OFF_KEY, refreshTicker } from './ticker.js';

export const THEMES = [
    { id: 'cinema', label: '시네마 (넷플릭스풍)', colors: ['#0b0b0d', '#18181b', '#f2f2f2'] },
    { id: 'dark', label: '다크 (예전 기본)', colors: ['#141517', '#1d1f22', '#ececec'] },
    { id: 'light', label: '라이트', colors: ['#f3f4f6', '#ffffff', '#1c1e22'] },
    { id: 'black', label: '블랙 (OLED)', colors: ['#000000', '#0d0e10', '#ececec'] },
    { id: 'navy', label: '네이비', colors: ['#0f1623', '#172030', '#e6ebf3'] },
    { id: 'auto', label: '시스템 따라', colors: ['#141517', '#f3f4f6', '#888888'] },
];
export const ACCENTS = [
    { id: 'amber', label: '주황 (기본)', color: '#e5a00d' },
    { id: 'blue', label: '파랑', color: '#3b82f6' },
    { id: 'green', label: '초록', color: '#22c55e' },
    { id: 'purple', label: '보라', color: '#a855f7' },
    { id: 'red', label: '빨강', color: '#ef4444' },
    { id: 'pink', label: '분홍', color: '#ec4899' },
    { id: 'teal', label: '청록', color: '#14b8a6' },
];
const KEY = 'yp_theme';
const root = document.documentElement;
// 관리자 기본값 (처음 HTML에 들어온 값)
const defaults = { theme: root.dataset.defaultTheme || 'dark', accent: root.dataset.defaultAccent || 'amber' };
let mine = { theme: '', accent: '' };

/** 지금 보이는 값으로 <html>을 고친다. 빈 값은 관리자 기본값 */
export function applyTheme() {
    root.dataset.theme = mine.theme || defaults.theme;
    root.dataset.accent = mine.accent || defaults.accent;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = getComputedStyle(root).getPropertyValue('--bg').trim() || '#141517';
}

export function setDefaults(d) {
    if (d.theme) defaults.theme = d.theme;
    if (d.accent) defaults.accent = d.accent;
    applyTheme();
}

/** 로그인 뒤 서버에 저장된 내 선택을 불러온다 (다른 기기에서 고른 것도 따라오게) */
export function loadMyTheme(prefs) {
    mine = { theme: (prefs && prefs.theme) || '', accent: (prefs && prefs.accent) || '' };
    storeSet(KEY, mine.theme || mine.accent ? mine : null);
    applyTheme();
}

async function saveMine() {
    storeSet(KEY, mine.theme || mine.accent ? mine : null);
    applyTheme();
    try {
        await api('/api/me/prefs', { method: 'PUT', json: mine });
    } catch (e) {
        toast(`테마 저장 실패: ${e.message}`, 'error');
    }
}

function swatch(t) {
    return h('div', { class: 'sw' }, t.colors.map((c) => h('i', { style: { background: c } })));
}

/**
 * 테마 고르기. 고르는 즉시 화면에 반영한다.
 * opts.admin 이면 관리자 기본값을 고르고 onPick({theme, accent})으로 넘긴다 (저장은 부른 쪽에서).
 */
export function themePicker({ admin = false, value = null, onPick = null } = {}) {
    const cur = admin ? { ...value } : { ...mine };
    const box = h('div', { class: 'theme-pick' });
    const draw = () => {
        const shownTheme = cur.theme || defaults.theme;
        const shownAccent = cur.accent || defaults.accent;
        const pick = async (key, id) => {
            cur[key] = id;
            if (admin) { onPick && onPick({ ...cur }); } else { mine = { ...cur }; await saveMine(); }
            draw();
        };
        box.replaceChildren(...[
            h('div', {},
                h('h4', { text: '테마' }),
                h('div', { class: 'theme-grid' }, THEMES.map((t) => h('button', {
                    type: 'button', class: `theme-opt${shownTheme === t.id ? ' on' : ''}`, dataset: { theme: t.id },
                    on: { click: () => pick('theme', t.id) },
                }, swatch(t), h('span', { text: t.label }))))),
            h('div', {},
                h('h4', { text: '강조색' }),
                h('div', { class: 'accent-row' }, ACCENTS.map((a) => h('button', {
                    type: 'button', class: `accent-opt${shownAccent === a.id ? ' on' : ''}`, title: a.label, dataset: { accent: a.id },
                    style: { background: a.color }, on: { click: () => pick('accent', a.id) },
                }, shownAccent === a.id ? icon('check') : null)))),
            admin ? null : h('label', { class: 'theme-default' },
                h('input', {
                    type: 'checkbox', checked: !cur.theme && !cur.accent,
                    on: { change: async (e) => { if (e.target.checked) { cur.theme = ''; cur.accent = ''; mine = { ...cur }; await saveMine(); draw(); } } },
                }),
                '관리자가 정한 기본 테마 쓰기'),
        ].filter(Boolean));
    };
    draw();
    return box;
}

/** 내가 따로 고른 테마가 있으면 그 이름 (관리자 기본값을 따르면 null) */
export function ownThemeLabel() {
    if (!mine.theme && !mine.accent) return null;
    const t = THEMES.find((x) => x.id === mine.theme), a = ACCENTS.find((x) => x.id === mine.accent);
    return [t && t.label, a && a.label.replace(/\s*\(.*\)/, '')].filter(Boolean).join(' · ') || '직접 고른 테마';
}

/** 내 테마를 지우고 관리자 기본값을 따른다 */
export async function useDefaultTheme() {
    mine = { theme: '', accent: '' };
    await saveMine();
}

export function openThemeDialog() {
    // 아래쪽 흐르는 글(디스코드)은 이 브라우저에서만 끌 수 있다
    const tickerChk = h('input', { type: 'checkbox', checked: !storeGet(TICKER_OFF_KEY, false),
        on: { change: () => { storeSet(TICKER_OFF_KEY, !tickerChk.checked); refreshTicker(); } } });
    // Plex 영상에 텔레그램 사본이 있을 때 어디서 틀지 (providers/plex.js PLEX_TG_CHOICE_KEY, 이 브라우저)
    const choiceSel = h('select', { class: 'select', on: { change: () => storeSet('yp_plex_tg_choice', choiceSel.value) } },
        [['ask', '매번 묻기'], ['telegram', '텔레그램으로 재생'], ['shyni', 'Shyni로 재생'], ['cloud', '구글 드라이브에서 바로 (MP4)'], ['plex', 'Plex로 재생']].map(([v, label]) =>
            h('option', { value: v, text: label, selected: storeGet('yp_plex_tg_choice', 'ask') === v })));
    const saverSel = h('select', { class: 'select', on: { change: () => storeSet(DATA_SAVER_KEY, saverSel.value) } },
        [['auto', '자동 (휴대폰 회선·데이터 절약 모드일 때)'], ['on', '항상 켜기'], ['off', '끄기']].map(([v, label]) =>
            h('option', { value: v, text: label, selected: storeGet(DATA_SAVER_KEY, 'auto') === v })));
    // MKV 등은 HLS 서버 변환 대신 MP4로 바꿔 두고 원본처럼 (util.js preferMp4)
    const mp4Chk = h('input', { type: 'checkbox', checked: preferMp4(), on: { change: () => storeSet(PREFER_MP4_KEY, mp4Chk.checked) } });
    const body = h('div', {}, themePicker(),
        h('label', { class: 'check ticker-pref' }, tickerChk, ' 아래쪽에 흐르는 글(디스코드 새 글) 보기 (이 브라우저)'),
        h('label', { class: 'field ticker-pref' }, h('span', { class: 'field-label', text: 'Plex 영상이 텔레그램에도 있을 때 (이 브라우저)' }), choiceSel),
        h('label', { class: 'check ticker-pref' }, mp4Chk, ' MKV 등은 HLS 대신 MP4로 바꿔서 재생 (이 브라우저, Plex는 관리자 설정 > 공통에서 켜 있을 때)'),
        h('span', { class: 'field-hint', text: '그릇만 다른 영상(MKV 안의 H.264, 아이폰·아이패드는 HEVC도)을 서버가 다시 압축하지 않고 MP4 파일로 바꿔 둔 뒤 원본처럼 틉니다. 처음 한 번은 바꾸는 동안 기다리지만(진행률 표시) HLS보다 끊김이 적고 탐색이 빠릅니다. Plex는 모든 브라우저, 텔레그램은 Safari에서.' }),
        h('label', { class: 'field ticker-pref' }, h('span', { class: 'field-label', text: '데이터 절약 (이 브라우저)' }), saverSel,
            h('span', { class: 'field-hint', text: '켜면 Plex는 720p 2Mbps(화질을 직접 고르지 않았을 때), 텔레그램 서버 변환은 720p, 다음 회차 미리 받기는 안 합니다. 자동은 브라우저가 휴대폰 회선이라고 알려 줄 때만(아이폰 Safari는 알려 주지 않아 직접 켜야 함).' })));
    const m = modal('테마', body, [h('button', { class: 'btn btn-accent', on: { click: () => m.close() } }, '닫기')]);
}

// 시스템 테마가 바뀌면 (auto일 때) 주소창 색도 따라가게
try {
    window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', applyTheme);
} catch (e) { /* 오래된 브라우저 */ }
mine = storeGet(KEY, null) || mine;
