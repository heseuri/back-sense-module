"""Train YOLO11 detection from a local v5 dataset while preserving previous runs."""
import argparse
import json
from pathlib import Path

import torch
from ultralytics import YOLO

from evaluate import ground_truth, read_split


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset",type=Path,required=True)
    parser.add_argument("--weights",type=Path,required=True,help="Local YOLO11n starting weights")
    parser.add_argument("--runs",type=Path,required=True)
    parser.add_argument("--name",default="rear_safety_v5")
    parser.add_argument("--device",default="auto",help="auto, cpu or a CUDA device index")
    parser.add_argument("--epochs",type=int,default=50)
    parser.add_argument("--imgsz",type=int,default=640)
    parser.add_argument("--batch",type=int,default=4)
    parser.add_argument("--patience",type=int,default=15)
    parser.add_argument("--freeze",type=int,default=0,help="Optionally freeze the first N modules")
    parser.add_argument("--wheelchair-repeats",type=int,default=1,
                        help="Repeat target-class wheelchair images in training only")
    args=parser.parse_args()
    if args.wheelchair_repeats<1:
        parser.error("--wheelchair-repeats must be positive")
    dataset=args.dataset.resolve(strict=True)
    weights=args.weights.resolve(strict=True)
    for split in ("train","valid","test"):
        for folder in ("images","labels"):
            if not (dataset/split/folder).is_dir():
                parser.error(f"Missing {dataset/split/folder}")
    cfg=dataset/"data.yaml"
    if not cfg.is_file():
        parser.error(f"Missing {cfg}")
    # Ultralytics resolves a relative YAML path against its configured dataset directory.
    # Use a small run-local config with an absolute root and avoid editing the dataset.
    args.runs.mkdir(parents=True,exist_ok=True)
    project=args.runs.resolve()
    conf_dir=project/"dataset_configs"
    conf_dir.mkdir(exist_ok=True)
    config=conf_dir/f"{args.name}.yaml"
    train_path="train/images"
    if args.wheelchair_repeats>1:
        train_list=conf_dir/f"{args.name}_train.txt"
        with train_list.open("x",encoding="utf-8") as stream:
            for image in read_split(dataset/"train"):
                ground=ground_truth(dataset/"train"/"labels"/f"{image.stem}.txt")
                repeats=args.wheelchair_repeats if any(cls==1 for cls,_ in ground) else 1
                stream.write((image.as_posix()+"\n")*repeats)
        train_path=train_list.as_posix()
    with config.open("x",encoding="utf-8") as stream:
        stream.write(
            "path: "+json.dumps(dataset.as_posix(),ensure_ascii=False)+"\n"
            "train: "+json.dumps(train_path,ensure_ascii=False)+"\n"
            "val: valid/images\ntest: test/images\n"
            "names:\n  0: electric_scooter\n  1: electric_wheelchair\n"
        )
    device=(0 if torch.cuda.is_available() else "cpu") if args.device=="auto" else args.device
    model=YOLO(str(weights))
    model.train(
        data=str(config), epochs=args.epochs,imgsz=args.imgsz,batch=args.batch,
        device=device,workers=0,patience=args.patience,mosaic=0.5,
        close_mosaic=min(10,max(0,args.epochs-1)),seed=42,freeze=args.freeze,
        project=str(project),name=args.name,exist_ok=False,plots=True,
    )
    checkpoint=Path(model.trainer.save_dir)/"weights"/"best.pt"
    if not checkpoint.is_file():
        raise FileNotFoundError(checkpoint)
    print(f"best.pt: {checkpoint}")


if __name__=="__main__":
    main()

