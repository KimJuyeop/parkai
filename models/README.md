# models

모델 패키지 폴더. 바이너리(`.nb`, `.onnx`)는 Git에 올리지 않고 Release로 배포한다.

```
<모델 이름>/
  model.nb     보드 NPU용 (ST Edge AI Core로 생성)
  model.onnx   PC 개발용 (같은 모델)
  model.json   메타 정보
```

`model.json` 예:

현장 모델은 `yolov2t_hf` 하나다 (2026-12-08 확정, 다른 후보 모델 패키지는 지웠다). 그 `model.json` 이
이 폴더에 있다. 앵커(`anchors`, 격자 단위)는 학습 설정 `tools/train/yolov2t_finetune.yaml` 과 같아야 한다.
보드에서는 `/var/lib/parkai/models/yolov2t_hf/` 에 `model.nb` 와 함께 둔다.

설치 번들에 모델을 넣으려면 번들을 만드는 PC 의 `models/yolov2t_hf/model.nb` 에 두고 `packaging/build_bundle.sh` 를
실행한다 (`model.nb` 는 Git 에 없음). 현장에서 쓰는 `model.nb` (첫 현장 보드에서 받음, 2026-12-08):
5,201,956 바이트, sha256 `119ec5568948db8cf15d5a96576382480b3eb56412dab88b7dc09453f427a568`
