"""CPU NMS for the axis-aligned YOLO detection models used on the Pi."""

from importlib import import_module

import numpy as np


def keep_indices(boxes, scores, iou_threshold):
    x1, y1, x2, y2 = boxes.T
    areas = np.maximum(0, x2 - x1) * np.maximum(0, y2 - y1)
    order = np.argsort(-scores, kind="stable")
    keep = []
    while order.size:
        first, rest = order[0], order[1:]
        keep.append(first)
        width = np.maximum(0, np.minimum(x2[first], x2[rest]) -
                           np.maximum(x1[first], x1[rest]))
        height = np.maximum(0, np.minimum(y2[first], y2[rest]) -
                            np.maximum(y1[first], y1[rest]))
        intersection = width * height
        union = areas[first] + areas[rest] - intersection
        overlap = np.divide(intersection, union, out=np.zeros_like(union),
                            where=union > 0)
        order = rest[overlap <= iou_threshold]
    return np.asarray(keep, dtype=np.int64)


def install_safe_nms():
    import torch
    import torchvision

    def nms(boxes, scores, iou_threshold):
        keep = keep_indices(boxes.detach().cpu().float().numpy(),
                            scores.detach().cpu().float().numpy(),
                            iou_threshold)
        return torch.as_tensor(keep, dtype=torch.long, device=boxes.device)

    torchvision.ops.nms = nms
    torchvision.ops.boxes.nms = nms
    # Older Ultralytics releases use torchvision directly from utils.ops.
    for name in ("ultralytics.utils.nms", "ultralytics.utils.ops"):
        try:
            module = import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name == name:
                continue
            raise
        if hasattr(module, "TorchNMS"):
            module.TorchNMS.nms = staticmethod(nms)
