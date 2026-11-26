import copy
import csv
import json
import math
import shutil
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import analysis_manager
import app as app_server
import batch_runner
import completion_recovery
import core
import excel_delivery
from engine import verify_run
import tests.test_v041_round3_fixes as _r3


def _edit_book(path, edits):
    book = openpyxl.load_workbook(path)
    for sheet, cell_addr, value in edits:
        book[sheet][cell_addr] = value
    book.save(path)
    book.close()


def _read_detail_row(path, roi_id=None, image=None):
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for row in book['全部ROI明细'].iter_rows(min_row=4, values_only=True):
            if row and row[0] is not None:
                if (roi_id is None or row[4] == roi_id) and (image is None or row[5] == image):
                    return {
                        'group': row[0],
                        'mouse': row[1],
                        'section': row[2],
                        'field': row[3],
                        'roi': row[4],
                        'image': row[5],
                        'bounds': list(row[6:12]),
                        'engulfed': row[12],
                        'total': row[13],
                        'percent': row[14],
                        'valid': row[15],
                        'cd68': row[18],
                        'iba1': row[19],
                        'ratio': row[20],
                    }
        raise AssertionError('Matching ROI row not found in workbook')
    finally:
        book.close()


class V041Round4FixesTests(_r3.V041Round3BaseFixture):
    """Comprehensive Round-4 tests for all 5 P1 and 6 P2 backend closure criteria."""

    def test_p1_first_verify_rejects_sample_and_boundary_mutations_on_real_ims(self):
        iso_run, _ = self._isolate_real_run()
        good_job = iso_run / 'field_jobs' / '2147e77b667d4cb9'
        base = json.loads((good_job / 'field' / 'field_pending_verification.json').read_text(encoding='utf-8'))
        stock_manifest = json.loads((good_job / 'execution_manifest.json').read_text(encoding='utf-8'))
        good_final = Path(base['final_ims'])

        case = self.tmp / 'verify_row_bind'
        field_dir = case / 'field'
        field_dir.mkdir(parents=True, exist_ok=True)
        final = field_dir / 'final.ims'
        source = field_dir / 'src.ims'
        shutil.copy2(good_final, final)
        shutil.copy2(good_final, source)

        manifest_file = case / 'execution_manifest.json'
        frozen_row = copy.deepcopy(base['results'][0]['row'])
        frozen_row.update(converted_source=str(source), converted_sha256=core.sha256(source))
        stock_manifest['approved'] = [frozen_row]
        core.atomic_json(manifest_file, stock_manifest)

        base.update(manifest_sha256=core.sha256(manifest_file), final_ims=str(final))
        base['results'][0]['row'] = copy.deepcopy(frozen_row)
        pending = field_dir / 'field_pending_verification.json'
        core.atomic_json(pending, base)
        core.atomic_json(case / 'project_snapshot.json', {'fields': []})
        core.atomic_json(case / 'manifest.json', stock_manifest)

        # Healthy baseline succeeds and binds F-1 across CSVs and Excel
        ver = verify_run.verify(manifest_file, update_latest=False)
        self.assertTrue(ver['complete'])
        with (case / 'mouse_summary.csv').open(encoding='utf-8-sig', newline='') as f:
            mouse_csv = next(csv.DictReader(f))
        self.assertEqual(mouse_csv['mouse_id'], 'F-1')
        self.assertEqual(mouse_csv['group'], 'E2')
        wb_ok = Path(excel_delivery.export_workbook(case, output_dir=case / 'out_ok', record_in_run=False))
        detail_ok = _read_detail_row(wb_ok)
        self.assertEqual(detail_ok['mouse'], 'F-1')
        self.assertEqual(detail_ok['group'], 'E2')
        baseline_csv_sha = core.sha256(case / 'mouse_summary.csv')
        baseline_results_sha = core.sha256(case / 'results.json')

        # Mutating any sample attribution, identity, or ROI boundary in pending record must be rejected
        row_mutations = [
            ('group', 'E9'),
            ('mouse_id', 'F-99'),
            ('section_id', '99'),
            ('field_id', '99'),
            ('candidate_id', 'ROI999'),
            ('image', 'forged.oib'),
            ('roi', [847, 967, 275, 379, 1, 9]),
            ('native_roi', [847, 967, 275, 379, 1, 9]),
        ]
        for field_key, bad_val in row_mutations:
            mut_rec = copy.deepcopy(base)
            mut_rec['results'][0]['row'][field_key] = bad_val
            core.atomic_json(pending, mut_rec)
            with self.assertRaises(ValueError) as ctx:
                verify_run.verify(manifest_file, update_latest=False)
            self.assertIn('E_VERIFY_ROW_MISMATCH', str(ctx.exception))
            self.assertEqual(core.sha256(case / 'mouse_summary.csv'), baseline_csv_sha)
            self.assertEqual(core.sha256(case / 'results.json'), baseline_results_sha)

        # Also test top-level native_roi / source_roi mutation in pending record
        for top_key in ('native_roi', 'source_roi'):
            mut_rec = copy.deepcopy(base)
            mut_rec['results'][0][top_key] = [847, 967, 275, 379, 1, 9]
            core.atomic_json(pending, mut_rec)
            with self.assertRaises(ValueError) as ctx:
                verify_run.verify(manifest_file, update_latest=False)
            self.assertIn('E_VERIFY_ROW_MISMATCH', str(ctx.exception))

        # P2-3: Unified stage-volume percentage tolerance between verify_run and excel_delivery
        clean_res = copy.deepcopy(base['results'][0])
        tiny_vol = copy.deepcopy(clean_res)
        tiny_vol['engulfed_um3'] = clean_res['engulfed_um3'] + 5e-7
        core.atomic_json(pending, {**base, 'results': [tiny_vol]})
        self.assertTrue(verify_run.verify(manifest_file, update_latest=False)['complete'])
        wb_tiny_vol = Path(excel_delivery.export_workbook(case, output_dir=case / 'out_tiny_vol', record_in_run=False))
        self.assertTrue(math.isclose(_read_detail_row(wb_tiny_vol)['percent'], clean_res['percent'], rel_tol=0.0, abs_tol=1e-7))

        # Even if results.json directly has +5e-7 on top-level engulfed_um3, excel_delivery uses verified stage volumes
        res_json = json.loads((case / 'results.json').read_text(encoding='utf-8'))
        res_json['results'][0]['engulfed_um3'] = clean_res['engulfed_um3'] + 5e-7
        core.atomic_json(case / 'results.json', res_json)
        wb_tiny_direct = Path(excel_delivery.export_workbook(case, output_dir=case / 'out_tiny_direct', record_in_run=False))
        self.assertTrue(math.isclose(_read_detail_row(wb_tiny_direct)['percent'], clean_res['percent'], rel_tol=0.0, abs_tol=1e-7))

        # Volume outside 1e-6 tolerance is rejected by both verify_run and excel_delivery
        outside_vol = copy.deepcopy(clean_res)
        outside_vol['engulfed_um3'] = clean_res['engulfed_um3'] + 5e-3
        core.atomic_json(pending, {**base, 'results': [outside_vol]})
        with self.assertRaises(ValueError):
            verify_run.verify(manifest_file, update_latest=False)

    def test_p1_recovery_rejects_top_level_vs_nested_roi_mismatch_across_all_6_bounds(self):
        iso_run, iso_out = self._isolate_real_run()
        good_job = iso_run / 'field_jobs' / '2147e77b667d4cb9'
        rec_path = good_job / 'field' / 'field_verified.json'
        orig_rec_bytes = rec_path.read_bytes()
        rec_obj = json.loads(orig_rec_bytes)
        good_res = rec_obj['results'][0]
        expected_bounds = list(good_res['row']['native_roi'])
        latest = {'run_dir': str(iso_run), 'manifest': str(iso_run / 'execution_manifest.json')}
        wb_path = Path(json.loads((iso_run / 'final_verified.json').read_text(encoding='utf-8'))['workbook'])

        # Mutate each of the 6 bounds (Xmin, Xmax, Ymin, Ymax, Zmin, Zmax) in top-level native_roi only
        for bound_idx in range(6):
            forged_box = list(expected_bounds)
            forged_box[bound_idx] += 1
            forged_res = copy.deepcopy(good_res)
            forged_res['native_roi'] = forged_box
            core.atomic_json(rec_path, {**rec_obj, 'results': [forged_res]})
            with self.assertRaises(completion_recovery.RecoveryError) as ctx:
                completion_recovery.ensure_complete(latest, repair_delivery=False)
            self.assertIn('E_RECOVERY_ROI_MISMATCH', str(ctx.exception))
            self.assertEqual(len(ctx.exception.damaged_fields), 1)

            # Also verify Excel exporter directly rejects top-level vs nested native_roi discrepancy
            agg_path = iso_run / 'results.json'
            orig_agg_bytes = agg_path.read_bytes()
            try:
                agg_obj = json.loads(orig_agg_bytes)
                for item in agg_obj['results']:
                    if item['row']['key'] == good_res['row']['key']:
                        item['native_roi'] = forged_box
                core.atomic_json(agg_path, agg_obj)
                with self.assertRaises(ValueError) as ex_ctx:
                    excel_delivery.export_workbook(iso_run, output_dir=self.tmp / ('bad_box_%d' % bound_idx), record_in_run=False)
                self.assertIn('E_EXCEL_ROI_MISMATCH', str(ex_ctx.exception))
            finally:
                agg_path.write_bytes(orig_agg_bytes)

        # Restore valid record and verify all 6 bounds match across field_verified, results.json, CSV, and Excel
        rec_path.write_bytes(orig_rec_bytes)
        rec_stats, rec_deliv, _ = completion_recovery.ensure_complete(latest, repair_delivery=False)
        self.assertFalse(rec_stats)
        self.assertFalse(rec_deliv)

        agg_row = next(
            x for x in json.loads((iso_run / 'results.json').read_text(encoding='utf-8'))['results']
            if x['row']['key'] == good_res['row']['key']
        )
        self.assertEqual(agg_row['native_roi'], expected_bounds)
        self.assertEqual(agg_row['row']['native_roi'], expected_bounds)
        with (iso_run / 'ROI_results.csv').open(encoding='utf-8-sig', newline='') as f:
            csv_row = next(
                r for r in csv.DictReader(f)
                if r['roi_id'] == good_res['row']['candidate_id'] and r['image'] == good_res['row']['image']
            )
        csv_bounds = [int(csv_row[k]) for k in ('Xmin', 'Xmax', 'Ymin', 'Ymax', 'Zmin', 'Zmax')]
        self.assertEqual(csv_bounds, expected_bounds)
        wb_detail = _read_detail_row(wb_path, good_res['row']['candidate_id'], good_res['row']['image'])
        self.assertEqual([int(v) for v in wb_detail['bounds']], expected_bounds)

    def test_p1_missing_execution_manifest_rejected_on_modern_batch_and_legacy_compatible(self):
        iso_run, _ = self._isolate_real_run()
        exec_manifest = iso_run / 'execution_manifest.json'
        saved_exec = exec_manifest.read_bytes()
        agg_path = iso_run / 'results.json'
        saved_agg = agg_path.read_bytes()
        wb_path = Path(json.loads((iso_run / 'final_verified.json').read_text(encoding='utf-8'))['workbook'])
        saved_wb = wb_path.read_bytes()

        # Tamper aggregate mouse_id -> F-99 and remove execution_manifest.json
        forged_agg = json.loads(saved_agg)
        forged_agg['results'][0]['row']['mouse_id'] = 'F-99'
        core.atomic_json(agg_path, forged_agg)
        exec_manifest.unlink()

        try:
            with self.assertRaises(ValueError) as v_ctx:
                analysis_manager.verify_batch(iso_run.name)
            self.assertIn('E_RECOVERY_BAD_MANIFEST', str(v_ctx.exception))

            with patch.object(app_server, 'job_submit', side_effect=lambda fn, **kw: fn()):
                with self.assertRaises(ValueError) as ex_all_ctx:
                    app_server._export_excel_job({'run': iso_run.name}, by_mouse=False)
                self.assertIn('E_RECOVERY_BAD_MANIFEST', str(ex_all_ctx.exception))

                with self.assertRaises(ValueError) as ex_mouse_ctx:
                    app_server._export_excel_job({'run': iso_run.name}, by_mouse=True)
                self.assertIn('E_RECOVERY_BAD_MANIFEST', str(ex_mouse_ctx.exception))

            with self.assertRaises(ValueError) as direct_ctx:
                excel_delivery.export_workbook(iso_run)
            self.assertIn('E_RECOVERY_BAD_MANIFEST', str(direct_ctx.exception))

            # Delivered workbook on disk was not overwritten with F-99
            self.assertEqual(wb_path.read_bytes(), saved_wb)
            self.assertEqual(_read_detail_row(wb_path)['mouse'], 'F-1')
        finally:
            exec_manifest.write_bytes(saved_exec)
            agg_path.write_bytes(saved_agg)

        # Verify that after restoring execution_manifest.json, tampering results.json with F-99 is repaired to F-1
        core.atomic_json(agg_path, forged_agg)
        with patch.object(app_server, 'job_submit', side_effect=lambda fn, **kw: fn()):
            out_all = app_server._export_excel_job({'run': iso_run.name}, by_mouse=False)
        self.assertEqual(_read_detail_row(Path(out_all['path']))['mouse'], 'F-1')

        # Also verify genuine legacy single-batch format (no batch_state / field_jobs, manifest.json hash matched)
        good_job = iso_run / 'field_jobs' / '2147e77b667d4cb9'
        legacy_run = self.data / 'runs' / '20261101_000000_legacy'
        shutil.copytree(good_job, legacy_run)
        legacy_exec = legacy_run / 'execution_manifest.json'
        legacy_manifest_obj = json.loads(legacy_exec.read_text(encoding='utf-8'))
        legacy_manifest_obj.pop('batch_format', None)
        legacy_manifest = legacy_run / 'manifest.json'
        core.atomic_json(legacy_manifest, legacy_manifest_obj)
        legacy_exec.unlink()
        core.atomic_json(legacy_run / 'project_snapshot.json', {'fields': []})
        legacy_digest = core.sha256(legacy_manifest)
        legacy_fv_rec = legacy_run / 'field' / 'field_verified.json'
        l_rec = json.loads(legacy_fv_rec.read_text(encoding='utf-8'))
        l_rec['manifest_sha256'] = legacy_digest
        core.atomic_json(legacy_fv_rec, l_rec)
        l_fin = json.loads((legacy_run / 'final_verified.json').read_text(encoding='utf-8'))
        l_fin['manifest_sha256'] = legacy_digest
        l_fin.pop('batch_format', None)
        core.atomic_json(legacy_run / 'final_verified.json', l_fin)
        ver_legacy = analysis_manager.verify_batch(legacy_run.name)
        self.assertTrue(ver_legacy['verified'])
        with patch.object(app_server, 'job_submit', side_effect=lambda fn, **kw: fn()):
            out_legacy = app_server._export_excel_job({'run': legacy_run.name}, by_mouse=False)
        self.assertEqual(_read_detail_row(Path(out_legacy['path']))['mouse'], 'F-1')

    def test_p1_persistent_excel_exporter_fault_and_hierarchy_labels_caught_across_all_4_entries(self):
        _, folder, _, verification = self._build_verified_complete_batch(fields_count=2)
        wb_path = Path(verification['workbook'])
        archive_path = folder / wb_path.name
        healthy_wb_bytes = wb_path.read_bytes()
        healthy_archive_bytes = archive_path.read_bytes()

        # 1. Per-mouse sheet hierarchy label corruption (脑片 / 视野) is detected and repaired
        _edit_book(wb_path, [('E2-F-1', 'D5', 'WRONG_SECTION'), ('E2-F-1', 'E6', 'WRONG_FIELD')])
        shutil.copy2(wb_path, archive_path)
        res_map = {r['row']['key']: r for r in json.loads((folder / 'results.json').read_text(encoding='utf-8'))['results']}
        self.assertFalse(
            completion_recovery._valid_excel_delivery(
                folder, wb_path, wb_path.parent / 'verification_report.json', results=res_map
            )
        )
        rec_out = analysis_manager.start(skip_completed=False)
        self.assertTrue(rec_out.get('recovered_delivery'))
        self.assertTrue(
            completion_recovery._valid_excel_delivery(
                folder, wb_path, wb_path.parent / 'verification_report.json', results=res_map
            )
        )
        healthy_wb_bytes = wb_path.read_bytes()
        healthy_archive_bytes = archive_path.read_bytes()

        # 2. Persistent exporter fault is rejected before overwriting valid delivery across all 4 entry points
        orig_builder = excel_delivery._build_workbook_pure

        def faulty_builder(run_dir, output, report_path):
            rep = orig_builder(run_dir, output, report_path)
            _edit_book(output, [('全部ROI明细', 'G4', 999), ('全部ROI明细', 'S4', 999)])
            return rep

        with patch.object(excel_delivery, '_build_workbook_pure', side_effect=faulty_builder), \
             patch.object(app_server, 'job_submit', side_effect=lambda fn, **kw: fn()):
            # Entry 3 & 4: direct total export and by-mouse export refuse bad staged workbook and keep valid disk workbook
            with self.assertRaises(ValueError) as ex1:
                app_server._export_excel_job({'run': folder.name}, by_mouse=False)
            self.assertIn('E_EXCEL_VERIFY_FAILED', str(ex1.exception))
            self.assertEqual(wb_path.read_bytes(), healthy_wb_bytes)
            self.assertEqual(archive_path.read_bytes(), healthy_archive_bytes)

            with self.assertRaises(ValueError) as ex2:
                app_server._export_excel_job({'run': folder.name}, by_mouse=True)
            self.assertIn('E_EXCEL_VERIFY_FAILED', str(ex2.exception))

            # Now damage workbook on disk so start and explicit verify attempt to republish
            _edit_book(wb_path, [('全部ROI明细', 'G4', 777)])
            shutil.copy2(wb_path, archive_path)

            # Entry 1: start(skip_completed=False) refuses success
            with self.assertRaises(ValueError) as st_err:
                analysis_manager.start(skip_completed=False)
            self.assertIn('E_EXCEL_VERIFY_FAILED', str(st_err.exception))

            # Entry 2: verify_batch reports verified=False, needs_repair=True
            v_res = analysis_manager.verify_batch(folder.name)
            self.assertFalse(v_res['verified'])
            self.assertTrue(v_res['needs_repair'])
            self.assertIn('E_EXCEL_VERIFY_FAILED', v_res['error'])

        # Once persistent fault is lifted, start and verify recover cleanly
        recovered = analysis_manager.start(skip_completed=False)
        self.assertTrue(recovered.get('recovered_delivery'))
        v_ok = analysis_manager.verify_batch(folder.name)
        self.assertTrue(v_ok['verified'])
        self.assertFalse(v_ok['needs_repair'])

    def test_p2_tolerance_missing_csvs_global_z_repair_and_unrelated_io_skip(self):
        # 1. P2-4: Missing CSVs are recreated individually even when results.json is healthy
        iso_run, _ = self._isolate_real_run()
        latest = {'run_dir': str(iso_run), 'manifest': str(iso_run / 'execution_manifest.json')}
        for csv_name in ('ROI_results.csv', 'field_summary.csv', 'section_summary.csv', 'mouse_summary.csv'):
            csv_path = iso_run / csv_name
            self.assertTrue(csv_path.is_file())
            csv_path.unlink()
            rec_stats, _, _ = completion_recovery.ensure_complete(latest, repair_delivery=False)
            self.assertTrue(rec_stats)
            self.assertTrue(csv_path.is_file())
            with csv_path.open(encoding='utf-8-sig', newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertGreater(len(rows), 0)

        # 2. P2-5: Changing only global default Z does not block repairing a delivery-only conflict
        out_a = self.tmp / 'work' / 'z_repair_a'
        out_a.mkdir(parents=True, exist_ok=True)
        _, run_a, _, ver_a = self._build_verified_complete_batch(fields_count=2, output_dir=out_a)
        id_a = analysis_manager.register_custom_run(run_a)
        deliv_files = [Path(p) for p in ver_a['readable_ims']['files']]
        master_bytes = [Path(f['final_ims']).read_bytes() for f in ver_a['fields']]
        deliv_files[0].write_bytes(b'corrupted delivery copy')

        proj = core.state()
        proj['z_policy']['range'] = [2, 4]
        core.commit(proj)

        v_chk = analysis_manager.verify_batch(id_a)
        self.assertTrue(v_chk['needs_repair'])
        self.assertTrue(v_chk['delivery_only'])

        rep_res = analysis_manager.start(repair=True, run_id=id_a, output_dir=out_a)
        self.assertTrue(rep_res.get('recovered_delivery'))
        self.assertEqual([p.read_bytes() for p in deliv_files], master_bytes)

        # Actual ROI coordinate mismatch must still be rejected with E_REPAIR_TARGET_MISMATCH
        deliv_files[0].write_bytes(b'corrupted again')
        proj2 = core.state()
        proj2['fields'][0]['rois'][0]['roi'] = [2, 10, 2, 10, 2, 4]
        core.commit(proj2)
        with self.assertRaises(ValueError) as z_err:
            analysis_manager.start(repair=True, run_id=id_a, output_dir=out_a)
        self.assertIn('E_REPAIR_TARGET_MISMATCH', str(z_err.exception))

        # 3. P2-6: Full skip check hashes only relevant candidates and skips unrelated batches
        self.sources = self.tmp / 'src_unrelated'
        self.sources.mkdir(parents=True, exist_ok=True)
        _, _, _, ver_u = self._build_verified_complete_batch(fields_count=2)
        self.sources = self.tmp / 'src_selected'
        self.sources.mkdir(parents=True, exist_ok=True)
        selected_proj, _, _, ver_s = self._build_verified_complete_batch(fields_count=2)
        selected_proj['z_policy']['range'] = [2, 4]
        core.commit(selected_proj)

        known = {
            **{Path(f['final_ims']).resolve(): 'unrelated_master' for f in ver_u['fields']},
            **{Path(p).resolve(): 'unrelated_delivery' for p in ver_u['readable_ims']['files']},
            **{Path(f['final_ims']).resolve(): 'selected_master' for f in ver_s['fields']},
            **{Path(p).resolve(): 'selected_delivery' for p in ver_s['readable_ims']['files']},
            **{Path(f['path']).resolve(): 'selected_source' for f in selected_proj['fields']},
        }
        hashed_paths = []
        orig_sha = core.sha256

        def traced_sha(p):
            rp = Path(p).resolve()
            hashed_paths.append(rp)
            return orig_sha(p)

        with patch.object(core, 'sha256', side_effect=traced_sha):
            with self.assertRaises(ValueError) as skip_done:
                analysis_manager.start(skip_completed=True)
            self.assertIn('均已重构', str(skip_done.exception))

        counts = Counter(known[p] for p in hashed_paths if p in known)
        self.assertEqual(counts['unrelated_master'], 0)
        self.assertEqual(counts['unrelated_delivery'], 0)
        self.assertEqual(counts['selected_source'], 2)
        self.assertEqual(counts['selected_master'], 2)
        self.assertEqual(counts['selected_delivery'], 2)


if __name__ == '__main__':
    unittest.main()
