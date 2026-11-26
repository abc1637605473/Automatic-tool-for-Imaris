import copy
import csv
import json
import math
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np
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
import resources
from engine import output_route, verify_run


def _rewrite_paths_recursive(obj, old_prefix, new_prefix):
    if isinstance(obj, dict):
        return {k: _rewrite_paths_recursive(v, old_prefix, new_prefix) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_rewrite_paths_recursive(v, old_prefix, new_prefix) for v in obj]
    if isinstance(obj, str) and old_prefix in obj:
        return obj.replace(old_prefix, new_prefix)
    return obj


def _make_minimal_ims(path, shape_zyx=(4, 16, 16), seed=0):
    rng = np.random.default_rng(seed)
    z, y, x = shape_zyx
    with h5py.File(path, 'w') as f:
        im = f.create_group('DataSetInfo/Image')
        for k, v in {
            'X': str(x), 'Y': str(y), 'Z': str(z), 'Unit': 'um',
            'ExtMin0': '0', 'ExtMax0': str(x),
            'ExtMin1': '0', 'ExtMax1': str(y),
            'ExtMin2': '0', 'ExtMax2': str(z),
        }.items():
            im.attrs[k] = np.array(list(v.encode()), dtype='u1').view('S1')
        for ci in range(4):
            f.create_group(f'DataSetInfo/Channel {ci}').attrs['Name'] = f'Ch{ci}'.encode()
            arr = rng.integers(0, 500, size=(z, y, x), dtype=np.uint16)
            f.create_dataset(f'DataSet/ResolutionLevel 0/TimePoint 0/Channel {ci}/Data', data=arr)


class V041Round3BaseFixture(unittest.TestCase):
    def setUp(self):
        short_base = Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'Temp'
        short_base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='m2r3_', dir=str(short_base))))
        self.sources = self.tmp / 'src'
        self.sources.mkdir(parents=True, exist_ok=True)
        self.data = self.tmp / 'data'
        self.data.mkdir(parents=True, exist_ok=True)
        (self.tmp / 'runtime' / 'temp').mkdir(parents=True, exist_ok=True)
        (self.tmp / 'outputs').mkdir(parents=True, exist_ok=True)
        (self.tmp / 'work').mkdir(parents=True, exist_ok=True)
        self.enterContext(patch.object(core, 'ROOT', self.tmp))
        self.enterContext(patch.object(core, 'DATA', self.data))
        self.enterContext(patch.object(analysis_manager, 'ROOT', self.tmp))
        self.enterContext(patch.object(excel_delivery, 'TOOL_ROOT', self.tmp))
        self.enterContext(patch.object(output_route, 'WORK', self.tmp / 'work'))
        self.enterContext(patch.object(app_server, 'ROOT', self.tmp))
        analysis_manager.STOP_EVENT.clear()
        with analysis_manager.LOCK:
            self._orig_live = copy.deepcopy(analysis_manager.LIVE)
            analysis_manager.LIVE.clear()
            analysis_manager.LIVE['running'] = False
        analysis_manager._invalidate_history_cache()

    def tearDown(self):
        analysis_manager.STOP_EVENT.clear()
        with analysis_manager.LOCK:
            analysis_manager.LIVE.clear()
            analysis_manager.LIVE.update(self._orig_live)
        analysis_manager._invalidate_history_cache()

    def _isolate_real_run(self):
        run_id = os.environ.get('MOAB2_REAL_RUN_ID', '').strip()
        if not run_id:
            self.skipTest('Real historical run env var MOAB2_REAL_RUN_ID not set')
        real_run = ROOT / 'data' / 'runs' / run_id
        if not real_run.is_dir():
            self.skipTest('Real historical run not present')
        iso_run = self.data / 'runs' / run_id
        shutil.copytree(real_run, iso_run)
        out_name = os.environ.get('MOAB2_REAL_OUT_DIR', '').strip()
        real_out = (ROOT / 'outputs' / out_name) if out_name else None
        iso_out = (self.tmp / 'outputs' / out_name) if out_name else (self.tmp / 'outputs' / 'real_out')
        if real_out is not None and real_out.is_dir():
            shutil.copytree(real_out, iso_out)

        old_data_prefix = str(ROOT / 'data')
        new_data_prefix = str(self.data)
        old_prefix = str(ROOT)
        new_prefix = str(self.tmp)
        json_targets = list(sorted(iso_run.rglob('*.json')))
        if iso_out.is_dir():
            json_targets.extend(sorted(iso_out.rglob('*.json')))
        for jpath in json_targets:
            txt = jpath.read_text(encoding='utf-8')
            obj = _rewrite_paths_recursive(json.loads(txt), old_data_prefix, new_data_prefix)
            obj = _rewrite_paths_recursive(obj, old_prefix, new_prefix)
            core.atomic_json(jpath, obj)

        # Recompute hashes affected by rewriting ROOT -> self.tmp in manifests and reports
        for job_manifest in sorted(iso_run.glob('field_jobs/*/execution_manifest.json')):
            job_dir = job_manifest.parent
            fv_path = job_dir / 'field' / 'field_verified.json'
            if fv_path.is_file():
                fv_obj = json.loads(fv_path.read_text(encoding='utf-8'))
                fv_obj['manifest_sha256'] = core.sha256(job_manifest)
                core.atomic_json(fv_path, fv_obj)
        parent_manifest = iso_run / 'execution_manifest.json'
        fin = json.loads((iso_run / 'final_verified.json').read_text(encoding='utf-8'))
        fin['manifest_sha256'] = core.sha256(parent_manifest)
        core.atomic_json(iso_run / 'final_verified.json', fin)
        core.atomic_json(self.data / 'latest_analysis.json', {
            'run_dir': str(iso_run),
            'manifest': str(parent_manifest),
            'status': 'complete',
            'verification': fin,
        })
        return iso_run, iso_out

    def _build_project(self, fields_count=1, group='E2', mouse='F-1'):
        method = core.default_state()['method']
        method['roles']['target']['channel'] = 1
        method['roles']['cell']['channel'] = 2
        method['roles']['compartment']['channel'] = 3
        method['confirmed'] = True
        fields = []
        for idx in range(1, fields_count + 1):
            src = self.sources / ('field_%d.ims' % idx)
            _make_minimal_ims(src, seed=idx + 50)
            f = core.inspect_source(src, fingerprint=True)
            f['sample'] = {'group': group, 'mouse_id': mouse, 'section_id': '1', 'field_id': str(idx)}
            f['status'] = 'selected'
            f['rois'] = [{'id': 'ROI001', 'roi': [2, 10, 2, 10, 1, 4], 'decision': 'keep', 'z_confirmed': True}]
            fields.append(f)
        st = core.default_state()
        st['project_name'] = 'Round3Test'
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
        return core.state()

    def _build_verified_complete_batch(self, fields_count=1, output_dir=None):
        project = self._build_project(fields_count=fields_count)
        manifest_path = Path(batch_runner.prepare_batch(skip_completed=False, output_dir=output_dir))
        folder = manifest_path.parent
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        state = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
        method = manifest['method']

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
            _make_minimal_ims(final_ims, seed=idx + 150)
            f_results = []
            for row in cm['approved']:
                res_entry = {
                    'row': row,
                    'verified': True,
                    'engulfed_um3': 10.0 * idx,
                    'total_um3': 100.0,
                    'percent': 10.0 * idx,
                    'cd68_um3': 50.0,
                    'iba1_um3': 200.0,
                    'cd68_iba1_ratio': 0.25,
                    'valid': True,
                    'flags': [],
                    'stages': {
                        'cell': {'volume_um3': 200.0},
                        'compartment': {'volume_um3': 50.0},
                        'engulfed': {'volume_um3': 10.0 * idx},
                        'total': {'volume_um3': 100.0},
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
        return project, folder, manifest_path, verification

    def _run_export_job(self, obj, by_mouse=False):
        res = app_server._export_excel_job(obj, by_mouse=by_mouse)
        jid = res['job']
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            with app_server.JOBS_LOCK:
                entry = dict(app_server.JOBS[jid])
            if entry['status'] != 'working':
                return entry
            time.sleep(0.02)
        self.fail('Timed out waiting for export job')


class V041Round3FixesTests(V041Round3BaseFixture):
    # ---------------- P1-2 + P2: Initial verify blocks total reused as engulfed & unifies tolerance ----------------
    def test_p1_2_verify_run_blocks_total_reused_as_engulfed_and_unifies_tolerance(self):
        iso_run, _ = self._isolate_real_run()
        src_job = iso_run / 'field_jobs' / '2147e77b667d4cb9'
        fv = json.loads((src_job / 'field' / 'field_verified.json').read_text(encoding='utf-8'))
        cm = json.loads((src_job / 'execution_manifest.json').read_text(encoding='utf-8'))
        real_final = Path(fv['final_ims'])

        # Prepare isolated converted_source copy containing exact original channels 0..3
        conv_copy = self.tmp / 'conv_2147.ims'
        shutil.copy2(real_final, conv_copy)
        conv_sha = core.sha256(conv_copy)

        verify_job = self.tmp / 'verify_single'
        verify_field = verify_job / 'field'
        verify_field.mkdir(parents=True)
        final_copy = verify_field / real_final.name
        shutil.copy2(real_final, final_copy)

        cm['approved'][0]['converted_source'] = str(conv_copy)
        cm['approved'][0]['converted_sha256'] = conv_sha
        child = verify_job / 'execution_manifest.json'
        core.atomic_json(child, cm)

        orig_entry = copy.deepcopy(fv['results'][0])
        orig_entry['row'] = copy.deepcopy(cm['approved'][0])
        orig_entry.pop('verified', None)
        pending_file = verify_field / 'field_pending_verification.json'

        # 1) Healthy control verifies with exact baseline 0.8701804543%
        core.atomic_json(pending_file, {
            'manifest_sha256': core.sha256(child),
            'final_ims': str(final_copy),
            'results': [copy.deepcopy(orig_entry)],
        })
        out = verify_run.verify(child, update_latest=False)
        self.assertTrue(out['complete'])
        verified_res = json.loads((verify_job / 'results.json').read_text(encoding='utf-8'))['results'][0]
        self.assertAlmostEqual(verified_res['percent'], 0.8701804543476516, places=10)

        # 2) Fault injection: engulfed points to MR_ROI002_total (numerator == denominator, percent=100)
        forged_reuse = copy.deepcopy(orig_entry)
        forged_reuse['names']['engulfed'] = 'MR_ROI002_total'
        forged_reuse['stages']['engulfed'] = copy.deepcopy(forged_reuse['stages']['total'])
        forged_reuse['engulfed_um3'] = forged_reuse['total_um3']
        forged_reuse['percent'] = 100.0
        core.atomic_json(pending_file, {
            'manifest_sha256': core.sha256(child),
            'final_ims': str(final_copy),
            'results': [forged_reuse],
        })
        with self.assertRaisesRegex(ValueError, 'E_VERIFY_(SURFACE_IDENTITY|CHANNEL)'):
            verify_run.verify(child, update_latest=False)

        # 3) P2 tolerance parity: 5e-7 percent drift rejected identically by verify_run & excel_delivery
        tiny_drift = copy.deepcopy(orig_entry)
        tiny_drift['percent'] = float(orig_entry['percent']) + 5e-7
        core.atomic_json(pending_file, {
            'manifest_sha256': core.sha256(child),
            'final_ims': str(final_copy),
            'results': [tiny_drift],
        })
        with self.assertRaisesRegex(ValueError, 'E_VERIFY_METRICS_MISMATCH'):
            verify_run.verify(child, update_latest=False)

        # Restore healthy results and verify excel_delivery rejects the same 5e-7 drift
        core.atomic_json(verify_job / 'project_snapshot.json', {'project_name': 'P12Tol', 'coordinate_system': 'source_voxels_1based_inclusive_xyz', 'z_policy': {'mode': 'global', 'range': [1, 9]}, 'fields': []})
        core.atomic_json(verify_job / 'manifest.json', {'project_name': 'P12Tol', 'method': cm['method'], 'summary': {'roi_count': 1}})
        tiny_drift['verified'] = True
        core.atomic_json(verify_job / 'results.json', {'method': cm['method'], 'results': [tiny_drift]})
        with self.assertRaisesRegex(ValueError, 'E_EXCEL_PERCENT_MISMATCH'):
            excel_delivery.export_workbook(verify_job, output_dir=self.tmp / 'out_p12_tol')

    # ---------------- P1-3: Recovery blocks coordinated JSON tamper against real IMS & syncs CSV ----------------
    def test_p1_3_recovery_blocks_coordinated_json_tamper_against_real_ims_and_syncs_csv(self):
        iso_run, iso_out = self._isolate_real_run()
        manifest_path = iso_run / 'execution_manifest.json'
        fv_path = iso_run / 'field_jobs' / '2147e77b667d4cb9' / 'field' / 'field_verified.json'
        fv_orig_bytes = fv_path.read_bytes()

        # Coordinated JSON tamper while final IMS is untouched
        fv_obj = json.loads(fv_orig_bytes.decode('utf-8'))
        tot = float(fv_obj['results'][0]['total_um3'])
        fv_obj['results'][0]['stages']['engulfed']['volume_um3'] = 99.0
        fv_obj['results'][0]['engulfed_um3'] = 99.0
        fv_obj['results'][0]['percent'] = 99.0 / tot * 100.0
        core.atomic_json(fv_path, fv_obj)

        with self.assertRaisesRegex(completion_recovery.RecoveryError, 'E_RECOVERY_IMS_SURFACE_MISMATCH') as ctx:
            completion_recovery.ensure_complete({'run_dir': str(iso_run), 'manifest': str(manifest_path)})
        self.assertTrue(ctx.exception.repairable)

        # Restore healthy field_verified.json, then tamper aggregate results.json and ROI_results.csv
        fv_path.write_bytes(fv_orig_bytes)
        bad_agg = json.loads((iso_run / 'results.json').read_text(encoding='utf-8'))
        for r in bad_agg['results']:
            if r['row']['key'] == 'caa3987b4c912ca1808e/ROI002':
                r['engulfed_um3'] = 99.0
                r['percent'] = 36.253045549870805
        core.atomic_json(iso_run / 'results.json', bad_agg)
        (iso_run / 'ROI_results.csv').write_text('stale,header\n', encoding='utf-8-sig')
        (iso_run / 'mouse_summary.csv').write_text('stale,mouse\n', encoding='utf-8-sig')

        rec_stats, _, _ = completion_recovery.ensure_complete({'run_dir': str(iso_run), 'manifest': str(manifest_path)})
        self.assertTrue(rec_stats)

        with (iso_run / 'ROI_results.csv').open('r', encoding='utf-8-sig', newline='') as f:
            csv_rows = list(csv.DictReader(f))
        target_csv = next(r for r in csv_rows if r['mouse_id'] == 'F-1' and r['section_id'] == '3' and r['field_id'] == '2')
        self.assertAlmostEqual(float(target_csv['engulfed_um3']), 2.376293182373047, places=9)
        self.assertAlmostEqual(float(target_csv['percent']), 0.8701804543476516, places=9)

        with (iso_run / 'mouse_summary.csv').open('r', encoding='utf-8-sig', newline='') as f:
            mouse_rows = list(csv.DictReader(f))
        f1_mouse = next(r for r in mouse_rows if r['group'] == 'E2' and r['mouse_id'] == 'F-1')
        self.assertAlmostEqual(float(f1_mouse['mean_plaque_percent']), 0.7724325514080114, places=8)
        self.assertAlmostEqual(float(f1_mouse['volume_weighted_percent']), 0.6088366607009608, places=8)

        wb_files = list(iso_out.glob('*.xlsx'))
        self.assertTrue(wb_files)
        wb = openpyxl.load_workbook(wb_files[0], data_only=True, read_only=True)
        try:
            for row in wb['E2-F-1'].iter_rows(min_row=5, max_col=22, values_only=True):
                if row[0] == 'ROI' and str(row[3]) == '3' and str(row[4]) == '2':
                    self.assertAlmostEqual(float(row[13]), 2.376293182373047, places=6)
                    self.assertAlmostEqual(float(row[15]), 0.8701804543476516, places=6)
        finally:
            wb.close()

    # ---------------- P1-4: Direct Excel export rebuilds from verified fields on tampered aggregate ----------------
    def test_p1_4_direct_excel_export_rebuilds_from_verified_fields_on_tampered_aggregate(self):
        iso_run, _ = self._isolate_real_run()
        agg_path = iso_run / 'results.json'
        agg = json.loads(agg_path.read_text(encoding='utf-8'))
        for r in agg['results']:
            if r['row']['key'] == 'caa3987b4c912ca1808e/ROI002':
                r['cd68_um3'] = 999.0
                r['cd68_iba1_ratio'] = 999.0 / float(r['iba1_um3'])
        core.atomic_json(agg_path, agg)

        # Direct low-level exporter refuses contradictory aggregate JSON
        with self.assertRaisesRegex(ValueError, 'E_EXCEL_METRICS_MISMATCH'):
            excel_delivery.export_workbook(iso_run, output_dir=self.tmp / 'out_direct_bad')

        # API handlers validate/recover from verified per-field records BEFORE exporting
        job_total = self._run_export_job({'run': iso_run.name}, by_mouse=False)
        self.assertEqual(job_total['status'], 'done', job_total.get('error'))
        wb = openpyxl.load_workbook(job_total['result']['path'], data_only=True, read_only=True)
        try:
            for row in wb['全部ROI明细'].iter_rows(min_row=4, max_col=21, values_only=True):
                if str(row[1]) == 'F-1' and str(row[2]) == '3' and str(row[3]) == '2':
                    self.assertAlmostEqual(float(row[18]), 12.025293350219727, places=6)
                    self.assertAlmostEqual(float(row[20]), 0.06769143029468878, places=6)
        finally:
            wb.close()

        job_mouse = self._run_export_job({'run': iso_run.name}, by_mouse=True)
        self.assertEqual(job_mouse['status'], 'done', job_mouse.get('error'))
        f1_wb = next(Path(p) for p in job_mouse['result']['files'] if 'E2__F-1' in p)
        mwb = openpyxl.load_workbook(f1_wb, data_only=True, read_only=True)
        try:
            for row in mwb['全部ROI明细'].iter_rows(min_row=4, max_col=21, values_only=True):
                if str(row[1]) == 'F-1' and str(row[2]) == '3' and str(row[3]) == '2':
                    self.assertAlmostEqual(float(row[18]), 12.025293350219727, places=6)
                    self.assertAlmostEqual(float(row[20]), 0.06769143029468878, places=6)
        finally:
            mwb.close()

    # ---------------- P1-5: Same-source Excel export faults caught across all sheets/columns/units ----------------
    def test_p1_5_same_source_excel_fault_detected_across_all_sheets_and_cols(self):
        _, folder, _, ver = self._build_verified_complete_batch(fields_count=1)
        wb_path = Path(ver['workbook'])
        report_path = wb_path.parent / 'verification_report.json'
        res_rows = json.loads((folder / 'results.json').read_text(encoding='utf-8'))['results']
        res_map = {r['row']['key']: r for r in res_rows}

        def _mutate_both(mutator_fn):
            wb = openpyxl.load_workbook(wb_path)
            mutator_fn(wb)
            wb.save(wb_path)
            wb.close()
            shutil.copy2(wb_path, folder / wb_path.name)

        mutations = [
            lambda wb: wb['全部ROI明细'].__setitem__('G4', 3),
            lambda wb: wb['全部ROI明细'].__setitem__('U4', 0.99),
            lambda wb: wb['小鼠汇总'].__setitem__('I5', 0.99),
            lambda wb: wb['E2-F-1'].__setitem__('P7', 99.0),
            lambda wb: setattr(wb['E2-F-1']['P7'], 'number_format', '0.00%'),
        ]
        for mut in mutations:
            _mutate_both(mut)
            self.assertEqual(core.sha256(wb_path), core.sha256(folder / wb_path.name))
            self.assertFalse(completion_recovery._valid_excel_delivery(folder, wb_path, report_path, results=res_map))
            res = analysis_manager.start(skip_completed=False)
            self.assertTrue(res['reused_complete'])
            self.assertTrue(res['recovered_delivery'])
            self.assertTrue(completion_recovery._valid_excel_delivery(folder, wb_path, report_path, results=res_map))

    # ---------------- P1-6: Incremental skip blocks corrupt delivery IMS & forged field metrics ----------------
    def test_p1_6_incremental_skip_blocks_corrupt_delivery_ims_and_forged_field_metrics(self):
        project, folder, _, ver = self._build_verified_complete_batch(fields_count=1)
        delivered = Path(ver['readable_ims']['files'][0])
        master = Path(ver['fields'][0]['final_ims'])
        master_bytes = master.read_bytes()

        # Healthy control skips cleanly with skip_completed=True
        self.assertEqual(batch_runner.find_completed_paths(project), {str(Path(project['fields'][0]['path']).resolve())})

        # Case A: Corrupt ONLY delivered .ims while master .ims and Excel remain intact; change global Z
        delivered.write_bytes(b'corrupt-delivered-copy')
        with core.LOCK:
            mod = core.state()
            mod['z_policy']['range'] = [1, 4]
            core.commit(mod)
        with patch.object(batch_runner, 'worker', side_effect=AssertionError('Must not start worker')):
            with self.assertRaisesRegex(ValueError, 'E_SKIP_CONFLICT'):
                batch_runner.prepare_batch(skip_completed=True)

        rep = analysis_manager.repair_status(folder)
        self.assertEqual(rep.get('status'), 'needs_repair')
        self.assertTrue(rep.get('delivery_only'))

        # Repair delivery without Imaris -> quarantines conflict & restores skip eligibility
        with patch.object(analysis_manager.local_env, 'load_config', return_value={'imaris_install': ''}), \
             patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=False), \
             patch.object(batch_runner, 'worker', side_effect=AssertionError('Must not run worker')):
            repair_resp = analysis_manager.start(skip_completed=True, repair=True, run_id=folder.name)
        self.assertTrue(repair_resp['recovered_delivery'])
        self.assertEqual(delivered.read_bytes(), master_bytes)
        self.assertEqual(batch_runner.find_completed_paths(core.state()), {str(Path(project['fields'][0]['path']).resolve())})

        # Case B: Forge field_verified.json percent=99 while aggregate & Excel keep healthy values
        state = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
        fv_path = folder / 'field_jobs' / state['fields'][0]['id'] / 'field' / 'field_verified.json'
        fv = json.loads(fv_path.read_text(encoding='utf-8'))
        fv['results'][0]['percent'] = 99.0
        core.atomic_json(fv_path, fv)
        with patch.object(batch_runner, 'worker', side_effect=AssertionError('Must not start worker')):
            with self.assertRaisesRegex(ValueError, 'E_SKIP_CONFLICT'):
                batch_runner.prepare_batch(skip_completed=True)

    # ---------------- P2-2: Explicit verify_batch detects external corruption while status poll stays light ----------------
    def test_p2_2_explicit_verify_batch_while_status_poll_does_zero_deep_excel_checks(self):
        _, folder, _, ver = self._build_verified_complete_batch(fields_count=1)
        delivered = Path(ver['readable_ims']['files'][0])
        delivered.write_bytes(b'externally-corrupted-ims')

        with patch.object(completion_recovery, '_valid_excel_delivery', side_effect=AssertionError('Polling must not deep-verify Excel')):
            for _ in range(3):
                st = analysis_manager.status(folder.name)
                self.assertEqual(st['latest']['status'], 'complete')

        v_res = analysis_manager.verify_batch(folder.name)
        self.assertFalse(v_res['verified'])
        self.assertTrue(v_res['needs_repair'])
        self.assertTrue(v_res['repairable'])
        self.assertTrue(v_res['delivery_only'])

        st_after = analysis_manager.status(folder.name)
        self.assertEqual(st_after['latest']['status'], 'needs_repair')
        self.assertTrue(st_after['latest']['repairable'])
        self.assertTrue(st_after['latest']['delivery_only'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
