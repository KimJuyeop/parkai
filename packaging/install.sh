#!/bin/sh
# parkai 설치: 새 보드 준비부터 업데이트까지 이 스크립트 하나로 한다.
#
# 번들 안에서 root 로:
#   ./install.sh [--board 보드명] [--config 설정.json] [--tz 시간대] [--no-apt] [--any-os]
#                [--ip 주소[/길이] [--netmask 마스크] --gateway 게이트웨이 [--dns DNS]] [--dhcp]
#
# - 새 보드 (STM32MP257F-DK 등 STM32MP25, ST Starter Package mpu-v26.06.10 을 구운 것, 인터넷 됨): 시계를 맞추고
#   시스템 패키지(OpenCV 등)와 X-LINUX-AI(NPU)를 apt 로 깔고, 프로그램·모델·설정·서비스까지 한 번에 설치한다
# - 업데이트 (현장, 인터넷 없음): 시스템 패키지가 이미 있으면 apt 는 건너뛰고 번들 파일만으로 설치한다
# - 다시 실행해도 된다 (이미 된 것은 건너뜀). 설정·기록 이미지(/var/lib/parkai)는 유지한다
#
#   --board 보드명   담당 보드 이름 (카메라의 담당 보드와 비교. 비우면 모든 카메라 처리)
#   --config 파일    이 설정 파일을 넣는다 (웹 '설정 파일 내보내기' 파일이나 다른 보드의 config.json).
#                    지금 설정은 config.json.before-<시각> 으로 남긴다
#   --tz 시간대      보드 시간대 (기본 Asia/Seoul). 기록 이미지 이름·로그 시각이 이 시간대로 찍힌다
#   --no-apt         시스템 패키지를 설치하지 않는다 (없으면 멈춤)
#   --any-os         OS 판(첫 현장 보드와 같은 mpu-v26.06.10, 저장소 6.2.x)을 확인하지 않는다
#   --ip 주소        유선 랜을 고정 IP 로 (예: --ip 192.168.0.50/16 --gateway 192.168.0.1). 길이 대신
#                    --netmask 255.255.0.0 도 된다 (둘 다 없으면 /24). --dns 를 안 주면 게이트웨이
#   --dhcp           고정 IP 를 지우고 DHCP 로 되돌린다
#   (고정 IP·DHCP 는 설치가 다 끝난 맨 마지막에, 확인을 받고 적용한다. SSH 로 접속 중이면 그 자리에서 끊긴다)
#
# 시험용으로 설치 위치를 바꿀 수 있다: PARKAI_PREFIX, PARKAI_DATA, PARKAI_RUN, PARKAI_ETC
#
# TODO: SSH 정책, 번들 sha256 확인
set -eu

APP=parkai
PREFIX=${PARKAI_PREFIX:-/opt/$APP}
DATA=${PARKAI_DATA:-/var/lib/$APP}
RUN=${PARKAI_RUN:-/run/$APP}
ETC=${PARKAI_ETC:-/etc}
HERE=$(cd "$(dirname "$0")" && pwd)
VERSION=$(cat "$HERE/VERSION")
BOARD=""
CONFIG_IN=""
NO_APT=0
ANY_OS=0
TZ_WANT=Asia/Seoul
NET_IP=""
NET_MASK=""
NET_GW=""
NET_DNS=""
NET_DHCP=0

while [ $# -gt 0 ]; do
  case "$1" in
    --board) BOARD="$2"; shift 2 ;;
    --config) CONFIG_IN=$(cd "$(dirname "$2")" && pwd)/$(basename "$2"); shift 2 ;;
    --no-apt) NO_APT=1; shift ;;
    --any-os) ANY_OS=1; shift ;;
    --tz) TZ_WANT="$2"; shift 2 ;;
    --ip) NET_IP="$2"; shift 2 ;;
    --netmask) NET_MASK="$2"; shift 2 ;;
    --gateway) NET_GW="$2"; shift 2 ;;
    --dns) NET_DNS="$2"; shift 2 ;;
    --dhcp) NET_DHCP=1; shift ;;
    *) echo "알 수 없는 옵션: $1"; exit 1 ;;
  esac
done

[ "$(id -u)" -eq 0 ] || { echo "root로 실행하세요 (su -)"; exit 1; }
if [ -n "$CONFIG_IN" ] && [ ! -f "$CONFIG_IN" ]; then echo "설정 파일이 없습니다: $CONFIG_IN"; exit 1; fi

N=0
# 고정 IP 값은 설치를 시작하기 전에 검사한다 (틀린 값이면 아무것도 하지 않고 멈춤)
NET_ADDR=""
if [ -n "$NET_IP" ]; then
  [ "$NET_DHCP" -eq 0 ] || { echo "--ip 와 --dhcp 는 같이 쓸 수 없습니다"; exit 1; }
  NET_ADDR=$(python3 - "$NET_IP" "$NET_MASK" "$NET_GW" "$NET_DNS" <<'EOF'
import ipaddress, sys
ip, mask, gw, dns = sys.argv[1:5]
try:
    if "/" not in ip:
        ip = f"{ip}/{mask or 24}"
    elif mask:
        sys.exit("--ip 에 /길이 를 줬으면 --netmask 는 빼세요")
    iface = ipaddress.IPv4Interface(ip)
    if not gw:
        sys.exit("--gateway 가 필요합니다")
    g = ipaddress.IPv4Address(gw)
    d = ipaddress.IPv4Address(dns or gw)
except ValueError as e:
    sys.exit(f"고정 IP 값이 틀렸습니다: {e}")
if g not in iface.network:
    sys.exit(f"게이트웨이 {g} 가 {iface.network} 대역 밖입니다")
if iface.ip in (iface.network.network_address, iface.network.broadcast_address):
    sys.exit(f"{iface.ip} 는 대역의 첫 주소나 끝 주소라 쓸 수 없습니다")
print(iface.with_prefixlen, g, d)
EOF
) || exit 1
fi

TOTAL=10
step() { N=$((N + 1)); echo; echo "[$N/$TOTAL] $*"; }

echo "parkai $VERSION 설치"

step "보드 확인"
if [ -r /proc/device-tree/model ]; then echo "보드: $(tr -d '\0' < /proc/device-tree/model)"; else echo "보드: 알 수 없음"; fi
grep -E '^(PRETTY_NAME|VERSION_ID|BUILD_ID)=' /etc/os-release 2>/dev/null || true
grep -q "st,stm32mp25" /proc/device-tree/compatible 2>/dev/null \
  || echo "경고: STM32MP25 보드가 아닙니다. 설치는 하지만 NPU 모델이 돌지 않을 수 있습니다"
[ -e /dev/galcore ] || echo "경고: NPU 장치(/dev/galcore)가 없습니다"

step "OS·시스템 패키지 (OpenCV, numpy, X-LINUX-AI)"
# OS 는 첫 현장 보드와 같은 판이어야 한다: NPU 모델(model.nb)·NPU 드라이버·X-LINUX-AI 가 이 판에 맞춰져 있다.
# 2026-12-08 새 보드(ST 기본 이미지 openstlinux-24-10-18, 저장소 6.0)는 apt 가 실패했고, 6.0 AI 저장소에는
# python3-stai-mpu 가 없다 (docs/design.md '보드 준비'). 다른 판이면 다시 굽도록 멈춘다 (--any-os 로 무시)
OS_WANT="openstlinux-6.6-yocto-scarthgap-mpu-v26.06.10 (저장소 packages.openstlinux.st.com/6.2.1)"
APT_LISTS="$ETC/apt/sources.list $ETC/apt/sources.list.d/*.list"
# shellcheck disable=SC2086
if grep -qs "packages.openstlinux.st.com/6\.2" $APT_LISTS; then
  echo "OS 저장소: 6.2 (맞음)"
elif [ "$ANY_OS" -eq 1 ]; then
  echo "경고: OS 저장소가 6.2 가 아닙니다 (--any-os 라 계속)"
else
  echo "OS 가 첫 현장 보드와 다릅니다. 이 판에서는 NPU 패키지·모델이 맞지 않습니다"
  echo "  지금: $(grep -s '^VERSION_ID=' /etc/os-release | cut -d= -f2)"
  # shellcheck disable=SC2086
  echo "  저장소: $(grep -hs '^deb ' $APT_LISTS | head -2 | tr '\n' ' ')"
  echo "  필요: $OS_WANT"
  echo "ST STM32MP2 Starter Package (mpu-v26.06.10) 로 SD카드를 다시 구운 뒤 설치하세요"
  exit 1
fi
# 보드 Python 에 있어야 하는 것: OpenCV·numpy (시스템 패키지를 venv 에서 그대로 씀), venv·ensurepip (venv 만들기),
# zoneinfo (pydantic. Yocto 는 표준 모듈을 패키지별로 쪼개 python3-modules 가 없으면 빠짐),
# stai_mpu 와 OpenVX 실행부(libstai-mpu-ovx6: model.nb 를 NPU 로 돌림)
have_base() { python3 -c "import cv2, numpy, venv, ensurepip, zoneinfo" >/dev/null 2>&1; }
have_npu() { python3 -c "import stai_mpu" >/dev/null 2>&1 && dpkg -s libstai-mpu-ovx6 >/dev/null 2>&1; }
# 보드 시계: 새 보드는 시계가 틀려(2024-02-27) apt 가 저장소를 '아직 유효하지 않음' 으로 거부했다.
# 번들 만든 날보다 이르면 NTP 로, 안 되면 ST 저장소 응답의 시각(Date)으로 맞춘다
BUILD_DAY=$(echo "$VERSION" | sed -n 's/^[^-]*-\([0-9]\{8\}\)-.*/\1/p')
clock_ok() { [ -z "$BUILD_DAY" ] || [ "$(date -u +%Y%m%d)" -ge "$BUILD_DAY" ]; }
fix_clock() {
  clock_ok && return 0
  echo "보드 시계가 $(date -u '+%Y-%m-%d') 라 맞춥니다 (번들 만든 날 $BUILD_DAY 보다 이름)"
  timedatectl set-ntp true >/dev/null 2>&1 || true
  i=0
  while [ $i -lt 20 ] && ! clock_ok; do sleep 2; i=$((i + 2)); done
  if ! clock_ok; then
    t=$(python3 - <<'EOF' 2>/dev/null || true
import email.utils, urllib.error, urllib.request
req = urllib.request.Request("http://packages.openstlinux.st.com/6.2.1/", method="HEAD")
try:
    h = urllib.request.urlopen(req, timeout=10).headers
except urllib.error.HTTPError as e:  # 폴더라 403 이어도 Date 는 온다
    h = e.headers
print(email.utils.parsedate_to_datetime(h["Date"]).strftime("%Y-%m-%d %H:%M:%S"))
EOF
)
    [ -n "$t" ] && date -u -s "$t" >/dev/null 2>&1 || true
  fi
  if clock_ok; then echo "시계 맞춤: $(date -u '+%Y-%m-%d %H:%M') UTC"; else echo "경고: 시계를 맞추지 못했습니다"; fi
}
if have_base && have_npu; then
  echo "이미 있음"
elif [ "$NO_APT" -eq 1 ]; then
  echo "없음: OpenCV·numpy·Python 표준 모듈 또는 stai_mpu·OpenVX (--no-apt 라 설치하지 않음)"
  exit 1
else
  echo "없는 것을 apt 로 설치합니다 (인터넷 필요, 몇 분 걸림)"
  export DEBIAN_FRONTEND=noninteractive
  fix_clock
  # AI(NPU) 저장소: 첫 현장 보드와 같은 줄 (ST 기본 이미지에는 없음. 서명은 기본 저장소 키와 같음)
  AINPU_LIST="$ETC/apt/sources.list.d/extra.ainpu.packages.openstlinux.st.com.list"
  # shellcheck disable=SC2086
  if ! grep -qs "extra.packages.openstlinux.st.com/AINPU/6.2" $APT_LISTS; then
    mkdir -p "$ETC/apt/sources.list.d"
    echo "deb http://extra.packages.openstlinux.st.com/AINPU/6.2 scarthgap main" > "$AINPU_LIST"
    echo "AI 저장소 추가: $AINPU_LIST"
  fi
  if ! apt-get update > /tmp/parkai-apt-update.log 2>&1; then
    tail -5 /tmp/parkai-apt-update.log
    echo "apt-get update 실패 (위 오류). 인터넷 연결·보드 시계를 확인하세요"
    exit 1
  fi
  if ! have_base; then
    # 첫 평가보드에서 확인한 목록 (docs/design.md '보드 준비')
    apt-get install -y python3-opencv python3-pip python3-requests python3-pydantic python3-modules
  fi
  if ! have_npu; then
    # 첫 현장 보드에 깔린 X-LINUX-AI 6.2 패키지 (2026-12-08 dpkg -l 로 확인)
    apt-get install -y python3-libstai-mpu libstai-mpu6 libstai-mpu-ovx6 libovxkernels-gcnano \
      libstai-mpu-tools x-linux-ai-benchmark
  fi
  have_base || { echo "설치 실패: OpenCV·numpy·Python 표준 모듈"; exit 1; }
  have_npu || { echo "설치 실패: stai_mpu·OpenVX (libstai-mpu-ovx6)"; exit 1; }
fi
dpkg -s python3-libstai-mpu 2>/dev/null | grep -E '^Version' | sed 's/^/stai_mpu /' || true

step "계정·폴더·시간대"
id $APP >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin $APP
mkdir -p "$PREFIX" "$DATA/models" "$DATA/results"
# 웹 화면 '진단 파일' 이 서비스 로그를 읽게 한다 (journald 는 systemd-journal 그룹만 읽기 허용)
if getent group systemd-journal >/dev/null 2>&1 && ! id -nG $APP | grep -qw systemd-journal; then
  usermod -a -G systemd-journal $APP 2>/dev/null || addgroup $APP systemd-journal 2>/dev/null \
    || echo "경고: $APP 계정에 로그 읽기 권한을 주지 못했습니다 (진단 파일에 로그가 빠짐)"
fi
# 시간대: ST 이미지 기본은 UTC 라 한국에서는 기록 이미지 이름·로그 시각이 9시간 이르게 찍혔다 (2026-12-08).
# 바꾸기 전에 저장된 파일 이름은 그대로 남는다
if [ -e "/usr/share/zoneinfo/$TZ_WANT" ]; then
  if [ "$ETC" = /etc ] && timedatectl set-timezone "$TZ_WANT" 2>/dev/null; then :
  else ln -sf "/usr/share/zoneinfo/$TZ_WANT" "$ETC/localtime"; fi
  echo "시간대: $TZ_WANT (지금 $(date '+%Y-%m-%d %H:%M %Z'))"
else
  echo "경고: 보드에 시간대 자료(/usr/share/zoneinfo/$TZ_WANT)가 없어 바꾸지 못했습니다. 지금 $(date +%Z) 그대로"
fi

step "프로그램 복사 ($VERSION)"
DEST="$PREFIX/$VERSION"
rm -rf "$DEST"
mkdir -p "$DEST"
cp -r "$HERE/app/." "$DEST/"

step "Python 환경 (번들 wheel, 인터넷 안 씀)"
# 시스템 패키지(OpenCV, numpy, stai_mpu)를 그대로 쓰기 위해 --system-site-packages
python3 -m venv --system-site-packages "$DEST/venv"
# 라이브러리는 번들에 고정한 버전을 venv 에 깐다. --ignore-installed 가 없으면 보드 시스템에 이미 있는
# fastapi·pydantic 등을 그대로 써서 보드마다 버전이 달라진다 (첫 현장 보드: 시스템의 fastapi 0.161.1 을 씀)
"$DEST/venv/bin/pip" install -q --no-index --find-links "$HERE/wheels" --ignore-installed -r "$HERE/requirements-board.txt"
# 소스 폴더가 아니라 미리 만든 wheel 을 설치한다 (소스 설치는 setuptools 가 필요한데 오프라인 번들에 없음).
# 의존성은 위에서 깔았고 numpy·OpenCV 는 시스템 것을 쓰므로 --no-deps
"$DEST/venv/bin/pip" install -q --no-index --find-links "$HERE/wheels" --no-deps --ignore-installed parkai
PY="$DEST/venv/bin/python"
"$PY" -c "import fastapi, pydantic; print('라이브러리:', 'fastapi', fastapi.__version__, 'pydantic', pydantic.VERSION)"

step "검출 모델"
# 번들의 models/<이름>/ (model.json + model.nb) 을 넣는다. 같은 파일이면 건너뛰고, 번들에 없는 모델은 그대로 둔다
if [ -d "$HERE/models" ]; then
  for m in "$HERE"/models/*/; do
    [ -d "$m" ] || continue
    name=$(basename "$m")
    dst="$DATA/models/$name"
    same=1
    for f in "$m"*; do cmp -s "$f" "$dst/$(basename "$f")" || same=0; done
    if [ "$same" -eq 1 ]; then
      echo "$name: 이미 같음"
    else
      rm -rf "$dst.tmp" && cp -r "$m" "$dst.tmp" && rm -rf "$dst" && mv "$dst.tmp" "$dst"
      echo "$name: 설치"
    fi
  done
else
  echo "번들에 모델이 없습니다 (기존 모델 그대로)"
fi
# 이름을 바꾼 모델 (2026-12-09 yolov2t_hf → base-v1, parkai/core/config.py MODEL_RENAMES).
# 새 이름이 없으면 옛 폴더 이름을 바꾸고, 있으면 같은 파일일 때 옛 폴더를 지운다
rename_model() {
  old="$DATA/models/$1"; new="$DATA/models/$2"
  [ -d "$old" ] || return 0
  if [ ! -d "$new" ]; then mv "$old" "$new" && echo "$1 → $2 (이름 바꿈)"
  elif cmp -s "$old/model.nb" "$new/model.nb"; then rm -rf "$old" && echo "$1: $2 와 같은 모델이라 옛 이름 폴더를 지움"
  else echo "$1: $2 와 내용이 달라 그대로 둠"; fi
}
rename_model yolov2t_hf base-v1

step "설정"
# 설정 파일 검사: 읽히는지, 카메라 수, 비밀번호를 넣어야 할 곳 (비밀번호 없이 내보낸 파일)
check_config() {
  "$PY" - "$1" <<'EOF'
import sys
from parkai.core.config import load_config
try:
    c = load_config(sys.argv[1])
except (OSError, ValueError) as e:
    why = str(e).strip().splitlines()[0][:200] if str(e).strip() else type(e).__name__
    sys.exit(f"설정 파일 오류: {why}")
print(f"카메라 {len(c.cameras)}대, 담당 보드 '{c.site.board_name or '(모두)'}', 모델 {c.detection.model}")
need = [f"프로필 {n}" for n, p in c.camera_profiles.items()
        if p.auth != "none" and not p.password and any(x.profile == n and not x.own_account for x in c.cameras)]
need += [f"카메라 {x.ip}" for x in c.cameras
         if x.own_account and not x.password and c.camera_profiles[x.profile].auth != "none"]
if need:
    print("비밀번호를 넣어야 할 곳 (웹 시스템 설정·카메라 설정): " + ", ".join(need))
EOF
}
if [ -n "$CONFIG_IN" ]; then
  check_config "$CONFIG_IN" >/dev/null || { echo "설정 파일을 읽을 수 없습니다: $CONFIG_IN"; exit 1; }
  if [ -f "$DATA/config.json" ]; then
    keep="$DATA/config.json.before-$(date +%Y%m%d_%H%M%S)"
    cp -p "$DATA/config.json" "$keep"
    echo "지금 설정은 $keep 로 남김"
  fi
  cp "$CONFIG_IN" "$DATA/config.json"
  echo "넣음: $CONFIG_IN"
elif [ ! -f "$DATA/config.json" ]; then
  cp "$HERE/app/examples/config.default.json" "$DATA/config.json"
  echo "새 설정 (카메라·카메라 프로필·서버 주소 비어 있음, 웹 화면에서 설정)"
fi
if [ -n "$BOARD" ]; then
  "$PY" - "$DATA/config.json" "$BOARD" <<'EOF'
import json, sys
p, board = sys.argv[1:]
c = json.load(open(p, encoding="utf-8"))
c.setdefault("site", {})["board_name"] = board
json.dump(c, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
EOF
fi
# 설정 파일의 옛 모델 이름도 새 이름으로 (읽을 때도 바꾸지만, 파일·백업에 옛 이름이 남지 않게)
"$PY" - "$DATA/config.json" <<'EOF'
import json, os, sys
from parkai.core.config import MODEL_RENAMES
p = sys.argv[1]
try:
    c = json.load(open(p, encoding="utf-8"))
except (OSError, ValueError):
    sys.exit(0)
det = c.get("detection") if isinstance(c, dict) else None
old = det.get("model") if isinstance(det, dict) else None
if old in MODEL_RENAMES:
    det["model"] = MODEL_RENAMES[old]
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(p + ".tmp", p)
    print(f"설정의 모델 이름: {old} → {det['model']}")
EOF
# 읽히는 설정이면 백업(config.json.bak)도 같게 둔다. 깨진 설정이면 백업을 덮어쓰지 않는다 (웹이 백업으로 되살림)
if check_config "$DATA/config.json"; then
  cp "$DATA/config.json" "$DATA/config.json.bak"
else
  echo "경고: config.json 을 읽을 수 없습니다. 백업이 있으면 웹이 되살립니다"
fi
MODEL=$("$PY" -c "import sys; from parkai.core.config import load_config_safe; print(load_config_safe(sys.argv[1])[0].detection.model or '')" "$DATA/config.json" 2>/dev/null || true)
if [ -n "$MODEL" ] && [ ! -f "$DATA/models/$MODEL/model.nb" ]; then
  echo "경고: 설정의 모델 '$MODEL' 의 model.nb 가 없습니다 ($DATA/models/$MODEL). 워커가 시작하지 못합니다"
fi
chown -R $APP:$APP "$DATA"
chmod 600 "$DATA/config.json"
[ -f "$DATA/config.json.bak" ] && chmod 600 "$DATA/config.json.bak"

step "서비스"
PREV=$(readlink "$PREFIX/current" 2>/dev/null || true)
# 시스템 로그는 RAM 에만, 50MB 까지 (SD카드에 쓰지 않음)
mkdir -p "$ETC/systemd/journald.conf.d"
cp "$HERE/journald/parkai.conf" "$ETC/systemd/journald.conf.d/parkai.conf"
systemctl restart systemd-journald || true
if [ -n "$PREV" ] && [ "$PREV" != "$DEST" ]; then ln -sfn "$PREV" "$PREFIX/previous"; fi
ln -sfn "$DEST" "$PREFIX/current"
# SD 용량: 지금 것과 최근 2개만 남긴다 (current·previous 가 가리키는 폴더는 남김).
# 빌드 폴더(숫자로 시작: 0.1.0, 0.1.0-20261123-ed076b4)만 지운다. dev 처럼 손으로 만든 폴더는 건드리지 않는다
for d in $(ls -1dt $(find "$PREFIX" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*') | tail -n +4); do
  [ "$d" = "$DEST" ] || [ "$d" = "$PREV" ] || rm -rf "$d"
done
mkdir -p "$ETC/systemd/system"
cp "$HERE/systemd/"*.service "$ETC/systemd/system/"
systemctl daemon-reload
systemctl enable parkai-worker parkai-web
systemctl restart parkai-worker parkai-web

step "보드 root 비밀번호"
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

step "동작 확인 (최대 60초)"
# 워커가 새로 쓴 상태(status.json)와 웹 응답을 본다. 실패해도 설치는 끝난 것이라 멈추지 않고 알린다
OK=1
"$PY" - "$RUN/status.json" "$VERSION" <<'EOF' || OK=0
import json, os, sys, time, urllib.request
path, version = sys.argv[1:]
start = time.time()
st = None
while time.time() - start < 60:
    try:
        if os.path.getmtime(path) >= start:
            st = json.load(open(path, encoding="utf-8"))
            break
    except (OSError, ValueError):
        pass
    time.sleep(2)
bad = False
if st is None:
    print("워커: 60초 안에 상태가 나오지 않았습니다")
    bad = True
else:
    cams = st.get("cameras", {})
    ok = sum(1 for c in cams.values() if c.get("status") == "ok")
    print(f"워커: 빌드 {st.get('version')}, 모델 {st.get('model')}, 카메라 {ok}/{len(cams)}대 정상, 사이클 {st.get('cycle_sec')}초")
    for k, label in (("model_error", "모델 오류"), ("config_warning", "설정")):
        if st.get(k):
            print(f"  {label}: {st[k]}")
            bad = True
try:
    with urllib.request.urlopen("http://127.0.0.1/api/v1/system", timeout=5) as r:
        sysinfo = json.load(r)
    print(f"웹: 정상 (빌드 {sysinfo.get('version')})")
    bad = bad or sysinfo.get("version") != version
except Exception as e:
    print(f"웹: 응답 없음 ({e})")
    bad = True
sys.exit(1 if bad else 0)
EOF
if [ "$OK" -eq 0 ]; then
  echo "확인 필요: 워커 로그 (최근 15줄)"
  journalctl -u parkai-worker -n 15 --no-pager 2>/dev/null || true
fi

echo
echo "설치 완료: $VERSION  (웹: http://<보드 IP>/)"
if [ -n "$PREV" ] && [ "$PREV" != "$DEST" ]; then
  echo "이전 빌드: $(basename "$PREV")"
  echo "되돌리기: ln -sfn \$(readlink $PREFIX/previous) $PREFIX/current && systemctl restart parkai-worker parkai-web"
fi

# 고정 IP / DHCP (맨 마지막: 주소가 바뀌면 SSH 가 끊기므로). systemd-networkd 설정 파일 하나로 한다.
# 기본 설정(DHCP)보다 먼저 읽히도록 이름을 05- 로. 업데이트할 때 --ip 를 안 주면 그대로 둔다
NET_FILE="$ETC/systemd/network/05-parkai-wired.network"
if [ -n "$NET_ADDR" ] || [ "$NET_DHCP" -eq 1 ]; then
  IFACE=$(ip route show default 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}')
  [ -n "$IFACE" ] || IFACE=end0
  echo
  echo "[네트워크] 유선 랜($IFACE)"
  echo "지금: $(ip -4 -br addr show "$IFACE" 2>/dev/null | awk '{print $3}') (게이트웨이 $(ip route show default 2>/dev/null | awk '{print $3; exit}'))"
  if [ -n "$NET_ADDR" ]; then
    set -- $NET_ADDR
    echo "바꿀 값: $1, 게이트웨이 $2, DNS $3"
    echo "다시 접속: ssh root@${1%/*}"
  else
    echo "바꿀 값: DHCP (공유기가 주는 주소)"
  fi
  echo "주소를 잘못 넣어 접속이 안 되면 보드 화면(HDMI) 터미널에서:"
  echo "  rm $NET_FILE && networkctl reload && networkctl reconfigure $IFACE"
  ans=y
  if [ -t 0 ]; then
    printf "지금 적용할까요? SSH 로 접속 중이면 바로 끊깁니다 [y/N] "
    read -r ans || ans=""
  fi
  case "$ans" in
    y|Y)
      mkdir -p "$ETC/systemd/network"
      if [ -n "$NET_ADDR" ]; then
        cat > "$NET_FILE" <<EOF
# parkai install.sh --ip 로 만듦. 지우면 기본 설정(DHCP)으로 돌아간다
[Match]
Name=$IFACE

[Network]
Address=$1
Gateway=$2
DNS=$3
EOF
      else
        rm -f "$NET_FILE"
      fi
      if [ "$ETC" = /etc ]; then
        echo "적용합니다."
        networkctl reload && networkctl reconfigure "$IFACE"
      fi
      ;;
    *) echo "건너뜀 (네트워크는 그대로)" ;;
  esac
fi
