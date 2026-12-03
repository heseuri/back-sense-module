"""Run the team's combined detector with the v5 weights on one local image."""
from pathlib import Path
import argparse
import json

import cv2
import numpy as np

from yolo_v4.detector import CombinedDetector

ROOT=Path(__file__).resolve().parent


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image",type=Path,required=True)
    parser.add_argument("--weights",type=Path,default=ROOT/"weights"/"best.pt")
    parser.add_argument("--confidence",type=float,default=0.35)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    source=args.image.resolve(strict=True)
    destination=args.output.resolve()
    if source==destination:
        parser.error("Choose a separate path for the annotated image")
    weights=args.weights.resolve(strict=True)
    frame=cv2.imdecode(np.frombuffer(source.read_bytes(),dtype=np.uint8),cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError(f"Unreadable image: {source}")
    detector=CombinedDetector(custom_weights=weights,custom_conf=args.confidence)
    detections,fps=detector.detect(frame)
    destination.parent.mkdir(parents=True,exist_ok=True)
    output=detector.draw(frame,detections,fps)
    ok,encoded=cv2.imencode(destination.suffix,output)
    if not ok:
        raise OSError(f"Cannot encode image: {destination}")
    destination.write_bytes(encoded.tobytes())
    print(json.dumps({"fps":fps,"detections":detections},indent=2))


if __name__=="__main__":
    main()

