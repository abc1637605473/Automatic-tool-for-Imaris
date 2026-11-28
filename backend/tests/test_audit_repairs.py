
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import analysis_manager
import app
import batch_runner
import core
import resources


class AuditRepairTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(core, 'DATA', self.directory))
        self.enterContext(patch.object(analysis_manager, 'LIVE', {}))

    def test_project_read_errors_never_replace_old_bytes_or_stick_start(self):
        path = self.directory / 'project.json'
        core.atomic_json(path, core.default_state())
        original = path.read_bytes()
        with patch.object(Path, 'read_text', side_effect=PermissionError('locked')), \
             patch.object(core.time, 'sleep'):
            for operation in (core.state, analysis_manager.start, lambda: core.commit(core.default_state())):
                with self.assertRaises(PermissionError):
                    operation()
        with patch.object(Path, 'read_text', side_effect=FileNotFoundError('transient I/O')):
            with self.assertRaises(FileNotFoundError):
                core.state()
        self.assertEqual(original, path.read_bytes())
        self.assertFalse(analysis_manager.LIVE.get('starting'))
        self.assertEqual(list(self.directory.glob('project.json.corrupt.*')), [])

    def test_partial_global_z_edit_synchronizes_other_fields(self):
        state = core.default_state()
        state['z_policy']['range'] = [1, 2]
        sample = {'group': '', 'mouse_id': '', 'section_id': '', 'field_id': ''}
        roi = {'id': 'R1', 'roi': [1, 2, 1, 2, 1, 2], 'decision': 'keep', 'z_confirmed': True}
        state['fields'] = [
            {'id': name, 'status': 'selected', 'sample': sample, 'size_xyz': [4, 4, length],
             'rois': [copy.deepcopy(roi)], 'next_roi_number': 2}
            for name, length in (('thin', 2), ('deep', 4))
        ]
        payload = dict(revision=state['revision'], method=state['method'],
                       fields=[{**state['fields'][0], 'rois': [], 'status': 'unreviewed'}],
                       z_policy={'mode': 'global', 'range': [1, 4]})
        with patch.object(core, 'validate_method', side_effect=lambda method, fields: copy.deepcopy(method)):
            result = core.apply_edits(state, payload)
        self.assertEqual(result['fields'][1]['rois'][0]['roi'][4:], [1, 4])
        self.assertEqual(payload['fields'][0]['rois'], [])

    def test_async_register_cannot_commit_after_batch_starts(self):
        core.atomic_json(self.directory / 'project.json', core.default_state())
        original = (self.directory / 'project.json').read_bytes()
        def inspect(_path):
            analysis_manager.LIVE['starting'] = True
            return {}
        with patch.object(core, 'inspect_source', side_effect=inspect):
            with self.assertRaisesRegex(ValueError, '原图添加未保存'):
                core.register(['synthetic'])
        self.assertEqual((self.directory / 'project.json').read_bytes(), original)

    def test_save_while_busy_keeps_confirmed_method(self):
        state = core.default_state()
        state['method'].update(confirmed=True, confirmed_at='reference', template_defaults_acknowledged=True)
        core.atomic_json(self.directory / 'project.json', state)
        payload = copy.deepcopy(state)
        payload['method'].update(confirmed=False, confirmed_at=None, template_defaults_acknowledged=False)
        analysis_manager.LIVE['running'] = True
        result = app._post_save(None, payload)['state']['method']
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['confirmed_at'], 'reference')

    def test_legacy_manifest_profile_requires_agreeing_verified_stages(self):
        folder = self.directory / 'run'
        job = folder / 'field_jobs' / 'one'
        manifest = {'method': {}}
        core.atomic_json(job / 'execution_manifest.json', manifest)
        stage = {'aggregation': core.VOLUME_AGGREGATION, 'objects': 4, 'pieces_before_unify': 4}
        record = {'saved_parameters_verified': True, 'raw_channels_unchanged': True,
                  'manifest_sha256': core.sha256(job / 'execution_manifest.json'),
                  'results': [{'stages': {key: dict(stage) for key in ('cell', 'compartment', 'engulfed', 'total')}}]}
        path = job / 'field' / 'field_verified.json'
        core.atomic_json(path, record)
        self.assertEqual(batch_runner.frozen_execution_profile(folder, manifest),
                         core.execution_method_profile(core.default_state()['method']))
        record['results'][0]['stages']['total'].pop('aggregation')
        core.atomic_json(path, record)
        self.assertEqual(batch_runner.frozen_execution_profile(folder, manifest)['volume_aggregation'],
                         core.LEGACY_VOLUME_AGGREGATION)

    def test_imaris_recycle_keeps_unverified_and_still_active_instances(self):
        session = self.directory / 'runtime' / 'native_session.json'
        core.atomic_json(session, {'pid': 101, 'creation_filetime': 900})
        before = session.read_bytes()
        with patch.object(analysis_manager, 'ROOT', self.directory), \
             patch.object(analysis_manager, '_process_creation_filetime', return_value=900), \
             patch.object(analysis_manager.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'E_IMARIS_RECYCLE_UNSAFE'):
                analysis_manager.recycle_native_session(force_kill=True)
            run.assert_not_called()
        self.assertEqual(session.read_bytes(), before)

    def test_resource_policy_honors_boolean_and_integral_frequency(self):
        for setting in ({'cleanup_intermediates': 'false'}, {'recycle_every_n_fields': 0.5}, {'unknown': 1}):
            with self.assertRaisesRegex(ValueError, 'E_RESOURCE_LIMIT'):
                resources.save_policy(setting)
        self.assertEqual(resources.save_policy({'recycle_every_n_fields': 0})['recycle_every_n_fields'], 0)
