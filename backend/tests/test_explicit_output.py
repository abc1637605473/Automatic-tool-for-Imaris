import copy
import json
import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import batch_runner
import core
import excel_delivery
from engine import output_route


class ExplicitOutputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(output_route, 'WORK', self.tmp))
        self.enterContext(patch.object(core, 'DATA', self.tmp / 'data'))
        core.DATA.mkdir()
        self.destination = self.tmp / 'destination'
        self.destination.mkdir()

    def test_exclusive_reservation(self):
        def attempt(_):
            try:
                return output_route.reserve(self.destination, [])
            except (FileExistsError, ValueError):
                return None
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, range(2)))
        self.assertEqual(results.count(self.destination / 'batch'), 1)
        self.assertEqual(results.count(None), 1)

    def test_source_overlap_and_nonempty_destination(self):
        with self.assertRaises(ValueError):
            output_route.reserve(self.destination, [{'path': str(self.destination / 'image.oib')}])
        file = self.destination / 'previous.xlsx'
        file.write_bytes(b'original')
        with self.assertRaises(ValueError):
            output_route.reserve(self.destination, [])
        self.assertEqual(file.read_bytes(), b'original')

    def test_explicit_and_default_delivery(self):
        import test_core
        template, _ = test_core.CoreChecks().fixture()
        state = core.state()
        state['method']['roles']['cell']['channel'] = 2
        state['method']['roles']['compartment']['channel'] = 3
        state['method']['roles']['target']['channel'] = 1
        state['method']['confirmed'] = True
        state['z_policy']['range'] = [1, 5]
        for index in range(7):
            field = copy.deepcopy(template)
            path = core.DATA / ('sample_%d.ims' % index)
            shutil.copy2(template['path'], path)
            field.update(path=str(path), id=str(index), source_mtime_ns=path.stat().st_mtime_ns)
            field['sample']['field_id'] = str(index+1)
            if index < 5:
                field.update(status='selected', rois=[dict(id='new', roi=[2,20,3,21,1,5], decision='keep', z_confirmed=True)])
            state['fields'].append(field)
        core.commit(state)
        default = Path(core.freeze()['path'])
        self.assertEqual(default.parent, core.DATA/'runs')
        self.assertEqual(excel_delivery.output_dir_for_run(default).parent, excel_delivery.TOOL_ROOT/'outputs')
        with patch.object(batch_runner,'find_completed_paths',side_effect=AssertionError('unexpected historical scan')):
            manifest = Path(batch_runner.prepare_batch(skip_completed=True, output_dir=self.destination))
        batch = manifest.parent
        self.assertEqual(batch, self.destination/'batch')
        data = json.loads(manifest.read_text(encoding='utf8'))
        self.assertEqual([r['key'] for r in data['approved']], [str(i)+'/new' for i in range(5)])
        self.assertEqual(excel_delivery.output_dir_for_run(batch), batch/'delivery')
        with patch.dict(os.environ, MOAB2_RUN_OUTPUT=str(batch)):
            self.assertTrue(output_route.worker_path(batch/'field_jobs'/'f'/'result.ims'))
            self.assertFalse(output_route.worker_path(self.destination/'other.ims'))

    def test_real_delivery_in_reserved_batch(self):
        from test_excel_scalability import write_fixture, RUN
        write_fixture()
        folder = output_route.reserve(self.destination, [])
        for name in ('results.json','final_verified.json','manifest.json','project_snapshot.json'):
            shutil.copy2(RUN/name, folder/name)
        manifest = json.loads((folder/'manifest.json').read_text(encoding='utf8'))
        core.atomic_json(folder/'manifest.json', dict(manifest, output_batch=str(folder)))
        book = Path(excel_delivery.export_workbook(folder))
        self.assertEqual(book.parent, folder/'delivery')
        report = json.loads((book.parent/'verification_report.json').read_text(encoding='utf8'))
        self.assertEqual(report['savedWorkbookPath'], str(book))
        job = folder/'field_jobs'/'field1'
        source = job/'field'/'result.ims'
        source.parent.mkdir(parents=True)
        source.write_bytes(b'synthetic result')
        record = dict(final_ims=str(source), final_sha256=core.sha256(source),
                      saved_parameters_verified=True, raw_channels_unchanged=True)
        core.atomic_json(source.parent/'field_verified.json', record)
        core.atomic_json(job/'final_verified.json', {'fields':[record]})
        result = batch_runner.export_readable_ims(folder, {'fields':[{'id':'field1','image':'sample.oib'}]})
        dest = Path(result['files'][0])
        self.assertTrue(dest.is_relative_to(folder/'delivery'))
        self.assertFalse(dest.samefile(source))
        self.assertEqual(core.sha256(dest), record['final_sha256'])
