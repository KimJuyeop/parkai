"""보드 정보: device_id, 보드 IP, 보드 모델."""

from __future__ import annotations

import hashlib
import ipaddress
import shutil
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit


def device_id() -> str:
    """바뀌지 않는 보드 식별자. 칩 시리얼 -> machine-id -> 호스트명 순."""
    for p in ("/proc/device-tree/serial-number", "/etc/machine-id"):
        try:
            raw = Path(p).read_bytes().strip(b"\0\n ")
            if raw:
                return hashlib.sha1(raw).hexdigest()[:12]
        except OSError:
            continue
    return hashlib.sha1(socket.gethostname().encode()).hexdigest()[:12]


def board_model() -> str:
    try:
        return Path("/proc/device-tree/model").read_text().strip("\0\n ")
    except OSError:
        return "pc"


# CPU 사용률은 '직전에 잰 때부터 지금까지' 의 평균이다. 저장 직후처럼 간격이 아주 짧은데
# 마침 그 순간 보드가 바쁘면(설정 저장·워커 설정 반영·판정 주기가 겹침) 100% 로 튀어 보여,
# 시스템에 영향을 주는 것처럼 보였다 (2026-12-09). 화면 여러 개가 번갈아 재도 간격이 짧아진다.
# 그래서 CPU_MIN_WINDOW 초보다 짧으면 직전 값을 그대로 준다
CPU_MIN_WINDOW = 2.0
_cpu_prev: tuple[int, int, float] | None = None  # (쉰 시간, 전체, 잰 시각 monotonic)
_cpu_last: float | None = None


def _read_cpu() -> tuple[int, int] | None:
    """(쉰 시간, 전체) /proc/stat 첫 줄 (jiffies, 모든 코어 합)."""
    try:
        vals = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
    except (OSError, ValueError):
        return None
    return vals[3] + (vals[4] if len(vals) > 4 else 0), sum(vals)


def _cpu_percent() -> float | None:
    """직전 측정 이후 CPU 사용률(%, 모든 코어 평균). 첫 호출은 부팅 이후 평균.
    직전 측정이 CPU_MIN_WINDOW 초 안이면 직전 값을 준다 (순간 튐 방지)."""
    global _cpu_prev, _cpu_last
    now = time.monotonic()
    if _cpu_prev is not None and _cpu_last is not None and now - _cpu_prev[2] < CPU_MIN_WINDOW:
        return _cpu_last
    cur = _read_cpu()
    if cur is None:
        return None
    idle, total = cur
    prev, _cpu_prev = _cpu_prev, (idle, total, now)
    d_idle, d_total = (idle - prev[0], total - prev[1]) if prev else (idle, total)
    _cpu_last = round(100 * (1 - d_idle / d_total), 1) if d_total > 0 else None
    return _cpu_last


def _memory_mb() -> tuple[int, int] | None:
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0])  # kB
        total, avail = info["MemTotal"], info.get("MemAvailable", info["MemFree"])
        return (total - avail) // 1024, total // 1024
    except (OSError, KeyError, ValueError):
        return None


def _temperature_c() -> float | None:
    for p in sorted(Path("/sys/class/thermal").glob("thermal_zone*/temp")):
        try:
            return round(int(p.read_text().strip()) / 1000, 1)
        except (OSError, ValueError):
            continue
    return None


def resources(storage_dir: Path) -> dict:
    """웹 상태 줄용 자원 사용량. 읽을 수 없는 값은 None (PC 개발 환경 등)."""
    mem = _memory_mb()
    try:
        du = shutil.disk_usage(storage_dir if storage_dir.exists() else storage_dir.parent)
        disk = {"used_mb": du.used // 2**20, "total_mb": du.total // 2**20}
    except OSError:
        disk = None
    return {
        "cpu_percent": _cpu_percent(),
        "memory": {"used_mb": mem[0], "total_mb": mem[1]} if mem else None,
        "temperature_c": _temperature_c(),
        "storage": disk,
    }


def _route_src(host: str) -> str | None:
    """host 로 보낼 때 쓰일 이 보드의 IP. 경로가 없으면 None (실제로 패킷을 보내지 않음)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 1))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def _ipv4_host(url: str) -> str | None:
    """URL 의 호스트가 IPv4 주소일 때만 돌려준다 (이름이면 DNS 를 기다리게 되므로 쓰지 않는다)."""
    try:
        host = urlsplit(url).hostname
        return host if host and ipaddress.ip_address(host).version == 4 else None
    except ValueError:
        return None


def board_ip(server_url: str = "") -> str:
    """서버 전송에 실을 보드 IP: 서버로 나가는 인터페이스의 IP.

    현장은 인터넷이 없어 기본 게이트웨이를 안 둘 수 있다. 기본 경로로만 찾으면 그때 0.0.0.0 이 나가므로
    서버 주소로 먼저 찾고, 서버 주소가 없거나 이름이면 기본 경로 쪽 IP 를 쓴다.
    """
    for host in (_ipv4_host(server_url), "10.255.255.255"):
        if host and (ip := _route_src(host)):
            return ip
    return "0.0.0.0"
