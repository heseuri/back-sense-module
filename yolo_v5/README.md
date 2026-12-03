# YOLO v5 데이터 보강과 모델 비교

후방 접근 감지 모듈의 전동 킥보드와 전동 휠체어를 학습하고, 동일한 테스트 이미지에서 두 모델의 탐지 결과를 비교합니다. 클래스 번호는 기존과 같은 `0 = electric_scooter`, `1 = electric_wheelchair`입니다.

## 데이터 구성

`assemble.py`는 Roboflow v4의 `train`, `valid`, `test`를 가져와 새 경로에 복사합니다. 추가 자료는 이미지와 YOLO TXT, 출처와 검수 결과가 있는 CSV를 받습니다. CSV에 필요한 열은 `image`, `label`, `group`, `split`, `source_url`, `license`, `review_status`입니다. 같은 영상 또는 같은 촬영 장면은 동일한 `group`에 넣고 하나의 분할에만 배정합니다. 추가 자료의 분할 값은 `train`, `valid`, `holdout`입니다. `review_status`가 `reviewed`인 이미지가 추가 대상입니다.

- `image`, `label`은 `--add-root` 아래의 파일 상대경로입니다.
- 기존 데이터와 추가 자료를 SHA-256 및 64비트 지각 해시로 검사합니다. 가까운 결과는 출처 CSV에서 확인할 수 있습니다.
- Roboflow 등에서 받은 클래스 번호는 반입 전에 확인합니다. 킥보드 위 사람을 감싸는 박스, 수동 휠체어와 의료용 이동 스쿠터는 대상과 구분합니다.
- 공개 데이터 출처별 저작자 및 라이선스 링크를 CSV에 보존합니다. 팀 학습 데이터와 테스트 이미지는 기존 방식대로 팀 내부에서 관리합니다.

## Windows에서 실행

PowerShell에서 프로젝트 최상위 폴더를 기준으로 실행합니다. Python에 설치할 패키지는 `ultralytics`입니다. CPU 또는 PyTorch가 인식하는 CUDA 장치를 쓸 수 있습니다.

팀에서 받은 `dataset_v5_add.zip`을 풀고, `--add-root`에 `dataset_v5_add` 폴더, `--manifest`에 그 안의 `sources.csv`를 지정합니다. `--v4`에는 기존 v4 데이터셋을 푼 폴더를 지정합니다.

```powershell
py yolo_v5/assemble.py --v4 "C:\path\dataset_v4" --add-root "C:\path\reviewed" --manifest "C:\path\reviewed.csv" --min-additions 500 --output "C:\path\dataset_v5"
py yolo_v5/train.py --dataset "C:\path\dataset_v5" --weights "C:\path\v4\best.pt" --runs "C:\path\runs" --device cpu --epochs 25 --imgsz 512 --batch 8 --patience 8 --freeze 6 --wheelchair-repeats 4
py yolo_v5/evaluate.py --split "C:\path\dataset_v5\test" --model v4 "C:\path\v4\best.pt" --model v5 "C:\path\runs\rear_safety_v5\weights\best.pt" --output "C:\path\results\legacy_test" --thresholds 0.35 --previews
py yolo_v5/evaluate.py --split "C:\path\dataset_v5\holdout" --model v4 "C:\path\v4\best.pt" --model v5 "C:\path\runs\rear_safety_v5\weights\best.pt" --output "C:\path\results\holdout" --thresholds 0.35 --previews
```

배포용 탐지 신뢰도는 검증 데이터에서 조정한 뒤 시험 데이터에 적용합니다. 비교 기준은 입력 640px, confidence 0.35, 동일 클래스 박스 간 IoU 0.50 이상, 예측과 정답의 일대일 대응입니다. v4 테스트 11장은 이전 개발에서도 사용했으므로 시범 사진 20장과 국내 거리 사진 41장 결과를 함께 봅니다.

## 통합 카메라 모델 실행

팀원이 모델을 바로 확인하려면 PR 브랜치에서 아래 명령을 실행합니다. 저장소에 있는 `yolo_v5/weights/best.pt`를 불러와 단일 이미지의 탐지 결과와 박스를 저장합니다. 신뢰도 0.55는 검증 데이터로 고른 값입니다.

```powershell
py -m yolo_v5.test_image --image "C:\path\test.jpg" --confidence 0.55 --output "C:\path\result.jpg"
```

라즈베리파이의 기존 카메라 실행 경로에도 가중치 경로와 confidence 값을 지정할 수 있습니다.

```bash
YOLO_CUSTOM_WEIGHTS="$PWD/yolo_v5/weights/best.pt" YOLO_CUSTOM_CONF=0.35 python yolo_v4/yolo_web_v4.py
```

[검증 결과](RESULTS.md)에서 v4와 v5의 테스트별 정상 탐지, 오탐, 재현율을 확인할 수 있습니다.

## 라이선스

이 디렉터리의 YOLO 코드는 [Ultralytics YOLO](https://github.com/ultralytics/ultralytics)를 사용합니다. v5 도구와 YOLO11n 계열 가중치는 [AGPL-3.0](LICENSE)으로 제공합니다. 사진과 라벨에 대한 이용 조건은 각 원본 출처의 라이선스를 따릅니다.

