"""웹 설정 툴 API (FastAPI) + 정적 화면.

환경변수
  PARKAI_CONFIG   설정 파일 (기본 /var/lib/parkai/config.json)
  PARKAI_RUN_DIR  워커 상태/최신 이미지 (기본 /run/parkai)
  PARKAI_SAMPLES  카메라에 접속할 수 없을 때 쓸 샘플 이미지 폴더 (<폴더>/<카메라IP>/[ch<렌즈>/]*.jpg)
"""

from __future__ import annotations

import io
import ipaddress
import json
import os
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import requests
from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from requests.auth import HTTPBasicAuth, HTTPDigestAuth

from .. import BUILD, __version__
from ..core.config import LED_RGB, AppConfig, backup_path, load_config_safe
from ..core.system import board_ip, board_model, device_id, resources
from ..outputs.indicator import LedUrlError, led_ok, led_url
from ..outputs.server import build_payload
from ..worker.sources import IMAGE_EXT, HttpSnapshotSource, SourceError, image_media_type, replay_folder
from . import diag

CONFIG = Path(os.environ.get("PARKAI_CONFIG", "/var/lib/parkai/config.json"))
RUN_DIR = Path(os.environ.get("PARKAI_RUN_DIR", "/run/parkai"))
MODELS = Path(os.environ.get("PARKAI_MODELS", "/var/lib/parkai/models"))
SAMPLES = Path(os.environ["PARKAI_SAMPLES"]) if os.environ.get("PARKAI_SAMPLES") else None
STATIC = Path(os.environ.get("PARKAI_STATIC", Path(__file__).resolve().parent / "static"))

MASK = "****"

app = FastAPI(title="parkai", version=__version__)


# 설정 파일이 깨져 백업으로 되살렸거나, 백업도 없어 빈 설정을 보여 줄 때의 안내 (화면 맨 위에 표시).
# 되살린 안내는 다음 저장이나 웹 재시작까지 남긴다 (되살린 뒤엔 파일이 정상이라 바로 사라지면 아무도 모른다)
_config_warning: str | None = None


def _restore_from_backup(why: str) -> str:
    """깨진 설정을 config.json.broken 으로 옮겨 두고 백업으로 되살린다.
    워커는 바뀐 파일을 다음 사이클에 읽는다."""
    broken = CONFIG.with_name(CONFIG.name + ".broken")
    try:
        if CONFIG.exists():
            os.replace(CONFIG, broken)  # 원인 확인용 (전에 남은 것은 덮어씀)
        _atomic_write(CONFIG, backup_path(CONFIG).read_bytes())
    except OSError as e:
        return f"설정 파일({CONFIG.name})을 읽지 못해 백업으로 동작 중입니다 (되살리기 실패: {e}): {why}"
    when = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    return f"{when} 설정 파일({CONFIG.name})이 깨져 백업으로 되살렸습니다 (깨진 파일: {broken.name}): {why}"


def _cfg() -> AppConfig:
    """설정 읽기. 깨졌으면 백업(config.json.bak)으로 되살리고, 백업도 못 읽으면 빈 설정 + 안내.

    빈 설정이어도 화면이 떠야 '설정 파일 가져오기'로 복구할 수 있다 (예전엔 모든 설정 API 가 오류)."""
    global _config_warning
    try:
        cfg, used_backup = load_config_safe(CONFIG)
    except FileNotFoundError:
        return AppConfig()
    except (OSError, ValueError) as e:
        why = str(e).strip().splitlines()[0][:200] if str(e).strip() else type(e).__name__
        _config_warning = (
            f"설정 파일({CONFIG.name})이 깨졌고 백업도 없어 빈 설정을 보여 줍니다. "
            f"시스템 설정 '설정 파일 가져오기'로 복구하세요: {why}"
        )
        return AppConfig()
    if used_backup:
        _config_warning = _restore_from_backup(used_backup.split("입니다: ", 1)[-1])
        return cfg
    if _config_warning and "빈 설정" in _config_warning:  # 백업 없이 깨졌던 파일이 고쳐짐 (가져오기 등)
        _config_warning = None
    if not backup_path(CONFIG).exists():
        try:  # 백업이 없던 보드(이 기능 전 설치): 정상으로 읽힌 지금 설정을 한 번 백업해 둔다
            _atomic_write(backup_path(CONFIG), CONFIG.read_bytes())
        except OSError:
            pass
    return cfg


def _camera(cfg: AppConfig, ip: str):
    for c in cfg.cameras:
        if c.ip == ip:
            return c
    raise HTTPException(404, f"카메라 없음: {ip}")


def _atomic_write(path: Path, data: bytes) -> None:
    """임시 파일에 쓰고 디스크에 내린 뒤 바꿔 넣는다.

    - 권한 600: 카메라 비밀번호가 평문이라 설치 때 600 으로 두는데, 예전에는 저장할 때마다
      새 파일이 기본 권한(644)으로 바뀌었다
    - fsync: 바꿔 넣은 직후 전원이 끊겨도 빈 파일이 남지 않게 (SD카드, 설정 저장은 드물다)
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)  # 전에 남은 임시 파일이 있었으면 그 권한이 그대로라 다시 정한다
    os.replace(tmp, path)
    if hasattr(os, "O_DIRECTORY"):  # 바꿔 넣은 것(폴더 항목)도 디스크에 내린다. 윈도우 개발 PC 는 없음
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)


def _write_config(cfg: AppConfig) -> None:
    """설정과 백업(config.json.bak)을 같은 내용으로 차례로 쓴다. 워커는 파일 변경을 감지해 다음 사이클에 반영.

    하나씩 다 쓰고 다음 것을 쓰므로 전원이 끊겨도 둘 중 하나는 온전하다. 설정이 깨지면(SD 손상, 손으로 고치다
    실수) 웹·워커가 백업으로 뜨고 화면에 알린다. 백업은 저장 때만 쓰므로 SD 쓰기는 저장 한 번에 두 파일뿐."""
    global _config_warning
    data = json.dumps(cfg.model_dump(mode="json"), ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write(CONFIG, data)
    _atomic_write(backup_path(CONFIG), data)
    _config_warning = None


def _bad_camera_ips(data: dict) -> list[str]:
    """IPv4 가 아닌 카메라 IP. IP 는 최신·기록 이미지 경로에도 쓰이므로 '../' 같은 값을 막는다.
    (화면도 형식을 검사하지만 API 로 바로 저장하거나 설정 파일을 가져올 때를 위해 서버에서도 본다)"""
    bad = []
    for cam in data.get("cameras") or []:
        ip = cam.get("ip") if isinstance(cam, dict) else None
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            bad.append(f"카메라 IP 형식 오류: {ip!r}")
    return bad


def _errors(e: ValidationError) -> list[str]:
    out = []
    for err in e.errors():
        loc = ".".join(str(x) for x in err["loc"])
        out.append(f"{loc}: {err['msg']}" if loc else err["msg"])
    return out


# ---------- 시스템 / 상태 ----------


@app.get("/api/v1/system")
def system():
    cfg = _cfg()
    return {
        "version": BUILD,
        "device_id": device_id(),
        "board_model": board_model(),
        "board_ip": board_ip(cfg.server.base_url),
        "site": cfg.site.model_dump(),
        "model": cfg.detection.model,
        "preset": cfg.detection.preset,
        "config_path": str(CONFIG),
        "config_warning": _config_warning,
        "resources": resources(CONFIG.parent),
    }


MODEL_FILES = ("model.nb", "model.onnx", "model.tflite", "model.weights")


@app.get("/api/v1/models")
def models():
    """모델 폴더 아래에서 쓸 수 있는 모델 (model.json 과 모델 파일이 있는 폴더)."""
    out = []
    if MODELS.is_dir():
        for d in sorted(MODELS.iterdir()):
            if not (d / "model.json").is_file():
                continue
            files = [f for f in MODEL_FILES if (d / f).is_file()]
            # 화면 이름(label)만 준다. 모델 설명(구조·학습 방법)은 밖으로 내보내지 않는다 (2026-12-09)
            label = ""
            try:
                label = str(json.loads((d / "model.json").read_text(encoding="utf-8")).get("label", ""))
            except (OSError, ValueError):
                pass
            out.append({"name": d.name, "label": label or d.name, "files": files})
    return {"models": out}


@app.get("/api/v1/status")
def status():
    p = RUN_DIR / "status.json"
    if not p.exists():
        return JSONResponse({"running": False, "cameras": {}}, status_code=200)
    data = json.loads(p.read_text(encoding="utf-8"))
    data["running"] = True
    # 보드 시각: 화면이 '몇 초 전'·워커 정지를 보드 시계끼리 비교하게 한다. 현장은 인터넷(시간 동기화)이 없어
    # 보드 시계가 틀릴 수 있는데, 브라우저 시계와 비교하면 워커가 돌아도 '정지'로 보인다
    data["now"] = datetime.now(UTC).astimezone().isoformat(timespec="seconds")
    return data


# ---------- 설정 ----------


@app.get("/api/v1/config")
def get_config():
    data = _cfg().model_dump(mode="json")
    for item in [*data["cameras"], *data["camera_profiles"].values()]:
        item["password"] = MASK if item["password"] else ""
    return data


@app.put("/api/v1/config")
def put_config(data: dict = Body(...)):
    """설정 전체 저장. 비밀번호가 '****'이면 기존 값을 유지한다.

    카메라 IP 를 바꾼 경우 화면이 바꾸기 전 IP 를 prev_ip 로 함께 보낸다 (저장하지 않는 값).
    비밀번호는 IP 로 찾으므로, 없으면 IP 를 바꾼 개별 계정 카메라의 비밀번호가 빈 값이 됐다."""
    bad = _bad_camera_ips(data)
    if bad:
        raise HTTPException(422, bad)
    cur = _cfg()
    old_cam = {c.ip: c.password for c in cur.cameras}
    old_prof = {k: p.password for k, p in cur.camera_profiles.items()}
    for cam in data.get("cameras", []):
        prev = cam.pop("prev_ip", None)
        if cam.get("password") == MASK:
            key = prev if prev in old_cam else cam.get("ip")
            cam["password"] = old_cam.get(key, "")
    for name, prof in (data.get("camera_profiles") or {}).items():
        if prof.get("password") == MASK:
            prof["password"] = old_prof.get(name, "")
    try:
        cfg = AppConfig.model_validate(data)
    except ValidationError as e:
        raise HTTPException(422, _errors(e)) from e
    _write_config(cfg)
    return {"ok": True}


@app.get("/api/v1/config/export")
def export_config():
    """설정 내보내기 (백업·대체 보드용). 비밀번호는 넣지 않는다.

    웹은 로그인이 없어 같은 망에서 주소만 열면 받을 수 있으므로 카메라 계정을 내주지 않는다 (2026-12-08).
    비밀번호까지 그대로 옮기려면 root 비밀번호가 있는 SSH 로 config.json 을 복사한다
    (docs/field_test.md '보드 교체'). 가져올 때 비밀번호가 빈 곳은 지금 보드의 비밀번호를 유지하고,
    그래도 빈 곳은 화면이 알린다."""
    return Response(
        _export_json(),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="parkai-config.json"'},
    )


def _export_json() -> str:
    data = _cfg().model_dump(mode="json")
    for item in [*data["cameras"], *data["camera_profiles"].values()]:
        item["password"] = ""
    return json.dumps(data, ensure_ascii=False, indent=2)


@app.get("/api/v1/diagnostics.zip")
def diagnostics_zip():
    """진단 파일: 이번 부팅 이후 로그, 보드 정보, 판정 상태, 설정을 ZIP 하나로 (현장 문의용).
    비밀번호는 모두 가린다 (parkai/web/diag.py)."""
    name, data = diag.build_zip(system(), _export_json(), RUN_DIR / "status.json", MODELS)
    return Response(
        data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


@app.get("/api/v1/images.zip")
def images_zip():
    """워커가 지금 갖고 있는 렌즈별 최신 원본 사진과 status.json 을 ZIP 으로 (현장 분석용).
    JPEG 는 이미 압축돼 있어 압축하지 않고 담는다 (보드 CPU 를 쓰지 않게)."""
    files = sorted((RUN_DIR / "latest").glob("*.jpg"))
    if not files:
        raise HTTPException(404, "최신 이미지가 없습니다 (워커가 판정 중이 아님)")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for f in files:
            z.write(f, f"images/{f.name}")
        st = RUN_DIR / "status.json"
        if st.exists():
            z.write(st, "status.json")
    name = f"parkai-images-{datetime.now().astimezone().strftime('%Y%m%d_%H%M')}.zip"
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


# ---------- 카메라 영상 ----------


def _sample_image(ip: str, lens: int) -> Path | None:
    if SAMPLES is None:
        return None
    d = replay_folder(SAMPLES, ip, lens)
    files = sorted(p for p in d.glob("*") if p.suffix.lower() in IMAGE_EXT) if d.is_dir() else []
    return files[-1] if files else None


@app.get("/api/v1/cameras/{ip}/snapshot")
def snapshot(
    ip: str,
    lens: int = Query(0, ge=0),
    source: str = Query("auto", pattern="^(auto|live|sample)$"),
):
    """렌즈 하나의 스냅샷 (받은 원본 그대로). auto: 카메라 실패 시 샘플 이미지.
    화면이 분석 영역만 잘라 보여 주므로 여기서는 다시 인코딩하지 않는다."""
    cfg = _cfg()
    cam = _camera(cfg, ip)
    if lens >= cfg.camera_lenses(cam):
        raise HTTPException(404, f"렌즈 {lens + 1}이 없습니다")
    error = None
    data = None
    headers = {"Cache-Control": "no-store"}
    if source in ("auto", "live"):
        profile = cfg.camera_profiles[cam.profile]
        try:
            data, _ = HttpSnapshotSource(cam, profile, cfg.runtime.fetch_timeout_sec, 0, lens).fetch()
            headers["X-Parkai-Source"] = "live"
        except SourceError as e:
            error = str(e)
    if data is None and source in ("auto", "sample"):
        sample = _sample_image(ip, lens)
        if sample is not None:
            data = sample.read_bytes()
            headers["X-Parkai-Source"] = "sample"
            if error:  # 헤더는 latin-1만 가능하므로 URL 인코딩
                headers["X-Parkai-Error"] = quote(error[:300])
    if data is None:
        raise HTTPException(502, f"스냅샷을 가져오지 못했습니다: {error or '샘플 없음'}")
    return Response(data, media_type=image_media_type(data), headers=headers)


@app.get("/api/v1/cameras/{ip}/latest")
def latest_image(ip: str, lens: int = Query(0, ge=0)):
    """워커가 받은 렌즈 원본 (매 사이클 갱신)."""
    p = RUN_DIR / "latest" / f"{ip}_{lens}.jpg"
    if not p.exists() or p.parent != (RUN_DIR / "latest"):
        raise HTTPException(404)
    media = image_media_type(p.read_bytes()[:16])
    return FileResponse(p, media_type=media, headers={"Cache-Control": "no-store"})


# ---------- 만공등 테스트 ----------


@app.post("/api/v1/cameras/{ip}/led")
def led_test(ip: str, color: str = Body(..., embed=True)):
    """만공등에 색 하나를 바로 보내 본다 (설정의 만공등 사용 여부와 상관없이)."""
    cfg = _cfg()
    cam = _camera(cfg, ip)
    if color not in LED_RGB:
        raise HTTPException(422, f"색: {', '.join(LED_RGB)}")
    profile = cfg.camera_profiles[cam.profile]
    user, password = cfg.camera_account(cam)
    auth = None
    if profile.auth == "basic":
        auth = HTTPBasicAuth(user, password)
    elif profile.auth == "digest":
        auth = HTTPDigestAuth(user, password)
    try:
        url = led_url(cam, profile, color)
    except LedUrlError as e:
        return {"ok": False, "url": profile.led_url, "error": str(e)}
    try:
        r = requests.get(url, auth=auth, timeout=cfg.runtime.fetch_timeout_sec)
    except requests.RequestException as e:
        return {"ok": False, "url": url, "error": str(e)}
    ok, code = led_ok(r.status_code, r.text)
    return {"ok": ok, "url": url, "status_code": r.status_code, "return_code": code}


# ---------- 서버 전송 테스트 ----------


@app.post("/api/v1/server/test")
def server_test(camera_ip: str | None = Body(None, embed=True)):
    """현재 상태(없으면 전부 unknown)로 서버에 한 번 보내 본다."""
    cfg = _cfg()
    if not cfg.server.base_url:
        raise HTTPException(400, "서버 주소가 비어 있습니다")
    ip = camera_ip or (cfg.cameras[0].ip if cfg.cameras else "0.0.0.0")
    states: dict[int, bool] = {}
    p = RUN_DIR / "status.json"
    if p.exists():
        cam = json.loads(p.read_text(encoding="utf-8")).get("cameras", {}).get(ip, {})
        states = {int(k): v for k, v in cam.get("states", {}).items()}
    payload = build_payload(ip, board_ip(cfg.server.base_url), states)
    try:
        r = requests.post(cfg.server.url, json=payload, timeout=cfg.server.timeout_sec)
        return {"url": cfg.server.url, "status_code": r.status_code, "body": r.text[:500], "payload": payload}
    except requests.RequestException as e:
        return {"url": cfg.server.url, "error": str(e), "payload": payload}


if STATIC.is_dir():
    app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
