"""재생 모드 + fixture 검출기로 파이프라인 전체를 한 사이클 돌려본다."""

import json
import os
import shutil
import time
from pathlib import Path

import cv2
import numpy as np

from parkai.backends import load_detector
from parkai.worker.pipeline import Worker


def make_frame() -> np.ndarray:
    rng = np.random.default_rng(0)
    img = np.zeros((960, 1280, 3), np.uint8)
    img[:480] = rng.integers(40, 200, (480, 1280, 3), dtype=np.uint8)  # 위 절반에만 영상
    return img


def test_one_cycle(tmp_path: Path):
    cfg_path = tmp_path / "config.json"
    shutil.copy("examples/config.example.json", cfg_path)

    cam_dir = tmp_path / "replay" / "192.168.13.21"
    cam_dir.mkdir(parents=True)
    cv2.imwrite(str(cam_dir / "0001.jpg"), make_frame())
    # 1번 칸 선분 위에 차량 박스 하나
    (cam_dir / "0001.json").write_text(json.dumps({"boxes": [[100, 150, 240, 280, 0.9]]}))

    w = Worker(
        cfg_path,
        load_detector("fixture", None),
        tmp_path / "run",
        tmp_path / "data",
        replay_dir=tmp_path / "replay",
    )
    st = w.run_cycle(1)
    w.stop()

    cam = st["cameras"]["192.168.13.21"]
    assert cam["status"] == "ok"
    # 시각에는 시간대가 붙어야 한다 (보드는 UTC, 브라우저는 KST라 없으면 9시간 차이로 '워커 정지'로 보임)
    from datetime import datetime

    assert datetime.fromisoformat(st["updated_at"]).tzinfo is not None
    assert datetime.fromisoformat(cam["updated_at"]).tzinfo is not None
    assert cam["states"] == {"1": True, "2": False, "3": False, "4": False, "5": False}
    assert cam["smoothed"] == [0]  # 시험 사진 위쪽은 무작위 잡음이라 밤 화면처럼 평균해 줄인다
    assert cam["flicker"] == {
        "blips": 0,
        "blips_empty": 0,
        "blips_occupied": 0,
        "changes": 0,
        "blip_slots": {},
    }
    assert datetime.fromisoformat(st["started_at"]).tzinfo is not None
    assert (tmp_path / "run" / "status.json").exists()
    # 웹 화면이 직접 그릴 수 있도록 검출 박스 [렌즈, x1, y1, x2, y2, 점수] (렌즈 사진 대비 비율)
    assert cam["dets"] == [
        [0, round(100 / 1280, 4), round(150 / 960, 4), round(240 / 1280, 4), round(280 / 960, 4), 0.9]
    ]

    # 최신 이미지는 받은 원본 그대로(다시 인코딩하지 않음), 기록 이미지는 선·박스를 그린 것
    on_line = [
        (int(136 + (175 - 136) * t), int(236 + (198 - 236) * t)) for t in (0.3, 0.5, 0.7)
    ]  # 1번 칸 선분 위

    def line_is_green(img, k=1.0):  # draw.py 가 차량 있는 칸을 (0, 200, 0) 으로 그림. k: 원본 대비 배율
        px = [img[int(y * k), int(x * k)].astype(int) for x, y in on_line]
        return all(np.abs(v - (0, 200, 0)).sum() < 90 for v in px)

    latest = tmp_path / "run" / "latest" / "192.168.13.21_0.jpg"
    assert latest.read_bytes() == (cam_dir / "0001.jpg").read_bytes()
    assert not line_is_green(cv2.imread(str(latest)))
    records = list((tmp_path / "data" / "results" / "192.168.13.21").glob("*.jpg"))
    rec = cv2.imread(str(records[0]))
    # 기록 이미지는 렌즈 높이 720 으로 줄여서 그린다 (960 → 720)
    assert len(records) == 1 and rec.shape[:2] == (720, 960) and line_is_green(rec, 720 / 960)


def test_periodic_record_saves_are_spread_over_cameras(tmp_path: Path):
    """첫 저장 뒤 주기 저장 시각을 카메라마다 흩어 놓아, 여러 대가 한 사이클에 몰려 CPU 가 튀지 않게 한다."""
    cfg_path = tmp_path / "config.json"
    cfg = json.loads(Path("examples/config.example.json").read_text(encoding="utf-8"))
    base = cfg["cameras"][0]
    cfg["cameras"] = [dict(base, ip=f"192.168.13.{i}") for i in (21, 22, 23)]
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    for i in (21, 22, 23):
        d = tmp_path / "replay" / f"192.168.13.{i}"
        d.mkdir(parents=True)
        cv2.imwrite(str(d / "0001.jpg"), make_frame())
    det = load_detector("fixture", None)
    w = Worker(cfg_path, det, tmp_path / "run", tmp_path / "data", tmp_path / "replay")
    w.run_cycle(1)
    w.stop()
    saved = [rt.last_saved for rt in w.cams.values()]
    assert all(s is not None for s in saved)  # 첫 사이클엔 모두 저장
    interval = w.cfg.runtime.results.save_interval_sec
    assert all(abs(s - time.monotonic()) < interval + 60 for s in saved)  # 부팅 후 시간 기준 (보드 시계 무관)
    assert len({round(s, 3) for s in saved}) == 3  # 다음 저장 시각은 서로 다르다
    interval = w.cfg.runtime.results.save_interval_sec
    assert max(saved) - min(saved) < interval


def test_periodic_record_save_ignores_wall_clock(tmp_path: Path, monkeypatch):
    """주기 저장 간격은 보드 시계와 무관하다: 정전으로 시계가 뒤로 가도(멈춘 시계) 저장이 멈추지 않는다."""
    cfg_path = tmp_path / "config.json"
    cfg = json.loads(Path("examples/config.example.json").read_text(encoding="utf-8"))
    cfg["cameras"] = cfg["cameras"][:1]
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    ip = cfg["cameras"][0]["ip"]
    d = tmp_path / "replay" / ip
    d.mkdir(parents=True)
    cv2.imwrite(str(d / "0001.jpg"), make_frame())
    det = load_detector("fixture", None)
    w = Worker(cfg_path, det, tmp_path / "run", tmp_path / "data", tmp_path / "replay")
    w.run_cycle(1)
    rt = w.cams[ip]
    monkeypatch.setattr(time, "time", lambda: 0.0)  # 시계가 1970 년으로 돌아가도
    rt.last_saved = time.monotonic() - w.cfg.runtime.results.save_interval_sec - 1  # 주기가 지났으면
    before = rt.last_saved
    w.run_cycle(2)
    assert rt.last_saved > before  # 저장했다
    rt.last_saved = before = time.monotonic()  # 주기가 안 지났으면
    w.run_cycle(3)
    w.stop()
    assert rt.last_saved == before  # 저장하지 않는다


def test_record_images_can_be_turned_off(tmp_path: Path):
    """기록 이미지를 끄면 저장 장치에 쓰지 않고, 웹 화면용 최신 이미지는 그대로 남는다."""
    cfg_path = tmp_path / "config.json"
    cfg = json.loads(Path("examples/config.example.json").read_text(encoding="utf-8"))
    cfg["runtime"]["results"]["enabled"] = False
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    d = tmp_path / "replay" / "192.168.13.21"
    d.mkdir(parents=True)
    cv2.imwrite(str(d / "0001.jpg"), make_frame())
    det = load_detector("fixture", None)
    w = Worker(cfg_path, det, tmp_path / "run", tmp_path / "data", tmp_path / "replay")
    w.run_cycle(1)
    w.stop()
    assert list((tmp_path / "run" / "latest").glob("*.jpg"))
    assert not list((tmp_path / "data").rglob("*.jpg"))


def test_model_change_in_config_reloads_detector(tmp_path: Path):
    """설정에서 모델 이름을 바꾸면 워커가 재시작 없이 새 모델을 올린다. 올리기 실패면 쓰던 모델을 유지한다."""
    cfg_path = tmp_path / "config.json"
    cfg = json.loads(Path("examples/config.example.json").read_text(encoding="utf-8"))
    cfg["detection"]["model"] = "a"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    d = tmp_path / "replay" / "192.168.13.21"
    d.mkdir(parents=True)
    cv2.imwrite(str(d / "0001.jpg"), make_frame())
    loaded = []

    def load_model(name):
        if name == "missing":
            raise FileNotFoundError(name)
        loaded.append(name)
        return load_detector("fixture", None)

    w = Worker(
        cfg_path, load_model("a"), tmp_path / "run", tmp_path / "data", tmp_path / "replay", load_model
    )
    assert w.run_cycle(1)["model"] == "a"

    def set_model(name, t):
        cfg["detection"]["model"] = name
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        os.utime(cfg_path, (t, t))

    set_model("b", 2_000_000_000)
    assert w.run_cycle(2)["model"] == "b"
    assert loaded == ["a", "b"]
    set_model("missing", 2_000_000_100)
    st = w.run_cycle(3)
    assert st["model"] == "b"  # 실패하면 기존 모델 유지
    assert "missing" in st["model_error"]
    set_model("b", 2_000_000_200)
    assert w.run_cycle(4)["model_error"] is None  # 설정을 되돌리면 오류가 사라진다
    w.stop()


def test_black_screen_not_judged(tmp_path: Path):
    cfg_path = tmp_path / "config.json"
    shutil.copy("examples/config.example.json", cfg_path)
    cam_dir = tmp_path / "replay" / "192.168.13.21"
    cam_dir.mkdir(parents=True)
    cv2.imwrite(str(cam_dir / "0001.jpg"), np.zeros((960, 1280, 3), np.uint8))

    w = Worker(
        cfg_path,
        load_detector("fixture", None),
        tmp_path / "run",
        tmp_path / "data",
        replay_dir=tmp_path / "replay",
    )
    st = w.run_cycle(1)
    w.stop()
    assert st["cameras"]["192.168.13.21"]["status"] == "black"
    assert st["cameras"]["192.168.13.21"]["states"] == {}


def test_replay_falls_back_to_camera_without_samples(tmp_path: Path):
    """재생 모드여도 샘플 폴더가 없는 카메라는 실제 카메라(HTTP)에서 받는다."""
    from parkai.worker.sources import HttpSnapshotSource, ReplaySource

    cfg_path = tmp_path / "config.json"
    shutil.copy("examples/config.example.json", cfg_path)
    cam_dir = tmp_path / "replay" / "192.168.13.21"
    cam_dir.mkdir(parents=True)
    cv2.imwrite(str(cam_dir / "0001.jpg"), make_frame())

    w = Worker(
        cfg_path,
        load_detector("fixture", None),
        tmp_path / "run",
        tmp_path / "data",
        replay_dir=tmp_path / "replay",
    )
    cam = w.cfg.cameras[0]
    assert isinstance(w._make_source(cam), ReplaySource)
    other = cam.model_copy(update={"ip": "192.168.13.99"})
    assert isinstance(w._make_source(other), HttpSnapshotSource)
    w.stop()


def test_two_lens_camera(tmp_path: Path):
    """렌즈 2개 카메라: 렌즈별로 받아 그 렌즈의 칸만 그 렌즈의 박스로 판정한다."""
    data = json.loads(Path("examples/config.example.json").read_text(encoding="utf-8"))
    cam = data["cameras"][0]
    cam["profile"] = "IDIS 렌즈 2개"
    cam["slots"] = [
        {"no": 1, "lens": 0, "line": [[0.2, 0.5], [0.3, 0.5]]},  # 렌즈1 박스 안
        {"no": 2, "lens": 1, "line": [[0.2, 0.5], [0.3, 0.5]]},  # 렌즈2 같은 자리지만 렌즈2에는 박스 없음
        {"no": 3, "lens": 1, "line": [[0.7, 0.5], [0.8, 0.5]]},  # 렌즈2 박스 안
    ]
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    rng = np.random.default_rng(1)
    for ch, box in [(1, [100, 150, 450, 450]), (2, [800, 150, 1100, 450])]:
        d = tmp_path / "replay" / "192.168.13.21" / f"ch{ch}"
        d.mkdir(parents=True)
        cv2.imwrite(str(d / "0001.jpg"), rng.integers(40, 200, (720, 1280, 3), dtype=np.uint8))
        (d / "0001.json").write_text(json.dumps({"boxes": [box + [0.9]]}))

    w = Worker(
        cfg_path, load_detector("fixture", None), tmp_path / "run", tmp_path / "data", tmp_path / "replay"
    )
    st = w.run_cycle(1)
    w.stop()
    cam = st["cameras"]["192.168.13.21"]
    assert cam["status"] == "ok"
    assert cam["states"] == {"1": True, "2": False, "3": True}
    assert sorted(d[0] for d in cam["dets"]) == [0, 1]
    assert (tmp_path / "run" / "latest" / "192.168.13.21_1.jpg").exists()
    rec = list((tmp_path / "data" / "results" / "192.168.13.21").glob("*.jpg"))
    assert len(rec) == 1 and cv2.imread(str(rec[0])).shape[:2] == (720, 2560)  # 두 렌즈를 나란히


def test_one_lens_missing_keeps_other_lens(tmp_path: Path):
    """렌즈 하나만 응답하면 그 렌즈의 칸만 판정하고, 상태가 다 차지 않았으니 전송하지 않는다."""
    data = json.loads(Path("examples/config.example.json").read_text(encoding="utf-8"))
    cam = data["cameras"][0]
    cam["profile"] = "IDIS 렌즈 2개"
    cam["port"] = 1  # 렌즈2 는 실제 카메라로 가서 실패
    cam["slots"] = [
        {"no": 1, "lens": 0, "line": [[0.2, 0.5], [0.3, 0.5]]},
        {"no": 2, "lens": 1, "line": [[0.2, 0.5], [0.3, 0.5]]},
    ]
    data["runtime"]["fetch_timeout_sec"] = 0.5
    data["runtime"]["fetch_retries"] = 0
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    d = tmp_path / "replay" / "192.168.13.21" / "ch1"
    d.mkdir(parents=True)
    cv2.imwrite(
        str(d / "0001.jpg"), np.random.default_rng(2).integers(40, 200, (720, 1280, 3), dtype=np.uint8)
    )

    w = Worker(
        cfg_path, load_detector("fixture", None), tmp_path / "run", tmp_path / "data", tmp_path / "replay"
    )
    st = w.run_cycle(1)
    w.stop()
    cam = st["cameras"]["192.168.13.21"]
    assert cam["status"] == "partial"
    assert cam["states"] == {"1": False}
    assert cam["sent"] is False
    assert "렌즈2" in cam["error"]


def test_detect_lens_smooths_only_noisy_views():
    """잡음 많은 분석 영역(밤)만 평균해 줄이도록 검출기에 알린다. 표시가 없으면 평소대로."""
    from parkai.backends.base import Detector
    from parkai.core.layout import split_views
    from parkai.worker.analyze import LensFrame, detect_lens

    class Rec(Detector):
        def __init__(self):
            self.calls = []

        def detect(self, image_bgr, conf, nms_iou, source_key=None, smooth=False):
            self.calls.append(smooth)
            return []

    img = np.zeros((40, 80, 3), np.uint8)
    views = split_views(img, [(0, 0, 0.5, 1), (0.5, 0, 1, 1)])
    det = Rec()
    noisy = LensFrame(0, "ok", img, views=views, view_ok=[True, True], view_noisy=[False, True])
    detect_lens(det, noisy, {"car": 0.5}, 0.45)
    detect_lens(det, LensFrame(0, "ok", img, views=views, view_ok=[True, True]), {"car": 0.5}, 0.45)
    assert det.calls == [False, True, False, False]


def test_record_save_failure_does_not_break_judging(tmp_path):
    """기록 이미지를 못 써도(저장 공간 부족 등) 카메라는 정상 판정·전송한다."""
    cfg_path = tmp_path / "config.json"
    shutil.copy("examples/config.example.json", cfg_path)
    cam_dir = tmp_path / "replay" / "192.168.13.21"
    cam_dir.mkdir(parents=True)
    cv2.imwrite(str(cam_dir / "0001.jpg"), make_frame())
    data = tmp_path / "data"
    w = Worker(cfg_path, load_detector("fixture", None), tmp_path / "run", data, tmp_path / "replay")
    shutil.rmtree(data / "results", ignore_errors=True)
    (data / "results").write_text("디렉터리 자리에 파일이 있어 저장이 실패한다")
    st = w.run_cycle(1)
    cam = st["cameras"]["192.168.13.21"]
    assert cam["status"] == "ok" and cam["sent"] is True
    assert "기록" in w._disk_log.failing()
    w.stop()


def test_fetch_error_is_readable():
    """카메라 오류는 requests 원문 대신 한국어로, 확인할 곳을 같이 (로그 요약도 같은 말로 줄어듦)."""
    import requests

    from parkai.core.logutil import short_error
    from parkai.worker.sources import describe_fetch_error

    raw = "HTTPConnectionPool(host='192.168.1.30', port=80): Max retries exceeded (connect timeout=3.0)"
    msg = describe_fetch_error(requests.ConnectTimeout(raw), 3.0)
    assert msg.startswith("연결 시간 초과 (3초)") and "IP 대역" in msg
    assert short_error(f"{msg} · http://192.168.1.30/still.jpg") == "연결 시간 초과"
    assert describe_fetch_error(requests.ReadTimeout("Read timed out."), 3.0).startswith("응답 시간 초과")
    refused = requests.ConnectionError("[Errno 111] Connection refused")
    assert describe_fetch_error(refused, 3.0).startswith("연결 거부")
    assert short_error("렌즈2: 연결 거부: 카메라 IP와 포트를 확인하세요 · http://x/") == "렌즈2: 연결 거부"


def test_unreachable_camera_fetch(monkeypatch):
    """응답 없는 카메라는 Unreachable (재시도 포함 시간만 기다림), retry=False 면 한 번만.
    카메라가 답은 하는 오류(서버 오류 등)는 SourceError 라서 다른 렌즈는 그대로 받는다."""
    import socket
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from parkai.core.config import Camera, CameraProfile
    from parkai.worker.sources import HttpSnapshotSource, SourceError, Unreachable

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    hang = socket.socket()  # 연결은 받지만 답하지 않는 카메라
    hang.bind(("127.0.0.1", 0))
    hang.listen(8)

    class Err(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(500)
            self.end_headers()

        def log_message(self, *a):
            pass

    err = HTTPServer(("127.0.0.1", 0), Err)
    threading.Thread(target=err.serve_forever, daemon=True).start()
    prof = CameraProfile(snapshot_url="http://{ip}:{port}/snap?ch={channel}", auth="none")

    def timed(port, retry):
        src = HttpSnapshotSource(Camera(ip="127.0.0.1", port=port, profile="p"), prof, 0.3, 1)
        t = time.perf_counter()
        try:
            src.fetch(retry=retry)
        except SourceError as e:
            timed.msg = str(e)
            return type(e), time.perf_counter() - t
        raise AssertionError("실패해야 함")

    kind, sec = timed(hang.getsockname()[1], True)
    assert kind is Unreachable and 0.55 < sec < 1.2  # 0.3초 × 2번
    assert timed.msg.startswith("응답 시간 초과 (0.3초)") and "/snap?ch=1" in timed.msg
    kind, sec = timed(hang.getsockname()[1], False)
    assert kind is Unreachable and 0.25 < sec < 0.6  # 한 번만
    kind, _ = timed(err.server_address[1], True)
    assert kind is SourceError
    err.shutdown()
    hang.close()


def test_unreachable_camera_does_not_hold_the_cycle(tmp_path: Path):
    """렌즈 하나가 응답 없으면 같은 카메라의 다른 렌즈는 건너뛰고, 다음 주기에는 재시도 없이 한 번만 받는다.
    (응답 없는 렌즈 2개 카메라 하나가 받기 제한 3초 × 2번 × 2렌즈 = 12초 동안 주기 전체를 붙잡았다)"""
    from parkai.worker.sources import SourceError, Unreachable

    data = json.loads(Path("examples/config.example.json").read_text(encoding="utf-8"))
    cam = data["cameras"][0]
    cam["profile"] = "IDIS 렌즈 2개"
    cam["slots"] = [
        {"no": 1, "lens": 0, "line": [[0.2, 0.5], [0.3, 0.5]]},
        {"no": 2, "lens": 1, "line": [[0.2, 0.5], [0.3, 0.5]]},
    ]
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    for ch in (1, 2):
        d = tmp_path / "replay" / "192.168.13.21" / f"ch{ch}"
        d.mkdir(parents=True)
        cv2.imwrite(str(d / "0001.jpg"), make_frame())
    jpeg = (tmp_path / "replay" / "192.168.13.21" / "ch1" / "0001.jpg").read_bytes()

    class Lens:
        def __init__(self, plan):
            self.plan, self.calls = list(plan), []

        def fetch(self, retry=True):
            self.calls.append(retry)
            r = self.plan.pop(0) if len(self.plan) > 1 else self.plan[0]
            if isinstance(r, Exception):
                raise r
            return jpeg, None

    down, broken = Unreachable("응답 없음"), SourceError("500")
    lens1 = Lens([down, down, "ok", "ok", broken, "ok"])
    lens2 = Lens(["ok"])
    w = Worker(
        cfg_path, load_detector("fixture", None), tmp_path / "run", tmp_path / "data", tmp_path / "replay"
    )
    w.cams["192.168.13.21"].sources = [lens1, lens2]
    sts = [w.run_cycle(n)["cameras"]["192.168.13.21"] for n in range(1, 7)]
    w.stop()

    assert sts[0]["status"] == "no_response" and "건너뜀" in sts[0]["error"]
    # 연속 실패 주기 수 (화면은 3주기 이상일 때만 '응답 없음')
    assert [s["fail_cycles"] for s in sts] == [1, 2, 0, 0, 1, 0]
    # 응답 없음 → 렌즈2 건너뜀, 다음 주기 한 번만 → 회복한 주기도 한 번만 → 그다음부터 재시도 있음
    assert lens1.calls == [True, False, False, True, True, True]
    # 렌즈2 는 렌즈1 이 답한 주기에만 받는다. 서버 오류(5번째)는 카메라가 살아 있으므로 그대로 받는다
    assert lens2.calls == [False, True, True, True]
    assert [s["status"] for s in sts] == ["no_response", "no_response", "ok", "ok", "partial", "ok"]


def test_non_image_reply_is_retried(monkeypatch):
    """IDIS returnCode=301 처럼 이미지가 아닌 응답은 잠깐 뒤 다시 받는다.
    (현장에서 다른 장치의 스냅샷 요청과 겹칠 때 카메라가 가끔 거절했다: 카메라별 사이클의 0.2~4.7%)"""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    import pytest

    from parkai.core.config import Camera, CameraProfile
    from parkai.worker import sources
    from parkai.worker.sources import HttpSnapshotSource, SourceError, Unreachable

    monkeypatch.setattr(sources, "BUSY_WAITS", (0.01, 0.01))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    jpeg = cv2.imencode(".jpg", np.zeros((8, 8, 3), np.uint8))[1].tobytes()
    refuse = (b"returnCode=301", "text/plain")
    replies: list[tuple[bytes, str]] = []
    asked = []

    class Cam(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(1)
            body, kind = replies.pop(0) if replies else refuse
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Cam)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    prof = CameraProfile(snapshot_url="http://{ip}:{port}/snap?ch={channel}", auth="none")
    src = HttpSnapshotSource(Camera(ip="127.0.0.1", port=srv.server_address[1], profile="p"), prof, 1.0, 1)

    replies[:] = [refuse, refuse, (jpeg, "image/jpeg")]
    assert src.fetch()[0] == jpeg and len(asked) == 3  # 0.5초 뒤, 1초 뒤 두 번 더 받는다
    asked.clear()
    with pytest.raises(SourceError) as e:  # 계속 거절하면 그 이유 그대로 (응답은 했으니 Unreachable 아님)
        src.fetch()
    assert not isinstance(e.value, Unreachable) and "returnCode=301" in str(e.value) and len(asked) == 3
    asked.clear()
    replies[:] = [refuse, (jpeg, "image/jpeg")]
    with pytest.raises(SourceError):  # 지난 주기에 응답 없던 카메라는 한 번만
        src.fetch(retry=False)
    assert len(asked) == 1
    srv.shutdown()


def test_cycle_log_names_the_reason(caplog):
    """이상 카메라가 바뀔 때 이유를 줄여서 같이 남긴다 (현장에서 301·시간 초과를 바로 구분)."""
    import logging

    from parkai.core.logutil import CycleLog, short_error

    assert short_error("렌즈2: 이미지가 아닌 응답 (text/plain): returnCode=301") == "렌즈2: returnCode=301"
    timeout = "http://x/snap - HTTPConnectionPool(host='x'): Read timed out. (read timeout=3.0)"
    assert short_error(timeout) == "응답 시간 초과"
    log = logging.getLogger("test.cycle.reason")
    c = CycleLog(log, clock=lambda: 0.0)
    with caplog.at_level(logging.INFO, logger="test.cycle.reason"):
        c.add(1.0, 10.0, 2, [])
        c.add(1.0, 10.0, 2, ["10.0.0.5(partial)"], {"10.0.0.5": "렌즈2: returnCode=301"})
    assert "10.0.0.5 렌즈2: returnCode=301" in caplog.text


def test_record_image_is_scaled_down(tmp_path: Path):
    """5백만 화소 렌즈 2장을 그대로 붙이지 않고 렌즈 높이 720 으로 줄여 저장한다 (인코딩·SD 쓰기 약 1/4)."""
    data = json.loads(Path("examples/config.example.json").read_text(encoding="utf-8"))
    cam = data["cameras"][0]
    cam["profile"] = "IDIS 렌즈 2개"
    cam["slots"] = [
        {"no": 1, "lens": 0, "line": [[0.2, 0.5], [0.3, 0.5]]},
        {"no": 2, "lens": 1, "line": [[0.2, 0.5], [0.3, 0.5]]},
    ]
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    rng = np.random.default_rng(1)
    for ch in (1, 2):
        d = tmp_path / "replay" / "192.168.13.21" / f"ch{ch}"
        d.mkdir(parents=True)
        cv2.imwrite(str(d / "0001.jpg"), rng.integers(40, 200, (1944, 2592, 3), dtype=np.uint8))
        (d / "0001.json").write_text(json.dumps({"boxes": [[400, 700, 1000, 1300, 0.9]]}))
    w = Worker(
        cfg_path, load_detector("fixture", None), tmp_path / "run", tmp_path / "data", tmp_path / "replay"
    )
    st = w.run_cycle(1)
    w.stop()
    assert st["cameras"]["192.168.13.21"]["states"] == {"1": True, "2": True}
    rec = list((tmp_path / "data" / "results" / "192.168.13.21").glob("*.jpg"))
    assert len(rec) == 1 and cv2.imread(str(rec[0])).shape[:2] == (720, 1920)
    # 최신 이미지는 그대로 원본
    assert cv2.imread(str(tmp_path / "run" / "latest" / "192.168.13.21_0.jpg")).shape[:2] == (1944, 2592)


def test_stale_latest_images_are_removed(tmp_path: Path):
    """설정에서 빠진 카메라·렌즈의 최신 이미지는 지운다 (현장 보드에 지운 카메라 사진이 남아 있었다)."""
    cfg_path = tmp_path / "config.json"
    shutil.copy("examples/config.example.json", cfg_path)
    latest = tmp_path / "run" / "latest"
    latest.mkdir(parents=True)
    for name in ("192.168.99.9_0.jpg", "192.168.13.21_0.jpg", "192.168.13.21_1.jpg"):
        (latest / name).write_bytes(b"x")
    w = Worker(cfg_path, load_detector("fixture", None), tmp_path / "run", tmp_path / "data", None)
    keep = {f"{ip}_{i}.jpg" for ip, rt in w.cams.items() for i in range(len(rt.sources))}
    w.stop()
    left = {p.name for p in latest.glob("*.jpg")}
    assert "192.168.99.9_0.jpg" not in left and left <= keep
    assert "192.168.13.21_0.jpg" in left


def test_jpeg_size_and_half_decode_rule():
    """JPEG 헤더에서 크기를 읽고, 1/2 로 줄여도 1280x720 이상인 사진만 1/2 로 푼다."""
    from parkai.worker.pipeline import _decode_half, jpeg_size

    for w, h, half in [(2592, 1944, True), (2560, 1440, True), (1920, 1080, False), (2036, 880, False)]:
        for prog in (0, 1):  # 기본·프로그레시브 JPEG
            black = np.zeros((h, w, 3), np.uint8)
            data = cv2.imencode(".jpg", black, [cv2.IMWRITE_JPEG_PROGRESSIVE, prog])[1]
            assert jpeg_size(data.tobytes()) == (w, h)
            assert _decode_half(jpeg_size(data.tobytes())) is half
    assert jpeg_size(b"returnCode=301") is None and jpeg_size(b"\xff\xd8\xff") is None
    assert _decode_half(None) is False


def test_large_photo_is_decoded_at_half(tmp_path: Path):
    """5백만 화소 사진은 1/2 로 풀어 판정하고, 칸 좌표·검출 박스(비율)는 원본과 같게 나온다."""
    data = json.loads(Path("examples/config.example.json").read_text(encoding="utf-8"))
    cam = data["cameras"][0]
    cam["profile"] = "IDIS 렌즈 2개"
    cam["slots"] = [
        {"no": 1, "lens": 0, "line": [[0.2, 0.5], [0.3, 0.5]]},
        {"no": 2, "lens": 1, "line": [[0.6, 0.5], [0.7, 0.5]]},
    ]
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    rng = np.random.default_rng(2)
    for ch, (w, h) in ((1, (2592, 1944)), (2, (1920, 1080))):  # 렌즈1 만 1/2 대상
        d = tmp_path / "replay" / "192.168.13.21" / f"ch{ch}"
        d.mkdir(parents=True)
        cv2.imwrite(str(d / "0001.jpg"), rng.integers(40, 200, (h, w, 3), dtype=np.uint8))
        box = [0.15 * w, 0.4 * h, 0.35 * w, 0.6 * h, 0.9]  # 렌즈1: 칸1 위, 렌즈2: 칸2 와 떨어짐
        (d / "0001.json").write_text(json.dumps({"boxes": [box]}))
    w_ = Worker(
        cfg_path, load_detector("fixture", None), tmp_path / "run", tmp_path / "data", tmp_path / "replay"
    )
    st = w_.run_cycle(1)["cameras"]["192.168.13.21"]
    w_.stop()
    assert st["reduced"] == [0]
    assert st["states"] == {"1": True, "2": False}
    dets = sorted(st["dets"])
    assert dets[0][:5] == [0, 0.15, 0.4, 0.35, 0.6] and dets[1][:5] == [1, 0.15, 0.4, 0.35, 0.6]


def _replay_worker(tmp_path: Path, detector, cycle_sec: float | None = None) -> Worker:
    cfg_path = tmp_path / "config.json"
    data = json.loads(Path("examples/config.example.json").read_text(encoding="utf-8"))
    if cycle_sec is not None:
        data["runtime"]["cycle_target_sec"] = cycle_sec
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    cam_dir = tmp_path / "replay" / "192.168.13.21"
    cam_dir.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(cam_dir / "0001.jpg"), make_frame())
    return Worker(cfg_path, detector, tmp_path / "run", tmp_path / "data", replay_dir=tmp_path / "replay")


class _BrokenNpu:
    """모델 실행이 계속 실패하는 검출기 (NPU 고장 흉내). fail=False 면 정상(박스 없음)."""

    name = "broken"
    full_frame = False

    def __init__(self):
        self.fail = True

    def detect(self, image_bgr, conf, nms_iou, source_key=None, smooth=False):
        from parkai.backends import InferenceError

        if self.fail:
            raise InferenceError("NPU 실행 실패 (시험)")
        return []


def test_worker_exits_when_inference_keeps_failing(tmp_path: Path):
    """모든 카메라의 모델 실행이 5주기 이어서 실패하면 워커가 끝난다 (systemd 가 다시 띄움)."""
    import pytest

    from parkai.worker.pipeline import EXIT_INFER_FAIL, INFER_FAIL_EXIT_CYCLES

    w = _replay_worker(tmp_path, _BrokenNpu(), cycle_sec=0.01)
    with pytest.raises(SystemExit) as e:
        w.run_forever(max_cycles=20)
    assert e.value.code == EXIT_INFER_FAIL
    st = json.loads((tmp_path / "run" / "status.json").read_text(encoding="utf-8"))
    assert st["cycle"] == INFER_FAIL_EXIT_CYCLES
    assert st["cameras"]["192.168.13.21"]["status"] == "error"


def test_inference_recovery_resets_the_count(tmp_path: Path):
    npu = _BrokenNpu()
    w = _replay_worker(tmp_path, npu)
    for n in range(1, 4):
        w.run_cycle(n)
    assert w.infer_fail_cycles == 3
    npu.fail = False
    w.run_cycle(4)
    w.stop()
    assert w.infer_fail_cycles == 0


def test_worker_starts_from_backup_when_config_is_broken(tmp_path: Path):
    """설정이 깨졌으면 백업으로 시작하고 status.json 으로 알린다.
    다시 읽기 실패는 매 사이클 되풀이하지 않는다."""
    cfg_path = tmp_path / "config.json"
    shutil.copy("examples/config.example.json", cfg_path.with_name("config.json.bak"))
    cfg_path.write_bytes(b'{"cameras": [')
    w = Worker(cfg_path, load_detector("fixture", None), tmp_path / "run", tmp_path / "data")
    st = w.run_cycle(1)
    assert "192.168.13.21" in st["cameras"] and "백업" in st["config_warning"]

    cfg_path.write_bytes(b'{"cameras": 1}')  # 다시 깨진 내용으로 바뀜: 이전(백업) 설정 유지
    os.utime(cfg_path, (1, 1))
    st = w.run_cycle(2)
    assert "192.168.13.21" in st["cameras"] and "이전 설정" in st["config_warning"]

    shutil.copy("examples/config.example.json", cfg_path)  # 고쳐서 저장되면 안내가 사라진다
    os.utime(cfg_path, (2, 2))
    st = w.run_cycle(3)
    w.stop()
    assert st["config_warning"] is None
