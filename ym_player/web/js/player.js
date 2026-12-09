// 전체화면 재생기 + 작은 미니 플레이어 (Plex처럼 뒤로 가면 오른쪽 아래로 접힌다).
//
// 재생 엔진은 북오아시스 M3U 플러그인의 하이브리드 방식을 그대로 옮겼다:
//   kind 'ts'     -> mpegts.js (라이브 MPEG-TS)
//   kind 'hls'    -> hls.js (Safari는 네이티브)
//   kind 'direct' -> <video src>
// 원본 주소가 막히면(CORS/혼합콘텐츠) playback.proxyUrl(서버 중계)로 한 번 더 시도한다.
// 시도마다 token을 올려서, 늦게 도착한 이전 채널의 콜백이 새 채널을 건드리지 못하게 한다.
import { isBackKey } from './tvnav.js';
import { h, icon, clear, fmtClock, fmtHM, storeGet, storeSet, toast, IS_IOS, dataSaver } from './util.js';
import * as audioOut from './audioout.js';
import * as dlna from './dlnacast.js';
import { openInVlc, playableUrl } from './extapp.js';
import { channelHealth, isFavorite, toggleFavorite } from './providers/iptv.js';
import { registry } from './providers/index.js';
import { canRecord, loadDvr, programDialog, recordingOf } from './dvr.js';
import { MODES, Visualizer } from './visualizer.js';
import { PipArt, requestPip, watchWebkitPip } from './pipart.js';

const START_TIMEOUT_MS = 35000;   // 원격(rclone) 파일을 처음 열거나 서버가 바쁠 때 Plex·중계가 20초를 넘기는 일이 있어서
const SLOW_START_MS = 12000;      // 이만큼 지나도 안 열리면 '원본 준비 중' 안내로 바꾼다
const START_RETRY_MS = 2500;      // 처음 시작이 실패하면 이만큼 기다렸다가 한 번 더 (에러는 두 번째도 실패했을 때만)
const PROGRESS_EVERY_SEC = 10;
const PREPARE_NEXT_SEC = 90;   // 끝나기 이만큼 전에 다음 회차/조각을 미리 준비
const UI_HIDE_MS = 3000;
// 재생 속도 (영상만. 라이브·라디오는 늘 1배)
const RATES = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2, 2.5, 3];
const fmtRate = (r) => `${r}×`;
const OSD_MS = 4000;
// 재생 중 끊겼을 때 자동으로 다시 붙는 횟수 (중계로 바꾸는 것은 따로 1번). 이만큼 잘 돌면 횟수를 되돌린다
const AUTO_RECOVER_MAX = 3;
const AUTO_RECOVER_RESET_SEC = 30;
// 직접 연결로는 끊기고 중계로는 되는 채널 - 다음부터 처음부터 중계로 연다 (이번 탭 동안)
const PROXY_FIRST_KEY = 'yp_proxy_first';
// 화면 속 화면으로 보다가 새로고침하면 같은 것을 같은 자리부터 이어서 (이 탭의 sessionStorage, 10분 안)
const RESUME_KEY = 'yp_resume_after_reload';
const MUSIC_SHUFFLE_KEY = 'yp_music_shuffle';   // 음악 섞어 듣기 (이 브라우저에 기억)
const MUSIC_REPEAT_KEY = 'yp_music_repeat';     // 음악 반복: off / all / one
const RESUME_MAX_MS = 10 * 60 * 1000;
// 화면 속 화면 창 오른쪽 위에 보일 소스 이름 (Document PiP 창에서만 - 기본 PiP 창에는 영상 말고는 못 넣는다)
const SOURCE_LABEL = { plex: 'PLEX', telegram: 'TELEGRAM', iptv: 'IPTV', radio: 'RADIO', podcast: 'PODCAST', cctv: 'CCTV' };
// 버벅임 알리기 (/api/activity/report -> 부하 조절 봇이 /api/activity에서 본다). 소스 종류 -> 알릴 종류
const ACTIVITY_KIND = { plex: 'plex', telegram: 'telegram', iptv: 'live', radio: 'live', podcast: 'podcast', cctv: 'live' };

// DASH(.mpd) 엔진은 크고(약 800KB) 쓰는 채널이 드물어서, 처음 필요할 때만 불러온다
const DASHJS_URL = 'https://cdn.jsdelivr.net/npm/dashjs@4.7.4/dist/dash.all.min.js';
let dashjsLoading = null;
function loadDashjs() {
    if (window.dashjs) return Promise.resolve(window.dashjs);
    if (!dashjsLoading) {
        dashjsLoading = new Promise((resolve, reject) => {
            const el = document.createElement('script');
            el.src = DASHJS_URL;
            el.onload = () => (window.dashjs ? resolve(window.dashjs) : reject(new Error('dash.js를 불러오지 못했습니다')));
            el.onerror = () => { dashjsLoading = null; el.remove(); reject(new Error('dash.js를 불러오지 못했습니다 (인터넷 연결 확인)')); };
            document.head.appendChild(el);
        });
    }
    return dashjsLoading;
}

/** 다시 시도해도 소용없는 실패 (DRM 등) - 서버 중계로 다시 열지 않는다 */
function finalError(message) {
    const e = new Error(message);
    e.final = true;
    return e;
}

function proxyFirst() {
    try { return new Set(JSON.parse(sessionStorage.getItem(PROXY_FIRST_KEY) || '[]')); } catch (e) { return new Set(); }
}
function rememberProxyFirst(id) {
    const set = proxyFirst();
    set.add(id);
    try { sessionStorage.setItem(PROXY_FIRST_KEY, JSON.stringify([...set])); } catch (e) { /* 저장 못 해도 이번 재생엔 영향 없음 */ }
}

/** WebVTT 글 -> [{start, end, text}] (시:분:초.ms 또는 분:초.ms) */
function vttTime(t) {
    const p = t.trim().replace(',', '.').split(':').map(Number);
    return p.length === 3 ? p[0] * 3600 + p[1] * 60 + p[2] : p[0] * 60 + p[1];
}
export function parseVttCues(text) {
    const out = [];
    for (const block of String(text).replace(/\r/g, '').split(/\n{2,}/)) {
        const lines = block.split('\n');
        const i = lines.findIndex((l) => l.includes('-->'));
        if (i < 0) continue;
        const [a, b] = lines[i].split('-->');
        const start = vttTime(a), end = vttTime(b.trim().split(/\s+/)[0]);
        const body = lines.slice(i + 1).join('\n').trim();
        if (body && Number.isFinite(start) && Number.isFinite(end)) out.push({ start, end, text: body });
    }
    return out;
}

/** 홈 화면에 추가한 앱(standalone)으로 열었는지 */
function isStandaloneApp() {
    return !!(navigator.standalone || (window.matchMedia && (matchMedia('(display-mode: standalone)').matches
        || matchMedia('(display-mode: fullscreen)').matches)));
}

/**
 * 끊김이 잦을 때 낮출 화질. 원본·1080p에서는 1080p끼리(20Mbps -> 8Mbps) 옮겨 봐야 별 차이가 없어 바로 720p로,
 * 그 밖에는 한 단계 아래로. 없으면 null (이미 가장 낮음)
 */
export function nextLowerQuality(qualities, active) {
    const list = qualities || [];
    const i = Math.max(list.findIndex((q) => q.id === active), 0);
    const height = (q) => { const m = /x(\d+)$/.exec((q && q.res) || ''); return m ? Number(m[1]) : null; };
    const h0 = height(list[i]);
    if (h0 === null || h0 >= 1080) {
        const below = list.slice(i + 1).find((q) => height(q) !== null && height(q) < 1080);
        if (below) return below;
    }
    return list[i + 1] || null;
}

class Player {
    constructor() {
        this.pb = null;
        this.token = 0;
        this.attemptSeq = 0;
        this.prepSeq = 0;   // [재생]을 누른 뒤 준비(getPlayback)하는 동안 다른 걸 누르거나 닫으면 버리기 위함
        this.shuffle = null; // 랜덤 재생 중이면 {pick, label, played}
        // 음악(곡 목록이 있는 재생 - pb.queue): 섞어 듣기·반복 (이 브라우저에 기억). played: 이번 목록에서 섞어 듣기로 들은 곡
        this.music = { shuffle: !!storeGet(MUSIC_SHUFFLE_KEY, false), repeat: storeGet(MUSIC_REPEAT_KEY, 'off') || 'off', played: [], sig: '' };
        this.recoverCount = 0;
        this.viaProxy = false;
        this.playingSince = 0;
        this.hls = null;
        this.mpegts = null;
        this.needsRecreate = false;
        this.minimized = false;
        this.inPip = false; // 브라우저 "화면 속 화면" 창에서 재생 중
        this.lastReport = 0;
        this.uiTimer = null;
        this.osdTimer = null;
        this.dragging = false;
        this._build();
        this._bind();
    }

    // ------------------------------------------------------------------
    // DOM
    // ------------------------------------------------------------------
    _build() {
        const btn = (name, title, onClick, cls = '') =>
            h('button', { class: `pbtn ${cls}`.trim(), title, on: { click: (e) => { e.stopPropagation(); onClick(); } } }, icon(name));

        this.video = this._newVideo();
        this.posterEl = h('div', { class: 'player-poster hidden' });
        this.msgText = h('span');
        this.msgSpin = icon('circle-notch', 'fa-spin');
        this.retryBtn = h('button', { class: 'btn btn-accent hidden', text: '다시 시도', on: { click: () => this.retry() } });
        // 연결하는 동안 보여 줄 포스터 (크기는 위쪽 [포스터 크기] 막대를 따름)
        this.msgArt = h('img', { class: 'player-msg-art hidden', alt: '' });
        this.msgArt.addEventListener('error', () => this.msgArt.classList.add('hidden'));
        // (웨이브 등) 이 서버로는 못 트는 채널: 그 서비스의 사이트에서 보기
        this.webBtn = h('button', { class: 'btn hidden', on: { click: () => this._openWeb(this.pb && this.pb.channel) } }, icon('arrow-up-right-from-square'), ' 웨이브에서 보기');
        this.msgEl = h('div', { class: 'player-msg hidden' }, this.msgArt, this.msgSpin, this.msgText, this.retryBtn, this.webBtn);

        this.osd = {
            logo: h('img', { alt: '' }),
            name: h('span', { class: 'osd-name' }),
            group: h('span', { class: 'osd-group' }),
            prog: h('span', { class: 'osd-prog' }),
            time: h('span', { class: 'osd-time' }),
            fill: h('div', { class: 'osd-fill' }),
            next: h('span', { class: 'osd-next' }),
        };
        this.osd.logo.addEventListener('error', () => { this.osd.logo.style.visibility = 'hidden'; });
        this.osdEl = h('div', { class: 'osd hidden' },
            h('div', { class: 'osd-logo' }, this.osd.logo),
            h('div', { class: 'osd-body' },
                h('div', { class: 'osd-row' }, h('span', { class: 'live-badge', text: 'LIVE' }), this.osd.name, this.osd.group),
                h('div', { class: 'osd-row osd-row-prog' }, this.osd.prog, this.osd.time),
                h('div', { class: 'osd-track' }, this.osd.fill),
                this.osd.next));

        // 라디오 시각화 (visualizer.js). 누르면 다음 모양
        this.vizCanvas = h('canvas', { class: 'viz-canvas hidden', title: '눌러서 시각화 바꾸기',
            on: { click: (e) => { e.stopPropagation(); this.cycleViz(); } } });
        this.viz = new Visualizer(this.vizCanvas);
        this.stage = h('div', { class: 'player-stage', on: { click: () => { if (!this._closeMenus()) this.togglePlay(); }, dblclick: () => this.toggleFullscreen() } },
            this.video, this.posterEl, this.vizCanvas, this.msgEl, this.osdEl);

        this.titleEl = h('h2');
        this.subEl = h('p');
        this.liveBadge = h('span', { class: 'live-badge hidden', text: 'LIVE' });
        this.favBtn = btn('star', '즐겨찾기', () => this.toggleFav(), 'live-only');
        this.top = h('div', { class: 'player-top' },
            btn('chevron-down', '작게 보기 (Esc)', () => this.minimize()),
            h('div', { class: 'player-titles' }, h('div', { class: 'player-title-row' }, this.titleEl, this.liveBadge), this.subEl),
            this.favBtn,
            btn('list', '채널 목록', () => this.toggleDrawer(), 'live-only'),
            // (휴대폰처럼 좁은 화면: 아래 단추 줄 끝의 [재생 종료]가 화면 밖으로 밀려 위쪽에 둔다 - CSS가 좁을 때만 보임)
            btn('xmark', '재생 종료', () => this.stop(), 'top-close'));

        this.curEl = h('span', { class: 'seek-time', text: '0:00' });
        this.durEl = h('span', { class: 'seek-time', text: '0:00' });
        this.bufEl = h('div', { class: 'seek-buf' });
        this.playedEl = h('div', { class: 'seek-played' });
        this.tipEl = h('div', { class: 'seek-tip hidden' });
        this.seekBar = h('div', { class: 'seek-bar' }, this.bufEl, this.playedEl, this.tipEl);
        this.seekRow = h('div', { class: 'seek vod-only' }, this.curEl, this.seekBar, this.durEl);

        this.playBtn = btn('play', '재생/일시정지 (Space)', () => this.togglePlay(), 'pbtn-lg');
        this.muteBtn = btn('volume-high', '음소거 (M)', () => this.toggleMute());
        this.volRange = h('input', { type: 'range', min: '0', max: '1', step: '0.05', class: 'vol-range' });
        this.engineEl = h('span', { class: 'engine-badge' });
        this.fsBtn = btn('expand', '전체화면 (F)', () => this.toggleFullscreen());

        this.bottom = h('div', { class: 'player-bottom' },
            this.seekRow,
            h('div', { class: 'ctrl-row' },
                h('div', { class: 'ctrl-group' },
                    btn('backward-step', '이전 채널 (↑)', () => this.switchChannel(-1), 'live-only'),
                    // 이전 화 / 다음 화 (그 영상에 앞뒤 회차가 있을 때만 - Plex 시즌, 텔레그램 시리즈·나눠진 조각, 북오아시스, 팟캐스트 등)
                    btn('backward-step', '이전 화 (Shift+P)', () => this.stepEpisode(-1), 'ep-prev'),
                    btn('rotate-left', '10초 뒤로 (←)', () => this.seekBy(-10), 'vod-only'),
                    this.playBtn,
                    btn('rotate-right', '30초 앞으로 (→)', () => this.seekBy(30), 'vod-only'),
                    btn('forward-step', '다음 화 (Shift+N)', () => this.stepEpisode(1), 'ep-next'),
                    btn('forward-step', '다음 채널 (↓)', () => this.switchChannel(1), 'live-only'),
                    btn('shuffle', '다른 랜덤 영상 (N)', () => this.shuffleNext(), 'shuffle-only on'),
                    // 음악(곡 목록): 이전 곡 / 다음 곡 / 섞어 듣기 / 반복(안 함 -> 전체 -> 한 곡)
                    btn('backward-step', '이전 곡', () => this.musicStep(-1), 'music-only'),
                    btn('forward-step', '다음 곡', () => this.musicStep(1), 'music-only'),
                    this.mShuffleBtn = btn('shuffle', '섞어 듣기', () => this.toggleMusicShuffle(), 'music-only'),
                    this.mRepeatBtn = btn('repeat', '반복', () => this.cycleMusicRepeat(), 'music-only'),
                    h('div', { class: 'vol' }, this.muteBtn, this.volRange)),
                h('div', { class: 'ctrl-group' }, this.engineEl),
                h('div', { class: 'ctrl-group' },
                    this.ccBtn = btn('closed-captioning', '자막 (C)', () => this.toggleSubMenu(), 'vod-only'),
                    this.rateBtn = h('button', { class: 'pbtn rate-btn vod-only', title: '재생 속도 (< >)',
                        on: { click: (e) => { e.stopPropagation(); this.toggleRateMenu(); } } }),
                    this.optBtn = btn('sliders', '음성·화질', () => this.toggleOptMenu(), 'vod-only'),
                    // 녹화 (관리자, IPTV 채널) - 지금 녹화 / 녹화 중이면 처음부터 보기(타임시프트)·멈추기 (dvr.js)
                    this.recBtn = btn('circle-dot', '녹화 (R)', () => this.recMenu(), 'live-only rec-btn hidden'),
                    // 소리 출력 장치 (헤드폰·HDMI·USB DAC … · 네트워크 리시버는 어느 브라우저에서나)
                    this.outBtn = h('button', { class: 'pbtn out-btn', title: '소리 출력 장치',
                        on: { click: (e) => { e.stopPropagation(); this.toggleOutMenu(); } } }, icon('headphones')),
                    this.vizBtn = btn('wave-square', '시각화', () => this.toggleVizMenu(), 'radio-only'),
                    this.lpBtn = btn('record-vinyl', 'LP 잡음', () => this.toggleLp(), 'radio-only'),
                    btn('clone', '화면 속 화면', () => this.togglePip()),
                    this.fsBtn,
                    btn('xmark', '재생 종료', () => this.stop(), 'bottom-close'))));

        this.drawerSearch = h('input', { class: 'input', type: 'search', placeholder: '채널 찾기' });
        this.drawerList = h('div', { class: 'drawer-list' });
        this.drawer = h('aside', { class: 'ch-drawer hidden', on: { click: (e) => e.stopPropagation() } },
            h('div', { class: 'drawer-head' }, h('b', { text: '채널' }), this.drawerSearch), this.drawerList);

        this.subList = h('div', { class: 'sub-list' });
        this.subSizes = h('div', { class: 'sub-sizes' },
            [['s', '작게'], ['m', '보통'], ['l', '크게']].map(([v, label]) =>
                h('button', { class: 'chip', dataset: { size: v }, text: label, on: { click: () => this.setCueSize(v) } })));
        this.subMenu = h('div', { class: 'sub-menu hidden', on: { click: (e) => e.stopPropagation() } },
            h('div', { class: 'sub-menu-head', text: '자막' }), this.subList,
            h('div', { class: 'sub-menu-head', text: '글자 크기' }), this.subSizes);

        // 음성 트랙 / 화질 (Plex만)
        this.optMenu = h('div', { class: 'sub-menu hidden', on: { click: (e) => e.stopPropagation() } });
        this.rateMenu = h('div', { class: 'sub-menu rate-menu hidden', on: { click: (e) => e.stopPropagation() } });
        this.outMenu = h('div', { class: 'sub-menu out-menu hidden', on: { click: (e) => e.stopPropagation() } });
        // LP 잡음 강도 (켜면 잠깐 보이고, 만지지 않으면 숨는다)
        this.lpRange = h('input', { type: 'range', min: '0', max: '100', step: '5', class: 'lp-range', value: String(this.viz.lp.level) });
        this.lpVal = h('span', { class: 'lp-val' });
        this.lpMenu = h('div', { class: 'lp-menu hidden', on: { click: (e) => e.stopPropagation() } },
            h('span', { text: 'LP 잡음' }), this.lpRange, this.lpVal);
        this.lpRange.addEventListener('input', () => {
            this.viz.setNoise(true, this.lpRange.value);
            this._syncLp(true);
        });

        // 시각화 고르기 (+ 아이폰·아이패드: 음악에 맞춰 움직이기 = 소리를 Web Audio로, 백그라운드 재생과 맞바꿈)
        this.vizMenu = h('div', { class: 'lp-menu viz-menu hidden', on: { click: (e) => e.stopPropagation() } });
        // 채팅 패널 (IPTV 소스 설정의 채팅 패널 주소 - 채널 이름이 접두어로 시작할 때). 닫으면 [채팅 열기]로 다시
        this.chatFrame = h('iframe', { class: 'chat-frame', title: '채팅', referrerpolicy: 'no-referrer',
            sandbox: 'allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox' });
        this.chatPanel = h('aside', { class: 'chat-panel hidden', on: { click: (e) => e.stopPropagation(), dblclick: (e) => e.stopPropagation() } },
            h('div', { class: 'chat-head' },
                h('span', { class: 'chat-title' }, icon('comments'), ' 채팅'),
                btn('rotate-right', '채팅 새로고침', () => this._reloadChat(), 'chat-btn'),
                btn('xmark', '채팅 닫기', () => this._showChat(false, true), 'chat-btn')),
            this.chatMsg = h('div', { class: 'chat-msg hidden' }),
            this.chatFrame);
        this.chatOpenBtn = h('button', { class: 'chat-open-btn hidden', title: '채팅 다시 열기',
            on: { click: (e) => { e.stopPropagation(); this._showChat(true); } } }, icon('comments'), ' 채팅 열기');
        this.root = h('div', { class: 'player hidden' }, this.stage, this.top, this.bottom, this.drawer, this.subMenu, this.optMenu, this.rateMenu, this.outMenu, this.lpMenu, this.vizMenu,
            this.chatPanel, this.chatOpenBtn);
        this._setupMediaSession();
        window.addEventListener('pagehide', () => this._saveForReload());

        // 라디오(소리만)는 작은 화면에 영상이 없으니 앨범 표지를 덮어 보여 준다 (곡이 바뀌면 같이)
        this.miniArt = h('div', { class: 'mini-art hidden' }, icon('radio'));
        this.miniSlot = h('div', { class: 'mini-video', on: { click: () => this.expand() } },
            this.miniArt,
            h('div', { class: 'mini-pip-note' }, icon('clone'), h('span', { text: '화면 속 화면에서 재생 중' })));
        this.miniTitle = h('b');
        this.miniSub = h('span');
        this.miniPlayBtn = btn('pause', '재생/일시정지', () => this.togglePlay());
        this.mini = h('div', { class: 'mini hidden' },
            this.miniSlot,
            h('div', { class: 'mini-bar' },
                h('div', { class: 'mini-info', on: { click: () => this.expand() } }, this.miniTitle, this.miniSub),
                btn('backward-step', '이전', () => this.step(-1), 'mini-prev'),
                this.miniPlayBtn,
                btn('forward-step', '다음', () => this.step(1), 'mini-next'),
                btn('up-right-and-down-left-from-center', '크게 보기', () => this.expand()),
                btn('xmark', '닫기', () => this.stop())));

        document.body.append(this.root, this.mini);
        // 메뉴 밖을 누르면 닫는다 (휴대폰에서는 메뉴가 화면 아래 시트라 단추를 가린다)
        document.addEventListener('click', () => this._closeMenus());
        document.body.dataset.cueSize = storeGet('yp_cue_size', 'm');
        const vol = storeGet('yp_volume', 1);
        this.volRange.value = String(vol);
        this._syncRate();
        this._syncOut();
    }

    _newVideo() {
        const v = h('video', { playsinline: true, preload: 'auto', autopictureinpicture: true });
        v.playsInline = true;
        // 아이패드·아이폰 Safari: 영상 재생 중 홈 화면으로 가면 자동으로 PiP
        v.autoPictureInPicture = true;
        v.volume = storeGet('yp_volume', 1);
        v.muted = storeGet('yp_muted', false);
        audioOut.track(v);
        for (const ev of ['play', 'pause', 'playing', 'waiting']) v.addEventListener(ev, () => this._syncPlayState());
        v.addEventListener('timeupdate', () => this._onTime());
        // 새 주소를 넣으면 브라우저가 속도를 기본값으로 되돌리므로 불러올 때마다 다시 맞춘다
        v.addEventListener('loadedmetadata', () => this._applyRate());
        v.addEventListener('playing', () => this._applyRate());
        // 첫 화면이 나올 때까지는 연결 중 (그동안 포스터를 보여 준다)
        v.addEventListener('playing', () => this.root.classList.remove('connecting'));
        v.addEventListener('progress', () => this._renderBuffered());
        v.addEventListener('ended', () => this._onEnded());
        // 네트워크 리시버로 보내는 중이면 재생·멈춤·탐색을 따라간다
        v.addEventListener('playing', () => { if (this.video === v) this._castFollow(); });
        v.addEventListener('pause', () => { if (this.video === v && dlna.active()) dlna.pause().then(() => this._syncOut()); });
        v.addEventListener('seeked', () => { if (this.video === v && dlna.active() && !v.paused && this.pb && !this.pb.live) this._castFollow(true); });
        v.addEventListener('volumechange', () => this._syncVolume());
        v.addEventListener('waiting', () => { if (this.pb && !this.msgEl.classList.contains('error')) this._spinner(true); });
        v.addEventListener('playing', () => this._spinner(false));
        v.addEventListener('playing', () => this._unfreeze());   // 갈아탄 영상이 나오면 멈춰 둔 마지막 장면을 걷는다
        // 재생 준비 중 소스가 알리는 문구 (MP4로 바꾸는 중 n% 등 - util.js prepStatus)
        window.addEventListener('yp-prep', (e) => { if (!this.pb) this._showMsg(String(e.detail || ''), { spinner: true }); });
        // 버벅임: 한 번 재생이 시작된 뒤 버퍼가 바닥나 멈춘 것만 (처음 불러오기·탐색 직후는 빼고, 한 번 멈춤에 한 번)
        v.addEventListener('playing', () => { this._played = true; this._stalled = false; });
        v.addEventListener('waiting', () => {
            if (!this.pb || !this._played || this._stalled || v.seeking || this.msgEl.classList.contains('error')) return;
            this._stalled = true;
            this._report('stall');
            this._maybeLowerQuality();
        });
        v.addEventListener('enterpictureinpicture', () => {
            // 라디오를 브라우저 쪽 방법(도구막대 미디어 조작, 오른쪽 클릭 PIP, 탭 전환 자동 PIP, 아이패드 홈 버튼)으로
            // 띄워도 영상이 없어 검게 나온다 -> 그림 창으로 바로 바꾼다 (이미 PiP 중이면 다시 누르지 않아도 바꿀 수 있음)
            if (this.pb && this.pb.audioOnly && PipArt.supported()) this._openPipArt(true);
            this._onPipEnter();
        });
        watchWebkitPip(v, () => this._onPipEnter(), () => this._onPipLeave());
        v.addEventListener('leavepictureinpicture', () => {
            // 그림 창으로 바꾸느라 원래 <video>의 PiP가 닫힌 것이면 무시 (안 그러면 새 창까지 닫아 버림)
            if (this._pipSwap || (this.pipArt && (this.pipArt.active || document.pictureInPictureElement === this.pipArt.video))) return;
            this._onPipLeave();
        });
        return v;
    }

    _bind() {
        const wake = () => this._wakeUi();
        this.root.addEventListener('mousemove', wake);
        this.root.addEventListener('touchstart', wake, { passive: true });
        this.volRange.addEventListener('input', () => {
            this.video.volume = Number(this.volRange.value);
            this.video.muted = this.video.volume === 0;
        });
        this.drawerSearch.addEventListener('input', () => this._renderDrawer());

        const ratioAt = (e) => {
            const r = this.seekBar.getBoundingClientRect();
            return Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
        };
        this.seekBar.addEventListener('pointerdown', (e) => {
            this.dragging = true;
            this.seekBar.setPointerCapture(e.pointerId);
            this._previewSeek(ratioAt(e));
        });
        this.seekBar.addEventListener('pointermove', (e) => {
            const ratio = ratioAt(e);
            const d = this._duration();
            this.tipEl.textContent = fmtClock(ratio * d);
            this.tipEl.style.left = `${ratio * 100}%`;
            this.tipEl.classList.remove('hidden');
            if (this.dragging) this._previewSeek(ratio);
        });
        this.seekBar.addEventListener('pointerleave', () => this.tipEl.classList.add('hidden'));
        this.seekBar.addEventListener('pointerup', (e) => {
            if (!this.dragging) return;
            this.dragging = false;
            this.seekTo(ratioAt(e) * this._duration());
        });

        document.addEventListener('keydown', (e) => this._onKey(e));
        document.addEventListener('fullscreenchange', () => {
            this.fsBtn.firstChild.className = document.fullscreenElement ? 'fa-solid fa-compress' : 'fa-solid fa-expand';
        });
        setInterval(() => this._tickLive(), 10000);
    }

    // ------------------------------------------------------------------
    // 시작/종료
    // ------------------------------------------------------------------
    /** provider.getPlayback()이 돌려준 playback으로 재생한다. playlist: 라이브 채널 전환용 [{provider, channel}] */
    /**
     * opts.auto       끊겨서 자동으로 다시 붙는 중 (자동 재시도 횟수를 이어서 센다)
     * opts.forceProxy 직접 연결은 건너뛰고 서버 중계로 바로
     */
    /** 버벅임 알리기 (event: 'stall' | 'retry'). 숫자만 모이고, 실패해도 재생에는 상관없다 */
    _report(event) {
        const kind = ACTIVITY_KIND[this._sourceKind()];
        if (!kind) return;
        fetch('/api/activity/report', { method: 'POST', headers: { 'Content-Type': 'application/json' }, keepalive: true,
            body: JSON.stringify({ event, kind }) }).catch(() => {});
    }

    async start(pb, playlist = null, { auto = false, forceProxy = false, quiet = false } = {}) {
        // quiet: 같은 영상을 조용히 갈아탈 때 (자동 화질 낮추기) - 창 크기·"연결 중" 화면·포스터를 건드리지 않고 작은 빙글이만
        this._played = false;   // 새로 불러오는 동안의 기다림은 버벅임으로 세지 않는다
        if (!auto) { this.recoverCount = 0; pb.startRetried = false; }
        if (this.pb && this.pb !== pb) this._finishCurrent();
        if (playlist) pb.playlist = playlist;
        else if (this.pb && this.pb.playlist && pb.live) pb.playlist = this.pb.playlist;
        this.pb = pb;
        this._syncChat(pb);   // IPTV 채널이면 채팅 패널
        const token = ++this.token;
        this.lastReport = 0;

        if (quiet) { /* 지금 창 그대로 */ } else if (this._resuming) { this._resuming = false; this.minimize(); }   // 새로고침 뒤 이어 틀기는 작은 막대로
        else if (!this.inPip) this.expand(); // 화면 속 화면에서 채널을 바꾸면 그 창에서 그대로
        this.root.classList.toggle('is-live', !!pb.live);
        this.root.classList.toggle('is-audio', !!pb.audioOnly);
        this.root.classList.toggle('is-music', !!(pb.queue && pb.queue.length));
        this._syncStepBtns(pb);
        this._syncMusicBtns();
        this.liveBadge.classList.toggle('hidden', !pb.live);
        this.titleEl.textContent = pb.title || '';
        this.subEl.textContent = pb.subtitle || '';
        this.miniTitle.textContent = pb.title || '';
        this.miniSub.textContent = pb.subtitle || '';
        this._syncPipLabel();
        // 라디오 그림 PiP 창을 띄운 채 영상을 틀면 그 창은 닫는다 (영상은 원래 <video>로 다시 PiP)
        if (!pb.audioOnly && this.pipArt && this.pipArt.active) document.exitPictureInPicture().catch(() => {});
        // 라디오면 그림 PiP 영상을 미리 준비 (아이패드는 버튼을 누른 그 순간에 바로 요청해야 해서)
        if (pb.audioOnly && PipArt.supported()) (this.pipArt = this.pipArt || new PipArt(this)).prepare();
        else if (this.pipArt) this.pipArt.release();
        this.posterEl.classList.toggle('hidden', !pb.audioOnly);
        this.miniArt.classList.toggle('hidden', !pb.audioOnly);
        this._setMiniArt(pb.audioOnly ? pb.poster : '');
        this.posterEl.style.backgroundImage = pb.audioOnly && pb.poster ? `url("${pb.poster}")` : '';
        const art = !quiet && !pb.audioOnly && !pb.live && pb.poster;
        this.root.classList.add('connecting');
        this.msgArt.classList.toggle('hidden', !art);
        if (art) this.msgArt.src = pb.poster; else this.msgArt.removeAttribute('src');
        this.engineEl.textContent = '';
        this.subMenu.classList.add('hidden');
        this.optMenu.classList.add('hidden');
        this.rateMenu.classList.add('hidden');
        this.outMenu.classList.add('hidden');
        this.ccBtn.classList.toggle('hidden', !(pb.subtitles && pb.subtitles.length));
        this.optBtn.classList.toggle('hidden', !((pb.audios && pb.audios.length > 1) || (pb.qualities && pb.qualities.length)));
        this._syncRec(pb);
        this._syncCc();
        this._syncFav();
        if (quiet) this._spinner(true);
        else this._showMsg(`"${pb.title}" 연결 중...`, { spinner: true });
        if (!quiet) setTimeout(() => {   // 오래 걸리면 고장이 아니라 준비 중이라고 알려 준다
            if (this.token === token && this.root.classList.contains('connecting') && !this.msgEl.classList.contains('error')) {
                this._showMsg(`"${pb.title}" 원본을 준비하는 중... (처음 여는 파일·채널은 조금 걸릴 수 있어요)`, { spinner: true });
            }
        }, SLOW_START_MS);
        if (pb.live) this.showOsd();
        if (!this.drawer.classList.contains('hidden')) this._renderDrawer();

        // AudioContext로 끌어간 <video>는 끌어가지 않을 재생(라디오가 아님, 아이패드 기본)에서는 새로 만들어 원래대로
        const route = !!pb.visualizer && this.viz.wantsRoute();
        if (!route && this.viz.isRouted(this.video) && !this.inPip) this.needsRecreate = true;
        if (this.needsRecreate) { this.needsRecreate = false; this._recreateVideo(); }
        this._applyRate();
        this.rateBtn.classList.toggle('hidden', !!pb.audioOnly && !pb.allowRate);
        this._destroyEngines();
        this.video.removeAttribute('src');
        this.video.load();
        this._applyTrack(pb.textTrack);
        this.root.classList.toggle('is-radio', !!pb.visualizer);
        if (route) this.viz.attach(this.video);
        this._mediaMeta();
        this.viz.show(!!pb.visualizer);
        this.viz.setVisible(!this.minimized);
        this._syncLp(false);

        let label;
        // 확장자 없는 라이브 주소: 서버가 앞부분을 받아 보고 엔진(HLS·MPEG-TS·DASH·그대로)을 정한다
        if (this._kindGuessed(pb) && !pb.probed) {
            pb.probed = true;
            const kind = await this._probeKind(pb);
            if (token !== this.token) return;
            if (kind && kind !== pb.kind) { console.info('[Player] 스트림 확인:', pb.kind, '->', kind); pb.kind = kind; }
        }
        // https 페이지에서 http 방송은 브라우저가 막는다 (Mixed Content) - 바로 서버 중계로
        const mixed = location.protocol === 'https:' && /^http:\/\//i.test(pb.url || '');
        const viaProxyOnly = pb.proxyUrl && (forceProxy || mixed || (pb.channel && proxyFirst().has(pb.channel.id)));
        this.viaProxy = false;
        try {
            if (viaProxyOnly) {
                this.viaProxy = true;
                label = (await this._attemptGuess(pb, pb.proxyUrl, token)) + ' · 중계';
            } else {
                label = await this._attempt(pb.url, pb.kind, token, pb.startTime || 0, !!pb.live);
            }
        } catch (e1) {
            if (token !== this.token) return;
            if (viaProxyOnly || e1.final) return this._failedOrAlternate(pb, e1, token);
            if (token !== this.token) return;
            if (!pb.proxyUrl && pb.fallback) {
                console.warn('[Player] 원본 재생 실패, 서버 변환으로 다시 시도:', e1.message);
                this._showMsg('브라우저가 못 여는 형식이라 서버 변환으로 다시 여는 중...', { spinner: true });
                let e3 = null;
                try {
                    const next = await pb.fallback(pb.startTime || 0);
                    if (token !== this.token) return;
                    if (next) return this.start(next, null, { auto: true });
                } catch (e) { e3 = e; console.warn('[Player] 서버 변환 실패:', e.message); }
                if (token !== this.token) return;
                if (e3) {
                    // 브라우저가 원본을 못 열고(예: Safari "The operation is not supported") 서버 변환도 실패 - 진짜 이유는 서버 쪽
                    const err = new Error(`브라우저가 이 형식을 바로 열지 못했고 서버 변환도 실패했습니다: ${e3.message}`);
                    return this._failedOrAlternate(pb, err, token);
                }
            }
            if (!pb.proxyUrl) return this._failedOrAlternate(pb, e1, token);
            console.warn('[Player] 직접 재생 실패, 서버 중계로 다시 시도:', e1.message);
            this._showMsg('서버 중계로 다시 연결하는 중...', { spinner: true });
            this.viaProxy = true;
            // 실패한 엔진은 다음 틱에 정리된다(_destroyEngines(true)) - 그 전에 새 엔진을 붙이면 옛 mpegts의 pause()가
            // 새 재생을 끊는다 ("The play() request was interrupted by a call to pause()")
            await new Promise((r) => setTimeout(r, 0));
            if (token !== this.token) return;
            try {
                label = (await this._attemptGuess(pb, pb.proxyUrl, token)) + ' · 중계';
            } catch (e2) {
                if (token !== this.token) return;
                return this._failedOrAlternate(pb, e2, token);
            }
        }
        if (token !== this.token) return;
        pb.startRetried = false;
        this.engineEl.textContent = pb.engineNote || (pb.altNote ? `${label} · ${pb.altNote}` : label);
        if (pb.upgrade && !pb._upgrading) this._watchUpgrade(pb);   // 뒤에서 MP4를 만드는 중이면 다 됐을 때 갈아타기
        if (pb.checkAudio && pb.fallback) this._watchSilence(pb);   // 소리를 실제로 내는지 (브라우저가 된다고 했지만 못 낼 수도)
        this.playingSince = this.video.currentTime || 0;
        this._hideMsg();
        if (pb.channel) channelHealth.set(pb.channel.id, 'online');
        if (pb.onStarted) pb.onStarted(); // 이 방법으로 나왔다 (라디오: HLS로 나온 방송국 기억)
        this._wakeUi();
    }

    /** 재생 방식을 주소만 보고 HLS로 짐작한 라이브 (확장자 없는 http://셋톱/stream/868 같은 주소) */
    _kindGuessed(pb) {
        const path = (pb.url || '').split(/[?#]/)[0];
        return !!pb.live && pb.kind === 'hls' && !!pb.proxyUrl && /^https?:\/\//i.test(pb.url || '')
            && !/\.(m3u8?|mpd|ts|mp4|m4v|webm|mov|mkv|ogg|mp3|aac)$/i.test(path);
    }

    /** 서버에 스트림 앞부분을 확인해 달라고 한다 (/api/stream/probe) -> 'hls' · 'ts' · 'dash' · 'direct' · '' (모름) */
    async _probeKind(pb) {
        if (!/^\/api\/stream\?/.test(pb.proxyUrl || '')) return '';
        const ctl = typeof AbortController !== 'undefined' ? new AbortController() : null;
        const timer = ctl ? setTimeout(() => ctl.abort(), 10000) : null;
        try {
            const r = await fetch(pb.proxyUrl.replace('/api/stream?', '/api/stream/probe?'), { signal: ctl ? ctl.signal : undefined });
            if (!r.ok) return '';
            const j = await r.json();
            return ['hls', 'ts', 'dash', 'direct'].includes(j.kind) ? j.kind : '';
        } catch (e) {
            return '';
        } finally {
            if (timer) clearTimeout(timer);
        }
    }

    /**
     * 중계 주소로 열기. 확장자 없는 라이브 주소는 짐작한 방식으로 못 열면 media_tool처럼 다른 엔진을 차례로
     * (HLS -> MPEG-TS -> 브라우저 그대로) 시도한다. 열린 방식은 pb.kind에 남겨 다시 시도·예비 주소 전환 때 바로 쓴다
     */
    async _attemptGuess(pb, url, token) {
        const first = pb.kind;
        try {
            return await this._attempt(url, first, token, pb.startTime || 0, !!pb.live);
        } catch (e) {
            const guessed = (pb.probed || this._kindGuessed(pb)) && pb.live;
            if (!guessed || e.final || token !== this.token) throw e;
            const order = ['hls', 'ts', 'direct'].filter((k) => k !== first
                && (k !== 'ts' || (window.mpegts && window.mpegts.isSupported())));
            let last = e;
            for (const kind of order) {
                if (token !== this.token) throw last;
                console.warn(`[Player] ${first}(으)로 못 열어 ${kind}(으)로 다시 시도:`, last.message);
                this._destroyEngines();
                this.needsRecreate = true;
                await new Promise((r) => setTimeout(r, 0));   // (실패한 엔진 정리가 먼저 - 위 중계 재시도와 같은 이유)
                try {
                    const label = await this._attempt(url, kind, token, 0, true);
                    pb.kind = kind;
                    return label;
                } catch (e2) {
                    if (e2.final) throw e2;
                    last = e2;
                }
            }
            throw e;
        }
    }

    retry() {
        if (!this.pb) return;
        if (this.pb.reloadAt) return this._reloadAt(this.pb, this._pos());
        if (!this.pb.live) this.pb.startTime = this.video.currentTime || this.pb.startTime || 0;
        this.start(this.pb);
    }

    /**
     * 지금 재생 위치(초). 서버 변환 스트림은 요청한 위치(timeOffset)부터 시작해서 <video>의 0초가
     * 실제로는 timeOffset초다. 그 밖에는 video.currentTime 그대로.
     */
    _pos() {
        const pb = this.pb;
        return ((pb && pb.timeOffset) || 0) + (this.video.currentTime || 0);
    }

    /** 서버 변환 스트림을 sec초부터 다시 받는다 (탐색, 다시 시도). */
    async _reloadAt(pb, sec, opts = {}) {
        const token = this.token;
        this._showMsg('그 위치부터 다시 불러오는 중...', { spinner: true });
        try {
            const next = await pb.reloadAt(Math.max(0, sec));
            if (this.pb !== pb || this.token !== token) return;
            await this.start(next, null, { auto: true, ...opts });
        } catch (e) {
            if (this.pb === pb) this._showMsg(`다시 불러오지 못했습니다: ${e.message}`, { error: true });
        }
    }

    /** sec초로 이동. 서버 변환 스트림은 이미 받아 둔 범위 밖이면 그 위치부터 다시 받는다 */
    seekTo(sec) {
        const pb = this.pb;
        if (!pb || pb.live) return;
        const d = this._duration();
        sec = Math.max(0, d ? Math.min(d - 1, sec) : sec);
        if (!pb.reloadAt) { this.video.currentTime = sec; return; }
        const v = this.video;
        const local = sec - (pb.timeOffset || 0);
        const bufEnd = v.buffered.length ? v.buffered.end(v.buffered.length - 1) : 0;
        if (local >= 0 && local <= bufEnd) { v.currentTime = local; return; }
        // 연타(→ 여러 번)는 마지막 위치로 한 번만
        clearTimeout(this._seekTimer);
        this._pendingSeek = sec;
        this.curEl.textContent = fmtClock(sec);
        if (d) this.playedEl.style.width = `${(sec / d) * 100}%`;
        this._seekTimer = setTimeout(() => { this._pendingSeek = null; this._reloadAt(pb, sec, { auto: false }); }, 400);
    }

    stop() {
        this.prepSeq++;
        this.ref = null;
        this._chatClosed = false;
        this._syncChat(null);
        if (this.pipArt) setTimeout(() => this.pipArt && this.pipArt.release(), 0);
        this._setShuffle(null);
        this._finishCurrent();
        this.token++;
        this._destroyEngines();
        try { this.video.pause(); } catch (e) { /* 이미 정지 */ }
        this.video.removeAttribute('src');
        this.video.load();
        this.inPip = false;
        this.mini.classList.remove('pip');
        this._closeDocPip();
        if (document.pictureInPictureElement) document.exitPictureInPicture().catch(() => {});
        if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
        this.viz.show(false);
        this.viz.setPlaying(false);
        if (dlna.active()) { dlna.off(); this.video.muted = storeGet('yp_muted', false); this._syncOut(); }
        this.pb = null;
        this.root.classList.add('hidden');
        this.mini.classList.add('hidden');
        document.body.classList.remove('player-open');
    }

    // ------------------------------------------------------------------
    // 채팅 패널 (IPTV 채널: providers/iptv.js chatFor). 닫으면 같은 재생 동안은 채널을 바꿔도 닫힌 채로 ([채팅 열기]로 다시)
    // ------------------------------------------------------------------
    _syncChat(pb) {
        const want = pb && pb.live && pb.channel && pb.provider && pb.provider.chatFor ? pb.provider.chatFor(pb.channel) : '';
        this.chatUrl = want;
        this.chatProvider = want ? pb.provider : null;
        if (want === 'auto') {
            // 서버가 사이트·공지 채널에서 찾는다 - 같은 소스에서 이미 찾아 띄웠으면 그대로 (채널을 바꿔도 대화가 이어지게)
            if (this.chatFrame.dataset.src !== pb.provider.id) this._findChat(false);
        } else {
            this._setChatFrame(want, want);
        }
        this._showChat(!!want && !this._chatClosed);
    }

    _setChatFrame(url, srcKey) {
        this.chatMsg.classList.add('hidden');
        if (url && this.chatFrame.dataset.url !== url) {   // 같은 주소면 다시 불러오지 않는다
            this.chatFrame.dataset.url = url;
            this.chatFrame.src = url;
        }
        if (url) this.chatFrame.dataset.src = srcKey;
        if (!url && this.chatFrame.dataset.url) {
            delete this.chatFrame.dataset.url;
            delete this.chatFrame.dataset.src;
            this.chatFrame.src = 'about:blank';
        }
    }

    async _findChat(force) {
        const p = this.chatProvider;
        if (!p) return;
        const seq = (this._chatSeq = (this._chatSeq || 0) + 1);
        this.chatMsg.textContent = '채팅 주소를 찾는 중...';
        this.chatMsg.classList.remove('hidden');
        try {
            const url = await p.findChat(force);
            if (seq !== this._chatSeq || this.chatProvider !== p) return;
            this._setChatFrame(url, p.id);
        } catch (e) {
            if (seq !== this._chatSeq || this.chatProvider !== p) return;
            this._setChatFrame('', '');
            this.chatMsg.textContent = e.message;
            this.chatMsg.classList.remove('hidden');
        }
    }

    _showChat(on, byUser = false) {
        if (byUser) this._chatClosed = !on;
        if (on && !this.chatUrl) on = false;
        this.root.classList.toggle('chat-open', on);
        this.chatPanel.classList.toggle('hidden', !on);
        this.chatOpenBtn.classList.toggle('hidden', on || !this.chatUrl);
        if (on) this._chatClosed = false;
    }

    _reloadChat() {
        if (this.chatUrl === 'auto') return this._findChat(true);   // 서버가 다시 찾는다 (주소가 바뀌었을 수 있어서)
        const url = this.chatFrame.dataset.url;
        if (!url) return;
        this.chatFrame.src = 'about:blank';   // (다른 사이트 페이지라 reload()를 못 불러서 주소를 다시 넣는다)
        setTimeout(() => { this.chatFrame.src = url; }, 50);
    }

    /**
     * 재생기를 화면 안의 자리(slot)에 넣는다 - 라이브 TV(live.js)의 오른쪽 영상 칸. 화면 전체를 덮지 않고 그 칸만큼.
     * 작은 막대로 보던 것이 있으면 그 칸에서 이어서 크게. unembed(slot)으로 원래대로 (보던 것은 작은 막대로)
     */
    embed(slot) {
        this.embedSlot = slot;
        this.root.classList.add('embedded');
        slot.appendChild(this.root);
        if (this.pb && this.minimized && !this.inPip) this.expand();
        else if (!this.pb || this.minimized) this.root.classList.add('hidden');
        if (!this.root.classList.contains('hidden')) document.body.classList.remove('player-open');
    }

    unembed(slot) {
        if (!this.embedSlot || this.embedSlot !== slot) return;
        this.embedSlot = null;
        if (document.fullscreenElement === this.root) document.exitFullscreen().catch(() => {});
        this.root.classList.remove('embedded');
        document.body.insertBefore(this.root, this.mini);
        if (this.pb && !this.root.classList.contains('hidden')) this.minimize();   // 보던 채널은 작은 막대로 계속
    }

    get embedded() { return !!this.embedSlot; }

    minimize() {
        if (!this.pb) return this.stop();
        if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
        this.minimized = true;
        this.toggleDrawer(false);
        if (!this.inPip) this.miniSlot.appendChild(this.video);
        this.root.classList.add('hidden');
        this.mini.classList.remove('hidden');
        this.viz.setVisible(false);
        document.body.classList.remove('player-open');
    }

    expand() {
        // 사용자가 크게 보기를 누르면 화면 속 화면을 닫고 이 창에서 (닫히면 _onPipLeave가 다시 부르지 않게 먼저 표시)
        if (this.inPip) {
            this.inPip = false;
            this.mini.classList.remove('pip');
            if (this.docPip) this._closeDocPip();
            else document.exitPictureInPicture().catch(() => {});
        }
        this.minimized = false;
        if (this.video.parentNode !== this.stage) this.stage.prepend(this.video);
        this.mini.classList.add('hidden');
        this.root.classList.remove('hidden');
        if (!this.embedSlot) document.body.classList.add('player-open');   // (화면 안에 넣었으면 페이지는 그대로 굴러간다)
        this.viz.setVisible(true);
        this._wakeUi();
    }

    _finishCurrent() {
        const pb = this.pb;
        if (pb && pb.onStop) {
            try { pb.onStop(this._pos()); } catch (e) { /* 알림 실패는 무시 */ }
        }
    }

    /** 여러 M3U를 합쳐 같은 채널의 예비 주소가 있으면 그걸로, 없으면 실패 표시 */
    _failedOrAlternate(pb, err, token) {
        const next = !err.final && pb.alternate ? pb.alternate() : null;
        if (!next && !err.final && !pb.startRetried && token === this.token) {
            // 처음 시작이 늦거나 순간 끊긴 경우가 대부분이라 바로 에러를 띄우지 않고 한 번 더 시도한다
            pb.startRetried = true;
            console.warn('[Player] 시작 실패, 한 번 더 시도:', err && err.message);
            this._report('retry');
            this._showMsg(`"${pb.title}" 다시 연결하는 중...`, { spinner: true });
            this._destroyEngines();
            this.needsRecreate = true;
            setTimeout(() => { if (this.pb === pb && this.token === token) this.start(pb, null, { auto: true }); }, START_RETRY_MS);
            return;
        }
        if (!next) return this._failed(err);
        console.warn('[Player] 이 주소로 재생 실패, 예비 주소로 다시 시도:', err.message);
        this._showMsg(`다른 주소로 다시 연결하는 중... (${next.altNote})`, { spinner: true });
        this._destroyEngines();
        this.needsRecreate = true; // 실패한 MSE가 남아 다음 시도를 망가뜨리지 않게
        if (token !== this.token) return;
        return this.start(next, null, { auto: true });
    }

    _failed(err) {
        console.warn('[Player] 재생 실패:', err && err.message);
        if (this.pb && this.pb.channel) channelHealth.set(this.pb.channel.id, 'offline');
        // 실패한 MSE가 같은 <video>에 남아 다음 채널까지 망가뜨리는 브라우저 버그 대응 (원래 플러그인 참고)
        this.needsRecreate = true;
        this._destroyEngines();
        // 이유가 분명한 실패(DRM 등)는 그 이유를, 라이브의 흔한 연결 실패는 짧게
        const reason = err && err.message ? err.message : err;
        const ch = this.pb && this.pb.channel;
        if (ch && ch.web_url) {   // (웨이브) 서버가 준 이유를 받아 보여 준다 - DRM이면 다음부터는 바로 웨이브 사이트로
            const pb = this.pb;
            this._showMsg('웨이브에서 방송 주소를 받지 못했습니다.', { error: true });
            fetch(pb.url, { headers: { Accept: 'application/json' } }).then((r) => (r.ok ? null : r.json())).then((j) => {
                if (!j || this.pb !== pb) return;
                if (j.drm) ch.drm = true;
                this._showMsg(j.error || '웨이브에서 방송 주소를 받지 못했습니다.', { error: true });
            }).catch(() => {});
            return;
        }
        this._showMsg(err && err.final ? reason
            : this.pb && this.pb.live ? '스트림에 연결할 수 없습니다 (오프라인 또는 차단).' : `재생할 수 없습니다: ${reason}`,
            { error: true });
    }

    // ------------------------------------------------------------------
    // 엔진
    // ------------------------------------------------------------------
    _attempt(url, kind, token, startTime, live) {
        this.srcUrl = url;   // (네트워크 리시버로 보낼 주소)
        const v = this.video;
        // 같은 채널 안에서도 직접 시도 -> 중계 시도로 넘어가므로 시도마다 번호를 따로 매긴다.
        // 버린 엔진이 늦게 던지는 오류가 새 엔진을 끄지 못하게 하기 위함.
        const attempt = ++this.attemptSeq;
        const stale = () => token !== this.token || attempt !== this.attemptSeq;
        return new Promise((resolve, reject) => {
            let settled = false;
            let dead = false;
            const timer = setTimeout(() => fail(new Error('응답 시간 초과')), START_TIMEOUT_MS);
            const ok = (label) => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                resolve(label);
            };
            // engineError=false: play() 거부처럼 "시작 실패"만 뜻하는 경우 (시작한 뒤라면 무시)
            const fail = (err, engineError = true) => {
                if (stale()) { clearTimeout(timer); return; }
                if (!settled) {
                    settled = true;
                    clearTimeout(timer);
                    this._destroyEngines(true);
                    reject(err);
                } else if (engineError && !dead) {
                    // 같은 엔진이 정리되기 전에 오류를 여러 번 던져도 다시 붙기는 한 번만
                    dead = true;
                    this._runtimeError(err);
                }
            };

            if (kind === 'dash') {
                loadDashjs().then((dashjs) => {
                    if (stale()) { clearTimeout(timer); return; }
                    const p = dashjs.MediaPlayer().create();
                    this.dash = p;
                    const E = dashjs.MediaPlayer.events;
                    if (url.startsWith('/api/stream')) {
                        // 중계로 받은 MPD는 서버가 기준 주소를 원본 절대 주소로 바꿔 둔다 -> 조각 요청도 중계로 감싼다
                        const extra = new URLSearchParams(url.split('?')[1] || '');
                        p.extend('RequestModifier', () => ({
                            modifyRequestHeader: (xhr) => xhr,
                            modifyRequestURL: (u) => {
                                if (!/^https?:/i.test(u) || u.startsWith(location.origin)) return u;
                                const q = new URLSearchParams({ url: u });
                                if (extra.get('ua')) q.set('ua', extra.get('ua'));
                                if (extra.get('ref')) q.set('ref', extra.get('ref'));
                                return `/api/stream?${q}`;
                            },
                        }), true);
                    }
                    p.updateSettings({ debug: { logLevel: dashjs.Debug.LOG_LEVEL_WARNING }, streaming: { retryAttempts: { MPD: 2 } } });
                    p.on(E.MANIFEST_LOADED, (e) => {
                        // 암호화된 스트림: 키(라이선스) 없이는 못 튼다. DRM 해제는 하지 않는다
                        if (JSON.stringify(e.data || {}).includes('ContentProtection')) {
                            fail(finalError('DRM(암호화)이 걸린 DASH 스트림이라 재생할 수 없습니다.'));
                        }
                    });
                    p.on(E.ERROR, (e) => {
                        const err = e && e.error;
                        fail(new Error(`DASH 오류: ${(err && (err.message || err.code)) || '알 수 없음'}`));
                    });
                    p.on(E.CAN_PLAY, () => ok('DASH'));
                    p.on(E.PLAYBACK_PLAYING, () => ok('DASH'));
                    if (startTime > 0) p.on(E.STREAM_INITIALIZED, () => { if (!live) p.seek(startTime); });
                    p.initialize(v, url, true);
                    v.play().catch((e) => { if (e && e.name === 'NotAllowedError') { ok('DASH'); this._needsGesture(); } });
                }).catch((e) => fail(e));
                return;
            }

            if (kind === 'ts' && window.mpegts && window.mpegts.isSupported()) {
                try {
                    // mpegts.js는 워커에서 받으므로 /api/… 같은 상대 주소를 못 푼다 (서버 중계·멀티캐스트 주소) -> 절대 주소로
                    const p = window.mpegts.createPlayer(
                        { type: 'mpegts', isLive: true, url: new URL(url, location.href).href },
                        { enableWorker: true, enableStashBuffer: false, liveBufferLatencyChasing: true });
                    this.mpegts = p;
                    p.on(window.mpegts.Events.ERROR, (type, detail) => fail(new Error(`${type}: ${detail}`)));
                    p.attachMediaElement(v);
                    p.load();
                    Promise.resolve(p.play()).then(() => ok('MPEG-TS')).catch((e) => {
                        if (e && e.name === 'NotAllowedError') { ok('MPEG-TS'); this._needsGesture(); } else fail(e, false);
                    });
                } catch (e) { fail(e); }
                return;
            }

            // 아이폰·아이패드는 HLS를 Safari가 직접 연다. hls.js 1.5부터는 iOS 17.1+의 ManagedMediaSource로도 돌아가는데,
            // 그렇게 연 <video>는 Safari가 화면 속 화면을 거절한다 (NotSupportedError "does not support the Picture-in-Picture mode")
            const nativeHls = IS_IOS && kind === 'hls' && !!v.canPlayType('application/vnd.apple.mpegurl');
            if (kind !== 'direct' && !nativeHls && window.Hls && window.Hls.isSupported()) {
                const Hls = window.Hls;
                const hls = new Hls({
                    enableWorker: true,
                    // 저지연(LL-HLS)이 아닌 일반 IPTV에 켜면 라이브 끝자락에 너무 붙어서 시작하자마자 버퍼가 바닥나기 쉽다
                    lowLatencyMode: false,
                    liveSyncDurationCount: 4,
                    backBufferLength: live ? 30 : 90,
                    startPosition: startTime > 0 ? startTime : -1,
                    manifestLoadingTimeOut: 20000,
                    fragLoadingTimeOut: 30000,
                });
                this.hls = hls;
                let recovered = false;
                hls.on(Hls.Events.MANIFEST_PARSED, () => {
                    v.play().catch((e) => {
                        if (e && e.name === 'NotAllowedError') { ok('HLS'); this._needsGesture(); }
                    });
                });
                // 첫 조각이 실제로 버퍼에 들어가야 성공 - 매니페스트만 읽히고 코덱이 안 맞는 경우를 걸러낸다
                hls.on(Hls.Events.FRAG_BUFFERED, () => ok('HLS'));
                // 화면 속 화면 중에 채널을 바꿨으면 새 채널도 화질을 고정 (_lockQuality 참고)
                hls.on(Hls.Events.LEVEL_SWITCHED, () => { if (this.inPip && this.hls === hls) this._lockQuality(true); });
                hls.on(Hls.Events.ERROR, (evt, data) => {
                    if (!data.fatal) return;
                    if (data.type === Hls.ErrorTypes.MEDIA_ERROR && !recovered && settled) {
                        recovered = true;
                        this._report('retry');
                        hls.recoverMediaError();
                        return;
                    }
                    const code = data.response && data.response.code;
                    if (code >= 400 && code < 500) {
                        // 원본이 거절함 (방송 안 함/주소 만료/차단) - 다시 해도 같으니 이유를 그대로 보여 준다.
                        // 직접 연결이면 중계(UA·Referer를 붙임)로는 될 수 있어서 final로 하지 않는다
                        const err = new Error(`원본이 지금 방송하지 않거나 막혀 있습니다 (HTTP ${code})`);
                        err.final = this.viaProxy || !(this.pb && this.pb.proxyUrl);
                        return fail(err);
                    }
                    fail(new Error(data.details || 'HLS 오류'));
                });
                hls.loadSource(url);
                hls.attachMedia(v);
                return;
            }

            // direct 또는 hls.js가 없는 Safari(네이티브 HLS)
            // <video>는 서버가 준 오류 이유를 못 읽어서 대개 "미디어 오류 4"(형식 미지원)로만 알린다.
            // 재생 주소를 준 쪽(pb.explainError)이 서버에 진짜 이유를 물어볼 수 있으면 그걸로 보여 준다
            const pb = this.pb;
            const onError = () => {
                const code = v.error && v.error.code;
                const plain = code === 4 ? '브라우저가 이 영상을 열지 못했습니다 (미디어 오류 4)'
                    : code ? `미디어 오류 ${code}` : '미디어 오류';
                if (!pb || !pb.explainError || settled) return fail(new Error(plain));
                Promise.resolve().then(() => pb.explainError()).catch(() => '')
                    .then((why) => fail(new Error(why || plain)));
            };
            v.addEventListener('error', onError);
            this._detachDirect = () => v.removeEventListener('error', onError);
            // 시작 위치를 주소에도 (#t=초) - 브라우저가 처음부터 받아 두다가 옮기지 않고 그 자리부터 받는다.
            // 무시하는 브라우저를 위해 정보가 오면 한 번 더 맞춘다
            const atStart = startTime > 0 && kind === 'direct' && !String(url).includes('#');
            if (startTime > 0) {
                v.addEventListener('loadedmetadata', () => {
                    if (Math.abs(v.currentTime - startTime) > 1) v.currentTime = startTime;
                }, { once: true });
            }
            v.src = atStart ? `${url}#t=${Math.floor(startTime)}` : url;
            v.play().then(() => ok(kind === 'hls' ? 'HLS (네이티브)' : 'DIRECT')).catch((e) => {
                if (e && e.name === 'NotAllowedError') { ok('DIRECT'); this._needsGesture(); }
                else if (e && e.name !== 'AbortError') fail(e, false);
            });
        });
    }

    /**
     * 재생이 시작된 뒤에 끊겼을 때 (fragLoadError 등). 예전엔 여기서 그냥 멈췄다.
     * 1) 직접 연결로 보던 중이면 -> 서버 중계로 바꿔서 다시 (재생목록은 열리는데 영상 조각만 CORS로
     *    막히는 채널이 흔하다). 그 채널은 다음부터 처음부터 중계로 연다.
     * 2) 이미 중계였으면 -> 조금씩 기다렸다가 AUTO_RECOVER_MAX번까지 다시 붙는다 (주소 만료, 순간 끊김).
     * VOD는 보던 위치부터 다시 이어서 받는다.
     */
    _runtimeError(err) {
        const pb = this.pb;
        console.warn('[Player] 재생 중 오류:', err && err.message, this.viaProxy ? '(중계)' : '(직접)');
        this._destroyEngines(true);
        this.needsRecreate = true;
        if (!pb) return;
        if (pb.reloadAt) {
            // 서버 변환 스트림: 보던 위치부터 새로 받는다 (몇 번까지)
            if (this.recoverCount >= AUTO_RECOVER_MAX) { this._showMsg('재생이 끊겼습니다. 서버 변환이 멈췄습니다.', { error: true }); return; }
            this.recoverCount += 1;
            this._report('retry');
            const at = this._pos();
            setTimeout(() => { if (this.pb === pb) this._reloadAt(pb, at); }, 800 * this.recoverCount);
            return;
        }
        if (!pb.live) pb.startTime = this.video.currentTime || pb.startTime || 0;

        const token = this.token;
        const again = (opts, delayMs, msg) => {
            this._report('retry');
            this._showMsg(msg, { spinner: true });
            setTimeout(() => { if (this.pb === pb && this.token === token) this.start(pb, null, { auto: true, ...opts }); }, delayMs);
        };
        if (!this.viaProxy && pb.proxyUrl) {
            if (pb.channel) rememberProxyFirst(pb.channel.id);
            return again({ forceProxy: true }, 300, '연결이 끊겨 서버 중계로 다시 연결하는 중...');
        }
        if (this.recoverCount < AUTO_RECOVER_MAX) {
            this.recoverCount += 1;
            return again({ forceProxy: this.viaProxy }, 1000 * this.recoverCount,
                `연결이 끊겨 다시 연결하는 중... (${this.recoverCount}/${AUTO_RECOVER_MAX})`);
        }
        this._showMsg('재생이 끊겼습니다. 원본 서버가 응답하지 않습니다.', { error: true });
    }

    _needsGesture() {
        this._showMsg('화면을 눌러 재생을 시작하세요.', {});
        this.video.addEventListener('playing', () => this._hideMsg(), { once: true });
    }

    // later=true: 엔진 자신의 오류 콜백 안에서 부를 때. 그 자리에서 destroy하면 hls.js가
    // 남은 처리 중에 null을 건드려 예외를 내므로, 참조만 바로 끊고 실제 정리는 다음 틱에 한다.
    _destroyEngines(later = false) {
        const hls = this.hls, ts = this.mpegts, dash = this.dash;
        this.hls = null;
        this.mpegts = null;
        this.dash = null;
        if (this._detachDirect) { this._detachDirect(); this._detachDirect = null; }
        const run = () => {
            if (hls) { try { hls.destroy(); } catch (e) { /* 이미 깨짐 */ } }
            if (dash) { try { dash.reset(); } catch (e) { /* 이미 깨짐 */ } }
            if (ts) {
                for (const fn of ['pause', 'unload', 'detachMediaElement', 'destroy']) {
                    try { ts[fn](); } catch (e) { /* 이미 깨짐 */ }
                }
            }
        };
        if (later) setTimeout(run, 0); else run();
    }

    _recreateVideo() {
        if (document.pictureInPictureElement === this.video || this.docPip) return;
        const old = this.video;
        const fresh = this._newVideo();
        old.replaceWith(fresh);
        audioOut.untrack(old);
        this.video = fresh;
    }

    // ------------------------------------------------------------------
    // 조작
    // ------------------------------------------------------------------
    togglePlay() {
        if (!this.pb) return;
        if (this.msgEl.classList.contains('error')) return this.retry();
        const v = this.video;
        if (v.paused) v.play().catch(() => {}); else v.pause();
        this._wakeUi();
    }

    seekBy(sec) {
        if (!this.pb || this.pb.live) return;
        const base = this._pendingSeek != null ? this._pendingSeek : this._pos();
        this.seekTo(base + sec);
        this._wakeUi();
    }

    toggleMute() { this.video.muted = !this.video.muted; }

    cycleViz() {
        if (!this.pb || !this.pb.visualizer) return;
        const m = this.viz.nextMode();
        toast(`시각화: ${m.label}`);
        this._wakeUi();
    }

    toggleVizMenu() {
        if (!this.pb || !this.pb.visualizer) return;
        const open = this.vizMenu.classList.contains('hidden');
        this.vizMenu.classList.toggle('hidden', !open);
        this.lpMenu.classList.add('hidden');
        clearTimeout(this._vizTimer);
        if (open) {
            this._renderVizMenu();
            this._vizTimer = setTimeout(() => this.vizMenu.classList.add('hidden'), 10000);
        }
        this._wakeUi();
    }

    _renderVizMenu() {
        const modes = h('div', { class: 'viz-modes' }, MODES.map((m) => h('button', {
            class: `btn btn-sm${this.viz.mode === m.id ? ' btn-accent' : ''}`, text: m.label,
            on: { click: () => { this.viz.setMode(m.id); this._renderVizMenu(); } },
        })));
        const parts = [h('b', { text: '시각화' }), modes];
        if (IS_IOS) {
            const chk = h('input', { type: 'checkbox', checked: this.viz.iosLive });
            chk.addEventListener('change', () => this._setIosLive(chk.checked));
            parts.push(h('label', { class: 'check viz-ios' }, chk,
                h('span', { text: ' 음악에 맞춰 움직이기 (켜면 화면을 끄거나 다른 앱으로 갈 때 소리가 끊길 수 있음)' })));
        }
        clear(this.vizMenu).append(...parts);
    }

    /** 아이폰·아이패드에서 분석 켜기/끄기. 바꾸면 지금 방송을 새로 연다 (끌어간 소리는 되돌릴 수 없어서) */
    _setIosLive(on) {
        this.viz.setIosLive(on);
        if (on) this.viz.prime(); // 누른 그 순간에
        const pb = this.pb;
        if (pb && pb.visualizer) this.start(pb, null, { auto: true });
        toast(on ? '음악에 맞춘 시각화를 켰습니다. 백그라운드에서는 소리가 끊길 수 있습니다.' : '백그라운드 재생을 우선합니다 (시각화는 기본 움직임).');
    }

    // ------------------------------------------------------------------
    // 잠금 화면·제어 센터 (Media Session)
    // ------------------------------------------------------------------
    _setupMediaSession() {
        const ms = navigator.mediaSession;
        if (!ms) return;
        const on = (action, fn) => { try { ms.setActionHandler(action, fn); } catch (e) { /* 지원 안 하는 동작 */ } };
        on('play', () => { if (this.pb) this.video.play().catch(() => {}); });
        on('pause', () => { if (this.pb) this.video.pause(); });
        on('stop', () => this.stop());
        // 라이브(라디오·IPTV)는 이전/다음 방송, VOD는 10초 뒤로 / 30초 앞으로
        on('previoustrack', () => {
            if (this.pb && this.pb.live) this.switchChannel(-1);
            else if (this.pb && this.pb.queue) this.musicStep(-1);
            else this.seekBy(-10);
        });
        on('nexttrack', () => {
            if (this.pb && this.pb.live) this.switchChannel(1);
            else if (this.pb && this.pb.queue) this.musicStep(1);
            else if (this.shuffle) this.shuffleNext();
            else this.seekBy(30);
        });
        on('seekbackward', () => this.seekBy(-10));
        // Chrome 도구막대 미디어 조작의 PIP 버튼·탭 전환 자동 PIP -> 우리 방식으로 (라디오는 그림 창)
        // Chrome: 재생 중에 다른 탭으로 가면 자동으로 PiP (사이트 설정의 "자동 PIP"가 허용일 때).
        // 도구막대 미디어 조작의 PIP 버튼도 여기로 온다. 이미 떠 있으면 그대로 (닫지 않게 toggle이 아님)
        on('enterpictureinpicture', () => this.enterPip());
        on('seekforward', () => this.seekBy(30));
    }

    /** 지금 재생 정보(제목, 곡, 표지)를 잠금 화면에 */
    _mediaMeta() {
        const ms = navigator.mediaSession, pb = this.pb;
        if (!ms || !pb || typeof MediaMetadata === 'undefined') return;
        const sub = String(this.subEl.textContent || pb.subtitle || '').replace(/^♪\s*/, '');
        const key = `${pb.title}|${sub}|${pb.poster || ''}`;
        if (this._metaKey === key) return;
        this._metaKey = key;
        try {
            ms.metadata = new MediaMetadata({
                title: pb.audioOnly && sub ? sub : (pb.title || ''),
                artist: pb.audioOnly && sub ? (pb.title || '') : sub,
                album: pb.provider ? pb.provider.name || '' : '',
                artwork: pb.poster ? [{ src: new URL(pb.poster, location.href).href, sizes: '600x600' }] : [],
            });
        } catch (e) { /* 오래된 브라우저 */ }
    }

    toggleLp() {
        if (!this.pb || !this.pb.visualizer) return;
        this.viz.setNoise(!this.viz.lp.on);
        this._syncLp(this.viz.lp.on);
        this._wakeUi();
    }

    /** LP 버튼 상태와 강도 칸. showMenu면 강도 칸을 띄우고 8초 뒤 숨긴다 */
    _syncLp(showMenu) {
        const { on, level } = this.viz.lp;
        this.lpBtn.classList.toggle('on', on);
        this.lpRange.value = String(level);
        this.lpVal.textContent = `${level}%`;
        clearTimeout(this._lpTimer);
        this.lpMenu.classList.toggle('hidden', !(showMenu && on));
        if (showMenu && on) this._lpTimer = setTimeout(() => this.lpMenu.classList.add('hidden'), 8000);
    }

    toggleFullscreen() {
        if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
        else if (this.root.requestFullscreen) this.root.requestFullscreen().catch(() => {});
        else if (this.video.webkitEnterFullscreen) this.video.webkitEnterFullscreen(); // iOS
    }

    _setMiniArt(url) {
        this.miniArt.style.backgroundImage = url ? `url("${url}")` : '';
        this.miniArt.classList.toggle('has-img', !!url);
    }

    _pipElement() {
        if (this.docPip) return this.video;
        return document.pictureInPictureElement
            || [this.video, this.pipArt && this.pipArt.video].find((v) => v && v.webkitPresentationMode === 'picture-in-picture');
    }

    async togglePip() {
        const cur = this._pipElement();
        if (!cur) return this.enterPip();
        if (this.docPip) return this._closeDocPip(true);
        try {
            if (document.pictureInPictureElement) await document.exitPictureInPicture();
            else cur.webkitSetPresentationMode('inline');
        } catch (e) { /* 이미 닫힘 */ }
    }

    /** PiP 열기 (이미 떠 있으면 그대로). 누른 그 순간(또는 Chrome 자동 PiP 처리기 안)에 불러야 한다 */
    async enterPip() {
        if (!this.pb || this._pipElement()) return;
        try {
            // 라디오처럼 소리만 있으면 영상 대신 앨범 표지·시각화를 그린 창으로 (pipart.js). 안 되면 원래대로
            // (소리만 있는 원래 <video>는 Chrome·Safari 모두 "영상 트랙 없음"으로 거절하므로 그림 창이 안 되면 거기서 끝)
            if (this.pb && this.pb.audioOnly && PipArt.supported()) return void await this._openPipArt();
            // Chrome·Edge(PC): 창 안에 영상과 함께 오른쪽 위 "소스 · 제목"을 넣을 수 있는 Document PiP. 안 되면 기본 PiP
            if (!this.pb.audioOnly && window.documentPictureInPicture && await this._openDocPip()) return;
            await requestPip(this.video);
        } catch (e) {
            // 아이폰·아이패드의 "홈 화면에 추가"한 앱: iOS가 화면 속 화면을 막는다 (Safari 탭에서는 같은 영상도 된다,
            // WebKit 버그 303885). document.pictureInPictureEnabled는 true라 미리 알 수 없어서 거절된 뒤에 안내한다.
            // (Plex로 바꿔도 똑같이 거절되므로 아래 드라이브 -> Plex 바꾸기도 하지 않는다)
            if (IS_IOS && isStandaloneApp() && e && e.name === 'NotSupportedError') {
                toast('아이폰·아이패드의 홈 화면 앱에서는 iOS가 화면 속 화면을 막습니다. 화면 속 화면이 필요하면 Safari에서 이 주소를 열어 주세요.', 'error', 9000);
                return;
            }
            // 구글 드라이브 직접 재생(서비스 워커로 받는 영상)은 아이패드·아이폰 Safari가 화면 속 화면을 거절한다 ->
            // 보던 자리에서 Plex로 바꾸고 다시 누르게 한다 (브라우저가 누른 그 순간에만 화면 속 화면을 열어 줘서 자동으로는 못 함)
            const pb = this.pb;
            if (pb && pb.cloud && pb.fallback) {
                console.warn('[Player] 구글 드라이브 직접 재생의 화면 속 화면 실패 -> Plex로:', e);
                try {
                    const next = await pb.fallback(this._pos());
                    if (next && this.pb === pb) {
                        next.startTime = this._pos();
                        await this.start(next, null, { auto: true });
                        toast('구글 드라이브 직접 재생은 이 브라우저에서 화면 속 화면이 안 돼 보던 자리에서 Plex로 바꿨습니다. 화면 속 화면 단추를 다시 눌러 주세요.', 'info', 8000);
                        return;
                    }
                } catch (err) { console.warn('[Player] Plex로 바꾸기 실패:', err); }
            }
            // 아이폰·아이패드: 라이브 MPEG-TS(멀티캐스트·일부 IPTV)는 mpegts.js가 ManagedMediaSource로 여는데, Safari는
            // 이렇게 연 영상의 화면 속 화면을 거절한다 (HLS는 Safari가 직접 열어 되지만 TS는 Safari가 직접 못 연다)
            if (IS_IOS && (this.mpegts || this.dash)) {
                toast(`이 방송(${this.mpegts ? 'MPEG-TS' : 'DASH'})은 아이폰·아이패드에서 화면 속 화면이 되지 않습니다.`, 'error', 6000);
                return;
            }
            toast(`이 브라우저는 화면 속 화면을 지원하지 않습니다. (${e.name || ''} ${e.message || e})`, 'error', 6000);
        }
    }

    // ------------------------------------------------------------------
    // Document PiP: <video>를 작은 창으로 옮기고 그 위에 소스·제목을 띄운다. 창을 닫거나 "탭으로 돌아가기"를 누르면
    // <video>를 원래 자리로 돌려놓는다 (옮겨도 재생은 끊기지 않는다). 조작은 그 창의 기본 영상 조작 막대로.
    // ------------------------------------------------------------------
    async _openDocPip() {
        const v = this.video;
        const vw = v.videoWidth || 16, vh = v.videoHeight || 9;
        const width = Math.min(720, Math.max(360, Math.round(window.innerWidth * 0.35)));
        let win;
        try {
            win = await window.documentPictureInPicture.requestWindow({ width, height: Math.round((width * vh) / vw) });
        } catch (e) {
            console.warn('[Player] Document PiP 실패, 기본 PiP로:', e);
            return false;
        }
        const d = win.document;
        // 스타일을 그대로: 규칙을 글자로 옮긴다 (링크를 복사하면 새 창에서 안 읽히는 경우가 있다). 다른 도메인 CSS는 주소로
        for (const sheet of document.styleSheets) {
            try {
                const st = d.createElement('style');
                st.textContent = [...sheet.cssRules].map((r) => r.cssText).join('\n');
                d.head.appendChild(st);
            } catch (e) {
                if (!sheet.href) continue;
                const link = d.createElement('link');
                link.rel = 'stylesheet';
                link.href = sheet.href;
                d.head.appendChild(link);
            }
        }
        for (const k of ['theme', 'accent']) if (document.documentElement.dataset[k]) d.documentElement.dataset[k] = document.documentElement.dataset[k];
        d.title = (this.pb && this.pb.title) || 'YMPlayer';
        d.body.className = 'docpip';
        d.body.dataset.cueSize = document.body.dataset.cueSize || 'm';
        this.pipSrcEl = d.createElement('span');
        this.pipSrcEl.className = 'docpip-src';
        this.pipTitleEl = d.createElement('span');
        this.pipTitleEl.className = 'docpip-title';
        const label = d.createElement('div');
        label.className = 'docpip-label';
        label.append(this.pipSrcEl, this.pipTitleEl);
        const wrap = d.createElement('div');
        wrap.className = 'docpip-wrap';
        d.body.appendChild(wrap);
        v.controls = true;
        wrap.append(v, label);
        this.docPip = win;
        this._syncPipLabel();
        win.addEventListener('pagehide', () => { if (this.docPip === win) this._closeDocPip(true); });
        this._onPipEnter();
        return true;
    }

    /** Document PiP 창을 닫고 <video>를 이 창으로 (fromUser: 사용자가 창을 닫았으면 그다음 처리도 - _onPipLeave) */
    _closeDocPip(fromUser = false) {
        const win = this.docPip;
        if (!win) return;
        this.docPip = null;
        this.video.controls = false;
        if (this.video.ownerDocument !== document) this.miniSlot.appendChild(this.video);
        try { win.close(); } catch (e) { /* 이미 닫힘 */ }
        if (fromUser) this._onPipLeave();
    }

    /** PiP 창 오른쪽 위: "PLEX" + 제목 (채널을 바꾸면 같이) */
    /** 지금 실제로 재생 중인 소스 종류. Plex에서 눌렀어도 텔레그램 사본으로 틀고 있으면 telegram (pb.sourceKind) */
    _sourceKind() {
        if (this.pb && this.pb.sourceKind) return this.pb.sourceKind;
        const provider = this.ref && registry.byId(this.ref.pid);
        return provider ? provider.kind : '';
    }

    _syncPipLabel() {
        if (!this.docPip || !this.pipSrcEl) return;
        const pb = this.pb || {};
        const provider = this.ref && registry.byId(this.ref.pid);
        const kind = this._sourceKind();
        this.pipSrcEl.textContent = kind ? (SOURCE_LABEL[kind] || (provider && provider.name) || '') : '';
        this.pipTitleEl.textContent = [pb.title, pb.live ? '' : pb.subtitle].filter(Boolean).join(' · ');
        this.docPip.document.title = pb.title || 'YMPlayer';
    }

    /** 라디오 그림 PiP 창 열기. 실패하면 이유를 화면에 알리고 false (원래 방식으로) */
    async _openPipArt(swap = false) {
        this.pipArt = this.pipArt || new PipArt(this);
        if (this.pipArt.active) return true;
        this._pipSwap = true;
        try {
            await this.pipArt.open();
            return true;
        } catch (e) {
            console.warn('[Player] 그림 PiP 실패:', e);
            toast(`앨범 표지 PiP를 열지 못했습니다${swap ? '' : '. 잠시 뒤 다시 눌러 주세요'}: ${e.name || ''} ${e.message || e}`, 'error', 8000);
            return false;
        } finally {
            setTimeout(() => { this._pipSwap = false; }, 500);
        }
    }

    /**
     * 화면 속 화면으로 바뀌면: 큰 재생 화면은 접어서 아래 작은 막대(제목·재생/정지·크게 보기)만 남기고 홈으로 간다.
     * <video>를 다른 곳으로 옮기면 브라우저가 화면 속 화면 창을 닫아 버려서, 영상은 제자리에 둔 채 화면만 숨긴다.
     */
    _onPipEnter() {
        if (!this.pb) return;
        if (!this.inPip) {
            // 다른 탭·앱으로 나가서 자동으로 뜬 PiP면 돌아왔을 때 원래 화면(큰 화면/작게 보기)으로 되돌린다
            this._pipAuto = document.hidden;
            this._pipWasMini = this.minimized;
        }
        this.inPip = true;
        this._lockQuality(true);
        if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
        this.minimize();
        this.mini.classList.add('pip');
        // 직접 PiP를 열었으면 홈으로 (둘러보기 좋게). 자동 PiP는 보던 화면 그대로
        if (!this._pipAuto && !this._pipKeepPage && !location.hash.startsWith('#/home')) location.hash = '#/home';
        this._pipKeepPage = false;
    }

    /** 화면 속 화면 창을 닫았거나(일시정지됨) "탭으로 돌아가기"를 눌렀을 때 */
    _onPipLeave() {
        if (!this.inPip) return; // 크게 보기/재생 종료로 우리가 닫은 경우
        this.inPip = false;
        this._lockQuality(false);
        this.mini.classList.remove('pip');
        if (!this.pb) return;
        if (this.video.paused) this.minimize();                 // 창을 닫음 -> 작은 막대에서 이어서
        else if (this._pipAuto && this._pipWasMini) this.minimize(); // 자동 PiP였고 작게 보던 중이었으면 그대로
        else this.expand();                                     // 탭으로 돌아가기 -> 큰 화면으로
        this._pipAuto = false;
    }

    /**
     * 화면 속 화면 창은 영상 해상도가 바뀔 때마다 브라우저가 창 크기를 다시 맞춘다. IPTV(HLS 라이브)는 화질이
     * 몇 초마다 자동으로 오르내려서, 사용자가 창 크기를 바꿔도 곧 되돌아가 크기를 못 바꾸는 것처럼 보였다.
     * 화면 속 화면 동안은 지금 화질로 고정하고, 나오면 다시 자동으로.
     */
    _lockQuality(on) {
        const hls = this.hls;
        if (!hls || !hls.levels || hls.levels.length < 2) return;
        if (on) {
            const cur = hls.currentLevel >= 0 ? hls.currentLevel : hls.levels.length - 1;
            if (hls.loadLevel !== cur || hls.autoLevelEnabled) hls.loadLevel = cur;
        } else {
            hls.loadLevel = -1;
        }
    }

    // ------------------------------------------------------------------
    // 이전 화 / 다음 화 (pb.getPrev / pb.getNext -> {pid, id, title})
    // ------------------------------------------------------------------
    _stepKind(pb) {
        if (!pb) return '';
        if (pb.live) return pb.playlist && pb.playlist.length > 1 ? 'channel' : '';
        if (pb.queue && pb.queue.length) return 'music';
        return 'episode';
    }

    _syncStepBtns(pb) {
        const kind = this._stepKind(pb);
        const ep = kind === 'episode';
        const prev = kind === 'channel' || kind === 'music' || (ep && !!pb.getPrev);
        const next = kind === 'channel' || kind === 'music' || (ep && !!pb.getNext);
        this.root.classList.toggle('has-prev', ep && !!pb.getPrev);
        this.root.classList.toggle('has-next', ep && !!pb.getNext);
        this.mini.classList.toggle('has-prev', prev);
        this.mini.classList.toggle('has-next', next);
    }

    /** 작은 막대의 이전/다음: 라이브는 채널, 곡 목록은 곡, 그 밖에는 회차 */
    step(dir) {
        const kind = this._stepKind(this.pb);
        if (kind === 'channel') return this.switchChannel(dir);
        if (kind === 'music') return this.musicStep(dir);
        if (kind === 'episode') return this.stepEpisode(dir);
        return undefined;
    }

    async stepEpisode(dir) {
        const pb = this.pb;
        const get = pb && !pb.live && (dir < 0 ? pb.getPrev : pb.getNext);
        if (!get) return;
        let target = null;
        try { target = await get(); } catch (e) { target = null; }
        if (this.pb !== pb) return;
        const provider = target && registry.byId(target.pid);
        if (!provider) { toast(dir < 0 ? '이전 화가 없습니다.' : '다음 화가 없습니다.'); return; }
        toast(`${dir < 0 ? '이전 화' : '다음 화'}: ${target.title}`);
        // auto: 이어지는 재생처럼 (어디서 틀지 다시 묻지 않음). 본 위치가 있으면 거기서 이어 본다
        this.playItem(provider, target.id, { auto: true, shuffle: !!this.shuffle });
    }

    switchChannel(offset) {
        const pb = this.pb;
        if (!pb || !pb.live || !pb.playlist || !pb.playlist.length) return;
        const list = pb.playlist;
        const cur = list.findIndex((x) => x.channel.id === pb.channel.id);
        // 이 서버로 못 트는 채널(티빙 편성표·DRM)은 건너뛴다 (채널을 넘길 때마다 새 탭이 뜨지 않게)
        let next = null;
        for (let i = 1; i <= list.length; i++) {
            const c = list[(cur + offset * i + list.length * i) % list.length];
            if (!(c.channel.web_only || (c.channel.drm && c.channel.web_url))) { next = c; break; }
        }
        if (!next) return;
        this.playChannel(next.provider, next.channel, list);
    }

    /** 채널을 그 서비스의 사이트(웨이브)에서 연다 */
    _openWeb(channel) {
        if (channel && channel.web_url) window.open(channel.web_url, '_blank', 'noopener');
    }

    /** 녹화 단추: 관리자 + IPTV 채널일 때만. 이 채널을 녹화 중이면 빨갛게 */
    _syncRec(pb) {
        const ok = !!(pb && pb.live && pb.channel && pb.provider && pb.provider.kind === 'iptv' && canRecord()
            && !pb.channel.drm && !pb.channel.web_only);
        this.recBtn.classList.toggle('hidden', !ok);
        this.recBtn.classList.remove('on');
        if (!ok) return;
        loadDvr().then(() => {
            if (this.pb === pb) this.recBtn.classList.toggle('on', !!recordingOf(pb.provider, pb.channel));
        }).catch(() => {});
    }

    /** [녹화] - 지금 방송으로 녹화 창 (지금 녹화 / 녹화 중이면 처음부터 보기·멈추기 / 매회 녹화) */
    async recMenu() {
        const pb = this.pb;
        if (!pb || !pb.live || !pb.channel || this.recBtn.classList.contains('hidden')) return;
        const now = Date.now() / 1000;
        const { cur } = pb.provider.nowNext ? pb.provider.nowNext(pb.channel) : {};
        const dlg = await programDialog(pb.provider, pb.channel, cur || [now - 1, 0, pb.channel.name, ''], null);
        // 창이 닫히면 단추 색을 다시
        const obs = new MutationObserver(() => { if (!dlg.el.isConnected) { obs.disconnect(); this._syncRec(this.pb); } });
        obs.observe(document.body, { childList: true });
    }

    playChannel(provider, channel, playlist) {
        // DRM(복제 방지)이 걸려 이 서버로는 못 트는 채널(웨이브) - 재생기를 열지 않고 웨이브 사이트로
        if (channel && channel.drm && channel.web_url) {
            this._openWeb(channel);
            toast(`${channel.name}: DRM(복제 방지)이 걸린 채널이라 웨이브에서 엽니다.`, 'info', 5000);
            return Promise.resolve();
        }
        // 편성표만 보여 주는 채널(티빙) - 그 서비스의 사이트에서 (이용권대로)
        if (channel && channel.web_only && channel.web_url) {
            this._openWeb(channel);
            toast(`${channel.name}: ${channel.group || '티빙'}에서 엽니다.`, 'info', 4000);
            return Promise.resolve();
        }
        this.prepSeq++; // 준비 중이던 다른 영상은 버린다
        this._setShuffle(null);
        if (provider.kind === 'radio' || provider.kind === 'kradio') this.viz.prime(); // 누른 그 순간에 (브라우저 소리 허용 조건)
        this.ref = { type: 'channel', pid: provider.id, cid: String(channel.id) };
        return this.start(provider.getPlayback(channel), playlist);
    }

    async playItem(provider, id, opts) {
        // 직접 고른 영상이면 랜덤 재생을 끝낸다 (랜덤으로 뽑은 것/이어지는 조각은 opts.shuffle)
        if (!(opts && opts.shuffle)) this._setShuffle(null);
        // 재생기가 아니라 소스가 직접 여는 항목 (텔레그램 웹툰 -> 웹툰 보기)
        if (provider.openItem && await provider.openItem(id, opts || {})) return;
        // 재생 전에 물어볼 게 있으면 (텔레그램 나눠진 파일의 두 번째 이후 조각 등) 먼저 묻는다
        if (provider.confirmPlay) {
            // 재생할 곳 찾기(텔레그램·드라이브 등)는 몇 초 걸릴 수 있다 - 그동안 같은 것을 또 누르면 무시하고(창이 겹치지 않게),
            // 잠깐 넘으면 "찾는 중" 안내를 띄운다 (아무 반응이 없어 여러 번 누르지 않게)
            const key = `${provider.id}/${id}`;
            if (this._asking === key) return;
            this._asking = key;
            const ask = ++this.prepSeq;
            let note = null;
            const timer = setTimeout(() => { note = toast('재생 준비 중… (같은 영상이 있는 곳을 찾는 중)', 'info', 8000); }, 400);
            const asked = () => { clearTimeout(timer); if (note) note.close(); };   // 고르기 창이 뜨면 안내는 닫는다
            document.addEventListener('yp-ask-open', asked, { once: true });
            try {
                id = await provider.confirmPlay(id, opts || {});
            } finally {
                document.removeEventListener('yp-ask-open', asked);
                asked();
                if (this._asking === key) this._asking = null;
            }
            if (id == null || ask !== this.prepSeq) return;
        }
        this.ref = { type: 'item', pid: provider.id, id };
        // 누르자마자 재생 화면부터 띄운다. 준비(서버의 형식 확인, Plex 메타데이터 등)가 몇 초 걸려도
        // 아무 반응 없이 멈칫한 것처럼 보이지 않게.
        const seq = ++this.prepSeq;
        this._preparing();
        try {
            const pb = await provider.getPlayback(id, opts);
            if (seq !== this.prepSeq) return;
            await this.start(pb);
        } catch (e) {
            if (seq !== this.prepSeq) return;
            toast(`재생 준비 실패: ${e.message}`, 'error');
            this.stop();
        }
    }

    /**
     * 랜덤 재생: pick(exclude)가 돌려주는 영상({pid, id, title})을 틀고, 끝나면 또 하나를 뽑아 계속 튼다.
     * exclude는 이번 랜덤 재생에서 이미 튼 항목들 ("pid/id") - 연달아 같은 게 안 나오게.
     * 다른 영상/채널을 직접 고르거나 재생을 끝내면 멈춘다.
     */
    playRandom(pick, label = '') {
        const sh = { pick, label, played: [] };
        this._setShuffle(sh);
        return this._playShuffle(sh);
    }

    // ------------------------------------------------------------------
    // 음악: 곡 목록(pb.queue = [{pid, id, title}], pb.queueIndex)을 섞어 듣기·반복
    // ------------------------------------------------------------------
    toggleMusicShuffle() {
        this.music.shuffle = !this.music.shuffle;
        this.music.played = this.pb && this.pb.queue ? [this.pb.queue[this.pb.queueIndex || 0].id] : [];
        storeSet(MUSIC_SHUFFLE_KEY, this.music.shuffle);
        this._syncMusicBtns();
        toast(this.music.shuffle ? '섞어 듣기 켬' : '섞어 듣기 끔');
    }

    cycleMusicRepeat() {
        const order = ['off', 'all', 'one'];
        this.music.repeat = order[(order.indexOf(this.music.repeat) + 1) % order.length];
        storeSet(MUSIC_REPEAT_KEY, this.music.repeat);
        this._syncMusicBtns();
        toast({ off: '반복 안 함', all: '전체 반복', one: '한 곡 반복' }[this.music.repeat]);
    }

    _syncMusicBtns() {
        if (!this.mShuffleBtn) return;
        this.mShuffleBtn.classList.toggle('on', this.music.shuffle);
        this.mRepeatBtn.classList.toggle('on', this.music.repeat !== 'off');
        this.mRepeatBtn.classList.toggle('repeat-one', this.music.repeat === 'one');
        this.mRepeatBtn.title = { off: '반복: 안 함', all: '반복: 전체', one: '반복: 한 곡' }[this.music.repeat];
    }

    /** 이전/다음 곡 단추·잠금 화면 (한 곡 반복이어도 단추로는 다른 곡으로). 이전은 3초 넘게 들었으면 그 곡 처음으로 */
    musicStep(dir) {
        const pb = this.pb;
        if (!pb || !pb.queue) return;
        if (dir < 0 && (this.video.currentTime || 0) > 3) { this.seekTo(0); return; }
        this._musicNext(pb, dir, false);
    }

    /** 다음에 틀 곡의 번호 (없으면 -1). 섞어 듣기는 이번 목록에서 아직 안 들은 곡 중 아무거나 */
    musicPick(pb, dir, auto) {
        const q = pb.queue, n = q.length, cur = Math.max(0, pb.queueIndex || 0);
        const sig = q.map((x) => x.id).join('|');
        if (this.music.sig !== sig) this.music = { ...this.music, sig, played: [] };
        if (!this.music.played.includes(q[cur].id)) this.music.played.push(q[cur].id);
        if (auto && this.music.repeat === 'one') return cur;
        if (this.music.shuffle && n > 1) {
            let left = q.map((x, i) => i).filter((i) => !this.music.played.includes(q[i].id));
            if (!left.length) {
                if (this.music.repeat !== 'all' && auto) return -1;
                this.music.played = [q[cur].id];
                left = q.map((x, i) => i).filter((i) => i !== cur);
            }
            return left[Math.floor(Math.random() * left.length)];
        }
        const next = cur + dir;
        if (next >= 0 && next < n) return next;
        if (this.music.repeat === 'all' || !auto) return (next + n) % n;
        return -1;
    }

    async _musicNext(pb, dir, auto) {
        const i = this.musicPick(pb, dir, auto);
        if (i < 0 || this.pb !== pb) return;
        if (i === (pb.queueIndex || 0) && auto) {   // 한 곡 반복
            this.seekTo(0);
            this.video.play().catch(() => {});
            return;
        }
        const next = pb.queue[i];
        const provider = registry.byId(next.pid);
        if (!provider) return;
        if (auto) toast(`다음: ${next.title}`);
        this.playItem(provider, next.id, { fromStart: true, auto: true, queue: pb.queue });
    }

    shuffleNext() {
        if (this.shuffle) this._playShuffle(this.shuffle);
    }

    _setShuffle(sh) {
        this.shuffle = sh;
        this.root.classList.toggle('is-shuffle', !!sh);
    }

    async _playShuffle(sh) {
        const ask = ++this.prepSeq;
        let next;
        try {
            next = await sh.pick(new Set(sh.played));
        } catch (e) {
            if (this.shuffle === sh && ask === this.prepSeq) toast(`랜덤 재생 실패: ${e.message}`, 'error');
            return;
        }
        if (this.shuffle !== sh || ask !== this.prepSeq) return;
        if (!next) {
            toast(sh.played.length ? '더 틀 영상이 없습니다.' : '랜덤으로 틀 영상이 없습니다.');
            this._setShuffle(null);
            return;
        }
        const key = `${next.pid}/${next.id}`;
        sh.played = [...sh.played.filter((x) => x !== key), key].slice(-40);
        const provider = registry.byId(next.pid);
        if (!provider) return;
        toast(`랜덤${sh.label ? ` (${sh.label})` : ''}: ${next.title}`);
        return this.playItem(provider, next.id, { auto: true, shuffle: true });
    }

    // ------------------------------------------------------------------
    // 새로고침해도 이어 보기 (화면 속 화면으로 보던 중일 때만)
    // 새로고침하면 페이지의 <video>와 화면 속 화면 창은 브라우저가 반드시 닫는다. 그래서 닫히기 직전에 무엇을 어디까지
    // 봤는지 적어 두고, 다시 열리면 그 자리부터 작은 막대로 이어 틀고, 화면 어디든 한 번 누르면 화면 속 화면으로 되돌린다
    // (브라우저는 사용자가 누른 순간에만 화면 속 화면을 열어 준다).
    // ------------------------------------------------------------------
    _saveForReload() {
        if (!this.pb || !this.ref || !this.inPip) return;
        const pos = this.pb.live ? 0 : this._pos();
        try {
            sessionStorage.setItem(RESUME_KEY, JSON.stringify({ ref: this.ref, pos, playing: !this.video.paused, at: Date.now() }));
        } catch (e) { /* 저장소를 못 쓰는 브라우저 */ }
    }

    async resumeAfterReload() {
        let s = null;
        try {
            s = JSON.parse(sessionStorage.getItem(RESUME_KEY) || 'null');
            sessionStorage.removeItem(RESUME_KEY);
        } catch (e) { return; }
        if (!s || !s.ref || Date.now() - s.at > RESUME_MAX_MS || this.pb) return;
        const provider = registry.byId(s.ref.pid);
        if (!provider) return;
        this._resuming = true;
        try {
            if (s.ref.type === 'item') {
                await this.playItem(provider, s.ref.id, { auto: true, startAt: s.pos > 5 ? s.pos : null });
            } else {
                const list = provider.loadChannels ? await provider.loadChannels() : (provider.channels || provider.stations || []);
                const ch = (list || []).find((c) => String(c.id) === s.ref.cid);
                if (!ch) throw new Error('채널을 찾지 못했습니다');
                await this.playChannel(provider, ch, null);
            }
        } catch (e) {
            console.warn('[Player] 새로고침 뒤 이어 틀기 실패:', e);
            this._resuming = false;
            return;
        }
        this._resuming = false;
        if (!this.pb) return;
        if (!s.playing) { this.video.pause(); return; }
        toast('새로고침 전에 보던 것을 이어서 틉니다. 화면을 한 번 누르면 화면 속 화면으로 돌아갑니다.', 'info', 7000);
        // 다음에 누르는 순간(사용자 동작) 화면 속 화면으로. 소리 자동 재생이 막혔으면 그때 재생도
        const back = (e) => {
            if (e && e.target && e.target.closest && e.target.closest('.mini')) return;   // 작은 막대의 버튼(크게 보기 등)은 그 버튼대로
            if (this.video.readyState < 1) return;   // 영상 정보가 오기 전엔 화면 속 화면을 못 연다 - 다음 누름에
            document.removeEventListener('pointerdown', back, true);
            document.removeEventListener('keydown', back, true);
            if (!this.pb || this.inPip || !this.minimized) return;
            if (this.video.paused) this.video.play().catch(() => {});
            this._pipKeepPage = true;   // 누른 화면(링크 등)을 그대로 두고 홈으로 옮기지 않는다
            this.enterPip();
        };
        document.addEventListener('pointerdown', back, true);
        document.addEventListener('keydown', back, true);
    }

    /** 지금 보던 것을 정리하고 빈 재생 화면에 "재생 준비 중"을 띄운다 */
    _preparing() {
        this._finishCurrent();
        this.token++;
        this._destroyEngines();
        try { this.video.pause(); } catch (e) { /* 이미 정지 */ }
        this.video.removeAttribute('src');
        this.video.load();
        this._applyTrack(null);
        this.pb = null;
        this.titleEl.textContent = '';
        this.subEl.textContent = '';
        this.engineEl.textContent = '';
        this.subMenu.classList.add('hidden');
        this.optMenu.classList.add('hidden');
        this.rateMenu.classList.add('hidden');
        this.outMenu.classList.add('hidden');
        this.posterEl.classList.add('hidden');
        this.liveBadge.classList.add('hidden');
        this.root.classList.remove('is-live', 'is-audio', 'is-radio', 'is-music');
        this.viz.show(false);
        this.curEl.textContent = fmtClock(0);
        this.durEl.textContent = fmtClock(0);
        this.playedEl.style.width = '0';
        this.bufEl.style.width = '0';
        if (!this.inPip && !this._resuming) this.expand();
        this._showMsg('재생 준비 중...', { spinner: true });
    }

    toggleFav() {
        const pb = this.pb;
        if (!pb || !pb.channel) return;
        const on = toggleFavorite(pb.channel);
        toast(on ? '즐겨찾기에 추가했습니다.' : '즐겨찾기에서 뺐습니다.');
        this._syncFav();
    }

    _syncFav() {
        const on = this.pb && this.pb.channel && isFavorite(this.pb.channel);
        this.favBtn.firstChild.className = on ? 'fa-solid fa-star' : 'fa-regular fa-star';
        this.favBtn.classList.toggle('on', !!on);
    }

    // ------------------------------------------------------------------
    // 화면 갱신
    // ------------------------------------------------------------------
    _duration() {
        // 서버 변환 스트림은 <video>가 아는 길이가 일부뿐이라 원래 길이를 쓴다
        if (this.pb && this.pb.timeOffset !== undefined && this.pb.durationHint) return this.pb.durationHint;
        const d = this.video.duration;
        if (isFinite(d) && d > 0) return d;
        return (this.pb && this.pb.durationHint) || 0;
    }

    _onTime() {
        const v = this.video;
        if (!this.pb) return;
        if (this.recoverCount && v.currentTime - (this.playingSince || 0) > AUTO_RECOVER_RESET_SEC) this.recoverCount = 0;
        const pos = this._pos();
        if (!this.dragging && this._pendingSeek == null) {
            const d = this._duration();
            this.curEl.textContent = fmtClock(pos);
            this.durEl.textContent = fmtClock(d);
            this.playedEl.style.width = d ? `${(pos / d) * 100}%` : '0';
        }
        if (this.pb.onProgress && !v.paused && Math.abs(pos - this.lastReport) >= PROGRESS_EVERY_SEC) {
            this.lastReport = pos;
            this.pb.onProgress('playing', pos);
        }
        // 끝나기 조금 전에 다음 회차/조각을 서버가 미리 준비하게 (형식 확인 + 앞부분 받기) -> 넘어갈 때 바로 시작
        const pbNow = this.pb;
        if (pbNow.prepareNext && !pbNow._nextPrepared && !pbNow.live && !v.paused && !dataSaver()) {   // (데이터 절약이면 미리 받지 않음)
            const d = this._duration();
            if (d > 0 && d - pos <= PREPARE_NEXT_SEC) {
                pbNow._nextPrepared = true;
                Promise.resolve().then(() => pbNow.prepareNext()).catch(() => {});
            }
        }
    }

    _previewSeek(ratio) {
        const d = this._duration();
        this.playedEl.style.width = `${ratio * 100}%`;
        this.curEl.textContent = fmtClock(ratio * d);
    }

    _renderBuffered() {
        const v = this.video, d = this._duration();
        if (!d || !v.buffered.length) return;
        const off = (this.pb && this.pb.timeOffset) || 0;
        this.bufEl.style.width = `${Math.min(100, ((off + v.buffered.end(v.buffered.length - 1)) / d) * 100)}%`;
    }

    async _onEnded() {
        const pb = this.pb;
        if (!pb || pb.live) return;
        // 녹화 중인 것(타임시프트): 받은 데까지 다 봤으면 그 뒤로 더 받은 데까지 다시 불러 이어 본다
        if (pb.extend) {
            this._spinner(true);
            const next = await pb.extend(this._duration()).catch(() => null);
            if (this.pb !== pb) return;
            this._spinner(false);
            if (next) return this.start(next, null, { auto: true, quiet: true });
            return;
        }
        if (pb.onProgress) pb.onProgress('stopped', this._duration());
        // 음악(곡 목록): 한 곡 반복 / 섞어 듣기 / 다음 곡 (전체 반복이면 처음으로)
        if (pb.queue && pb.queue.length) return this._musicNext(pb, 1, true);
        // 랜덤 재생 중이면 다음 화 대신 또 랜덤으로 (나눠 올린 파일의 다음 조각은 이어서)
        if (this.shuffle && !pb.nextIsPart) return this._playShuffle(this.shuffle);
        if (!pb.getNext) return;
        try {
            const next = await pb.getNext();
            if (!next || this.pb !== pb) return;
            const provider = registry.byId(next.pid);
            toast(`다음: ${next.title}`);
            this.playItem(provider, next.id, { fromStart: true, auto: true, shuffle: !!this.shuffle });
        } catch (e) { /* 다음 화가 없으면 그냥 끝 */ }
    }

    _syncPlayState() {
        const paused = this.video.paused;
        if (navigator.mediaSession) {
            try { navigator.mediaSession.playbackState = this.pb ? (paused ? 'paused' : 'playing') : 'none'; } catch (e) { /* 무시 */ }
        }
        this.viz.setPlaying(!paused && !!this.pb);
        if (this.pipArt) this.pipArt.syncPlaying(!paused);
        const cls = paused ? 'fa-solid fa-play' : 'fa-solid fa-pause';
        this.playBtn.firstChild.className = cls;
        this.miniPlayBtn.firstChild.className = cls;
        this.root.classList.toggle('paused', paused);
        if (paused && this.pb && this.pb.onProgress && !this.pb.live && this._pos() > 0) {
            this.pb.onProgress('paused', this._pos());
        }
        this._wakeUi();
    }

    _syncVolume() {
        this.viz.syncVolume();
        const v = this.video;
        storeSet('yp_volume', v.volume);
        if (!dlna.active()) storeSet('yp_muted', v.muted);   // (리시버로 보내는 동안 꺼 둔 소리는 기억하지 않음)
        this.volRange.value = String(v.muted ? 0 : v.volume);
        this.muteBtn.firstChild.className = v.muted || v.volume === 0 ? 'fa-solid fa-volume-xmark'
            : v.volume < 0.5 ? 'fa-solid fa-volume-low' : 'fa-solid fa-volume-high';
    }

    _showMsg(text, { spinner = false, error = false } = {}) {
        this.msgText.textContent = text;
        this.msgSpin.classList.toggle('hidden', !spinner);
        this.retryBtn.classList.toggle('hidden', !error);
        this.webBtn.classList.toggle('hidden', !(error && this.pb && this.pb.channel && this.pb.channel.web_url));
        this.msgEl.classList.toggle('error', error);
        this.msgEl.classList.remove('hidden', 'spin-only');
    }

    _hideMsg() { this.msgEl.classList.add('hidden'); this.msgEl.classList.remove('error'); }

    _spinner(on) {
        if (this.msgEl.classList.contains('error')) return;
        if (on) {
            this.msgText.textContent = '';
            this.msgSpin.classList.remove('hidden');
            this.retryBtn.classList.add('hidden');
            this.webBtn.classList.add('hidden');
            this.msgEl.classList.remove('hidden');
            this.msgEl.classList.add('spin-only');
        } else {
            this._hideMsg();
        }
    }

    _wakeUi() {
        this.root.classList.add('show-ui');
        clearTimeout(this.uiTimer);
        this.uiTimer = setTimeout(() => {
            if (!this.video.paused && this.drawer.classList.contains('hidden')
                && this.subMenu.classList.contains('hidden') && this.optMenu.classList.contains('hidden')
                && this.rateMenu.classList.contains('hidden') && this.outMenu.classList.contains('hidden') && !this.dragging) {
                this.root.classList.remove('show-ui');
            }
        }, UI_HIDE_MS);
    }

    showOsd() {
        const pb = this.pb;
        if (!pb || !pb.live || !pb.channel) return;
        const ch = pb.channel;
        const { cur, next, progress } = pb.provider.nowNext(ch);
        this.osd.logo.style.visibility = ch.logo ? 'visible' : 'hidden';
        if (ch.logo) this.osd.logo.src = ch.logo;
        this.osd.name.textContent = ch.chno ? `${ch.chno}  ${ch.name}` : ch.name;
        this.osd.group.textContent = ch.group || '';
        this.osd.prog.textContent = cur ? cur[2] : '편성표 정보 없음';
        this.osd.time.textContent = cur && cur[1] ? `${fmtHM(cur[0])} ~ ${fmtHM(cur[1])}` : '';
        this.osd.fill.style.width = `${progress * 100}%`;
        this.osd.next.textContent = next ? `다음  ${fmtHM(next[0])}  ${next[2]}` : '';
        this.osdEl.classList.remove('hidden');
        clearTimeout(this.osdTimer);
        this.osdTimer = setTimeout(() => this.osdEl.classList.add('hidden'), OSD_MS);
    }

    // 라이브 채널은 방송이 바뀌면 부제(지금 프로그램)도 바꿔준다
    _tickLive() {
        const pb = this.pb;
        if (!pb || !pb.live || !pb.channel) return;
        const { cur } = pb.provider.nowNext(pb.channel);
        const sub = cur ? cur[2] : (pb.channel.group || '');
        this.subEl.textContent = sub;
        this.miniSub.textContent = sub;
        // 라디오: 곡이 바뀌면 앨범 표지도
        if (pb.audioOnly && pb.provider.artFor) {
            const art = pb.provider.artFor(pb.channel);
            if (art && art !== pb.poster) {
                pb.poster = art;
                this.posterEl.style.backgroundImage = `url("${art}")`;
                this._setMiniArt(art);
            }
        }
        this._mediaMeta();
    }

    // ------------------------------------------------------------------
    // 자막
    // ------------------------------------------------------------------
    /** 외부 텍스트 자막을 <track>으로 붙인다 (null이면 떼기). 엔진과 상관없이 같은 <video>에 붙는다. */
    _applyTrack(track) {
        const v = this.video;
        if (this._innerSub) { this._innerSub.stop = true; this._innerSub = null; }
        v.querySelectorAll('track').forEach((t) => t.remove());
        if (!track) return;
        if (track.inner) { this._loadInnerTrack(track); return; }
        const el = h('track', { kind: 'subtitles', src: track.src, label: track.label, srclang: track.lang || 'und', default: true });
        el.addEventListener('load', () => { el.track.mode = 'showing'; });
        el.addEventListener('error', () => toast('자막 파일을 불러오지 못했습니다.', 'error'));
        v.appendChild(el);
        el.track.mode = 'showing';
    }

    /**
     * 영상 안 자막(소프트 자막): 서버가 영상을 끝까지 받으며 WebVTT로 뽑는 중이라 나온 것부터 차례로 붙인다.
     * track.src?since=글자수 -> {done, vtt, size, error}. 서버 변환 스트림은 요청 위치가 0초라 shift만큼 당긴다
     */
    _loadInnerTrack(track) {
        const v = this.video;
        const el = h('track', { kind: 'subtitles', label: track.label, srclang: track.lang || 'und', default: true });
        v.appendChild(el);
        el.track.mode = 'showing';
        const st = { stop: false, since: 0 };
        this._innerSub = st;
        const shift = track.shift || 0;
        let told = false;
        const tick = async () => {
            if (st.stop || !el.isConnected) return;
            let j;
            try {
                const res = await fetch(`${track.src}${track.src.includes('?') ? '&' : '?'}since=${st.since}`, { credentials: 'same-origin' });
                j = await res.json();
                if (!res.ok || j.success === false) throw new Error(j.error || `HTTP ${res.status}`);
            } catch (e) {
                if (!st.stop) setTimeout(tick, 10000);
                return;
            }
            if (st.stop) return;
            st.since = j.size;
            for (const c of parseVttCues(j.vtt || '')) {
                if (c.end - shift <= 0) continue;
                try { el.track.addCue(new VTTCue(Math.max(0, c.start - shift), c.end - shift, c.text)); } catch (e) { /* 이상한 줄은 건너뜀 */ }
            }
            if (j.error) { toast(`영상 안 자막을 꺼내지 못했습니다: ${j.error}`, 'error'); return; }
            if (!j.done) {
                if (!told) { told = true; toast('영상 안 자막을 꺼내는 중입니다 - 앞부분부터 차례로 나옵니다.'); }
                setTimeout(tick, 4000);
            }
        };
        tick();
    }

    toggleSubMenu() {
        const pb = this.pb;
        if (!pb || !pb.subtitles || !pb.subtitles.length) return;
        this.optMenu.classList.add('hidden');
        this.rateMenu.classList.add('hidden');
        this.outMenu.classList.add('hidden');
        const open = this.subMenu.classList.toggle('hidden') === false;
        if (open) this._renderSubMenu();
        this._wakeUi();
    }

    _renderSubMenu() {
        const pb = this.pb;
        clear(this.subList);
        const row = (id, label, note) => h('button', {
            class: `sub-item${pb.activeSubtitle === id ? ' active' : ''}`,
            on: { click: () => this.chooseSubtitle(id) },
        }, icon('check', 'sub-check'), h('span', { class: 'sub-label', text: label }), note ? h('span', { class: 'sub-note', text: note }) : null);
        this.subList.appendChild(row('0', '끄기'));
        for (const st of pb.subtitles) {
            this.subList.appendChild(row(st.id, st.label, st.text ? '' : '영상에 입힘'));
        }
        const size = storeGet('yp_cue_size', 'm');
        this.subSizes.querySelectorAll('.chip').forEach((c) => c.classList.toggle('active', c.dataset.size === size));
    }

    /**
     * 브라우저가 소리 형식(EAC3 등)을 낸다고 해서 원본으로 틀었는데 실제로는 영상만 나오는 경우가 있다 (오류가 안 나서 fallback이 안 불림).
     * 재생이 3초 넘게 진행됐는데 풀어낸 소리가 0바이트면(크롬 계열 webkitAudioDecodedByteCount) 보던 자리에서 fallback(Plex)으로.
     * 그 값을 모르는 브라우저는 확인하지 않는다.
     */
    _watchSilence(pb) {
        const v = this.video;
        if (typeof v.webkitAudioDecodedByteCount !== 'number') return;
        const from = v.currentTime || 0;
        let tries = 0;
        const tick = async () => {
            if (this.pb !== pb) return;
            if ((v.currentTime || 0) - from < 3) {   // 아직 충분히 안 돌았음 (멈춰 있거나 버퍼링) - 2분까지 기다림
                if (++tries < 120) setTimeout(tick, 1000);
                return;
            }
            if (v.webkitAudioDecodedByteCount > 0) return;
            console.warn('[Player] 소리가 안 나와 서버 쪽으로 다시 엽니다 (브라우저가 이 소리 형식을 못 냄)');
            const paused = v.paused;
            try {
                const next = await pb.fallback(this._pos());
                if (!next || this.pb !== pb) return;
                next.startTime = this._pos();
                toast(pb.silenceNote || '이 브라우저가 소리를 내지 못해 이어서 Plex로 재생합니다.', 'info', 6000);
                await this.start(next, null, { auto: true });
                if (paused) { try { v.pause(); } catch (e) { /* 무시 */ } }
            } catch (e) { console.warn('[Player] 소리 확인 후 다시 열기 실패:', e.message); }
        };
        setTimeout(tick, 1000);
    }

    /** 지금은 Plex(HLS 등)로 틀고 뒤에서 MP4를 만드는 중: 다 되면 보던 자리에서 MP4로 다시 불러온다 (멈춰 있었으면 멈춘 채로) */
    _watchUpgrade(pb) {
        pb._upgrading = true;
        pb.upgrade(() => this.pb === pb, () => this._pos()).then(async (next) => {
            if (!next || this.pb !== pb) return;
            const paused = this.video.paused;
            next.startTime = this._pos();
            toast('MP4 준비가 끝나 원본처럼 이어서 재생합니다.');
            await this.start(next);
            if (paused) { try { this.video.pause(); } catch (e) { /* 무시 */ } }
        }).catch(() => {});
    }

    async chooseSubtitle(id) {
        const pb = this.pb;
        this.subMenu.classList.add('hidden');
        if (!pb || !pb.selectSubtitle || id === pb.activeSubtitle) return;
        const at = this._pos();
        try {
            const res = await pb.selectSubtitle(id, at);
            if (this.pb !== pb) return; // 그 사이 다른 걸 틀었으면 무시
            if (res.reload) {
                toast('자막을 영상에 입히느라 다시 불러옵니다...');
                await this.start(res.reload);
            } else {
                pb.activeSubtitle = id;
                pb.textTrack = res.track;
                this._applyTrack(res.track);
                this._syncCc();
            }
        } catch (e) {
            toast(`자막 바꾸기 실패: ${e.message}`, 'error');
        }
    }

    // ------------------------------------------------------------------
    // 음성 트랙 / 화질 (Plex)
    // ------------------------------------------------------------------
    toggleOptMenu() {
        if (!this.pb) return;
        this.subMenu.classList.add('hidden');
        this.rateMenu.classList.add('hidden');
        this.outMenu.classList.add('hidden');
        const open = this.optMenu.classList.toggle('hidden') === false;
        if (open) this._renderOptMenu();
        this._wakeUi();
    }

    _renderOptMenu() {
        const pb = this.pb;
        clear(this.optMenu);
        const row = (active, label, note, fn) => h('button', { class: `sub-item${active ? ' active' : ''}`, on: { click: fn } },
            icon('check', 'sub-check'), h('span', { class: 'sub-label', text: label }), note ? h('span', { class: 'sub-note', text: note }) : null);
        if (pb.audios && pb.audios.length > 1) {
            this.optMenu.appendChild(h('div', { class: 'sub-menu-head', text: '음성' }));
            this.optMenu.appendChild(h('div', { class: 'sub-list' }, pb.audios.map((a) =>
                row(a.id === pb.activeAudio, a.label, a.def ? '' : '변환 재생', () => this._reloadWith('selectAudio', a.id, a.id === pb.activeAudio)))));
        }
        if (pb.qualities && pb.qualities.length) {
            this.optMenu.appendChild(h('div', { class: 'sub-menu-head', text: `화질${pb.transcoding ? ' (Plex 변환 중)' : ' (원본 재생 중)'}` }));
            this.optMenu.appendChild(h('div', { class: 'sub-list' }, pb.qualities.map((q) =>
                row(q.id === pb.activeQuality, q.label, q.note || '', () => this._reloadWith('selectQuality', q.id, q.id === pb.activeQuality)))));
        }
    }

    /**
     * 서버 변환(HLS) 재생이 자꾸 끊기면(90초 안에 3번 버퍼가 바닥남) 한 단계 낮은 화질로 그 자리부터 다시 (한 번 낮추면 60초는 지켜봄).
     * 변환 부담·보내는 양이 같이 줄어 끊김이 덜하다. 원본·MP4 재생(변환 없음)은 낮추면 오히려 변환이 생겨 손대지 않는다.
     * 보는 데 방해되지 않게: 지금 영상은 계속 틀어 둔 채 새 화질 변환을 뒤에서 깨워(첫 조각까지 받아) 두고,
     * 다 되면 마지막 장면을 멈춘 그림으로 덮은 채 조용히 갈아탄다 ("연결 중" 화면·포스터·창 크기 변화 없이, 알림은 짧게).
     */
    _maybeLowerQuality() {
        const pb = this.pb;
        if (!pb || !pb.transcoding || pb.live || !pb.lowerQuality || !(pb.qualities || []).length) return;
        const now = Date.now();
        pb._stallTimes = (pb._stallTimes || []).filter((t) => now - t < 90000);
        pb._stallTimes.push(now);
        if (pb._stallTimes.length < 3 || pb._lowering || now - (pb._startedAt || 0) < 60000) return;
        const next = nextLowerQuality(pb.qualities, pb.activeQuality);
        if (!next) return;   // 이미 가장 낮음
        pb._lowering = true;
        const at = this._pos();
        pb.lowerQuality(next.id, at).then(async (res) => {
            if (this.pb !== pb || !res || !res.reload) return;
            const nx = res.reload;
            if (nx.kind === 'hls' && nx.url) {
                const warm = await this._prewarmHls(nx.url, () => this.pb === pb);
                if (this.pb !== pb) return;
                if (warm) nx.url = warm;   // 이미 돌고 있는 변환의 재생목록으로 (시작 주소를 다시 부르면 변환을 새로 시작할 수 있어서)
            }
            nx._startedAt = Date.now();
            await this._quietSwap(nx);
            if (this.pb === nx) toast(`끊김이 잦아 화질을 ${next.label}(으)로 낮췄습니다`, 'info', 3000);
        }).catch((e) => { pb._lowering = false; console.warn('[Player] 화질 자동 낮추기 실패:', e.message); });
    }

    /**
     * 서버 변환 HLS를 미리 깨운다: 마스터 -> 화질 재생목록 -> 첫 조각까지 받아 변환이 돌기 시작하게.
     * 돌려주는 것은 화질 재생목록 주소 (마스터가 없거나 실패·시간 초과면 null - 그때는 원래 주소로 그냥 갈아탄다)
     */
    async _prewarmHls(url, alive, ms = 25000) {
        const ctl = new AbortController();
        const timer = setTimeout(() => ctl.abort(), ms);
        const get = async (u) => {
            const r = await fetch(u, { signal: ctl.signal });
            if (!r.ok) throw new Error(`HTTP ${r.status}`);
            return r;
        };
        const firstUri = (text, base) => {
            const line = text.split(/\r?\n/).map((x) => x.trim()).find((x) => x && !x.startsWith('#'));
            return line ? new URL(line, base).href : null;
        };
        try {
            const master = new URL(url, location.href).href;
            let text = await (await get(master)).text();
            if (!/#EXT-X-STREAM-INF/.test(text)) return null;
            const variant = firstUri(text, master);
            if (!variant || !alive()) return null;
            text = await (await get(variant)).text();
            const seg = firstUri(text, variant);
            if (!seg || !alive()) return null;
            await (await get(seg)).arrayBuffer();   // 첫 조각이 나올 때까지 (변환이 실제로 돌고 있다)
            return variant;
        } catch (e) {
            return null;
        } finally {
            clearTimeout(timer);
        }
    }

    /** 같은 영상을 다른 주소로 조용히 갈아탄다: 마지막 장면을 덮어 두고, 멈춰 있었으면 멈춘 채로 */
    async _quietSwap(next) {
        const paused = this.video.paused;
        this._freezeFrame();
        try {
            await this.start(next, null, { quiet: true });
            if (paused && this.pb === next) { try { this.video.pause(); } catch (e) { /* 무시 */ } }
        } finally {
            if (this.video.paused || this.pb !== next) this._unfreeze();   // (재생 중이면 'playing'에서 걷힘)
        }
    }

    /** 지금 화면을 그림으로 덮어 둔다 (갈아타는 동안 검은 화면 대신) */
    _freezeFrame() {
        this._unfreeze(true);
        const v = this.video;
        if (!v.videoWidth || !v.videoHeight || this.minimized) return;
        const c = h('canvas', { class: 'player-freeze', width: v.videoWidth, height: v.videoHeight });
        try { c.getContext('2d').drawImage(v, 0, 0, c.width, c.height); } catch (e) { return; }
        v.after(c);
        this._freeze = c;
        setTimeout(() => { if (this._freeze === c) this._unfreeze(); }, 30000);   // (혹시 안 걷히면)
    }

    _unfreeze(now = false) {
        const c = this._freeze;
        if (!c) return;
        this._freeze = null;
        if (now) { c.remove(); return; }
        c.classList.add('fade');
        setTimeout(() => c.remove(), 350);
    }

    async _reloadWith(method, value, same) {
        const pb = this.pb;
        this.optMenu.classList.add('hidden');
        if (!pb || !pb[method] || same) return;
        const at = this._pos();
        try {
            const next = (await pb[method](value, at)).reload;
            if (this.pb !== pb) return;
            toast(method === 'selectAudio' ? '음성을 바꿔 다시 불러옵니다...' : '화질을 바꿔 다시 불러옵니다...');
            await this.start(next);
        } catch (e) {
            toast(`바꾸기 실패: ${e.message}`, 'error');
        }
    }

    // ------------------------------------------------------------------
    // 재생 속도 (Plex·텔레그램 등 영상. 고른 속도는 기억해서 다음 영상에도)
    // ------------------------------------------------------------------
    get rate() {
        const r = Number(storeGet('yp_rate', 1));
        return RATES.includes(r) ? r : 1;
    }

    _applyRate() {
        const r = this.pb && !this.pb.live && (!this.pb.audioOnly || this.pb.allowRate) ? this.rate : 1;   // (팟캐스트는 소리만이어도)
        const v = this.video;
        v.defaultPlaybackRate = r;
        if (v.playbackRate !== r) v.playbackRate = r;
        v.preservesPitch = true; // 빨라져도 목소리 높낮이는 그대로
    }

    _syncRate() {
        const r = this.rate;
        this.rateBtn.textContent = fmtRate(r);
        this.rateBtn.classList.toggle('on', r !== 1);
    }

    setRate(r, quiet = false) {
        if (!RATES.includes(r)) return;
        storeSet('yp_rate', r);
        this._applyRate();
        this._syncRate();
        if (!this.rateMenu.classList.contains('hidden')) this._renderRateMenu();
        if (!quiet) toast(`재생 속도 ${fmtRate(r)}`);
    }

    stepRate(dir) {
        const i = RATES.indexOf(this.rate);
        this.setRate(RATES[Math.max(0, Math.min(RATES.length - 1, i + dir))]);
    }

    toggleRateMenu() {
        if (!this.pb || this.pb.live) return;
        this.subMenu.classList.add('hidden');
        this.optMenu.classList.add('hidden');
        this.outMenu.classList.add('hidden');
        const open = this.rateMenu.classList.toggle('hidden') === false;
        if (open) this._renderRateMenu();
        this._wakeUi();
    }

    _renderRateMenu() {
        const cur = this.rate;
        clear(this.rateMenu);
        this.rateMenu.append(
            h('div', { class: 'sub-menu-head', text: '재생 속도' }),
            h('div', { class: 'sub-list' }, RATES.map((r) => h('button', {
                class: `sub-item${r === cur ? ' active' : ''}`,
                on: { click: () => { this.setRate(r, true); this.rateMenu.classList.add('hidden'); } },
            }, icon('check', 'sub-check'), h('span', { class: 'sub-label', text: r === 1 ? '1× (보통)' : fmtRate(r) })))));
    }

    /** 열린 자막·음성·속도·출력 메뉴를 닫는다 - 닫은 것이 있으면 true */
    _closeMenus() {
        let closed = false;
        for (const m of [this.subMenu, this.optMenu, this.rateMenu, this.outMenu]) {
            if (!m.classList.contains('hidden')) { m.classList.add('hidden'); closed = true; }
        }
        return closed;
    }

    // 소리 출력 장치 (audioout.js) - 이 브라우저에 기억, 재생기 소리만 그 장치로
    toggleOutMenu() {
        if (!this.outBtn) return;
        this.subMenu.classList.add('hidden');
        this.optMenu.classList.add('hidden');
        this.rateMenu.classList.add('hidden');
        const open = this.outMenu.classList.toggle('hidden') === false;
        if (open) this._renderOutMenu();
        this._wakeUi();
    }

    async _renderOutMenu() {
        let devs = [];
        let named = false;
        try { [devs, named] = await Promise.all([audioOut.list(), audioOut.hasLabels()]); } catch (e) { /* 아래 안내 */ }
        const cur = audioOut.current();
        if (cur && !devs.some((d) => d.id === cur)) devs.push({ id: cur, label: '고른 장치 (지금 연결 안 됨)' });
        const pick = async (id) => {
            try {
                await audioOut.choose(id);
                const d = devs.find((x) => x.id === id);
                toast(`소리 출력: ${d ? d.label : '시스템 기본 장치'}`);
                this.outMenu.classList.add('hidden');
            } catch (e) {
                toast(`출력 장치를 바꾸지 못했습니다: ${e.message}`, 'error', 6000);
            }
            this._syncOut();
        };
        const ask = async () => {
            try {
                const id = await audioOut.askPermission();
                if (id) return pick(id);   // (파이어폭스: 고르기 창에서 고른 장치)
            } catch (e) {
                toast('브라우저가 허락하지 않아 장치 이름을 볼 수 없습니다.', 'error', 5000);
            }
            this._renderOutMenu();
        };
        clear(this.outMenu).append(
            ...(audioOut.supported() ? [
                h('div', { class: 'sub-menu-head', text: '소리 출력 장치' }),
                h('div', { class: 'sub-list out-first' }, devs.map((d) => h('button', {
                    class: `sub-item${d.id === cur ? ' active' : ''}`, on: { click: () => pick(d.id) },
                }, icon('check', 'sub-check'), h('span', { class: 'sub-label', text: d.label })))),
                ...(named ? [] : [h('button', { class: 'sub-item out-ask', on: { click: ask } }, icon('key', 'out-ask-ic'),
                    h('span', { class: 'sub-label', text: '장치 이름 보기 (브라우저 허락)' }))]),
                h('p', { class: 'out-note', text: '이 브라우저에서 재생기 소리만 이 장치로 보냅니다. 이퀄라이저·서라운드 같은 효과는 출력 장치에서.' }),
            ] : []),
            ...this._secondOutItems(devs),
            ...this._remoteOutItems(),
            ...this._castOutItems(),
            ...this._vlcOutItems());
    }

    /** 다른 앱에서 보기 (VLC) - 서버가 재생 토큰을 붙인 주소를 만들어 주고, 휴대폰은 VLC 앱을 바로 / PC는 .m3u 파일 */
    _vlcOutItems() {
        const pb = this.pb;
        if (!pb || !this.srcUrl || pb.drm || /^(blob|data):/.test(this.srcUrl)) return [];
        const go = async () => {
            const start = pb.live ? 0 : (this.video.currentTime || 0);
            const title = [pb.title, pb.live ? '' : pb.subtitle].filter(Boolean).join(' - ');
            try {
                const { url, hours } = await playableUrl(this.srcUrl);
                this.outMenu.classList.add('hidden');
                try { this.video.pause(); } catch (e) { /* 무시 */ }
                openInVlc(url, title, { start, hours });
            } catch (e) {
                toast(`VLC로 넘기지 못했습니다: ${e.message}`, 'error', 6000);
            }
        };
        return [
            h('div', { class: 'sub-menu-head out-second-head', text: '다른 앱에서 보기' }),
            h('div', { class: 'sub-list' }, h('button', { class: 'sub-item out-vlc', on: { click: go } },
                icon('up-right-from-square', 'out-ask-ic'), h('span', { class: 'sub-label', text: 'VLC로 열기' }))),
            h('p', { class: 'out-note', text: '브라우저가 못 여는 형식(MKV·AC3·DTS·MPEG-2 등)도 VLC가 원본 그대로 엽니다. VLC에서 보는 동안은 이어보기 위치가 저장되지 않습니다.' }),
        ];
    }

    /** 네트워크 리시버 (DLNA) - 서버가 MP3로 바꿔 집 안의 리시버로 (dlnacast.js · dlna.py) */
    _castOutItems() {
        const st = dlna.state();
        if (st.receivers === null && !this._castFinding) {   // 처음 열 때 찾기 (끝나면 메뉴를 다시 그림)
            this._castFinding = dlna.find().catch((e) => { this._castErr = e.message; })
                .finally(() => { this._castFinding = null; if (!this.outMenu.classList.contains('hidden')) this._renderOutMenu(); });
        }
        const rescan = async () => {
            this._castErr = '';
            this._castFinding = true;
            this._renderOutMenu();
            try { await dlna.find(true); } catch (e) { this._castErr = e.message; }
            this._castFinding = null;
            this._renderOutMenu();
        };
        const pickRx = async (rec) => {
            try {
                if (!rec) {
                    await dlna.off();
                    this.video.muted = storeGet('yp_muted', false);
                    toast('네트워크 리시버로 보내기를 껐습니다');
                } else {
                    await dlna.choose(rec, this._castSrc());
                    this.video.muted = true;
                    toast(`${rec.name}(으)로 소리를 보냅니다`);
                }
            } catch (e) {
                await dlna.off();
                this.video.muted = storeGet('yp_muted', false);
                toast(`리시버로 보내지 못했습니다: ${e.message}`, 'error', 7000);
            }
            this._syncOut();
            this._renderOutMenu();
        };
        const item = (rec, label, active) => h('button', { class: `sub-item${active ? ' active' : ''}`, on: { click: () => pickRx(rec) } },
            icon('check', 'sub-check'), h('span', { class: 'sub-label', text: label }));
        const list = st.receivers || [];
        const rows = [item(null, '끄기', !st.chosen)];
        for (const r of list) rows.push(item(r, r.model ? `${r.name} · ${r.model}` : r.name, !!st.chosen && st.chosen.id === r.id));
        if (st.chosen && !list.some((r) => r.id === st.chosen.id)) rows.push(item(st.chosen, st.chosen.name, true));
        rows.push(h('button', { class: 'sub-item out-cast-find', on: { click: rescan } },
            icon(this._castFinding ? 'circle-notch' : 'rotate', `out-ask-ic${this._castFinding ? ' fa-spin' : ''}`),
            h('span', { class: 'sub-label', text: this._castFinding ? '찾는 중…' : '다시 찾기' })));
        const extra = [];
        if (st.session && st.session.volume) {
            const val = h('span', { class: 'out-delay-val', text: '…' });
            const range = h('input', { type: 'range', class: 'out-cast-vol', min: '0', max: '100', step: '1', value: '0' });
            let t = 0;
            range.addEventListener('input', () => {
                val.textContent = range.value;
                clearTimeout(t);
                t = setTimeout(() => dlna.volume(Number(range.value)).catch((e) => toast(`리시버 소리 크기: ${e.message}`, 'error')), 250);
            });
            dlna.volume().then((v) => { range.value = String(v); val.textContent = String(v); }).catch(() => { val.textContent = '?'; });
            extra.push(h('label', { class: 'out-delay-row', title: '리시버의 소리 크기' }, h('span', { text: '소리' }), range, val));
        }
        if (st.session && st.session.error) extra.push(h('p', { class: 'out-note error', text: `서버 변환 오류: ${st.session.error}` }));
        if (this._castErr) extra.push(h('p', { class: 'out-note error', text: this._castErr }));
        else if (st.receivers && !list.length && !this._castFinding) {
            extra.push(h('p', { class: 'out-note out-cast-none', text: '찾은 리시버가 없습니다. 리시버의 DLNA(네트워크 재생)를 켜 두고, 서버가 도커면 host 네트워크로 띄우거나 '
                + '설정 > 공통 > 네트워크 리시버에 리시버 IP를 적어 주세요.' }));
        }
        return [
            h('div', { class: 'sub-menu-head out-second-head', text: '네트워크 리시버 (DLNA)' }),
            h('div', { class: 'sub-list out-cast' }, rows),
            ...extra,
            h('p', { class: 'out-note', text: '서버가 소리를 MP3로 바꿔 집 안의 AV 리시버·네트워크 스피커로 보냅니다. 보내는 동안 이 기기의 소리는 꺼지고, 리시버 소리는 몇 초 늦게 나옵니다.' }),
        ];
    }

    /** 지금 재생을 리시버로 보낼 정보 (멈춰 있으면 null - 재생하면 보냄) */
    _castSrc() {
        const pb = this.pb;
        if (!pb || !this.srcUrl || this.video.paused) return null;
        return { url: this.srcUrl, start: pb.live ? 0 : (this.video.currentTime || 0), live: !!pb.live,
            title: [pb.title, pb.live ? '' : pb.subtitle].filter(Boolean).join(' - ') };
    }

    /** 재생이 시작되면(새 채널·새 위치) 리시버로 다시 보낸다 - force: 같은 주소라도 (탐색) */
    _castFollow(force = false) {
        if (!dlna.active() || !this.pb) return;
        this.video.muted = true;
        if (!force && dlna.sending(this.srcUrl)) return;
        clearTimeout(this._castTimer);
        this._castTimer = setTimeout(() => {
            const src = this._castSrc();
            if (!src || !dlna.active()) return;
            dlna.send(src).then(() => this._syncOut())
                .catch((e) => toast(`리시버로 보내지 못했습니다: ${e.message}`, 'error', 6000));
        }, force ? 600 : 150);
    }

    /** 네트워크 기기 (AirPlay · Chromecast) - 브라우저의 기기 고르기 창 */
    _remoteOutItems() {
        if (!audioOut.remoteSupported(this.video)) return [];
        const kind = audioOut.remoteKind();
        const on = audioOut.remoteConnected(this.video);
        const go = async () => {
            try { await audioOut.promptRemote(this.video); this.outMenu.classList.add('hidden'); } catch (e) {
                if (e && e.name === 'AbortError') return;   // (창을 그냥 닫음)
                toast(e.name === 'NotFoundError' ? `찾은 ${kind} 기기가 없습니다` : `${kind}: ${e.message}`, 'error', 6000);
            }
        };
        return [
            h('div', { class: 'sub-menu-head out-second-head', text: `네트워크 기기 (${kind})` }),
            h('div', { class: 'sub-list' }, h('button', { class: `sub-item out-remote${on ? ' active' : ''}`, on: { click: go } },
                icon(kind === 'AirPlay' ? 'tower-broadcast' : 'tv', 'out-ask-ic'),
                h('span', { class: 'sub-label', text: on ? `${kind}로 재생 중 - 바꾸기·끊기` : `${kind} 기기 고르기…` }))),
            h('p', { class: 'out-note', text: kind === 'AirPlay'
                ? 'AirPlay 2를 지원하는 리시버·HomePod·애플 TV로 보냅니다. 기기가 영상 주소를 직접 받아 재생합니다.'
                : 'Chromecast(구글 TV, 캐스트 지원 리시버)로 보냅니다. 기기가 영상 주소를 직접 받아 재생합니다.' }),
        ];
    }

    /** 두 번째 출력 (함께 듣기) - 같은 소리를 다른 장치에도 (크롬·엣지) */
    _secondOutItems(devs) {
        if (!audioOut.secondSupported()) return [];
        const st = audioOut.secondState();
        const pick2 = async (id) => {
            try {
                if (id === null) { await audioOut.stopSecond(); toast('두 번째 출력을 껐습니다'); } else {
                    await audioOut.chooseSecond(id);
                    const d = devs.find((x) => x.id === id);
                    toast(`두 번째 출력: ${d ? d.label : '시스템 기본 장치'}`);
                }
            } catch (e) {
                toast(`두 번째 출력을 바꾸지 못했습니다: ${e.message}`, 'error', 6000);
            }
            this._syncOut();
            this._renderOutMenu();
        };
        const val = h('span', { class: 'out-delay-val', text: `${st.delay}ms` });
        const range = h('input', { type: 'range', class: 'out-delay', min: '0', max: String(audioOut.SECOND_DELAY_MAX), step: '10', value: String(st.delay),
            on: { input: (e) => { audioOut.setSecondDelay(e.target.value); val.textContent = `${audioOut.secondState().delay}ms`; } } });
        const item = (id, label, active) => h('button', { class: `sub-item${active ? ' active' : ''}`, on: { click: () => pick2(id) } },
            icon('check', 'sub-check'), h('span', { class: 'sub-label', text: label }));
        return [
            h('div', { class: 'sub-menu-head out-second-head', text: '두 번째 출력 (함께 듣기)' }),
            h('div', { class: 'sub-list out-second' },
                item(null, '끄기', !st.on),
                devs.map((d) => item(d.id, d.label, st.on && st.id === d.id))),
            ...(st.on ? [h('label', { class: 'out-delay-row', title: '두 번째 장치 소리를 늦춥니다 - 첫 번째가 블루투스처럼 늦게 나오면 맞춰 주세요' },
                h('span', { text: '지연' }), range, val)] : []),
            h('p', { class: 'out-note', text: '같은 소리를 이 장치에도 함께 보냅니다 (예: 에어팟 두 개). 두 장치의 소리가 어긋나면 지연으로 맞추세요.' }),
        ];
    }

    _syncOut() {
        if (this.outBtn) this.outBtn.classList.toggle('on', !!audioOut.current() || audioOut.secondState().on || dlna.active());
    }

    setCueSize(size) {
        storeSet('yp_cue_size', size);
        document.body.dataset.cueSize = size;
        this._renderSubMenu();
    }

    _syncCc() {
        const on = this.pb && this.pb.activeSubtitle && this.pb.activeSubtitle !== '0';
        this.ccBtn.classList.toggle('on', !!on);
    }

    toggleDrawer(force) {
        const open = this.drawer.classList.toggle('hidden', force === undefined ? undefined : !force) === false;
        this.root.classList.toggle('drawer-open', open);
        if (open) { this._renderDrawer(); this.drawerSearch.focus(); }
        else this.drawerSearch.blur(); // 검색칸에 포커스가 남으면 방향키 채널 전환이 막힌다
        this._wakeUi();
    }

    _renderDrawer() {
        const pb = this.pb;
        clear(this.drawerList);
        if (!pb || !pb.playlist) return;
        const q = this.drawerSearch.value.trim().toLowerCase();
        let activeEl = null;
        for (const { provider, channel } of pb.playlist) {
            if (q && !channel.name.toLowerCase().includes(q)) continue;
            const { cur, progress } = provider.nowNext(channel);
            const logo = channel.logo ? h('img', { src: channel.logo, alt: '', loading: 'lazy', on: { error: (e) => { e.target.style.visibility = 'hidden'; } } }) : icon('tv');
            const row = h('div', {
                class: `drawer-ch${channel.id === pb.channel.id ? ' active' : ''}${channelHealth.get(channel.id) === 'offline' ? ' offline' : ''}`,
                on: { click: () => this.playChannel(provider, channel, pb.playlist) },
            },
            h('div', { class: 'ch-logo' }, logo),
            h('div', { class: 'drawer-ch-info' },
                h('b', { text: channel.name }),
                h('span', { text: cur ? cur[2] : (channel.group || '') }),
                cur ? h('div', { class: 'mini-track' }, h('div', { style: { width: `${progress * 100}%` } })) : null));
            if (channel.id === pb.channel.id) activeEl = row;
            this.drawerList.appendChild(row);
        }
        if (activeEl) activeEl.scrollIntoView({ block: 'center' });
    }

    _onKey(e) {
        if (!this.pb && !this.minimized && e.key === 'Escape' && !this.root.classList.contains('hidden')) {
            this.stop(); // 준비 중에 Esc
            return;
        }
        if (!this.pb || this.minimized) return;
        const tag = (document.activeElement && document.activeElement.tagName) || '';
        if (['INPUT', 'SELECT', 'TEXTAREA'].includes(tag) && e.key !== 'Escape') return;
        const live = this.pb.live;
        // TV 리모컨: 뒤로 키는 Esc처럼, 확인(가운데)·재생/일시정지 키, 앞으로·뒤로 감기 키
        let k = e.key;
        if (isBackKey(e)) { e.preventDefault(); k = 'Escape'; }
        const onCtl = document.activeElement && document.activeElement !== document.body && this.root.contains(document.activeElement)
            && document.activeElement.matches('button, a, input, select');
        if (k === 'MediaPlayPause' || k === 'MediaPlay' || k === 'MediaPause' || (k === 'Enter' && !onCtl)) { e.preventDefault(); k = ' '; }
        else if (k === 'MediaFastForward' && !live) k = 'ArrowRight';
        else if (k === 'MediaRewind' && !live) k = 'ArrowLeft';
        else if (k === 'MediaTrackNext' && live) k = 'ArrowDown';
        else if (k === 'MediaTrackPrevious' && live) k = 'ArrowUp';
        if (k === ' ' || k === 'k') { e.preventDefault(); this.togglePlay(); }
        else if (e.shiftKey && (k === 'N' || k === 'n') && !live && !this.shuffle && this.pb.getNext) { e.preventDefault(); this.stepEpisode(1); }
        else if (e.shiftKey && (k === 'P' || k === 'p') && !live && this.pb.getPrev) { e.preventDefault(); this.stepEpisode(-1); }
        else if (k === 'ArrowLeft' && !live) { e.preventDefault(); this.seekBy(-10); }
        else if (k === 'ArrowRight' && !live) { e.preventDefault(); this.seekBy(30); }
        else if (k === 'ArrowUp') { e.preventDefault(); if (live) this.switchChannel(-1); else this.video.volume = Math.min(1, this.video.volume + 0.1); }
        else if (k === 'ArrowDown') { e.preventDefault(); if (live) this.switchChannel(1); else this.video.volume = Math.max(0, this.video.volume - 0.1); }
        else if (k === 'f' || k === 'F') this.toggleFullscreen();
        else if (k === 'm' || k === 'M') this.toggleMute();
        else if (k === 'i' || k === 'I') this.showOsd();
        else if ((k === 'n' || k === 'N') && this.shuffle) this.shuffleNext();
        else if ((k === 'c' || k === 'C') && !live) this.toggleSubMenu();
        else if ((k === 'r' || k === 'R') && live && !e.ctrlKey && !e.metaKey) this.recMenu();
        else if ((k === '>' || k === '.') && e.shiftKey && !live) this.stepRate(1);
        else if ((k === '<' || k === ',') && e.shiftKey && !live) this.stepRate(-1);
        else if (k === 'Escape' && !document.fullscreenElement) {
            if (!this.subMenu.classList.contains('hidden')) this.subMenu.classList.add('hidden');
            else if (!this.optMenu.classList.contains('hidden')) this.optMenu.classList.add('hidden');
            else if (!this.rateMenu.classList.contains('hidden')) this.rateMenu.classList.add('hidden');
            else if (!this.outMenu.classList.contains('hidden')) this.outMenu.classList.add('hidden');
            else if (!this.drawer.classList.contains('hidden')) this.toggleDrawer(false);
            else if (!this.embedSlot) this.minimize();
        }
        this._wakeUi();
    }
}

export const player = new Player();
