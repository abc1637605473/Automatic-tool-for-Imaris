"""Pure-Python Excel export adapter for verified ROI volume results (no Node/external runtime)."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import uuid
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import core
import openpyxl
from completion_recovery import ANIMAL_UNSPECIFIED, FILE_SHEET, FILE_SUMMARY_HEADERS, FILE_SUMMARY_KEYS, file_summary
from sample_registry import reporting_rows, reporting_unit
from core import path_for_io
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo


TOOL_ROOT = Path(__file__).resolve().parent
NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
ET.register_namespace("", NS_MAIN)
ET.register_namespace("r", NS_REL)


def _nat_key(value: str) -> tuple:
    parts = re.split(r"(\d+)", str(value or ""))
    return tuple((0, int(p)) if p.isdigit() else (1, p.casefold()) for p in parts)


def _finite(val) -> float | None:
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _safe_sheet_part(value: str) -> str:
    return re.sub(r"[\\/?*\[\]:]", "_", value)


def _sheet_parts(zf: zipfile.ZipFile) -> dict[str, str]:
    workbook = ET.fromstring(zf.read("xl/workbook.xml"))
    rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rel_map = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels.findall(f"{{{NS_PKG}}}Relationship")}
    out = {}
    for sheet in workbook.findall(f".//{{{NS_MAIN}}}sheet"):
        target = rel_map[sheet.attrib[f"{{{NS_REL}}}id"]]
        part = target.lstrip("/") if target.startswith("/") else str(Path("xl") / target)
        out[sheet.attrib["name"]] = part.replace("\\", "/")
    return out


def _add_outline(xlsx_path: Path, plan: dict[str, dict[str, int]]) -> dict:
    """Add row outline levels using stdlib OOXML editing; no cell/style data is touched."""
    temp_path = xlsx_path.with_name(f".ol.{uuid.uuid4().hex[:8]}.xlsx")
    report = {"sheets": {}, "allRowsVisible": True, "maxOutlineLevel": 0}
    try:
        with zipfile.ZipFile(xlsx_path, "r") as source, zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as target:
            parts = _sheet_parts(source)
            by_part = {part: (name, rows) for name, rows in plan.items() if (part := parts.get(name))}
            for info in source.infolist():
                data = source.read(info.filename)
                if info.filename in by_part:
                    name, rows = by_part[info.filename]
                    root = ET.fromstring(data)
                    fmt = root.find(f"{{{NS_MAIN}}}sheetFormatPr")
                    if fmt is None:
                        fmt = ET.Element(f"{{{NS_MAIN}}}sheetFormatPr")
                        root.insert(0, fmt)
                    fmt.set("outlineLevelRow", "3")
                    applied = 0
                    level_counts = {"1": 0, "2": 0, "3": 0}
                    visible = True
                    for row in root.findall(f".//{{{NS_MAIN}}}row"):
                        row_idx = row.attrib.get("r", "")
                        level = rows.get(row_idx)
                        if level is not None:
                            row.set("outlineLevel", str(level))
                            row.attrib.pop("hidden", None)
                            row.attrib.pop("collapsed", None)
                            applied += 1
                            level_counts[str(level)] = level_counts.get(str(level), 0) + 1
                            report["maxOutlineLevel"] = max(report["maxOutlineLevel"], level)
                        visible &= row.attrib.get("hidden") != "1"
                    report["sheets"][name] = {
                        "outlineRows": applied, "plannedRows": len(rows), "visible": visible,
                        "levelCounts": level_counts,
                    }
                    report["allRowsVisible"] &= visible
                    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                target.writestr(info, data)
        temp_path.replace(xlsx_path)
    finally:
        temp_path.unlink(missing_ok=True)
    return report


def _add_table(ws, ref: str, name: str) -> None:
    tbl = Table(displayName=name, ref=ref)
    tbl.tableStyleInfo = TableStyleInfo(
        name="TableStyleMedium2", showFirstColumn=False, showLastColumn=False,
        showRowStripes=True, showColumnStripes=False,
    )
    ws.add_table(tbl)


def _style_header(ws, row_idx: int, col_count: int, font_size: int = 10, height: int = 32) -> None:
    fill = PatternFill("solid", fgColor="17365D")
    font = Font(name="Arial", size=font_size, bold=True, color="FFFFFF")
    align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[row_idx].height = height
    for col in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col)
        cell.fill = fill
        cell.font = font
        cell.alignment = align


def _build_workbook_pure(run_dir: Path, output: Path, report_path: Path) -> dict:
    run_io = core._win_long_path(run_dir)
    payload = json.loads((run_io / "results.json").read_text(encoding="utf-8"))
    snapshot = json.loads((run_io / "project_snapshot.json").read_text(encoding="utf-8"))
    manifest = json.loads((run_io / "manifest.json").read_text(encoding="utf-8"))
    final_verified = json.loads((run_io / "final_verified.json").read_text(encoding="utf-8"))
    source_run_dir = Path(manifest.get("source_run_dir") or run_dir).resolve()
    is_modern_batch = (
        (run_io / "batch_state.json").is_file()
        or (run_io / "field_jobs").is_dir()
        or final_verified.get("batch_format") == "field_queue_v1"
    )
    exec_manifest_path = run_io / "execution_manifest.json"
    if is_modern_batch and not exec_manifest_path.is_file():
        raise ValueError("[E_RECOVERY_BAD_MANIFEST] 该批次缺少执行清单，无法导出")
    exec_manifest = (
        json.loads(exec_manifest_path.read_text(encoding="utf-8"))
        if exec_manifest_path.is_file()
        else manifest
    )

    verified = [x for x in payload.get("results", []) if x.get("verified") is True]
    approved_list = exec_manifest.get("approved")
    approved_by_key = (
        {row["key"]: row for row in approved_list if isinstance(row, dict) and "key" in row}
        if isinstance(approved_list, list) and approved_list
        else None
    )
    for x in verified:
        if not x.get("row") or (not x.get("valid") and (x.get("total_um3") or 0) > 0):
            raise ValueError("[E_EXCEL_META] 核验结果记录元数据异常，无法生成汇总表")
        r = x["row"]
        if approved_by_key is not None:
            r_key = r.get("key")
            frozen_r = approved_by_key.get(r_key)
            if frozen_r is None:
                raise ValueError(f"[E_EXCEL_MANIFEST_MISMATCH] 聚合结果包含未在执行清单登记的 ROI：{r_key}")
            for k in ("group", "mouse_id", "section_id", "field_id", "candidate_id", "image", "path", "source_sha256", "roi"):
                if k in frozen_r and r.get(k) != frozen_r.get(k):
                    raise ValueError(f"[E_EXCEL_MANIFEST_MISMATCH] 聚合结果样本归属或选区与冻结清单不一致：{r_key} ({k})")
        if x.get("native_roi") is not None and r.get("native_roi") is not None and list(x["native_roi"]) != list(r["native_roi"]):
            raise ValueError(f"[E_EXCEL_ROI_MISMATCH] 核验结果顶层 native_roi 与嵌套 row.native_roi 坐标不一致：{r.get('key')}")
        if x.get("source_roi") is not None and r.get("roi") is not None and list(x["source_roi"]) != list(r["roi"]):
            raise ValueError(f"[E_EXCEL_ROI_MISMATCH] 核验结果顶层 source_roi 与嵌套 row.roi 坐标不一致：{r.get('key')}")
        stages = x.get("stages")
        if isinstance(stages, dict) and stages:
            for req_st in ("cell", "compartment", "engulfed", "total"):
                st_obj = stages.get(req_st)
                if not isinstance(st_obj, dict) or _finite(st_obj.get("volume_um3")) is None:
                    raise ValueError(f"[E_EXCEL_METRICS_MISMATCH] 核验记录缺少阶段 {req_st} 体积，拒绝导出")
            eng_s = float(stages["engulfed"]["volume_um3"])
            tot_s = float(stages["total"]["volume_um3"])
            iba1_s = float(stages["cell"]["volume_um3"])
            cd68_s = float(stages["compartment"]["volume_um3"])
            eng_v0 = _finite(x.get("engulfed_um3"))
            tot_v0 = _finite(x.get("total_um3"))
            if eng_v0 is None or abs(eng_v0 - eng_s) > max(1e-6, 1e-6 * max(abs(eng_v0), abs(eng_s))):
                raise ValueError("[E_EXCEL_METRICS_MISMATCH] engulfed_um3 与阶段体积不一致，拒绝导出")
            if tot_v0 is None or abs(tot_v0 - tot_s) > max(1e-6, 1e-6 * max(abs(tot_v0), abs(tot_s))):
                raise ValueError("[E_EXCEL_METRICS_MISMATCH] total_um3 与阶段体积不一致，拒绝导出")
            if bool(x.get("valid") is True) != (tot_s > 0):
                raise ValueError("[E_EXCEL_METRICS_MISMATCH] valid 标志与分母体积不一致，拒绝导出")
            cd68_v0 = _finite(x.get("cd68_um3"))
            if cd68_v0 is not None and abs(cd68_v0 - cd68_s) > max(1e-6, 1e-6 * max(abs(cd68_v0), abs(cd68_s))):
                raise ValueError("[E_EXCEL_METRICS_MISMATCH] cd68_um3 与阶段体积不一致，拒绝导出")
            iba1_v0 = _finite(x.get("iba1_um3"))
            if iba1_v0 is not None and abs(iba1_v0 - iba1_s) > max(1e-6, 1e-6 * max(abs(iba1_v0), abs(iba1_s))):
                raise ValueError("[E_EXCEL_METRICS_MISMATCH] iba1_um3 与阶段体积不一致，拒绝导出")
            if "cd68_iba1_ratio" in x:
                raw_ratio = x.get("cd68_iba1_ratio")
                if iba1_s > 0:
                    exp_ratio = cd68_s / iba1_s
                    r0 = _finite(raw_ratio)
                    if r0 is None or abs(r0 - exp_ratio) > max(1e-6, 1e-6 * max(abs(r0), abs(exp_ratio))):
                        raise ValueError("[E_EXCEL_METRICS_MISMATCH] cd68_iba1_ratio 与阶段比值不一致，拒绝导出")
                elif raw_ratio is not None:
                    raise ValueError("[E_EXCEL_METRICS_MISMATCH] IBA1 为零时 cd68_iba1_ratio 必须为空")
            if "flags" in x:
                got_flags = x.get("flags")
                if not isinstance(got_flags, list):
                    raise ValueError("[E_EXCEL_METRICS_MISMATCH] 核验记录质控标记 flags 与冻结边界及体积关系不一致，拒绝导出")
                allowed_base = set(r.get("flags") or [])
                got_set = set(got_flags)
                for flg in got_flags:
                    if flg == "numerator_exceeds_denominator":
                        if not (eng_s > tot_s):
                            raise ValueError("[E_EXCEL_METRICS_MISMATCH] 核验记录质控标记 flags 与冻结边界及体积关系不一致，拒绝导出")
                    elif flg not in allowed_base:
                        raise ValueError("[E_EXCEL_METRICS_MISMATCH] 核验记录质控标记 flags 与冻结边界及体积关系不一致，拒绝导出")
                if eng_s > tot_s and "numerator_exceeds_denominator" not in got_set:
                    raise ValueError("[E_EXCEL_METRICS_MISMATCH] 核验记录质控标记 flags 与冻结边界及体积关系不一致，拒绝导出")
                if "source_roi" in x and not allowed_base.issubset(got_set):
                    raise ValueError("[E_EXCEL_METRICS_MISMATCH] 核验记录质控标记 flags 与冻结边界及体积关系不一致，拒绝导出")

    export_rows = reporting_rows([x["row"] for x in verified], exec_manifest, snapshot)
    statistical_unit = reporting_unit(export_rows)
    file_mode = statistical_unit == "file"
    roi_records = []
    for x, r in zip(verified, export_rows):
        source_box = r.get("roi") or x.get("source_roi") or r.get("native_roi") or x.get("native_roi") or []
        native_box = r.get("native_roi") or x.get("native_roi") or source_box
        mapping_status = str(
            r.get("native_mapping_status")
            or x.get("native_mapping_status")
            or ("same_verified" if list(source_box) == list(native_box) else "")
        )
        stages = x.get("stages") or {}
        if isinstance(stages, dict) and stages:
            total_v = _finite((stages.get("total") or {}).get("volume_um3"))
            eng_v = _finite((stages.get("engulfed") or {}).get("volume_um3"))
            cd68_v = _finite((stages.get("compartment") or {}).get("volume_um3"))
            iba1_v = _finite((stages.get("cell") or {}).get("volume_um3"))
        else:
            total_v = _finite(x.get("total_um3"))
            eng_v = _finite(x.get("engulfed_um3"))
            cd68_v = _finite(x.get("cd68_um3"))
            iba1_v = _finite(x.get("iba1_um3"))
        pct = (eng_v / total_v * 100.0) if (x.get("valid") is True and total_v and total_v > 0 and eng_v is not None) else None
        cd68_iba1 = (cd68_v / iba1_v) if (iba1_v is not None and iba1_v > 0 and cd68_v is not None) else None
        flags = list(dict.fromkeys(list(r.get("flags") or []) + list(x.get("flags") or [])))
        roi_records.append({
            "key": r.get("key", ""),
            "group": r.get("group", ""),
            "mouse": r.get("mouse_id", ""),
            "section": str(r.get("section_id", "")),
            "field": str(r.get("field_id", "")),
            "roi": r.get("candidate_id", ""),
            "image": r.get("image", ""),
            "source": r.get("path", ""),
            "x0": _finite(source_box[0]) if len(source_box) > 0 else None,
            "x1": _finite(source_box[1]) if len(source_box) > 1 else None,
            "y0": _finite(source_box[2]) if len(source_box) > 2 else None,
            "y1": _finite(source_box[3]) if len(source_box) > 3 else None,
            "z0": _finite(source_box[4]) if len(source_box) > 4 else None,
            "z1": _finite(source_box[5]) if len(source_box) > 5 else None,
            "nativeZ0": _finite(native_box[4]) if len(native_box) > 4 else None,
            "nativeZ1": _finite(native_box[5]) if len(native_box) > 5 else None,
            "zMappingStatus": mapping_status,
            "engulfed": eng_v,
            "total": total_v,
            "percent": pct,
            "cd68": cd68_v,
            "iba1": iba1_v,
            "cd68Iba1": cd68_iba1,
            "valid": bool(x.get("valid") is True and pct is not None),
            "flags": "；".join(flags),
            "verified": bool(x.get("verified") is True),
        })
    roi_records.sort(key=lambda a: (
        a["group"].casefold(), a["mouse"].casefold(),
        _nat_key(a["section"]), _nat_key(a["field"]), _nat_key(a["roi"]),
    ))

    def mouse_id_key(rec):
        return json.dumps([rec["group"], rec["mouse"]], ensure_ascii=False, separators=(",", ":"))

    seen_mice = {}
    for rec in roi_records if not file_mode else ():
        k = mouse_id_key(rec)
        if k not in seen_mice:
            seen_mice[k] = {"key": k, "group": rec["group"], "mouse": rec["mouse"]}
    mouse_groups = sorted(seen_mice.values(), key=lambda a: (a["group"].casefold(), a["mouse"].casefold()))

    mouse_summary = []
    for item in mouse_groups:
        rows = [r for r in roi_records if mouse_id_key(r) == item["key"]]
        good = [r for r in rows if r["valid"]]
        good_ci = [r for r in rows if r["cd68Iba1"] is not None]
        mean_pct = (sum(r["percent"] for r in good) / len(good)) if good else None
        sum_eng = sum((r["engulfed"] or 0.0) for r in good)
        sum_tot = sum((r["total"] or 0.0) for r in good)
        mean_ci = (sum(r["cd68Iba1"] for r in good_ci) / len(good_ci)) if good_ci else None
        sum_cd68 = sum((r["cd68"] or 0.0) for r in good_ci) if good_ci else None
        sum_iba1 = sum((r["iba1"] or 0.0) for r in good_ci) if good_ci else None
        mouse_summary.append({
            "key": item["key"], "group": item["group"], "mouse": item["mouse"],
            "n": len(rows), "validN": len(good),
            "meanPercent": mean_pct,
            "weightedPercent": (sum_eng / sum_tot * 100.0) if sum_tot != 0 else None,
            "sumEngulfed": sum_eng, "sumTotal": sum_tot,
            "meanCd68Iba1": mean_ci,
            "weightedCd68Iba1": (sum_cd68 / sum_iba1) if (sum_iba1 and sum_iba1 > 0) else None,
            "sumCd68": sum_cd68, "sumIba1": sum_iba1,
        })

    files_summary = file_summary(roi_records) if file_mode else []
    verified_field_count = len(files_summary) if file_mode else len({(r["group"], r["mouse"], r["section"], r["field"]) for r in roi_records})
    if final_verified.get("complete") is True and int(final_verified.get("roi_count", -1)) != len(roi_records):
        raise ValueError(f"[E_EXCEL_ROI_COUNT] 批次核验摘要 ROI 数量（{final_verified.get('roi_count')}）与实际核验结果数（{len(roi_records)}）不一致")
    if final_verified.get("complete") is True and int(final_verified.get("field_count", -1)) != verified_field_count:
        raise ValueError(f"[E_EXCEL_FIELD_COUNT] 批次核验摘要视野数量（{final_verified.get('field_count')}）与实际核验视野数（{verified_field_count}）不一致")

    by_key = {r["key"]: r["percent"] for r in roi_records}
    source_percent_mismatch = []
    for x in verified:
        src_pct = _finite(x.get("percent"))
        comp = by_key.get((x.get("row") or {}).get("key", ""))
        if src_pct is not None and comp is not None and abs(src_pct - comp) > 1e-7:
            source_percent_mismatch.append({"key": (x.get("row") or {}).get("key", ""), "sourcePercent": src_pct, "computedPercent": comp})
    if source_percent_mismatch:
        raise ValueError(f"[E_EXCEL_PERCENT_MISMATCH] 吞噬百分比复算与原始核验结果不一致：{json.dumps(source_percent_mismatch, ensure_ascii=False)}")

    wb = openpyxl.Workbook()
    summary = wb.active
    summary.title = FILE_SHEET if file_mode else "小鼠汇总"
    used_sheet_names = {summary.title, "全部ROI明细", "参数与质控"}
    mouse_sheets = {}
    for idx, item in enumerate(mouse_groups):
        base = _safe_sheet_part(f"{item['group']}-{item['mouse']}")[:25] or f"mouse_{idx + 1}"
        name = base
        suffix = 2
        while name in used_sheet_names:
            tail = f"_{suffix}"
            suffix += 1
            name = f"{base[:31 - len(tail)]}{tail}"
        used_sheet_names.add(name)
        mouse_sheets[item["key"]] = wb.create_sheet(title=name)
    all_roi = wb.create_sheet(title="全部ROI明细")
    qc = wb.create_sheet(title="参数与质控")

    for sh in wb.worksheets:
        sh.views.sheetView[0].showGridLines = False

    navy = "17365D"
    blue = "D9EAF7"
    light = "F3F6FA"
    text_color = "263238"
    base_font = Font(name="Arial", size=10, color=text_color)
    title_font = Font(name="Arial", size=14, bold=True, color=navy)
    sub_font = Font(name="Arial", size=9, italic=True, color="566573")

    # 1. 小鼠汇总
    summary["A1"] = f"MOAB2 ROI 吞噬相关体积分数：{summary.title}"
    summary["A1"].font = title_font
    summary["A2"] = "小鼠主指标为有效 ROI 百分比的算术均值；体积加权比另列。数值来自 verified ROI，未纳入 pending 或 unreviewed。"
    summary["A2"].font = sub_font
    summary.row_dimensions[2].height = 30
    sum_headers = ["组别", "小鼠", "已核验ROI数", "有效ROI数", "有效ROI百分比算术均值 (0–100)", "体积加权比 (0–100)", "Engulfed体积合计 (µm³)", "Total体积合计 (µm³)", "CD68/IBA1比值均值", "CD68/IBA1体积加权比值", "CD68体积合计 (µm³)", "IBA1体积合计 (µm³)"]
    if file_mode:
        summary["A2"] = "按源文件汇总有效 ROI。小鼠编号缺失的文件标为未指定。"
        sum_headers = FILE_SUMMARY_HEADERS
    summary.append([])  # row 3
    summary.append(sum_headers)  # row 4
    _style_header(summary, 4, len(sum_headers), 10, 32)
    for m in mouse_summary:
        summary.append([m["group"], m["mouse"], m["n"], m["validN"], m["meanPercent"], m["weightedPercent"], m["sumEngulfed"], m["sumTotal"], m["meanCd68Iba1"], m["weightedCd68Iba1"], m["sumCd68"], m["sumIba1"]])
    for entry in files_summary:
        summary.append([entry["image"], entry["source"], entry["mouse"] or ANIMAL_UNSPECIFIED,
                        *(entry[key] for key in FILE_SUMMARY_KEYS[3:])])
    shift = int(file_mode)
    for row_idx in range(5, 5 + len(mouse_summary) + len(files_summary)):
        for col in range(1, len(sum_headers) + 1):
            c = summary.cell(row=row_idx, column=col)
            c.font = base_font
            c.alignment = Alignment(vertical="center")
            if col - shift in (5, 6, 9, 10):
                c.number_format = "0.0000"
            elif col - shift in (7, 8, 11, 12):
                c.number_format = "#,##0.000"
    for col_letter, width in [("A", 12), ("B", 16), ("C", 14), ("D", 14), ("E", 28), ("F", 28), ("G", 24), ("H", 24), ("I", 22), ("J", 22), ("K", 22), ("L", 22)]:
        summary.column_dimensions[col_letter].width = width
    if mouse_summary:
        _add_table(summary, f"A4:L{4 + len(mouse_summary)}", "MouseSummary")
    if files_summary:
        _add_table(summary, f"A4:M{4 + len(files_summary)}", "FileSummary")
        for column, width in [("A", 28), ("B", 62), ("C", 16), ("D", 14), ("E", 14), ("M", 22)]:
            summary.column_dimensions[column].width = width
    summary.sheet_properties.tabColor = navy

    # 2. Per-mouse sheets with 3-level outline plan
    headers = ["记录类型", "组别", "小鼠", "脑片", "视野", "ROI", "图像", "X起始(voxel)", "X结束(voxel)", "Y起始(voxel)", "Y结束(voxel)", "Z起始(voxel)", "Z结束(voxel)", "Engulfed (µm³)", "Total (µm³)", "百分比(0–100)", "有效", "已核验", "flags", "CD68 (µm³)", "IBA1 (µm³)", "CD68/IBA1比值", "Imaris原生Z起始(voxel)", "Imaris原生Z结束(voxel)", "Z映射状态"]
    mouse_outline_plan = {}
    for m_idx, item in enumerate(mouse_groups):
        key, group, mouse = item["key"], item["group"], item["mouse"]
        sh = mouse_sheets[key]
        sh["A1"] = f"{group} / {mouse}：按脑片、视野和 ROI 分层"
        sh["A1"].font = title_font
        sh["A2"] = "仅列此鼠的已核验 ROI；脑片和视野行用于层级导航。"
        sh["A2"].font = sub_font
        sh.append([])
        sh.append(headers)
        _style_header(sh, 4, len(headers), 9, 36)

        records = []
        levels = {}
        mouse_recs = [r for r in roi_records if mouse_id_key(r) == key]
        sections = sorted({r["section"] for r in mouse_recs}, key=_nat_key)
        for sec in sections:
            sec_rows = [r for r in mouse_recs if r["section"] == sec]
            srow = 5 + len(records)
            records.append(["脑片", sec_rows[0]["group"], mouse, sec, "", "", "", None, None, None, None, None, None, None, None, None, None, None, "", None, None, None, None, None, ""])
            levels[str(srow)] = 1
            fields = sorted({r["field"] for r in sec_rows}, key=_nat_key)
            for fld in fields:
                rows = [r for r in sec_rows if r["field"] == fld]
                frow = 5 + len(records)
                records.append(["视野", rows[0]["group"], mouse, sec, fld, "", "", None, None, None, None, None, None, None, None, None, None, None, "", None, None, None, None, None, ""])
                levels[str(frow)] = 2
                for r in sorted(rows, key=lambda x: _nat_key(x["roi"])):
                    rrow = 5 + len(records)
                    levels[str(rrow)] = 3
                    records.append(["ROI", r["group"], r["mouse"], r["section"], r["field"], r["roi"], r["image"], r["x0"], r["x1"], r["y0"], r["y1"], r["z0"], r["z1"], r["engulfed"], r["total"], r["percent"], r["valid"], r["verified"], r["flags"], r["cd68"], r["iba1"], r["cd68Iba1"], r["nativeZ0"], r["nativeZ1"], r["zMappingStatus"]])
        for rec in records:
            sh.append(rec)
        last = max(4 + len(records), 5)
        for row_idx in range(5, last + 1):
            sh.row_dimensions[row_idx].height = 19
            for col in range(1, 26):
                c = sh.cell(row=row_idx, column=col)
                c.font = Font(name="Arial", size=10, bold=(col == 1), color=navy if col == 1 else text_color)
                c.alignment = Alignment(vertical="center", wrap_text=False)
                if 8 <= col <= 13 or col in (23, 24):
                    c.number_format = "0"
                elif col in (14, 15, 20, 21):
                    c.number_format = "#,##0.000"
                elif col in (16, 22):
                    c.number_format = "0.0000"
        widths = {"A": 10, "B": 10, "C": 14, "D": 12, "E": 12, "F": 12, "G": 23, "H": 15, "I": 15, "J": 15, "K": 15, "L": 15, "M": 15, "N": 17, "O": 17, "P": 17, "Q": 10, "R": 10, "S": 52, "T": 16, "U": 16, "V": 16, "W": 18, "X": 18, "Y": 20}
        for col_letter, w in widths.items():
            sh.column_dimensions[col_letter].width = w
        sh.freeze_panes = "A5"
        _add_table(sh, f"A4:Y{last}", f"Mouse_{m_idx + 1}")
        sh.sheet_properties.tabColor = "5B9BD5"
        mouse_outline_plan[sh.title] = levels

    # 3. 全部ROI明细
    all_roi["A1"] = "全部已核验 ROI 明细"
    all_roi["A1"].font = title_font
    roi_headers = ["组别", "小鼠", "脑片", "视野", "ROI", "图像", "X起始(voxel)", "X结束(voxel)", "Y起始(voxel)", "Y结束(voxel)", "Z起始(voxel)", "Z结束(voxel)", "Engulfed (µm³)", "Total (µm³)", "百分比(0–100)", "有效", "已核验", "flags", "CD68 (µm³)", "IBA1 (µm³)", "CD68/IBA1比值", "Imaris原生Z起始(voxel)", "Imaris原生Z结束(voxel)", "Z映射状态"]
    if file_mode:
        roi_headers.append("源文件")
    all_roi.append([])
    all_roi.append(roi_headers)
    _style_header(all_roi, 3, len(roi_headers), 9, 34)
    for r in roi_records:
        mouse = r["mouse"] or (ANIMAL_UNSPECIFIED if file_mode else "")
        detail = [r["group"], mouse, r["section"], r["field"], r["roi"], r["image"], r["x0"], r["x1"], r["y0"], r["y1"], r["z0"], r["z1"], r["engulfed"], r["total"], r["percent"], r["valid"], r["verified"], r["flags"], r["cd68"], r["iba1"], r["cd68Iba1"], r["nativeZ0"], r["nativeZ1"], r["zMappingStatus"]]
        if file_mode:
            detail.append(r["source"])
        all_roi.append(detail)
    roi_end = max(3 + len(roi_records), 4)
    for row_idx in range(4, roi_end + 1):
        for col in range(1, len(roi_headers) + 1):
            c = all_roi.cell(row=row_idx, column=col)
            c.font = base_font
            if 7 <= col <= 12 or col in (22, 23):
                c.number_format = "0"
            elif col in (13, 14, 19, 20):
                c.number_format = "#,##0.000"
            elif col in (15, 21):
                c.number_format = "0.0000"
    for col_letter, w in [("A", 10), ("B", 14), ("C", 12), ("D", 12), ("E", 12), ("F", 23), ("G", 15), ("H", 15), ("I", 15), ("J", 15), ("K", 15), ("L", 15), ("M", 17), ("N", 17), ("O", 17), ("P", 17), ("Q", 17), ("R", 52), ("S", 16), ("T", 16), ("U", 16), ("V", 18), ("W", 18), ("X", 20)]:
        all_roi.column_dimensions[col_letter].width = w
    all_roi.freeze_panes = "A4"
    if file_mode:
        all_roi.column_dimensions["Y"].width = 62
    _add_table(all_roi, f"A3:{get_column_letter(len(roi_headers))}{roi_end}", "VerifiedRoiDetail")
    all_roi.sheet_properties.tabColor = "70AD47"

    # 4. 参数与质控
    qc["A1"] = "参数与质控"
    qc["A1"].font = title_font
    m = payload.get("method") or exec_manifest.get("method") or manifest.get("method") or {}
    vol_agg, mask_scope, vol_agg_label, mask_scope_label = core.execution_method_labels(m, exec_manifest, verified)
    roles = m.get("roles") or {}
    project_name = str(manifest.get("project_name") or snapshot.get("project_name") or "").strip()
    target_role = roles.get("target") or {}
    cell_role = roles.get("cell") or {}
    comp_role = roles.get("compartment") or {}
    target_label = f"{target_role.get('protein') or 'MOAB2'}通道/阈值"
    cell_label = f"{cell_role.get('protein') or 'IBA1'}通道/阈值"
    comp_label = f"{comp_role.get('protein') or 'CD68'}通道/阈值"
    method_rows = [
        ["项目", project_name or "MOAB2 ROI 吞噬相关体积分数"],
        ["统计单位", statistical_unit],
        ["方法说明", m.get("interpretation") or final_verified.get("interpretation") or ""],
        [target_label, f"{target_role.get('channel', '')} / {target_role.get('threshold', '')}"],
        [cell_label, f"{cell_role.get('channel', '')} / {cell_role.get('threshold', '')}"],
        [comp_label, f"{comp_role.get('channel', '')} / {comp_role.get('threshold', '')}"],
        ["平滑 (µm)", _finite(m.get("smooth_um"))],
        ["自动阈值", "是" if m.get("automatic_threshold") else "否"],
        ["背景扣除", "是" if m.get("background_subtraction") else "否"],
        ["拆分接触对象", "是" if m.get("split_touching_objects") else "否"],
        ["ROI坐标系", snapshot.get("coordinate_system") or ""],
        ["Z策略", f"{(snapshot.get('z_policy') or {}).get('mode', '')} {'–'.join(str(v) for v in ((snapshot.get('z_policy') or {}).get('range') or []))}"],
        ["run_dir", str(source_run_dir)],
        ["results.json", str(source_run_dir / "results.json")],
        ["project_snapshot.json", str(source_run_dir / "project_snapshot.json")],
        ["manifest.json", str(source_run_dir / "manifest.json")],
        ["final_verified.json", str(source_run_dir / "final_verified.json")],
        ["比例计算", "百分比(0–100) = engulfed_um3 ÷ total_um3 × 100；total 为 0 时留空且无效"],
        ["CD68/IBA1比值", "cd68_um3 ÷ iba1_um3（胞内 CD68 区室体积 ÷ IBA1 细胞体积）；IBA1 为 0 时留空"],
        ["文件主指标" if file_mode else "小鼠主指标", "有效 ROI 百分比的算术均值；每个有效 ROI 等权，不先按脑片平均"],
        ["体积加权比", "有效 ROI 的 engulfed_um3 合计 ÷ total_um3 合计 × 100"],
        ["数据边界", "仅使用 results.json 中 verified=true 的已核验原生 ROI 体积；本模块不读取图像、不运行分割"],
        ["原生坐标映射", "X/Y/Z 主坐标列为源图 1-based 闭区间（与 ROI_results.csv 一致）；Imaris原生Z起始/结束列与 Z映射状态 记录 Imaris 实际建面层号，可双向找回同一 ROI"],
        ["体积聚合方式", vol_agg_label],
        ["掩膜范围", mask_scope_label],
    ]
    qc.append([])
    for r_i, pair in enumerate(method_rows, start=3):
        qc.cell(row=r_i, column=1, value=pair[0])
        qc.cell(row=r_i, column=2, value=pair[1])
        c1 = qc.cell(row=r_i, column=1)
        c2 = qc.cell(row=r_i, column=2)
        c1.fill = PatternFill("solid", fgColor=blue)
        c1.font = Font(name="Arial", size=10, bold=True, color=navy)
        c2.font = base_font
        c2.alignment = Alignment(wrap_text=True, vertical="center")
        qc.row_dimensions[r_i].height = 34 if r_i == 5 else 48 if 15 <= r_i <= 19 else 38 if 20 <= r_i <= 25 else 26
    qc_title_row = 3 + len(method_rows) + 1
    qc_hdr_row = qc_title_row + 1
    qc[f"A{qc_title_row}"] = "质控状态"
    qc[f"A{qc_title_row}"].fill = PatternFill("solid", fgColor=navy)
    qc[f"A{qc_title_row}"].font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
    for col_i, txt in enumerate(["记录类型", "组别/小鼠", "脑片 / 视野 / ROI", "状态或说明"], start=1):
        c = qc.cell(row=qc_hdr_row, column=col_i, value=txt)
        c.fill = PatternFill("solid", fgColor=light)
        c.font = Font(name="Arial", size=9, bold=True, color=navy)
        c.alignment = Alignment(horizontal="center", wrap_text=True)

    snapshot_fields = snapshot.get("fields") or []
    qc_rows = []
    for field in snapshot_fields:
        s = field.get("sample") or {}
        if field.get("status") in ("empty", "excluded", "unreviewed", "pending"):
            qc_rows.append([
                "视野", f"{s.get('group', '')} / {s.get('mouse_id', '')}",
                f"{s.get('section_id', '')} / {s.get('field_id', '')}",
                "unreviewed：不作为已统计视野" if field.get("status") == "unreviewed" else field.get("status"),
            ])
        for draft in field.get("rois") or []:
            if str(draft.get("decision") or "").lower() == "pending":
                qc_rows.append([
                    "ROI草稿", f"{s.get('group', '')} / {s.get('mouse_id', '')}",
                    f"{s.get('section_id', '')} / {s.get('field_id', '')} / {draft.get('id', '')}",
                    "pending：未提交统计，不纳入工作簿指标",
                ])
    qc_rows.append(["汇总", f"{final_verified.get('roi_count', len(verified))} ROI", f"{final_verified.get('field_count', '')} 视野", "final_verified.json 标记 complete；仅核验 ROI 纳入指标"])
    for idx, qrow in enumerate(qc_rows, start=qc_hdr_row + 1):
        for col_i, val in enumerate(qrow, start=1):
            c = qc.cell(row=idx, column=col_i, value=val)
            c.font = base_font
            c.alignment = Alignment(wrap_text=True, vertical="center")
    qc.column_dimensions["A"].width = 28
    qc.column_dimensions["B"].width = 100
    qc.column_dimensions["C"].width = 34
    qc.column_dimensions["D"].width = 58
    qc.sheet_properties.tabColor = "A5A5A5"

    output.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output)
    return {
        "runDir": str(run_dir),
        "sourceRunDir": str(source_run_dir),
        "outputPath": str(output),
        "verifiedRoiCount": len(roi_records),
        "statisticalUnit": statistical_unit,
        "volumeAggregation": vol_agg,
        "maskScope": mask_scope,
        **({"fileSummary": files_summary} if file_mode else {"mouseCount": len(mouse_groups)}),
        "fieldCount": verified_field_count,
        "pendingDraftCount": sum(1 for f in snapshot_fields for x in (f.get("rois") or []) if str(x.get("decision") or "").lower() == "pending"),
        "unreviewedFieldCount": sum(1 for f in snapshot_fields if f.get("status") == "unreviewed"),
        "percentCrossCheck": "passed",
        "sourcePercentMismatch": source_percent_mismatch,
        "mouseSummary": mouse_summary,
        "mouseGroups": mouse_groups,
        "sheetNames": [sh.title for sh in wb.worksheets],
        "outlinePlan": mouse_outline_plan,
        "qualityControlRows": qc_rows,
        "exporter": "python-openpyxl",
    }


def _project_slug(run_dir: Path) -> str:
    for fname in ("manifest.json", "project_snapshot.json"):
        p = path_for_io(run_dir / fname)
        if p.is_file():
            try:
                raw = str(json.loads(p.read_text(encoding="utf-8")).get("project_name") or "").strip()
                if raw:
                    slug = re.sub(r'[\\/:*?"<>|]+', "_", raw).strip(" ._")[:40]
                    if slug:
                        return slug
            except (OSError, ValueError):
                pass
    return ""


def output_dir_for_run(run_dir: str | os.PathLike, output_dir: str | os.PathLike | None = None) -> Path:
    run_dir = Path(run_dir).resolve()
    artifacts_dir = TOOL_ROOT / "tests" / "artifacts"
    if output_dir is not None:
        return Path(output_dir).resolve()
    manifest_path = path_for_io(run_dir / 'manifest.json')
    if manifest_path.exists():
        routed = json.loads(manifest_path.read_text(encoding='utf-8')).get('output_batch')
        if routed:
            from engine.output_route import checked
            if checked(routed) != run_dir:
                raise ValueError('输出批次路径不匹配')
            return checked(run_dir / 'delivery')
    if run_dir.is_relative_to(artifacts_dir.resolve()):
        return run_dir / "excel_output"
    slug = _project_slug(run_dir)
    folder_name = f"{slug}_{run_dir.name}" if slug else f"{run_dir.name}_mouse_roi_summary"
    return TOOL_ROOT / "outputs" / folder_name


def _backup_existing_file(src: Path, backup_dir: Path, prefix: str) -> Path | None:
    src = path_for_io(src)
    if not src.is_file():
        return None
    with tempfile.NamedTemporaryFile(dir=core._win_long_path(backup_dir), prefix=prefix, suffix=".bak", delete=False) as tmp:
        bak = Path(tmp.name)
    shutil.copy2(src, bak)
    return bak


def _rollback_replaced_files(committed: list[tuple[Path, Path | None]]) -> list[str]:
    unrolled: list[str] = []
    for dst, bak in reversed(committed):
        dst_io = path_for_io(dst)
        try:
            if bak is not None and bak.is_file():
                try:
                    os.replace(bak, dst_io)
                except OSError:
                    shutil.copy2(bak, dst_io)
                    bak.unlink(missing_ok=True)
            else:
                dst_io.unlink(missing_ok=True)
        except OSError:
            unrolled.append(str(dst))
    return unrolled


def export_workbook(
    run_dir: str | os.PathLike,
    output_dir: str | os.PathLike | None = None,
    workbook_name: str | None = None,
    *,
    record_in_run: bool = True,
) -> str:
    run_dir = Path(run_dir).resolve()
    run_io = core._win_long_path(run_dir)
    for required in ("results.json", "project_snapshot.json", "manifest.json", "final_verified.json"):
        if not (run_io / required).is_file():
            raise FileNotFoundError(f"[E_EXCEL_MISSING_FILE] 批次目录缺少导出必需文件：{run_dir / required}")
    out_dir = output_dir_for_run(run_dir, output_dir)
    out_io = core._win_long_path(out_dir)
    out_io.mkdir(parents=True, exist_ok=True)
    slug = _project_slug(run_dir)
    output_name = workbook_name or (f"{slug}_统计汇总.xlsx" if slug else "MOAB2_ROI_summary.xlsx")
    if Path(output_name).name != output_name or not output_name.lower().endswith(".xlsx"):
        raise ValueError("[E_EXCEL_FILENAME] 导出工作簿名称必须为合法的 .xlsx 文件名")
    output = out_dir / output_name
    report_path = out_dir / "verification_report.json"

    # Use the extended parent so tempfile can also remove long descendants.
    with tempfile.TemporaryDirectory(prefix=".xstage-", dir=out_io) as stage_dir:
        staged_output = Path(stage_dir) / output_name
        staged_report = Path(stage_dir) / "verification_report.json"
        report = _build_workbook_pure(run_dir, staged_output, staged_report)
        outline_report = _add_outline(staged_output, report.get("outlinePlan", {}))
        expected_outline_level = 0 if report["statisticalUnit"] == "file" else 3
        if outline_report["maxOutlineLevel"] != expected_outline_level or not outline_report["allRowsVisible"]:
            raise RuntimeError(f"[E_EXCEL_OUTLINE] 工作簿大纲层级或行可见性校验未通过：{outline_report}")
        if any(v["outlineRows"] != v["plannedRows"] for v in outline_report["sheets"].values()):
            raise RuntimeError(f"[E_EXCEL_OUTLINE_MISMATCH] 工作簿大纲行数与计划不一致：{outline_report}")
        with zipfile.ZipFile(staged_output) as zf:
            bad_member = zf.testzip()
            if bad_member:
                raise RuntimeError(f"[E_EXCEL_CORRUPT_ZIP] 生成的 XLSX 压缩成员损坏：{bad_member}")
            all_parts = _sheet_parts(zf)
            actual_sheets = list(all_parts)
        report["outlineVerification"] = outline_report
        report["xlsxZipIntegrity"] = "passed"
        report["savedSheetNames"] = actual_sheets
        report["outputPath"] = str(output)
        report["savedWorkbookPath"] = str(output)
        core.atomic_json(staged_report, report)

        from completion_recovery import _valid_excel_delivery
        payload_data = json.loads((run_io / "results.json").read_text(encoding="utf-8"))
        manifest_data = json.loads((run_io / "manifest.json").read_text(encoding="utf-8"))
        source_run_dir = Path(manifest_data.get("source_run_dir") or run_dir).resolve()
        expected_results_map = {
            r["row"]["key"]: r
            for r in (payload_data.get("results") or [])
            if isinstance(r, dict) and r.get("verified") is True and isinstance(r.get("row"), dict) and "key" in r["row"]
        }
        if not _valid_excel_delivery(
            source_run_dir,
            staged_output,
            staged_report,
            results=expected_results_map,
            check_run_copy=False,
        ):
            raise ValueError("[E_EXCEL_VERIFY_FAILED] 新生成的 Excel 工作簿未通过独立内容、层级与格式核验，已拒绝发布并保留原交付文件")

        if record_in_run:
            run_copy = run_dir / output_name
            needs_run_copy = path_for_io(run_copy).resolve() != path_for_io(output).resolve()
            with tempfile.NamedTemporaryFile(dir=run_io, prefix=".xrc-", suffix=".tmp", delete=False) as tmp_rc:
                staged_copy = Path(tmp_rc.name)
            journal = run_io / "excel_publish_pending.json"
            bak_output = _backup_existing_file(output, out_dir, ".xbak_out-")
            bak_report = _backup_existing_file(report_path, out_dir, ".xbak_rep-")
            bak_runcopy = _backup_existing_file(run_copy, run_dir, ".xbak_rc-") if needs_run_copy else None
            committed: list[tuple[Path, Path | None]] = []
            try:
                shutil.copy2(staged_output, staged_copy)
                core.atomic_json(journal, {
                    "workbook": str(output),
                    "report": str(report_path),
                    "run_copy": str(run_copy),
                })
                os.replace(staged_output, path_for_io(output))
                committed.append((output, bak_output))
                os.replace(staged_report, path_for_io(report_path))
                committed.append((report_path, bak_report))
                if needs_run_copy:
                    os.replace(staged_copy, path_for_io(run_copy))
                    committed.append((run_copy, bak_runcopy))
                core.atomic_json(run_dir / "excel_export_path.json", {
                    "workbook": str(output), "run_copy": str(run_copy), "verification_report": str(report_path),
                })
                journal.unlink(missing_ok=True)
            except Exception as exc:
                unrolled = _rollback_replaced_files(committed)
                if unrolled:
                    core.atomic_json(journal, {
                        "workbook": str(output),
                        "report": str(report_path),
                        "run_copy": str(run_copy),
                        "partial_updated": unrolled,
                        "error": str(exc),
                    })
                else:
                    journal.unlink(missing_ok=True)
                raise
            finally:
                staged_copy.unlink(missing_ok=True)
                for bak in (bak_output, bak_report, bak_runcopy):
                    if bak is not None:
                        bak.unlink(missing_ok=True)
        else:
            os.replace(staged_output, path_for_io(output))
            os.replace(staged_report, path_for_io(report_path))
    return str(output)


def export_by_mouse(run_dir: str | os.PathLike) -> dict:
    run_dir = Path(run_dir).resolve()
    run_io = core._win_long_path(run_dir)
    results_path = run_io / "results.json"
    snapshot_path = run_io / "project_snapshot.json"
    manifest_path = run_io / "manifest.json"
    final_path = run_io / "final_verified.json"
    for p in (results_path, snapshot_path, manifest_path, final_path):
        if not p.is_file():
            raise FileNotFoundError(f"[E_EXCEL_MISSING_FILE] 批次目录缺少按小鼠导出必需文件：{run_dir / p.name}")
    payload = json.loads(results_path.read_text(encoding="utf-8"))
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    parent_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    parent_final = json.loads(final_path.read_text(encoding="utf-8"))
    is_modern_batch = (
        (run_io / "batch_state.json").is_file()
        or (run_io / "field_jobs").is_dir()
        or parent_final.get("batch_format") == "field_queue_v1"
    )
    exec_manifest_path = run_io / "execution_manifest.json"
    if is_modern_batch and not exec_manifest_path.is_file():
        raise ValueError("[E_RECOVERY_BAD_MANIFEST] 该批次缺少执行清单，无法按鼠导出")
    exec_m = parent_manifest
    if exec_manifest_path.is_file():
        exec_m = json.loads(exec_manifest_path.read_text(encoding="utf-8"))
        if isinstance(exec_m.get("approved"), list):
            parent_manifest = {**parent_manifest, "approved": exec_m["approved"]}
    verified = [r for r in payload.get("results", []) if r.get("verified") is True]
    report_rows = reporting_rows([r.get("row") or {} for r in verified], exec_m, snapshot)
    if reporting_unit(report_rows) == "file":
        raise ValueError("[E_MOUSE_ID_UNSPECIFIED] 批次有源文件的小鼠编号未指定，请导出含文件汇总和 ROI 明细的总工作簿")
    key_of = lambda row: (str(row.get("group") or ""), str(row.get("mouse_id") or ""))
    identity_to_results: dict[tuple[str, str], list] = {}
    for result, row in zip(verified, report_rows):
        identity_to_results.setdefault(key_of(row), []).append(result)
    identities = sorted(identity_to_results, key=lambda k: (k[0].casefold(), k[1].casefold()))
    if not identities:
        return {"directory": str(run_dir / "mouse_exports"), "files": [], "exports": []}

    export_root = run_dir / "mouse_exports"
    export_io = core._win_long_path(export_root)
    export_io.mkdir(parents=True, exist_ok=True)
    from completion_recovery import _valid_excel_delivery

    exports = []
    used_dirs = set()
    with tempfile.TemporaryDirectory(prefix=".me-stage-", dir=export_io) as stage_root:
        stage_base = Path(stage_root)
        stage_logical = export_root / stage_base.name
        planned_swaps: list[tuple[Path, Path]] = []
        for group, mouse in identities:
            pair_key = json.dumps([group, mouse], ensure_ascii=False, separators=(",", ":"))
            slug = lambda s: re.sub(r"[^\w.-]+", "_", s, flags=re.UNICODE).strip("._-") or "unknown"
            base = f"{slug(group)}__{slug(mouse)}".rstrip(".")
            folder_name = base
            if folder_name.casefold() in used_dirs:
                folder_name = f"{base[:72]}__{hashlib.sha256(pair_key.encode('utf-8')).hexdigest()[:8]}"
            used_dirs.add(folder_name.casefold())

            final_folder = export_root / folder_name
            staged_folder = stage_base / folder_name
            input_dir = staged_folder / "run_input"
            input_dir.mkdir(parents=True, exist_ok=True)

            subset_results = identity_to_results[(group, mouse)]
            subset_fields = [field for field in snapshot.get("fields", []) if key_of(field.get("sample") or {}) == (group, mouse)]
            subset_snapshot = {**snapshot, "fields": subset_fields}
            core.atomic_json(input_dir / "results.json", {**payload, "results": subset_results})
            core.atomic_json(input_dir / "project_snapshot.json", subset_snapshot)
            snapshot_bytes = (input_dir / "project_snapshot.json").read_bytes()

            subset_manifest = dict(parent_manifest)
            subset_manifest["source_run_dir"] = str(run_dir)
            subset_manifest["mouse_export_identity"] = {"group": group, "mouse_id": mouse}
            subset_manifest["snapshot_sha256"] = hashlib.sha256(snapshot_bytes).hexdigest()
            subset_manifest["summary"] = {
                **(parent_manifest.get("summary") or {}),
                "roi_count": len(subset_results),
                "field_count": len({
                    (str((r.get("row") or {}).get("section_id") or ""), str((r.get("row") or {}).get("field_id") or ""))
                    for r in subset_results
                }),
            }
            core.atomic_json(input_dir / "manifest.json", subset_manifest)

            verified_fields = {
                (str((r.get("row") or {}).get("section_id") or ""), str((r.get("row") or {}).get("field_id") or ""))
                for r in subset_results
            }
            pending_count = sum(
                1 for field in subset_fields for roi in (field.get("rois") or [])
                if str(roi.get("decision") or "").lower() == "pending"
            )
            subset_final = {
                "complete": bool(parent_final.get("complete")),
                "roi_count": len(subset_results),
                "field_count": len(verified_fields),
                "pending_rois_not_submitted": pending_count,
                "global_z": parent_final.get("global_z", snapshot.get("z_policy", {})),
                "original_channels_unchanged": parent_final.get("original_channels_unchanged"),
                "saved_roi_channels_threshold_smoothing_verified": parent_final.get("saved_roi_channels_threshold_smoothing_verified"),
                "native_volume_units_and_counts_verified": parent_final.get("native_volume_units_and_counts_verified"),
                "statistical_unit": parent_final.get("statistical_unit", "mouse"),
                "interpretation": parent_final.get("interpretation", (payload.get("method") or {}).get("interpretation", "")),
            }
            core.atomic_json(input_dir / "final_verified.json", subset_final)
            workbook_name = f"{folder_name}_统计.xlsx"
            workbook_folder = stage_logical / folder_name
            staged_wb = Path(export_workbook(
                workbook_folder / "run_input", output_dir=workbook_folder,
                workbook_name=workbook_name, record_in_run=False,
            ))
            staged_rep = staged_folder / "verification_report.json"
            final_wb = final_folder / workbook_name
            final_rep = final_folder / "verification_report.json"
            rep_data = json.loads(staged_rep.read_text(encoding="utf-8"))
            rep_data["outputPath"] = str(final_wb)
            rep_data["savedWorkbookPath"] = str(final_wb)
            core.atomic_json(staged_rep, rep_data)
            subset_expected_map = {
                r["row"]["key"]: r
                for r in subset_results
                if isinstance(r, dict) and isinstance(r.get("row"), dict) and "key" in r["row"]
            }
            if not _valid_excel_delivery(
                run_dir, staged_wb, staged_rep, results=subset_expected_map, check_run_copy=False,
            ):
                raise ValueError(f"[E_EXCEL_VERIFY_FAILED] 小鼠 {group}/{mouse} 工作簿未通过独立内容与质控核验")
            planned_swaps.append((staged_folder, final_folder))
            exports.append({
                "group": group, "mouse_id": mouse, "roi_count": len(subset_results),
                "directory": str(final_folder), "workbook": str(final_wb), "verification_report": str(final_rep),
            })

        journal = run_io / "mouse_export_pending.json"
        core.atomic_json(journal, {
            "directory": str(export_root),
            "targets": [str(dst) for _, dst in planned_swaps],
        })
        swapped: list[tuple[Path, Path | None, bool]] = []
        bak_dir = stage_base / ".bak_mice"
        bak_dir.mkdir(parents=True, exist_ok=True)
        try:
            for staged_folder, final_folder in planned_swaps:
                final_io = path_for_io(final_folder)
                bak_path: Path | None = None
                if final_io.exists():
                    bak_path = bak_dir / final_folder.name
                    os.replace(final_io, bak_path)
                swapped.append((final_folder, bak_path, False))
                os.replace(staged_folder, final_io)
                swapped[-1] = (final_folder, bak_path, True)
            journal.unlink(missing_ok=True)
        except Exception as exc:
            unrolled: list[str] = []
            for final_folder, bak_path, placed_new in reversed(swapped):
                final_io = path_for_io(final_folder)
                try:
                    if placed_new and final_io.exists():
                        discard = bak_dir / (final_folder.name + ".discard_" + uuid.uuid4().hex[:6])
                        os.replace(final_io, discard)
                    if bak_path is not None and bak_path.exists() and not final_io.exists():
                        os.replace(bak_path, final_io)
                except OSError:
                    unrolled.append(str(final_folder))
            if unrolled:
                core.atomic_json(journal, {
                    "directory": str(export_root),
                    "partial_updated": unrolled,
                    "error": str(exc),
                })
            else:
                journal.unlink(missing_ok=True)
            raise
    return {
        "directory": str(export_root),
        "files": [item["workbook"] for item in exports],
        "exports": exports,
    }
