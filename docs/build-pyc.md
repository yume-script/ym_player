# 소스 숨기고 배포하기 (.pyc 빌드)

`ym_player` 패키지의 파이썬 **원본(.py)을 소스 없는 .pyc로 바꿔** 배포본을 만듭니다.
받는 사람이 코드를 쉽게 **고치지 못하게** 하는 용도입니다.

> **먼저 알아두세요.**
> - `.pyc`는 전용 도구로 **비교적 쉽게 역컴파일**됩니다. 함부로 못 고치게 막는 정도이지 완전한 보호가 아닙니다.
> - GitHub 저장소가 **공개(public)** 상태라면, 누구나 원본을 받을 수 있으므로 `.pyc` 배포의 보호 효과는 거의 없습니다.
>   정말 숨기려면 저장소를 **비공개(private)** 로 두세요.
> - `.pyc`는 **파이썬 버전마다 다릅니다.** 배포 대상과 **같은 파이썬 버전**으로 빌드해야 합니다.
> - 이렇게 배포하면 화면의 **'git 업데이트'(설정 > 상태 > 업데이트)는 동작하지 않습니다.** 폴더를 통째로 바꿔 업데이트합니다.

## 빌드

저장소 루트에서:

```bash
python tools/build_pyc.py          # -> dist/ym_player/
```

- `dist/ym_player/`에 `.py`가 하나도 없는 패키지가 생깁니다(웹 화면·데이터·라이선스 파일은 그대로).
- 다른 곳에 만들려면: `python tools/build_pyc.py --out /원하는/경로/ym_player`
- 빌드에 쓴 파이썬 버전이 화면에 찍힙니다. **그 버전이 곧 배포 대상 버전**입니다.

## venv(권장) 설치본에 적용

기존 설치 폴더의 `ym_player/`를 빌드한 것으로 바꿉니다.

```bash
# 배포 대상과 같은 파이썬으로 빌드 (예: 3.12면 python3.12)
python3.12 tools/build_pyc.py

# 설치 폴더에서 원본 패키지를 .pyc 패키지로 교체
rm -rf /설치경로/ym_player
cp -r dist/ym_player /설치경로/ym_player

# 평소대로 실행
/설치경로/.venv/bin/python -m ym_player
```

`requirements.txt`의 의존성은 그대로 `.venv`에 깔려 있어야 합니다(이건 숨기는 대상이 아닙니다).

## 도커 설치본에 적용

도커 이미지는 `python:3.12` 기준이므로 **3.12로 빌드**해야 합니다. 이미지 안에서 빌드하는 게 가장 확실합니다.

```bash
# 3.12 컨테이너 안에서 빌드해 dist 를 꺼낸다
docker run --rm -v "$PWD":/w -w /w python:3.12-slim python tools/build_pyc.py --out /w/dist/ym_player
```

그런 다음 `Dockerfile`의 `COPY ym_player ./ym_player` 를 `COPY dist/ym_player ./ym_player` 로 바꿔 빌드하면,
이미지 안에 `.pyc`만 들어갑니다.

## 확인

빌드 폴더의 **상위**에서:

```bash
cd dist && python -m ym_player     # 평소처럼 기동되면 성공 (.py 없이 .pyc 로 돎)
```
