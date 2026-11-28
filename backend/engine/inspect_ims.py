"""Read exact saved Surface parameters from an Imaris .ims HDF5 file; read-only."""
import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
WORKSPACE = SKILL
sys.path.insert(0, str(WORKSPACE / "runtime" / "deps"))
import h5py

def scalar(value):
    if hasattr(value, "shape") and value.shape:
        value = value.flat[0]
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").rstrip("\x00")
    if hasattr(value, "item"):
        return value.item()
    return value

def flag(root, key):
    return root.get(key, "false").lower() == "true"

def read_surfaces(path):
    result = []
    with h5py.File(path, "r") as f:
        if "Scene8/Content" not in f:
            raise ValueError("[E_IMS_SCENE] IMS 文件缺少 Scene8/Content 节点，无法回读 Surface 参数")
        for group_name, group in f["Scene8/Content"].items():
            if not group_name.startswith("MegaSurfaces"):
                continue
            name = scalar(group.attrs.get("Name", ""))
            uid = scalar(group.attrs.get("Id", -1))
            text = scalar(group.attrs.get("CreationParameters", ""))
            if not text and "CreationParameters" in group:
                text = scalar(group["CreationParameters"][0])
            row = {"name": name, "id": uid, "hdf5_group": group_name,
                   "unit": scalar(group.attrs.get("Unit", ""))}
            if "SurfaceModelInfo" in group:
                info = group["SurfaceModelInfo"]
                row["objects"] = len(info)
                row["saved_volume_sum"] = float(info["Volume"][:].astype("float64").sum())
            if not text:
                row["parameters_available"] = False
                result.append(row)
                continue
            r = ET.fromstring(text)
            rois = []
            for node in r.findall(".//bpRegionOfInterest"):
                lo = [int(v) for v in node.get("mMinXYZ", "").split()]
                hi = [int(v) for v in node.get("mMaxXYZ", "").split()]
                if len(lo) != 3 or len(hi) != 3:
                    raise ValueError("[E_IMS_ROI] 保存的 Surface ROI 坐标格式无效")
                rois.append({"name": node.get("mName"), "active": flag(node, "mActive"),
                             "min_xyz_api": lo, "max_xyz_api": hi,
                             "roi_gui_xyz_inclusive": [lo[0]+1,hi[0]+1,lo[1]+1,hi[1]+1,lo[2]+1,hi[2]+1],
                             "min_t": int(node.get("mMinT", "0")),
                             "max_t": int(node.get("mMaxT", "0"))})
            row.update(parameters_available=True,
                       roi_enabled=flag(r,"mEnableRegionOfInterest"), rois=rois,
                       source_channel_1based=int(r.get("mSourceChannelIndex","-1"))+1,
                       smooth_enabled=flag(r,"mEnableSmooth"),
                       smooth_um=float(r.get("mSurfaceGrainSize","0")),
                       automatic_threshold=flag(r,"mEnableAutomaticThreshold"),
                       threshold_lower_enabled=flag(r,"mActiveThreshold"),
                       stored_manual_threshold=float(r.get("mManualThresholdValue","0")),
                       threshold_upper_enabled=flag(r,"mActiveThresholdB"),
                       background_subtraction=flag(r,"mEnableEliminateBackground"),
                       split_touching_objects=flag(r,"mEnableRegionGrowing"))
            if row["automatic_threshold"]:
                row["threshold_note"] = "Stored manual value is not proof of the active automatic threshold"
            result.append(row)
    return result

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("image")
    p.add_argument("--surface")
    p.add_argument("--output")
    args = p.parse_args()
    path = Path(args.image)
    rows = read_surfaces(path)
    if args.surface:
        rows = [r for r in rows if r["name"] == args.surface]
        if len(rows) != 1:
            raise ValueError("[E_IMS_SURFACE_COUNT] 指定名称的已保存 Surface 数量不为 1")
    payload = {"image": str(path), "metadata_source": "saved_file_not_unsaved_live_state",
               "surfaces": rows}
    if args.output:
        out = Path(args.output)
        if not out.is_absolute() or WORKSPACE.resolve() not in out.resolve().parents or out.exists():
            raise ValueError("[E_IMS_OUTPUT_PATH] 输出路径必须为当前工作区内的全新绝对路径")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=True, indent=2))

if __name__ == "__main__":
    main()
