"""Regression tests for v0.5.0 execution-method isolation (volume_aggregation + mask_scope)."""
import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np
import openpyxl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import analysis_manager
import batch_runner
import completion_recovery
import core
import excel_delivery
import sample_registry
from engine import verify_run


def _write_ims(path, *, with_masks=True, size_xyz=(16, 16, 8)):
    sx, sy, sz = size_xyz
    with h5py.File(path, 'w') as f:
        g = f.create_group('DataSetInfo/Image')
        g.attrs['X'] = str(sx).encode()
        g.attrs['Y'] = str(sy).encode()
        g.attrs['Z'] = str(sz).encode()
        g.attrs['ExtMin0'] = b'0'
        g.attrs['ExtMax0'] = str(sx).encode()
        g.attrs['ExtMin1'] = b'0'
        g.attrs['ExtMax1'] = str(sy).encode()
        g.attrs['ExtMin2'] = b'0'
        g.attrs['ExtMax2'] = str(sz).encode()
        g.attrs['Unit'] = b'um'
        for ch in range(4):
            f.create_group(f'DataSetInfo/Channel {ch}').attrs['Name'] = f'Ch{ch + 1}'.encode()
            f.create_dataset(
                f'DataSet/ResolutionLevel 0/TimePoint 0/Channel {ch}/Data',
                data=np.zeros((sz, sy, sx), dtype=np.uint16),
            )
        if with_masks:
            f.create_group('DataSetInfo/Channel 4').attrs['Name'] = b'MR_ROI001_CD68_in_cell'
            f.create_dataset(
                'DataSet/ResolutionLevel 0/TimePoint 0/Channel 4/Data',
                data=np.zeros((sz, sy, sx), dtype=np.uint16),
            )
            f.create_group('DataSetInfo/Channel 5').attrs['Name'] = b'MR_ROI001_target_in_compartment'
            f.create_dataset(
                'DataSet/ResolutionLevel 0/TimePoint 0/Channel 5/Data',
                data=np.zeros((sz, sy, sx), dtype=np.uint16),
            )


def _surfaces_for_counts(obj_counts, roi=(2, 10, 2, 10, 1, 8)):
    roi_list = list(roi)
    return [
        {
            'name': 'MR_ROI001_cell', 'hdf5_group': 'S0', 'id': 0,
            'parameters_available': True, 'roi_enabled': True,
            'rois': [{'active': True, 'roi_gui_xyz_inclusive': roi_list}],
            'source_channel_1based': 3, 'automatic_threshold': False,
            'background_subtraction': False, 'split_touching_objects': False,
            'threshold_upper_enabled': False, 'threshold_lower_enabled': True,
            'stored_manual_threshold': 1200.0, 'smooth_um': 0.2, 'smooth_enabled': True,
            'objects': obj_counts['cell'], 'saved_volume_sum': 100.0,
        },
        {
            'name': 'MR_ROI001_compartment', 'hdf5_group': 'S1', 'id': 1,
            'parameters_available': True, 'roi_enabled': True,
            'rois': [{'active': True, 'roi_gui_xyz_inclusive': roi_list}],
            'source_channel_1based': 5, 'automatic_threshold': False,
            'background_subtraction': False, 'split_touching_objects': False,
            'threshold_upper_enabled': False, 'threshold_lower_enabled': True,
            'stored_manual_threshold': 1881.0, 'smooth_um': 0.2, 'smooth_enabled': True,
            'objects': obj_counts['compartment'], 'saved_volume_sum': 20.0,
        },
        {
            'name': 'MR_ROI001_engulfed', 'hdf5_group': 'S2', 'id': 2,
            'parameters_available': True, 'roi_enabled': True,
            'rois': [{'active': True, 'roi_gui_xyz_inclusive': roi_list}],
            'source_channel_1based': 6, 'automatic_threshold': False,
            'background_subtraction': False, 'split_touching_objects': False,
            'threshold_upper_enabled': False, 'threshold_lower_enabled': True,
            'stored_manual_threshold': 1481.0, 'smooth_um': 0.2, 'smooth_enabled': True,
            'objects': obj_counts['engulfed'], 'saved_volume_sum': 5.0,
        },
        {
            'name': 'MR_ROI001_total', 'hdf5_group': 'S3', 'id': 3,
            'parameters_available': True, 'roi_enabled': True,
            'rois': [{'active': True, 'roi_gui_xyz_inclusive': roi_list}],
            'source_channel_1based': 2, 'automatic_threshold': False,
            'background_subtraction': False, 'split_touching_objects': False,
            'threshold_upper_enabled': False, 'threshold_lower_enabled': True,
            'stored_manual_threshold': 1481.0, 'smooth_um': 0.2, 'smooth_enabled': True,
            'objects': obj_counts['total'], 'saved_volume_sum': 50.0,
        },
    ]


class V050MethodIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.tmp / 'data'
        self.data.mkdir()
        self.enterContext(patch.object(core, 'DATA', self.data))
        self.enterContext(patch.object(analysis_manager, 'LIVE', {'running': False}))
        analysis_manager._invalidate_history_cache()

        self.src = self.tmp / 'E3-M-1-1-1.ims'
        self.final = self.tmp / 'E3-M-1-1-1_result.ims'
        _write_ims(self.src, with_masks=False)
        _write_ims(self.final, with_masks=True)
        self.src_sha = core.sha256(self.src)
        self.final_sha = core.sha256(self.final)

        self.cur_method = copy.deepcopy(core.default_state()['method'])
        self.cur_method['confirmed'] = True
        self.legacy_method = {
            k: copy.deepcopy(v)
            for k, v in self.cur_method.items()
            if k not in ('volume_aggregation', 'mask_scope')
        }
        self.row = {
            'key': 'fid1/ROI001', 'candidate_id': 'ROI001', 'image': self.src.name,
            'path': str(self.src), 'group': 'E3', 'mouse_id': 'E3-M-1',
            'section_id': '1', 'field_id': '1',
            'roi': [2, 10, 2, 10, 1, 8], 'native_roi': [2, 10, 2, 10, 1, 8],
            'native_mapping_status': 'native_ims', 'size_xyz': [16, 16, 8],
            'source_sha256': self.src_sha, 'converted_source': str(self.src),
            'converted_sha256': self.src_sha, 'flags': [],
            'native_metadata': {'id': 'field', 'channels': ['Ch1', 'Ch2', 'Ch3', 'Ch4']},
        }

    def _make_project(self, method):
        st = self.src.stat()
        project = core.default_state()
        project['project_name'] = 'MethodIso'
        project['method'] = copy.deepcopy(method)
        project['z_policy'] = {'mode': 'global', 'range': [1, 8]}
        project['fields'] = [{
            'id': 'fid1', 'name': self.src.name, 'path': str(self.src), 'status': 'selected',
            'format': 'IMS', 'size_xyz': [16, 16, 8], 'spacing_xyz_um': [1.0, 1.0, 1.0],
            'channels': ['Ch1', 'Ch2', 'Ch3', 'Ch4'],
            'source_sha256': self.src_sha, 'source_size': st.st_size, 'source_mtime_ns': st.st_mtime_ns,
            'sample': {'group': 'E3', 'mouse_id': 'E3-M-1', 'section_id': '1', 'field_id': '1'},
            'rois': [{'id': 'ROI001', 'decision': 'keep', 'roi': [2, 10, 2, 10, 1, 8], 'z_confirmed': True}],
        }]
        project['sample_config'] = sample_registry.configuration(project)
        return project

    def _write_historical_run(self, run_name, *, manifest_method, stages, extra_manifest=None):
        run_dir = self.data / 'runs' / run_name
        job_dir = run_dir / 'field_jobs' / 'fjob1'
        field_dir = job_dir / 'field'
        field_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            'schema': 'manual-roi-imaris-handoff-v1',
            'method': copy.deepcopy(manifest_method),
            'approved': [copy.deepcopy(self.row)],
            'summary': {'roi_count': 1, 'field_count': 1, 'pending_rois': 0},
        }
        if extra_manifest:
            manifest.update(extra_manifest)
        core.atomic_json(run_dir / 'execution_manifest.json', manifest)
        core.atomic_json(job_dir / 'execution_manifest.json', manifest)
        result = {
            'row': copy.deepcopy(self.row),
            'names': {
                'cell': 'MR_ROI001_cell', 'compartment': 'MR_ROI001_compartment',
                'engulfed': 'MR_ROI001_engulfed', 'total': 'MR_ROI001_total',
            },
            'stages': copy.deepcopy(stages),
            'engulfed_um3': 5.0, 'total_um3': 50.0, 'percent': 10.0, 'valid': True,
            'cd68_um3': 20.0, 'iba1_um3': 100.0, 'cd68_iba1_ratio': 0.2,
            'verified': True, 'source_roi': [2, 10, 2, 10, 1, 8], 'native_roi': [2, 10, 2, 10, 1, 8],
            'flags': [], 'invalid_reason': None,
        }
        rec = {
            'manifest_sha256': core.sha256(job_dir / 'execution_manifest.json'),
            'final_ims': str(self.final), 'final_sha256': self.final_sha,
            'saved_parameters_verified': True, 'raw_channels_unchanged': True,
            'results': [result],
        }
        core.atomic_json(field_dir / 'field_verified.json', rec)
        core.atomic_json(job_dir / 'results.json', {'method': manifest['method'], 'results': [result]})
        core.atomic_json(run_dir / 'final_verified.json', {'complete': True})
        return run_dir

    def test_core_defaults_migration_validation_and_freeze_record_execution_method(self):
        base = core.default_state()
        self.assertEqual(base['method']['volume_aggregation'], 'fragment_sum')
        self.assertEqual(base['method']['mask_scope'], 'roi')

        legacy_project = {'fields': [], 'method': copy.deepcopy(self.legacy_method)}
        migrated = core.migrate_state(legacy_project)
        self.assertEqual(migrated['method']['volume_aggregation'], 'fragment_sum')
        self.assertEqual(migrated['method']['mask_scope'], 'roi')

        with self.assertRaisesRegex(ValueError, 'fragment_sum'):
            core.validate_method(dict(self.cur_method, volume_aggregation='unify'), [])
        with self.assertRaisesRegex(ValueError, 'roi'):
            core.validate_method(dict(self.cur_method, mask_scope='full_frame'), [])

        project = self._make_project(self.cur_method)
        info = core.freeze(project_snapshot=project)
        manifest = json.loads(Path(info['manifest']).read_text(encoding='utf-8'))
        self.assertEqual(manifest['volume_aggregation'], 'fragment_sum')
        self.assertEqual(manifest['mask_scope'], 'roi')
        self.assertEqual(manifest['method']['volume_aggregation'], 'fragment_sum')
        self.assertEqual(manifest['method']['mask_scope'], 'roi')

    def test_legacy_unify_and_full_frame_runs_blocked_from_cache_and_skip(self):
        legacy_stages = {
            'cell': {'objects': 1, 'pieces_before_unify': 9, 'volume_um3': 100.0, 'unit': 'um^3', 'source_channel': 3, 'threshold': 1200, 'smooth_um': 0.2},
            'compartment': {'objects': 1, 'pieces_before_unify': 4, 'volume_um3': 20.0, 'unit': 'um^3', 'source_channel': 5, 'threshold': 1881, 'smooth_um': 0.2},
            'engulfed': {'objects': 1, 'pieces_before_unify': 2, 'volume_um3': 5.0, 'unit': 'um^3', 'source_channel': 6, 'threshold': 1481, 'smooth_um': 0.2},
            'total': {'objects': 1, 'pieces_before_unify': 7, 'volume_um3': 50.0, 'unit': 'um^3', 'source_channel': 2, 'threshold': 1481, 'smooth_um': 0.2},
        }
        # 1) Legacy v0.4.1 manifest (omits volume_aggregation & mask_scope) with 9->1 Unify stages
        self._write_historical_run('20261126_100000_unify', manifest_method=self.legacy_method, stages=legacy_stages)
        # 2) Even a manifest forged with fragment_sum+roi must be rejected if stages show 9->1 Unify or missing aggregation
        self._write_historical_run('20261126_110000_forged_unify', manifest_method=self.cur_method, stages=legacy_stages)
        # 3) A full-frame mask run must not match roi-scoped execution
        ff_stages = {
            k: {**v, 'objects': v['pieces_before_unify'], 'aggregation': 'fragment_sum', 'mask_scope': 'full_frame'}
            for k, v in legacy_stages.items()
        }
        ff_method = dict(self.cur_method, mask_scope='full_frame')
        self._write_historical_run('20261126_120000_fullframe', manifest_method=ff_method, stages=ff_stages)

        project = self._make_project(self.cur_method)
        unify_surfaces = _surfaces_for_counts({'cell': 1, 'compartment': 1, 'engulfed': 1, 'total': 1})
        self.assertIsNone(batch_runner.existing_field([self.row], self.cur_method))
        with patch('engine.inspect_ims.read_surfaces', return_value=unify_surfaces):
            self.assertEqual(batch_runner.find_completed_paths(project, verify_hashes=True), set())

        # 4) Genuine fragment_sum + roi run DOES match cache and skip
        frag_stages = {
            k: {**v, 'objects': v['pieces_before_unify'], 'aggregation': 'fragment_sum', 'mask_scope': 'roi'}
            for k, v in legacy_stages.items()
        }
        self._write_historical_run(
            '20261128_120000_fragroi',
            manifest_method=self.cur_method,
            stages=frag_stages,
            extra_manifest={'volume_aggregation': 'fragment_sum', 'mask_scope': 'roi'},
        )
        hit = batch_runner.existing_field([self.row], self.cur_method)
        self.assertIsNotNone(hit)
        self.assertEqual(hit['results'][0]['stages']['cell']['objects'], 9)
        frag_surfaces = _surfaces_for_counts({'cell': 9, 'compartment': 4, 'engulfed': 2, 'total': 7})
        with patch('engine.inspect_ims.read_surfaces', return_value=frag_surfaces):
            self.assertEqual(batch_runner.find_completed_paths(project, verify_hashes=True), {str(self.src.resolve())})

    def test_cross_method_resume_and_direct_batch_run_are_blocked(self):
        cur_project = self._make_project(self.cur_method)
        legacy_snapshot = self._make_project(self.legacy_method)

        self.assertNotEqual(
            analysis_manager.selection_signature(cur_project),
            analysis_manager.selection_signature(legacy_snapshot),
        )

        run_dir = self.data / 'runs' / '20261126_090000_legacy_stopped'
        run_dir.mkdir(parents=True)
        legacy_manifest = {
            'schema': 'manual-roi-imaris-handoff-v1',
            'method': self.legacy_method,
            'approved': [self.row],
            'summary': {'roi_count': 1, 'field_count': 1, 'pending_rois': 0},
        }
        man_path = run_dir / 'execution_manifest.json'
        core.atomic_json(man_path, legacy_manifest)
        core.atomic_json(run_dir / 'project_snapshot.json', legacy_snapshot)
        state_before = {
            'format': 'field_queue_v1', 'status': 'stopped',
            'fields': [{'id': 'f1', 'source': str(self.src), 'image': self.src.name, 'status': 'queued'}],
        }
        core.atomic_json(run_dir / 'batch_state.json', state_before)

        self.assertFalse(analysis_manager.manifest_matches_eligible(cur_project, man_path))

        # Direct batch_runner.run on legacy manifest must fail with E_METHOD_MISMATCH without mutating batch_state.json
        with self.assertRaisesRegex(ValueError, 'E_METHOD_MISMATCH'):
            batch_runner.run(man_path, lambda _m: None, {}, export_excel=False)
        self.assertEqual(json.loads((run_dir / 'batch_state.json').read_text(encoding='utf-8')), state_before)

        # Repair targeting legacy run must be rejected with E_REPAIR_TARGET_MISMATCH
        with patch.object(core, 'state', return_value=cur_project):
            with self.assertRaisesRegex(ValueError, 'E_REPAIR_TARGET_MISMATCH'):
                analysis_manager.start(repair=True, run_id=run_dir.name)

    def test_verify_run_and_recovery_reject_unify_stages_under_fragment_sum_manifest(self):
        job_dir = self.tmp / 'verify_job'
        field_dir = job_dir / 'field'
        field_dir.mkdir(parents=True)
        manifest_path = job_dir / 'execution_manifest.json'
        manifest = {
            'schema': 'manual-roi-imaris-handoff-v1',
            'method': self.cur_method,
            'volume_aggregation': 'fragment_sum',
            'mask_scope': 'roi',
            'approved': [self.row],
            'summary': {'roi_count': 1, 'field_count': 1, 'pending_rois': 0},
        }
        core.atomic_json(manifest_path, manifest)
        unify_stages = {
            'cell': {'objects': 1, 'pieces_before_unify': 9, 'volume_um3': 100.0, 'unit': 'um^3', 'source_channel': 3, 'threshold': 1200, 'smooth_um': 0.2},
            'compartment': {'objects': 1, 'pieces_before_unify': 4, 'volume_um3': 20.0, 'unit': 'um^3', 'source_channel': 5, 'threshold': 1881, 'smooth_um': 0.2},
            'engulfed': {'objects': 1, 'pieces_before_unify': 2, 'volume_um3': 5.0, 'unit': 'um^3', 'source_channel': 6, 'threshold': 1481, 'smooth_um': 0.2},
            'total': {'objects': 1, 'pieces_before_unify': 7, 'volume_um3': 50.0, 'unit': 'um^3', 'source_channel': 2, 'threshold': 1481, 'smooth_um': 0.2},
        }
        pending = {
            'manifest_sha256': core.sha256(manifest_path),
            'final_ims': str(self.final),
            'results': [{
                'row': copy.deepcopy(self.row),
                'names': {
                    'cell': 'MR_ROI001_cell', 'compartment': 'MR_ROI001_compartment',
                    'engulfed': 'MR_ROI001_engulfed', 'total': 'MR_ROI001_total',
                },
                'stages': unify_stages,
                'engulfed_um3': 5.0, 'total_um3': 50.0, 'percent': 10.0, 'valid': True,
                'cd68_um3': 20.0, 'iba1_um3': 100.0, 'cd68_iba1_ratio': 0.2,
            }],
        }
        core.atomic_json(field_dir / 'field_pending_verification.json', pending)
        unify_surfaces = _surfaces_for_counts({'cell': 1, 'compartment': 1, 'engulfed': 1, 'total': 1})
        with patch.object(verify_run, 'read_surfaces', return_value=unify_surfaces):
            with self.assertRaisesRegex(ValueError, 'E_VERIFY_METHOD_MISMATCH'):
                verify_run.verify(manifest_path, update_latest=False)
        with patch('engine.inspect_ims.read_surfaces', return_value=unify_surfaces):
            with self.assertRaisesRegex(ValueError, 'E_RECOVERY_METHOD_MISMATCH'):
                completion_recovery._verify_record_against_ims(self.final, pending, manifest)

        # Missing size_xyz in completion_recovery produces clean ValueError instead of KeyError
        no_size = copy.deepcopy(pending)
        no_size['results'][0]['row'].pop('size_xyz', None)
        with patch('engine.inspect_ims.read_surfaces', return_value=unify_surfaces):
            with self.assertRaisesRegex(ValueError, 'E_VERIFY_MASK_CHANNEL'):
                completion_recovery._verify_record_against_ims(self.final, no_size, manifest)

        # Valid fragment_sum + roi passes verify_run and stamps final_verified.json
        frag_stages = {
            k: {**v, 'objects': v['pieces_before_unify'], 'aggregation': 'fragment_sum', 'mask_scope': 'roi'}
            for k, v in unify_stages.items()
        }
        pending['results'][0]['stages'] = frag_stages
        core.atomic_json(field_dir / 'field_pending_verification.json', pending)
        frag_surfaces = _surfaces_for_counts({'cell': 9, 'compartment': 4, 'engulfed': 2, 'total': 7})
        with patch.object(verify_run, 'read_surfaces', return_value=frag_surfaces):
            ver = verify_run.verify(manifest_path, update_latest=False)
        self.assertTrue(ver['complete'])
        self.assertEqual(ver['volume_aggregation'], 'fragment_sum')
        self.assertEqual(ver['mask_scope'], 'roi')

    def test_excel_records_and_validates_volume_aggregation_and_mask_scope(self):
        run_dir = self.tmp / 'xl_run'
        run_dir.mkdir()
        res_row = {
            'row': copy.deepcopy(self.row),
            'engulfed_um3': 5.0, 'total_um3': 50.0, 'percent': 10.0, 'valid': True, 'verified': True,
            'cd68_um3': 20.0, 'iba1_um3': 100.0, 'cd68_iba1_ratio': 0.2,
            'source_roi': [2, 10, 2, 10, 1, 8], 'native_roi': [2, 10, 2, 10, 1, 8], 'flags': [],
            'stages': {
                'cell': {'volume_um3': 100.0, 'objects': 9, 'pieces_before_unify': 9, 'aggregation': 'fragment_sum', 'mask_scope': 'roi'},
                'compartment': {'volume_um3': 20.0, 'objects': 4, 'pieces_before_unify': 4, 'aggregation': 'fragment_sum', 'mask_scope': 'roi'},
                'engulfed': {'volume_um3': 5.0, 'objects': 2, 'pieces_before_unify': 2, 'aggregation': 'fragment_sum', 'mask_scope': 'roi'},
                'total': {'volume_um3': 50.0, 'objects': 7, 'pieces_before_unify': 7, 'aggregation': 'fragment_sum', 'mask_scope': 'roi'},
            },
        }
        manifest = {
            'project_name': 'MethodIsoXL',
            'method': self.cur_method,
            'volume_aggregation': 'fragment_sum',
            'mask_scope': 'roi',
            'approved': [self.row],
            'summary': {'roi_count': 1, 'field_count': 1},
        }
        core.atomic_json(run_dir / 'results.json', {'method': self.cur_method, 'results': [res_row]})
        core.atomic_json(run_dir / 'manifest.json', manifest)
        core.atomic_json(run_dir / 'execution_manifest.json', manifest)
        core.atomic_json(run_dir / 'project_snapshot.json', {
            'project_name': 'MethodIsoXL', 'coordinate_system': core.COORDINATES,
            'z_policy': {'mode': 'global', 'range': [1, 8]}, 'fields': [],
        })
        core.atomic_json(run_dir / 'final_verified.json', {
            'complete': True, 'roi_count': 1, 'field_count': 1, 'statistical_unit': 'mouse',
            'volume_aggregation': 'fragment_sum', 'mask_scope': 'roi',
        })
        out_dir = self.tmp / 'xl_out'
        wb_path = Path(excel_delivery.export_workbook(run_dir, output_dir=out_dir))
        rep_path = out_dir / 'verification_report.json'
        rep = json.loads(rep_path.read_text(encoding='utf-8'))
        self.assertEqual(rep['volumeAggregation'], 'fragment_sum')
        self.assertEqual(rep['maskScope'], 'roi')

        wb = openpyxl.load_workbook(wb_path)
        try:
            qc_map = {str(r[0]): r[1] for r in wb['参数与质控'].iter_rows(min_row=3, max_col=2, values_only=True) if r[0]}
            self.assertEqual(qc_map['体积聚合方式'], core.VOLUME_AGGREGATION_LABELS['fragment_sum'])
            self.assertEqual(qc_map['掩膜范围'], core.MASK_SCOPE_LABELS['roi'])
        finally:
            wb.close()

        res_map = {self.row['key']: res_row}
        self.assertTrue(completion_recovery._valid_excel_delivery(run_dir, wb_path, rep_path, results=res_map))

        # Tampering 体积聚合方式 or 掩膜范围 in Excel must fail _valid_excel_delivery
        for target_key in ('体积聚合方式', '掩膜范围'):
            tampered = self.tmp / f'tampered_{target_key}.xlsx'
            shutil.copy2(wb_path, tampered)
            twb = openpyxl.load_workbook(tampered)
            for row in twb['参数与质控'].iter_rows(min_row=3, max_col=2):
                if row[0].value == target_key:
                    row[1].value = 'unify（伪造）'
            twb.save(tampered)
            twb.close()
            self.assertFalse(
                completion_recovery._valid_excel_delivery(run_dir, tampered, rep_path, results=res_map, check_run_copy=False)
            )


if __name__ == '__main__':
    unittest.main(verbosity=2)
