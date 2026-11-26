"""Synthetic hierarchy, invalid-ratio and cross-group identity coverage."""
import json
import hashlib
import math
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "tests" / "artifacts"
RUN = ARTIFACTS / "hierarchy_scaling_run"
BY_MOUSE_RUN = ARTIFACTS / "four_roi_parent_run"
sys.path.insert(0, str(ROOT))
import core  # noqa: E402
from excel_delivery import export_by_mouse, export_workbook  # noqa: E402

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"


def make_roi(group, mouse, section, field, roi, engulfed, total, valid=True):
    key = f"{group}-{mouse}-S{section}-F{field}/{roi}"
    percent = engulfed / total * 100 if total else None
    return {
        "row": {
            "key": key,
            "image": f"{group}-{mouse}-{section}-{field}.oib",
            "group": group,
            "mouse_id": mouse,
            "section_id": str(section),
            "field_id": str(field),
            "candidate_id": roi,
            "roi": [1, 10, 11, 20, 1, 4],
            "native_roi": [1, 10, 11, 20, 1, 4],
            "flags": [],
        },
        "engulfed_um3": engulfed,
        "total_um3": total,
        "percent": percent,
        "valid": bool(valid and total > 0),
        "verified": True,
        "native_roi": [1, 10, 11, 20, 1, 4],
        "flags": [],
    }


def write_fixture():
    RUN.mkdir(parents=True, exist_ok=True)
    rows = [
        make_roi("G1", "M01", 1, 1, "ROI001", 10, 100),
        make_roi("G1", "M01", 1, 1, "ROI002", 5, 100),
        make_roi("G1", "M01", 1, 2, "ROI001", 0, 100),
        make_roi("G1", "M01", 1, 2, "ROI002", 0.5, 0, valid=False),
        make_roi("G1", "M01", 2, 1, "ROI001", 40, 40),
        make_roi("G1", "M01", 2, 2, "ROI001", 60, 300),
        make_roi("G1", "M01", 2, 2, "ROI002", 10, 200),
        make_roi("G2", "M01", 1, 1, "ROI001", 20, 100),
    ]
    fields = []
    for group, mouse, section, field in [
        ("G1", "M01", 1, 1), ("G1", "M01", 1, 2),
        ("G1", "M01", 2, 1), ("G1", "M01", 2, 2),
        ("G2", "M01", 1, 1),
    ]:
        field_rois = [x for x in rows if x["row"]["group"] == group and x["row"]["mouse_id"] == mouse
                      and x["row"]["section_id"] == str(section) and x["row"]["field_id"] == str(field)]
        fields.append({
            "sample": {"group": group, "mouse_id": mouse, "section_id": str(section), "field_id": str(field)},
            "status": "selected",
            "rois": [{"id": x["row"]["candidate_id"], "decision": "keep"} for x in field_rois],
        })
    fields.extend([
        {"sample": {"group": "G1", "mouse_id": "M01", "section_id": "3", "field_id": "1"}, "status": "empty", "rois": []},
        {"sample": {"group": "G2", "mouse_id": "M01", "section_id": "2", "field_id": "1"}, "status": "excluded", "rois": []},
    ])
    (RUN / "results.json").write_text(json.dumps({"method": {}, "results": rows}, indent=2), encoding="utf-8")
    (RUN / "project_snapshot.json").write_text(json.dumps({
        "coordinate_system": "source_voxels_1based_inclusive_xyz",
        "z_policy": {"mode": "global", "range": [1, 4]}, "fields": fields,
    }, indent=2), encoding="utf-8")
    (RUN / "manifest.json").write_text(json.dumps({"method": {}, "summary": {"roi_count": len(rows)}}, indent=2), encoding="utf-8")
    (RUN / "final_verified.json").write_text(json.dumps({
        "complete": True, "roi_count": len(rows), "field_count": 5, "statistical_unit": "mouse",
    }, indent=2), encoding="utf-8")


def write_by_mouse_fixture(run_dir=BY_MOUSE_RUN):
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = [
        make_roi("G1", "M01", 1, 1, "ROI001", 10, 100),
        make_roi("G1", "M01", 1, 2, "ROI002", 20, 100),
        make_roi("G2", "M01", 1, 1, "ROI001", 30, 100),
        make_roi("G2", "M01", 1, 2, "ROI002", 40, 100),
    ]
    fields = [
        {"sample": {"group": "G1", "mouse_id": "M01", "section_id": "1", "field_id": "1"},
         "status": "selected", "rois": [{"id": "ROI001", "decision": "keep"}, {"id": "ROI099", "decision": "pending"}]},
        {"sample": {"group": "G1", "mouse_id": "M01", "section_id": "1", "field_id": "2"}, "status": "selected", "rois": []},
        {"sample": {"group": "G1", "mouse_id": "M01", "section_id": "2", "field_id": "1"}, "status": "empty", "rois": []},
        {"sample": {"group": "G2", "mouse_id": "M01", "section_id": "1", "field_id": "1"}, "status": "selected", "rois": []},
        {"sample": {"group": "G2", "mouse_id": "M01", "section_id": "1", "field_id": "2"}, "status": "selected", "rois": []},
        {"sample": {"group": "G2", "mouse_id": "M01", "section_id": "2", "field_id": "1"}, "status": "excluded", "rois": []},
    ]
    (run_dir / "results.json").write_text(json.dumps({"method": {}, "results": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "project_snapshot.json").write_text(json.dumps({
        "coordinate_system": "source_voxels_1based_inclusive_xyz",
        "z_policy": {"mode": "global", "range": [1, 4]}, "fields": fields,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "manifest.json").write_text(json.dumps({"method": {}, "summary": {"roi_count": 4}}, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "final_verified.json").write_text(json.dumps({
        "complete": True, "roi_count": 4, "field_count": 4, "statistical_unit": "mouse",
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def cell_text(cell, shared_strings):
    if cell.attrib.get("t") == "inlineStr":
        is_node = cell.find(f"{{{NS}}}is")
        if is_node is None:
            return None
        return "".join(t.text or "" for t in is_node.findall(f".//{{{NS}}}t"))
    value = cell.find(f"{{{NS}}}v")
    if value is None:
        return None
    if cell.attrib.get("t") == "s":
        return shared_strings[int(value.text)]
    return value.text


class ExcelScalabilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        write_fixture()
        cls.book_path = Path(export_workbook(RUN))
        cls.report = json.loads((cls.book_path.parent / "verification_report.json").read_text(encoding="utf-8"))

    def test_group_and_mouse_pair_is_the_unit_of_identity(self):
        self.assertEqual(self.report["mouseCount"], 2)
        summaries = {(x["group"], x["mouse"]): x for x in self.report["mouseSummary"]}
        self.assertEqual(set(summaries), {("G1", "M01"), ("G2", "M01")})
        self.assertEqual(summaries[("G1", "M01")]["n"], 7)
        self.assertEqual(summaries[("G1", "M01")]["validN"], 6)
        self.assertEqual(summaries[("G2", "M01")]["n"], 1)
        self.assertEqual(summaries[("G2", "M01")]["validN"], 1)
        self.assertIn("G1-M01", self.report["sheetNames"])
        self.assertIn("G2-M01", self.report["sheetNames"])

    def test_nested_outline_counts_and_rows_stay_visible(self):
        self.assertEqual(self.report["outlineVerification"]["maxOutlineLevel"], 3)
        self.assertTrue(self.report["outlineVerification"]["allRowsVisible"])
        for sheet, expected in {"G1-M01": {1: 2, 2: 4, 3: 7}, "G2-M01": {1: 1, 2: 1, 3: 1}}.items():
            plan = self.report["outlinePlan"][sheet]
            counts = {level: sum(value == level for value in plan.values()) for level in (1, 2, 3)}
            self.assertEqual(counts, expected)
            applied = self.report["outlineVerification"]["sheets"][sheet]
            self.assertEqual(applied["outlineRows"], sum(expected.values()))
            self.assertEqual(applied["outlineRows"], applied["plannedRows"])
            self.assertEqual(applied["levelCounts"], {str(k): v for k, v in expected.items()})
            self.assertTrue(applied["visible"])

    def test_invalid_zero_denominator_is_blank_and_excluded_from_mouse_metrics(self):
        summary = next(x for x in self.report["mouseSummary"] if x["group"] == "G1")
        self.assertAlmostEqual(summary["meanPercent"], 140 / 6, places=10)
        self.assertAlmostEqual(summary["weightedPercent"], 125 / 840 * 100, places=10)
        self.assertGreater(abs(summary["meanPercent"] - summary["weightedPercent"]), 1)
        self.assertIsNone(summary["invalidPercent"] if "invalidPercent" in summary else None)
        detail = self._roi_detail_by_key()
        zero_total = detail["G1-M01-S1-F2/ROI002"]
        self.assertEqual(float(zero_total["N"]), 0)
        self.assertIsNone(zero_total.get("O"))
        self.assertEqual(zero_total.get("P"), "0")

    def test_empty_and_excluded_fields_are_quality_statuses_not_zero_results(self):
        rows = self.report["qualityControlRows"]
        statuses = {(r[2], r[3]) for r in rows}
        self.assertIn(("3 / 1", "empty"), statuses)
        self.assertIn(("2 / 1", "excluded"), statuses)
        self.assertEqual(self.report["fieldCount"], 5)
        detail = self._roi_detail_by_key()
        self.assertTrue(all(r.get("D") != "1" or r.get("C") != "3" for r in detail.values()))
        self.assertTrue(all(r.get("D") != "1" or r.get("C") != "2" or r.get("A") != "G2" for r in detail.values()))

    def test_optional_per_mouse_export_keeps_subset_status_and_outline(self):
        write_by_mouse_fixture()
        source_paths = [BY_MOUSE_RUN / name for name in ("results.json", "project_snapshot.json", "manifest.json", "final_verified.json")]
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in source_paths}
        result = export_by_mouse(BY_MOUSE_RUN)
        self.assertTrue((ROOT / "runtime" / "temp").is_dir())
        after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in source_paths}
        self.assertEqual(before, after)
        self.assertEqual(Path(result["directory"]), BY_MOUSE_RUN / "mouse_exports")
        self.assertEqual(len(result["files"]), 2)
        self.assertEqual(sum(x["roi_count"] for x in result["exports"]), 4)
        self.assertEqual(result["files"], [x["workbook"] for x in result["exports"]])
        self.assertEqual({(x["group"], x["mouse_id"]) for x in result["exports"]}, {("G1", "M01"), ("G2", "M01")})
        for item in result["exports"]:
            report = json.loads(Path(item["verification_report"]).read_text(encoding="utf-8"))
            self.assertEqual(report["verifiedRoiCount"], 2)
            self.assertEqual(report["mouseCount"], 1)
            self.assertEqual(report["savedWorkbookPath"], item["workbook"])
            self.assertEqual(report["sourceRunDir"], str(BY_MOUSE_RUN.resolve()))
            self.assertEqual([(x["group"], x["mouse"]) for x in report["mouseSummary"]], [(item["group"], item["mouse_id"])])
            self.assertEqual(report["outlineVerification"]["maxOutlineLevel"], 3)
            self.assertEqual(report["outlineVerification"]["sheets"][f"{item['group']}-M01"]["levelCounts"], {"1": 1, "2": 2, "3": 2})
            self.assertTrue(report["outlineVerification"]["allRowsVisible"])
            self.assertTrue(Path(item["workbook"]).is_file())
            self.assertTrue(Path(item["workbook"]).name.startswith(f"{item['group']}__{item['mouse_id']}_"))
            self.assertTrue(Path(item["directory"]).is_relative_to(BY_MOUSE_RUN / "mouse_exports"))
            details = self._roi_detail_by_key(Path(item["workbook"]))
            self.assertEqual(len(details), 2)
            self.assertEqual({row["A"] for row in details.values()}, {item["group"]})
            self.assertEqual({row["B"] for row in details.values()}, {item["mouse_id"]})
            rows = report["qualityControlRows"]
            identity = (item["group"], item["mouse_id"])
            self.assertTrue(all(f"{identity[0]} / {identity[1]}" in r[1] for r in rows if r[0] in ("视野", "ROI草稿")))
            states = {(r[2], r[3]) for r in rows}
            if item["group"] == "G1":
                self.assertIn(("1 / 1 / ROI099", "pending：未提交统计，不纳入工作簿指标"), states)
                self.assertIn(("2 / 1", "empty"), states)
                self.assertNotIn("G2-M01", report["sheetNames"])
            else:
                self.assertIn(("2 / 1", "excluded"), states)
                self.assertNotIn("G1-M01", report["sheetNames"])

    def test_per_mouse_export_publishes_and_cleans_up_beyond_windows_max_path(self):
        with tempfile.TemporaryDirectory(prefix="深层路径-", dir=core._win_long_path(ARTIFACTS)) as scratch:
            run = ARTIFACTS / Path(scratch).name
            while len(str(run)) <= 260:
                run /= "鼠组实验资料和核验结果" * 3
            write_by_mouse_fixture(core._win_long_path(run))

            first = export_by_mouse(run)
            export_root = run / "mouse_exports"
            self.assertEqual(Path(first["directory"]), export_root)
            self.assertEqual(len(first["exports"]), 2)
            contents = {}
            for item in first["exports"]:
                workbook = Path(item["workbook"])
                report = Path(item["verification_report"])
                self.assertGreater(len(str(report)), 260)
                self.assertEqual(report.parent.parent, export_root)
                with zipfile.ZipFile(core._win_long_path(workbook)) as zf:
                    self.assertIsNone(zf.testzip())
                data = json.loads(core._win_long_path(report).read_text(encoding="utf-8"))
                self.assertEqual(data["savedWorkbookPath"], str(workbook))
                self.assertEqual(data["sourceRunDir"], str(run))
                for path in (workbook, report):
                    contents[path] = core._win_long_path(path).read_bytes()

            replace = os.replace

            def fail_second_mouse(src, dst):
                if Path(dst).name == "G2__M01" and ".me-stage-" in str(src) and ".bak_mice" not in str(src):
                    raise PermissionError("second mouse export interrupted")
                return replace(src, dst)

            with patch("os.replace", side_effect=fail_second_mouse), self.assertRaises(PermissionError):
                export_by_mouse(run)
            for path, expected in contents.items():
                self.assertEqual(core._win_long_path(path).read_bytes(), expected)
            self.assertEqual(export_by_mouse(run), first)
            self.assertFalse(core._win_long_path(run / "mouse_export_pending.json").exists())
            self.assertEqual({p.name for p in core._win_long_path(export_root).iterdir()}, {"G1__M01", "G2__M01"})

    def _roi_detail_by_key(self, book_path=None):
        book_path = book_path or self.book_path
        ns = {"m": NS, "r": REL, "p": PKG}
        with zipfile.ZipFile(book_path) as zf:
            workbook = ET.fromstring(zf.read("xl/workbook.xml"))
            rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            rel_map = {r.attrib["Id"]: r.attrib["Target"] for r in rels.findall("p:Relationship", ns)}
            part = None
            for sheet in workbook.findall(".//m:sheet", ns):
                if sheet.attrib["name"] == "全部ROI明细":
                    target = rel_map[sheet.attrib[f"{{{REL}}}id"]]
                    part = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
                    break
            self.assertIsNotNone(part)
            if "xl/sharedStrings.xml" in zf.namelist():
                ss = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                shared = ["".join(t.text or "" for t in si.findall(".//m:t", ns)) for si in ss.findall("m:si", ns)]
            else:
                shared = []
            root = ET.fromstring(zf.read(part))
            rows = {}
            for row in root.findall(".//m:sheetData/m:row", ns):
                row_num = int(row.attrib["r"])
                if row_num < 4:
                    continue
                cells = {"".join(ch for ch in c.attrib["r"] if ch.isalpha()): cell_text(c, shared)
                         for c in row.findall("m:c", ns)}
                roi = cells.get("E")
                if roi:
                    key = f"{cells.get('A')}-{cells.get('B')}-S{cells.get('C')}-F{cells.get('D')}/{roi}"
                    rows[key] = cells
            return rows


if __name__ == "__main__":
    unittest.main()
