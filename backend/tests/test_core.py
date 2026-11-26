import copy
import json
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core


class CoreChecks(unittest.TestCase):
    def setUp(self):
        self.original_data = core.DATA
        core.DATA = core.ROOT / 'tests' / 'artifacts' / ('unit_' + uuid.uuid4().hex[:10])
        core.DATA.mkdir(parents=True)

    def tearDown(self):
        core.DATA = self.original_data

    def fixture(self):
        p = core.DATA / 'synthetic.ims'
        x,y,z,c = 73,51,5,3
        a = core.np.zeros((z,c,y,x), dtype=core.np.uint16)
        a[2,0,20,30] = 50000
        with core.h5py.File(p,'w') as f:
            im=f.create_group('DataSetInfo/Image')
            for k,v in {'X':str(x),'Y':str(y),'Z':str(z),'Unit':'um','ExtMin0':'1','ExtMax0':str(1+x*.3),'ExtMin1':'2','ExtMax1':str(2+y*.4),'ExtMin2':'3','ExtMax2':str(3+z*1.5)}.items():
                im.attrs[k]=core.np.array(list(v.encode()),dtype='u1').view('S1')
            for ci in range(c):
                f.create_group('DataSetInfo/Channel %d'%ci).attrs['Name']=str('Channel%d'%ci).encode()
                padded=core.np.zeros((8,64,128),dtype=core.np.uint16)
                padded[:z,:y,:x]=a[:,ci]
                f.create_dataset('DataSet/ResolutionLevel 0/TimePoint 0/Channel %d/Data'%ci,data=padded)
        field=core.inspect_source(p)
        field['sample']={'group':'TEST','mouse_id':'synthetic','section_id':'1','field_id':'1'}
        return field,a

    def test_bounds_and_local_z_mapping(self):
        r=[11,40,13,30,2,4]
        self.assertEqual(core.roi_api(r,[73,51,5]),[[10,12,1,0,39,29,3,0]])
        self.assertEqual(core.native_roi(r,[73,51,5],'reversed_verified'),[11,40,13,30,2,4])
        self.assertEqual(core.native_roi([1,73,1,51,1,2],[73,51,5],'reversed_verified'),[1,73,1,51,4,5])
        for bad in [[0,4,1,3,1,2],[1,74,1,3,1,2],[2,1,1,3,1,2],[1.,4,1,3,1,2],[True,4,1,3,1,2]]:
            with self.assertRaises(ValueError):core.roi_api(bad,[73,51,5])
        with self.assertRaises(ValueError):core.native_roi(r,[73,51,5],'unverified')

    def test_non_square_padded_ims_and_high_uint16(self):
        f,a=self.fixture()
        self.assertEqual(f['size_xyz'],[73,51,5])
        core.np.testing.assert_allclose(f['spacing_xyz_um'],[.3,.4,1.5])
        core.np.testing.assert_array_equal(core.read_volume(f),a)
        self.assertEqual(int(core.read_volume(f)[2,0,20,30]),50000)
        result=core.prepare_preview(f)
        self.assertTrue(result['preview_ready'])
        with core.Image.open(core.DATA/'previews'/f['id']/'c1_z3.png') as im:
            self.assertEqual(im.size,(73,51))
            self.assertEqual(im.getpixel((30,20)),255)

    def test_revision_and_global_z(self):
        f,_=self.fixture();s=core.state();s['fields']=[f];core.commit(s)
        s=core.state();p=copy.deepcopy(s)
        p['z_policy']={'mode':'global','range':[1,5]}
        p['fields'][0]['status']='selected'
        p['fields'][0]['rois']=[{'id':'ROI001','roi':[2,20,2,20,1,5],'decision':'keep','z_confirmed':False}]
        saved=core.update(p)
        self.assertTrue(saved['fields'][0]['rois'][0]['z_confirmed'])
        self.assertEqual(saved['fields'][0]['rois'][0]['roi'][4:],[1,5])
        with self.assertRaisesRegex(ValueError,'REVISION_CONFLICT'):core.update(p)
        self.assertTrue(list((core.DATA/'history').glob('*.json')))

    def test_freeze_immutable_and_import_fingerprint(self):
        f,_=self.fixture();f['status']='selected'
        f['rois']=[{'id':'ROI001','roi':[2,20,3,21,2,4],'decision':'keep','z_confirmed':True,'note':'synthetic QA only'},
                   {'id':'ROI002','roi':[30,40,30,40,1,5],'decision':'pending','z_confirmed':False}]
        s=core.state();s['fields']=[f]
        s['z_policy']={'mode':'global','range':[2,4]}
        s['method']['roles']['target']['channel']=1;s['method']['roles']['cell']['channel']=2;s['method']['roles']['compartment']['channel']=3
        s['method']['confirmed']=True;core.commit(s)
        frozen=core.freeze();manifest=json.loads(Path(frozen['manifest']).read_text(encoding='utf-8'))
        self.assertEqual(len(manifest['approved']),1)
        self.assertEqual(manifest['summary']['pending_rois'],1)
        self.assertEqual(manifest['execution_status'],'not_submitted_to_imaris')
        digest=core.sha256(frozen['manifest'])
        draft=core.state();draft['fields'][0]['rois'][0]['roi'][0]=3;core.update(draft)
        self.assertEqual(core.sha256(frozen['manifest']),digest)
        incoming=core.state();incoming['fields'][0]['source_sha256']='wrong'
        with self.assertRaises(ValueError):core.import_review(incoming)
        exports=core.export_review();self.assertTrue(Path(exports['csv']).is_file())
        good=json.loads(Path(exports['json']).read_text(encoding='utf-8'))
        imported=core.import_review(good);self.assertFalse(imported['method']['confirmed'])

    def test_changed_source_and_invalid_method(self):
        f,_=self.fixture();Path(f['path']).write_bytes(b'changed synthetic source')
        with self.assertRaises(ValueError):core.unchanged(f)
        m=core.default_state()['method'];m['roles']['target']['channel']=3
        with self.assertRaises(ValueError):core.validate_method(m,[])


if __name__=='__main__':
    unittest.main(verbosity=2)
