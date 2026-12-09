// iptv-org(https://github.com/iptv-org/iptv) 공개 IPTV 목록 고르기 - 나라·분류·언어별 M3U 주소를 만들어 준다.
// 목록 자체는 IPTV 소스가 보통 M3U 주소처럼 받는다 (서버가 이름 뒤 "(720p) [Not 24/7]" 꼬리표와 영어 분류를 정리).
import { h, icon, modal } from './util.js';

const BASE = 'https://iptv-org.github.io/iptv';

export const COUNTRIES = [
    ['kr', '한국'], ['jp', '일본'], ['us', '미국'], ['gb', '영국'], ['cn', '중국'], ['tw', '대만'], ['hk', '홍콩'],
    ['ca', '캐나다'], ['au', '호주'], ['fr', '프랑스'], ['de', '독일'], ['it', '이탈리아'], ['es', '스페인'],
    ['vn', '베트남'], ['th', '태국'], ['ph', '필리핀'], ['id', '인도네시아'], ['my', '말레이시아'], ['sg', '싱가포르'],
    ['in', '인도'], ['ru', '러시아'], ['br', '브라질'], ['mx', '멕시코'], ['tr', '튀르키예'],
];

export const CATEGORIES = [
    ['news', '뉴스'], ['movies', '영화'], ['series', '시리즈'], ['sports', '스포츠'], ['music', '음악'],
    ['kids', '어린이'], ['animation', '애니메이션'], ['documentary', '다큐'], ['entertainment', '예능'],
    ['education', '교육'], ['culture', '문화'], ['cooking', '요리'], ['travel', '여행'], ['weather', '날씨'],
    ['business', '경제'], ['science', '과학'], ['classic', '클래식'], ['comedy', '코미디'],
];

export const LANGUAGES = [
    ['kor', '한국어'], ['jpn', '일본어'], ['eng', '영어'], ['zho', '중국어'], ['vie', '베트남어'], ['tha', '태국어'],
    ['fra', '프랑스어'], ['deu', '독일어'], ['spa', '스페인어'], ['rus', '러시아어'],
];

const KINDS = { countries: ['나라', COUNTRIES], categories: ['분류', CATEGORIES], languages: ['언어', LANGUAGES] };

/** 고른 종류·항목의 M3U 주소 (kind: countries | categories | languages, code: kr · news · kor ...) */
export function iptvOrgUrl(kind, code) {
    if (!KINDS[kind] || !/^[a-z]{2,20}$/.test(code || '')) return '';
    return `${BASE}/${kind}/${code}.m3u`;
}

/** 이름 ("iptv-org 한국") */
export function iptvOrgName(kind, code) {
    const hit = (KINDS[kind] ? KINDS[kind][1] : []).find(([c]) => c === code);
    return `iptv-org ${hit ? hit[1] : code}`;
}

/**
 * 고르기 창. onPick({url, name})을 부른다.
 * actionLabel: 아래 버튼 글자 ("새 소스로 추가" / "주소에 넣기")
 */
export function iptvOrgDialog(onPick, actionLabel = '새 소스로 추가') {
    const kind = h('select', { class: 'select iptvorg-kind' },
        Object.entries(KINDS).map(([k, [label]]) => h('option', { value: k, text: label })));
    const item = h('select', { class: 'select iptvorg-item' });
    const url = h('input', { class: 'input mono iptvorg-url', readonly: true, on: { focus: (e) => e.target.select() } });
    const fill = () => {
        item.replaceChildren(...KINDS[kind.value][1].map(([c, t]) => h('option', { value: c, text: `${t} (${c})` })));
        show();
    };
    const show = () => { url.value = iptvOrgUrl(kind.value, item.value); };
    kind.addEventListener('change', fill);
    item.addEventListener('change', show);
    fill();
    const go = h('button', { class: 'btn btn-accent iptvorg-go' }, icon('plus'), ` ${actionLabel}`);
    const dlg = modal('공개 IPTV (iptv-org)', h('div', { class: 'ext-open' },
        h('p', { text: 'iptv-org는 세계 각국의 공개 방송 주소를 모아 둔 목록입니다. 나라·분류·언어 중 하나를 고르세요.' }),
        h('div', { class: 'row-2' },
            h('label', { class: 'field' }, h('span', { class: 'field-label', text: '종류' }), kind),
            h('label', { class: 'field' }, h('span', { class: 'field-label', text: '항목' }), item)),
        url,
        h('p', { class: 'muted small', text: '공개 목록이라 채널마다 끊기거나 해외에서 막힌 것(Geo-blocked)이 섞여 있습니다. '
            + '목록은 열 때마다 새로 받습니다. 같은 IPTV 소스에 넣으면 이름이 같은 채널(예: YTN)은 하나로 합쳐지고 예비 주소가 됩니다.' })), [go]);
    go.addEventListener('click', () => {
        if (!url.value) return;
        dlg.close();
        onPick({ url: url.value, name: iptvOrgName(kind.value, item.value) });
    });
    return dlg;
}
