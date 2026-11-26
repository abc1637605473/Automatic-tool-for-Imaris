import copy
import json
import shutil
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import core, directories, resources, batch_runner
import test_core

class BatchChecks(unittest.TestCase):
 def setUp(self):
  self.old=core.DATA;core.DATA=core.ROOT/'tests/artifacts'/('batch_unit_'+uuid.uuid4().hex[:8]);core.DATA.mkdir(parents=True)
 def tearDown(self):core.DATA=self.old
 def test_metadata_scan_dedup_and_changed_input(self):
  f,a=test_core.CoreChecks().fixture();src=core.DATA/'sources';src.mkdir();p=src/'G-F-1-1-1.ims';shutil.copy2(f['path'],p)
  s=directories.save(src,False,['.ims']);r=directories.scan(s['id'],[]);self.assertEqual(r['added'],1)
  state=core.state();item=state['fields'][0];self.assertIsNone(item['source_sha256']);self.assertFalse(item['preview_ready'])
  item['rois']=[{'id':'R1','roi':[1,10,1,10,1,5],'decision':'keep','z_confirmed':True}];item['status']='selected';core.commit(state)
  again=directories.scan(s['id'],[]);self.assertEqual(again['added'],0);self.assertEqual(again['unchanged'],1);self.assertEqual(core.state()['fields'][0]['rois'],item['rois'])
  registered=core.register([p]);self.assertEqual(len(registered['fields']),1);self.assertEqual(registered['fields'][0]['id'],item['id']);self.assertTrue(registered['fields'][0]['source_sha256'])
  updates=core.prepare_preview(core.state()['fields'][0]);self.assertTrue(updates['source_sha256']);self.assertTrue(updates['preview_ready'])
  p.write_bytes(b'changed QA input');changed=directories.scan(s['id'],[]);self.assertEqual(len(changed['issues']),1);self.assertEqual(core.state()['fields'][0]['rois'],item['rois'])
 def test_resource_limits(self):
  policy=resources.policy();s={'system_disk_free_gb':0,'output_disk_free_gb':0,'available_ram_gb':0,'imaris_ram_gb':100,'cache_gb':100};self.assertEqual(len(resources.violations(s,policy)),5)
  with self.assertRaises(ValueError):resources.save_policy({'max_cache_gb':-1})
 def test_cleanup_keeps_results_and_requires_release(self):
  job=core.DATA/'job';leaf=job/'field';leaf.mkdir(parents=True);(leaf/'field_verified.json').write_text('{}')
  scratch=leaf/'imported_qa.ims';scratch.write_bytes(b'qa');final=leaf/'result_keep.ims';final.write_bytes(b'result')
  self.assertEqual(resources.cleanup(job,'hash',False)['bytes'],0);self.assertTrue(scratch.exists())
  result=resources.cleanup(job,'hash',True);self.assertEqual(result['bytes'],2);self.assertFalse(scratch.exists());self.assertTrue(final.exists())
 def test_unsafe_cleanup_target_rejected(self):
  with self.assertRaises(ValueError):resources.cleanup(core.ROOT.parent,'hash',True)
 def test_held_file_is_not_cleaned(self):
  job=core.DATA/'job';sub=job/'field';sub.mkdir(parents=True);(sub/'field_verified.json').write_text('{}')
  scratch=sub/'imported_lock.ims';scratch.write_bytes(b'QA')
  with scratch.open('rb') as held:self.assertEqual(resources.cleanup(job,'missing',True)['removed'],[])
  self.assertTrue(scratch.exists())
 def test_resource_stop_before_conversion(self):
  f,a=test_core.CoreChecks().fixture();s=core.state();f['status']='selected';f['rois']=[{'id':'R1','roi':[1,10,1,10,1,5],'decision':'keep','z_confirmed':True}];s['fields']=[f];s['z_policy']={'mode':'global','range':[1,5]};s['method']['roles']['target']['channel']=1;s['method']['roles']['cell']['channel']=2;s['method']['roles']['compartment']['channel']=3;s['method']['confirmed']=True;core.commit(s)
  manifest=batch_runner.prepare_batch();low={'system_disk_free_gb':0.,'output_disk_free_gb':100.,'available_ram_gb':8.,'imaris_ram_gb':0.,'cache_gb':0.}
  with patch('resources.sample',return_value=low),patch('batch_runner.convert') as convert:
   with self.assertRaises(RuntimeError):batch_runner.run(manifest,lambda x:None,{},export_excel=False)
   convert.assert_not_called()
  status=json.loads((Path(manifest).parent/'batch_state.json').read_text(encoding='utf-8'));self.assertEqual(status['status'],'failed');self.assertTrue(status['resource_stop_reason'])

if __name__=='__main__':unittest.main(verbosity=2)
