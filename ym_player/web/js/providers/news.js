// 신문·RSS (news.py). 목록·기사는 서버(/api/news/{id})가 피드를 받아 넘긴다.
//   신문 소스: [최신 뉴스] + 분류(종합·경제·방송·통신·인터넷·IT·과학·해외·영문)마다 라이브러리
//              (분류 화면 위쪽 단추: [전체] · 언론사 · "언론사 · 분야")
//   RSS 소스:  [최신 글] + 피드마다 라이브러리
//   신문 소스의 "직접 넣는 RSS"("주소 | 분류 | 이름")는 적은 분류 안에 언론사처럼 (없던 분류면 새 분류 라이브러리)
// 카드를 누르면 글 읽기 화면(article.js)에서 피드에 든 본문을 읽고, [원문]으로 기사 페이지를 연다.
import { api, h } from '../util.js';
// 글 읽기 화면은 열 때 받는다
const openArticle = (...a) => import('../article.js').then((m) => m.openArticle(...a));

const HOME_MAX = 12;
const GROUP_ICON = { 'g-general': 'newspaper', 'g-econ': 'chart-line', 'g-broadcast': 'tv', 'g-online': 'globe', 'g-it': 'microchip', 'g-intl': 'earth-asia' };

function ago(sec) {
    if (!sec) return '';
    const min = Math.round((Date.now() / 1000 - sec) / 60);
    if (min < 1) return '방금';
    if (min < 60) return `${min}분 전`;
    if (min < 24 * 60) return `${Math.round(min / 60)}시간 전`;
    return `${Math.round(min / 1440)}일 전`;
}

function when(sec) {
    if (!sec) return '';
    return new Date(sec * 1000).toLocaleString('ko-KR', { year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

export class NewsProvider {
    constructor(src) {
        this.id = src.id;
        this.name = src.name;
        this.kind = src.type === 'rss' ? 'rss' : 'news';
        this.base = `/api/news/${encodeURIComponent(src.id)}`;
        this._libs = null;
    }

    _qs(o) {
        return new URLSearchParams(o).toString();
    }

    async getLibraries() {
        if (!this._libs) {
            const d = await api(`${this.base}/libs?${this._qs({})}`);
            this._libs = d.libs.map((l) => ({ ...l, type: 'news',
                icon: l.kind === 'latest' ? 'bolt' : this.kind === 'rss' ? 'rss' : GROUP_ICON[l.id] || (l.id.startsWith('c-') ? 'rss' : 'newspaper') }));
        }
        return this._libs;
    }

    _lib(libId) { return (this._libs || []).find((l) => l.id === libId) || null; }

    /** 정렬 메뉴 = 작성 시간대 (최신순은 그대로, 최근 N시간 안의 기사만) */
    librarySorts() { return [['date', '최신순 (전체)'], ['1', '최근 1시간'], ['3', '최근 3시간'], ['6', '최근 6시간'], ['24', '최근 24시간']]; }

    /** 분류 화면 위쪽 단추: [전체] · 언론사 · "언론사 · 분야" (언론사가 하나뿐인 분류·최신·RSS는 없음) */
    libraryKinds(libId) {
        const l = this._lib(libId);
        return l && l.cats && l.cats.length > 1 ? l.cats : null;
    }

    libraryKindStyle() { return 'chips'; }

    libraryKindDefault() { return '@all'; }

    libraryKindLabel() { return '언론사'; }

    toItem(it, libId, cat) {
        const sub = [it.origin, ago(it.date)].filter(Boolean).join(' · ');
        return {
            pid: this.id, id: it.id, type: 'article', title: it.title, subtitle: sub,
            thumb: it.image || it.logo || '', wideThumb: it.image || it.logo || '', shape: 'wide', progress: 0, logoArt: !it.image && !!it.logo,
            facts: { year: '', date: when(it.date), length: '', rating: '', extra: it.origin || '', summary: it.summary || '' },
            onOpen: () => this.read(it, libId, cat),
            raw: it,
        };
    }

    async getLibraryItems(libId, { start = 0, size = 60, kind = '', sort = 'date' } = {}) {
        if (!this._libs) await this.getLibraries();
        const cat = this.libraryKinds(libId) ? (kind || '@all') : '@all';
        const hours = /^\d+$/.test(String(sort)) ? sort : '';
        const d = await api(`${this.base}/items?${this._qs({ lib: libId, cat, start, size, ...(hours ? { hours } : {}) })}`);
        const items = d.items.map((it) => this.toItem(it, libId, cat));
        return { items, total: d.total };
    }

    async getHomeHubs() {
        const d = await api(`${this.base}/items?${this._qs({ lib: '@latest', size: HOME_MAX })}`);
        const items = d.items.map((it) => this.toItem(it, '@latest', '@all'));
        return items.length ? [{ title: this.kind === 'rss' ? `${this.name} 최신 글` : `${this.name} 최신 뉴스`, source: this.name,
            items, more: `#/library/${this.id}/@latest` }] : [];
    }

    /** 최신 목록(받아 둔 피드)에서 제목·요약으로 찾는다 */
    async search(query) {
        const words = String(query || '').toLowerCase().split(/\s+/).filter(Boolean);
        if (!words.length) return [];
        const d = await api(`${this.base}/items?${this._qs({ lib: '@latest', size: 200 })}`);
        const hits = d.items.filter((it) => { const t = `${it.title} ${it.summary} ${it.origin}`.toLowerCase(); return words.every((w) => t.includes(w)); });
        return hits.length ? [{ title: `${this.kind === 'rss' ? 'RSS' : '뉴스'} · ${this.name}`, items: hits.slice(0, 40).map((it) => this.toItem(it, '@latest', '@all')) }] : [];
    }

    read(it, libId, cat) {
        openArticle({ title: this.name, sub: it.origin || '', load: (id) => this._load(id, libId, cat), listenNext: false }, it.id);
    }

    async _load(id, libId, cat) {
        const d = await api(`${this.base}/item?${this._qs({ lib: libId, cat, id })}`);
        const it = d.item;
        const paras = String(it.summary || '').split(/\n{2,}/).map((t) => t.trim()).filter(Boolean);
        const nodes = paras.length ? paras.map((t) => h('p', { text: t }))
            : [h('p', { class: 'muted', text: '피드에 본문이 없습니다. [원문]으로 기사를 열어 주세요.' })];
        return {
            title: it.title, kicker: it.origin, sub: it.origin,
            meta: [it.author !== it.origin && it.author, when(it.date)].filter(Boolean).join(' · '),
            cover: it.image, nodes, url: it.link,
            notice: it.link && paras.join('').length < 400 ? '피드에는 앞부분만 있습니다.' : '',
            source: it.origin ? `출처: ${it.origin}` : '',
            // 이전 = 더 최근 기사, 다음 = 그 전 기사 (목록 순서대로)
            prev: d.newer, next: d.older,
        };
    }
}
