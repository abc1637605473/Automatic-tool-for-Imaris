import json
import unittest
import uuid
import zipfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from excel_delivery import export_workbook  # noqa: E402


class ExcelDeliveryTest(unittest.TestCase):
    def test_verified_run_workbook(self):
        import shutil
        run = ROOT / "tests" / "artifacts" / ("excel_delivery_" + uuid.uuid4().hex[:8])
        run.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, run, True)
        rows = []
        for idx, (mouse, sec, fld, roi, eng, tot) in enumerate([
            ("M01", "1", "1", "ROI001", 10.0, 100.0),
            ("M01", "1", "1", "ROI003", 60.0, 200.0),
            ("M02", "1", "1", "ROI001", 15.0, 100.0),
            ("M02", "1", "1", "ROI002", 40.0, 100.0),
        ]):
            group = "DemoA" if mouse == "M01" else "DemoB"
            rows.append({
                "row": {
                    "key": f"{group}/{mouse}/{roi}", "image": f"{group}-{mouse}-{sec}-{fld}.oib",
                    "group": group, "mouse_id": mouse, "section_id": sec, "field_id": fld,
                    "candidate_id": roi, "roi": [1, 10, 1, 10, 1, 9], "native_roi": [1, 10, 1, 10, 1, 9],
                    "flags": [],
                },
                "engulfed_um3": eng, "total_um3": tot, "percent": eng / tot * 100.0,
                "valid": True, "verified": True, "native_roi": [1, 10, 1, 10, 1, 9], "flags": [],
            })
        fields = [
            {"sample": {"group": "DemoA", "mouse_id": "M01", "section_id": "1", "field_id": "1"},
             "status": "selected", "rois": [{"id": "ROI001", "decision": "keep"}, {"id": "ROI003", "decision": "keep"}, {"id": "ROI002", "decision": "pending"}]},
            {"sample": {"group": "DemoB", "mouse_id": "M02", "section_id": "1", "field_id": "1"},
             "status": "selected", "rois": [{"id": "ROI001", "decision": "keep"}, {"id": "ROI002", "decision": "keep"}]},
            {"sample": {"group": "DemoB", "mouse_id": "M02", "section_id": "1", "field_id": "2"},
             "status": "unreviewed", "rois": []},
        ]
        (run / "results.json").write_text(json.dumps({"method": {}, "results": rows}, indent=2), encoding="utf-8")
        (run / "project_snapshot.json").write_text(json.dumps({"coordinate_system": "source_voxels_1based_inclusive_xyz", "z_policy": {"mode": "global", "range": [1, 9]}, "fields": fields}, indent=2), encoding="utf-8")
        (run / "manifest.json").write_text(json.dumps({"method": {}, "summary": {"roi_count": 4}}, indent=2), encoding="utf-8")
        (run / "final_verified.json").write_text(json.dumps({"complete": True, "roi_count": 4, "field_count": 2, "statistical_unit": "mouse"}, indent=2), encoding="utf-8")

        path = Path(export_workbook(run))
        self.assertTrue(path.is_absolute())
        self.assertTrue(path.is_file())
        with path.open("rb") as f:
            self.assertEqual(f.read(2), b"PK")
        report = json.loads((path.parent / "verification_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["verifiedRoiCount"], 4)
        self.assertEqual(report["mouseCount"], 2)
        by_mouse = {(s["group"], s["mouse"]): s for s in report["mouseSummary"]}
        self.assertAlmostEqual(by_mouse["DemoA", "M01"]["meanPercent"], 20.0)
        self.assertAlmostEqual(by_mouse["DemoA", "M01"]["weightedPercent"], 70 / 300 * 100)
        self.assertAlmostEqual(by_mouse["DemoB", "M02"]["meanPercent"], 27.5)
        self.assertAlmostEqual(by_mouse["DemoB", "M02"]["weightedPercent"], 27.5)
        self.assertEqual(report["pendingDraftCount"], 1)
        self.assertEqual(report["unreviewedFieldCount"], 1)
        self.assertEqual(report["percentCrossCheck"], "passed")
        self.assertEqual(report["outlineVerification"]["maxOutlineLevel"], 3)
        self.assertTrue(report["outlineVerification"]["allRowsVisible"])
        self.assertEqual(report["outlineVerification"]["sheets"]["DemoA-M01"]["outlineRows"], 4)
        self.assertEqual(report["outlineVerification"]["sheets"]["DemoB-M02"]["outlineRows"], 4)
        with zipfile.ZipFile(path) as zf:
            self.assertIsNone(zf.testzip())
        recorded = json.loads((run / "excel_export_path.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(recorded["workbook"]), path)
        self.assertTrue(Path(recorded["run_copy"]).is_file())


    def test_interrupted_publication_recovers_with_real_exporter(self):
        import os
        import tempfile
        from unittest.mock import patch
        from completion_recovery import _publish_excel
        from test_excel_scalability import write_fixture, RUN
        import shutil
        write_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'run'
            folder.mkdir()
            for name in ('results.json', 'project_snapshot.json', 'manifest.json', 'final_verified.json'):
                shutil.copy2(RUN / name, folder / name)
            target = Path(tmp) / 'delivery' / 'audit.xlsx'
            report = target.parent / 'verification_report.json'
            journal = folder / 'excel_publish_pending.json'
            replace = os.replace
            def interrupt(src, dst):
                if Path(dst) == report:
                    raise PermissionError('injected interruption')
                return replace(src, dst)
            with patch('os.replace', side_effect=interrupt), self.assertRaises(PermissionError):
                _publish_excel(folder, target, report, journal)
            self.assertTrue(target.exists() and journal.exists())
            _publish_excel(folder, target, report, journal)
            self.assertFalse(journal.exists())
            data = json.loads(report.read_text(encoding='utf-8'))
            self.assertEqual(data['outputPath'], str(target))
            self.assertEqual(data['savedWorkbookPath'], str(target))
            self.assertEqual(target.read_bytes(), (folder / target.name).read_bytes())


if __name__ == "__main__":
    unittest.main(verbosity=2)
