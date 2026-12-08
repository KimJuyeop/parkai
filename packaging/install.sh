#!/bin/sh
# parkai 설치 스크립트 (초안)
#
# 번들 안에서 실행:   sudo ./install.sh [--board 보드명]
# 네트워크 없이 번들 안의 파일만으로 설치한다.
#
# TODO
#  - 보드 판별 후 보드 프로필 선택
#  - X-LINUX-AI 설치 여부 확인 (오프라인 .deb 포함 여부 결정 후)
#  - 고정 IP 설정, SSH 정책 (root 비밀번호는 6단계에서 없을 때 정할지 묻는다. 기본 건너뜀)
#  - sha256 검증
set -eu

APP=parkai
PREFIX=/opt/$APP
DATA=/var/lib/$APP
HERE=$(cd "$(dirname "$0")" && pwd)
VERSION=$(cat "$HERE/VERSION")
BOARD=""

while [ $# -gt 0 ]; do
  case "$1" in
    --board) BOARD="$2"; shift 2 ;;
    *) echo "알 수 없는 옵션: $1"; exit 1 ;;
  esac
done

[ "$(id -u)" -eq 0 ] || { echo "root로 실행하세요 (su -)"; exit 1; }

echo "[1/6] 계정과 폴더"
id $APP >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin $APP
mkdir -p "$PREFIX" "$DATA/models" "$DATA/results"

echo "[2/6] 프로그램 복사 ($VERSION)"
DEST="$PREFIX/$VERSION"
rm -rf "$DEST"
mkdir -p "$DEST"
cp -r "$HERE/app/." "$DEST/"

echo "[3/6] Python 환경 (오프라인 wheel)"
# 시스템 패키지(OpenCV, numpy, stai_mpu)를 그대로 쓰기 위해 --system-site-packages
python3 -m venv --system-site-packages "$DEST/venv"
# 라이브러리는 번들에 고정한 버전을 venv 에 깐다. --ignore-installed 가 없으면 보드 시스템에 이미 있는
# fastapi·pydantic 등을 그대로 써서 보드마다 버전이 달라진다 (첫 현장 보드: 시스템의 fastapi 0.161.1 을 씀)
"$DEST/venv/bin/pip" install --no-index --find-links "$HERE/wheels" --ignore-installed -r "$HERE/requirements-board.txt"
# 소스 폴더가 아니라 미리 만든 wheel 을 설치한다 (소스 설치는 setuptools 가 필요한데 오프라인 번들에 없음).
# 의존성은 위에서 깔았고 numpy·OpenCV 는 시스템 것을 쓰므로 --no-deps
"$DEST/venv/bin/pip" install --no-index --find-links "$HERE/wheels" --no-deps parkai
"$DEST/venv/bin/python" -c "import fastapi, pydantic; print('라이브러리:', 'fastapi', fastapi.__version__, 'pydantic', pydantic.VERSION)"

echo "[4/6] 설정"
if [ ! -f "$DATA/config.json" ]; then
  cp "$HERE/app/examples/config.default.json" "$DATA/config.json"
fi
if [ -n "$BOARD" ]; then
  "$DEST/venv/bin/python" - "$DATA/config.json" "$BOARD" <<'EOF'
import json, sys
p, board = sys.argv[1:]
c = json.load(open(p, encoding="utf-8"))
c.setdefault("site", {})["board_name"] = board
json.dump(c, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
EOF
fi
chown -R $APP:$APP "$DATA"
chmod 600 "$DATA/config.json"

echo "[5/6] 서비스"
PREV=$(readlink "$PREFIX/current" 2>/dev/null || true)
# 시스템 로그는 RAM 에만, 50MB 까지 (SD카드에 쓰지 않음)
mkdir -p /etc/systemd/journald.conf.d
cp "$HERE/journald/parkai.conf" /etc/systemd/journald.conf.d/parkai.conf
systemctl restart systemd-journald || true
if [ -n "$PREV" ] && [ "$PREV" != "$DEST" ]; then ln -sfn "$PREV" "$PREFIX/previous"; fi
ln -sfn "$DEST" "$PREFIX/current"
# SD 용량: 지금 것과 최근 2개만 남긴다 (current·previous 가 가리키는 폴더는 남김).
# 빌드 폴더(숫자로 시작: 0.1.0, 0.1.0-20261123-ed076b4)만 지운다. dev 처럼 손으로 만든 폴더는 건드리지 않는다
for d in $(ls -1dt $(find "$PREFIX" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*') | tail -n +4); do
  [ "$d" = "$DEST" ] || [ "$d" = "$PREV" ] || rm -rf "$d"
done
cp "$HERE/systemd/"*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now parkai-worker parkai-web
systemctl restart parkai-worker parkai-web

echo "[6/6] 보드 root 비밀번호"
# ST 기본 이미지는 root 비밀번호가 없어 같은 망의 누구나 SSH 로 root 접속이 된다. 없으면 정할지 묻는다.
# 기본은 건너뜀(Enter): 보드 SSH 설정을 시험 보드에서 확인하기 전에는 원격 현장 접속이 막힐 수 있어서.
# 비밀번호 칸: /etc/passwd 가 x 면 /etc/shadow 에 있다
root_pw_field() {
  f=$(awk -F: '$1=="root"{print $2}' /etc/passwd)
  if [ "$f" = "x" ] && [ -r /etc/shadow ]; then f=$(awk -F: '$1=="root"{print $2}' /etc/shadow); fi
  printf '%s' "$f"
}
if [ -n "$(root_pw_field)" ]; then
  echo "있음 (그대로 둠)"
elif [ -t 0 ]; then
  echo "root 비밀번호가 없습니다 (ST 기본 이미지). 같은 망의 누구나 SSH 로 root 접속이 됩니다"
  printf "지금 정할까요? [y/N] "
  read -r ans || ans=""
  case "$ans" in
    y|Y)
      if passwd root; then
        echo "정했습니다. 이 창은 닫지 말고 새 창에서 ssh root@<보드 IP> 로 새 비밀번호 접속을 확인하세요"
        echo "새 창 접속이 안 되면 이 창에서 되돌리기: passwd -d root"
      else
        echo "경고: root 비밀번호를 정하지 못했습니다. 나중에 passwd root 로 정하세요"
      fi
      ;;
    *) echo "건너뜀 (나중에 passwd root 로 정할 수 있음)" ;;
  esac
else
  echo "경고: root 비밀번호가 없습니다 (입력 창이 없어 건너뜀). ssh 로 들어가 passwd root 로 정하세요"
fi

echo "설치 완료: $VERSION  (웹: http://<보드 IP>/)"
if [ -n "$PREV" ] && [ "$PREV" != "$DEST" ]; then
  echo "이전 빌드: $(basename "$PREV")"
  echo "되돌리기: ln -sfn \$(readlink $PREFIX/previous) $PREFIX/current && systemctl restart parkai-worker parkai-web"
fi
