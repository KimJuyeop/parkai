import json
import shutil

from fastapi.testclient import TestClient


def make_client(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    shutil.copy("examples/config.example.json", cfg)
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["cameras"][0]["password"] = "secret"
    cfg.write_text(json.dumps(data), encoding="utf-8")

    import parkai.web.app as appmod

    monkeypatch.setattr(appmod, "CONFIG", cfg)
    monkeypatch.setattr(appmod, "RUN_DIR", tmp_path / "run")
    return TestClient(appmod.app), cfg


def test_password_masked_and_kept(tmp_path, monkeypatch):
    client, cfg = make_client(tmp_path, monkeypatch)
    got = client.get("/api/v1/config").json()
    assert got["cameras"][0]["password"] == "****"

    got["cameras"][0]["slots"].append({"no": 6, "type": "ev", "line": [[0.1, 0.2], [0.3, 0.4]]})
    assert client.put("/api/v1/config", json=got).status_code == 200

    saved = json.loads(cfg.read_text(encoding="utf-8"))
    assert saved["cameras"][0]["password"] == "secret"  # 마스킹 값으로 덮어쓰지 않음
    assert saved["cameras"][0]["slots"][-1]["type"] == "ev"


def test_invalid_config_rejected(tmp_path, monkeypatch):
    client, cfg = make_client(tmp_path, monkeypatch)
    got = client.get("/api/v1/config").json()
    got["cameras"][0]["slots"].append({"no": 1, "line": [[0, 0], [0.1, 0.1]]})  # 번호 중복
    r = client.put("/api/v1/config", json=got)
    assert r.status_code == 422
    assert "중복" in " ".join(r.json()["detail"])


def test_status_when_worker_not_running(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, monkeypatch)
    assert client.get("/api/v1/status").json()["running"] is False


def test_status_includes_board_time(tmp_path, monkeypatch):
    """화면이 경과 시간을 보드 시계끼리 비교하도록 응답에 보드 시각(시간대 포함)을 붙인다.
    현장은 인터넷이 없어 보드 시계가 틀릴 수 있어, 브라우저 시계와 비교하면 워커가 돌아도 '정지'로 보인다."""
    import json
    from datetime import datetime

    client, _ = make_client(tmp_path, monkeypatch)
    (tmp_path / "run").mkdir(parents=True, exist_ok=True)
    old = {"updated_at": "2020-01-01T00:00:00+00:00", "cameras": {}}
    (tmp_path / "run" / "status.json").write_text(json.dumps(old))
    got = client.get("/api/v1/status").json()
    assert got["running"] is True
    assert datetime.fromisoformat(got["now"]).tzinfo is not None


def test_snapshot_bad_url_template_is_clear_error(tmp_path, monkeypatch):
    client, cfg = make_client(tmp_path, monkeypatch)
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["camera_profiles"]["2분할 카메라"]["snapshot_url"] = "http://{camip}/snap.jpg"
    cfg.write_text(json.dumps(data), encoding="utf-8")
    r = client.get("/api/v1/cameras/192.168.13.21/snapshot")
    assert r.status_code == 502  # 500이 아니라 원인 메시지
    assert "URL 형식" in r.json()["detail"]


def test_snapshot_url_accepts_ipaddress():
    from parkai.core.config import Camera
    from parkai.worker.sources import build_snapshot_url

    cam = Camera(ip="192.168.0.5", port=8080, profile="p")
    url = "http://{ipaddress}/cgi-bin/webSetup.cgi?action=videoStreamSnapshot&mode=1"
    assert build_snapshot_url(url, cam).startswith("http://192.168.0.5/cgi-bin")
    assert build_snapshot_url("http://{ip}:{port}/x", cam) == "http://192.168.0.5:8080/x"
    # 렌즈 번호: {channel} 은 1부터, {channel0} 은 0부터
    assert build_snapshot_url("x?c={channel}&z={channel0}", cam, 2) == "x?c=2&z=1"


def test_profile_account_masked_and_used(tmp_path, monkeypatch):
    client, cfg = make_client(tmp_path, monkeypatch)
    got = client.get("/api/v1/config").json()
    got["camera_profiles"]["2분할 카메라"]["password"] = "common-pw"
    got["cameras"][0]["own_account"] = False  # 공통 계정 사용
    assert client.put("/api/v1/config", json=got).status_code == 200
    got = client.get("/api/v1/config").json()
    assert got["camera_profiles"]["2분할 카메라"]["password"] == "****"
    assert client.put("/api/v1/config", json=got).status_code == 200  # 마스킹 그대로 다시 저장

    from parkai.core.config import load_config

    c = load_config(cfg)
    cam = c.cameras[0]
    assert c.camera_profiles[cam.profile].password == "common-pw"
    assert c.camera_account(cam) == ("admin", "common-pw")  # 개별 계정이 아니면 프로필 계정
    cam.own_account = True
    assert c.camera_account(cam) == (cam.user, "secret")


def test_old_config_with_camera_password_keeps_own_account():
    from parkai.core.config import AppConfig

    c = AppConfig.model_validate(
        {
            "camera_profiles": {"p": {"snapshot_url": "x"}},
            "cameras": [{"ip": "1.1.1.1", "profile": "p", "user": "u", "password": "pw"}],
        }
    )
    assert c.cameras[0].own_account and c.camera_account(c.cameras[0]) == ("u", "pw")


def test_system_reports_resources(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, monkeypatch)
    res = client.get("/api/v1/system").json()["resources"]
    assert set(res) == {"cpu_percent", "memory", "temperature_c", "storage"}
    if res["memory"]:  # Linux에서는 /proc/meminfo 로 읽힘
        assert 0 < res["memory"]["used_mb"] <= res["memory"]["total_mb"]


def test_default_indicator_colors_per_slot_type():
    from parkai.core.config import AppConfig

    colors = {t.id: t.color_available for t in AppConfig().slot_types}
    assert colors == {"normal": "green", "compact": "purple", "disabled": "blue", "ev": "cyan"}
    # 저장된 색은 그대로 유지
    cfg = AppConfig.model_validate({"slot_types": [{"id": "ev", "name": "x", "color_available": "white"}]})
    assert {t.id: t.color_available for t in cfg.slot_types}["ev"] == "white"


def test_snapshot_per_lens_from_samples(tmp_path, monkeypatch):
    """렌즈마다 사진을 따로 준다. 샘플 폴더는 <IP>/ch<렌즈>/ (첫 렌즈는 <IP>/ 도 됨)."""
    client, cfg = make_client(tmp_path, monkeypatch)
    import parkai.web.app as appmod

    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["cameras"][0]["profile"] = "IDIS 렌즈 2개"
    data["cameras"][0]["port"] = 1  # 실제 카메라는 없음 → 샘플로
    cfg.write_text(json.dumps(data), encoding="utf-8")
    for ch, body in [(1, b"\xff\xd8\xff lens1"), (2, b"\xff\xd8\xff lens2")]:
        d = tmp_path / "samples" / "192.168.13.21" / f"ch{ch}"
        d.mkdir(parents=True)
        (d / "0001.jpg").write_bytes(body)
    monkeypatch.setattr(appmod, "SAMPLES", tmp_path / "samples")
    monkeypatch.setattr(
        appmod.HttpSnapshotSource, "fetch", lambda self: (_ for _ in ()).throw(appmod.SourceError("x"))
    )
    assert client.get("/api/v1/cameras/192.168.13.21/snapshot?lens=0").content.endswith(b"lens1")
    assert client.get("/api/v1/cameras/192.168.13.21/snapshot?lens=1").content.endswith(b"lens2")
    assert client.get("/api/v1/cameras/192.168.13.21/snapshot?lens=2").status_code == 404


def test_models_lists_only_folders_with_model_json(tmp_path, monkeypatch):
    """모델 목록: model.json 이 있는 폴더만, 들어 있는 모델 파일과 함께 (화면에서 없는 모델을 못 고르게)."""
    client, _ = make_client(tmp_path, monkeypatch)
    import parkai.web.app as appmod

    root = tmp_path / "models"
    (root / "ready").mkdir(parents=True)
    meta = {"label": "기본형 v1", "arch": "yolov2t", "note": "구조·학습 설명"}
    (root / "ready" / "model.json").write_text(json.dumps(meta), encoding="utf-8")
    (root / "ready" / "model.nb").write_bytes(b"x")
    (root / "no_binary").mkdir()
    (root / "no_binary" / "model.json").write_text("{}", encoding="utf-8")
    (root / "junk").mkdir()
    monkeypatch.setattr(appmod, "MODELS", root)
    got = client.get("/api/v1/models").json()["models"]
    assert got == [  # 화면 이름만 주고, 모델 설명(구조·학습 방법)은 내보내지 않는다
        {"name": "no_binary", "label": "no_binary", "files": []},
        {"name": "ready", "label": "기본형 v1", "files": ["model.nb"]},
    ]


def test_images_zip_has_latest_originals_and_status(tmp_path, monkeypatch):
    """현재 이미지 내려받기: 렌즈별 최신 원본 사진 + status.json 을 압축 없이 ZIP 으로 (현장 분석용)."""
    import io
    import json
    import zipfile

    client, _ = make_client(tmp_path, monkeypatch)
    assert client.get("/api/v1/images.zip").status_code == 404  # 워커가 아직 없음
    latest = tmp_path / "run" / "latest"
    latest.mkdir(parents=True)
    (latest / "192.168.14.10_0.jpg").write_bytes(b"\xff\xd8a")
    (latest / "192.168.14.10_1.jpg").write_bytes(b"\xff\xd8b")
    (tmp_path / "run" / "status.json").write_text(json.dumps({"cameras": {}}))
    r = client.get("/api/v1/images.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert sorted(z.namelist()) == ["images/192.168.14.10_0.jpg", "images/192.168.14.10_1.jpg", "status.json"]
    assert all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist())
    assert z.read("images/192.168.14.10_1.jpg") == b"\xff\xd8b"


def test_saved_config_is_private(tmp_path, monkeypatch):
    """카메라 비밀번호가 평문이라 저장해도 600 을 유지한다 (예전엔 저장할 때마다 644 로 바뀜)."""
    import os

    import pytest

    if os.name != "posix":
        pytest.skip("파일 권한은 리눅스(보드)에서만 본다")
    client, cfg = make_client(tmp_path, monkeypatch)
    cfg.chmod(0o600)
    old = os.umask(0o022)
    try:
        assert client.put("/api/v1/config", json=client.get("/api/v1/config").json()).status_code == 200
    finally:
        os.umask(old)
    assert cfg.stat().st_mode & 0o777 == 0o600
    assert not cfg.with_suffix(".tmp").exists()


def test_ip_change_keeps_own_password(tmp_path, monkeypatch):
    """IP 를 바꾼 개별 계정 카메라: 화면이 보낸 prev_ip 로 옛 비밀번호를 찾는다.
    prev_ip 는 저장하지 않는다."""
    client, cfg = make_client(tmp_path, monkeypatch)
    got = client.get("/api/v1/config").json()
    cam = got["cameras"][0]
    assert cam["own_account"] and cam["password"] == "****"
    cam["prev_ip"], cam["ip"] = cam["ip"], "192.168.13.99"
    assert client.put("/api/v1/config", json=got).status_code == 200

    saved = json.loads(cfg.read_text(encoding="utf-8"))["cameras"][0]
    assert (saved["ip"], saved["password"]) == ("192.168.13.99", "secret")
    assert "prev_ip" not in saved


def test_camera_ip_must_be_ipv4(tmp_path, monkeypatch):
    """IP 는 최신·기록 이미지 경로에도 쓰이므로 '../' 같은 값은 저장하지 않는다."""
    client, cfg = make_client(tmp_path, monkeypatch)
    before = cfg.read_text(encoding="utf-8")
    for bad in ["../../tmp/x", "192.168.13.300", "cam1", ""]:
        got = client.get("/api/v1/config").json()
        got["cameras"][0]["ip"] = bad
        r = client.put("/api/v1/config", json=got)
        assert r.status_code == 422, bad
        assert "카메라 IP 형식 오류" in " ".join(r.json()["detail"])
    assert cfg.read_text(encoding="utf-8") == before


def test_export_never_includes_passwords(tmp_path, monkeypatch):
    """웹은 로그인이 없어 내보내기에 카메라 비밀번호를 넣지 않는다 (예전 ?passwords=true 도 무시)."""
    client, cfg = make_client(tmp_path, monkeypatch)
    for url in ["/api/v1/config/export", "/api/v1/config/export?passwords=true"]:
        data = client.get(url).json()
        items = [*data["cameras"], *data["camera_profiles"].values()]
        assert {x["password"] for x in items} == {""}, url
    saved = json.loads(cfg.read_text(encoding="utf-8"))
    assert saved["cameras"][0]["password"] == "secret"  # 보드에는 그대로


def test_broken_config_falls_back_to_backup(tmp_path, monkeypatch):
    """설정이 깨지면 웹은 백업으로 뜨고 화면에 알린다. 저장하면 설정·백업을 같이 고쳐 쓰고 안내가 사라진다."""
    client, cfg = make_client(tmp_path, monkeypatch)
    bak = cfg.with_name("config.json.bak")
    assert client.get("/api/v1/config").status_code == 200
    assert bak.exists()  # 백업이 없던 보드: 정상으로 읽힌 설정을 한 번 백업
    assert client.get("/api/v1/system").json()["config_warning"] is None

    cfg.write_bytes(b'{"cameras": [')  # 전원 차단 등으로 깨짐
    got = client.get("/api/v1/config").json()
    assert got["cameras"][0]["ip"] == "192.168.13.21"  # 백업 내용
    assert cfg.read_bytes() == bak.read_bytes()  # 백업으로 되살림 (워커는 바뀐 파일을 다시 읽음)
    assert cfg.with_name("config.json.broken").read_bytes() == b'{"cameras": ['  # 원인 확인용
    warn = client.get("/api/v1/system").json()["config_warning"]
    assert "되살렸습니다" in warn  # 되살린 뒤 파일은 정상이지만 안내는 남긴다

    assert client.put("/api/v1/config", json=got).status_code == 200
    saved = json.loads(cfg.read_text(encoding="utf-8"))
    assert saved["cameras"][0]["password"] == "secret"  # 백업의 비밀번호 유지
    assert cfg.read_bytes() == bak.read_bytes()
    assert client.get("/api/v1/system").json()["config_warning"] is None


def test_broken_config_without_backup_still_opens(tmp_path, monkeypatch):
    """백업도 없으면 빈 설정과 안내를 준다 (화면이 떠야 '가져오기'로 복구할 수 있다)."""
    client, cfg = make_client(tmp_path, monkeypatch)
    cfg.write_bytes(b"\x00\x00")
    r = client.get("/api/v1/config")
    assert r.status_code == 200 and r.json()["cameras"] == []
    assert "가져오기" in client.get("/api/v1/system").json()["config_warning"]


def test_diagnostics_zip_hides_passwords(tmp_path, monkeypatch):
    """진단 파일: 로그·상태·보드 정보·설정을 ZIP 하나로. 로그인 없이 받으므로 비밀번호는 어디서든 가린다."""
    import io
    import zipfile

    from parkai.web import diag

    client, cfg = make_client(tmp_path, monkeypatch)
    d = json.loads(cfg.read_text(encoding="utf-8"))
    prof = next(iter(d["camera_profiles"]))
    d["camera_profiles"][prof]["snapshot_url"] = (
        "http://{ip}/webcapture.jpg?user=admin&password=topsecret&stream=0"
    )
    cfg.write_text(json.dumps(d), encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    err = "404 · http://192.168.0.140/webcapture.jpg?user=admin&password=topsecret&stream=0"
    status = {"cameras": {"192.168.0.140": {"error": err}}}
    (run / "status.json").write_text(json.dumps(status), encoding="utf-8")
    log = (
        "2026-12-09T10:39:22+0900 board python[1056]: WARNING 이상 카메라 — "
        "http://192.168.0.140/webcapture.jpg?user=admin&password=topsecret&stream=0 - 404\n"
        "2026-12-09T10:40:00+0900 board python[1056]: INFO http://admin:topsecret@192.168.0.30/snap\n"
    )
    monkeypatch.setattr(diag, "journal", lambda unit: log)
    r = client.get("/api/v1/diagnostics.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "parkai-diag-" in r.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert set(z.namelist()) == {"worker.log", "web.log", "system.txt", "config.json", "status.json"}
    for name in z.namelist():
        text = z.read(name).decode("utf-8")
        assert "topsecret" not in text and "secret" not in text, name
    assert "password=***&stream=0" in z.read("worker.log").decode("utf-8")
    assert "http://admin:***@192.168.0.30" in z.read("worker.log").decode("utf-8")
    assert "버전" in z.read("system.txt").decode("utf-8")
    saved = json.loads(cfg.read_text(encoding="utf-8"))
    assert saved["cameras"][0]["password"] == "secret"  # 보드 설정은 그대로


def test_mask_secrets_keeps_empty_and_other_text():
    from parkai.web.diag import mask_secrets

    assert mask_secrets('"password": ""') == '"password": ""'  # 비어 있음은 그대로 보이게
    assert mask_secrets('"password": "x1"') == '"password": "***"'
    assert mask_secrets("http://h/a?pwd=1&ch=2") == "http://h/a?pwd=***&ch=2"
    assert mask_secrets("bypass=1 compass=2") == "bypass=1 compass=2"


def test_diagnostics_model_line_has_label_and_fingerprint(tmp_path):
    """진단 파일의 모델 줄: 이름·화면 이름·파일 지문만 (구조 이름은 없음)."""
    import hashlib

    from parkai.web.diag import model_text

    d = tmp_path / "base-v1"
    d.mkdir()
    (d / "model.json").write_text(json.dumps({"label": "기본형 v1", "arch": "yolov2t"}), encoding="utf-8")
    (d / "model.nb").write_bytes(b"model")
    sha = hashlib.sha256(b"model").hexdigest()[:8]
    assert model_text(tmp_path, "base-v1") == f"base-v1 (기본형 v1, {sha})"
    assert model_text(tmp_path, "missing") == "missing (model.nb 없음)"
