// 멀티캐스트 IPTV 소스 (집 안 IPTV 셋톱박스용 udp:// · rtp:// 방송). 화면·편성표·즐겨찾기는 IPTV와 같고
// 채널 목록은 관리자가 설정에 붙여 넣은 M3U, 재생은 서버가 멀티캐스트를 받아 MPEG-TS로 흘려 주는 주소 (udpcast.py).
import { IptvProvider } from './iptv.js';

export class UdpProvider extends IptvProvider {
    constructor(src) {
        super(src);
        this.api = `/api/udp/${encodeURIComponent(this.id)}`;
        this.chatUrl = '';
        this.chatAuto = false;
    }

    getPlayback(ch) {
        const { cur } = this.nowNext(ch);
        return {
            url: `${this.api}/live/${ch.key}`,
            proxyUrl: '',          // 이미 이 서버가 보내는 주소 - 다시 중계할 것이 없다
            kind: 'ts',
            live: true,
            title: ch.name,
            subtitle: cur ? cur[2] : (ch.group || ''),
            channel: ch,
            provider: this,
            altNote: '',
            alternate: null,
        };
    }
}
