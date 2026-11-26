import copy
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core, directories, field_registry
import test_core


class FieldRegistryChecks(unittest.TestCase):
    def setUp(self):
        self.old = core.DATA
        core.DATA = core.ROOT/'tests/artifacts'/('delete_unit_'+uuid.uuid4().hex[:8])
        core.DATA.mkdir(parents=True)
        s = core.state()
        s['z_policy']['range'] = [1, 5]
        for i, (group, mouse, section) in enumerate([('G','M1','1'), ('G','M1','1'), ('G','M1','2'), ('H','M1','1'), ('G','M2','1')]):
            s['fields'].append({'id':str(i), 'path':str(core.DATA/('source%d.ims'%i)), 'name':'source%d.ims'%i,
                'sample':dict(group=group, mouse_id=mouse, section_id=section, field_id=str(i)),
                'rois':[{'id':'ROI001','decision':'keep','roi':[2,9,2,9,1,5]}], 'size_xyz':[10,10,5]})
        core.commit(s)

    def tearDown(self):
        core.DATA = self.old

    def plan(self, scope='field', id='0'):
        return field_registry.preview(dict(scope=scope, id=id, revision=core.state()['revision']))

    def test_exact_hierarchy_and_restore_lifo(self):
        self.assertEqual(self.plan('mouse')['field_ids'], ['0','1','2'])
        self.assertEqual(self.plan('section')['field_ids'], ['0','1'])
        self.assertEqual(self.plan('field')['field_ids'], ['0'])
        original=copy.deepcopy(core.state()['fields'])
        field_registry.remove(self.plan('section'))
        field_registry.remove(self.plan('field', '2'))
        self.assertEqual([f['id'] for f in core.state()['fields']], ['3','4'])
        for _ in range(2):
            s=core.state();field_registry.restore(dict(revision=s['revision'], batch_id=s['deleted_field_batches'][-1]['id']))
        fields=core.state()['fields']
        self.assertEqual([f['id'] for f in fields], [f['id'] for f in original])
        self.assertEqual([f['rois'][0]['roi'] for f in fields], [f['rois'][0]['roi'] for f in original])
        self.assertTrue(list((core.DATA/'history').glob('*.json')))

    def test_revision_and_count_tamper_rejected_without_changes(self):
        plan=self.plan();before=(core.DATA/'project.json').read_bytes()
        with self.assertRaises(ValueError):field_registry.remove({**plan,'field_ids':['0','1']})
        with self.assertRaises(ValueError):field_registry.remove({**plan,'revision':0})
        self.assertEqual((core.DATA/'project.json').read_bytes(),before)

    def test_source_and_results_untouched_and_rescan_skips(self):
        f,_=test_core.CoreChecks().fixture();s=core.state();s['fields']=[f];core.commit(s)
        result=core.DATA/'frozen_result.ims';result.write_bytes(b'persisted statistics')
        original=Path(f['path']).read_bytes()
        folder=directories.save(core.DATA, formats=['.ims'])
        field_registry.remove(self.plan(id=f['id']))
        # Restrict scanning to the fixture; the result is not a valid IMS input.
        result_before=result.read_bytes()
        report=directories.scan(folder['id'], exclusions_override=[result])
        self.assertEqual((report['added'],report['deleted_skipped']), (0,1))
        with self.assertRaisesRegex(ValueError,'恢复上次删除'):core.register([f['path']])
        self.assertEqual(Path(f['path']).read_bytes(),original)
        self.assertEqual(result.read_bytes(),result_before)
        s=core.state();field_registry.restore(dict(revision=s['revision'],batch_id=s['deleted_field_batches'][-1]['id']))
        self.assertEqual(core.state()['fields'][0]['id'], f['id'])

    def test_scan_commit_rechecks_delete_during_inspection(self):
        f,_=test_core.CoreChecks().fixture();s=core.state();s['fields']=[f];core.commit(s)
        field_registry.remove(self.plan(id=f['id']))
        # A scan prepared the row just before deletion: the commit gate still rejects it.
        folder=directories.save(core.DATA,formats=['.ims'])
        with patch('core.deleted_source_keys',side_effect=[set(),{core.source_key(f['path'])}]),patch('core.inspect_source',return_value=f):
            report=directories.scan(folder['id'],[])
        self.assertEqual(report['added'],0)
        self.assertEqual(report['deleted_skipped'],1)

    def test_restore_global_z_and_reject_invalid_bounds(self):
        field_registry.remove(self.plan())
        s=core.state();s['z_policy']['range']=[2,4];core.commit(s)
        s=core.state();field_registry.restore(dict(revision=s['revision'],batch_id=s['deleted_field_batches'][-1]['id']))
        self.assertEqual(core.state()['fields'][0]['rois'][0]['roi'][4:],[2,4])
        field_registry.remove(self.plan());s=core.state();s['z_policy']['range']=[1,9];core.commit(s)
        before=(core.DATA/'project.json').read_bytes();s=core.state()
        with self.assertRaises(ValueError):field_registry.restore(dict(revision=s['revision'],batch_id=s['deleted_field_batches'][-1]['id']))
        self.assertEqual((core.DATA/'project.json').read_bytes(),before)


if __name__=='__main__':unittest.main(verbosity=2)
