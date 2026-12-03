"""Compare YOLO detection weights against the same labeled images."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from ultralytics import YOLO

LABELS = ("electric_scooter", "electric_wheelchair")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
COLORS = ("#3dddff", "#ffbf59")


def read_split(root):
    image_dir, label_dir = root / "images", root / "labels"
    images = sorted(p for p in image_dir.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    stems = {p.stem for p in images}
    if not images or len(stems) != len(images) or stems != {p.stem for p in label_dir.glob("*.txt")}:
        raise ValueError(f"Image and label filenames do not match in {root}")
    return images


def ground_truth(filename):
    boxes = []
    for line in filename.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        cls, cx, cy, w, h = line.split()
        cls, cx, cy, w, h = int(cls), float(cx), float(cy), float(w), float(h)
        box = (cx-w/2, cy-h/2, cx+w/2, cy+h/2)
        if cls not in range(len(LABELS)) or not all(-1e-5 <= v <= 1+1e-5 for v in box) or min(w,h) <= 0:
            raise ValueError(f"Invalid YOLO box in {filename}: {line}")
        boxes.append((cls, tuple(min(1., max(0., v)) for v in box)))
    return boxes


def iou(a, b):
    intersection = max(0., min(a[2],b[2])-max(a[0],b[0])) * max(0., min(a[3],b[3])-max(a[1],b[1]))
    union = (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - intersection
    return intersection / union if union > 0 else 0.


def score_frame(truth, predictions, confidence, minimum_iou):
    totals = [[0, 0, 0] for _ in LABELS]
    remaining = set(range(len(truth)))
    for cls, confidence_value, box in sorted(predictions, key=lambda p:p[1], reverse=True):
        if confidence_value < confidence:
            continue
        matches = [(iou(box, truth[i][1]), i) for i in remaining if truth[i][0] == cls]
        overlap, index = max(matches, default=(0., -1))
        if overlap >= minimum_iou:
            remaining.remove(index)
            totals[cls][0] += 1
        else:
            totals[cls][1] += 1
    for i in remaining:
        totals[truth[i][0]][2] += 1
    return totals


def summarize(frames, confidence, minimum_iou):
    totals = [[0, 0, 0] for _ in LABELS]
    for truth, predictions in frames:
        for i, counts in enumerate(score_frame(truth, predictions, confidence, minimum_iou)):
            totals[i] = [a+b for a,b in zip(totals[i], counts)]
    rows = {}
    for label,(tp,fp,fn) in zip(LABELS,totals):
        rows[label] = {
            "tp": tp, "fp": fp, "fn": fn, "support": tp+fn,
            "precision": tp/(tp+fp) if tp+fp else None,
            "recall": tp/(tp+fn) if tp+fn else None,
            "f1": 2*tp/(2*tp+fp+fn) if tp+fp+fn else None,
        }
    return rows


def read_predictions(weights, images, args):
    model = YOLO(str(weights))
    mapping = model.names
    if tuple(mapping[i] for i in range(len(mapping))) != LABELS:
        raise ValueError(f"Unexpected class mapping in {weights}: {mapping}")
    output = {}
    for result in model.predict(
        source=[str(p) for p in images], stream=True, imgsz=args.imgsz, batch=args.batch,
        conf=min(args.thresholds), iou=0.7, device=args.device, verbose=False,
    ):
        output[Path(result.path).name] = [
            (int(cls), float(conf), tuple(coords))
            for cls,conf,coords in zip(
                result.boxes.cls.tolist(),result.boxes.conf.tolist(),result.boxes.xyxyn.tolist()
            )
        ]
    if set(output) != {p.name for p in images}:
        raise ValueError("Inference results do not cover the evaluation images")
    return output


def preview(original, truth, by_model, threshold, destination):
    image = Image.open(original).convert("RGB")
    image.thumbnail((520, 410))
    w,h = image.size
    caption = 26
    canvas = Image.new("RGB",(w*(1+len(by_model)),h+caption),"#172332")
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=13)
    series = [("Ground truth",[(c,None,b) for c,b in truth])]
    series += [(name, [p for p in predictions if p[1]>=threshold]) for name,predictions in by_model.items()]
    for i,(title,objects) in enumerate(series):
        draw.text((i*w+5,5),title,fill="white",font=font)
        canvas.paste(image,(i*w,caption))
        for cl,conf,box in objects:
            x0,y0,x1,y1 = (min(w-1,round(box[0]*w)),min(h-1,round(box[1]*h)),
                           min(w-1,round(box[2]*w)),min(h-1,round(box[3]*h)))
            x0,x1,y0,y1 = x0+i*w,x1+i*w,y0+caption,y1+caption
            draw.rectangle((x0,y0,x1,y1),outline=COLORS[cl],width=2)
            text = LABELS[cl] if conf is None else f"{LABELS[cl]} {conf:.2f}"
            label_w = round(draw.textlength(text,font=font)) + 6
            label_x = min(x0,(i+1)*w-label_w)
            label_y = max(caption,y0-16)
            draw.rectangle((label_x,label_y,label_x+label_w,label_y+16),fill=COLORS[cl])
            draw.text((label_x+3,label_y),text,fill="#162030",font=font)
    canvas.save(destination,quality=91)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", type=Path, required=True, help="A split directory containing images/ and labels/")
    parser.add_argument("--model", action="append", nargs=2, metavar=("NAME","WEIGHTS"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--batch", type=int, default=4)
    parser.add_argument("--iou", type=float, default=0.50)
    parser.add_argument("--thresholds", nargs="+", type=float, default=[0.15,0.20,0.25,0.30,0.35,0.40,0.45,0.50,0.60])
    parser.add_argument("--preview-conf", type=float, default=0.35)
    parser.add_argument("--previews", action="store_true")
    args = parser.parse_args()
    if not all(0 < c <= 1 for c in args.thresholds) or not 0 < args.iou <= 1:
        parser.error("Thresholds must be between 0 and 1")
    if args.previews and not min(args.thresholds) <= args.preview_conf <= 1:
        parser.error("Preview confidence must be at least the smallest evaluated threshold and at most 1")
    if len({name for name,_ in args.model}) != len(args.model):
        parser.error("Model names must be distinct")

    images = read_split(args.split)
    truths = {p.name: ground_truth(args.split/"labels"/f"{p.stem}.txt") for p in images}
    predictions = {name: read_predictions(Path(weights),images,args) for name,weights in args.model}
    report = {
        "images": len(images), "null_images": sum(not labels for labels in truths.values()),
        "imgsz":args.imgsz, "matching_iou":args.iou, "metrics":{},
    }
    args.output.mkdir(parents=True,exist_ok=True)
    with (args.output/"metrics.csv").open("w",encoding="utf-8",newline="") as f:
        keys = ("model","confidence","class","tp","fp","fn","support","precision","recall","f1")
        writer = csv.DictWriter(f,fieldnames=keys)
        writer.writeheader()
        for name,pred in predictions.items():
            trials = [(truths[p.name],pred[p.name]) for p in images]
            result = {}
            for confidence in args.thresholds:
                metrics = summarize(trials,confidence,args.iou)
                result[str(confidence)] = metrics
                for label,scores in metrics.items():
                    writer.writerow({"model":name,"confidence":confidence,"class":label,**scores})
            report["metrics"][name] = result
    (args.output/"metrics.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    if args.previews:
        folder = args.output/"previews"
        folder.mkdir(exist_ok=True)
        with (args.output/"per_image.csv").open("w",encoding="utf-8",newline="") as f:
            writer=csv.writer(f)
            writer.writerow(("image","model","class","confidence","tp","fp","fn"))
            for p in images:
                per_model={m:pred[p.name] for m,pred in predictions.items()}
                for name,boxes in per_model.items():
                    counts=score_frame(truths[p.name],boxes,args.preview_conf,args.iou)
                    for label,(tp,fp,fn) in zip(LABELS,counts):
                        writer.writerow((p.name,name,label,args.preview_conf,tp,fp,fn))
                preview(p,truths[p.name],per_model,args.preview_conf,folder/f"{p.stem}.jpg")
    print(json.dumps(report["metrics"],indent=2))


if __name__ == "__main__":
    main()

