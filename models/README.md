# models

모델 패키지 폴더. 바이너리(`.nb`, `.onnx`)는 Git에 올리지 않고 Release로 배포한다.

```
<모델 이름>/
  model.nb     보드 NPU용 (ST Edge AI Core로 생성)
  model.onnx   PC 개발용 (같은 모델)
  model.json   메타 정보
```

`model.json` 예:

현장 모델은 `base-v1` (화면 이름 "기본형 v1") 하나다 (2026-12-08 확정, 다른 후보 모델 패키지는 지웠다).
그 `model.json` 이 이 폴더에 있다. 앵커(`anchors`, 격자 단위)는 학습 설정 `tools/train/yolov2t_finetune.yaml` 과
같아야 한다. 보드에서는 `/var/lib/parkai/models/base-v1/` 에 `model.nb` 와 함께 둔다.

## 이름 규칙 (2026-12-09)

화면·설정 내보내기·진단 파일·로그에 모델 구조가 드러나지 않게, 모델 패키지는 중립 이름을 쓴다.

- 폴더 이름(설정 값): `<종류>-v<번호>` — `base-v1`, 나중에 `fisheye-v1`, 기본형을 다시 학습하면 `base-v2`
- 화면 이름: `model.json` 의 `label` — "기본형 v1", "어안형 v1"
- 구조·학습 방법(계보)은 번들에 넣지 않고 이 문서에만 적는다. 진단 파일에는 `model.nb` sha256 앞 8자리가 나오므로
  아래 표로 어떤 모델인지 찾는다
- 이름을 바꾸면 `parkai/core/config.py` 의 `MODEL_RENAMES` 에 옛 이름을 넣는다 (설정을 읽을 때·설치 때 바꿈)

| 이름 | 화면 | 옛 이름 | 계보 | model.nb 지문 |
| --- | --- | --- | --- | --- |
| base-v1 | 기본형 v1 | yolov2t_hf | ST yolov2t(COCO 사람 사전학습)를 현장 차량 1클래스로 추가 학습. 보드용 TFLite per-tensor int8 (입력 uint8 NHWC, 1/255 내장, 출력 1개 15x15x30 float) → ST Edge AI Core 2.2 로 model.nb (2026-11-09, [training.md](../docs/training.md) 'NPU 용 yolov2t') | 119ec556 |

설치 번들에 모델을 넣으려면 번들을 만드는 PC 의 `models/base-v1/model.nb` 에 두고 `packaging/build_bundle.sh` 를
실행한다 (`model.nb` 는 Git 에 없음). 현장에서 쓰는 `model.nb` (첫 현장 보드에서 받음, 2026-12-08):
5,201,956 바이트, sha256 `119ec5568948db8cf15d5a96576382480b3eb56412dab88b7dc09453f427a568`
