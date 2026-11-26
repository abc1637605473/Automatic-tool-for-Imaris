import copy
import json
import shutil
import sys
import unittest
import uuid
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import core, sample_registry as samples, directories
import test_core


class SampleChecks(unittest.TestCase):
    def setUp(self):
        self.old=core.DATA;core.DATA=core.ROOT/'tests/artifacts'/('sample_unit_'+uuid.uuid4().hex[:8]);core.DATA.mkdir(parents=True)
        self.cfg=samples.validate_config(dict(groups=['ctrl','Demo','Demo-SubA'],separator='-',mouse_parts=1,group_in_name=True,mouse_allowlist=[],section_max=3,field_max=3))
    def tearDown(self):core.DATA=self.old
    def seeded(self):
        field,_=test_core.CoreChecks().fixture();field['name']='Demo-SubA-M02-1-2.ims';field['sample']=dict(group='Demo-SubA',mouse_id='M02',section_id='1',field_id='2');field['status']='selected';field['rois']=[dict(id='ROI001',decision='keep',roi=[2,20,3,21,1,5],z_confirmed=True)]
        state=core.state();state.update(fields=[field],sample_config=self.cfg,z_policy=dict(mode='global',range=[1,5]));core.commit(state);return field
    def test_longest_group_prefix_and_malformed_names(self):
        sample,errors=samples.parse('Demo-SubA-M02-1-2.oib',self.cfg)
        self.assertEqual(sample,dict(group='Demo-SubA',mouse_id='M02',section_id='1',field_id='2'));self.assertFalse(errors)
        for name in ['Demo-M02--1-2.oib','Demo-M02-1-2-3.oib','other-M02-1-2.oib','Demo-M02-0-2.oib','Demo-M02-4-2.oib','Demo-M02-1-x.oib']:
            self.assertTrue(samples.parse(name,self.cfg)[1],name)
        self.assertTrue(samples.parse('Demo-M02-1-2.oib',self.cfg,'ctrl')[1])
        config={**self.cfg,'mouse_allowlist':['M01']};self.assertTrue(samples.parse('Demo-M02-1-2.oib',config)[1])
        config={**self.cfg,'group_in_name':False};self.assertFalse(samples.parse('M02-1-2.oib',config,'Demo')[1]);self.assertTrue(samples.parse('M02-1-2.oib',config)[1])
        config={**self.cfg,'separator':'_','mouse_parts':2};self.assertFalse(samples.parse('Demo-SubA_F_4_1_2.oib',config)[1])
    def test_preview_is_readonly_and_apply_revision_guard(self):
        field=self.seeded();original=core.state();before=(core.DATA/'project.json').read_bytes();source=Path(field['path']).read_bytes()
        plan=samples.preview(dict(revision=original['revision'],scope='all'));self.assertEqual((core.DATA/'project.json').read_bytes(),before)
        updated=samples.apply_preview(dict(revision=original['revision'],preview_id=plan['id'],ids=[field['id']]))
        self.assertEqual(updated['fields'][0]['rois'],field['rois']);self.assertEqual(Path(field['path']).read_bytes(),source)
        with self.assertRaisesRegex(ValueError,'REVISION_CONFLICT'):samples.apply_preview(dict(revision=updated['revision'],preview_id=plan['id'],ids=[field['id']]))
        with self.assertRaises(ValueError):samples.apply_preview(dict(revision=updated['revision'],preview_id='../project',ids=[]))
    def test_duplicate_source_and_manual_correction(self):
        field=self.seeded();s=core.state();duplicate=copy.deepcopy(field);duplicate.update(id='other',name='other.ims',path=str(core.DATA/'other.ims'));duplicate['sample']['section_id']='01';duplicate['sample']['field_id']='02';s['fields'].append(duplicate);core.commit(s)
        self.assertTrue(all(r['needs_review'] for r in samples.report(core.state()).values()))
        state=samples.manual(dict(revision=core.state()['revision'],id=field['id'],sample=field['sample'],primary=True));checks=samples.report(state)
        self.assertTrue(checks[field['id']]['eligible']);self.assertFalse(checks['other']['eligible']);self.assertEqual(state['fields'][0]['rois'],field['rois'])
        changed={**duplicate['sample'],'field_id':'3'};state=samples.manual(dict(revision=state['revision'],id='other',sample=changed));self.assertTrue(samples.report(state)['other']['eligible'])
        self.assertEqual(samples.identity(dict(group='E2',mouse_id='E2-F-4',section_id='01',field_id='2')),samples.identity(dict(group='E2',mouse_id='F-4',section_id='1',field_id='02')))
    def test_freeze_holds_pending_samples_and_retains_roi(self):
        field=self.seeded();s=core.state();bad=copy.deepcopy(field);bad.update(id='bad',name='bad.ims');bad['sample']['field_id']='9';s['fields'].append(bad)
        s['method']['roles']['target']['channel']=1;s['method']['roles']['cell']['channel']=2;s['method']['roles']['compartment']['channel']=3;s['method']['confirmed']=True;core.commit(s)
        out=core.freeze();m=json.loads(Path(out['manifest']).read_text(encoding='utf-8'))
        self.assertEqual([r['key'] for r in m['approved']],[field['id']+'/ROI001']);self.assertEqual(m['summary']['sample_review_pending_fields'],1)
        self.assertEqual(m['sample_review_pending'][0]['id'],'bad');self.assertTrue((Path(out['path'])/'待核对未纳入视野.json').exists());self.assertEqual(core.state()['fields'][1]['rois'],bad['rois'])
        s=core.state();s['fields'][0]['sample']['field_id']='9';core.commit(s)
        with self.assertRaisesRegex(ValueError,'待核对'):core.freeze()
    def test_directory_registration_respects_group_and_preserves_existing(self):
        field=self.seeded();s=core.state();s['fields']=[];core.commit(s);p=core.DATA/'input';p.mkdir();dest=p/'Demo-SubA-M02-1-2.ims';shutil.copy2(field['path'],dest)
        with self.assertRaises(ValueError):directories.save(p,group='unknown')
        source=directories.save(p,formats=['.ims'],group='Demo-SubA');r=directories.scan(source['id'],[]);self.assertEqual(r['added'],1)
        item=core.state()['fields'][0];self.assertEqual(item['sample']['group'],'Demo-SubA');self.assertTrue(samples.report(core.state())[item['id']]['eligible'])
        before=copy.deepcopy(item['sample']);directories.scan(source['id'],[]);self.assertEqual(core.state()['fields'][0]['sample'],before)
    def test_invalid_config(self):
        for cfg in [{**self.cfg,'groups':['Demo','demo']},{**self.cfg,'mouse_parts':True},{**self.cfg,'section_max':0}]:
            with self.assertRaises(ValueError):samples.validate_config(cfg)
    def test_old_manifest_cannot_resume_held_samples(self):
        import analysis_manager
        field=self.seeded();s=core.state();bad=copy.deepcopy(field);bad.update(id='bad',name='bad.ims');bad['sample']['field_id']='9';s['fields'].append(bad);core.commit(s)
        manifest=core.DATA/'old_manifest.json';good={'key':field['id']+'/ROI001'};held={'key':'bad/ROI001'}
        core.atomic_json(manifest,{'approved':[good,held]});self.assertFalse(analysis_manager.manifest_matches_eligible(s,manifest))
        core.atomic_json(manifest,{'approved':[good]});self.assertTrue(analysis_manager.manifest_matches_eligible(s,manifest))
        core.atomic_json(manifest,{'approved':[good,good]});self.assertFalse(analysis_manager.manifest_matches_eligible(s,manifest))

if __name__=='__main__':unittest.main(verbosity=2)
