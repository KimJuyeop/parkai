"""만공등 제어 (카메라마다 하나).

표시 규칙: 설정된 칸 중 빈칸이 하나라도 있으면 '빈칸 색', 모두 차면 '만차 색'(항상 빨강).
빈칸 색은 주차 종류(일반/경차/장애인/전기차)별로 정한다.
판정할 수 없을 때는 명령을 보내지 않아 마지막 상태를 유지한다.

제어 주소는 카메라 프로필의 led_url 템플릿 (HTTP GET). 기본은 IDIS 카메라 Web API v1.6:
    GET http://<ip>:<port>/cgi-bin/webSetup.cgi?action=ledControl&mode=0&type=internal&color=0xRRGGBB
    응답이 2xx 이고, 본문에 returnCode= 가 있으면 0 이어야 성공 (IDIS 9999: 외부 등 없음 등)
- 색이 바뀔 때 보내고, 같은 색이어도 resend_sec 마다 다시 보낸다 (카메라 재부팅 대비)
- 전송은 별도 스레드에서 한다 (카메라가 응답하지 않아도 판정 주기가 밀리지 않게)
"""

from __future__ import annotations

import logging
import threading
import time
from urllib.parse import parse_qs

import requests
from requests.auth import HTTPBasicAuth, HTTPDigestAuth

from ..core.config import FULL_COLOR, LED_RGB, Camera, CameraProfile, IndicatorCfg, Slot, SlotType
from ..core.logutil import FailureLog

log = logging.getLogger(__name__)

# 여러 종류의 빈칸이 섞여 있을 때 우선할 종류
TYPE_PRIORITY = ["normal", "compact", "disabled", "ev"]  # 기본 순서 (설정 indicator.priority)


def decide_color(
    slots: list[Slot], states: dict[int, bool], types: list[SlotType], priority: list[str] | None = None
) -> str | None:
    """카메라 하나의 만공등 색. 설정된 칸이 없으면 None.
    빈칸이 여러 종류면 priority 앞쪽 종류의 색 (없으면 기본 순서)."""
    if not slots:
        return None
    by_id = {t.id: t for t in types}
    empty_types = {s.type for s in slots if states.get(s.no) is False}
    if not empty_types:
        return FULL_COLOR
    first = list(priority or TYPE_PRIORITY)
    order = first + sorted(empty_types - set(first))
    for tid in order:
        if tid in empty_types:
            return by_id[tid].color_available
    return None


class LedUrlError(ValueError):
    pass


def led_url(cam: Camera, profile: CameraProfile, color: str) -> str:
    """프로필의 만공등 주소 템플릿을 채운다. {controller_ip} 를 쓰는데 카메라에 없으면 LedUrlError."""
    rgb = LED_RGB.get(color, LED_RGB["green"])
    if "{controller_ip}" in profile.led_url and not cam.controller_ip:
        raise LedUrlError(f"{cam.ip}: 만공등 주소에 {{controller_ip}} 가 있는데 컨트롤러 IP 가 없습니다")
    return profile.led_url.format(
        ip=cam.ip,
        ipaddress=cam.ip,
        port=cam.port,
        controller_ip=cam.controller_ip or "",
        color=color,
        color_hex=f"0x{rgb:06x}",
        rgb=f"{rgb:06x}",
    )


def led_ok(status_code: int, body: str) -> tuple[bool, int | None]:
    """성공 여부와 returnCode. 2xx 이고, 본문에 returnCode 가 있으면 0 이어야 성공."""
    code = return_code(body) if "returnCode=" in body else None
    return 200 <= status_code < 300 and code in (None, 0), code


def return_code(body: str) -> int | None:
    try:
        return int(parse_qs(body.strip()).get("returnCode", [""])[0])
    except ValueError:
        return None


class IndicatorController:
    """카메라별 마지막 색을 기억하고, 바뀌었거나 오래됐을 때만 보낸다."""

    def __init__(self, cfg: IndicatorCfg):
        self.cfg = cfg
        self._sent: dict[str, tuple[str, float]] = {}  # ip -> (색, 보낸 시각)
        self._pending: dict[str, tuple[Camera, CameraProfile, str]] = {}
        self._cv = threading.Condition()
        self._stop = False
        self.last_error: dict[str, str] = {}
        self._fail_log = FailureLog(log, "만공등 전송")
        self._thread = threading.Thread(target=self._loop, name="indicator", daemon=True)
        self._thread.start()

    def update_cfg(self, cfg: IndicatorCfg) -> None:
        self.cfg = cfg

    def send(self, cam: Camera, profile: CameraProfile, user: str, password: str, color: str) -> None:
        if not self.cfg.enabled:
            return
        last = self._sent.get(cam.ip)
        if last and last[0] == color and time.monotonic() - last[1] < self.cfg.resend_sec:
            return
        with self._cv:
            self._pending[cam.ip] = (
                cam,
                profile.model_copy(update={"user": user, "password": password}),
                color,
            )
            self._cv.notify()

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify()

    def _take(self) -> tuple[str, tuple[Camera, CameraProfile, str]]:
        """가장 오래 기다린 카메라부터 꺼낸다 (잠금 안에서 부른다). 서버 전송과 같은 이유:
        응답 없는 카메라가 섞여 느려져도 앞쪽 카메라가 계속 밀리지 않게."""
        ip = next(iter(self._pending))
        return ip, self._pending.pop(ip)

    def _loop(self) -> None:
        session = requests.Session()
        while True:
            with self._cv:
                while not self._pending and not self._stop:
                    self._cv.wait()
                if self._stop:
                    return
                ip, (cam, prof, color) = self._take()
            auth = None
            if prof.auth == "basic":
                auth = HTTPBasicAuth(prof.user, prof.password)
            elif prof.auth == "digest":
                auth = HTTPDigestAuth(prof.user, prof.password)
            try:
                r = session.get(led_url(cam, prof, color), auth=auth, timeout=3)
                r.raise_for_status()
                ok, code = led_ok(r.status_code, r.text)
                if not ok:
                    raise RuntimeError(f"returnCode={code}")
                self._sent[ip] = (color, time.monotonic())
                self.last_error.pop(ip, None)
                self._fail_log.ok(ip)
            except (requests.RequestException, RuntimeError, LedUrlError) as e:
                self.last_error[ip] = str(e)
                self._fail_log.fail(ip, f"{color}: {e}")
