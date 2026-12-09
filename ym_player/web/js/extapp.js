// VLC 같은 외부 앱으로 열기 - 앱에는 로그인 쿠키가 없으므로 서버가 재생 토큰(?xt=)을 붙인 주소를 만들어 준다 (server.py ext_token · iptv_vlc_m3u)
import { api, h, icon, modal, toast, IS_IOS } from './util.js';

export const IS_ANDROID = typeof navigator !== 'undefined' && /android/i.test(navigator.userAgent);

/** 재생 주소 -> VLC가 열 절대 주소 (이 서버 주소면 토큰을 붙여서) */
export async function playableUrl(url) {
    url = String(url || '');
    if (/^https?:\/\//i.test(url)) return { url, hours: 0 };
    if (!url.startsWith('/') || url.startsWith('//')) throw new Error('이 재생은 다른 앱으로 넘길 수 없습니다');
    const r = await api(`/api/ext/token?base=${encodeURIComponent(location.origin)}`, { method: 'POST', json: { path: url } });
    return { url: r.url, hours: r.hours };
}

function m3u(url, title, start) {
    return ['#EXTM3U', `#EXTINF:-1,${String(title || 'YM Player').replace(/\n/g, ' ')}`,
        ...(start > 1 ? [`#EXTVLCOPT:start-time=${Math.floor(start)}`] : []), url, ''].join('\n');
}

function download(name, text) {
    const a = h('a', { href: URL.createObjectURL(new Blob([text], { type: 'audio/x-mpegurl' })), download: name });
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}

/** 휴대폰: VLC 앱을 바로 연다 / PC: .m3u 파일 (VLC로 열기) + 주소 복사 */
export function openInVlc(url, title, { start = 0, hours = 0 } = {}) {
    if (IS_IOS) {
        location.href = `vlc-x-callback://x-callback-url/stream?url=${encodeURIComponent(url)}`;
        return 'app';
    }
    if (IS_ANDROID) {
        const u = new URL(url);
        location.href = `intent://${u.host}${u.pathname}${u.search}#Intent;scheme=${u.protocol.replace(':', '')};`
            + `package=org.videolan.vlc;type=video/*;S.title=${encodeURIComponent(title || '')};end`;
        return 'app';
    }
    const name = `${String(title || 'ymp').replace(/[\\/:*?"<>|]+/g, '_').slice(0, 60) || 'ymp'}.m3u`;
    const copy = h('button', { class: 'btn', on: { click: async () => {
        try { await navigator.clipboard.writeText(url); toast('주소를 복사했습니다', 'success'); } catch (e) { toast('복사하지 못했습니다 - 주소를 직접 골라 복사하세요', 'error'); }
    } } }, icon('copy'), ' 주소 복사');
    const again = h('button', { class: 'btn btn-accent', on: { click: () => download(name, m3u(url, title, start)) } }, icon('download'), ' .m3u 다시 받기');
    download(name, m3u(url, title, start));
    modal('VLC로 열기', h('div', { class: 'ext-open' },
        h('p', { text: `받은 "${name}" 파일을 VLC로 여세요 (파일을 VLC 창에 끌어다 놓아도 됩니다).` }),
        h('p', { class: 'muted small', text: 'VLC에서 [미디어 > 네트워크 스트림 열기]에 아래 주소를 붙여 넣어도 됩니다.' }),
        h('input', { class: 'input mono ext-url', value: url, readonly: true, on: { focus: (e) => e.target.select() } }),
        hours ? h('p', { class: 'muted small', text: `이 주소는 ${hours}시간 동안 로그인 없이 이 영상만 열립니다. 다른 사람에게 주지 마세요.` }) : null),
    [copy, again]);
    return 'file';
}

/** IPTV 소스의 채널 전체를 VLC·IPTV 앱용 M3U로 받기 (기간을 고르고) */
export function iptvM3uDialog(provider) {
    const days = h('select', { class: 'select ext-days' }, [[1, '1일'], [7, '7일'], [30, '30일'], [90, '90일']]
        .map(([v, t]) => h('option', { value: String(v), text: t, selected: v === 30 })));
    const go = h('button', { class: 'btn btn-accent ext-m3u-go' }, icon('download'), ' M3U 받기');
    const dlg = modal(`VLC용 M3U - ${provider.name}`, h('div', { class: 'ext-open' },
        h('p', { text: '이 소스의 채널 목록을 VLC·TiviMate 같은 앱에서 여는 재생목록(M3U)으로 받습니다. 채널 이름·로고·그룹·편성표 id가 들어갑니다.' }),
        h('label', { class: 'field' }, h('span', { class: 'field-label', text: '로그인 없이 열리는 기간' }), days),
        h('p', { class: 'muted small', text: '이 서버를 거치는 채널(내장 라이브·멀티캐스트·중계) 주소에는 이 기간 동안만 열리는 재생 토큰이 붙습니다. '
            + '파일을 가진 사람은 누구나 그 채널을 볼 수 있으니 남에게 주지 마세요. 비밀번호를 바꾸면 모든 토큰이 막힙니다. '
            + 'DRM 채널(웨이브 일부)과 사이트에서만 보는 채널(티빙)은 빠집니다.' })), [go]);
    go.addEventListener('click', () => {
        const a = h('a', { href: `/api/iptv/${encodeURIComponent(provider.id)}/vlc.m3u?days=${days.value}&base=${encodeURIComponent(location.origin)}` });
        document.body.appendChild(a);
        a.click();
        a.remove();
        dlg.close();
        toast('M3U를 받습니다 - VLC나 IPTV 앱에서 여세요', 'success');
    });
    return dlg;
}
