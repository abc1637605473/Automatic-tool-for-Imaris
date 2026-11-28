"""Regression tests for Imaris RAM controls, stall watchdog, session reuse/recycling, and audit fixes."""
import copy
import importlib
import json
import os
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


class ImarisRamAndWatchdogTests(unittest.TestCase):
    def setUp(self):
        short_base = Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'Temp'
        short_base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='m2_ram_', dir=str(short_base))))
        (self.tmp / 'runtime' / 'temp').mkdir(parents=True, exist_ok=True)
        (self.tmp / 'data').mkdir(parents=True, exist_ok=True)

    def test_xt_worker_quit_mode_detaches_and_swallows_quit_disconnect(self):
        xt_worker, _lib, fake_imaris = _load_fake_xt_worker(self.tmp)
        ops = []
        active_file = {'path': str(self.tmp / 'result_active.ims')}
        big_ds = types.SimpleNamespace(GetSizeX=lambda: 512, GetSizeY=lambda: 512, GetSizeZ=lambda: 9)

        def fake_save(dest, _fmt):
            Path(dest).write_bytes(b'i' * 2048)
            active_file['path'] = dest
            ops.append(('FileSave', Path(dest).name))

        def fake_quit():
            ops.append(('Quit', True))
            raise RuntimeError('ConnectionLostException')

        class _FakeContainer:
            def SetName(self, _n):
                pass

        class _FakeDs:
            def Create(self, *_a):
                pass
            def SetExtendMinX(self, _v):
                pass
            def SetExtendMaxX(self, _v):
                pass
            def SetExtendMinY(self, _v):
                pass
            def SetExtendMaxY(self, _v):
                pass
            def SetExtendMinZ(self, _v):
                pass
            def SetExtendMaxZ(self, _v):
                pass
            def SetDataVolumeAs1DArrayShorts(self, *_a):
                pass

        app = types.SimpleNamespace(
            GetDataSet=lambda: big_ds,
            GetCurrentFileName=lambda: active_file['path'],
            GetFactory=lambda: types.SimpleNamespace(CreateDataSet=_FakeDs, CreateDataContainer=_FakeContainer),
            SetDataSet=lambda _ds: ops.append(('SetDataSet', True)),
            SetSurpassScene=lambda _sc: ops.append(('SetSurpassScene', True)),
            FileSave=fake_save,
            Quit=fake_quit,
        )
        fake_lib = types.SimpleNamespace(
            ImarisLib=lambda: types.SimpleNamespace(
                GetApplication=lambda _id: app,
                Disconnect=lambda: ops.append(('Disconnect', True)),
            )
        )
        with patch.object(xt_worker, 'ROOT', self.tmp), \
             patch.object(xt_worker, 'native', side_effect=str), \
             patch.object(xt_worker, 'Imaris', fake_imaris), \
             patch.object(xt_worker, 'ImarisLib', fake_lib), \
             patch.object(sys, 'argv', ['xt_worker.py', 'quit']):
            xt_worker.main()

        self.assertTrue(active_file['path'] != str(self.tmp / 'result_active.ims'))
        self.assertIn(('Quit', True), ops)
        self.assertIn(('Disconnect', True), ops)

    def test_xt_worker_initialize_flushes_imported_ims_before_clone_and_writes_heartbeat(self):
        xt_worker, _lib, _fake_imaris = _load_fake_xt_worker(self.tmp)
        fd = self.tmp / 'job1' / 'field'
        fd.mkdir(parents=True)
        out = self.tmp / 'job1'
        conv = self.tmp / 'conv.ims'
        conv.write_bytes(b'x' * 2048)

        channel_names = {}
        ops = []

        class _Clone:
            def __init__(self, c):
                self.c = c
            def SetSizeC(self, n):
                self.c = n
            def GetSizeC(self):
                return self.c
            def SetChannelName(self, idx, name):
                channel_names[idx] = name

        clone_obj = _Clone(4)
        base_ds = types.SimpleNamespace(
            GetSizeX=lambda: 16, GetSizeY=lambda: 16, GetSizeZ=lambda: 4,
            GetSizeC=lambda: 4, GetSizeT=lambda: 1,
            Clone=lambda: (ops.append('Clone') or clone_obj),
        )
        cur_ds = {'val': None}
        active_file = {'path': str(conv)}
        file_saves = []

        def fake_open(target, _fmt):
            ops.append('FileOpen')
            cur_ds['val'] = base_ds
            active_file['path'] = target

        def fake_save(dst, _fmt):
            ops.append('FileSave')
            p = Path(dst)
            p.write_bytes(b'i' * 2048)
            active_file['path'] = str(p)
            file_saves.append(p.name)

        def fake_set_ds(ds):
            ops.append('SetDataSet')
            cur_ds['val'] = ds

        app = types.SimpleNamespace(
            FileOpen=fake_open,
            GetCurrentFileName=lambda: active_file['path'],
            GetDataSet=lambda: cur_ds['val'],
            SetDataSet=fake_set_ds,
            FileSave=fake_save,
        )
        rows = [{
            'candidate_id': 'ROI001',
            'converted_source': str(conv),
            'native_metadata': {'channels': ['C0', 'C1', 'C2', 'C3'], 'size_xyz': [16, 16, 4]},
        }]
        with patch.object(xt_worker, 'ROOT', self.tmp), \
             patch.object(xt_worker, 'native', side_effect=str), \
             patch.object(xt_worker, 'worker_path', return_value=True):
            c = xt_worker.initialize(app, rows, fd, out=out)

        self.assertEqual(c, 4)
        self.assertEqual(len(file_saves), 1)
        self.assertTrue(file_saves[0].startswith('imported_'))
        self.assertTrue(list(fd.glob('imported_*.ims')))
        self.assertLess(ops.index('FileSave'), ops.index('Clone'))
        self.assertEqual(clone_obj.c, 6)
        self.assertEqual(channel_names, {4: 'MR_ROI001_CD68_in_cell', 5: 'MR_ROI001_target_in_compartment'})
        prog = json.loads((out / 'progress.json').read_text(encoding='utf-8'))
        self.assertEqual(prog['event'], 'FIELD_INITIALIZED')
        self.assertEqual(prog['channels'], 6)

    def test_xt_worker_unify_settles_before_clearing_selection(self):
        xt_worker, _lib, _fake_imaris = _load_fake_xt_worker(self.tmp)
        out = self.tmp / 'job_unify'
        out.mkdir(parents=True)
        sleeps = []

        surf = types.SimpleNamespace(
            GetName=lambda: 'MR_ROI001_cell',
            GetNumberOfSurfaces=lambda: 1 if len([s for s in sleeps if s == 0.25]) >= 1 else 3,
            SetSelectedIndices=lambda idxs: None,
            GetSelectedIndices=lambda: [0, 1],
        )
        # Keep pieces=2 during setup, then turn to 1 on first poll inside unify loop
        poll = {'n': 0}
        def num_surf():
            poll['n'] += 1
            return 2 if poll['n'] <= 2 else 1

        events_seq = []
        surf.GetNumberOfSurfaces = num_surf
        surf.SetSelectedIndices = lambda idxs: events_seq.append(('SetSelectedIndices', list(idxs)))
        app = types.SimpleNamespace(
            SetSurpassSelection=lambda _s: None,
            GetCurrentFileName=lambda: 'f.ims',
        )
        session = {'pid': 1, 'hwnd': 1, 'edit': [10, 10], 'unify': [20, 20], 'buttons_verified': True}

        def fake_sleep(sec):
            sleeps.append(sec)
            events_seq.append(('sleep', sec))

        with patch.object(xt_worker, 'ROOT', self.tmp), \
             patch.object(xt_worker, 'worker_path', return_value=True), \
             patch.object(xt_worker, 'click', return_value=None), \
             patch.object(xt_worker.time, 'sleep', side_effect=fake_sleep):
            pieces = xt_worker.unify(app, surf, out, session)

        self.assertEqual(pieces, 2)
        self.assertEqual(sleeps.count(0.25), 2)  # 0.25 between Edit & Unify, and 0.25 settle after merge
        self.assertLess(events_seq.index(('sleep', 0.25), events_seq.index(('sleep', 0.25)) + 1), events_seq.index(('SetSelectedIndices', [])))

    def test_resources_should_recycle_and_violations_unchanged(self):
        import resources

        p = resources.DEFAULTS
        s_bad = {'system_disk_free_gb': 0, 'output_disk_free_gb': 0, 'available_ram_gb': 0, 'imaris_ram_gb': 100, 'cache_gb': 100}
        self.assertEqual(len(resources.violations(s_bad, p)), 5)
        self.assertEqual(p['recycle_imaris_ram_gb'], 6.0)
        self.assertEqual(p['recycle_min_available_ram_gb'], 2.0)
        self.assertEqual(p['recycle_every_n_fields'], 15)

        self.assertEqual(resources.should_recycle({'imaris_ram_gb': 0.0, 'available_ram_gb': 1.0}, p, 20), [])
        self.assertEqual(resources.should_recycle({'imaris_ram_gb': 4.5, 'available_ram_gb': 5.0}, p, 3), [])
        # Guard against endless restart loop when another app uses RAM and Imaris is still small (<1.5 GB)
        self.assertEqual(resources.should_recycle({'imaris_ram_gb': 0.8, 'available_ram_gb': 1.8}, p, 1), [])
        self.assertTrue(resources.should_recycle({'imaris_ram_gb': 6.0, 'available_ram_gb': 5.0}, p, 1))
        self.assertTrue(resources.should_recycle({'imaris_ram_gb': 1.6, 'available_ram_gb': 2.0}, p, 1))
        self.assertTrue(resources.should_recycle({'imaris_ram_gb': 1.5, 'available_ram_gb': 5.0}, p, 15))

        legacy_p = {k: v for k, v in p.items() if 'recycle' not in k}
        with patch.object(resources, '_total_ram_gb', return_value=8.0):
            self.assertEqual(resources.default_policy()['recycle_imaris_ram_gb'], 2.5)
            self.assertEqual(resources.default_policy()['recycle_min_available_ram_gb'], 1.2)
            self.assertTrue(resources.should_recycle({'imaris_ram_gb': 2.6, 'available_ram_gb': 3.0}, legacy_p, 1))

    def test_batch_runner_watchdog_kills_stalled_worker_without_stop_requested(self):
        import batch_runner
        import core
        import resources

        parent = self.tmp / 'run_watchdog'
        job = parent / 'field_jobs' / 'f1'
        job.mkdir(parents=True)
        man = job / 'execution_manifest.json'
        man.write_text('{}', encoding='utf-8')
        state = {'fields': [], 'policy': dict(resources.DEFAULTS)}

        cfg = {'python37': sys.executable, 'temp': str(self.tmp / 'runtime' / 'temp')}
        real_popen = subprocess.Popen
        with patch.object(core, 'ROOT', self.tmp), \
             patch.object(core, 'DATA', self.tmp / 'data'), \
             patch.object(batch_runner.local_env, 'load_config', return_value=cfg), \
             patch.object(resources, 'sample', return_value={'system_disk_free_gb': 50.0, 'output_disk_free_gb': 50.0, 'available_ram_gb': 8.0, 'total_ram_gb': 16.0, 'imaris_ram_gb': 1.5, 'cache_gb': 0.1}), \
             patch.object(resources, 'append_log', return_value=None), \
             patch.object(resources, 'current_imaris_pid', return_value=9999), \
             patch.object(resources, 'process_cpu_seconds', return_value=12.34), \
             patch.object(batch_runner, '_bind_job_object', return_value=None), \
             patch.object(batch_runner, 'STALL_TIMEOUT_SEC', 0.25), \
             patch.object(batch_runner, 'STALL_CPU_IDLE_SEC', 0.0), \
             patch.object(batch_runner, 'STALL_HARD_TIMEOUT_SEC', 0.5):
            # Spawn a python child that sleeps silently (simulating deadlocked xt_worker)
            with patch.object(batch_runner.subprocess, 'Popen', side_effect=lambda *_a, **_kw: real_popen([sys.executable, '-c', 'import time; time.sleep(10)'])):
                with self.assertRaisesRegex(RuntimeError, r'E_IMARIS_STALLED'):
                    batch_runner.worker('run', man, parent, state, {})

        self.assertFalse((parent / 'STOP_REQUESTED').exists())
        self.assertFalse((job / 'STOP_REQUESTED').exists())
        self.assertNotIn('resource_stop_reason', state)

    def test_batch_runner_auto_recycles_on_ram_and_force_kills_on_stall_retry(self):
        import batch_runner
        import core
        import resources

        data_dir = self.tmp / 'data'
        src1 = self.tmp / 'E2-M1-1-1.ims'
        src2 = self.tmp / 'E2-M1-1-2.ims'
        for src in (src1, src2):
            with h5py.File(src, 'w') as f:
                im = f.create_group('DataSetInfo/Image')
                for k, v in {'X': '8', 'Y': '8', 'Z': '2', 'Unit': 'um', 'ExtMin0': '0', 'ExtMax0': '8', 'ExtMin1': '0', 'ExtMax1': '8', 'ExtMin2': '0', 'ExtMax2': '2'}.items():
                    im.attrs[k] = np.array(list(v.encode()), dtype='u1').view('S1')
                f.create_group('DataSetInfo/Channel 0').attrs['Name'] = b'C0'
                f.create_dataset('DataSet/ResolutionLevel 0/TimePoint 0/Channel 0/Data', data=np.zeros((2, 8, 8), dtype=np.uint16))

        run_dir = data_dir / 'runs' / 'r_recycle'
        run_dir.mkdir(parents=True)
        m_path = run_dir / 'execution_manifest.json'
        f1_id, f2_id = 'id_f1', 'id_f2'
        rows = [
            {'key': f1_id + '/ROI001', 'id': f1_id, 'candidate_id': 'ROI001', 'path': str(src1), 'image': src1.name, 'source_sha256': core.sha256(src1), 'roi': [1, 4, 1, 4, 1, 2], 'size_xyz': [8, 8, 2], 'group': 'E2', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '1'},
            {'key': f2_id + '/ROI001', 'id': f2_id, 'candidate_id': 'ROI001', 'path': str(src2), 'image': src2.name, 'source_sha256': core.sha256(src2), 'roi': [1, 4, 1, 4, 1, 2], 'size_xyz': [8, 8, 2], 'group': 'E2', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '2'},
        ]
        method = copy.deepcopy(core.default_state()['method'])
        method['confirmed'] = True
        core.atomic_json(m_path, {'method': method, 'approved': rows, 'summary': {'roi_count': 2, 'field_count': 2, 'pending_rois': 0}})
        core.atomic_json(run_dir / 'project_snapshot.json', {'fields': [{'id': f1_id, 'path': str(src1), 'name': src1.name}, {'id': f2_id, 'path': str(src2), 'name': src2.name}]})
        core.atomic_json(run_dir / 'batch_state.json', {
            'format': 'field_queue_v1', 'status': 'queued', 'policy': dict(resources.DEFAULTS),
            'fields': [
                {'id': f1_id, 'source': str(src1), 'image': src1.name, 'roi_count': 1, 'status': 'queued'},
                {'id': f2_id, 'source': str(src2), 'image': src2.name, 'roi_count': 1, 'status': 'queued'},
            ],
        })

        recycles = []
        imaris_ram = {'val': 6.2}
        avail_ram = {'val': 6.0}
        worker_calls = []

        def fake_recycle(reason='', force_kill=False):
            recycles.append((reason, force_kill))
            imaris_ram['val'] = 0.4
            avail_ram['val'] = 8.0
            return {'recycled': True}

        def fake_sample(full=False):
            return {
                'system_disk_free_gb': 50.0, 'output_disk_free_gb': 50.0,
                'available_ram_gb': avail_ram['val'], 'total_ram_gb': 16.0,
                'imaris_ram_gb': imaris_ram['val'], 'cache_gb': 0.1,
            }

        def fake_worker(mode, child, _parent, _st, _live, stop_event=None, live_lock=None):
            job = Path(child).parent
            fid = job.name
            worker_calls.append((fid, mode))
            if mode == 'run' and fid == f2_id and worker_calls.count((f2_id, 'run')) == 1:
                (job / 'preflight.json').write_text('{}', encoding='utf-8')
                raise RuntimeError('[E_IMARIS_STALLED] simulated deadlock')
            if mode == 'run' and fid == f1_id:
                imaris_ram['val'] = 6.5  # triggers graceful post-field recycle after f1 completes

        def fake_convert(field, **_kw):
            return {'z_order': 'same_verified', 'converted': field['path'], 'native_metadata': {'id': 'field', 'channels': ['C0']}, 'converted_sha256': core.sha256(field['path'])}

        def fake_verify(child, update_latest=False):
            job = Path(child).parent
            m = json.loads(Path(child).read_text(encoding='utf-8'))
            core.atomic_json(job / 'results.json', {'results': [{'row': m['approved'][0], 'engulfed_um3': 1.0, 'total_um3': 2.0, 'percent': 50.0, 'valid': True, 'flags': []}]})
            core.atomic_json(job / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': str(job / 'f.ims')}]})

        with patch.object(core, 'ROOT', self.tmp), \
             patch.object(core, 'DATA', data_dir), \
             patch.object(batch_runner, 'convert', side_effect=fake_convert), \
             patch.object(batch_runner, 'existing_field', return_value=None), \
             patch.object(batch_runner, 'worker', side_effect=fake_worker), \
             patch.object(batch_runner, 'verify', side_effect=fake_verify), \
             patch.object(batch_runner, 'set_keep_awake', return_value=True), \
             patch.object(resources, 'sample', side_effect=fake_sample), \
             patch.object(resources, 'cleanup', return_value={'removed': [], 'bytes': 0}):
            res = batch_runner.run(m_path, lambda _c: None, {}, export_excel=False, max_field_retries=1, retry_delay_sec=0.0, recycle_session=fake_recycle)

        self.assertTrue(res['complete'])
        # 1) pre-field graceful recycle before f1 (ram=4.0), 2) post-field graceful recycle after f1 (ram=4.2), 3) force-kill on f2 stall retry
        self.assertEqual([fk for _r, fk in recycles], [False, False, True])
        self.assertEqual(worker_calls.count((f2_id, 'run')), 2)
        self.assertFalse((run_dir / 'field_jobs' / f2_id / 'preflight.json').exists())

    def test_ensure_native_session_skips_preflight_when_already_verified(self):
        import analysis_manager

        (self.tmp / 'runtime' / 'native_session.json').write_text(json.dumps({
            'pid': 777, 'hwnd': 100, 'client_size': [1200, 800], 'dpi': 96,
            'edit': [10, 20], 'unify': [30, 40], 'buttons_verified': True,
        }), encoding='utf-8')
        cfg = {'imaris_install': str(self.tmp), 'python37': sys.executable}
        cmds = []

        with patch.object(analysis_manager, 'ROOT', self.tmp), \
             patch.object(analysis_manager.ctypes.windll.user32, 'GetUserObjectInformationW', return_value=0), \
             patch('engine.session_profile.profile_status', return_value={'calibrated': True}), \
             patch('engine.session_profile.verify_current', side_effect=lambda pid: cmds.append(('verify_current', pid))), \
             patch.object(analysis_manager, 'native_windows', return_value=[{'pid': 777, 'hwnd': 100, 'client_size': [1200, 800]}]), \
             patch.object(analysis_manager, 'ensure_alias', return_value={}), \
             patch.object(analysis_manager.local_env, 'load_config', return_value=cfg), \
             patch.object(analysis_manager.local_env, 'check_xt_python', return_value=None), \
             patch.object(analysis_manager.local_env, 'is_valid_imaris_install', return_value=True), \
             patch.object(analysis_manager.subprocess, 'run', return_value=subprocess.CompletedProcess(['inspect'], 0, stdout=b'[{"app_id": 0}]')), \
             patch('engine.native_session.binding', return_value={'pid': 777, 'hwnd': 200, 'client_size': [1200, 800], 'dpi': 96}), \
             patch.object(analysis_manager, 'command', side_effect=lambda mode, *_a: cmds.append(('command', mode))):
            analysis_manager.ensure_native_session(self.tmp / 'm.json')

        self.assertEqual(cmds, [])
        saved = json.loads((self.tmp / 'runtime' / 'native_session.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['hwnd'], 200)
        self.assertTrue(saved['buttons_verified'])

    def test_p1_1_incomplete_repair_verifies_sources_before_mutating_state_and_p1_2_preserves_output_dir(self):
        import analysis_manager
        import core
        from engine import output_route

        data_dir = self.tmp / 'data'
        run_dir = self.tmp / 'work' / 'custom1' / 'batch'
        job = run_dir / 'field_jobs' / 'f1'
        field_sub = job / 'field'
        field_sub.mkdir(parents=True)
        (field_sub / 'saved_metadata.json').write_text('{}', encoding='utf-8')
        (field_sub / 'provisional.json').write_text('[]', encoding='utf-8')
        man = run_dir / 'execution_manifest.json'
        bs_path = run_dir / 'batch_state.json'
        bs_initial = {'format': 'field_queue_v1', 'status': 'stopped', 'fields': [{'id': 'f1', 'source': 'src.oib', 'status': 'needs_repair'}]}
        core.atomic_json(man, {'approved': [{'key': 'f1/R1', 'path': 'src.oib', 'candidate_id': 'R1', 'roi': [1, 2, 1, 2, 1, 2], 'source_sha256': 'a' * 64}], 'method': core.default_state()['method']})
        core.atomic_json(bs_path, bs_initial)
        core.atomic_json(run_dir / 'project_snapshot.json', {'fields': [], 'method': core.default_state()['method'], 'z_policy': {'range': [1, 9]}})
        core.atomic_json(run_dir / 'repair_state.json', {'status': 'needs_repair', 'repairable': True, 'damaged_fields': [{'id': 'f1', 'source': 'src.oib'}]})
        core.atomic_json(data_dir / 'latest_analysis.json', {'run_dir': str(run_dir), 'manifest': str(man), 'status': 'stopped', 'output_dir': str(run_dir.parent)})

        with patch.object(core, 'ROOT', self.tmp), \
             patch.object(core, 'DATA', data_dir), \
             patch.object(analysis_manager, 'ROOT', self.tmp), \
             patch.object(output_route, 'WORK', (self.tmp / 'work').resolve()):
            # P1-1: source verification failure happens BEFORE prepare_field_repair mutates batch_state.json
            bs_before = bs_path.read_bytes()
            with patch.object(core, 'state', return_value={**core.default_state(), 'method': {**core.default_state()['method'], 'confirmed': True}, 'fields': []}), \
                 patch.object(core, 'validate_method', return_value=None), \
                 patch.object(analysis_manager, 'selection_signature', return_value='sig'), \
                 patch.object(analysis_manager, 'manifest_matches_eligible', return_value=True), \
                 patch('engine.output_route.existing_batch', return_value=run_dir), \
                 patch.object(analysis_manager, '_verify_resumed_sources', side_effect=ValueError('[E_SOURCE_CHANGED] tampered')):
                with self.assertRaisesRegex(ValueError, 'E_SOURCE_CHANGED'):
                    analysis_manager.start(output_dir=str(run_dir.parent), repair=True)
            self.assertEqual(bs_path.read_bytes(), bs_before)

            # P1-2: prepare_field_repair unlinks saved_metadata.json & provisional.json and keeps output_dir
            analysis_manager.prepare_field_repair(run_dir, [{'id': 'f1', 'source': 'src.oib'}])
            self.assertFalse((field_sub / 'saved_metadata.json').exists())
            self.assertFalse((field_sub / 'provisional.json').exists())
            latest = json.loads((data_dir / 'latest_analysis.json').read_text(encoding='utf-8'))
            self.assertEqual(latest.get('output_dir'), str(run_dir.parent))

    def test_powershell_scripts_bom_crlf_parse_and_memory_caps(self):
        checks = {
            'Start-Imaris-Local.ps1': ('DataCacheSize', 'TextureCacheSize', 'HistorySize', '3DPreviewMemoryLimitMB'),
            'Restore-Imaris-Registry.ps1': ('native_paths.py', '--release'),
            'Run-Local.ps1': ('native_paths.py', 'local_env.py'),
        }
        ps_cmd = (
            "$e = $null; "
            "$null = [System.Management.Automation.Language.Parser]::ParseFile($env:TARGET_PS1, [ref]$null, [ref]$e); "
            "if ($e -and $e.Count -gt 0) { $e | ForEach-Object { $_.Message }; exit 1 }"
        )
        for name, markers in checks.items():
            p = ROOT / name
            raw = p.read_bytes()
            self.assertTrue(raw.startswith(b'\xef\xbb\xbf'), f'{name} missing UTF-8 BOM')
            self.assertIn(b'\r\n', raw, f'{name} must use CRLF')
            text = raw.decode('utf-8-sig')
            for marker in markers:
                self.assertIn(marker, text, f'{name} missing {marker}')
            if os.name == 'nt':
                env = os.environ.copy()
                env['TARGET_PS1'] = str(p)
                res = subprocess.run(['powershell.exe', '-NoProfile', '-Command', ps_cmd], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                self.assertEqual(res.returncode, 0, res.stdout.decode('utf-8', 'replace'))

    def test_resources_cleanup_removes_per_field_converted_sources_and_orphan_results(self):
        import core
        import resources

        data_dir = self.tmp / 'data'
        conv_sub = data_dir / 'converted_sources' / 'fid1'
        conv_sub.mkdir(parents=True)
        conv_ims = conv_sub / 'sample_src_1234.ims'
        conv_ims.write_bytes(b'c' * 4096)
        conv_meta = conv_sub / 'verified.json'
        conv_meta.write_text('{}', encoding='utf-8')
        raw_outside = self.tmp / 'raw_outside.ims'
        raw_outside.write_bytes(b'r' * 1024)

        job = data_dir / 'runs' / 'r1' / 'field_jobs' / 'fid1'
        field_dir = job / 'field'
        field_dir.mkdir(parents=True)
        keep_res = field_dir / 'sample_result_keep.ims'
        keep_res.write_bytes(b'k' * 2048)
        orphan_res = field_dir / 'sample_result_old1.ims'
        orphan_res.write_bytes(b'o' * 2048)
        fail_ckpt = field_dir / 'failure_checkpoint_9999.ims'
        fail_ckpt.write_bytes(b'f' * 1024)
        (field_dir / 'field_verified.json').write_text(json.dumps({'final_ims': str(keep_res)}), encoding='utf-8')
        (job / 'execution_manifest.json').write_text(json.dumps({
            'approved': [
                {'converted_source': str(conv_ims)},
                {'converted_source': str(raw_outside)},
            ]
        }), encoding='utf-8')

        with patch.object(core, 'ROOT', self.tmp), patch.object(core, 'DATA', data_dir):
            out = resources.cleanup(job, 'a' * 64, True, enabled=True)

        self.assertFalse(conv_ims.exists())
        self.assertFalse(conv_meta.exists())
        self.assertFalse(conv_sub.exists())
        self.assertFalse(orphan_res.exists())
        self.assertFalse(fail_ckpt.exists())
        self.assertTrue(keep_res.exists())
        self.assertTrue(raw_outside.exists())
        self.assertEqual(out['bytes'], 4096 + 2048 + 1024)

    def test_export_readable_ims_move_master_single_copy_and_full_recovery_compat(self):
        import analysis_manager
        import batch_runner
        import completion_recovery
        import core
        from engine import verify_run

        data_dir = self.tmp / 'data'
        run_dir = data_dir / 'runs' / '20261128_000001_move'
        job = run_dir / 'field_jobs' / 'fid1'
        field_dir = job / 'field'
        field_dir.mkdir(parents=True)

        src = self.tmp / 'conv.ims'
        with h5py.File(src, 'w') as f:
            im = f.create_group('DataSetInfo/Image')
            for k, v in {'X': '8', 'Y': '8', 'Z': '2', 'Unit': 'um', 'ExtMin0': '0', 'ExtMax0': '8', 'ExtMin1': '0', 'ExtMax1': '8', 'ExtMin2': '0', 'ExtMax2': '2'}.items():
                im.attrs[k] = np.array(list(v.encode()), dtype='u1').view('S1')
            for ci in range(4):
                f.create_group('DataSetInfo/Channel %d' % ci).attrs['Name'] = ('Ch%d' % ci).encode()
                f.create_dataset('DataSet/ResolutionLevel 0/TimePoint 0/Channel %d/Data' % ci, data=np.full((2, 8, 8), 100 + ci, dtype=np.uint16))

        master_ims = field_dir / 'E2-M1-1-1_result_aaaa.ims'
        master_ims.write_bytes(src.read_bytes())
        expected_sha = core.sha256(master_ims)

        method = copy.deepcopy(core.default_state()['method'])
        method['roles']['target']['channel'] = 1
        method['roles']['cell']['channel'] = 2
        method['roles']['compartment']['channel'] = 3
        method['confirmed'] = True
        row = {
            'key': 'fid1/ROI001', 'id': 'fid1', 'candidate_id': 'ROI001',
            'image': 'E2-M1-1-1.oib', 'path': str(self.tmp / 'E2-M1-1-1.oib'),
            'source_sha256': expected_sha, 'group': 'E2', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '1',
            'roi': [2, 6, 2, 6, 1, 2], 'native_roi': [2, 6, 2, 6, 1, 2],
            'native_mapping_status': 'same_verified', 'size_xyz': [8, 8, 2],
            'converted_source': str(src), 'converted_sha256': expected_sha,
            'native_metadata': {'id': 'field', 'channels': ['C0', 'C1', 'C2', 'C3']},
            'flags': [],
        }
        Path(row['path']).write_bytes(master_ims.read_bytes())
        child_man = job / 'execution_manifest.json'
        core.atomic_json(child_man, {'method': method, 'approved': [row], 'summary': {'roi_count': 1, 'field_count': 1, 'pending_rois': 0}})
        parent_man = run_dir / 'execution_manifest.json'
        man_payload = {'method': method, 'approved': [row], 'summary': {'roi_count': 1, 'field_count': 1, 'pending_rois': 0}, 'project_name': 'MoveTest'}
        core.atomic_json(parent_man, man_payload)
        core.atomic_json(run_dir / 'manifest.json', man_payload)
        core.atomic_json(run_dir / 'project_snapshot.json', {'project_name': 'MoveTest', 'method': method, 'z_policy': {'range': [1, 2]}, 'fields': [{'id': 'fid1', 'path': row['path'], 'name': row['image'], 'status': 'selected', 'source_sha256': expected_sha, 'sample': {'group': 'E2', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '1'}, 'rois': [{'id': 'ROI001', 'roi': [2, 6, 2, 6, 1, 2], 'decision': 'keep', 'z_confirmed': True}]}]})

        res_entry = {
            'row': copy.deepcopy(row),
            'names': {'cell': 'MR_ROI001_cell', 'compartment': 'MR_ROI001_compartment', 'engulfed': 'MR_ROI001_engulfed', 'total': 'MR_ROI001_total'},
            'stages': {
                'cell': {'volume_um3': 20.0, 'objects': 1, 'source_channel': 2, 'threshold': 1200, 'smooth_um': 0.2},
                'compartment': {'volume_um3': 10.0, 'objects': 1, 'source_channel': 5, 'threshold': 1881, 'smooth_um': 0.2},
                'engulfed': {'volume_um3': 5.0, 'objects': 1, 'source_channel': 6, 'threshold': 1481, 'smooth_um': 0.2},
                'total': {'volume_um3': 25.0, 'objects': 1, 'source_channel': 1, 'threshold': 1481, 'smooth_um': 0.2},
            },
            'engulfed_um3': 5.0, 'total_um3': 25.0, 'percent': 20.0, 'valid': True,
            'cd68_um3': 10.0, 'iba1_um3': 20.0, 'cd68_iba1_ratio': 0.5,
            'verified': True, 'source_roi': [2, 6, 2, 6, 1, 2], 'native_roi': [2, 6, 2, 6, 1, 2], 'flags': [], 'invalid_reason': None,
        }
        core.atomic_json(field_dir / 'field_verified.json', {
            'manifest_sha256': core.sha256(child_man), 'final_ims': str(master_ims), 'final_sha256': expected_sha,
            'saved_parameters_verified': True, 'raw_channels_unchanged': True, 'results': [res_entry],
        })
        core.atomic_json(field_dir / 'saved_metadata.json', {'image': str(master_ims), 'surfaces': []})
        core.atomic_json(job / 'results.json', {'method': method, 'results': [res_entry]})
        core.atomic_json(job / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': str(master_ims), 'roi_count': 1}]})

        state = {
            'format': 'field_queue_v1', 'status': 'complete', 'project_name': 'MoveTest',
            'fields': [{'id': 'fid1', 'source': row['path'], 'image': row['image'], 'roi_count': 1, 'status': 'complete'}],
            'policy': {'cleanup_intermediates': True},
        }
        core.atomic_json(run_dir / 'batch_state.json', state)

        with patch.object(core, 'ROOT', self.tmp), \
             patch.object(core, 'DATA', data_dir), \
             patch.object(analysis_manager, 'ROOT', self.tmp), \
             patch.object(completion_recovery, '_verify_record_against_ims', return_value=None):
            from excel_delivery import export_workbook
            verification = batch_runner.combine(parent_man, state)
            wb = export_workbook(run_dir)
            verification['workbook'] = str(wb)
            moved = {}
            readable = batch_runner.export_readable_ims(run_dir, state, move_master=True, moved_out=moved)
            verification['readable_ims'] = readable
            delivered = Path(readable['files'][0])
            for f_meta in verification['fields']:
                old_key = str(Path(f_meta['final_ims']).resolve())
                if old_key in moved:
                    f_meta['final_ims'] = moved[old_key]
            core.atomic_json(run_dir / 'final_verified.json', verification)

            self.assertFalse(master_ims.exists())
            self.assertTrue(delivered.is_file())
            self.assertEqual(core.sha256(delivered), expected_sha)
            self.assertEqual(Path(json.loads((field_dir / 'field_verified.json').read_text(encoding='utf-8'))['final_ims']).resolve(), delivered.resolve())
            self.assertEqual(Path(json.loads((job / 'final_verified.json').read_text(encoding='utf-8'))['fields'][0]['final_ims']).resolve(), delivered.resolve())
            self.assertTrue(batch_runner._run_delivery_complete(run_dir, verify_hashes=True))
            recovered, rec_deliv, linked = completion_recovery.ensure_complete({'run_dir': str(run_dir), 'manifest': str(parent_man)}, repair_delivery=False)
            self.assertFalse(recovered)
            self.assertFalse(rec_deliv)
            self.assertEqual(linked, [])

    def test_export_readable_ims_move_master_never_steals_reused_ims_from_other_batch(self):
        import batch_runner
        import core

        data_dir = self.tmp / 'data'
        old_master = data_dir / 'runs' / 'old_run' / 'field_jobs' / 'fid1' / 'field' / 'E2-M1-1-1_result_old1.ims'
        old_master.parent.mkdir(parents=True)
        old_master.write_bytes(b'reused-old-ims-bytes')
        expected_sha = core.sha256(old_master)

        run_dir = data_dir / 'runs' / 'new_run'
        job = run_dir / 'field_jobs' / 'fid1'
        field_dir = job / 'field'
        field_dir.mkdir(parents=True)
        core.atomic_json(job / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': str(old_master), 'roi_count': 1}]})
        core.atomic_json(field_dir / 'field_verified.json', {
            'final_ims': str(old_master), 'final_sha256': expected_sha,
            'saved_parameters_verified': True, 'raw_channels_unchanged': True, 'results': [],
        })
        state = {'project_name': 'ReuseMoveTest', 'fields': [{'id': 'fid1', 'image': 'E2-M1-1-1.oib'}]}

        with patch.object(core, 'ROOT', self.tmp), patch.object(core, 'DATA', data_dir):
            moved = {}
            res = batch_runner.export_readable_ims(run_dir, state, move_master=True, moved_out=moved)

        self.assertEqual(moved, {})
        self.assertTrue(old_master.is_file())
        delivered = Path(res['files'][0])
        self.assertTrue(delivered.is_file())
        record = json.loads((field_dir / 'field_verified.json').read_text(encoding='utf-8'))
        self.assertEqual(Path(record['final_ims']), delivered)



    def _ims_publication_fixture(self, batch_id, source=None):
        import core

        folder = self.tmp / 'data' / 'runs' / batch_id
        job = folder / 'field_jobs' / 'fid1'
        field = job / 'field'
        field.mkdir(parents=True)
        if source is None:
            source = field / 'sample_result_1234.ims'
            source.write_bytes(b'original result')
        verified = {
            'final_ims': str(source),
            'final_sha256': core.sha256(source),
            'saved_parameters_verified': True,
            'raw_channels_unchanged': True,
        }
        summary = {'complete': True, 'fields': [{'final_ims': str(source)}]}
        core.atomic_json(field / 'field_verified.json', verified)
        core.atomic_json(field / 'field_pending_verification.json', verified)
        core.atomic_json(job / 'final_verified.json', summary)
        core.atomic_json(folder / 'final_verified.json', summary)
        state = {'fields': [{'id': 'fid1', 'image': 'sample.oib', 'status': 'complete'}]}
        return folder, job, source, state

    def test_publish_replays_partial_field_and_batch_records(self):
        import batch_runner
        import core

        for blocked in ('field_summary', 'batch_summary'):
            with self.subTest(blocked=blocked):
                folder, job, source, state = self._ims_publication_fixture(blocked)
                interrupted = (job if blocked == 'field_summary' else folder) / 'final_verified.json'
                real_write = core.atomic_json

                def write(path, value):
                    if path == interrupted:
                        raise OSError('publication interrupted')
                    return real_write(path, value)

                with patch.object(core, 'ROOT', self.tmp), patch.object(core, 'DATA', self.tmp / 'data'):
                    with patch.object(core, 'atomic_json', side_effect=write):
                        with self.assertRaisesRegex(OSError, 'publication interrupted'):
                            batch_runner.export_readable_ims(folder, state, move_master=True)
                    journal = job / batch_runner.IMS_PUBLICATION
                    self.assertTrue(journal.is_file())
                    delivered = Path(json.loads(journal.read_text(encoding='utf-8'))['destination'])
                    self.assertEqual(core.sha256(source), core.sha256(delivered))

                    batch_runner.recover_ims_publications(folder, state)
                    self.assertFalse(source.exists())
                    self.assertFalse(journal.exists())
                    for summary in (folder / 'final_verified.json', job / 'final_verified.json'):
                        self.assertEqual(json.loads(summary.read_text(encoding='utf-8'))['fields'][0]['final_ims'],
                                         str(delivered))
                    for name in ('field_verified.json', 'field_pending_verification.json'):
                        self.assertEqual(json.loads((job / 'field' / name).read_text(encoding='utf-8'))['final_ims'],
                                         str(delivered))
                    self.assertEqual(batch_runner.export_readable_ims(folder, state, move_master=True)['files'],
                                     [str(delivered)])

    def test_publish_retries_retirement_after_unlock_and_protects_legacy_references(self):
        import batch_runner
        import core
        import resources

        owner, owner_job, source, owner_state = self._ims_publication_fixture('owner')
        with patch.object(core, 'ROOT', self.tmp), patch.object(core, 'DATA', self.tmp / 'data'):
            with patch.object(resources, 'exclusive_available', return_value=False):
                owner_delivery = Path(batch_runner.export_readable_ims(owner, owner_state, move_master=True)['files'][0])
            owner_journal = owner_job / batch_runner.IMS_PUBLICATION
            self.assertTrue(source.is_file())
            self.assertTrue(owner_journal.is_file())

            reader, reader_job, _, reader_state = self._ims_publication_fixture('legacy_reader', source=source)
            batch_runner.recover_ims_publications(owner, owner_state)
            self.assertTrue(source.is_file(), 'another batch still refers to the old source')
            reader_delivery = Path(batch_runner.export_readable_ims(reader, reader_state, move_master=True)['files'][0])
            self.assertEqual(core.sha256(reader_delivery), core.sha256(owner_delivery))
            self.assertTrue(source.is_file(), 'the reader must never delete an owner file')
            batch_runner.recover_ims_publications(owner, owner_state)
            self.assertFalse(source.exists())
            self.assertFalse(owner_journal.exists())
            record = json.loads((reader_job / 'field' / 'field_verified.json').read_text(encoding='utf-8'))
            self.assertEqual(Path(record['final_ims']), reader_delivery)

    def test_cleanup_preserves_symlink_target_and_attempt_references(self):
        import batch_runner
        import core
        import resources

        folder, job, source, _ = self._ims_publication_fixture('cleanup')
        leaf = source.parent
        orphan = leaf / 'sample_result_old.ims'
        orphan.write_bytes(b'orphan')
        pending = leaf / 'sample_result_pending.ims'
        pending.write_bytes(b'pending verification')
        core.atomic_json(leaf / 'field_pending_verification.json', {'final_ims': str(pending)})
        target = self.tmp / 'registered_original.ims'
        target.write_bytes(b'keep')
        link = leaf / 'sample_result_link.ims'
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('File symlinks are unavailable')
        with patch.object(core, 'ROOT', self.tmp), patch.object(core, 'DATA', self.tmp / 'data'):
            batch_runner._cleanup_retry_scratch(job, enabled=False)
            self.assertTrue(orphan.is_file())
            batch_runner._cleanup_retry_scratch(job, enabled=True)
            self.assertFalse(orphan.exists())
            orphan.write_bytes(b'orphan')
            resources.cleanup(job, 'fake-hash', released=True, enabled=True)
        self.assertFalse(orphan.exists())
        self.assertTrue(source.is_file())
        self.assertTrue(pending.is_file())
        self.assertEqual(target.read_bytes(), b'keep')
        self.assertTrue(link.is_symlink())


if __name__ == '__main__':
    unittest.main(verbosity=2)
