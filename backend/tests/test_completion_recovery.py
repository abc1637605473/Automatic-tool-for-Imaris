"""Focused completed-run checks with disposable statistics and output files."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import shutil
import sys
from types import SimpleNamespace

import analysis_manager
import batch_runner
import core


class CompletedRunTests(unittest.TestCase):
    def setUp(self):
        sandbox = self.enterContext(tempfile.TemporaryDirectory())
        self.data = Path(sandbox)
        self.enterContext(patch.object(core, 'DATA', self.data))
        self.folder = self.data / 'runs' / 'synthetic'
        self.source = self.data / 'dummy.oib'
        self.source.write_bytes(b'synthetic input')
        source_stat = self.source.stat()
        method = dict(confirmed=True, smooth_um=0, automatic_threshold=False,
                      background_subtraction=False, split_touching_objects=False,
                      roles={role: dict(channel=i, protein=role, threshold=1)
                             for i, role in enumerate(('cell', 'compartment', 'target'), 1)})
        roi = [1, 2, 1, 2, 1, 2]
        field = dict(id='F', status='selected', path=str(self.source),
                     source_size=source_stat.st_size, source_mtime_ns=source_stat.st_mtime_ns,
                     source_sha256=core.sha256(self.source), sample={},
                     rois=[dict(id='R', roi=roi, decision='keep')])
        project = dict(method=method, fields=[field])
        self.enterContext(patch.object(core, 'state', return_value=project))
        self.enterContext(patch('sample_registry.report', return_value={'F': {'eligible': True}}))
        self.enterContext(patch.object(analysis_manager, 'LIVE', {'running': False}))
        self.enterContext(patch.object(analysis_manager.local_env, 'load_config',
                                       side_effect=AssertionError('Unexpected Imaris setup')))
        self.row = dict(key='F/R', path=str(self.source), roi=roi)
        self.manifest = self.folder / 'execution_manifest.json'
        self.write(self.manifest, dict(method=method, approved=[self.row], batch_format='field_queue_v1'))
        self.write(self.folder / 'project_snapshot.json', project)
        self.write(self.data / 'latest_analysis.json',
                   dict(status='complete', run_dir=str(self.folder), manifest=str(self.manifest)))
        self.write(self.folder / 'batch_state.json',
                   dict(status='complete', fields=[dict(status='complete', id='F', source=str(self.source), image='original.oib')]))
        job = self.folder / 'field_jobs' / 'F'
        child_path = job / 'execution_manifest.json'
        child_row = dict(self.row, native_roi=roi)
        self.write(child_path, dict(method=method, approved=[child_row]))
        self.final = job / 'field' / 'result.ims'
        self.final.parent.mkdir()
        self.final.write_bytes(b'synthetic verified result')
        self.result = dict(row=child_row, verified=True, engulfed_um3=0, total_um3=0,
                           percent=None, valid=False)
        self.record = self.final.parent / 'field_verified.json'
        self.write(self.record, dict(manifest_sha256=core.sha256(child_path),
                                    final_ims=str(self.final), final_sha256=core.sha256(self.final),
                                    raw_channels_unchanged=True, saved_parameters_verified=True,
                                    results=[self.result]))
        self.write(self.folder / 'final_verified.json',
                   dict(complete=True, manifest_sha256=core.sha256(self.manifest), roi_count=1,
                        field_count=1, fields=[dict(final_ims=str(self.final))]))
        self.aggregate = self.folder / 'results.json'
        self.statistics = dict(method=method, results=[self.result])

    def write(self, path, value):
        core.atomic_json(path, value)

    def start(self, skip=False):
        return analysis_manager.start(skip_completed=skip)

    def test_valid_statistics_are_reused_without_writes(self):
        self.write(self.aggregate, self.statistics)
        with patch.object(core, 'atomic_json', side_effect=AssertionError('Unexpected statistics write')):
            self.assertTrue(self.start()['reused_complete'])

    def test_missing_invalid_or_mismatched_aggregate_is_recovered(self):
        for state in ('missing', 'bad JSON', 'wrong result'):
            with self.subTest(state=state):
                if state == 'bad JSON':
                    self.aggregate.write_text('{', encoding='utf-8')
                elif state == 'wrong result':
                    bad = copy.deepcopy(self.statistics)
                    bad['results'][0]['engulfed_um3'] = 50
                    self.write(self.aggregate, bad)
                result = self.start()
                self.assertTrue(result['reused_complete'])
                self.assertTrue(result['recovered_statistics'])
                self.assertEqual(json.loads(self.aggregate.read_text(encoding='utf-8')), self.statistics)

    def test_unverified_output_requires_repair(self):
        self.final.write_bytes(b'changed')
        self.aggregate.write_text('{', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '需要修复'):
            self.start()
        self.assertEqual(self.aggregate.read_text(encoding='utf-8'), '{')

    def test_missing_verified_record_requires_repair_even_with_aggregate(self):
        self.write(self.aggregate, self.statistics)
        self.record.unlink()
        with self.assertRaisesRegex(ValueError, '需要修复'):
            self.start()

    def test_both_skip_settings_require_verified_statistics(self):
        self.record.unlink()
        for skip in (False, True):
            with self.subTest(skip=skip), self.assertRaisesRegex(ValueError, '需要修复'):
                self.start(skip)

    def test_historical_skip_rehashes_replacement(self):
        project = core.state()
        original = self.source.stat()
        self.source.write_bytes(b'replacement inp')
        import os
        os.utime(self.source, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.assertEqual((self.source.stat().st_size, self.source.stat().st_mtime_ns),
                         (original.st_size, original.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, '登记指纹'):
            batch_runner.find_completed_paths(project)

    def test_historical_unmodified_source_can_match(self):
        project = core.state()
        row = dict(self.result['row'], source_sha256=core.sha256(self.source),
                   candidate_id='R')
        record = json.loads(self.record.read_text(encoding='utf-8'))
        record['results'][0]['row'] = row
        self.write(self.record, record)
        self.write(self.final.parent.parent / 'results.json', self.statistics)
        self.assertEqual(batch_runner.find_completed_paths(project), {str(self.source.resolve())})

    def export(self):
        out = self.data / 'export'
        self.write(self.final.parent.parent / 'final_verified.json',
                   dict(fields=[dict(final_ims=str(self.final))]))
        excel = SimpleNamespace(output_dir_for_run=lambda folder: out)
        with patch.dict(sys.modules, {'excel_delivery': excel}):
            return batch_runner.export_readable_ims(self.folder, {'fields': [{'id': 'F', 'image': 'original.oib'}]})

    def test_independent_copy_and_existing_delivery_preservation(self):
        destination = Path(self.export()['files'][0])
        self.assertFalse(destination.samefile(self.final))
        self.assertEqual(core.sha256(destination), core.sha256(self.final))
        self.final.write_bytes(b'changed after verification')
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.export()
        self.assertEqual(destination.read_bytes(), b'synthetic verified result')

    def test_failed_staging_does_not_publish(self):
        original_copy = shutil.copy2
        def corrupt_copy(source, dest):
            original_copy(source, dest)
            dest.write_bytes(b'bad staged copy')
        with patch.object(batch_runner.shutil, 'copy2', side_effect=corrupt_copy):
            with self.assertRaisesRegex(ValueError, '副本核验失败'):
                self.export()
        self.assertEqual(list((self.data / 'export').rglob('*.ims')), [])
        self.assertEqual(list((self.data / 'export').rglob('*.tmp')), [])

    def test_historic_link_is_reported_and_preserved(self):
        import os
        destination = Path(self.export()['files'][0])
        destination.unlink()
        os.link(self.final, destination)
        self.assertEqual(self.export()['existing_linked_files'], [str(destination)])
        self.assertTrue(destination.samefile(self.final))

    def test_missing_ims_delivery_recovers_without_recomputing(self):
        destination = Path(self.export()['files'][0])
        verification_path = self.folder / 'final_verified.json'
        verification = json.loads(verification_path.read_text(encoding='utf-8'))
        verification['readable_ims'] = {'files': [str(destination)]}
        self.write(verification_path, verification)
        self.write(self.aggregate, self.statistics)
        destination.unlink()
        out = self.data / 'export'
        excel = SimpleNamespace(output_dir_for_run=lambda folder: out)
        with patch.dict(sys.modules, {'excel_delivery': excel}):
            result = self.start()
        self.assertTrue(result['recovered_delivery'])
        self.assertFalse(destination.samefile(self.final))
        self.assertEqual(destination.read_bytes(), self.final.read_bytes())

    def test_excel_journal_exposes_repair_for_historical_selection(self):
        core.atomic_json(self.folder / 'excel_publish_pending.json', {'workbook': 'mock-delivery'})
        self.assertTrue(analysis_manager.repair_status(self.folder)['delivery_only'])
        self.assertTrue(analysis_manager.repair_status(self.folder)['repairable'])
        with patch.object(core, 'state', return_value={'method': {'confirmed': False}, 'fields': []}), \
             patch('completion_recovery.ensure_complete', autospec=True, return_value=(False, True, [])) as repair:
            result = analysis_manager.start(repair=True, run_id=self.folder.name)
        self.assertTrue(result['recovered_delivery'])
        repair.assert_called_once_with(
            {'run_dir': str(self.folder), 'manifest': str(self.manifest)},
            repair_delivery=True, recover_excel_pending=True,
        )
        self.assertFalse(analysis_manager.LIVE.get('starting'))

    def test_ims_failure_after_excel_recovery_retains_delivery_repair(self):
        import completion_recovery

        state_path = self.folder / 'batch_state.json'
        state = json.loads(state_path.read_text(encoding='utf-8'))
        state['status'] = 'exporting'
        self.write(state_path, state)
        excel_journal = self.folder / 'excel_publish_pending.json'
        self.write(excel_journal, {'workbook': 'interrupted'})
        self.write(self.aggregate, self.statistics)
        args = {'manifest': str(self.manifest), 'run_dir': str(self.folder)}

        def publish_workbook(_folder):
            excel_journal.unlink()
            return self.data / 'delivery.xlsx'

        with patch('completion_recovery._delivery', return_value=(False, [])), \
             patch('excel_delivery.export_workbook', side_effect=publish_workbook) as excel, \
             patch('batch_runner.export_readable_ims',
                   side_effect=[OSError('IMS destination unavailable'), {'files': [str(self.final)]}]):
            with self.assertRaisesRegex(OSError, 'IMS destination unavailable'):
                completion_recovery.ensure_complete(args, repair_delivery=True, recover_excel_pending=True)
            self.assertFalse(excel_journal.exists())
            journal = self.folder / completion_recovery.DELIVERY_PENDING
            self.assertTrue(journal.is_file())
            self.assertTrue(analysis_manager.repair_status(self.folder)['delivery_only'])
            # Also cover v0.5.0, which could leave an Excel path with no delivery journal.
            journal.unlink()
            self.assertTrue(analysis_manager.repair_status(self.folder)['repairable'])
            completion_recovery.ensure_complete(args, repair_delivery=True, recover_excel_pending=True)
            excel.assert_called_once()
            self.assertFalse(journal.exists())
            self.assertEqual(json.loads(state_path.read_text(encoding='utf-8'))['status'], 'complete')
            self.assertEqual(analysis_manager.repair_status(self.folder), {})

    def test_missing_workbook_is_published_from_staging_only(self):
        out = self.data / 'delivery'
        target = out / 'deliver.xlsx'
        verification_path = self.folder / 'final_verified.json'
        verification = json.loads(verification_path.read_text(encoding='utf-8'))
        verification['workbook'] = str(target)
        self.write(verification_path, verification)
        self.write(self.aggregate, self.statistics)
        def workbook(folder, staging, name, *, record_in_run):
            self.assertEqual(folder, self.folder)
            self.assertFalse(record_in_run)
            self.assertNotEqual(Path(staging), out)
            result = Path(staging) / name
            result.write_bytes(b'dummy workbook')
            self.write(Path(staging) / 'verification_report.json', {})
            return result
        excel = SimpleNamespace(output_dir_for_run=lambda folder: out, export_workbook=workbook)
        with patch.dict(sys.modules, {'excel_delivery': excel}):
            self.assertTrue(self.start()['recovered_delivery'])
        self.assertEqual(set(out.iterdir()), {target, out / 'verification_report.json'})

    def test_light_lookup_skips_file_hashes(self):
        with patch.object(core, 'sha256', side_effect=AssertionError('unexpected file hash')):
            self.assertEqual(batch_runner.find_completed_paths(core.state(), verify_hashes=False), set())

    def test_legacy_complete_without_batch_state(self):
        parent = json.loads(self.manifest.read_text(encoding='utf-8'))
        parent.pop('batch_format')
        self.write(self.manifest, parent)
        (self.folder / 'batch_state.json').unlink()
        record = json.loads(self.record.read_text(encoding='utf-8'))
        record['manifest_sha256'] = core.sha256(self.manifest)
        record['results'][0]['row'] = self.row
        self.write(self.folder / 'field' / 'field_verified.json', record)
        summary = self.folder / 'final_verified.json'
        metadata = json.loads(summary.read_text(encoding='utf-8'))
        metadata['manifest_sha256'] = core.sha256(self.manifest)
        self.write(summary, metadata)
        self.assertTrue(self.start()['reused_complete'])
