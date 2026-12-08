"""스냅샷 입력: 실제 카메라(HTTP) 또는 재생(폴더)."""

from __future__ import annotations

import time
from pathlib import Path

import requests
from requests.auth import HTTPBasicAuth, HTTPDigestAuth

from ..core.config import Camera, CameraProfile

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
BUSY_WAITS = (0.5, 1.0)  # 이미지가 아닌 응답을 다시 받기 전 기다림 (초, 횟수만큼)


class SourceError(Exception):
    pass


class Unreachable(SourceError):
    """카메라가 연결되지 않거나 응답하지 않음. 같은 카메라의 다른 렌즈도 받을 수 없다고 본다.
    (인증 실패·서버 오류·이미지가 아닌 응답은 카메라는 살아 있으므로 SourceError)"""


URL_FIELDS = "{ip}, {ipaddress}, {port}, {channel}, {channel0}"


def describe_fetch_error(e: Exception, timeout: float) -> str:
    """requests 오류를 현장에서 읽을 수 있는 한국어로. 할 일(확인할 곳)을 같이 적는다.
    연결 시간 초과는 대개 카메라가 꺼졌거나 보드와 IP 대역이 달라 닿지 않는 것이다 (2026-12-08 사무실)."""
    text = str(e)
    if isinstance(e, requests.ConnectTimeout):
        return f"연결 시간 초과 ({timeout:g}초): 카메라 전원과 네트워크(IP 대역)를 확인하세요"
    if isinstance(e, requests.Timeout) or "Read timed out" in text:
        return f"응답 시간 초과 ({timeout:g}초): 카메라가 연결은 됐지만 사진을 보내지 않았습니다"
    if isinstance(e, requests.ConnectionError):
        low = text.lower()
        if "refused" in low:
            return "연결 거부: 카메라 IP와 포트를 확인하세요"
        if "unreachable" in low or "no route" in low:
            return "연결 안 됨: 카메라 네트워크(IP 대역)를 확인하세요"
        if "timed out" in low:
            return f"연결 시간 초과 ({timeout:g}초): 카메라 전원과 네트워크(IP 대역)를 확인하세요"
        return f"연결 실패: {text[:160]}"
    return text[:200]


def build_snapshot_url(template: str, cam: Camera, channel: int = 1) -> str:
    """스냅샷 URL 템플릿 치환. {ip}와 {ipaddress}는 같은 값, {channel}은 렌즈 번호(1부터),
    {channel0}은 0부터 (채널을 0부터 세는 기종용)."""
    try:
        return template.format(
            ip=cam.ip, ipaddress=cam.ip, port=cam.port, channel=channel, channel0=channel - 1
        )
    except (KeyError, IndexError, ValueError) as e:
        raise SourceError(f"스냅샷 URL 형식 오류 ({e}). 사용할 수 있는 값: {URL_FIELDS}") from e


def _looks_like_image(data: bytes) -> bool:
    return (
        data[:3] == b"\xff\xd8\xff"
        or data[:8] == b"\x89PNG\r\n\x1a\n"
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")  # IDIS 문서는 image/webp 라고 적혀 있다
    )


def image_media_type(data: bytes) -> str:
    if data[:4] == b"RIFF":
        return "image/webp"
    return "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"


class HttpSnapshotSource:
    def __init__(self, cam: Camera, profile: CameraProfile, timeout: float, retries: int, lens: int = 0):
        self.url = build_snapshot_url(profile.snapshot_url, cam, lens + 1)
        user, password = (cam.user, cam.password) if cam.own_account else (profile.user, profile.password)
        self.timeout = timeout
        self.retries = retries
        self.session = requests.Session()
        if profile.auth == "basic":
            self.session.auth = HTTPBasicAuth(user, password)
        elif profile.auth == "digest":
            self.session.auth = HTTPDigestAuth(user, password)

    def fetch(self, retry: bool = True) -> tuple[bytes, str | None]:
        """retry=False 면 한 번만 시도한다 (지난 주기에 응답 없던 카메라: 주기 전체가 늘어나지 않게).

        이미지가 아닌 응답(IDIS returnCode=301 등)은 BUSY_WAITS 만큼 기다렸다 다시 받는다.
        다른 장치의 스냅샷 요청과 겹칠 때 카메라가 가끔 거절한다 (현장 하루: 카메라별 사이클의 0.2~4.7%,
        0.5초 뒤 한 번 더 받기로 약 90% 줄었고, 남은 것을 위해 1초 뒤 한 번 더)."""
        last: Exception | None = None
        down = False
        attempts = self.retries + 1 if retry else 1
        busy_waits = list(BUSY_WAITS) if retry else []
        tries = 0
        while True:
            try:
                r = self.session.get(self.url, timeout=self.timeout)
                if r.status_code == 401:
                    raise SourceError("인증 실패 (401): 사용자/비밀번호 또는 인증 방식(basic/digest) 확인")
                r.raise_for_status()
                if _looks_like_image(r.content):
                    return r.content, None
                head = r.content[:120].decode("utf-8", "replace").strip()
                kind = r.headers.get("Content-Type")
                last, down = SourceError(f"이미지가 아닌 응답 ({kind}): {head}"), False
                if busy_waits:  # 카메라가 답은 했다: 연결 재시도 횟수와 따로, 잠깐 뒤 다시
                    time.sleep(busy_waits.pop(0))
                    continue
                break
            except (requests.ConnectionError, requests.Timeout) as e:
                last, down = e, True
            except requests.RequestException as e:
                last, down = e, False
            tries += 1
            if tries >= attempts:
                break
        if isinstance(last, SourceError):
            raise last
        why = describe_fetch_error(last, self.timeout) if last else "알 수 없는 오류"
        raise (Unreachable if down else SourceError)(f"{why} · {self.url}")


class BrokenSource:
    """설정 오류로 만들 수 없는 입력. fetch할 때마다 같은 오류를 낸다."""

    def __init__(self, error: str):
        self.error = error

    def fetch(self, retry: bool = True) -> tuple[bytes, str | None]:
        raise SourceError(self.error)


def replay_folder(root: Path, ip: str, lens: int) -> Path:
    """재생/샘플 폴더: <root>/<IP>/ch<렌즈 번호>/ 가 있으면 그것, 없으면 첫 렌즈는 <root>/<IP>/."""
    ch = root / ip / f"ch{lens + 1}"
    return ch if ch.is_dir() or lens > 0 else root / ip


class ReplaySource:
    """replay_dir/<카메라 IP>/[ch<렌즈>/] 안의 이미지를 순서대로 반복해서 돌려준다."""

    def __init__(self, folder: Path):
        self.files = sorted(p for p in folder.glob("*") if p.suffix.lower() in IMAGE_EXT)
        self.i = 0

    def fetch(self, retry: bool = True) -> tuple[bytes, str | None]:
        if not self.files:
            raise SourceError("재생할 이미지 없음")
        p = self.files[self.i % len(self.files)]
        self.i += 1
        return p.read_bytes(), str(p)
