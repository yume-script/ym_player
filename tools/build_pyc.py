# -*- coding: utf-8 -*-
"""배포용 .pyc 빌드 - ym_player 패키지의 .py 원본을 소스 없는 .pyc로 바꿔 dist/에 담는다.

  쓰는 법:   python tools/build_pyc.py            # -> dist/ym_player/
             python tools/build_pyc.py --out /어디/ym_player

  하는 일:
    1) ym_player/ 를 통째로 복사한다 (web/·data/·_vendor/ 등 .py 아닌 파일은 그대로).
    2) 모든 foo.py 를 바로 옆에 foo.pyc (소스 없는 형태)로 컴파일하고, foo.py 와 __pycache__ 는 지운다.
    3) 결과 폴더는 'python -m ym_player' 로 바로 돌아가는, .py 가 없는 패키지가 된다.

  꼭 알아둘 점:
    * .pyc 는 파이썬 버전마다 다르다. 배포 대상과 '같은 파이썬 버전'으로 빌드해야 한다.
      (도커는 python:3.12 - 그 버전으로 빌드하려면 docs 참고. 지금 이 파이썬 버전이 아래에 찍힌다.)
    * .pyc 는 전용 도구로 비교적 쉽게 역컴파일된다 - 함부로 못 고치게 막는 정도이지, 완전한 보호는 아니다.
    * 이렇게 배포하면 화면의 'git 업데이트'(selfupdate)는 동작하지 않는다. 폴더를 통째로 바꿔 업데이트한다.
"""
import argparse
import os
import py_compile
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "ym_player")


def build(out_dir):
    if not os.path.isdir(SRC):
        sys.exit(f"패키지를 찾지 못함: {SRC}")
    out_dir = os.path.abspath(out_dir)
    if os.path.commonpath([out_dir, SRC]) == SRC:
        sys.exit("출력 폴더를 패키지 안에 두지 마세요.")

    # 1) 통째로 복사 (__pycache__ 는 빼고)
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    shutil.copytree(SRC, out_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    # 2) .py -> 옆자리 .pyc (소스 없는 형태), 그리고 .py 지우기
    n_py = n_err = 0
    errors = []
    for base, _dirs, files in os.walk(out_dir):
        for name in files:
            if not name.endswith(".py"):
                continue
            src_py = os.path.join(base, name)
            dst_pyc = src_py + "c"  # foo.py -> foo.pyc (같은 폴더, 레거시 위치 = 소스 없이 로드됨)
            try:
                py_compile.compile(
                    src_py,
                    cfile=dst_pyc,
                    doraise=True,
                    optimize=0,  # python -m ym_player 기본 동작과 같게 (assert 유지)
                    invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
                )
                os.remove(src_py)
                n_py += 1
            except py_compile.PyCompileError as e:
                n_err += 1
                errors.append(f"  {os.path.relpath(src_py, out_dir)}: {e.msg}")

    # 3) 혹시 남은 __pycache__ 정리
    for base, dirs, _files in os.walk(out_dir):
        if "__pycache__" in dirs:
            shutil.rmtree(os.path.join(base, "__pycache__"), ignore_errors=True)

    v = sys.version_info
    print(f"빌드 완료: {out_dir}")
    print(f"  .pyc 로 바꾼 파일: {n_py}개" + (f", 실패 {n_err}개" if n_err else ""))
    print(f"  빌드에 쓴 파이썬: {v.major}.{v.minor}.{v.micro}  <- 배포 대상도 반드시 {v.major}.{v.minor} 여야 함")
    if errors:
        print("  [컴파일 실패]")
        print("\n".join(errors))
        sys.exit(1)
    left = [
        os.path.relpath(os.path.join(b, f), out_dir)
        for b, _d, fs in os.walk(out_dir) for f in fs if f.endswith(".py")
    ]
    if left:
        print("  [경고] 아직 .py 가 남아 있음: " + ", ".join(left))
    print()
    print("확인:  python -m py_compile 없이 바로 ->  (상위 폴더에서) python -m ym_player")


def main():
    ap = argparse.ArgumentParser(description="배포용 .pyc 빌드 (ym_player)")
    ap.add_argument("--out", default=os.path.join(ROOT, "dist", "ym_player"),
                    help="출력 폴더 (기본: dist/ym_player)")
    build(ap.parse_args().out)


if __name__ == "__main__":
    main()
