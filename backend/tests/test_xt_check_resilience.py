"""Regression tests for ImarisXT cold-start scene ordering, alias pre-creation, and retry resilience."""
import copy
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_fake_xt_worker(tmp_root):
    fake_imaris_lib = types.SimpleNamespace()
    fake_imaris = types.SimpleNamespace(tType=types.SimpleNamespace(eTypeUInt16='u16'))
    cfg = {
        'temp': str(tmp_root / 'runtime' / 'temp'),
        'imaris_install': str(tmp_root),
        'python_modern': sys.executable,
    }
    with patch.dict(os.environ), \
         patch.dict(sys.modules, {'ImarisLib': fake_imaris_lib, 'Imaris': fake_imaris}), \
         patch('engine.local_env.ROOT', tmp_root), \
         patch('engine.native_paths.ROOT', tmp_root), \
         patch('engine.native_paths.RECORD', tmp_root / 'runtime' / 'native_alias.json'), \
         patch('engine.native_paths.native', side_effect=str), \
         patch('engine.local_env.load_config', return_value=cfg), \
         patch('engine.local_env.is_valid_imaris_install', return_value=True):
        sys.modules.pop('engine.xt_worker', None)
        xt_worker = importlib.import_module('engine.xt_worker')
    return xt_worker, fake_imaris_lib, fake_imaris


class _FakeDataSet:
    def __init__(self, ops):
        self.ops = ops
        self.created = None
        self.extents = {}
        self.voxels = None

    def Create(self, dtype, x, y, z, c, t):
        self.created = (dtype, x, y, z, c, t)
        self.ops.append(('Create', self.created))

    def SetExtendMinX(self, v):
        self.extents['min_x'] = v

    def SetExtendMaxX(self, v):
        self.extents['max_x'] = v

    def SetExtendMinY(self, v):
        self.extents['min_y'] = v

    def SetExtendMaxY(self, v):
        self.extents['max_y'] = v

    def SetExtendMinZ(self, v):
        self.extents['min_z'] = v

    def SetExtendMaxZ(self, v):
        self.extents['max_z'] = v

    def SetDataVolumeAs1DArrayShorts(self, vals, c, t):
        self.voxels = (list(vals), c, t)
        self.ops.append(('SetVoxels', len(vals)))


class _FakeContainer:
    def __init__(self, ops):
        self.ops = ops
        self.name = None
        self.children = []

    def SetName(self, name):
        self.name = name

    def AddChild(self, child, idx):
        self.children.append((child, idx))
        self.ops.append(('AddChild', getattr(child, 'name', None)))


class _FakeSurface:
    def __init__(self, pieces=2):
        self.name = None
        self.pieces = pieces
        self.selected = []

    def SetName(self, name):
        self.name = name

    def GetName(self):
        return self.name

    def GetNumberOfSurfaces(self):
        return self.pieces

    def SetSelectedIndices(self, idxs):
        self.selected = list(idxs)


class XtCheckResilienceTests(unittest.TestCase):
    def setUp(self):
        short_base = Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'Temp'
        short_base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='m2_xt_', dir=str(short_base))))
        (self.tmp / 'runtime' / 'temp').mkdir(parents=True, exist_ok=True)
        (self.tmp / 'Start-Imaris-Local.ps1').write_text('# stub\n', encoding='utf-8')

    def test_reset_idle_scene_sets_dataset_before_surpass_scene(self):
        xt_worker, _lib, fake_imaris = _load_fake_xt_worker(self.tmp)
        ops = []
        created_datasets = []
        created_scenes = []

        def make_ds():
            ds = _FakeDataSet(ops)
            created_datasets.append(ds)
            return ds

        def make_scene():
            sc = _FakeContainer(ops)
            created_scenes.append(sc)
            return sc

        app = types.SimpleNamespace(
            GetFactory=lambda: types.SimpleNamespace(
                CreateDataSet=make_ds,
                CreateDataContainer=make_scene,
            ),
            SetDataSet=lambda ds: ops.append(('SetDataSet', ds)),
            SetSurpassScene=lambda sc: ops.append(('SetSurpassScene', sc.name)),
        )

        with patch.object(xt_worker, 'Imaris', fake_imaris):
            xt_worker._reset_idle_scene(app)

        ds = created_datasets[0]
        self.assertEqual(ds.created, ('u16', 2, 2, 2, 1, 1))
        self.assertEqual(
            ds.extents,
            {'min_x': 0.0, 'max_x': 2.0, 'min_y': 0.0, 'max_y': 2.0, 'min_z': 0.0, 'max_z': 2.0},
        )
        self.assertEqual(ds.voxels, ([0] * 8, 0, 0))
        op_names = [name for name, _val in ops]
        self.assertLess(op_names.index('SetDataSet'), op_names.index('SetSurpassScene'))

    def test_build_calibration_scene_sets_dataset_before_surpass_scene(self):
        xt_worker, _lib, fake_imaris = _load_fake_xt_worker(self.tmp)
        ops = []
        scene_holder = {}
        surf = _FakeSurface(pieces=2)

        def make_scene():
            sc = _FakeContainer(ops)
            scene_holder['scene'] = sc
            return sc

        app = types.SimpleNamespace(
            GetFactory=lambda: types.SimpleNamespace(
                CreateDataSet=lambda: _FakeDataSet(ops),
                CreateDataContainer=make_scene,
            ),
            GetDataSet=lambda: 'ds_active',
            GetSurpassScene=lambda: scene_holder['scene'],
            SetDataSet=lambda ds: ops.append(('SetDataSet', ds)),
            SetSurpassScene=lambda sc: ops.append(('SetSurpassScene', sc.name)),
            SetSurpassSelection=lambda s: ops.append(('SetSurpassSelection', s.name)),
            GetImageProcessing=lambda: types.SimpleNamespace(
                DetectSurfaces=lambda *_a: (ops.append(('DetectSurfaces', None)) or surf),
            ),
        )

        with patch.object(xt_worker, 'Imaris', fake_imaris):
            s, pieces = xt_worker._build_calibration_scene(app)

        self.assertIs(s, surf)
        self.assertEqual(pieces, 2)
        op_names = [name for name, _val in ops]
        self.assertLess(op_names.index('SetDataSet'), op_names.index('SetSurpassScene'))
        self.assertLess(op_names.index('SetSurpassScene'), op_names.index('DetectSurfaces'))

    def test_xt_check_main_sets_dataset_before_detect_then_resets_idle(self):
        xt_worker, _lib, fake_imaris = _load_fake_xt_worker(self.tmp)
        ops = []
        active_ds = {'val': None}
        created_datasets = []

        def make_ds():
            ds = _FakeDataSet(ops)
            created_datasets.append(ds)
            return ds

        def set_ds(ds):
            active_ds['val'] = ds
            ops.append(('SetDataSet', len(created_datasets)))

        def detect(ds, *_args):
            ops.append(('DetectSurfaces', ds is active_ds['val']))
            return _FakeSurface(pieces=1)

        app = types.SimpleNamespace(
            GetVersion=lambda: 'Imaris x64 10.1.0',
            GetFactory=lambda: types.SimpleNamespace(
                CreateDataSet=make_ds,
                CreateDataContainer=lambda: _FakeContainer(ops),
            ),
            SetDataSet=set_ds,
            GetDataSet=lambda: active_ds['val'],
            SetSurpassScene=lambda sc: ops.append(('SetSurpassScene', sc.name)),
            GetImageProcessing=lambda: types.SimpleNamespace(DetectSurfaces=detect),
        )
        fake_lib = types.SimpleNamespace(
            ImarisLib=lambda: types.SimpleNamespace(
                GetApplication=lambda _id: app,
                Disconnect=lambda: ops.append(('Disconnect', True)),
            )
        )

        with patch.object(xt_worker, 'ROOT', self.tmp), \
             patch.object(xt_worker, 'Imaris', fake_imaris), \
             patch.object(xt_worker, 'ImarisLib', fake_lib), \
             patch.object(sys, 'argv', ['xt_worker.py', 'xt-check']):
            xt_worker.main()

        self.assertEqual(created_datasets[0].voxels[0], [0, 0, 0, 0, 0, 0, 0, 2500])
        self.assertEqual(created_datasets[1].voxels[0], [0] * 8)
        op_names = [name for name, _val in ops]
        self.assertLess(op_names.index('SetDataSet'), op_names.index('DetectSurfaces'))
        self.assertIn(('DetectSurfaces', True), ops)
        self.assertGreater(op_names.index('SetSurpassScene'), op_names.index('DetectSurfaces'))

    def test_ensure_managed_imaris_calls_alias_before_launch_and_sleeps_when_fresh(self):
        from engine import calibration

        events = []
        sleeps = []
        cfg = {
            'imaris_install': str(self.tmp / 'Imaris 10.1.0'),
            'python37': str(self.tmp / 'py37.exe'),
            'temp': str(self.tmp / 'runtime' / 'temp'),
        }
        win_seq = iter([[], [{'pid': 4242, 'hwnd': 100, 'title': 'Imaris x64 10.1', 'client_size': [1000, 700]}]])

        def fake_ensure_alias(allow_fallback=True):
            events.append(('ensure_alias', allow_fallback))
            return {}

        def fake_load_config(persist=False):
            events.append(('load_config', persist))
            return cfg

        def fake_run(cmd, **_kwargs):
            cmd_str = ' '.join(str(c) for c in cmd)
            if 'Start-Imaris-Local.ps1' in cmd_str:
                events.append(('start_ps1', cmd_str))
                return subprocess.CompletedProcess(cmd, 0, stdout=b'', stderr=b'')
            if 'inspect' in cmd_str:
                events.append(('inspect', cmd_str))
                return subprocess.CompletedProcess(cmd, 0, stdout=b'[{"app_id": 0}]', stderr=b'')
            raise AssertionError('Unexpected subprocess command: ' + cmd_str)

        with patch.object(calibration, 'ROOT', self.tmp), \
             patch.object(calibration.native_paths, 'ensure_alias', side_effect=fake_ensure_alias), \
             patch.object(calibration.local_env, 'load_config', side_effect=fake_load_config), \
             patch.object(calibration.local_env, 'check_xt_python', return_value=None), \
             patch.object(calibration.local_env, 'is_valid_imaris_install', return_value=True), \
             patch.object(calibration, 'native_windows', side_effect=lambda **_kw: next(win_seq)), \
             patch.object(calibration, '_imaris_process_running', return_value=False), \
             patch.object(calibration, 'binding', return_value={'pid': 4242, 'hwnd': 100, 'client_size': [1000, 700], 'dpi': 96}), \
             patch.object(calibration.subprocess, 'run', side_effect=fake_run), \
             patch.object(calibration.time, 'sleep', side_effect=lambda s: sleeps.append(s)):
            pid, got_cfg = calibration.ensure_managed_imaris(allow_existing_if_matching=True, require_window=False)

        self.assertEqual(pid, 4242)
        self.assertIs(got_cfg, cfg)
        names = [e[0] for e in events]
        self.assertEqual(names[:4], ['ensure_alias', 'load_config', 'start_ps1', 'inspect'])
        self.assertIn(1.5, sleeps)

    def test_run_xt_check_retries_once_after_transient_crash(self):
        from engine import calibration

        cfg = {
            'imaris_install': str(self.tmp / 'Imaris 10.1.0'),
            'python37': str(self.tmp / 'py37.exe'),
        }
        attempts = [
            (101, cfg, subprocess.CompletedProcess(['py37'], 1, stdout=b'Ice.ConnectionLostException: Unknown error')),
            (202, cfg, subprocess.CompletedProcess(['py37'], 0, stdout=b'{"xt_ok": true, "version": "Imaris x64 10.1.0"}')),
        ]
        ensure_calls = []

        def fake_once():
            ensure_calls.append(len(ensure_calls) + 1)
            return attempts[len(ensure_calls) - 1]

        with patch.object(calibration, 'ROOT', self.tmp), \
             patch.object(calibration, '_run_xt_check_once', side_effect=fake_once), \
             patch.object(calibration, '_imaris_process_running', return_value=False), \
             patch.object(calibration.time, 'sleep', return_value=None):
            record = calibration.run_xt_check()

        self.assertEqual(len(ensure_calls), 2)
        self.assertTrue(record['xt_ok'])
        self.assertEqual(record['pid'], 202)
        saved = json.loads((self.tmp / 'runtime' / 'xt_check.json').read_text(encoding='utf-8'))
        self.assertTrue(saved['xt_ok'])
        self.assertEqual(saved['pid'], 202)

    def test_start_imaris_local_ps1_alias_workdir_ice_cleanup_and_encoding(self):
        ps1 = ROOT / 'Start-Imaris-Local.ps1'
        raw = ps1.read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf'), 'Start-Imaris-Local.ps1 must have UTF-8 BOM')
        self.assertIn(b'\r\n', raw)
        text = raw.decode('utf-8-sig')
        self.assertIn('engine\\native_paths.py', text)
        self.assertIn('$imarisWorkDir = Get-ImarisNativePath $imarisWorkspace', text)
        self.assertIn('-WorkingDirectory $imarisWorkDir', text)
        self.assertIn('Get-Process -Name ImarisServerIce', text)
        self.assertIn('Stop-Process -Force', text)
        if os.name == 'nt':
            ps_cmd = (
                "$e = $null; "
                "$null = [System.Management.Automation.Language.Parser]::ParseFile($env:TARGET_PS1, [ref]$null, [ref]$e); "
                "if ($e -and $e.Count -gt 0) { $e | ForEach-Object { $_.Message }; exit 1 }"
            )
            env = os.environ.copy()
            env['TARGET_PS1'] = str(ps1)
            res = subprocess.run(
                ['powershell.exe', '-NoProfile', '-Command', ps_cmd],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            self.assertEqual(res.returncode, 0, res.stdout.decode('utf-8', 'replace'))

    def test_reset_idle_scene_detach_file_saves_and_cleans_old_idle_files(self):
        xt_worker, _lib, fake_imaris = _load_fake_xt_worker(self.tmp)
        temp_dir = self.tmp / 'runtime' / 'temp'
        old_idle = temp_dir / 'batch_idle_old111.ims'
        old_idle.write_bytes(b'x' * 2048)
        ops = []
        active_file = {'path': str(self.tmp / 'result_old.ims')}

        def fake_save(dest, _fmt):
            p = Path(dest)
            p.write_bytes(b'i' * 2048)
            active_file['path'] = str(p)
            ops.append(('FileSave', str(p)))

        app = types.SimpleNamespace(
            GetFactory=lambda: types.SimpleNamespace(
                CreateDataSet=lambda: _FakeDataSet(ops),
                CreateDataContainer=lambda: _FakeContainer(ops),
            ),
            SetDataSet=lambda ds: ops.append(('SetDataSet', ds)),
            SetSurpassScene=lambda sc: ops.append(('SetSurpassScene', sc.name)),
            FileSave=fake_save,
            GetCurrentFileName=lambda: active_file['path'],
        )

        with patch.object(xt_worker, 'ROOT', self.tmp), \
             patch.object(xt_worker, 'native', side_effect=str), \
             patch.object(xt_worker, 'Imaris', fake_imaris):
            idle_out = xt_worker._reset_idle_scene(app, detach_file=True)

        self.assertIsNotNone(idle_out)
        self.assertTrue(Path(idle_out).is_file())
        self.assertFalse(old_idle.exists())
        self.assertTrue(os.path.samefile(active_file['path'], idle_out))
        op_names = [n for n, _v in ops]
        self.assertLess(op_names.index('SetSurpassScene'), op_names.index('FileSave'))

    def test_release_mode_records_detached_to_and_rejects_still_active_file(self):
        xt_worker, _lib, fake_imaris = _load_fake_xt_worker(self.tmp)
        job_dir = self.tmp / 'work' / 'job1'
        field_dir = job_dir / 'field'
        field_dir.mkdir(parents=True, exist_ok=True)
        final_ims = field_dir / 'sample_result_abcd.ims'
        final_ims.write_bytes(b'r' * 2048)
        manifest_path = job_dir / 'execution_manifest.json'
        manifest_path.write_text(json.dumps({'method': {'roles': {}, 'smooth_um': 0.2}, 'approved': []}), encoding='utf-8')
        (field_dir / 'field_pending_verification.json').write_text(
            json.dumps({'final_ims': str(final_ims), 'results': []}),
            encoding='utf-8',
        )

        ops = []
        active_file = {'path': str(final_ims)}
        small_ds = types.SimpleNamespace(GetSizeX=lambda: 2, GetSizeY=lambda: 2, GetSizeZ=lambda: 2)

        def fake_save(dest, _fmt):
            Path(dest).write_bytes(b'i' * 2048)
            active_file['path'] = dest

        app_ok = types.SimpleNamespace(
            GetVersion=lambda: 'Imaris x64 10.1.0',
            GetFactory=lambda: types.SimpleNamespace(
                CreateDataSet=lambda: _FakeDataSet(ops),
                CreateDataContainer=lambda: _FakeContainer(ops),
            ),
            SetDataSet=lambda _ds: None,
            GetDataSet=lambda: small_ds,
            SetSurpassScene=lambda _sc: None,
            FileSave=fake_save,
            GetCurrentFileName=lambda: active_file['path'],
        )
        fake_lib_ok = types.SimpleNamespace(
            ImarisLib=lambda: types.SimpleNamespace(
                GetApplication=lambda _id: app_ok,
                Disconnect=lambda: None,
            )
        )

        with patch.object(xt_worker, 'ROOT', self.tmp), \
             patch.object(xt_worker, 'native', side_effect=str), \
             patch.object(xt_worker, 'worker_path', return_value=True), \
             patch.object(xt_worker, 'Imaris', fake_imaris), \
             patch.object(xt_worker, 'ImarisLib', fake_lib_ok), \
             patch.object(sys, 'argv', ['xt_worker.py', 'release', '--manifest', str(manifest_path)]):
            xt_worker.main()

        released = json.loads((job_dir / 'released.json').read_text(encoding='utf-8'))
        self.assertTrue(released['dataset_released'])
        self.assertTrue(os.path.samefile(released['saved_file'], str(final_ims)))
        self.assertFalse(os.path.samefile(released['detached_to'], str(final_ims)))
        self.assertIn('batch_idle_', released['detached_to'])

        # If GetCurrentFileName stays stuck on active result file after _reset_idle_scene, release fails closed.
        app_stuck = types.SimpleNamespace(
            GetVersion=lambda: 'Imaris x64 10.1.0',
            GetDataSet=lambda: small_ds,
            GetCurrentFileName=lambda: str(final_ims),
        )
        fake_lib_stuck = types.SimpleNamespace(
            ImarisLib=lambda: types.SimpleNamespace(
                GetApplication=lambda _id: app_stuck,
                Disconnect=lambda: None,
            )
        )
        with patch.object(xt_worker, 'ROOT', self.tmp), \
             patch.object(xt_worker, 'worker_path', return_value=True), \
             patch.object(xt_worker, '_reset_idle_scene', return_value=str(self.tmp / 'runtime/temp/idle.ims')), \
             patch.object(xt_worker, 'ImarisLib', fake_lib_stuck), \
             patch.object(sys, 'argv', ['xt_worker.py', 'release', '--manifest', str(manifest_path)]):
            with self.assertRaisesRegex(RuntimeError, 'E_XT_RELEASE_FAILED'):
                xt_worker.main()

    def _write_ims(self, path, channels=4, shape_zyx=(4, 16, 16), value=100):
        z, y, x = shape_zyx
        with h5py.File(path, 'w') as f:
            im = f.create_group('DataSetInfo/Image')
            for k, v in {'X': str(x), 'Y': str(y), 'Z': str(z), 'Unit': 'um', 'ExtMin0': '0', 'ExtMax0': str(x), 'ExtMin1': '0', 'ExtMax1': str(y), 'ExtMin2': '0', 'ExtMax2': str(z)}.items():
                im.attrs[k] = np.array(list(v.encode()), dtype='u1').view('S1')
            for ci in range(channels):
                f.create_group('DataSetInfo/Channel %d' % ci).attrs['Name'] = ('Ch%d' % ci).encode()
                arr = np.full((z, y, x), value + ci, dtype=np.uint16)
                f.create_dataset('DataSet/ResolutionLevel 0/TimePoint 0/Channel %d/Data' % ci, data=arr)

    def test_verify_run_reports_missing_and_shrunk_channels_on_idle_overwrite(self):
        import core
        from engine import verify_run

        src = self.tmp / 'conv.ims'
        final = self.tmp / 'final.ims'
        self._write_ims(src, channels=4, shape_zyx=(4, 16, 16))
        # Case 1: overwritten with 1-channel 2x2x2 idle IMS -> channel 1 size mismatch (< 4x16x16)
        self._write_ims(final, channels=1, shape_zyx=(2, 2, 2), value=0)

        run_dir = self.tmp / 'run'
        field_dir = run_dir / 'field'
        field_dir.mkdir(parents=True)
        src_hash = core.sha256(src)
        method = copy.deepcopy(core.default_state()['method'])
        row = {
            'key': 'f1/ROI001', 'image': 'conv.ims', 'path': str(src),
            'group': 'WT', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '1',
            'candidate_id': 'ROI001', 'roi': [1, 8, 1, 8, 1, 4],
            'native_roi': [1, 8, 1, 8, 1, 4], 'size_xyz': [16, 16, 4],
            'converted_source': str(src), 'converted_sha256': src_hash,
            'native_metadata': {'id': 'field', 'channels': ['C0', 'C1', 'C2', 'C3']},
        }
        man_path = run_dir / 'execution_manifest.json'
        core.atomic_json(man_path, {'method': method, 'approved': [row], 'summary': {'roi_count': 1, 'field_count': 1, 'pending_rois': 0}})
        core.atomic_json(field_dir / 'field_pending_verification.json', {
            'manifest_sha256': core.sha256(man_path), 'final_ims': str(final),
            'results': [{'row': row, 'engulfed_um3': 1.0, 'total_um3': 2.0, 'percent': 50.0, 'valid': True}],
        })

        with patch.object(verify_run, 'read_surfaces', return_value=[]):
            with self.assertRaisesRegex(ValueError, r'E_VERIFY_RAW_CHANNEL.*尺寸不匹配'):
                verify_run.verify(man_path, update_latest=False)

        # Case 2: Channel 0 matches dimensions & voxels, Channel 1 missing -> clear missing-channel error
        self._write_ims(final, channels=1, shape_zyx=(4, 16, 16), value=100)
        with patch.object(verify_run, 'read_surfaces', return_value=[]):
            with self.assertRaisesRegex(ValueError, r'E_VERIFY_RAW_CHANNEL.*通道 2 在结果 IMS 中缺失'):
                verify_run.verify(man_path, update_latest=False)

    def test_incomplete_batch_damaged_field_marks_needs_repair_verify_batch_and_repair_start(self):
        import analysis_manager
        import batch_runner
        import core
        from engine import output_route

        data_dir = self.tmp / 'data'
        data_dir.mkdir(parents=True, exist_ok=True)
        src1 = self.tmp / 'E2-M1-1-1.ims'
        src2 = self.tmp / 'E2-M1-1-2.ims'
        self._write_ims(src1, channels=4, shape_zyx=(4, 16, 16), value=10)
        self._write_ims(src2, channels=4, shape_zyx=(4, 16, 16), value=20)

        with patch.object(core, 'ROOT', self.tmp), \
             patch.object(core, 'DATA', data_dir), \
             patch.object(analysis_manager, 'ROOT', self.tmp), \
             patch.object(output_route, 'WORK', self.tmp / 'work'):
            method = copy.deepcopy(core.default_state()['method'])
            method['roles']['target']['channel'] = 1
            method['roles']['cell']['channel'] = 2
            method['roles']['compartment']['channel'] = 3
            method['confirmed'] = True
            f1 = core.inspect_source(src1, fingerprint=True)
            f2 = core.inspect_source(src2, fingerprint=True)
            for idx, f in enumerate((f1, f2), start=1):
                f['sample'] = {'group': 'E2', 'mouse_id': 'M1', 'section_id': '1', 'field_id': str(idx)}
                f['status'] = 'selected'
                f['rois'] = [{'id': 'ROI001', 'roi': [2, 10, 2, 10, 1, 4], 'decision': 'keep', 'z_confirmed': True}]
            st = core.default_state()
            st['project_name'] = 'IncompleteRepairTest'
            st['sample_config'] = {
                'organization_mode': 'hierarchy', 'groups': ['E2'], 'separator': '-',
                'mouse_parts': 1, 'group_in_name': False, 'mouse_allowlist': [],
                'section_max': None, 'field_max': None,
            }
            st['z_policy'] = {'mode': 'global', 'range': [1, 4]}
            st['method'] = method
            st['fields'] = [f1, f2]
            core.commit(st)

            man_path = Path(batch_runner.prepare_batch(skip_completed=False))
            run_dir = man_path.parent
            bs = json.loads((run_dir / 'batch_state.json').read_text(encoding='utf-8'))
            item1, item2 = bs['fields'][0], bs['fields'][1]
            job1 = run_dir / 'field_jobs' / item1['id']
            field1 = job1 / 'field'
            field1.mkdir(parents=True, exist_ok=True)
            child1 = job1 / 'execution_manifest.json'
            man = json.loads(man_path.read_text(encoding='utf-8'))
            row1 = copy.deepcopy(man['approved'][0])
            conv1 = self.tmp / 'conv1.ims'
            shutil.copy2(src1, conv1)
            row1.update(
                native_roi=[2, 10, 2, 10, 1, 4], native_mapping_status='native_ims',
                converted_source=str(conv1), converted_sha256=core.sha256(conv1),
                native_metadata={'id': 'field', 'channels': ['C0', 'C1', 'C2', 'C3']},
            )
            core.atomic_json(child1, {'method': method, 'approved': [row1], 'summary': {'roi_count': 1, 'field_count': 1, 'pending_rois': 0}})
            # Overwrite field1's result IMS with 2x2x2 idle file!
            final1 = field1 / 'E2-M1-1-1_result_bad.ims'
            self._write_ims(final1, channels=1, shape_zyx=(2, 2, 2), value=0)
            core.atomic_json(field1 / 'field_pending_verification.json', {
                'manifest_sha256': core.sha256(child1), 'final_ims': str(final1), 'results': [{'row': row1, 'engulfed_um3': 1.0, 'total_um3': 2.0, 'percent': 50.0, 'valid': True}],
            })
            core.atomic_json(job1 / 'preflight.json', {'checkpoint': 'old'})
            core.atomic_json(job1 / 'worker_completed.json', {'roi_count': 1})
            core.atomic_json(job1 / 'released.json', {'dataset_released': True})
            item1['status'] = 'complete'
            item2['status'] = 'queued'
            bs['status'] = 'stopped'
            core.atomic_json(run_dir / 'batch_state.json', bs)

            with patch('engine.verify_run.read_surfaces', return_value=[]):
                with self.assertRaisesRegex(ValueError, 'E_VERIFY_RAW_CHANNEL'):
                    batch_runner.run(man_path, lambda _m: None, {'running': True})

            rep = json.loads((run_dir / 'repair_state.json').read_text(encoding='utf-8'))
            self.assertTrue(rep['repairable'])
            self.assertEqual(rep['damaged_fields'][0]['id'], item1['id'])
            bs_after = json.loads((run_dir / 'batch_state.json').read_text(encoding='utf-8'))
            self.assertEqual(bs_after['fields'][0]['status'], 'needs_repair')

            # verify_batch() handles incomplete batch with damaged completed field without FileNotFoundError
            with patch('engine.verify_run.read_surfaces', return_value=[]):
                vb = analysis_manager.verify_batch()
            self.assertFalse(vb['verified'])
            self.assertTrue(vb['needs_repair'])
            self.assertTrue(vb['repairable'])
            self.assertIn('E_VERIFY_RAW_CHANNEL', vb['error'])

            # start(repair=True) resets ONLY the damaged field (including preflight/worker_completed/released)
            cfg = {'imaris_install': str(self.tmp / 'imaris'), 'temp': str(self.tmp / 'runtime' / 'temp'), 'python_modern': sys.executable}
            with patch.dict(analysis_manager.LIVE, {'running': False}, clear=True), \
                 patch.object(analysis_manager.local_env, 'load_config', return_value=cfg), \
                 patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=True), \
                 patch('engine.session_profile.profile_status', return_value={'calibrated': True}), \
                 patch('engine.native_paths.ensure_alias', return_value={}), \
                 patch.object(analysis_manager, '_verify_resumed_sources', return_value=None), \
                 patch.object(batch_runner, 'run', return_value={'complete': True}) as mock_run:
                resp = analysis_manager.start(repair=True)
                self.assertTrue(resp['started'])
                analysis_manager.THREAD.join(timeout=10)
            analysis_manager.STOP_EVENT.clear()
            with analysis_manager._HISTORY_CACHE_LOCK:
                analysis_manager._HISTORY_CACHE.clear()
            self.assertTrue(mock_run.called)
            self.assertFalse(child1.exists())
            self.assertFalse((job1 / 'preflight.json').exists())
            self.assertFalse((job1 / 'worker_completed.json').exists())
            self.assertFalse((job1 / 'released.json').exists())
            bs_reset = json.loads((run_dir / 'batch_state.json').read_text(encoding='utf-8'))
            self.assertEqual(bs_reset['fields'][0]['status'], 'queued')
            self.assertEqual(bs_reset['pending_repair_fields'], [item1['id']])


if __name__ == '__main__':
    unittest.main(verbosity=2)
