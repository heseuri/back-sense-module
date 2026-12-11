"""Assemble reviewed YOLO additions and retain the existing v4 test split."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

import cv2
import numpy as np
from PIL import Image, ImageOps

from evaluate import IMAGE_SUFFIXES, LABELS, ground_truth, read_split

SPLITS = ("train","valid","test")
NEW_SPLITS = ("train","valid","holdout")


def digest(image_file):
    exact=hashlib.sha256(image_file.read_bytes()).digest()
    with Image.open(image_file) as opened:
        gray=ImageOps.exif_transpose(opened).convert("L")
        gray=np.asarray(gray.resize((32,32),Image.Resampling.LANCZOS),dtype=np.float32)
    fingerprints=[]
    for array in (gray,gray[:,::-1]):
        low=cv2.dct(array.copy())[:8,:8].ravel()[1:]
        value=sum(int(flag)<<i for i,flag in enumerate(low>np.median(low)))
        fingerprints.append(value)
    return exact, fingerprints


def duplicate(signature, known, max_distance):
    sha, hashes=signature
    for other_sha,other_hashes,name in known:
        if sha==other_sha or min((a^b).bit_count() for a in hashes for b in other_hashes)<=max_distance:
            return name
    return ""


def inside(root,value):
    path=(root/value).resolve(strict=True)
    if not path.is_file() or not path.is_relative_to(root):
        raise ValueError(f"Manifest path must identify a file beneath {root}: {value}")
    return path


def manifest_entries(filename):
    with filename.open(encoding="utf-8-sig",newline="") as r:
        reader=csv.DictReader(r)
        required={"image","label","group","split","source_url","license","review_status"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise ValueError(f"Manifest columns required: {', '.join(sorted(required))}")
        return list(reader)


def install(image, label, root, split, name):
    dest=root/split
    shutil.copyfile(image,dest/"images"/f"{name}{image.suffix.lower()}")
    shutil.copyfile(label,dest/"labels"/f"{name}.txt")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v4",type=Path,required=True)
    parser.add_argument("--add-root",type=Path)
    parser.add_argument("--manifest",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--min-additions",type=int,default=0,help="Minimum accepted new train and valid files")
    parser.add_argument("--hash-distance",type=int,default=6)
    args=parser.parse_args()
    if (args.add_root is None)!=(args.manifest is None):
        parser.error("--add-root and --manifest are used together")
    if not 0 <= args.hash_distance <= 63 or args.min_additions<0:
        parser.error("Invalid deduplication or image count setting")
    output=args.output.resolve()
    output.parent.mkdir(parents=True,exist_ok=True)
    if output.exists():
        parser.error(f"Output already exists: {output}")

    rows=manifest_entries(args.manifest) if args.manifest else []
    addition_root=args.add_root.resolve(strict=True) if args.add_root else None
    accepted=Counter()
    base_counts=Counter()
    decisions=[]
    known=[]
    groups={}
    with tempfile.TemporaryDirectory(prefix="yolo_dataset_",dir=output.parent) as temp:
        staged=Path(temp)/"dataset"
        for split in (*SPLITS,"holdout"):
            for subfolder in ("images","labels"):
                (staged/split/subfolder).mkdir(parents=True)
        for split in SPLITS:
            for image in read_split(args.v4/split):
                label=args.v4/split/"labels"/f"{image.stem}.txt"
                ground_truth(label)
                sha,hashes=digest(image)
                known.append((sha,hashes,f"v4/{split}/{image.name}"))
                install(image,label,staged,split,image.stem)
                base_counts[split]+=1

        # For overlapping images, preserve the evaluation split before selecting training samples.
        for row in sorted(rows,key=lambda r:{"holdout":0,"valid":1,"train":2}.get(r["split"],3)):
            split,group=row["split"],row["group"].strip()
            if split not in NEW_SPLITS or not group or not row["source_url"].strip() or not row["license"].strip():
                raise ValueError(f"Invalid provenance or split for {row['image']}")
            if groups.setdefault(group,split)!=split:
                raise ValueError(f"A source scene appears in multiple splits: {group}")
            if row["review_status"]!="reviewed":
                decisions.append({**row,"installed":"","decision":"review_required"})
                continue
            image,label=inside(addition_root,row["image"]),inside(addition_root,row["label"])
            if image.suffix.lower() not in IMAGE_SUFFIXES or label.suffix.lower()!=".txt":
                raise ValueError(f"Invalid image/label format for {image.name}")
            ground_truth(label)
            signature=digest(image)
            existing=duplicate(signature,known,args.hash_distance)
            if existing:
                decisions.append({**row,"installed":"","decision":f"similar_to:{existing}"})
                continue
            stem=f"v5_{split}_{accepted[split]+1:05d}"
            install(image,label,staged,split,stem)
            relative=f"{split}/images/{stem}{image.suffix.lower()}"
            decisions.append({**row,"installed":relative,"decision":"accepted"})
            known.append((*signature,relative))
            accepted[split]+=1

        count=accepted["train"]+accepted["valid"]
        if count<args.min_additions:
            raise ValueError(f"Accepted {count} additional train/valid images, need {args.min_additions}")
        report={"v4":dict(base_counts),"added":dict(accepted),"duplicate_threshold":args.hash_distance}
        (staged/"summary.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
        if decisions:
            with (staged/"sources.csv").open("w",encoding="utf-8-sig",newline="") as f:
                writer=csv.DictWriter(f,fieldnames=list(decisions[0]))
                writer.writeheader()
                writer.writerows(decisions)
        (staged/"data.yaml").write_text(
            "train: train/images\nval: valid/images\ntest: test/images\n"
            f"nc: {len(LABELS)}\nnames:\n"+"".join(f"  {i}: {name}\n" for i,name in enumerate(LABELS)),
            encoding="utf-8",
        )
        staged.rename(output)
    print(json.dumps(report,indent=2))


if __name__=="__main__":
    main()

