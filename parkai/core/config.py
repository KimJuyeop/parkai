"""설정 스키마.

설정의 원본은 SQLite(추후)이며, 내보내기/가져오기와 개발 단계에서는 JSON 파일을 쓴다.
구조는 docs/design.md 3단계 참고.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

SCHEMA_VERSION = 2  # 2: 렌즈(lenses), 좌표를 렌즈 사진 대비 비율로
MAX_SLOTS_PER_CAMERA = 12  # 서버 전송 ps01~ps12
MAX_LENSES = 4

Point = tuple[float, float]  # 렌즈 사진 대비 비율 (0~1)
Rect = tuple[float, float, float, float]  # x, y, w, h (렌즈 사진 대비 비율)


class SiteInfo(BaseModel):
    # 카메라의 담당 보드(board)와 비교해 이 보드가 처리할 카메라를 정한다. 비우면 모든 카메라를 처리
    # (현장명·전송용 보드 IP·network 는 2026-11-19 에 뺐다. 예전 설정 파일의 값은 읽을 때 무시된다)
    board_name: str = ""


class ResultsCfg(BaseModel):
    """기록 이미지: 선·박스를 그린 사진을 저장 장치에 남긴다 (현장 문의 때 원인 확인용).
    최신 이미지(웹 화면용, RAM)와는 별개라 꺼도 모니터링은 그대로다."""

    enabled: bool = True
    max_mb: int = Field(default=100, ge=10)  # 저장 상한. 넘으면 오래된 것부터 지운다
    # 상태 변화가 없어도 이 주기마다 1장 저장. SD카드 쓰기를 줄이려 1시간
    # (원인 확인에는 상태가 바뀐 순간의 사진이 쓸모 있다)
    save_interval_sec: int = Field(default=3600, ge=60)


class RuntimeCfg(BaseModel):
    cycle_target_sec: float = 10.0
    fetch_concurrency: int = 8
    fetch_timeout_sec: float = 3.0
    fetch_retries: int = 1
    results: ResultsCfg = ResultsCfg()


class ClassCfg(BaseModel):
    enabled: bool = True
    # 차량 인식 기준. 기본 모델은 0.7~0.85 에서 38대 결과가 같고 0.7 에서 그늘 속 검은 차(0.72)를 잡는다
    conf: float = 0.7


class JudgeCfg(BaseModel):
    # intersect: 선분이 박스에 닿으면 점유 (기존 Jetson 방식)
    # cover_ratio: 선분이 박스에 덮인 비율 + 옆 칸 배정 규칙
    mode: Literal["intersect", "cover_ratio"] = "intersect"
    cover_ratio: float = 0.6
    cover_ratio_shared: float = 0.9  # 한 박스가 여러 칸에 걸칠 때 추가 칸 인정 기준


class StabilizeCfg(BaseModel):
    # 칸 상태를 바꾸려면 새 판정이 연속 몇 번 같아야 하는지 (1 = 바로 반영). 방향마다 따로.
    # 기본 만차 1·공차 2 (2026-12-08): 빨강은 빨리, 녹색은 확실할 때 (docs/design.md 4절)
    to_occupied: int = Field(1, ge=1, le=10)  # 빈칸 → 차량 있음 (만차)
    to_empty: int = Field(2, ge=1, le=10)  # 차량 있음 → 빈칸 (공차)


class ImageCheckCfg(BaseModel):
    black_mean: float = 8.0  # 평균 밝기가 이보다 낮으면 검은 화면
    blur_var: float = 10.0  # 라플라시안 분산이 이보다 낮으면 흐림
    frozen_cycles: int = 6  # 이 사이클 수만큼 이미지가 완전히 같으면 정지
    # 라플라시안 분산이 이보다 크면 잡음이 많은 화면(밤)으로 보고, 모델에 넣을 때 화소를 평균해 줄인다.
    # 0 이면 끔
    noise_var: float = 5000.0


PRESETS: dict[str, tuple[JudgeCfg, StabilizeCfg]] = {
    "legacy": (JudgeCfg(mode="intersect"), StabilizeCfg(to_occupied=1, to_empty=1)),
    "standard": (JudgeCfg(mode="cover_ratio"), StabilizeCfg()),
}


# 이름을 바꾼 모델 패키지 (옛 이름 → 새 이름). 설정을 읽을 때 바꾼다. 모델 이름에 구조가 드러나지 않게
# 중립 이름으로 바꿨다 (2026-12-09). 계보는 models/README.md 에만 둔다
MODEL_RENAMES = {"yolov2t_hf": "base-v1"}


class DetectionCfg(BaseModel):
    # 판정 방식은 standard 로 고정 (화면에서 고르지 않음). legacy/custom 은 읽을 때 standard 로 바꾼다
    preset: Literal["legacy", "standard", "custom"] = "standard"
    model: str | None = "base-v1"  # models/ 아래 모델 패키지 이름 (화면에는 model.json 의 label)
    classes: dict[str, ClassCfg] = {"car": ClassCfg()}
    nms_iou: float = 0.45
    judge: JudgeCfg = JudgeCfg()
    stabilize: StabilizeCfg = StabilizeCfg()
    image_check: ImageCheckCfg = ImageCheckCfg()

    def effective(self) -> tuple[JudgeCfg, StabilizeCfg]:
        """실제 판정/안정화 설정. 판정 규칙은 프리셋(standard) 고정, 연속 횟수는 설정 값."""
        if self.preset == "custom":
            return self.judge, self.stabilize
        return PRESETS[self.preset][0], self.stabilize


FULL_COLOR = "red"  # 모두 차면 만공등은 항상 빨간색

# 만공등 색 선택지 (값: 표시 이름)
INDICATOR_COLORS = {
    "green": "녹색",
    "blue": "파란색",
    "yellow": "노란색",
    "white": "흰색",
    "purple": "보라색",
    "cyan": "하늘색",
}
# 카메라로 보내는 실제 LED 색 (IDIS ledControl color=0xRRGGBB)
LED_RGB = {
    "red": 0xFF0000,
    "green": 0x00FF00,
    "blue": 0x0000FF,
    "yellow": 0xFFFF00,
    "white": 0xFFFFFF,
    "purple": 0x8000FF,
    "cyan": 0x00FFFF,
}


class SlotType(BaseModel):
    id: str
    name: str
    color_available: str = "green"  # 이 종류의 빈칸이 있을 때 만공등 색


# 주차 종류는 고정 (순서도 이대로 표시). 바꿀 수 있는 것은 색뿐이다.
FIXED_SLOT_TYPES = [("normal", "일반"), ("compact", "경차"), ("disabled", "장애인"), ("ev", "전기차")]
# 빈칸일 때 만공등 기본 색 (현장 관례: 일반 녹색, 경차 보라, 장애인 파랑, 전기차 하늘색)
DEFAULT_SLOT_COLORS = {"normal": "green", "compact": "purple", "disabled": "blue", "ev": "cyan"}
DEFAULT_SLOT_TYPES = [
    SlotType(id=i, name=n, color_available=DEFAULT_SLOT_COLORS[i]) for i, n in FIXED_SLOT_TYPES
]


# IDIS 카메라 스냅샷 (Web API v1.6). streamIndex 1 은 동영상 전용이라 스냅샷이 안 된다
IDIS_SNAPSHOT_URL = "http://{ip}:{port}/cgi-bin/webSetup.cgi?action=videoStreamSnapshot&mode=1&streamIndex=2&channel={channel}"


# 만공등 제어 주소 템플릿에 쓸 수 있는 값 (카메라·제어기마다 다르므로 프로필에서 바꾼다)
LED_URL_FIELDS = ("ip", "ipaddress", "port", "controller_ip", "color", "color_hex", "rgb")
# IDIS Web API v1.6. %s: internal(카메라 내장 LED) / external(카메라에 연결한 외부 등)
LED_URL_IDIS = "http://{ip}:{port}/cgi-bin/webSetup.cgi?action=ledControl&mode=0&type=%s&color={color_hex}"
DEFAULT_LED_URL = LED_URL_IDIS % "internal"


class CameraProfile(BaseModel):
    snapshot_url: str  # {ip}, {port}, {channel}(렌즈 번호, 1부터), {channel0}(0부터) 치환
    auth: Literal["none", "basic", "digest"] = "digest"
    user: str = ""  # 이 프로필을 쓰는 카메라 공통 계정
    password: str = ""
    lenses: int = Field(1, ge=1, le=MAX_LENSES)  # 렌즈(영상 채널) 수. 렌즈마다 사진을 따로 받는다
    # 추론할 화면 영역 [x, y, w, h] (렌즈 사진 대비 비율). 모든 렌즈에 같게 적용
    views: list[Rect] = [(0.0, 0.0, 1.0, 1.0)]
    # 만공등 제어 주소 (HTTP GET). 응답에 returnCode= 가 있으면 0 이어야 성공
    led_url: str = DEFAULT_LED_URL

    @field_validator("led_url")
    @classmethod
    def _led_url_fields(cls, v: str) -> str:
        sample = {k: "x" for k in LED_URL_FIELDS}
        try:
            v.format(**sample)
        except (KeyError, IndexError, ValueError) as e:
            names = ", ".join("{" + k + "}" for k in LED_URL_FIELDS)
            raise ValueError(f"만공등 주소 형식 오류 ({e}). 쓸 수 있는 값: {names}") from e
        return v

    @field_validator("views")
    @classmethod
    def _views_in_range(cls, v: list[Rect]) -> list[Rect]:
        if not v:
            raise ValueError("분석 영역이 하나 이상 있어야 합니다")
        for x, y, w, h in v:
            if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > 1.0001 or y + h > 1.0001:
                raise ValueError(f"분석 영역은 사진 안의 비율(0~1)이어야 합니다: {[x, y, w, h]}")
        return v


class JudgeOverride(BaseModel):
    cover_ratio: float | None = None


class Slot(BaseModel):
    no: int = Field(ge=1, le=MAX_SLOTS_PER_CAMERA)
    type: str = "normal"
    lens: int = Field(0, ge=0, lt=MAX_LENSES)  # 렌즈 번호 (0부터)
    line: tuple[Point, Point]  # 렌즈 사진 대비 비율 (0~1)
    name: str = ""  # 선택 메모
    judge: JudgeOverride | None = None

    @field_validator("line")
    @classmethod
    def _line_in_range(cls, v: tuple[Point, Point]) -> tuple[Point, Point]:
        if any(not -0.001 <= c <= 1.001 for p in v for c in p):
            raise ValueError("선분 좌표는 렌즈 사진 대비 비율(0~1)이어야 합니다")
        return v


class Camera(BaseModel):
    ip: str
    port: int = 80
    profile: str
    own_account: bool = False  # True면 아래 계정 사용, False면 프로필 공통 계정
    user: str = ""
    password: str = ""
    controller_ip: str | None = None  # 용도 확인 필요 (Jetson 설정에서 옮겨 온 값)
    board: str | None = None  # 담당 보드명. None이면 어느 보드든 처리
    enabled: bool = True
    slots: list[Slot] = []

    @field_validator("slots")
    @classmethod
    def _unique_slot_no(cls, v: list[Slot]) -> list[Slot]:
        nos = [s.no for s in v]
        if len(nos) != len(set(nos)):
            raise ValueError("칸 번호가 중복되었습니다")
        if len(v) > MAX_SLOTS_PER_CAMERA:
            raise ValueError(f"카메라당 최대 {MAX_SLOTS_PER_CAMERA}칸까지 설정할 수 있습니다")
        return sorted(v, key=lambda s: s.no)


class ServerCfg(BaseModel):
    enabled: bool = False
    base_url: str = ""  # 예: http://192.168.0.197:8000
    path: str = "/api/camerastatuses"
    timeout_sec: float = 2.0

    @property
    def url(self) -> str:
        return self.base_url.rstrip("/") + self.path


class IndicatorCfg(BaseModel):
    enabled: bool = False
    resend_sec: float = 60.0  # 색이 같아도 이 주기마다 다시 보낸다 (카메라 재부팅 대비)
    # 빈칸이 여러 종류일 때 어느 종류의 색을 켤지 (앞일수록 먼저). 주차 종류 id 4개의 순서
    priority: list[str] = [i for i, _ in FIXED_SLOT_TYPES]

    @field_validator("priority", mode="before")
    @classmethod
    def _priority_all_types(cls, v) -> list[str]:
        """아는 종류만 순서대로 한 번씩, 빠진 종류는 기본 순서로 뒤에 붙인다."""
        ids = [i for i, _ in FIXED_SLOT_TYPES]
        out = []
        for t in v or []:
            if t in ids and t not in out:
                out.append(t)
        return out + [i for i in ids if i not in out]


class AppConfig(BaseModel):
    schema_version: int = SCHEMA_VERSION
    site: SiteInfo = SiteInfo()
    runtime: RuntimeCfg = RuntimeCfg()
    detection: DetectionCfg = DetectionCfg()
    slot_types: list[SlotType] = DEFAULT_SLOT_TYPES

    @field_validator("slot_types", mode="before")
    @classmethod
    def _fixed_slot_types(cls, v) -> list[SlotType]:
        """종류와 이름은 고정, 입력에서는 색만 가져온다 (예전 설정 파일도 자동 정리)."""
        colors = {}
        for t in v or []:
            d = t.model_dump() if isinstance(t, SlotType) else dict(t)
            if d.get("color_available") in INDICATOR_COLORS:
                colors[d.get("id")] = d["color_available"]
        return [
            SlotType(id=i, name=n, color_available=colors.get(i, DEFAULT_SLOT_COLORS[i]))
            for i, n in FIXED_SLOT_TYPES
        ]

    camera_profiles: dict[str, CameraProfile] = {}
    cameras: list[Camera] = []
    server: ServerCfg = ServerCfg()
    indicator: IndicatorCfg = IndicatorCfg()

    @model_validator(mode="before")
    @classmethod
    def _migrate(cls, data):
        """예전 설정 파일 자동 변환.
        - 카메라마다 비밀번호가 있었으면 개별 계정으로 유지
        - 판정 방식 기존(legacy)·직접 설정(custom) → 개선 방식(standard)
        - 연속 횟수 count 하나 → 차량 있음/빈칸 따로 (직접 설정이었으면 그 값, 아니면 2)
        - 이름을 바꾼 모델 (MODEL_RENAMES)
        - 버전 1: 기준 해상도(ref_size) 픽셀 좌표 → 렌즈 사진 대비 비율, 렌즈 1개
        """
        if not isinstance(data, dict):
            return data
        for cam in data.get("cameras") or []:
            if isinstance(cam, dict) and "own_account" not in cam and cam.get("password"):
                cam["own_account"] = True
        det = data.get("detection")
        if isinstance(det, dict):
            stab = det.get("stabilize") if isinstance(det.get("stabilize"), dict) else {}
            if "to_occupied" not in stab and "to_empty" not in stab:
                # 예전 count 는 직접 설정(custom)에서만 쓰였고, 기존·개선 방식은 횟수가 고정(개선 2회)이었다
                n = stab.get("count", 1) if det.get("preset") == "custom" else 2
                det["stabilize"] = {"to_occupied": n, "to_empty": n}
            if det.get("model") in MODEL_RENAMES:
                det["model"] = MODEL_RENAMES[det["model"]]
            if det.get("preset") in ("legacy", "custom"):
                det["preset"] = "standard"  # 판정 방식 고정 (2026-11-18, docs/design.md 4절)
        if int(data.get("schema_version") or 1) < 2:
            _migrate_v1(data)
        # 만공등 LED 위치(indicator.led_type) → 프로필의 만공등 주소 (2026-11-25, 제어 방식을 프로필마다)
        ind = data.get("indicator")
        led_type = ind.pop("led_type", None) if isinstance(ind, dict) else None
        if isinstance(ind, dict):
            ind.pop("protocol", None)
        for prof in (data.get("camera_profiles") or {}).values():
            if isinstance(prof, dict) and "led_url" not in prof:
                prof["led_url"] = LED_URL_IDIS % (
                    led_type if led_type in ("internal", "external") else "internal"
                )
        data["schema_version"] = SCHEMA_VERSION
        return data

    @model_validator(mode="after")
    def _check_refs(self) -> AppConfig:
        type_ids = {t.id for t in self.slot_types}
        seen_ips: set[str] = set()
        for cam in self.cameras:
            if cam.profile not in self.camera_profiles:
                raise ValueError(f"카메라 {cam.ip}: 없는 프로필 '{cam.profile}'")
            if cam.ip in seen_ips:
                raise ValueError(f"카메라 IP 중복: {cam.ip}")
            seen_ips.add(cam.ip)
            lenses = self.camera_profiles[cam.profile].lenses
            for s in cam.slots:
                if s.type not in type_ids:
                    raise ValueError(f"카메라 {cam.ip} {s.no}번 칸: 없는 주차 종류 '{s.type}'")
                if s.lens >= lenses:
                    raise ValueError(
                        f"카메라 {cam.ip} {s.no}번 칸: 렌즈 {s.lens + 1}이 없습니다 (렌즈 {lenses}개)"
                    )
        return self

    def camera_account(self, cam: Camera) -> tuple[str, str]:
        if cam.own_account:
            return cam.user, cam.password
        p = self.camera_profiles[cam.profile]
        return p.user, p.password

    def camera_lenses(self, cam: Camera) -> int:
        return self.camera_profiles[cam.profile].lenses

    def cameras_for_board(self) -> list[Camera]:
        """이 보드가 담당할 카메라. board가 비어 있으면 모두 담당."""
        me = self.site.board_name
        return [c for c in self.cameras if c.enabled and (c.board is None or not me or c.board == me)]


def _migrate_v1(data: dict) -> None:
    """설정 버전 1 (기준 해상도 픽셀 좌표, 사진 주소 하나) → 2."""
    refs: dict[str, tuple[float, float]] = {}
    for name, prof in (data.get("camera_profiles") or {}).items():
        if not isinstance(prof, dict):
            continue
        rw, rh = prof.pop("ref_size", None) or (1280, 960)
        refs[name] = (rw, rh)
        prof.setdefault("lenses", 1)
        if "views" in prof:
            prof["views"] = [[x / rw, y / rh, w / rw, h / rh] for x, y, w, h in prof["views"]]
        else:  # 예전 기본값: 1280x960 위 절반의 두 화면
            prof["views"] = [[0, 0, 0.5, 0.5], [0.5, 0, 0.5, 0.5]]
    ind = data.get("indicator")
    if isinstance(ind, dict) and ind.get("protocol") is None:  # 예전: 미정(null) → 기본값(idis)
        ind.pop("protocol", None)
    for cam in data.get("cameras") or []:
        if not isinstance(cam, dict):
            continue
        rw, rh = cam.pop("ref_size", None) or refs.get(cam.get("profile"), (1280, 960))
        for s in cam.get("slots") or []:
            if isinstance(s, dict) and "line" in s:
                s["line"] = [[x / rw, y / rh] for x, y in s["line"]]
                s.setdefault("lens", 0)


def load_config(path: str | Path) -> AppConfig:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return AppConfig.model_validate(data)


def backup_path(path: str | Path) -> Path:
    """설정 백업 파일 (config.json → config.json.bak). 웹이 저장할 때마다 같은 내용으로 함께 쓴다."""
    p = Path(path)
    return p.with_name(p.name + ".bak")


def load_config_safe(path: str | Path) -> tuple[AppConfig, str | None]:
    """설정을 읽는다. 파일이 없거나 깨졌으면(JSON·형식 오류) 백업으로 읽는다.

    돌려주는 두 번째 값은 백업을 쓸 때의 안내 문구(화면에 띄움), 아니면 None.
    백업도 없거나 깨졌으면 원래 오류를 그대로 낸다 (파일이 없으면 FileNotFoundError).
    설정 파일이 깨지면 예전에는 웹(모든 설정 API 오류)과 워커(시작할 때마다 실패)가 모두 멈춰
    SSH 로만 고칠 수 있었다 (2026-12-08 점검)."""
    try:
        return load_config(path), None
    except (OSError, ValueError) as e:  # JSON·글자 깨짐·형식 오류(ValidationError)는 ValueError
        bak = backup_path(path)
        try:
            cfg = load_config(bak)
        except (OSError, ValueError):
            raise e from None
        why = str(e).strip().splitlines()[0][:200] if str(e).strip() else type(e).__name__
        return cfg, f"설정 파일({Path(path).name})을 읽지 못해 백업({bak.name})으로 동작 중입니다: {why}"


def save_config(cfg: AppConfig, path: str | Path, include_passwords: bool = True) -> None:
    data = cfg.model_dump(mode="json")
    if not include_passwords:
        for cam in data["cameras"]:
            cam["password"] = ""
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
