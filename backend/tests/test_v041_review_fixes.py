"""Regression tests for GPT 6.2 Astra v0.4.1 review findings (isolated sandboxes, no Imaris launch)."""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import analysis_manager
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


class V041ReviewFixesTests(unittest.TestCase):
    def setUp(self):
        short_base = Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'Temp'
        short_base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='m2_', dir=str(short_base))))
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
        analysis_manager.STOP_EVENT.clear()
        with analysis_manager.LOCK:
            self._orig_live = copy.deepcopy(analysis_manager.LIVE)
            analysis_manager.LIVE.clear()
            analysis_manager.LIVE['running'] = False
        with analysis_manager._HISTORY_CACHE_LOCK:
            analysis_manager._HISTORY_CACHE.clear()

    def tearDown(self):
        analysis_manager.STOP_EVENT.clear()
        with analysis_manager.LOCK:
            analysis_manager.LIVE.clear()
            analysis_manager.LIVE.update(self._orig_live)
        with analysis_manager._HISTORY_CACHE_LOCK:
            analysis_manager._HISTORY_CACHE.clear()

    def _build_two_field_project(self, group='E2', mouse='F-1'):
        method = core.default_state()['method']
        method['roles']['target']['channel'] = 1
        method['roles']['cell']['channel'] = 2
        method['roles']['compartment']['channel'] = 3
        method['confirmed'] = True
        fields = []
        for idx in (1, 2):
            src = self.sources / ('field_%d.ims' % idx)
            _make_minimal_ims(src, seed=idx)
            f = core.inspect_source(src, fingerprint=True)
            f['sample'] = {'group': group, 'mouse_id': mouse, 'section_id': '1', 'field_id': str(idx)}
            f['status'] = 'selected'
            f['rois'] = [{'id': 'ROI001', 'roi': [2, 10, 2, 10, 1, 4], 'decision': 'keep', 'z_confirmed': True}]
            fields.append(f)
        st = core.default_state()
        st['project_name'] = 'ReviewTest'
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

    def _build_verified_complete_batch(self, fields_count=2, output_dir=None):
        project = self._build_two_field_project()
        if fields_count == 1:
            project['fields'] = [project['fields'][0]]
            with core.LOCK:
                core.commit(project)
            project = core.state()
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
            final_ims.write_bytes(b'verified-ims-%d' % idx)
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

    # ---------------- P1-1: Real OIB + ND2 5-field batch isolated recovery ----------------
    def test_p1_1_real_run_isolated_copy_recovers_oib_and_nd2(self):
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
        if real_out is not None and real_out.is_dir():
            shutil.copytree(real_out, self.tmp / 'outputs' / out_name)

        old_prefix = str(ROOT)
        new_prefix = str(self.tmp)
        for jpath in iso_run.rglob('*.json'):
            obj = json.loads(jpath.read_text(encoding='utf-8'))
            core.atomic_json(jpath, _rewrite_paths_recursive(obj, old_prefix, new_prefix))

        # Recompute manifest hashes in the isolated copy because absolute paths changed inside manifests
        parent_manifest = iso_run / 'execution_manifest.json'
        for child_manifest in iso_run.glob('field_jobs/*/execution_manifest.json'):
            digest = core.sha256(child_manifest)
            for fv in child_manifest.parent.glob('*/field_verified.json'):
                fv_obj = json.loads(fv.read_text(encoding='utf-8'))
                fv_obj['manifest_sha256'] = digest
                core.atomic_json(fv, fv_obj)
        fv_sum_path = iso_run / 'final_verified.json'
        fv_sum = json.loads(fv_sum_path.read_text(encoding='utf-8'))
        fv_sum['manifest_sha256'] = core.sha256(parent_manifest)
        core.atomic_json(fv_sum_path, fv_sum)

        recovered_stats, recovered_delivery, linked = completion_recovery.ensure_complete({
            'run_dir': str(iso_run),
            'manifest': str(parent_manifest),
        })
        self.assertFalse(recovered_stats)
        self.assertFalse(recovered_delivery)
        self.assertEqual(linked, [])

        # Verify tampered native_roi still fails strictly even when status is reversed_verified
        first_child = next(iso_run.glob('field_jobs/*/execution_manifest.json'))
        cm = json.loads(first_child.read_text(encoding='utf-8'))
        cm['approved'][0]['native_roi'][4] = 999
        core.atomic_json(first_child, cm)
        with self.assertRaisesRegex(completion_recovery.RecoveryError, 'E_RECOVERY_CHILD_MISMATCH'):
            completion_recovery.ensure_complete({
                'run_dir': str(iso_run),
                'manifest': str(parent_manifest),
            })

    # ---------------- P1-2: Edits after started=True must NOT enter current batch ----------------
    def test_p1_2_post_start_edits_do_not_leak_into_active_batch(self):
        self._build_two_field_project()
        cfg = {'imaris_install': str(self.tmp / 'imaris'), 'temp': str(self.tmp / 'runtime' / 'temp'), 'python_modern': sys.executable}
        entered_prepare = threading.Event()
        release_prepare = threading.Event()
        real_prepare = batch_runner.prepare_batch

        def delayed_prepare(*args, **kwargs):
            entered_prepare.set()
            release_prepare.wait(timeout=5)
            return real_prepare(*args, **kwargs)

        def finish_immediately(manifest_path, *args, **kwargs):
            return {'complete': True}

        with patch.object(analysis_manager.local_env, 'load_config', return_value=cfg), \
             patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=True), \
             patch('engine.session_profile.profile_status', return_value={'calibrated': True}), \
             patch('engine.native_paths.ensure_alias', return_value={}), \
             patch.object(batch_runner, 'prepare_batch', side_effect=delayed_prepare), \
             patch.object(batch_runner, 'run', side_effect=finish_immediately):
            resp = analysis_manager.start(skip_completed=False)
            self.assertTrue(resp['started'])
            self.assertTrue(entered_prepare.wait(timeout=3))

            # User modifies ROI Xmin from 2 -> 3 AFTER receiving started=True
            with core.LOCK:
                live_s = core.state()
                live_s['fields'][0]['rois'][0]['roi'][0] = 3
                core.commit(live_s)
            release_prepare.set()
            analysis_manager.THREAD.join(timeout=5)

        manifests = list((self.data / 'runs').glob('*/execution_manifest.json'))
        self.assertEqual(len(manifests), 1)
        frozen_manifest = json.loads(manifests[0].read_text(encoding='utf-8'))
        first_row = next(r for r in frozen_manifest['approved'] if 'field_1.ims' in r['path'])
        self.assertEqual(first_row['roi'][0], 2)
        self.assertEqual(core.state()['fields'][0]['rois'][0]['roi'][0], 3)

    # ---------------- P1-4: Regrouping / mouse_id change refreshes attribution without Imaris ----------------
    def test_p1_4_regroup_reuses_segmentation_and_updates_mouse_summary(self):
        self._build_verified_complete_batch(fields_count=1)
        # Regroup from E2 / F-1 -> E3 / F-9
        with core.LOCK:
            s = core.state()
            s['fields'][0]['sample'].update(group='E3', mouse_id='F-9')
            core.commit(s)
        updated_project = core.state()

        # 1) Historical skip MUST NOT skip field after group/mouse change
        self.assertEqual(batch_runner.find_completed_paths(updated_project), set())

        # 2) New batch reuses verified .ims segmentation without calling worker/convert
        manifest_path = Path(batch_runner.prepare_batch(skip_completed=True))

        def reuse_verify(child, update_latest=False):
            job = Path(child).parent
            pending = next(job.glob('*/field_pending_verification.json'))
            rec = json.loads(pending.read_text(encoding='utf-8'))
            for r in rec['results']:
                r['verified'] = True
            core.atomic_json(pending.parent / 'field_verified.json', rec)
            core.atomic_json(job / 'results.json', {'method': updated_project['method'], 'results': rec['results']})
            core.atomic_json(job / 'final_verified.json', {
                'complete': True,
                'fields': [{'final_ims': rec['final_ims'], 'roi_count': len(rec['results'])}],
            })

        with patch.object(batch_runner, 'worker', side_effect=AssertionError('Should reuse verified IMS')) as w_mock, \
             patch.object(batch_runner, 'convert', side_effect=AssertionError('Should reuse converted IMS')), \
             patch.object(batch_runner, 'verify', side_effect=reuse_verify), \
             patch.object(batch_runner, 'set_keep_awake', return_value=True), \
             patch.object(resources, 'sample', return_value={'system_disk_free_gb': 100.0, 'output_disk_free_gb': 100.0, 'available_ram_gb': 16.0, 'imaris_ram_gb': 1.0, 'cache_gb': 0.1}), \
             patch.object(resources, 'cleanup', return_value={'removed': [], 'bytes': 0}):
            res = batch_runner.run(manifest_path, lambda _c: None, {}, export_excel=True)
            w_mock.assert_not_called()
        self.assertTrue(res['complete'])
        folder = manifest_path.parent
        mouse_csv = (folder / 'mouse_summary.csv').read_text(encoding='utf-8-sig')
        self.assertIn('E3,F-9', mouse_csv)
        self.assertNotIn('E2,F-1', mouse_csv)

    # ---------------- R-1: Corrupt historical batch_state.json does not crash status() ----------------
    def test_r1_corrupt_historical_batch_state_degrades_gracefully(self):
        self._build_verified_complete_batch(fields_count=1)
        bad_run = self.data / 'runs' / '20261122_000001_corrupt'
        bad_run.mkdir(parents=True, exist_ok=True)
        core.atomic_json(bad_run / 'execution_manifest.json', {'approved': [], 'method': {}})
        (bad_run / 'batch_state.json').write_text('{"status": "running"', encoding='utf-8')

        st = analysis_manager.status()
        by_id = {h['id']: h for h in st['history']}
        self.assertIn('20261122_000001_corrupt', by_id)
        self.assertEqual(by_id['20261122_000001_corrupt']['status'], 'needs_repair')

    # ---------------- R-2: Calling stop() while idle is a safe no-op ----------------
    def test_r2_idle_stop_does_not_write_stop_requested(self):
        run_dir = self.data / 'runs' / 'stale_run'
        run_dir.mkdir(parents=True, exist_ok=True)
        with analysis_manager.LOCK:
            analysis_manager.LIVE.clear()
            analysis_manager.LIVE.update(running=False, run_dir=str(run_dir))

        res = analysis_manager.stop()
        self.assertFalse(res['requested'])
        self.assertFalse(analysis_manager.STOP_EVENT.is_set())
        self.assertFalse((run_dir / 'STOP_REQUESTED').exists())

    # ---------------- R-3: Corrupt XLSX & truncated verification_report.json trigger rebuild ----------------
    def test_r3_corrupt_excel_delivery_rebuilds_on_recovery(self):
        _, folder, _, verification = self._build_verified_complete_batch(fields_count=1)
        wb_path = Path(verification['workbook'])
        report_path = wb_path.parent / 'verification_report.json'
        wb_path.write_bytes(b'not-a-valid-zip-file')
        report_path.write_text('{"verifiedRoiCount": 1', encoding='utf-8')

        res = analysis_manager.start(skip_completed=False)
        self.assertTrue(res['reused_complete'])
        self.assertTrue(res['recovered_delivery'])
        results_rows = json.loads((folder / 'results.json').read_text(encoding='utf-8'))['results']
        results_map = {r['row']['key']: r for r in results_rows}
        self.assertTrue(completion_recovery._valid_excel_delivery(folder, wb_path, report_path, results=results_map))

    # ---------------- R-4: Incremental restart matches unchanged project ----------------
    def test_r4_incremental_restart_matches_unchanged_project(self):
        project = self._build_two_field_project()
        f1 = project['fields'][0]
        # Mark field 1 as historically completed
        old_run = self.data / 'runs' / '20261120_100000_old'
        old_job = old_run / 'field_jobs' / 'f1'
        (old_job / 'field').mkdir(parents=True, exist_ok=True)
        final_ims = old_job / 'field' / 'f1_res.ims'
        final_ims.write_bytes(b'old-ims')
        old_row = {
            'path': f1['path'],
            'source_sha256': f1['source_sha256'],
            'candidate_id': 'ROI001',
            'roi': [2, 10, 2, 10, 1, 4],
            **f1['sample'],
        }
        old_res = {
            'row': old_row, 'verified': True, 'engulfed_um3': 10.0, 'total_um3': 100.0, 'percent': 10.0, 'valid': True,
            'stages': {'cell': {'volume_um3': 200.0}, 'compartment': {'volume_um3': 50.0}, 'engulfed': {'volume_um3': 10.0}, 'total': {'volume_um3': 100.0}},
        }
        core.atomic_json(old_run / 'execution_manifest.json', {'method': project['method'], 'approved': []})
        core.atomic_json(old_job / 'results.json', {'results': [old_res]})
        core.atomic_json(old_job / 'field' / 'field_verified.json', {
            'saved_parameters_verified': True,
            'raw_channels_unchanged': True,
            'final_ims': str(final_ims),
            'final_sha256': core.sha256(final_ims),
            'results': [old_res],
        })

        manifest_path = Path(batch_runner.prepare_batch(skip_completed=True))
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        self.assertEqual(len(manifest['approved']), 1)
        self.assertEqual(len(manifest['skipped_completed']), 1)
        self.assertTrue(analysis_manager.manifest_matches_eligible(project, manifest_path, allow_skipped=True))
        self.assertFalse(analysis_manager.manifest_matches_eligible(project, manifest_path, allow_skipped=False))
        self.assertTrue(analysis_manager.status()['matches_current_selection'])

        # Complete this incremental batch and confirm skip_completed=True reuses it while skip_completed=False starts a full batch
        run_dir = manifest_path.parent
        state = json.loads((run_dir / 'batch_state.json').read_text(encoding='utf-8'))
        row2 = manifest['approved'][0]
        f2_item = state['fields'][0]
        job2 = run_dir / 'field_jobs' / f2_item['id']
        (job2 / 'field').mkdir(parents=True)
        child2 = job2 / 'execution_manifest.json'
        c_row2 = copy.deepcopy(row2)
        c_row2.update(native_roi=list(c_row2['roi']), native_mapping_status='same_verified', converted_source=f2_item['source'], converted_sha256=c_row2['source_sha256'], native_metadata={'id': 'field', 'channels': ['C1', 'C2', 'C3', 'C4']})
        core.atomic_json(child2, {**manifest, 'approved': [c_row2]})
        final2 = job2 / 'field' / 'f2_res.ims'
        final2.write_bytes(b'f2-ims')
        res2 = {'row': c_row2, 'verified': True, 'engulfed_um3': 10.0, 'total_um3': 100.0, 'percent': 10.0, 'valid': True, 'flags': [], 'stages': {'cell': {'volume_um3': 200.0}, 'compartment': {'volume_um3': 50.0}, 'engulfed': {'volume_um3': 10.0}, 'total': {'volume_um3': 100.0}}}
        core.atomic_json(job2 / 'results.json', {'method': manifest['method'], 'results': [res2]})
        core.atomic_json(job2 / 'field' / 'field_verified.json', {
            'manifest_sha256': core.sha256(child2), 'final_ims': str(final2), 'final_sha256': core.sha256(final2),
            'raw_channels_unchanged': True, 'saved_parameters_verified': True, 'results': [res2],
        })
        core.atomic_json(job2 / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': str(final2), 'roi_count': 1}]})
        f2_item['status'] = 'complete'
        state['status'] = 'complete'
        core.atomic_json(run_dir / 'batch_state.json', state)
        core.atomic_json(run_dir / 'results.json', {'method': manifest['method'], 'results': [res2]})
        fv = {
            'complete': True, 'roi_count': 1, 'field_count': 1,
            'manifest_sha256': core.sha256(manifest_path),
            'fields': [{'final_ims': str(final2), 'roi_count': 1}],
        }
        core.atomic_json(run_dir / 'final_verified.json', fv)
        core.atomic_json(self.data / 'latest_analysis.json', {'run_dir': str(run_dir), 'manifest': str(manifest_path), 'status': 'complete', 'verification': fv})

        reused = analysis_manager.start(skip_completed=True)
        self.assertTrue(reused['reused_complete'])
        with patch.object(analysis_manager.local_env, 'load_config', return_value={'imaris_install': ''}), \
             patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=False):
            with self.assertRaisesRegex(ValueError, 'Imaris'):
                analysis_manager.start(skip_completed=False)

    # ---------------- R-6: Single-field main IMS corruption -> per-field repair + delivery rebuild ----------------
    def test_r6_per_field_repair_rebuilds_only_damaged_field_and_deliverables(self):
        _, folder, manifest_path, verification = self._build_verified_complete_batch(fields_count=2)
        state = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
        damaged_item = state['fields'][0]
        intact_item = state['fields'][1]
        damaged_ims = Path(verification['fields'][0]['final_ims'])
        damaged_ims.write_bytes(b'corrupted-ims-bytes')

        # 1) Normal start flags repairable single-field damage
        with self.assertRaisesRegex(ValueError, '需要修复'):
            analysis_manager.start(skip_completed=False)
        rep = analysis_manager.repair_status(folder)
        self.assertEqual(rep['status'], 'needs_repair')
        self.assertTrue(rep['repairable'])
        self.assertEqual([d['id'] for d in rep['damaged_fields']], [damaged_item['id']])

        # 2) Repair start re-runs ONLY damaged_item and leaves intact_item untouched
        ran_fields = []
        cfg = {'imaris_install': str(self.tmp / 'imaris'), 'temp': str(self.tmp / 'runtime' / 'temp'), 'python_modern': sys.executable}

        def fake_convert(field, **_kw):
            return {
                'z_order': 'same_verified',
                'converted': field['path'],
                'converted_sha256': field['source_sha256'],
                'native_metadata': {'id': 'field', 'channels': ['C1', 'C2', 'C3', 'C4']},
            }

        def fake_worker(mode, child, parent, st, live, **_kw):
            if mode == 'run':
                ran_fields.append(Path(child).parent.name)

        def fake_verify(child, update_latest=False):
            job = Path(child).parent
            if job.name != damaged_item['id']:
                return
            m = json.loads(Path(child).read_text(encoding='utf-8'))
            row = m['approved'][0]
            new_ims = job / 'field' / 'repaired_1.ims'
            new_ims.parent.mkdir(parents=True, exist_ok=True)
            new_ims.write_bytes(b'repaired-ims-bytes-ok')
            res_entry = {
                'row': row, 'verified': True, 'engulfed_um3': 25.0, 'total_um3': 100.0,
                'percent': 25.0, 'cd68_um3': 50.0, 'iba1_um3': 200.0, 'cd68_iba1_ratio': 0.25,
                'valid': True, 'flags': [], 'stages': {'cell': {'volume_um3': 200.0}, 'compartment': {'volume_um3': 50.0}, 'engulfed': {'volume_um3': 25.0}, 'total': {'volume_um3': 100.0}},
            }
            core.atomic_json(job / 'results.json', {'method': m['method'], 'results': [res_entry]})
            core.atomic_json(job / 'field' / 'field_verified.json', {
                'manifest_sha256': core.sha256(child),
                'final_ims': str(new_ims),
                'final_sha256': core.sha256(new_ims),
                'raw_channels_unchanged': True,
                'saved_parameters_verified': True,
                'results': [res_entry],
            })
            core.atomic_json(job / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': str(new_ims), 'roi_count': 1}]})

        with patch.object(analysis_manager.local_env, 'load_config', return_value=cfg), \
             patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=True), \
             patch('engine.session_profile.profile_status', return_value={'calibrated': True}), \
             patch('engine.native_paths.ensure_alias', return_value={}), \
             patch.object(analysis_manager, 'ensure_native_session', return_value=None), \
             patch.object(batch_runner, 'convert', side_effect=fake_convert), \
             patch.object(batch_runner, 'worker', side_effect=fake_worker), \
             patch.object(batch_runner, 'verify', side_effect=fake_verify), \
             patch.object(batch_runner, 'set_keep_awake', return_value=True), \
             patch.object(resources, 'sample', return_value={'system_disk_free_gb': 100.0, 'output_disk_free_gb': 100.0, 'available_ram_gb': 16.0, 'imaris_ram_gb': 1.0, 'cache_gb': 0.1}), \
             patch.object(resources, 'cleanup', return_value={'removed': [], 'bytes': 0}):
            resp = analysis_manager.start(skip_completed=False, repair=True)
            self.assertTrue(resp['started'])
            analysis_manager.THREAD.join(timeout=10)

        self.assertEqual(ran_fields, [damaged_item['id']])
        self.assertNotIn(intact_item['id'], ran_fields)
        self.assertFalse((folder / 'repair_state.json').exists())
        delivered = Path(verification['readable_ims']['files'][0])
        self.assertEqual(delivered.read_bytes(), b'repaired-ims-bytes-ok')
        self.assertEqual(json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))['status'], 'complete')

    # ---------------- R-7: Custom output_dir discovery and resume ----------------
    def test_r7_custom_output_dir_history_and_resume(self):
        project = self._build_two_field_project()
        custom_out = self.tmp / 'work' / 'exp_batch'
        custom_out.mkdir(parents=True)
        manifest_path = Path(batch_runner.prepare_batch(output_dir=custom_out, project_snapshot=project))
        batch_folder = manifest_path.parent
        state = json.loads((batch_folder / 'batch_state.json').read_text(encoding='utf-8'))

        # Simulate field 1 complete, field 2 stopped
        f1_item = state['fields'][0]
        f1_job = batch_folder / 'field_jobs' / f1_item['id']
        (f1_job / 'field').mkdir(parents=True)
        child1 = f1_job / 'execution_manifest.json'
        m_obj = json.loads(manifest_path.read_text(encoding='utf-8'))
        row1 = copy.deepcopy(next(r for r in m_obj['approved'] if r['path'] == f1_item['source']))
        row1.update(native_roi=list(row1['roi']), native_mapping_status='same_verified', converted_source=f1_item['source'], converted_sha256=row1['source_sha256'], native_metadata={'id': 'field', 'channels': ['C1', 'C2', 'C3', 'C4']})
        core.atomic_json(child1, {**m_obj, 'approved': [row1]})
        final1 = f1_job / 'field' / 'ok1.ims'
        final1.write_bytes(b'ok1')
        res1 = {'row': row1, 'verified': True, 'engulfed_um3': 10.0, 'total_um3': 100.0, 'percent': 10.0, 'valid': True, 'flags': [], 'stages': {'cell': {'volume_um3': 200.0}, 'compartment': {'volume_um3': 50.0}, 'engulfed': {'volume_um3': 10.0}, 'total': {'volume_um3': 100.0}}}
        core.atomic_json(f1_job / 'results.json', {'method': m_obj['method'], 'results': [res1]})
        core.atomic_json(f1_job / 'field' / 'field_verified.json', {
            'manifest_sha256': core.sha256(child1), 'final_ims': str(final1), 'final_sha256': core.sha256(final1),
            'raw_channels_unchanged': True, 'saved_parameters_verified': True, 'results': [res1],
        })
        core.atomic_json(f1_job / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': str(final1), 'roi_count': 1}]})
        f1_item['status'] = 'complete'
        f1_item['manifest'] = str(child1)
        state['fields'][1]['status'] = 'stopped'
        state['status'] = 'stopped'
        core.atomic_json(batch_folder / 'batch_state.json', state)

        # Custom batch appears in history & resolves by id
        st = analysis_manager.status()
        custom_hist = [h for h in st['history'] if h.get('custom')]
        self.assertEqual(len(custom_hist), 1)
        self.assertEqual(analysis_manager.resolve_run(custom_hist[0]['id']), batch_folder.resolve())

        # Restarting with same output_dir resumes field 2 cleanly without failing "empty dir"
        ran_fields = []
        cfg = {'imaris_install': str(self.tmp / 'imaris'), 'temp': str(self.tmp / 'runtime' / 'temp'), 'python_modern': sys.executable}

        def fake_convert(field, **_kw):
            return {'z_order': 'same_verified', 'converted': field['path'], 'converted_sha256': field['source_sha256'], 'native_metadata': {'id': 'field', 'channels': ['C1', 'C2', 'C3', 'C4']}}

        def fake_worker(mode, child, *_args, **_kw):
            if mode == 'run':
                ran_fields.append(Path(child).parent.name)

        def fake_verify(child, update_latest=False):
            job = Path(child).parent
            if job.name != state['fields'][1]['id']:
                return
            m = json.loads(Path(child).read_text(encoding='utf-8'))
            row = m['approved'][0]
            new_ims = job / 'field' / 'ok2.ims'
            new_ims.parent.mkdir(parents=True, exist_ok=True)
            new_ims.write_bytes(b'ok2')
            res = {'row': row, 'verified': True, 'engulfed_um3': 20.0, 'total_um3': 100.0, 'percent': 20.0, 'valid': True, 'flags': [], 'stages': {'cell': {'volume_um3': 200.0}, 'compartment': {'volume_um3': 50.0}, 'engulfed': {'volume_um3': 20.0}, 'total': {'volume_um3': 100.0}}}
            core.atomic_json(job / 'results.json', {'method': m['method'], 'results': [res]})
            core.atomic_json(job / 'field' / 'field_verified.json', {'manifest_sha256': core.sha256(child), 'final_ims': str(new_ims), 'final_sha256': core.sha256(new_ims), 'raw_channels_unchanged': True, 'saved_parameters_verified': True, 'results': [res]})
            core.atomic_json(job / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': str(new_ims), 'roi_count': 1}]})

        with patch.object(analysis_manager.local_env, 'load_config', return_value=cfg), \
             patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=True), \
             patch('engine.session_profile.profile_status', return_value={'calibrated': True}), \
             patch('engine.native_paths.ensure_alias', return_value={}), \
             patch.object(analysis_manager, 'ensure_native_session', return_value=None), \
             patch.object(batch_runner, 'convert', side_effect=fake_convert), \
             patch.object(batch_runner, 'worker', side_effect=fake_worker), \
             patch.object(batch_runner, 'verify', side_effect=fake_verify), \
             patch.object(batch_runner, 'set_keep_awake', return_value=True), \
             patch.object(resources, 'sample', return_value={'system_disk_free_gb': 100.0, 'output_disk_free_gb': 100.0, 'available_ram_gb': 16.0, 'imaris_ram_gb': 1.0, 'cache_gb': 0.1}), \
             patch.object(resources, 'cleanup', return_value={'removed': [], 'bytes': 0}):
            resp = analysis_manager.start(output_dir=str(custom_out))
            self.assertTrue(resp['started'])
            analysis_manager.THREAD.join(timeout=10)

        state_after = json.loads((batch_folder / 'batch_state.json').read_text(encoding='utf-8'))
        self.assertEqual(state_after.get('status'), 'complete', state_after.get('error'))
        self.assertEqual(ran_fields, [state['fields'][1]['id']])
        self.assertTrue((batch_folder / 'delivery' / 'verification_report.json').is_file())

        # Unchanged selection reuses completed custom batch cleanly
        reused = analysis_manager.start(output_dir=str(custom_out))
        self.assertTrue(reused['reused_complete'])

        # Changed selection refuses to overwrite custom batch
        with core.LOCK:
            mod = core.state()
            mod['fields'][0]['rois'][0]['roi'][0] = 3
            core.commit(mod)
        with self.assertRaisesRegex(ValueError, '已有不同选区的批次记录'):
            analysis_manager.start(output_dir=str(custom_out))

    # ---------------- E-1: xt_worker applies refreshed coordinates from --check-only ----------------
    def test_e1_xt_worker_applies_refreshed_coordinates(self):
        fake_imaris_lib = types.SimpleNamespace()
        fake_imaris = types.SimpleNamespace()
        cfg = {'temp': str(self.tmp / 'runtime' / 'temp'), 'imaris_install': str(self.tmp), 'python_modern': sys.executable}
        with patch.dict(os.environ), \
             patch.dict(sys.modules, {'ImarisLib': fake_imaris_lib, 'Imaris': fake_imaris}), \
             patch('engine.local_env.ROOT', self.tmp), \
             patch('engine.native_paths.ROOT', self.tmp), \
             patch('engine.native_paths.RECORD', self.tmp / 'runtime' / 'native_alias.json'), \
             patch('engine.native_paths.native', side_effect=str), \
             patch('engine.local_env.load_config', return_value=cfg), \
             patch('engine.local_env.is_valid_imaris_install', return_value=True):
            import importlib
            sys.modules.pop('engine.xt_worker', None)
            xt_worker = importlib.import_module('engine.xt_worker')
            session = {'pid': 123, 'hwnd': 10, 'edit': [100, 200], 'unify': [150, 250], 'client_size': [1920, 1080], 'buttons_verified': True}
            with patch.object(xt_worker, 'ROOT', self.tmp):
                prof = xt_worker.ROOT / 'runtime/native_profile/profile.json'
                prof.parent.mkdir(parents=True, exist_ok=True)
                prof.write_text('{}', encoding='utf-8')
                clicks = []
                app_mock = types.SimpleNamespace(SetSurpassSelection=lambda _s: None, GetCurrentFileName=lambda: 'f.ims')
                surf_counts = iter([2, 1])
                surf_mock = types.SimpleNamespace(
                    GetNumberOfSurfaces=lambda: next(surf_counts),
                    SetSelectedIndices=lambda _idx: None,
                    GetSelectedIndices=lambda: [0, 1],
                    GetName=lambda: 'S',
                )
                guard_proc = subprocess.CompletedProcess(
                    ['py'], 0,
                    stdout=json.dumps({'edit': [112, 205], 'unify': [164, 255], 'client_size': [1920, 1080]}).encode('utf-8'),
                    stderr=b'warning ignored',
                )
                with patch.object(xt_worker.subprocess, 'run', return_value=guard_proc), \
                     patch.object(xt_worker, 'click', side_effect=lambda _sess, pt: clicks.append(list(pt))), \
                     patch.object(xt_worker, 'event', return_value=None):
                    xt_worker.unify(app_mock, surf_mock, self.tmp, session)
                self.assertEqual(clicks, [[112, 205], [164, 255]])

    # ---------------- E-2: Package import of engine.native_paths outside engine/ ----------------
    def test_e2_native_paths_package_import_works_without_engine_on_sys_path(self):
        code = (
            'import os; '
            'from pathlib import Path; '
            'from engine import native_paths, output_route; '
            'output_route.WORK = Path(os.environ["TEST_WORK"]); '
            'batch = os.environ["TEST_BATCH"]; '
            'p = os.environ["TEST_FILE"]; '
            'os.environ["MOAB2_RUN_OUTPUT"] = batch; '
            'print(native_paths.native(p))'
        )
        batch = self.tmp / 'work' / 'custom1' / 'batch'
        batch.mkdir(parents=True, exist_ok=True)
        target_f = batch / 'field_jobs' / 'a.ims'
        target_f.parent.mkdir(parents=True, exist_ok=True)
        target_f.write_bytes(b'x')
        env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
        env.update(TEST_WORK=str(self.tmp / 'work'), TEST_BATCH=str(batch), TEST_FILE=str(target_f))
        res = subprocess.run([sys.executable, '-c', code], cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', 'replace'))
        self.assertEqual(Path(res.stdout.decode('utf-8').strip()).resolve(), target_f.resolve())

    # ---------------- E-3: verify_run deduplicates hashes + detects middle Z mutation + history cache ----------------
    def test_e3_verify_run_dedup_and_history_cache(self):
        src = self.tmp / 'src.ims'
        _make_minimal_ims(src, shape_zyx=(4, 16, 16), seed=7)
        final = self.tmp / 'final.ims'
        shutil.copy2(src, final)
        src_hash = core.sha256(src)
        run_dir = self.data / 'runs' / '20261122_120000_verify'
        job_dir = run_dir / 'field_jobs' / 'f1'
        field_dir = job_dir / 'field'
        field_dir.mkdir(parents=True)
        method = copy.deepcopy(core.default_state()['method'])
        method['roles']['target']['channel'] = 1
        method['roles']['cell']['channel'] = 2
        method['roles']['compartment']['channel'] = 3
        rows = []
        res_list = []
        surfaces = []
        for idx in (1, 2):
            cid = 'ROI00%d' % idx
            stem = 'MR_' + cid
            comp_ch = 4 + 2 * (idx - 1) + 1
            eng_ch = 4 + 2 * (idx - 1) + 2
            row = {
                'key': 'f1/%s' % cid, 'image': 'src.ims', 'path': str(src),
                'group': 'WT', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '1',
                'candidate_id': cid, 'roi': [1, 8, 1, 8, 1, 4],
                'native_roi': [1, 8, 1, 8, 1, 4], 'size_xyz': [16, 16, 4],
                'converted_source': str(src), 'converted_sha256': src_hash,
                'native_metadata': {'id': 'field', 'channels': ['C0', 'C1', 'C2', 'C3']},
            }
            rows.append(row)
            res_list.append({
                'row': row, 'engulfed_um3': 2.0, 'total_um3': 10.0, 'percent': 20.0, 'valid': True,
                'names': {
                    'cell': stem + '_cell', 'compartment': stem + '_compartment',
                    'engulfed': stem + '_engulfed', 'total': stem + '_total',
                },
                'stages': {
                    'cell': {'source_channel': 2, 'threshold': 1200.0, 'smooth_um': 0.2, 'objects': 1, 'volume_um3': 50.0},
                    'compartment': {'source_channel': comp_ch, 'threshold': 1881.0, 'smooth_um': 0.2, 'objects': 1, 'volume_um3': 10.0},
                    'engulfed': {'source_channel': eng_ch, 'threshold': 1481.0, 'smooth_um': 0.2, 'objects': 1, 'volume_um3': 2.0},
                    'total': {'source_channel': 1, 'threshold': 1481.0, 'smooth_um': 0.2, 'objects': 1, 'volume_um3': 10.0},
                },
            })
            surfaces.extend([
                {'name': stem + '_cell', 'id': idx * 10 + 1, 'hdf5_group': 'MegaSurfaces%d' % ((idx - 1) * 4 + 0), 'parameters_available': True, 'roi_enabled': True, 'rois': [{'active': True, 'roi_gui_xyz_inclusive': [1, 8, 1, 8, 1, 4]}], 'source_channel_1based': 2, 'automatic_threshold': False, 'background_subtraction': False, 'split_touching_objects': False, 'threshold_upper_enabled': False, 'threshold_lower_enabled': True, 'stored_manual_threshold': 1200.0, 'smooth_um': 0.2, 'smooth_enabled': True, 'objects': 1, 'saved_volume_sum': 50.0},
                {'name': stem + '_compartment', 'id': idx * 10 + 2, 'hdf5_group': 'MegaSurfaces%d' % ((idx - 1) * 4 + 1), 'parameters_available': True, 'roi_enabled': True, 'rois': [{'active': True, 'roi_gui_xyz_inclusive': [1, 8, 1, 8, 1, 4]}], 'source_channel_1based': comp_ch, 'automatic_threshold': False, 'background_subtraction': False, 'split_touching_objects': False, 'threshold_upper_enabled': False, 'threshold_lower_enabled': True, 'stored_manual_threshold': 1881.0, 'smooth_um': 0.2, 'smooth_enabled': True, 'objects': 1, 'saved_volume_sum': 10.0},
                {'name': stem + '_engulfed', 'id': idx * 10 + 3, 'hdf5_group': 'MegaSurfaces%d' % ((idx - 1) * 4 + 2), 'parameters_available': True, 'roi_enabled': True, 'rois': [{'active': True, 'roi_gui_xyz_inclusive': [1, 8, 1, 8, 1, 4]}], 'source_channel_1based': eng_ch, 'automatic_threshold': False, 'background_subtraction': False, 'split_touching_objects': False, 'threshold_upper_enabled': False, 'threshold_lower_enabled': True, 'stored_manual_threshold': 1481.0, 'smooth_um': 0.2, 'smooth_enabled': True, 'objects': 1, 'saved_volume_sum': 2.0},
                {'name': stem + '_total', 'id': idx * 10 + 4, 'hdf5_group': 'MegaSurfaces%d' % ((idx - 1) * 4 + 3), 'parameters_available': True, 'roi_enabled': True, 'rois': [{'active': True, 'roi_gui_xyz_inclusive': [1, 8, 1, 8, 1, 4]}], 'source_channel_1based': 1, 'automatic_threshold': False, 'background_subtraction': False, 'split_touching_objects': False, 'threshold_upper_enabled': False, 'threshold_lower_enabled': True, 'stored_manual_threshold': 1481.0, 'smooth_um': 0.2, 'smooth_enabled': True, 'objects': 1, 'saved_volume_sum': 10.0},
            ])
        manifest_path = job_dir / 'execution_manifest.json'
        core.atomic_json(manifest_path, {'method': method, 'approved': rows, 'summary': {'roi_count': 2, 'field_count': 1, 'pending_rois': 0}})
        core.atomic_json(field_dir / 'field_pending_verification.json', {
            'manifest_sha256': core.sha256(manifest_path), 'final_ims': str(final), 'results': res_list,
        })

        sha_calls = []
        orig_sha = core.sha256

        def count_sha(p):
            sha_calls.append(Path(p).resolve())
            return orig_sha(p)

        with patch.object(verify_run, 'read_surfaces', return_value=surfaces), \
             patch.object(core, 'sha256', side_effect=count_sha):
            out = verify_run.verify(manifest_path, update_latest=False)
        self.assertTrue(out['complete'])
        # Only 1 sha256 on src.ims across 2 ROIs!
        self.assertEqual(sha_calls.count(src.resolve()), 1)

        # Mutate 1 voxel in middle Z slice (Z=2) and ensure slice comparison catches it
        with h5py.File(final, 'r+') as f:
            ds = f['DataSet/ResolutionLevel 0/TimePoint 0/Channel 0/Data']
            ds[2, 5, 5] = int(ds[2, 5, 5]) ^ 1
        with patch.object(verify_run, 'read_surfaces', return_value=surfaces):
            with self.assertRaisesRegex(ValueError, 'E_VERIFY_RAW_CHANNEL'):
                verify_run.verify(manifest_path, update_latest=False)

        # History cache check
        core.atomic_json(run_dir / 'execution_manifest.json', {'approved': [], 'method': method})
        core.atomic_json(run_dir / 'batch_state.json', {'status': 'complete', 'fields': []})
        analysis_manager.status()
        with patch.object(analysis_manager, '_inspect_run_status', side_effect=AssertionError('Expected history cache hit')):
            st2 = analysis_manager.status()
        self.assertEqual(st2['history'][0]['id'], '20261122_120000_verify')


if __name__ == '__main__':
    unittest.main(verbosity=2)
