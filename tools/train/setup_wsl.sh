#!/usr/bin/env bash
# 학습 환경 설치 (WSL2 Ubuntu 22.04, NVIDIA GPU). 한 번만 실행한다.
#
#   bash tools/train/setup_wsl.sh            # ~/st_train 아래에 설치
#
# 전제: 윈도우에 NVIDIA 드라이버가 깔려 있다 (WSL 안에는 드라이버를 깔지 않는다).
#       WSL 안에서 `nvidia-smi` 가 GPU를 보여야 한다.
set -euo pipefail

BASE=${ST_TRAIN_DIR:-$HOME/st_train}
HERE=$(cd "$(dirname "$0")" && pwd)   # parkai/tools/train (입력 크기 변환 도구)
ZOO_COMMIT=a07f68a173bb42169e0dea9dbe0ae3a73f9e35a3   # stm32ai-modelzoo-services (2026-10-07), 검증한 버전
# 출발점: ST 사전학습 yolov2t (COCO 사람, 416). 현장 모델 base-v1(옛 이름 yolov2t_hf)을 이것으로 학습했다 (2026-11-09)
PRE=object_detection/yolov2t/ST_pretrainedmodel_public_dataset/coco_2017_person/yolov2t_416
MODELZOO_COMMIT=1423c78953a830903485135febe1dd98ff31aed8   # stm32ai-modelzoo (사전학습 모델)
PRE_SHA=e003c53616562d0e722e96cc4a6433d31a3a53ad92bd439e4429bfc0a78f4344

echo "[1/5] GPU 확인"
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader \
  || { echo "WSL에서 GPU가 안 보입니다. 윈도우 NVIDIA 드라이버를 최신으로 설치하세요."; exit 1; }

echo "[2/5] Python 3.12 (Model Zoo 요구 버전)"
if ! command -v python3.12 >/dev/null; then
  sudo apt-get update
  sudo apt-get install -y software-properties-common
  sudo add-apt-repository -y ppa:deadsnakes/ppa
  sudo apt-get update
  sudo apt-get install -y python3.12 python3.12-venv python3.12-dev
fi
sudo apt-get install -y build-essential git git-lfs libgl1 libglib2.0-0   # build-essential: pesq·pycocotools 컴파일

echo "[3/5] ST Model Zoo services ($ZOO_COMMIT)"
mkdir -p "$BASE"
cd "$BASE"
if [ ! -d stm32ai-modelzoo-services ]; then
  git clone https://github.com/STMicroelectronics/stm32ai-modelzoo-services.git
fi
git -C stm32ai-modelzoo-services fetch -q origin
git -C stm32ai-modelzoo-services checkout -q "$ZOO_COMMIT"
# 평가 배치가 64로 고정돼 있어 8GB 노트북 GPU에서 메모리 부족(ResourceExhaustedError)으로 멈춘다 → 8로
sed -i 's/        val_batch_size = 64$/        val_batch_size = 8   # parkai: 8GB GPU/' \
  stm32ai-modelzoo-services/object_detection/tf/src/datasets/utils/dataset_loaders.py
# per-tensor 최적화(quantization.optimize=true)를 켜면 최적화된 모델의 model.input 이 list 가 되어
# TFLite 양자화가 멈춘다 → 첫 입력의 모양을 읽게 고친다
sed -i 's/tuple(self.model.input.shape\[1:\])/tuple(self.model.inputs[0].shape[1:])/' \
  stm32ai-modelzoo-services/object_detection/tf/src/quantization/tf_quantizer.py

echo "[4/5] 가상환경 + 패키지 (몇 GB, 시간이 걸린다)"
python3.12 -m venv "$BASE/venv"
. "$BASE/venv/bin/activate"
pip install -q --upgrade pip
pip install -q -r stm32ai-modelzoo-services/requirements.txt
pip install -q "tensorflow[and-cuda]==2.18.0"   # 리눅스(WSL)에서 GPU 사용
# Model Zoo 는 시작할 때 torch 도 불러온다. GPU용 torch 는 TensorFlow 와 CUDA 라이브러리 버전이 맞지 않아
# 불러오기부터 실패하므로(ncclCommInitRankScalable), yolov2t(TensorFlow) 학습에 쓰지 않는 torch 는 CPU판으로 둔다.
pip install -q --force-reinstall --no-deps "torch==2.7.1" "torchvision==0.22.1" "torchaudio==2.7.1" \
  --index-url https://download.pytorch.org/whl/cpu
python -c "import torch; print('torch', torch.__version__, '(CPU)')"
python - <<'PY'
import tensorflow as tf
gpus = tf.config.list_physical_devices("GPU")
print("TensorFlow", tf.__version__, "GPU:", gpus)
assert gpus, "TensorFlow 가 GPU 를 못 찾았습니다"
PY

echo "[5/5] 출발점 모델 (ST 사전학습 yolov2t COCO 사람 416 → 480)"
mkdir -p "$BASE/pretrained"
URL="https://raw.githubusercontent.com/STMicroelectronics/stm32ai-modelzoo/$MODELZOO_COMMIT/$PRE/yolov2t_416.keras"
curl -fL -o "$BASE/pretrained/yolov2t_416.keras" "$URL"
echo "$PRE_SHA  $BASE/pretrained/yolov2t_416.keras" | sha256sum -c -
# Model Zoo 는 이어서 학습할 때 입력 크기를 모델 파일에서 읽는다. 판정 모델과 같은 480 으로 바꿔 둔다
python "$HERE/resize_keras_input.py" "$BASE/pretrained/yolov2t_416.keras" "$BASE/pretrained/yolov2t_480.keras" 480

echo "완료: $BASE  (활성화: . $BASE/venv/bin/activate)"
