# 차량 검출 모델 학습 (yolov2t_hf)

현장 모델은 **yolov2t_hf** 하나다 (2026-11-18 기본, 2026-12-08 확정). 학습 흐름(1~6절)은 처음 검토한 st_yoloxn 과
같고 설정 파일만 `tools/train/yolov2t_finetune.yaml` 이다. st_yoloxn·st_full_pc 가 나오는 절과 표는 모델을 고른
과정의 기록이다 (해당 모델 패키지는 지웠다). `setup_wsl.sh` 는 yolov2t 출발점(`pretrained/yolov2t_480.keras`)을
받아 480 으로 바꿔 둔다 (2026-12-08, 전에는 st_yoloxn 을 받았다).

ST 사전학습 모델을 그대로 쓰면 현장 시점(천장 광각)의 차를 대부분 놓친다. 현장 사진으로 추가 학습한다.
정답 박스는 기존 현장 YOLOv4가 자동으로 만든다. 사람이 박스를 그리지 않는다.

```
현장 사진 ─▶ autolabel.py (YOLOv4) ─▶ split_dataset.py ─▶ ST Model Zoo 학습 ─▶ ONNX int8 ─▶ (보드 NPU .nb 변환)
```

학습 PC: 윈도우 + WSL2 Ubuntu 22.04, RTX 4070 Laptop 8GB.
TensorFlow 2.11 이후는 윈도우에서 직접 GPU를 쓰지 못해서 WSL 안에서 학습한다.

## 1. 사진 모으기

- 현장별 폴더: `사진/<현장>/<카메라IP>/*.jpg` (카메라 폴더까지 나누면 학습/시험을 카메라 단위로 나눌 수 있다)
- **렌즈 원본**을 쓴다. 렌즈 2개 카메라는 Jetson 이 저장한 `*.jpgleft.jpg` / `*.jpgright.jpg`(1280×720)가 원본이고,
  같은 이름의 `*.jpg`(1280×960)는 두 렌즈를 640×480 으로 줄여 붙인 합친 사진이라 쓰지 않는다 (autolabel 이 건너뜀).
- 학습 화면은 판정 화면(parkai 프로필의 분석 영역)과 같게 자른다: `--views full`(렌즈 사진 전체) 또는
  `--views square2`(가운데가 겹치는 정사각형 두 조각). **full 을 쓴다** (아래 비교).

렌즈 원본 학습(2026-10-30, 카메라 451대, 카메라 단위 361/45/45), per-channel ONNX, 38대 231칸 정답표:

| 입력 | 시험 mAP (float) | standard 틀린 칸 | legacy 틀린 칸 | 렌즈당 추론 |
| --- | --- | --- | --- | --- |
| YOLOv4 (기존, 참고) | - | 1 | 4 | - |
| full | 98.1 | 1 (.66 #2) | 7 | 1회 |
| square2 | 98.8 | 2 (.66 #2, .77 #6) | 5 | 2회 |

- 틀린 칸은 모두 '빈칸을 차로'이고 놓친 차는 없다. .66 #2 는 선분 위치 문제(모든 ST 모델 공통)
- square2 는 두 조각 경계(렌즈 가로 560~720px)에서 잘린 박스가 남는다 (박스 265개 중 42개, full 192개).
  잘린 박스가 옆 칸을 덮을 수 있고 추론도 2배라 full 로 정했다
- 38대 카메라 사진 일부가 학습 폴더에도 있어 절대 점수는 낙관적이다 (두 방식 상대 비교는 공정)
- 첫 학습(2026-10-26)은 렌즈 원본을 다시 좌우로 잘라(반쪽 화면) 학습했고, 판정은 합친 사진의 640×480 화면으로 해서
  학습과 판정 화면이 달랐다 (시험 세트의 62%가 반쪽 화면).
- 만차, 빈칸 많을 때, 시간대를 섞는다. 처음엔 2,000~5,000장

## 2. 자동 라벨링 (윈도우 또는 WSL, GPU 불필요)

darknet 모델은 OpenCV 4.x 에서만 읽힌다.

```sh
python -m venv .venv-label && . .venv-label/bin/activate      # 윈도우: .venv-label\Scripts\activate
pip install "opencv-python-headless<5" numpy
python tools/autolabel.py 사진 --cfg yolo.cfg --weights yolov4_best.weights --out dataset --views full --preview
```

- `dataset/preview/` 를 훑어본다. `review.txt` 에 애매한 화면 목록이 있다.
- 고칠 게 있으면 Label Studio 로 `dataset` 을 YOLO 형식으로 가져와 수정한다 (autolabel.py 설명 참고).

## 3. 학습/검증/시험 나누기

```sh
python tools/train/split_dataset.py dataset --out dataset_split
```

같은 카메라(파일 이름의 IP)의 화면은 학습/검증/시험 중 한쪽에만 들어간다 (`--group camera`, 기본).

## 4. 학습 환경 설치 (WSL, 한 번)

윈도우에 NVIDIA 드라이버만 최신으로 깔려 있으면 된다 (WSL 안에는 드라이버를 깔지 않는다).

```sh
bash tools/train/setup_wsl.sh          # ~/st_train 에 Model Zoo, 가상환경, 출발점 모델
```

끝에 `TensorFlow 2.18.0 GPU: [...]` 가 보이면 정상.

## 5. 학습

`tools/train/yolov2t_finetune.yaml` 을 복사해 `<HOME>`, `<SPLIT>` 경로를 바꾼다.
WSL 에서 윈도우 폴더는 `/mnt/c/Users/...` 로 보인다 (사진이 많으면 WSL 홈으로 복사하는 게 빠르다).

```sh
. ~/st_train/venv/bin/activate
cd ~/st_train/stm32ai-modelzoo-services/object_detection
# 1) 학습
python stm32ai_main.py --config-path /path/to/config --config-name yolov2t_finetune
# 2) 평가 → ONNX int8 양자화 → 양자화 모델 평가
# 학습 결과(best_model.keras)가 있는 가장 최근 폴더 (평가 실행도 폴더를 만들어서 단순히 최신 폴더를 고르면 안 된다)
OUT=$(dirname "$(ls -t tf/src/experiments_outputs/*/saved_models/best_model.keras | head -1)")/..
python stm32ai_main.py --config-path /path/to/config --config-name yolov2t_finetune \
  operation_mode=chain_eqe model.model_path=$(realpath $OUT)/saved_models/best_model.keras
# 3) 보드용 양자화: 마지막 출력 층만 float (전부 int8 이면 박스 크기가 뭉개진다. 아래 'NPU 용 yolov2t')
python <parkai>/tools/train/quantize_head_float.py $(realpath $OUT)/saved_models/best_model.keras <SPLIT>/train model.tflite
```

두 번에 나누는 이유: Model Zoo 는 학습과 평가를 한 번(chain_tqe)에 돌리면 darknet_yolo 시험 세트를
변환하지 않아 `test_path 'None'` 오류로 멈춘다.

결과: 1번 폴더의 `saved_models/best_model.keras`, 2번의 평가 점수(mAP), 3번의 `model.tflite` (보드·PC 에 쓰는 모델).
2번의 양자화 모델은 점수 확인용이다 (전부 int8 이라 쓰지 않는다).

## 6. 확인 → parkai 모델 패키지

1. PC 확인용: 5절 3번의 `model.tflite` 를 `models/base-v1/model.tflite` 로, 보드용: `.nb` 를 `model.nb` 로 (7절)
2. `model.json` 은 이미 있다 (입력 uint8 NHWC, 출력 1개 15x15x30, 1클래스, 격자 단위 앵커)
3. 같은 사진으로 YOLOv4 와 비교: `python tools/compare_models.py <사진> --model models/base-v1 --cfg ... --weights ...`

첫 학습(2026-10-26): 카메라 993대 x 1장, 150회 57분. 시험 198화면 mAP 99.0% (int8 98.3%).
샘플 12장 비교: YOLOv4 차량 89대 중 88대 찾음, YOLOv4 에 없는 박스 6.4% (학습 전 ST 모델 50.6% / 44.4%).

## 7. 보드 NPU 용 변환 (.nb)

ST Edge AI Core 는 MP2 모듈이 있는 2.2.0 을 쓴다 (3.x, 4.x 에는 MP2 모듈이 없다).

```sh
QT_QPA_PLATFORM=offscreen ./stedgeai-linux-onlineinstaller --root $HOME/ST/STEdgeAI \
  --accept-licenses --default-answer --confirm-command install stedgeai0202 stedgeai0202.stm32mpu
$HOME/ST/STEdgeAI/2.2/Utilities/linux/stedgeai generate --model model.tflite --target stm32mp25 --output out
```

양자화는 TFLite per-tensor (학습 설정 기본값). 보드 x-linux-ai-benchmark 결과 (480x480, 2026-10-27):

| 양자화 | .nb 변환 | 1회 추론 | NPU | 시험 198화면 정밀도/재현율/mAP |
| --- | --- | --- | --- | --- |
| ONNX per-channel | 됨 | 118.5ms | 6% (GPU 94%) | 94.8 / 96.4 / 98.3 |
| ONNX per-tensor | 실패 (E010) | - | - | 74.1 / 96.6 / 95.8 |
| TFLite per-tensor | 됨 | 21.6ms | 98.7% | 72.5 / 96.1 / 94.5 |

(아래는 첫 학습 때 판단. 2026-11-03 렌즈 원본 학습 뒤로는 per-channel 을 쓴다 → 바로 아래 표)

렌즈 원본 학습(full) 보드 실측, 렌즈 1장 (`tools/bench_model.py`, 워커 멈춤, 입력 변환·후처리 최적화 후):

| 양자화 | 실행 | 전처리+입력 변환+출력+후처리 | 합계 | 38대 231칸 틀린 칸 (기준 0.85, 개선 방식) |
| --- | --- | --- | --- | --- |
| per-channel (GPU) | 118.5ms | 20.5ms | 139ms | 0 |
| per-tensor (NPU) | 22.0ms | 15.0ms | 37ms | 9 (빈칸을 차로 8, 차를 놓침 1) |
| (참고) 첫 학습 per-tensor | - | - | - | 5 |

- 사진을 더 넣어 학습해도 per-tensor 는 나아지지 않았다 (양자화 방식 자체의 문제, 54/186 층이 depthwise)
- per-channel 로 보드당 렌즈 2개 카메라 약 36대 (10초 ÷ 0.28초). NPU 로 가려면 양자화 인식 학습(QAT)이나 다른 모델이 필요하다
- TFLite per-channel(st_yoloxn) 도 보드에서 GPU 로 돈다 (실행 117.9ms). ST 의 'MP2 는 per-channel 을 내부에서 per-tensor 로'
  는 depthwise 가 없는 모델(yolov2t 등) 얘기다

### NPU 용 yolov2t (2026-11-09)

이렇게 만든 현장 모델 `yolov2t_hf` 는 2026-12-09 부터 `base-v1` (화면 "기본형 v1") 이라는 중립 이름으로 쓴다
([models/README.md](../models/README.md) 이름 규칙). 아래 기록의 yolov2t_hf 가 이 모델이다.

일반 합성곱만 쓰는 ST yolov2t (COCO 사람 사전학습, ST SLA0044) 를 같은 데이터로 학습했다 (`tools/train/yolov2t_finetune.yaml`).

| 단계 | Model Zoo float / int8 mAP | 38대 231칸 틀린 칸 (기준 0.85) |
| --- | --- | --- |
| 기본 앵커, 150회 | 56.5 / 53.8 | 7 (차를 놓침 4) |
| 현장 k-means 앵커(격자 단위), 300회, 전부 int8 | 98.1 / 69.8 | 5 (차를 놓침 1) |
| 같은 모델, 마지막 출력 층만 float (`quantize_head_float.py`) | 98.1 / - | 3 (차를 놓침 1) |

- 기본 앵커는 사람용(0.07~0.86 격자)이라 차량 박스(2~6 격자)와 평균 IoU 0.07 → 납작한 박스가 많이 나왔다
- 전부 int8 이면 출력 층 30채널(위치·크기·점수)이 눈금 하나(0.4988)를 같이 써서 박스 크기가 1.6배 단위로 뭉개진다
- 남은 3칸(.85 #1, .91 #4, .77 #6)은 3픽셀 점 선분이나 옆 칸 박스 가장자리에 걸친 선분이다. 두 모델 모두 같은 차를 찾았다
- 보드 실측 (렌즈 1장, bench_model): 실행 16.2ms, 합계 24.5ms (GPU st_full_pc 139ms). 카메라 1대(렌즈 2) 45ms 대 265ms
- 보드 30대 재생 비교 (compare_judge, st_full_pc 기준): 개선 방식 191칸 중 2칸 다름(.77 #6, .91 #4), 일치 99.0%
- 2026-11-18 NMS 동점 처리를 고친 뒤 (기준값을 0.7 로 낮춰도 같음): 틀린 칸 2 (.85 #1, .91 #4), st_full_pc 0

### 야외·밤 사진 (2026-11-18, 옥상 NEXPA 카메라, 렌즈 1개 1920×1440)

칸 선분이 없어 박스로 비교했다 (앞줄 차는 사진을 보고 셈, 기준 0.85).

| 사진 | 앞줄 차 | st_full_pc (GPU) | yolov2t_hf (NPU) |
| --- | --- | --- | --- |
| 그늘·역광 낮 22대 | 58 | 58 | 57 (.113 검은 SUV 0.72) |
| 낮·새벽 12장 | 34 | 34 | 34 |
| 밤 2장 (카메라 저조도 모드, 녹색·잡음) | 4 | 0 | 0 |
| 밤 2장, 평균해 줄이기 + 3×3 중간값 | 4 | 4 | 4 |

- 빈칸(3칸)에는 두 모델 모두 박스를 그리지 않았다. 나머지 차이는 사진 끝에 잘린 차
- 밤에 못 잡은 원인은 잡음: 1920×1440 → 480 을 nearest 로 줄이면 화소 하나만 골라 잡음이 그대로 남는다.
  화면 검사도 통과한다 (잡음이 '선명함'으로 보임) → 밤에 차 있는 칸이 모두 빈칸으로 나간다
- 라플라시안 분산: 낮 149장(38대 IDIS 1280×720 포함) 최대 2,787, 밤 2장 15,639·18,125 → 기준 5000 ([design.md](design.md) 4절)
- 평균을 늘 쓰면 학습(nearest)과 달라져 낮이 조금 나빠진다 (38대 yolov2t_hf 틀린 칸 3→4, st_full_pc 0→1)
- yolov2t_hf 는 과속방지턱(노랑·검정 줄무늬)을 차로 잡았다 (.145 3장, 0.92~0.99). 통로라 칸 선분과 겹치지 않아
  판정에는 영향이 없지만, 칸 바로 앞에 방지턱이 있으면 주의
- 밤 사진이 2장뿐이라 기준값과 효과는 하룻밤 분량으로 다시 확인해야 한다. 길게는 밤 사진을 학습에 넣는다

### 다른 모델 검토 (2026-11-18): yolov2t_hf 유지

| 모델 | 보드 실측 (렌즈 1장, x-linux-ai-benchmark) | 판단 |
| --- | --- | --- |
| yolov2t_hf 480 | 15.74ms, NPU 88% | 유지 |
| ST STYOLO milli 480 (TFLite per-tensor) | 70.87ms, NPU 100% | 4.5배 느림 → 30대 5초 주기 불가 |
| ST STYOLO tiny 480 (TFLite per-tensor) | 81.79ms, NPU 100% | 탈락 |

- STYOLO: ONNX per-tensor 는 stedgeai 2.2 가 .nb 로 못 만든다 (E010). TFLite 로 바꿀 때 onnx2tf `-oiqt` 가 필요
  (MaxPool 가장자리를 dtype 최솟값으로 채워 양자화 눈금이 망가짐). 학습 전 PC 양자화 비교로는 st_yoloxn 보다 튼튼했다
- YOLOv8n: Ultralytics AGPL-3.0 (직접 학습한 모델도 포함) → 소스 공개 없이 제품에 넣으려면 유료 라이선스.
  ST 측정 256 입력 per-tensor 17.57ms, 480 이면 계산량 약 3.5배
- SSD MobileNet V2 FPNLite: depthwise 위주 → per-tensor 에서 st_yoloxn(186층 중 54층 depthwise, 틀린 칸 0→9)과 같은 위험
- 낮 사진에서 남은 오류는 선분 문제라 (두 모델이 같은 차를 찾음) 모델을 바꿔 얻을 것이 적다

parkai 후처리로 잰 시험 198화면 (정답 745대, `tools/eval_models.py`, 기준값 0.5):

| 모델 | NMS 0.45 정밀도/재현율 | NMS 0.3 정밀도/재현율 |
| --- | --- | --- |
| ONNX per-channel | 92.2 / 98.8 | 94.8 / 97.2 |
| TFLite per-tensor | 63.2 / 98.3 | 87.0 / 96.2 |

per-tensor 의 오검출은 대부분 한 차에 박스가 두 개 겹치거나 차보다 크게(두 대에 걸쳐) 나온 박스다.
'차가 없는 곳' 박스(NMS 0.3 에서 33개)는 대부분 YOLOv4 라벨이 놓친 화면 끝 잘린 차·오토바이다.
원인은 출력 합치기(concat)가 아니라 (per-channel ONNX 도 출력 눈금은 하나로 같다) 가중치 전체를 텐서당 눈금 하나로
양자화해서 생기는 차량 점수(obj) 흔들림이다 (ONNX 와 비교해 obj 로짓 평균 1.2~1.5 차이, 상자 크기는 0.1~0.2).
ST 의 per-tensor 최적화(`+quantization.optimize=true`: BN 접기, 층간 균등화 CLE, 클립)는 효과가 없었다
(Model Zoo 평가 66.0 / 96.0 / 94.9, 2026-10-27). setup_wsl.sh 가 이 기능의 Model Zoo 버그(model.input 이 list)는 고쳐 둔다.
보드용 .nb 는 입력 NHWC uint8 (PC 용 model.onnx 는 NCHW float) — 백엔드가 .nb 에서 직접 읽는다.

## 라벨 기준 (Label Studio 로 고칠 때도 같게)

- 박스는 보이는 차체 전체에 딱 맞게 (범퍼·미러·바퀴 바깥에 가장자리가 닿게). 여유도, 줄이기도 하지 않는다.
- 가려지거나 화면 끝에 잘린 차는 보이는 부분만.
- 화면에 보이는 차는 옆 칸·뒤쪽 차까지 전부 친다. 판정할 칸은 parkai 칸 선분이 고른다.
  (옆 차를 빼면 '차인데 차 아님'을 배워서 판정 칸의 차까지 덜 잡는다)
- 사람도 알아보기 힘든 아주 작은 먼 차는 빼도 되지만, 항상 같은 기준으로.
- 가장 중요한 것은 일관성. 비스듬한 각도에서 박스가 옆 칸 선분을 덮는 문제는 모델이 아니라
  판정(개선 방식: 덮인 비율 + 한 박스는 가장 잘 맞는 칸에만)으로 막는다.

## 주의

- 전처리(1/255, fit, nearest, rgb)와 앵커는 학습 설정과 `model.json` 이 반드시 같아야 한다.
- 학습 PC(WSL2, RTX 4070 Laptop 8GB)에서 2026-10-26 검증. setup_wsl.sh 에 torch CPU판·평가 배치 8 패치 포함.
