"""추론 워커.

사이클 흐름 (docs/design.md 4단계):
  수신+디코딩+화면검사 (스레드 풀, 카메라별 병렬, 렌즈별 사진)
  ->  추론 (NPU, 순차)  ->  판정  ->  안정화  ->  출력

- 화면 이상인 분석 영역(또는 받지 못한 렌즈)의 칸은 판정하지 않고 마지막 상태를 유지한다.
- 모든 렌즈가 이상이거나 아직 상태가 없는 칸이 있으면 그 카메라는 전송하지 않는다.
- 최신 이미지는 카메라에서 받은 렌즈 원본을 그대로 둔다 (다시 인코딩하지 않음).
"""

from __future__ import annotations

import json
import logging
import os
import time
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .. import BUILD
from ..backends import Detector, InferenceError
from ..core.config import Camera, StabilizeCfg, load_config, load_config_safe
from ..core.geometry import Box
from ..core.image_check import FrozenDetector, ImageStatus, inspect_view
from ..core.layout import split_views
from ..core.logutil import CycleLog, FailureLog, short_error
from ..core.stabilizer import CameraStabilizer
from ..core.system import board_ip, device_id
from ..outputs.indicator import IndicatorController, decide_color
from ..outputs.server import ServerSender, build_payload
from .analyze import LensFrame, detect_lens, dets_for_web, judge_camera, slot_in_px
from .draw import annotate
from .sources import BrokenSource, HttpSnapshotSource, ReplaySource, SourceError, Unreachable, replay_folder

log = logging.getLogger(__name__)


@dataclass
class Prepared:
    cam: Camera
    status: str
    frames: list[LensFrame] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    error: str | None = None


HALF_MIN = (1280, 720)  # 1/2 로 줄여도 이 크기 이상인 사진만 1/2 로 푼다 (가로, 세로)


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """JPEG 헤더(SOF)에서 (가로, 세로)를 읽는다. 풀지 않고 크기만 본다. JPEG 가 아니면 None."""
    if data[:2] != b"\xff\xd8":
        return None
    i, n = 2, len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:  # 채움 바이트
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # 길이 없는 표지
            i += 2
            continue
        seg = int.from_bytes(data[i + 2 : i + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # SOF
            h = int.from_bytes(data[i + 5 : i + 7], "big")
            w = int.from_bytes(data[i + 7 : i + 9], "big")
            return w, h
        i += 2 + seg
    return None


def _decode_half(size: tuple[int, int] | None) -> bool:
    """큰 사진은 JPEG 를 처음부터 1/2 크기로 푼다 (풀기·화면 검사 CPU 약 1/2.3, 메모리 1/4).

    모델 입력이 480x480 이라 줄여도 판정은 같다: 첫 현장 5백만 화소(2592x1944) 22렌즈 47칸 x 6순간
    = 282건 모두 같음. 1/2 로 줄이면 1280x720 보다 작아지는 사진은 그대로 푼다
    (2036x880 카메라를 1/2 로 풀었더니 놓치는 차가 있었다)."""
    return size is not None and size[0] // 2 >= HALF_MIN[0] and size[1] // 2 >= HALF_MIN[1]


RECORD_MAX_H = 720  # 기록 이미지: 렌즈 한 장 높이 상한 (px)

# 모델 실행(NPU)이 모든 카메라에서 이 주기 수만큼 이어서 실패하면 워커를 끝낸다 → systemd 가 다시 띄운다
# (Restart=always). 사진 문제(전처리)나 일부 카메라만의 실패는 세지 않는다. NPU 가 계속 고장이면
# 이 주기마다 다시 시작을 되풀이하지만, 오류인 채로 멈춰 있는 것보다 낫고 로그로 보인다
INFER_FAIL_EXIT_CYCLES = 5
EXIT_INFER_FAIL = 3  # 이 이유로 끝날 때의 종료 코드


def _now_iso() -> str:
    """시간대를 붙인 현재 시각. 보드(UTC)와 브라우저(KST)의 시간대가 달라도 같은 시점으로 읽힌다."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def camera_status(frames: list[LensFrame]) -> str:
    """렌즈 상태를 카메라 상태 하나로: 모두 정상 ok, 일부 정상 partial, 모두 이상이면 첫 렌즈의 이상."""
    sts = [f.status for f in frames]
    if sts and all(s == "ok" for s in sts):
        return "ok"
    if any(s in ("ok", "partial") for s in sts):
        return "partial"
    return sts[0] if sts else "no_response"


class CameraRuntime:
    def __init__(self, cam: Camera, sources: list, stab: StabilizeCfg):
        self.cam = cam
        self.sources = sources  # 렌즈별 입력
        self.stabilizer = CameraStabilizer(stab.to_occupied, stab.to_empty)
        self.frozen = [FrozenDetector() for _ in sources]
        self.states: dict[int, bool] = {}
        # 기록 이미지 마지막 저장 (time.monotonic: 보드 시계와 무관. 시계가 뒤로 가도 주기 저장이 멈추지 않게)
        self.last_saved: float | None = None
        self.sig: tuple | None = None
        # 이번(받기 중) 또는 지난 주기에 카메라가 연결·응답하지 않았는지.
        # 응답 없는 카메라는 받기 제한 × 시도 횟수 × 렌즈 수만큼 주기 전체를 붙잡으므로 (렌즈 2개면 12초),
        # 한 렌즈가 응답 없으면 나머지 렌즈는 건너뛰고, 다음 주기에는 재시도 없이 한 번만 시도한다
        self.unreachable = False
        self.fail_cycles = 0  # 연속으로 정상이 아닌 주기 수


class Worker:
    def __init__(
        self,
        config_path: Path,
        detector: Detector,
        run_dir: Path,
        data_dir: Path,
        replay_dir: Path | None = None,
        load_model: Callable[[str | None], Detector] | None = None,
    ):
        self.config_path = config_path
        self.detector = detector
        # 설정에서 모델 이름이 바뀌면 이 함수로 다시 올린다 (없으면 처음 올린 모델을 계속 쓴다)
        self.load_model = load_model
        self.run_dir = run_dir
        self.data_dir = data_dir
        self.replay_dir = replay_dir
        self.device_id = device_id()
        self.started_at = _now_iso()  # 깜빡임·변경 횟수(cameras.*.flicker)를 센 시작 시각
        self._cycle_log = CycleLog(log)
        # 이미지 저장 실패(저장 공간 부족 등)는 판정·전송에 영향을 주지 않게 넘기고 가끔만 남긴다
        self._disk_log = FailureLog(log, "이미지 저장")
        self._infer_log = FailureLog(log, "추론")
        self.infer_fail_cycles = 0  # 모든 카메라의 모델 실행이 이어서 실패한 주기 수
        # 설정 파일이 깨졌으면 백업으로 시작하고, 그 안내를 status.json 으로 화면에 보인다
        self.cfg, self._config_warning = load_config_safe(config_path)
        if self._config_warning:
            log.error("%s", self._config_warning)
        self._model_name = self.cfg.detection.model
        self._model_error: str | None = None
        self._cfg_mtime = self._config_mtime()
        self.cams: dict[str, CameraRuntime] = {}
        self.sender = ServerSender(self.cfg.server)
        self.indicator = IndicatorController(self.cfg.indicator)
        self.pool = ThreadPoolExecutor(self.cfg.runtime.fetch_concurrency, thread_name_prefix="fetch")
        (run_dir / "latest").mkdir(parents=True, exist_ok=True)
        (data_dir / "results").mkdir(parents=True, exist_ok=True)
        self._sync_cameras()

    def stop(self) -> None:
        self.sender.stop()
        self.indicator.stop()

    # ---------- 설정 ----------

    def _config_mtime(self) -> float | None:
        try:
            return self.config_path.stat().st_mtime
        except OSError:  # 설정 파일이 없음 (백업으로 도는 중일 수 있음)
            return None

    def _reload_if_changed(self) -> None:
        mtime = self._config_mtime()
        if mtime is None or mtime == self._cfg_mtime:
            return
        # 읽기에 실패해도 같은 파일을 매 사이클 다시 읽지 않는다 (로그가 사이클마다 쌓였다).
        # 다시 저장되면(파일 시각이 바뀌면) 읽는다
        self._cfg_mtime = mtime
        try:
            cfg = load_config(self.config_path)
        except Exception as e:  # 잘못된 설정이면 기존 설정 유지
            log.error("설정 다시 읽기 실패, 기존 설정 유지: %s", e)
            why = str(e).strip().splitlines()[0][:200] if str(e).strip() else type(e).__name__
            self._config_warning = f"설정 파일을 다시 읽지 못해 이전 설정으로 판정 중입니다: {why}"
            return
        self.cfg = cfg
        self._config_warning = None
        self._reload_model()
        self.sender.update_cfg(self.cfg.server)
        self.indicator.update_cfg(self.cfg.indicator)
        self._sync_cameras()
        log.info("설정 반영 (카메라 %d대)", len(self.cams))

    def _reload_model(self) -> None:
        """설정의 모델 이름이 바뀌었으면 새 모델을 올린다. 실패하면 쓰던 모델을 유지한다."""
        name = self.cfg.detection.model
        if name == self._model_name:
            self._model_error = None
            return
        if self.load_model is None:
            return
        try:
            self.detector = self.load_model(name)
        except Exception as e:
            log.error("모델 '%s' 을 올리지 못해 기존 모델 '%s' 을 계속 씁니다: %s", name, self._model_name, e)
            self._model_error = f"'{name}' 을 올리지 못해 '{self._model_name}' 로 판정 중 ({e})"
            return
        log.info("모델 바꿈: %s → %s (%s)", self._model_name, name, self.detector.name)
        self._model_name = name
        self._model_error = None

    def _make_source(self, cam: Camera, lens: int = 0):
        if self.replay_dir is not None:
            replay = ReplaySource(replay_folder(self.replay_dir, cam.ip, lens))
            if replay.files:
                return replay
            # 샘플이 없는 카메라는 실제 카메라에서 받는다 (재생과 실제 카메라를 섞어 쓸 수 있게)
        rt = self.cfg.runtime
        profile = self.cfg.camera_profiles[cam.profile]
        try:
            return HttpSnapshotSource(cam, profile, rt.fetch_timeout_sec, rt.fetch_retries, lens)
        except SourceError as e:  # URL 설정 오류 등: 워커는 계속 돌고 해당 카메라만 오류
            return BrokenSource(str(e))

    def _sync_cameras(self) -> None:
        _, stab = self.cfg.detection.effective()
        wanted = {c.ip: c for c in self.cfg.cameras_for_board()}
        for ip in list(self.cams):
            if ip not in wanted:
                del self.cams[ip]
        for ip, cam in wanted.items():
            rt = self.cams.get(ip)
            sig = (cam.model_dump(), self.cfg.camera_profiles[cam.profile].model_dump())
            if rt is None or rt.sig != sig:
                old = rt
                sources = [self._make_source(cam, i) for i in range(self.cfg.camera_lenses(cam))]
                rt = CameraRuntime(cam, sources, stab)
                rt.sig = sig  # 카메라나 프로필(주소, 계정, 렌즈)이 바뀌면 입력을 새로 만든다
                if old is not None and old.cam.slots == cam.slots:
                    rt.stabilizer, rt.states = old.stabilizer, old.states
                self.cams[ip] = rt
            rt.stabilizer.set_counts(stab.to_occupied, stab.to_empty)
        self._clean_latest()

    def _clean_latest(self) -> None:
        """설정에서 빠진 카메라·렌즈의 최신 이미지를 지운다 (RAM 디스크에 옛 사진이 남지 않게)."""
        keep = {f"{ip}_{i}.jpg" for ip, rt in self.cams.items() for i in range(len(rt.sources))}
        for f in (self.run_dir / "latest").glob("*.jpg"):
            if f.name not in keep:
                f.unlink(missing_ok=True)

    # ---------- 단계 1: 수신 + 디코딩 + 화면 검사 (스레드 풀) ----------

    def _prepare_lens(
        self, rt: CameraRuntime, lens: int, timings: dict[str, float], retry: bool = True
    ) -> LensFrame:
        cam = rt.cam
        t = time.perf_counter()
        try:
            jpeg, key = rt.sources[lens].fetch(retry=retry)
        except SourceError as e:
            timings["fetch"] = timings.get("fetch", 0) + time.perf_counter() - t
            if isinstance(e, Unreachable):
                rt.unreachable = True
            return LensFrame(lens, "no_response", error=str(e))
        timings["fetch"] = timings.get("fetch", 0) + time.perf_counter() - t

        t = time.perf_counter()
        reduced = _decode_half(jpeg_size(jpeg))
        flag = cv2.IMREAD_REDUCED_COLOR_2 if reduced else cv2.IMREAD_COLOR
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), flag)
        timings["decode"] = timings.get("decode", 0) + time.perf_counter() - t
        if img is None:
            return LensFrame(lens, "decode_error", error="이미지를 읽을 수 없습니다")

        t = time.perf_counter()
        chk = self.cfg.detection.image_check
        if self.replay_dir is None and rt.frozen[lens].update(jpeg, chk.frozen_cycles):
            timings["check"] = timings.get("check", 0) + time.perf_counter() - t
            return LensFrame(lens, "frozen", img, jpeg, key, reduced=reduced)
        views = split_views(img, self.cfg.camera_profiles[cam.profile].views)
        checks = [inspect_view(cv2.cvtColor(v.image, cv2.COLOR_BGR2GRAY), chk) for v in views]
        view_ok = [st == ImageStatus.OK for st, _ in checks]
        view_noisy = [nz for _, nz in checks]
        status = "ok" if all(view_ok) else "partial" if any(view_ok) else checks[0][0].value
        timings["check"] = timings.get("check", 0) + time.perf_counter() - t
        return LensFrame(lens, status, img, jpeg, key, views, view_ok, view_noisy, reduced=reduced)

    def _prepare(self, rt: CameraRuntime) -> Prepared:
        timings: dict[str, float] = {}
        retry = not rt.unreachable  # 지난 주기에 응답 없던 카메라는 한 번만 시도
        rt.unreachable = False
        frames: list[LensFrame] = []
        for i in range(len(rt.sources)):
            if rt.unreachable:  # 앞 렌즈에서 카메라가 응답하지 않았다: 같은 카메라라 기다리지 않는다
                frames.append(LensFrame(i, "no_response", error="카메라 응답 없음 (앞 렌즈 실패로 건너뜀)"))
            else:
                frames.append(self._prepare_lens(rt, i, timings, retry))
        errors = [f"렌즈{f.lens + 1}: {f.error}" if len(frames) > 1 else f.error for f in frames if f.error]
        return Prepared(rt.cam, camera_status(frames), frames, timings, "; ".join(errors) or None)

    # ---------- 단계 2: 추론 + 판정 + 안정화 + 출력 (순차) ----------

    def _process(self, rt: CameraRuntime, p: Prepared) -> dict:
        cam = rt.cam
        info: dict = {
            "status": p.status,
            "timings": p.timings,
            "error": p.error,
            "updated_at": _now_iso(),
        }
        if p.status not in ("ok", "partial"):
            info["states"] = {str(k): v for k, v in rt.states.items()}
            info["flicker"] = rt.stabilizer.stats()
            self._save_images(rt, p, {}, changed=False)  # 화면 이상이어도 무엇이 보이는지는 대시보드에 표시
            return info

        det = self.cfg.detection
        conf = {k: c.conf for k, c in det.classes.items() if c.enabled}
        t = time.perf_counter()
        boxes = {f.lens: detect_lens(self.detector, f, conf, det.nms_iou) for f in p.frames}
        p.timings["infer"] = time.perf_counter() - t

        t = time.perf_counter()
        judge_cfg, _ = det.effective()
        profile = self.cfg.camera_profiles[cam.profile]
        results = judge_camera(cam.slots, p.frames, boxes, profile.views, judge_cfg)
        stable = rt.stabilizer.update({no: r.occupied for no, r in results.items()})
        prev = dict(rt.states)
        for s in cam.slots:  # 판정 못 한 칸은 마지막 상태 유지
            if s.no in stable:
                rt.states[s.no] = stable[s.no]
        rt.states = {s.no: rt.states[s.no] for s in cam.slots if s.no in rt.states}
        p.timings["judge"] = time.perf_counter() - t

        t = time.perf_counter()
        complete = len(rt.states) == len(cam.slots)
        if complete:
            bip = board_ip(self.cfg.server.base_url)
            self.sender.submit(cam.ip, build_payload(cam.ip, bip, rt.states))
            color = decide_color(cam.slots, rt.states, self.cfg.slot_types, self.cfg.indicator.priority)
            if color:
                user, password = self.cfg.camera_account(cam)
                self.indicator.send(cam, profile, user, password, color)
        changed = prev != rt.states
        self._save_images(rt, p, boxes, changed)
        p.timings["output"] = time.perf_counter() - t

        info["states"] = {str(k): v for k, v in rt.states.items()}
        info["sent"] = complete
        info["boxes"] = sum(len(b) for b in boxes.values())
        info["flicker"] = rt.stabilizer.stats()  # 워커가 켜진 뒤 한 주기 깜빡임·상태 변경 횟수 (현장 시험용)
        reduced = [f.lens for f in p.frames if f.reduced]
        if reduced:  # 큰 사진이라 1/2 크기로 푼 렌즈 (0부터)
            info["reduced"] = reduced
        smoothed = [f.lens for f in p.frames if any(f.view_noisy)]
        if smoothed:  # 잡음이 많아(밤) 평균해 줄인 렌즈 (0부터). 현장에서 언제 켜지는지 확인용
            info["smoothed"] = smoothed
        # 웹 화면이 원본 위에 직접 그리도록 검출 박스 [렌즈, x1, y1, x2, y2, 점수] (렌즈 사진 대비 비율)
        info["dets"] = dets_for_web(p.frames, boxes)
        return info

    def _save_images(
        self, rt: CameraRuntime, p: Prepared, boxes: dict[int, list[Box]], changed: bool
    ) -> None:
        try:
            self._save_latest(rt, p)
            self._disk_log.ok("최신")
        except OSError as e:
            self._disk_log.fail("최신", str(e))
        if p.status not in ("ok", "partial"):
            return
        try:
            self._save_record(rt, p, boxes, changed)
            self._disk_log.ok("기록")
        except OSError as e:
            self._disk_log.fail("기록", str(e))

    def _save_latest(self, rt: CameraRuntime, p: Prepared) -> None:
        cam = rt.cam
        # 최신 이미지: 받은 렌즈 원본 그대로 (웹 화면이 분석 영역만 보여 주고 선·박스를 직접 그림). RAM 디스크
        for f in p.frames:
            if f.jpeg is None:
                continue
            latest = self.run_dir / "latest" / f"{cam.ip}_{f.lens}.jpg"
            tmp = latest.with_suffix(".tmp")
            tmp.write_bytes(f.jpeg)
            for _ in range(3):  # Windows: 웹이 읽는 중이면 교체가 잠시 실패할 수 있음
                try:
                    os.replace(tmp, latest)
                    break
                except PermissionError:
                    time.sleep(0.05)

    def _save_record(
        self, rt: CameraRuntime, p: Prepared, boxes: dict[int, list[Box]], changed: bool
    ) -> None:
        cam = rt.cam
        # 기록 이미지: 상태가 바뀌었을 때 + 주기마다, 렌즈를 나란히 붙여 선·박스를 그려 저장 (이때만 인코딩)
        if not self.cfg.runtime.results.enabled:
            return
        now = time.monotonic()
        first = rt.last_saved is None
        if not (changed or first or now - rt.last_saved >= self.cfg.runtime.results.save_interval_sec):
            return
        states = {s.no: rt.states.get(s.no) for s in cam.slots}
        pics = []
        for f in p.frames:
            if f.image is None:
                continue
            w, h = f.size
            # 확인용이라 렌즈 한 장 높이를 RECORD_MAX_H 로 줄여 그린다. 5백만 화소 렌즈 2장을 그대로 붙이면
            # 1천만 화소 인코딩(판정 스레드) + 장당 0.7MB 를 SD 에 쓴다 → 줄이면 인코딩·파일 약 1/4
            k = min(1.0, RECORD_MAX_H / h)
            img = (
                f.image
                if k == 1.0
                else cv2.resize(f.image, (round(w * k), round(h * k)), interpolation=cv2.INTER_LINEAR)
            )
            slots = [slot_in_px(s, w, h) for s in cam.slots if s.lens == f.lens]
            pics.append(annotate(img, (w, h), slots, states, boxes.get(f.lens, []), ""))
        if not pics:
            return
        hh = min(x.shape[0] for x in pics)
        pics = [
            x if x.shape[0] == hh else cv2.resize(x, (round(x.shape[1] * hh / x.shape[0]), hh)) for x in pics
        ]
        ok, rec = cv2.imencode(".jpg", np.hstack(pics), [cv2.IMWRITE_JPEG_QUALITY, 75])
        if ok:
            d = self.data_dir / "results" / cam.ip
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{datetime.now():%Y%m%d_%H%M%S}.jpg").write_bytes(rec.tobytes())
        rt.last_saved = now
        if first:
            # 처음엔 모든 카메라가 같은 사이클에 저장하므로, 다음 주기 저장 시각을 카메라마다 흩어 놓는다
            # (30대가 한꺼번에 그리고 인코딩하면 그 사이클만 CPU 가 튐: 부하 시험 40% → 62%)
            interval = self.cfg.runtime.results.save_interval_sec
            rt.last_saved -= (zlib.crc32(cam.ip.encode()) % 1000) / 1000 * interval

    def _enforce_results_limit(self) -> None:
        limit = self.cfg.runtime.results.max_mb * 1024 * 1024
        files = sorted((self.data_dir / "results").rglob("*.jpg"), key=lambda f: f.stat().st_mtime)
        total = sum(f.stat().st_size for f in files)
        for f in files:
            if total <= limit:
                break
            total -= f.stat().st_size
            f.unlink(missing_ok=True)

    # ---------- 사이클 ----------

    def run_cycle(self, cycle_no: int) -> dict:
        self._reload_if_changed()
        t0 = time.perf_counter()
        futures = {self.pool.submit(self._prepare, rt): rt for rt in self.cams.values()}
        cameras: dict[str, dict] = {}
        infer_ok = infer_fail = 0  # 이번 주기 모델 실행이 된 카메라 / 모델 실행에서 실패한 카메라
        for fut in as_completed(futures):
            # 처리한 카메라의 풀린 사진을 사이클 끝까지 쥐고 있지 않는다. 쥐고 있으면
            # 5백만 화소 30장(장당 15MB)이 한꺼번에 메모리에 남는다 (현장 워커 RSS 약 500~650MB)
            rt = futures.pop(fut)
            try:
                info = self._process(rt, fut.result())
                cameras[rt.cam.ip] = info
                if info["status"] in ("ok", "partial"):  # 모델까지 돌았다
                    infer_ok += 1
            except InferenceError as e:  # 모델 실행 실패: 카메라마다 남기면 로그가 넘치므로 묶어서 가끔
                infer_fail += 1
                self._infer_log.fail("", str(e))
                cameras[rt.cam.ip] = {"status": "error", "error": str(e)}
            except Exception as e:  # 카메라 하나의 오류가 사이클 전체를 멈추지 않게
                log.exception("카메라 %s 처리 실패", rt.cam.ip)
                cameras[rt.cam.ip] = {"status": "error", "error": str(e)}
            # 연속으로 정상이 아닌 주기 수. 화면은 몇 주기 이어질 때만 '응답 없음'으로 보인다
            # (한 번씩 튀는 실패는 로그에만)
            c = cameras[rt.cam.ip]
            rt.fail_cycles = 0 if c.get("status") == "ok" else rt.fail_cycles + 1
            c["fail_cycles"] = rt.fail_cycles
        elapsed = time.perf_counter() - t0
        if infer_ok:
            self.infer_fail_cycles = 0
            self._infer_log.ok("")
        elif infer_fail:
            self.infer_fail_cycles += 1
        if cycle_no % 30 == 0:
            try:
                self._enforce_results_limit()
                self._disk_log.ok("기록 정리")
            except OSError as e:
                self._disk_log.fail("기록 정리", str(e))
        status = {
            "version": BUILD,
            "device_id": self.device_id,
            "started_at": self.started_at,
            "cycle": cycle_no,
            "cycle_sec": round(elapsed, 3),
            "model": self._model_name,  # 지금 실제로 올라가 있는 모델
            "model_error": self._model_error,  # 설정의 모델을 올리지 못했을 때
            "config_warning": self._config_warning,  # 설정 파일을 못 읽어 백업·이전 설정으로 도는 중
            "updated_at": _now_iso(),
            "server_error": self.sender.last_error,
            "cameras": cameras,
        }
        self._write_status(status)
        return status

    def _write_status(self, status: dict) -> None:
        p = self.run_dir / "status.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)

    def run_forever(self, max_cycles: int | None = None) -> None:
        n = 0
        while max_cycles is None or n < max_cycles:
            n += 1
            start = time.monotonic()
            st = self.run_cycle(n)
            cams = st["cameras"]
            bad = sorted(f"{ip}({c.get('status')})" for ip, c in cams.items() if c.get("status") != "ok")
            why = {ip: short_error(c.get("error")) for ip, c in cams.items() if c.get("status") != "ok"}
            self._cycle_log.add(st["cycle_sec"], self.cfg.runtime.cycle_target_sec, len(cams), bad, why)
            if self.infer_fail_cycles >= INFER_FAIL_EXIT_CYCLES:
                log.error(
                    "모든 카메라의 모델 실행이 %d 주기 이어서 실패해 워커를 끝냅니다 (systemd 가 다시 시작)",
                    self.infer_fail_cycles,
                )
                self.stop()
                raise SystemExit(EXIT_INFER_FAIL)
            wait = self.cfg.runtime.cycle_target_sec - (time.monotonic() - start)
            if wait > 0 and (max_cycles is None or n < max_cycles):
                time.sleep(wait)
        self.stop()
