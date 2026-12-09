"""진단 파일 (화면 '점검 → 진단 파일 내려받기'): 로그·상태·보드 정보·설정을 ZIP 하나로.

현장 문의 때 SSH 없이 원인을 받아 보려고 만든다 (2026-12-09). 로그인이 없어 같은 망의 누구나 받을 수 있으므로
비밀번호는 넣지 않는다: 설정의 비밀번호 칸은 비우고, 주소에 직접 적은 비밀번호(password=…, user:pass@)는
로그·상태·설정 어디에 있든 *** 로 가린다. 로그는 RAM 에만 있어 이번 부팅 이후 것만 있다.
"""

from __future__ import annotations

import hashlib
import io
import json
import platform
import re
import socket
import subprocess
import zipfile
from datetime import datetime
from pathlib import Path

LOG_UNITS = {"worker.log": "parkai-worker", "web.log": "parkai-web"}
LOG_MAX_LINES = 50000  # 로그는 RAM 50MB 상한(journald). 10분 요약 + 실패 묶음이라 보통 훨씬 적다

_SECRET_PATTERNS = (
    # 주소 안의 비밀번호 값: ?user=admin&password=admin, &pwd=, &pass=
    (re.compile(r"(?i)([?&;](?:password|passwd|pwd|pass|pw)=)[^&\s\"'#]*"), r"\1***"),
    # 주소의 계정 부분: http://user:pass@host
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^/\s:@]+:)[^@\s/]+@"), r"\1***@"),
    # JSON 의 비밀번호 칸 (빈 값은 그대로 둬서 '비어 있음' 이 보이게)
    (re.compile(r'(?i)("password"\s*:\s*")[^"]+(")'), r"\1***\2"),
)


def mask_secrets(text: str) -> str:
    for pat, rep in _SECRET_PATTERNS:
        text = pat.sub(rep, text)
    return text


def _run(cmd: list[str], timeout: float = 15) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"({' '.join(cmd[:2])} 실행 실패: {e})\n"
    out = r.stdout
    if r.returncode != 0 and r.stderr.strip():
        out += f"({cmd[0]} 오류: {r.stderr.strip()[:300]})\n"
    return out


def journal(unit: str) -> str:
    """이번 부팅 이후 서비스 로그. 웹 계정이 읽으려면 systemd-journal 그룹이어야 한다 (install.sh)."""
    out = _run(["journalctl", "-u", unit, "-b", "--no-pager", "-o", "short-iso", "-n", str(LOG_MAX_LINES)])
    if "No journal files were found" in out or "insufficient permissions" in out.lower():
        out += "(로그를 읽을 권한이 없습니다. 설치 스크립트를 다시 실행하면 웹 계정에 권한이 생깁니다)\n"
    return out


def _os_name() -> str:
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip('"')
    except OSError:
        pass
    return platform.platform()


def _uptime() -> str:
    try:
        sec = int(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return "알 수 없음"
    d, rest = divmod(sec, 86400)
    return f"{d}일 {rest // 3600}시간 {rest % 3600 // 60}분"


def model_text(models_dir: Path | None, name: str | None) -> str:
    """모델 이름 · 화면 이름 · 파일 지문(sha256 앞 8자리). 구조·학습 방법은 넣지 않는다.
    지문으로 우리는 정확히 어떤 model.nb 인지 안다 (models/README.md 에 지문별 기록)."""
    if not name:
        return "(없음)"
    d = (models_dir or Path("/nonexistent")) / name
    label = ""
    try:
        label = str(json.loads((d / "model.json").read_text(encoding="utf-8")).get("label", ""))
    except (OSError, ValueError):
        pass
    try:
        h = hashlib.sha256()
        with open(d / "model.nb", "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        sha = h.hexdigest()[:8]
    except OSError:
        sha = "model.nb 없음"
    return f"{name} ({', '.join(x for x in (label, sha) if x)})"


def system_text(info: dict, models_dir: Path | None = None) -> str:
    """보드 정보 (사람이 읽는 글). info 는 웹 /api/v1/system 과 같은 값."""
    now = datetime.now().astimezone()
    lines = [
        f"만든 시각   {now:%Y-%m-%d %H:%M:%S %Z (%z)}",
        f"보드 이름   {socket.gethostname()}",
        f"버전        {info.get('version')}",
        f"보드        {info.get('board_model')} · 장치 ID {info.get('device_id')}",
        f"보드 IP     {info.get('board_ip')}",
        f"담당 보드   {info.get('site', {}).get('board_name') or '(비어 있음: 모든 카메라 처리)'}",
        f"검출 모델   {model_text(models_dir, info.get('model'))}",
        f"OS          {_os_name()} · 커널 {platform.release()}",
        f"켜진 시간   {_uptime()}",
        f"자원        {json.dumps(info.get('resources'), ensure_ascii=False)}",
        f"설정 경고   {info.get('config_warning') or '없음'}",
        "",
        "== timedatectl ==",
        _run(["timedatectl"]).rstrip(),
        "",
        "== ip -br addr ==",
        _run(["ip", "-br", "addr"]).rstrip(),
        "",
    ]
    return "\n".join(lines)


def build_zip(
    info: dict, config_json: str, status_path: Path, models_dir: Path | None = None
) -> tuple[str, bytes]:
    """(파일 이름, ZIP 내용). 글은 모두 비밀번호를 가린 뒤 담는다."""
    files = {name: journal(unit) for name, unit in LOG_UNITS.items()}
    files["system.txt"] = system_text(info, models_dir)
    files["config.json"] = config_json
    files["status.json"] = status_path.read_text(encoding="utf-8") if status_path.exists() else "{}\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, mask_secrets(text))
    host = re.sub(r"[^A-Za-z0-9_.-]", "_", socket.gethostname()) or "board"
    name = f"parkai-diag-{host}-{datetime.now().astimezone():%Y%m%d_%H%M}.zip"
    return name, buf.getvalue()
