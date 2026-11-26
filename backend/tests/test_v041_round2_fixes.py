import copy
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np
import openpyxl

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import analysis_manager
import batch_runner
import completion_recovery
import core
import excel_delivery
import resources
from engine import output_route, verify_run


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


class V041Round2FixesTests(unittest.TestCase):
    def setUp(self):
        short_base = Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'Temp'
        short_base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='m2r2_', dir=str(short_base))))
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

    def _build_project(self, fields_count=2, group='E2', mouse='F-1'):
        method = core.default_state()['method']
        method['roles']['target']['channel'] = 1
        method['roles']['cell']['channel'] = 2
        method['roles']['compartment']['channel'] = 3
        method['confirmed'] = True
        fields = []
        for idx in range(1, fields_count + 1):
            src = self.sources / ('field_%d.ims' % idx)
            _make_minimal_ims(src, seed=idx + 10)
            f = core.inspect_source(src, fingerprint=True)
            f['sample'] = {'group': group, 'mouse_id': mouse, 'section_id': '1', 'field_id': str(idx)}
            f['status'] = 'selected'
            f['rois'] = [{'id': 'ROI001', 'roi': [2, 10, 2, 10, 1, 4], 'decision': 'keep', 'z_confirmed': True}]
            fields.append(f)
        st = core.default_state()
        st['project_name'] = 'Round2Test'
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

    def _build_verified_complete_batch(self, fields_count=2, output_dir=None, run_name=None, group='E2', mouse='F-1'):
        project = self._build_project(fields_count=fields_count, group=group, mouse=mouse)
        manifest_path = Path(batch_runner.prepare_batch(skip_completed=False, output_dir=output_dir))
        folder = manifest_path.parent
        if run_name and output_dir is None:
            renamed = folder.parent / run_name
            shutil.move(str(folder), str(renamed))
            folder = renamed
            manifest_path = folder / 'execution_manifest.json'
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
            _make_minimal_ims(final_ims, seed=idx + 100)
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

    # ---------------- P1-A: Stage metrics cross-check in verify_run & completion_recovery ----------------
    def test_p1_a_stage_metric_cross_check_verify_and_recovery(self):
        src = self.tmp / 'src_p1a.ims'
        _make_minimal_ims(src, shape_zyx=(4, 16, 16), seed=21)
        final = self.tmp / 'final_p1a.ims'
        shutil.copy2(src, final)
        src_hash = core.sha256(src)
        run_dir = self.data / 'runs' / '20261122_120001_p1a'
        job_dir = run_dir / 'field_jobs' / 'f1'
        field_dir = job_dir / 'field'
        field_dir.mkdir(parents=True)
        method = copy.deepcopy(core.default_state()['method'])
        method['roles']['target']['channel'] = 1
        method['roles']['cell']['channel'] = 2
        method['roles']['compartment']['channel'] = 3
        row = {
            'key': 'f1/ROI001', 'image': 'src_p1a.ims', 'path': str(src),
            'group': 'E2', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '1',
            'candidate_id': 'ROI001', 'roi': [1, 8, 1, 8, 1, 4],
            'native_roi': [1, 8, 1, 8, 1, 4], 'size_xyz': [16, 16, 4],
            'converted_source': str(src), 'converted_sha256': src_hash,
            'native_metadata': {'id': 'field', 'channels': ['C0', 'C1', 'C2', 'C3']},
        }
        surfaces = [
            {'name': 'MR_ROI001_cell', 'id': 1, 'hdf5_group': 'MegaSurfaces0', 'parameters_available': True, 'roi_enabled': True, 'rois': [{'active': True, 'roi_gui_xyz_inclusive': [1, 8, 1, 8, 1, 4]}], 'source_channel_1based': 2, 'automatic_threshold': False, 'background_subtraction': False, 'split_touching_objects': False, 'threshold_upper_enabled': False, 'threshold_lower_enabled': True, 'stored_manual_threshold': 1200.0, 'smooth_um': 0.2, 'smooth_enabled': True, 'objects': 1, 'saved_volume_sum': 50.0},
            {'name': 'MR_ROI001_compartment', 'id': 2, 'hdf5_group': 'MegaSurfaces1', 'parameters_available': True, 'roi_enabled': True, 'rois': [{'active': True, 'roi_gui_xyz_inclusive': [1, 8, 1, 8, 1, 4]}], 'source_channel_1based': 5, 'automatic_threshold': False, 'background_subtraction': False, 'split_touching_objects': False, 'threshold_upper_enabled': False, 'threshold_lower_enabled': True, 'stored_manual_threshold': 1881.0, 'smooth_um': 0.2, 'smooth_enabled': True, 'objects': 1, 'saved_volume_sum': 10.0},
            {'name': 'MR_ROI001_engulfed', 'id': 3, 'hdf5_group': 'MegaSurfaces2', 'parameters_available': True, 'roi_enabled': True, 'rois': [{'active': True, 'roi_gui_xyz_inclusive': [1, 8, 1, 8, 1, 4]}], 'source_channel_1based': 6, 'automatic_threshold': False, 'background_subtraction': False, 'split_touching_objects': False, 'threshold_upper_enabled': False, 'threshold_lower_enabled': True, 'stored_manual_threshold': 1481.0, 'smooth_um': 0.2, 'smooth_enabled': True, 'objects': 1, 'saved_volume_sum': 2.0},
            {'name': 'MR_ROI001_total', 'id': 4, 'hdf5_group': 'MegaSurfaces3', 'parameters_available': True, 'roi_enabled': True, 'rois': [{'active': True, 'roi_gui_xyz_inclusive': [1, 8, 1, 8, 1, 4]}], 'source_channel_1based': 1, 'automatic_threshold': False, 'background_subtraction': False, 'split_touching_objects': False, 'threshold_upper_enabled': False, 'threshold_lower_enabled': True, 'stored_manual_threshold': 1481.0, 'smooth_um': 0.2, 'smooth_enabled': True, 'objects': 1, 'saved_volume_sum': 10.0},
        ]
        child = job_dir / 'execution_manifest.json'
        core.atomic_json(child, {'method': method, 'approved': [row], 'summary': {'roi_count': 1, 'field_count': 1, 'pending_rois': 0}})

        def _write_pending(override_result):
            base = {
                'row': row, 'engulfed_um3': 2.0, 'total_um3': 10.0, 'percent': 20.0,
                'cd68_um3': 10.0, 'iba1_um3': 50.0, 'cd68_iba1_ratio': 0.2, 'valid': True,
                'names': {
                    'cell': 'MR_ROI001_cell', 'compartment': 'MR_ROI001_compartment',
                    'engulfed': 'MR_ROI001_engulfed', 'total': 'MR_ROI001_total',
                },
                'stages': {
                    'cell': {'source_channel': 2, 'threshold': 1200.0, 'smooth_um': 0.2, 'objects': 1, 'volume_um3': 50.0},
                    'compartment': {'source_channel': 5, 'threshold': 1881.0, 'smooth_um': 0.2, 'objects': 1, 'volume_um3': 10.0},
                    'engulfed': {'source_channel': 6, 'threshold': 1481.0, 'smooth_um': 0.2, 'objects': 1, 'volume_um3': 2.0},
                    'total': {'source_channel': 1, 'threshold': 1481.0, 'smooth_um': 0.2, 'objects': 1, 'volume_um3': 10.0},
                },
            }
            base.update(override_result)
            core.atomic_json(field_dir / 'field_pending_verification.json', {
                'manifest_sha256': core.sha256(child), 'final_ims': str(final), 'results': [base],
            })

        with patch.object(verify_run, 'read_surfaces', return_value=surfaces):
            _write_pending({'engulfed_um3': 99.0})
            with self.assertRaisesRegex(ValueError, 'E_VERIFY_METRICS_MISMATCH'):
                verify_run.verify(child, update_latest=False)

            _write_pending({'percent': 99.0})
            with self.assertRaisesRegex(ValueError, 'E_VERIFY_METRICS_MISMATCH'):
                verify_run.verify(child, update_latest=False)

            _write_pending({'cd68_iba1_ratio': 0.99})
            with self.assertRaisesRegex(ValueError, 'E_VERIFY_METRICS_MISMATCH'):
                verify_run.verify(child, update_latest=False)

            _write_pending({'stages': {'cell': {'source_channel': 2, 'threshold': 1200.0, 'smooth_um': 0.2, 'objects': 1, 'volume_um3': 50.0}}})
            with self.assertRaisesRegex(ValueError, 'E_VERIFY_STAGES'):
                verify_run.verify(child, update_latest=False)

        # Tampered field_verified.json summary rejected in completion_recovery
        _, folder, _, _ = self._build_verified_complete_batch(fields_count=1)
        state = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
        fv_path = folder / 'field_jobs' / state['fields'][0]['id'] / 'field' / 'field_verified.json'
        fv = json.loads(fv_path.read_text(encoding='utf-8'))
        fv['results'][0]['engulfed_um3'] = 999.0
        core.atomic_json(fv_path, fv)
        with self.assertRaisesRegex(completion_recovery.RecoveryError, 'E_RECOVERY_METRICS_MISMATCH'):
            completion_recovery.ensure_complete({'run_dir': str(folder), 'manifest': str(folder / 'execution_manifest.json')})

    # ---------------- P1-D: Same-size same-mtime source byte swap blocked everywhere ----------------
    def test_p1_d_same_size_same_mtime_source_swap_blocked(self):
        project = self._build_project(fields_count=1)
        manifest_path = Path(batch_runner.prepare_batch(skip_completed=False))
        folder = manifest_path.parent
        state = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
        state['status'] = 'stopped'
        state['fields'][0]['status'] = 'stopped'
        core.atomic_json(folder / 'batch_state.json', state)
        core.atomic_json(self.data / 'latest_analysis.json', {'run_dir': str(folder), 'manifest': str(manifest_path), 'status': 'stopped'})

        src = Path(project['fields'][0]['path'])
        st_stat = os.stat(src)
        orig_bytes = src.read_bytes()
        tampered = b'X' * len(orig_bytes)
        self.assertEqual(len(tampered), len(orig_bytes))
        src.write_bytes(tampered)
        os.utime(src, ns=(st_stat.st_atime_ns, st_stat.st_mtime_ns))

        # 1) core.unchanged(full=True) blocks same-size same-mtime swap
        with self.assertRaisesRegex(ValueError, '指纹'):
            core.unchanged(project['fields'][0], full=True)

        # 2) analysis_manager.start resume blocks swap BEFORE launching worker
        cfg = {'imaris_install': str(self.tmp / 'imaris'), 'temp': str(self.tmp / 'runtime' / 'temp'), 'python_modern': sys.executable}
        with patch.object(analysis_manager.local_env, 'load_config', return_value=cfg), \
             patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=True), \
             patch('engine.session_profile.profile_status', return_value={'calibrated': True}), \
             patch('engine.native_paths.ensure_alias', return_value={}):
            with self.assertRaisesRegex(ValueError, '指纹'):
                analysis_manager.start(skip_completed=False)

        # 3) Direct batch_runner.run blocks swap BEFORE existing_field / worker
        with patch.object(batch_runner, 'existing_field', side_effect=AssertionError('Must not reuse')), \
             patch.object(batch_runner, 'convert', side_effect=AssertionError('Must not convert')), \
             patch.object(batch_runner, 'worker', side_effect=AssertionError('Must not run worker')), \
             patch.object(resources, 'sample', return_value={'system_disk_free_gb': 100, 'output_disk_free_gb': 100, 'available_ram_gb': 16, 'imaris_ram_gb': 0.0, 'cache_gb': 0.0}), \
             patch.object(batch_runner, 'set_keep_awake', return_value=True):
            with self.assertRaisesRegex(ValueError, 'E_SOURCE_CHANGED'):
                batch_runner.run(manifest_path, lambda _m: None, {'running': True})

    # ---------------- P1-E: Deep Excel validation + incomplete batch excluded from skip ----------------
    def test_p1_e_deep_excel_tamper_and_unpublished_skip_guard(self):
        project, folder, _, verification = self._build_verified_complete_batch(fields_count=1)
        wb_path = Path(verification['workbook'])
        report_path = wb_path.parent / 'verification_report.json'
        results_rows = json.loads((folder / 'results.json').read_text(encoding='utf-8'))['results']
        res_map = {r['row']['key']: r for r in results_rows}

        # Valid ZIP + valid XML structure, but tampered worksheet cell in 全部ROI明细
        wb = openpyxl.load_workbook(wb_path)
        ws_detail = wb['全部ROI明细']
        ws_detail['M4'] = 999.9
        wb.save(wb_path)
        wb.close()
        shutil.copy2(wb_path, folder / wb_path.name)
        self.assertFalse(completion_recovery._valid_excel_delivery(folder, wb_path, report_path, results=res_map))

        # Recovery rebuilds the Excel workbook with accurate values
        res = analysis_manager.start(skip_completed=False)
        self.assertTrue(res['reused_complete'])
        self.assertTrue(res['recovered_delivery'])
        self.assertTrue(completion_recovery._valid_excel_delivery(folder, wb_path, report_path, results=res_map))

        # Corrupted worksheet XML inside valid ZIP also fails validation
        with zipfile.ZipFile(wb_path, 'r') as zin:
            entries = {n: zin.read(n) for n in zin.namelist()}
        entries['xl/worksheets/sheet1.xml'] = b'<broken><xml'
        with zipfile.ZipFile(wb_path, 'w') as zout:
            for name, payload in entries.items():
                zout.writestr(name, payload)
        shutil.copy2(wb_path, folder / wb_path.name)
        self.assertFalse(completion_recovery._valid_excel_delivery(folder, wb_path, report_path, results=res_map))

        # Unpublished batch (missing workbook) is excluded from find_completed_paths
        wb_path.unlink()
        (folder / wb_path.name).unlink()
        self.assertEqual(batch_runner.find_completed_paths(project), set())

    # ---------------- P1-F: Repair targets exact run_id and rejects mismatch ----------------
    def test_p1_f_repair_targets_exact_run_id_and_rejects_mismatch(self):
        out_a = self.tmp / 'work' / 'batch_a'
        out_b = self.tmp / 'work' / 'batch_b'
        out_a.mkdir(parents=True)
        out_b.mkdir(parents=True)

        _, folder_a, _, ver_a = self._build_verified_complete_batch(fields_count=1, output_dir=out_a)
        id_a = analysis_manager._custom_run_id(folder_a)
        analysis_manager.register_custom_run(folder_a)

        # Second batch becomes latest_analysis.json
        _, folder_b, _, _ = self._build_verified_complete_batch(fields_count=1, output_dir=out_b)
        analysis_manager.register_custom_run(folder_b)

        # Corrupt field 1 in batch A
        Path(ver_a['fields'][0]['final_ims']).write_bytes(b'corrupt-a')
        state_a = json.loads((folder_a / 'batch_state.json').read_text(encoding='utf-8'))
        f1_a = state_a['fields'][0]

        # Mismatched run_id + output_dir rejects with E_REPAIR_TARGET_MISMATCH
        with self.assertRaisesRegex(ValueError, 'E_REPAIR_TARGET_MISMATCH'):
            analysis_manager.start(output_dir=str(out_b), repair=True, run_id=id_a)
        with self.assertRaisesRegex(ValueError, 'E_REPAIR_TARGET_MISMATCH'):
            analysis_manager.start(repair=True, run_id='missing_run_999')

        # Explicitly targeting run_id=id_a with empty output_dir repairs batch A cleanly
        ran_fields = []
        cfg = {'imaris_install': str(self.tmp / 'imaris'), 'temp': str(self.tmp / 'runtime' / 'temp'), 'python_modern': sys.executable}

        def fake_convert(field, **_kw):
            return {'z_order': 'same_verified', 'converted': field['path'], 'converted_sha256': field['source_sha256'], 'native_metadata': {'id': 'field', 'channels': ['C1', 'C2', 'C3', 'C4']}}

        def fake_worker(mode, child, *_args, **_kw):
            if mode == 'run':
                ran_fields.append(Path(child).parent.name)

        def fake_verify(child, update_latest=False):
            job = Path(child).parent
            m = json.loads(Path(child).read_text(encoding='utf-8'))
            row = m['approved'][0]
            new_ims = job / 'field' / 'repaired_a.ims'
            new_ims.parent.mkdir(parents=True, exist_ok=True)
            _make_minimal_ims(new_ims, seed=303)
            res_entry = {
                'row': row, 'verified': True, 'engulfed_um3': 10.0, 'total_um3': 100.0,
                'percent': 10.0, 'cd68_um3': 50.0, 'iba1_um3': 200.0, 'cd68_iba1_ratio': 0.25,
                'valid': True, 'flags': [], 'stages': {'cell': {'volume_um3': 200.0}, 'compartment': {'volume_um3': 50.0}, 'engulfed': {'volume_um3': 10.0}, 'total': {'volume_um3': 100.0}},
            }
            core.atomic_json(job / 'results.json', {'method': m['method'], 'results': [res_entry]})
            core.atomic_json(job / 'field' / 'field_verified.json', {
                'manifest_sha256': core.sha256(child), 'final_ims': str(new_ims), 'final_sha256': core.sha256(new_ims),
                'raw_channels_unchanged': True, 'saved_parameters_verified': True, 'results': [res_entry],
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
            resp = analysis_manager.start(skip_completed=False, output_dir='', repair=True, run_id=id_a)
            self.assertTrue(resp['started'])
            analysis_manager.THREAD.join(timeout=10)

        self.assertEqual(ran_fields, [f1_a['id']])
        self.assertEqual(json.loads((folder_a / 'batch_state.json').read_text(encoding='utf-8'))['status'], 'complete')
        self.assertEqual(json.loads((folder_b / 'batch_state.json').read_text(encoding='utf-8'))['status'], 'complete')

    # ---------------- P2-1: Transient publish failure retry makes 0 additional worker calls ----------------
    def test_p2_1_transient_publish_failure_retry_zero_worker_calls(self):
        _, folder, _, ver = self._build_verified_complete_batch(fields_count=2)
        state = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
        f1 = state['fields'][0]
        Path(ver['fields'][0]['final_ims']).write_bytes(b'corrupt-1')

        ran_fields = []
        cfg = {'imaris_install': str(self.tmp / 'imaris'), 'temp': str(self.tmp / 'runtime' / 'temp'), 'python_modern': sys.executable}

        def fake_convert(field, **_kw):
            return {'z_order': 'same_verified', 'converted': field['path'], 'converted_sha256': field['source_sha256'], 'native_metadata': {'id': 'field', 'channels': ['C1', 'C2', 'C3', 'C4']}}

        def fake_worker(mode, child, *_args, **_kw):
            if mode == 'run':
                ran_fields.append(Path(child).parent.name)

        def fake_verify(child, update_latest=False):
            job = Path(child).parent
            if job.name != f1['id']:
                return
            m = json.loads(Path(child).read_text(encoding='utf-8'))
            row = m['approved'][0]
            new_ims = job / 'field' / 'repaired_p21.ims'
            new_ims.parent.mkdir(parents=True, exist_ok=True)
            new_ims.write_bytes(b'fixed-p21-ims')
            res_entry = {
                'row': row, 'verified': True, 'engulfed_um3': 30.0, 'total_um3': 100.0,
                'percent': 30.0, 'cd68_um3': 50.0, 'iba1_um3': 200.0, 'cd68_iba1_ratio': 0.25,
                'valid': True, 'flags': [], 'stages': {'cell': {'volume_um3': 200.0}, 'compartment': {'volume_um3': 50.0}, 'engulfed': {'volume_um3': 30.0}, 'total': {'volume_um3': 100.0}},
            }
            core.atomic_json(job / 'results.json', {'method': m['method'], 'results': [res_entry]})
            core.atomic_json(job / 'field' / 'field_verified.json', {
                'manifest_sha256': core.sha256(child), 'final_ims': str(new_ims), 'final_sha256': core.sha256(new_ims),
                'raw_channels_unchanged': True, 'saved_parameters_verified': True, 'results': [res_entry],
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
             patch.object(resources, 'cleanup', return_value={'removed': [], 'bytes': 0}), \
             patch.object(excel_delivery, 'export_workbook', side_effect=RuntimeError('transient publish lock')):
            analysis_manager.start(skip_completed=False, repair=True)
            analysis_manager.THREAD.join(timeout=10)

        bs_mid = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
        self.assertEqual(ran_fields, [f1['id']])
        self.assertEqual(bs_mid['pending_repair_fields'], [])
        self.assertEqual(bs_mid['replace_delivery_fields'], [f1['id']])
        self.assertEqual(bs_mid['fields'][0]['status'], 'complete')

        # Retry after transient failure resolves: 0 additional worker calls
        ran_fields.clear()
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
            analysis_manager.start(skip_completed=False, repair=True)
            analysis_manager.THREAD.join(timeout=10)

        self.assertEqual(ran_fields, [])
        self.assertEqual(Path(ver['readable_ims']['files'][0]).read_bytes(), b'fixed-p21-ims')
        self.assertEqual(json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))['status'], 'complete')

    # ---------------- P2-2: Pre-checks fail before prepare_field_repair mutates checkpoints ----------------
    def test_p2_2_repair_precheck_fails_before_checkpoint_mutation(self):
        _, folder, _, ver = self._build_verified_complete_batch(fields_count=1)
        state = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
        f1 = state['fields'][0]
        Path(ver['fields'][0]['final_ims']).write_bytes(b'corrupt-precheck')

        bs_file = folder / 'batch_state.json'
        fv_file = folder / 'field_jobs' / f1['id'] / 'field' / 'field_verified.json'
        bs_before = bs_file.read_bytes()
        fv_before = fv_file.read_bytes()

        with patch.object(analysis_manager.local_env, 'load_config', return_value={'imaris_install': ''}), \
             patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=False):
            with self.assertRaisesRegex(ValueError, 'Imaris'):
                analysis_manager.start(skip_completed=False, repair=True)

        self.assertEqual(bs_file.read_bytes(), bs_before)
        self.assertEqual(fv_file.read_bytes(), fv_before)

        with patch.object(analysis_manager.local_env, 'load_config', return_value={'imaris_install': str(self.tmp)}), \
             patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=True), \
             patch('engine.session_profile.profile_status', return_value={'calibrated': False}):
            with self.assertRaisesRegex(ValueError, '校准'):
                analysis_manager.start(skip_completed=False, repair=True)

        self.assertEqual(bs_file.read_bytes(), bs_before)
        self.assertEqual(fv_file.read_bytes(), fv_before)

    # ---------------- P2-3b: Valid JSON wrong internal types degrade cleanly to needs_repair ----------------
    def test_p2_3b_malformed_json_field_types_degrade_to_needs_repair(self):
        r1 = self.data / 'runs' / '20261122_000001_bad_fields_str'
        r1.mkdir(parents=True)
        core.atomic_json(r1 / 'execution_manifest.json', {'approved': [], 'method': {}})
        core.atomic_json(r1 / 'batch_state.json', {'status': 'complete', 'fields': 'not_a_list'})

        r2 = self.data / 'runs' / '20261122_000002_bad_field_elem'
        r2.mkdir(parents=True)
        core.atomic_json(r2 / 'execution_manifest.json', {'approved': [], 'method': {}})
        core.atomic_json(r2 / 'batch_state.json', {'status': 'complete', 'fields': [123]})
        core.atomic_json(r2 / 'project_snapshot.json', {'fields': 'not_a_list'})

        st = analysis_manager.status()
        by_id = {h['id']: h for h in st['history']}
        self.assertEqual(by_id['20261122_000001_bad_fields_str']['status'], 'needs_repair')
        self.assertEqual(by_id['20261122_000002_bad_field_elem']['status'], 'needs_repair')

    # ---------------- P2-3c: Delivery-only IMS corruption quarantines & restores without Imaris ----------------
    def test_p2_3c_delivery_only_corrupt_ims_quarantines_and_restores_without_imaris(self):
        _, folder, _, ver = self._build_verified_complete_batch(fields_count=1)
        delivered = Path(ver['readable_ims']['files'][0])
        master = Path(ver['fields'][0]['final_ims'])
        master_bytes = master.read_bytes()
        delivered.write_bytes(b'corrupted-standalone-delivery')

        with self.assertRaisesRegex(ValueError, '需要修复'):
            analysis_manager.start(skip_completed=False)

        rep = analysis_manager.repair_status(folder)
        self.assertEqual(rep['status'], 'needs_repair')
        self.assertTrue(rep['repairable'])
        self.assertTrue(rep['delivery_only'])
        st = analysis_manager.status()
        self.assertEqual(st['latest']['status'], 'needs_repair')
        self.assertTrue(st['latest']['repairable'])
        self.assertTrue(st['latest']['delivery_only'])

        # Restores cleanly with Imaris unavailable and 0 worker calls
        with patch.object(analysis_manager.local_env, 'load_config', return_value={'imaris_install': ''}), \
             patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=False), \
             patch.object(batch_runner, 'worker', side_effect=AssertionError('Must not run worker')):
            resp = analysis_manager.start(skip_completed=False, repair=True, run_id=folder.name)
        self.assertTrue(resp['reused_complete'])
        self.assertTrue(resp['recovered_delivery'])
        self.assertEqual(delivered.read_bytes(), master_bytes)
        conflicts = list(delivered.parent.glob('*.conflict.*.ims'))
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].read_bytes(), b'corrupted-standalone-delivery')

    # ---------------- Closure-1: Child manifest missing native_roi rejected ----------------
    def test_closure_1_child_manifest_missing_native_roi_rejected(self):
        _, folder, _, _ = self._build_verified_complete_batch(fields_count=1)
        state = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
        child = Path(state['fields'][0]['manifest'])
        p_obj = json.loads((folder / 'execution_manifest.json').read_text(encoding='utf-8'))
        parent_row = p_obj['approved'][0]
        c_obj = json.loads(child.read_text(encoding='utf-8'))
        del c_obj['approved'][0]['native_roi']
        core.atomic_json(child, c_obj)

        self.assertFalse(completion_recovery._child_row_matches(parent_row, c_obj['approved'][0]))
        with self.assertRaisesRegex(completion_recovery.RecoveryError, 'E_RECOVERY_CHILD_MISMATCH'):
            completion_recovery.ensure_complete({'run_dir': str(folder), 'manifest': str(folder / 'execution_manifest.json')})

    # ---------------- Closure-2: Re-convert verifies raw channels after cache clear & regroup reuses final_ims ----------------
    def test_closure_2_reconvert_after_cache_clear_regroups_and_reuses_final_ims(self):
        project, old_folder, _, _ = self._build_verified_complete_batch(fields_count=1, group='E2', mouse='F-1')
        old_state = json.loads((old_folder / 'batch_state.json').read_text(encoding='utf-8'))
        old_fv_path = old_folder / 'field_jobs' / old_state['fields'][0]['id'] / 'field' / 'field_verified.json'
        old_fv = json.loads(old_fv_path.read_text(encoding='utf-8'))
        old_fv['results'][0]['row']['converted_source'] = str(self.tmp / 'deleted_cache.ims')
        core.atomic_json(old_fv_path, old_fv)

        # Regroup E2 -> E3 in current project
        project['fields'][0]['sample']['group'] = 'E3'
        with core.LOCK:
            core.commit(project)

        manifest_path = Path(batch_runner.prepare_batch(skip_completed=False))
        convert_calls = []
        worker_calls = []
        src_path = Path(project['fields'][0]['path'])
        src_sha = project['fields'][0]['source_sha256']

        def fake_convert(field, **_kw):
            convert_calls.append(field['id'])
            return {
                'z_order': 'same_verified',
                'converted': str(src_path),
                'converted_sha256': src_sha,
                'native_metadata': {'id': 'field', 'channels': ['C1', 'C2', 'C3', 'C4']},
            }

        def fake_worker(mode, child, *_args, **_kw):
            worker_calls.append((mode, str(child)))

        def fake_verify(child, update_latest=False):
            job = Path(child).parent
            m = json.loads(Path(child).read_text(encoding='utf-8'))
            pend = json.loads((job / 'field' / 'field_pending_verification.json').read_text(encoding='utf-8'))
            core.atomic_json(job / 'results.json', {'method': m['method'], 'results': pend['results']})
            core.atomic_json(job / 'field' / 'field_verified.json', {
                'manifest_sha256': core.sha256(child),
                'final_ims': pend['final_ims'],
                'final_sha256': pend['final_sha256'],
                'raw_channels_unchanged': True,
                'saved_parameters_verified': True,
                'results': pend['results'],
            })
            core.atomic_json(job / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': pend['final_ims'], 'roi_count': 1}]})

        with patch.object(batch_runner, 'convert', side_effect=fake_convert), \
             patch.object(batch_runner, 'worker', side_effect=fake_worker), \
             patch.object(batch_runner, 'verify', side_effect=fake_verify), \
             patch.object(resources, 'sample', return_value={'system_disk_free_gb': 100.0, 'output_disk_free_gb': 100.0, 'available_ram_gb': 16.0, 'imaris_ram_gb': 1.0, 'cache_gb': 0.1}), \
             patch.object(resources, 'cleanup', return_value={'removed': [], 'bytes': 0}), \
             patch.object(batch_runner, 'set_keep_awake', return_value=True):
            outcome = batch_runner.run(manifest_path, lambda _m: None, {'running': True})

        self.assertTrue(outcome['complete'])
        self.assertEqual(len(convert_calls), 1)
        self.assertEqual(worker_calls, [])
        wb_path = Path(outcome['workbook'])
        wb = openpyxl.load_workbook(wb_path, data_only=True, read_only=True)
        try:
            sum_rows = [r for r in wb['小鼠汇总'].iter_rows(min_row=5, max_col=2, values_only=True) if r and r[0] is not None]
            self.assertEqual(sum_rows[0][0], 'E3')
        finally:
            wb.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
