"""Comprehensive unit & integration tests for Astra Round-5 and Carbon audit fixes."""
import contextlib
import copy
import csv
import io
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import analysis_manager
import app as app_server
import completion_recovery
import core
import excel_delivery
from engine import verify_run
from tests.test_v041_round3_fixes import V041Round3BaseFixture, _make_minimal_ims


def _read_qc_map(wb_path):
    wb = openpyxl.load_workbook(wb_path, read_only=True, data_only=True)
    try:
        qc_ws = wb['参数与质控']
        out = {}
        for row in qc_ws.iter_rows(min_row=1, max_col=2, values_only=True):
            if not row or row[0] is None:
                continue
            key = str(row[0])
            if key == '质控状态':
                break
            out[key] = row[1]
        return out
    finally:
        wb.close()


class V041Round5FixesTests(V041Round3BaseFixture):
    def _build_two_mouse_verified_batch(self):
        method = core.default_state()['method']
        method['roles']['target']['channel'] = 1
        method['roles']['cell']['channel'] = 2
        method['roles']['compartment']['channel'] = 3
        method['confirmed'] = True
        fields = []
        for idx, (grp, mouse) in enumerate([('E2', 'M01'), ('E3', 'M02')], start=1):
            src = self.sources / ('mouse_%d.ims' % idx)
            _make_minimal_ims(src, seed=idx + 200)
            f = core.inspect_source(src, fingerprint=True)
            f['sample'] = {'group': grp, 'mouse_id': mouse, 'section_id': '1', 'field_id': '1'}
            f['status'] = 'selected'
            f['rois'] = [{'id': 'ROI001', 'roi': [2, 10, 2, 10, 1, 4], 'decision': 'keep', 'z_confirmed': True}]
            fields.append(f)
        st = core.default_state()
        st['project_name'] = 'Round5TwoMouse'
        st['sample_config'] = {
            'organization_mode': 'hierarchy',
            'groups': ['E2', 'E3'],
            'separator': '-',
            'mouse_parts': 1,
            'group_in_name': False,
            'mouse_allowlist': [],
            'section_max': None,
            'field_max': None,
        }
        st['z_policy'] = {'mode': 'global', 'range': [1, 4]}
        st['method'] = method
        st['fields'] = fields
        with core.LOCK:
            core.commit(st)
        import batch_runner
        manifest_path = Path(batch_runner.prepare_batch(skip_completed=False))
        folder = manifest_path.parent
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        state = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
        results = []
        final_fields = []
        for idx, item in enumerate(state['fields'], start=1):
            job = folder / 'field_jobs' / item['id']
            field_dir = job / 'field'
            field_dir.mkdir(parents=True, exist_ok=True)
            rows = [r for r in manifest['approved'] if r['path'] == item['source']]
            child = job / 'execution_manifest.json'
            cm = copy.deepcopy(manifest)
            cm['approved'] = copy.deepcopy(rows)
            for row in cm['approved']:
                row['native_roi'] = list(row['roi'])
                row['native_mapping_status'] = 'same_verified'
                row['converted_source'] = item['source']
                row['converted_sha256'] = row['source_sha256']
                row['native_metadata'] = {'id': 'field', 'channels': ['C1', 'C2', 'C3', 'C4']}
            core.atomic_json(child, cm)
            final_ims = field_dir / ('res_%d.ims' % idx)
            _make_minimal_ims(final_ims, seed=idx + 250)
            f_results = []
            for row in cm['approved']:
                res_entry = {
                    'row': row,
                    'verified': True,
                    'engulfed_um3': 12.0 * idx,
                    'total_um3': 120.0,
                    'percent': 10.0 * idx,
                    'cd68_um3': 40.0,
                    'iba1_um3': 160.0,
                    'cd68_iba1_ratio': 0.25,
                    'valid': True,
                    'flags': [],
                    'stages': {
                        'cell': {'volume_um3': 160.0},
                        'compartment': {'volume_um3': 40.0},
                        'engulfed': {'volume_um3': 12.0 * idx},
                        'total': {'volume_um3': 120.0},
                    },
                }
                f_results.append(res_entry)
                results.append(res_entry)
            core.atomic_json(job / 'results.json', {'method': method, 'results': f_results})
            core.atomic_json(field_dir / 'field_verified.json', {
                'manifest_sha256': core.sha256(child),
                'final_ims': str(final_ims),
                'final_sha256': core.sha256(final_ims),
                'raw_channels_unchanged': True,
                'saved_parameters_verified': True,
                'results': f_results,
            })
            core.atomic_json(job / 'final_verified.json', {
                'complete': True,
                'fields': [{'final_ims': str(final_ims), 'roi_count': len(f_results)}],
            })
            final_fields.append({'final_ims': str(final_ims), 'roi_count': len(f_results)})
            item['status'] = 'complete'
            item['manifest'] = str(child)
        core.atomic_json(folder / 'results.json', {'method': method, 'results': results})
        verification = {
            'complete': True,
            'roi_count': len(results),
            'field_count': len(final_fields),
            'manifest_sha256': core.sha256(manifest_path),
            'fields': final_fields,
            'batch_format': 'field_queue_v1',
        }
        core.atomic_json(folder / 'final_verified.json', verification)
        book = excel_delivery.export_workbook(folder)
        verification['workbook'] = str(book)
        verification['readable_ims'] = batch_runner.export_readable_ims(folder, state)
        core.atomic_json(folder / 'final_verified.json', verification)
        state['status'] = 'complete'
        core.atomic_json(folder / 'batch_state.json', state)
        core.atomic_json(self.data / 'latest_analysis.json', {
            'run_dir': str(folder),
            'manifest': str(manifest_path),
            'status': 'complete',
            'verification': verification,
        })
        return folder, manifest_path, verification

    # ---------------- P1-3: Asymmetric reversed_verified Z coordinate space ----------------
    def test_p1_3_reversed_verified_z_coordinate_space_and_legacy_compat(self):
        iso_run, iso_out = self._isolate_real_run()
        # 1) Legacy 21/22-col archived real historical batch continues to verify with recovered_delivery=False
        v_legacy = analysis_manager.verify_batch(iso_run.name)
        self.assertTrue(v_legacy['verified'], v_legacy)
        self.assertFalse(v_legacy['recovered_delivery'], v_legacy)

        # 2) Build an asymmetric reversed_verified 11-plane fixture over a real copied HDF5 .ims
        orig_job = iso_run / 'field_jobs' / '46abfc2d47a688f5'
        pending_rec = json.loads((orig_job / 'field' / 'field_pending_verification.json').read_text(encoding='utf-8'))
        manifest = json.loads((orig_job / 'execution_manifest.json').read_text(encoding='utf-8'))
        manifest.pop('batch_format', None)
        snap = json.loads((iso_run / 'project_snapshot.json').read_text(encoding='utf-8'))
        real_ims = Path(pending_rec['final_ims'])

        rev_run = self.data / 'runs' / '20261124_190000_revz01'
        rev_field = rev_run / 'field'
        rev_field.mkdir(parents=True)
        case_ims = rev_field / 'final.ims'
        case_src = rev_field / 'native_ref.ims'
        shutil.copy2(real_ims, case_ims)
        shutil.copy2(real_ims, case_src)
        digest = core.sha256(case_src)

        res0 = copy.deepcopy(pending_rec['results'][0])
        actual_native = list(res0['row']['native_roi'])
        size_xyz = list(res0['row']['size_xyz'])
        self.assertEqual(size_xyz[2], 11)
        self.assertEqual(actual_native[-2:], [1, 9])
        source_roi = actual_native[:4] + [3, 11]
        self.assertEqual(core.native_roi(source_roi, size_xyz, 'reversed_verified'), actual_native)

        res0['row'].update(
            roi=source_roi,
            native_mapping_status='reversed_verified',
            converted_source=str(case_src),
            converted_sha256=digest,
        )
        res0.update(source_roi=source_roi, native_roi=actual_native)
        manifest['approved'] = [res0['row']]
        exec_manifest = rev_run / 'execution_manifest.json'
        core.atomic_json(exec_manifest, manifest)
        core.atomic_json(rev_run / 'manifest.json', manifest)
        core.atomic_json(rev_run / 'project_snapshot.json', {**snap, 'fields': []})
        pending_rec.update(final_ims=str(case_ims), manifest_sha256=core.sha256(exec_manifest), results=[res0])
        core.atomic_json(rev_field / 'field_pending_verification.json', pending_rec)

        with contextlib.redirect_stdout(io.StringIO()):
            vr = verify_run.verify(exec_manifest, update_latest=False)
            self.assertTrue(vr['complete'])
        completion_recovery.ensure_complete({'run_dir': str(rev_run), 'manifest': str(exec_manifest)})

        wb_path = Path(excel_delivery.export_workbook(rev_run))
        rep_path = wb_path.parent / 'verification_report.json'
        by_mouse = excel_delivery.export_by_mouse(rev_run)
        mouse_wb = Path(by_mouse['files'][0])
        mouse_rep = Path(by_mouse['exports'][0]['verification_report'])

        # CSV Z equals source_roi Z [3, 11]
        with (rev_run / 'ROI_results.csv').open(encoding='utf-8-sig', newline='') as fh:
            csv_row = next(csv.DictReader(fh))
            self.assertEqual([int(csv_row['Zmin']), int(csv_row['Zmax'])], [3, 11])

        # Total & Per-mouse workbooks declare source coordinates and expose source Z + native Z + status
        for check_wb, check_rep in ((wb_path, rep_path), (mouse_wb, mouse_rep)):
            qc_map = _read_qc_map(check_wb)
            self.assertEqual(qc_map['ROI坐标系'], 'source_voxels_1based_inclusive_xyz')
            self.assertIn('Imaris原生Z起始/结束', qc_map['原生坐标映射'])

            book = openpyxl.load_workbook(check_wb, read_only=True, data_only=True)
            try:
                det = book['全部ROI明细']
                hdr = list(next(det.iter_rows(min_row=3, max_row=3, max_col=24, values_only=True)))
                self.assertEqual(hdr[10:12], ['Z起始(voxel)', 'Z结束(voxel)'])
                self.assertEqual(hdr[21:24], ['Imaris原生Z起始(voxel)', 'Imaris原生Z结束(voxel)', 'Z映射状态'])
                r4 = list(next(det.iter_rows(min_row=4, max_row=4, max_col=24, values_only=True)))
                self.assertEqual([r4[10], r4[11]], [3, 11])
                self.assertEqual([r4[21], r4[22], r4[23]], [1, 9, 'reversed_verified'])

                mouse_sheet_name = [s for s in book.sheetnames if s not in ('小鼠汇总', '全部ROI明细', '参数与质控')][0]
                ms = book[mouse_sheet_name]
                ms_hdr = list(next(ms.iter_rows(min_row=4, max_row=4, max_col=25, values_only=True)))
                self.assertEqual(ms_hdr[22:25], ['Imaris原生Z起始(voxel)', 'Imaris原生Z结束(voxel)', 'Z映射状态'])
                ms_roi = [r for r in ms.iter_rows(min_row=5, max_col=25, values_only=True) if r and r[0] == 'ROI'][0]
                self.assertEqual([ms_roi[11], ms_roi[12]], [3, 11])
                self.assertEqual([ms_roi[22], ms_roi[23], ms_roi[24]], [1, 9, 'reversed_verified'])
            finally:
                book.close()

            verified_payload = json.loads((rev_run / 'results.json').read_text(encoding='utf-8'))
            res_map = {r['row']['key']: r for r in verified_payload['results'] if r.get('verified') is True}
            self.assertTrue(completion_recovery._valid_excel_delivery(rev_run, check_wb, check_rep, results=res_map, check_run_copy=False))

            # Tampering nativeZ or Z映射状态 must fail _valid_excel_delivery
            tampered_wb = self.tmp / ('tamper_native_' + check_wb.name)
            shutil.copy2(check_wb, tampered_wb)
            w_tamper = openpyxl.load_workbook(tampered_wb)
            w_tamper['全部ROI明细']['V4'] = 3
            w_tamper.save(tampered_wb)
            w_tamper.close()
            self.assertFalse(completion_recovery._valid_excel_delivery(rev_run, tampered_wb, check_rep, results=res_map, check_run_copy=False))

    # ---------------- P1-4: QC metadata, flags cells & recovery flags validation ----------------
    def test_p1_4_qc_metadata_and_flags_rejected_on_export_verify_and_recovery(self):
        _, folder, manifest_path, verified = self._build_verified_complete_batch(fields_count=1)
        wb_target = Path(verified['workbook'])
        orig_bytes = wb_target.read_bytes()

        # 1) Tampering any 参数与质控 method cell or flags cell is blocked before publish
        qc_tampers = [
            ('参数与质控', 'B4', 'section'),
            ('参数与质控', 'B6', '9 / 9999'),
            ('参数与质控', 'B7', '9 / 9999'),
            ('参数与质控', 'B8', '9 / 9999'),
            ('参数与质控', 'B9', 9.9),
            ('参数与质控', 'B10', '是'),
            ('参数与质控', 'B11', '是'),
            ('参数与质控', 'B12', '是'),
            ('参数与质控', 'B13', 'native_voxels'),
            ('全部ROI明细', 'R4', 'TAMPERED_FLAG'),
            ('E2-F-1', 'S7', 'TAMPERED_FLAG'),
        ]
        orig_build = excel_delivery._build_workbook_pure
        for sheet, addr, bad_val in qc_tampers:
            def corrupt(src, dst, rep_p, s=sheet, a=addr, v=bad_val):
                out = orig_build(src, dst, rep_p)
                wb = openpyxl.load_workbook(dst)
                wb[s][a] = v
                wb.save(dst)
                wb.close()
                return out

            with patch.object(excel_delivery, '_build_workbook_pure', side_effect=corrupt):
                with self.assertRaises(ValueError) as ctx:
                    excel_delivery.export_workbook(folder)
                self.assertIn('E_EXCEL_VERIFY_FAILED', str(ctx.exception))
            self.assertEqual(wb_target.read_bytes(), orig_bytes)

        # 2) Historical recovery rejects bogus numerator_exceeds_denominator when engulfed <= total
        job_dir = folder / 'field_jobs' / os.listdir(folder / 'field_jobs')[0]
        fv_path = job_dir / 'field' / 'field_verified.json'
        fv = json.loads(fv_path.read_text(encoding='utf-8'))
        fv_orig = copy.deepcopy(fv)
        fv['results'][0]['flags'] = ['numerator_exceeds_denominator']
        core.atomic_json(fv_path, fv)
        with self.assertRaises(completion_recovery.RecoveryError) as rec_exc:
            completion_recovery.ensure_complete({'run_dir': str(folder), 'manifest': str(manifest_path)})
        self.assertIn('E_RECOVERY_FLAGS_MISMATCH', str(rec_exc.exception))
        self.assertTrue(rec_exc.exception.repairable)

        # 3) Control: legitimate engulfed > total WITH numerator_exceeds_denominator passes recovery & export
        fv_num_gt_den = copy.deepcopy(fv_orig)
        r_ctrl = fv_num_gt_den['results'][0]
        r_ctrl['engulfed_um3'] = 150.0
        r_ctrl['total_um3'] = 100.0
        r_ctrl['percent'] = 150.0
        r_ctrl['stages']['engulfed']['volume_um3'] = 150.0
        r_ctrl['stages']['total']['volume_um3'] = 100.0
        r_ctrl['flags'] = ['numerator_exceeds_denominator']
        core.atomic_json(fv_path, fv_num_gt_den)
        with patch.object(completion_recovery, '_verify_record_against_ims', return_value=None):
            repaired, rec_del, _ = completion_recovery.ensure_complete({'run_dir': str(folder), 'manifest': str(manifest_path)})
            self.assertTrue(repaired)
            wb_ctrl = Path(excel_delivery.export_workbook(folder))
            rep_ctrl = wb_ctrl.parent / 'verification_report.json'
            with (folder / 'ROI_results.csv').open(encoding='utf-8-sig', newline='') as fh:
                self.assertEqual(next(csv.DictReader(fh))['flags'], 'numerator_exceeds_denominator')
            res_map = {r['row']['key']: r for r in json.loads((folder / 'results.json').read_text(encoding='utf-8'))['results']}
            with patch.object(completion_recovery, '_verify_record_against_ims', return_value=None):
                self.assertTrue(completion_recovery._valid_excel_delivery(folder, wb_ctrl, rep_ctrl, results=res_map))

    # ---------------- P2-1: Transactional multi-file Excel publish & export_by_mouse ----------------
    def test_p2_1_atomic_rollback_on_export_workbook_and_export_by_mouse(self):
        folder, manifest_path, verified = self._build_two_mouse_verified_batch()
        target = Path(verified['workbook'])
        report = target.parent / 'verification_report.json'
        run_copy = folder / target.name
        orig_wb = target.read_bytes()
        orig_rep = report.read_bytes()
        orig_rc = run_copy.read_bytes()

        # 1) Inject PermissionError when replacing verification_report.json during export_workbook(record_in_run=True)
        real_replace = os.replace
        def fail_on_report(src, dst):
            if Path(dst).resolve() == report.resolve():
                raise PermissionError('locked report')
            return real_replace(src, dst)

        with patch('os.replace', side_effect=fail_on_report), self.assertRaises(PermissionError):
            excel_delivery.export_workbook(folder, record_in_run=True)
        self.assertEqual(target.read_bytes(), orig_wb)
        self.assertEqual(report.read_bytes(), orig_rep)
        self.assertEqual(run_copy.read_bytes(), orig_rc)
        self.assertFalse((folder / 'excel_publish_pending.json').exists())

        # 2) First export valid per-mouse workbooks; then corrupt mouse 2 on re-export
        by_mouse_ok = excel_delivery.export_by_mouse(folder)
        m1_wb = Path(by_mouse_ok['files'][0])
        m1_rep = Path(by_mouse_ok['exports'][0]['verification_report'])
        m2_wb = Path(by_mouse_ok['files'][1])
        m1_wb_bytes = m1_wb.read_bytes()
        m1_rep_bytes = m1_rep.read_bytes()
        m2_wb_bytes = m2_wb.read_bytes()

        call_n = {'count': 0}
        orig_build = excel_delivery._build_workbook_pure
        def fail_mouse_2(src, dst, rep_p):
            res = orig_build(src, dst, rep_p)
            call_n['count'] += 1
            if call_n['count'] == 2:
                wb = openpyxl.load_workbook(dst)
                wb['全部ROI明细']['G4'] = 9999
                wb.save(dst)
                wb.close()
            return res

        with patch.object(excel_delivery, '_build_workbook_pure', side_effect=fail_mouse_2), self.assertRaises(ValueError):
            excel_delivery.export_by_mouse(folder)
        self.assertEqual(m1_wb.read_bytes(), m1_wb_bytes)
        self.assertEqual(m1_rep.read_bytes(), m1_rep_bytes)
        self.assertEqual(m2_wb.read_bytes(), m2_wb_bytes)
        self.assertFalse((folder / 'mouse_export_pending.json').exists())

        # 3) Inject PermissionError during commit of mouse 2 swap -> mouse 1 & 2 must roll back cleanly!
        def fail_swap_mouse_2(src, dst):
            dst_p = Path(dst)
            if (
                dst_p.name == Path(by_mouse_ok['exports'][1]['directory']).name
                and '.me-stage-' in str(src)
                and '.bak_mice' not in str(src)
                and '.bak_mice' not in str(dst_p)
            ):
                raise PermissionError('mouse 2 folder locked')
            return real_replace(src, dst)

        with patch('os.replace', side_effect=fail_swap_mouse_2), self.assertRaises(PermissionError):
            excel_delivery.export_by_mouse(folder)
        self.assertEqual(m1_wb.read_bytes(), m1_wb_bytes)
        self.assertEqual(m1_rep.read_bytes(), m1_rep_bytes)
        self.assertEqual(m2_wb.read_bytes(), m2_wb_bytes)
        self.assertFalse((folder / 'mouse_export_pending.json').exists())

    # ---------------- Carbon P2-4 & P2-3: /api/analysis/open & Start-Tool.ps1 ----------------
    def test_carbon_open_delivery_dir_and_start_tool_ps1(self):
        _, folder, _, verified = self._build_verified_complete_batch(fields_count=1)
        expected_out = excel_delivery.output_dir_for_run(folder).resolve()
        opened = []
        with patch.object(os, 'startfile', side_effect=lambda p: opened.append(p)):
            res_with_out = app_server._post_analysis_open(None, {'run': folder.name})
            self.assertEqual(Path(res_with_out['path']).resolve(), expected_out)
            self.assertEqual(Path(opened[-1]).resolve(), expected_out)

            # Fallback to run_dir if delivery dir doesn't exist
            shutil.rmtree(expected_out)
            res_fallback = app_server._post_analysis_open(None, {'run': folder.name})
            self.assertEqual(Path(res_fallback['path']).resolve(), folder.resolve())

        ps1_text = (ROOT / 'Start-Tool.ps1').read_text(encoding='utf-8-sig')
        for forbidden in ('Install-Dependencies.ps1', 'Portable Python 3.13 not found', 'The server did not start', 'No free local TCP port'):
            self.assertNotIn(forbidden, ps1_text)
        self.assertIn('Test-SameDirectoryPath', ps1_text)
        self.assertIn('os.path.samefile', ps1_text)


if __name__ == '__main__':
    unittest.main(verbosity=2)
