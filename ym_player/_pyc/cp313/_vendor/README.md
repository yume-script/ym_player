# 함께 넣은 외부 코드

## epg2xml
- 출처: https://github.com/epg2xml/epg2xml (commit 48b0dd15d9ce1948095de95a7256288049928bbd)
- 라이선스: BSD 3-Clause (epg2xml/LICENSE)
- 고친 것 없음. `ym_player/epgmaker.py`가 `python -m epg2xml`로 따로 실행한다 (PYTHONPATH에 이 폴더).
  PyPI에 없고 git으로만 설치되는데 도커 이미지에 git이 없어서 그대로 넣었다.
- 필요한 패키지: requests, beautifulsoup4 (requirements.txt)
