"""Regression tests for P1 stability & performance hardening."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import analysis_manager
import app as web_app
import batch_runner
import core
import resources
import sample_registry
from engine import local_env


class P1StabilityTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.sandbox / 'tool'
        self.data = self.root / 'data'
        self.data.mkdir(parents=True)
        (self.root / 'runtime' / 'temp').mkdir(parents=True)
        (self.root / 'outputs').mkdir(parents=True)
        self.enterContext(patch.object(core, 'ROOT', self.root))
        self.enterContext(patch.object(core, 'DATA', self.data))
        self.enterContext(patch.object(analysis_manager, 'ROOT', self.root))
        analysis_manager.STOP_EVENT.clear()
        analysis_manager.LIVE.clear()
        analysis_manager.LIVE['running'] = False

    def tearDown(self):
        analysis_manager.STOP_EVENT.clear()
        analysis_manager.LIVE.clear()
        analysis_manager.LIVE['running'] = False

    # ---------------- P1-7: Stop race fix ----------------
    def test_p1_7_stop_sets_event_even_before_latest_written(self):
        run_dir = self.data / 'runs' / '20261122_new'
        run_dir.mkdir(parents=True)
        analysis_manager.LIVE.update(running=True, run_dir=str(run_dir))
        res = analysis_manager.stop()
        self.assertTrue(res['requested'])
        self.assertTrue(analysis_manager.STOP_EVENT.is_set())
        self.assertTrue((run_dir / 'STOP_REQUESTED').is_file())

    # ---------------- P1-8: Auto-retry + continue_on_error ----------------
    def _setup_two_field_batch(self):
        run_dir = self.data / 'runs' / '20261122_retry'
        run_dir.mkdir(parents=True)
        f1 = self.sandbox / 'f1.oib'
        f2 = self.sandbox / 'f2.oib'
        f1.write_bytes(b'img1')
        f2.write_bytes(b'img2')
        method = core.default_state()['method']
        method['confirmed'] = True
        manifest = {
            'schema': 'manual-roi-imaris-handoff-v1',
            'project_name': 'P1Test',
            'method': method,
            'summary': {'roi_count': 2, 'field_count': 2, 'pending_rois': 0, 'unreviewed_fields': 0},
            'approved': [
                {'key': 'f1::R1', 'path': str(f1), 'image': 'f1.oib', 'group': 'WT', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '1', 'candidate_id': 'R1', 'roi': [1, 10, 1, 10, 1, 5], 'size_xyz': [64, 64, 5], 'source_sha256': core.sha256(f1)},
                {'key': 'f2::R1', 'path': str(f2), 'image': 'f2.oib', 'group': 'WT', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '2', 'candidate_id': 'R1', 'roi': [1, 10, 1, 10, 1, 5], 'size_xyz': [64, 64, 5], 'source_sha256': core.sha256(f2)},
            ],
        }
        snapshot = {
            'fields': [
                {'id': 'id1', 'path': str(f1), 'name': 'f1.oib', 'format': 'OIB', 'size_xyz': [64, 64, 5]},
                {'id': 'id2', 'path': str(f2), 'name': 'f2.oib', 'format': 'OIB', 'size_xyz': [64, 64, 5]},
            ]
        }
        state = {
            'format': 'field_queue_v1',
            'status': 'queued',
            'project_name': 'P1Test',
            'policy': resources.DEFAULTS,
            'fields': [
                {'id': 'id1', 'source': str(f1), 'image': 'f1.oib', 'group': 'WT', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '1', 'roi_count': 1, 'status': 'queued'},
                {'id': 'id2', 'source': str(f2), 'image': 'f2.oib', 'group': 'WT', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '2', 'roi_count': 1, 'status': 'queued'},
            ],
        }
        m_path = run_dir / 'execution_manifest.json'
        core.atomic_json(m_path, manifest)
        core.atomic_json(run_dir / 'project_snapshot.json', snapshot)
        core.atomic_json(run_dir / 'batch_state.json', state)
        return run_dir, m_path

    def test_p1_8_single_field_crash_auto_retries_and_recovers(self):
        run_dir, m_path = self._setup_two_field_batch()
        calls = {'id1': 0, 'id2': 0}

        def fake_convert(field, **_kw):
            return {
                'z_order': 'same_verified',
                'converted': str(self.sandbox / (field['name'] + '.ims')),
                'native_metadata': {'id': field['id']},
                'converted_sha256': '0' * 64,
            }

        def fake_worker(mode, child, parent, state, live, stop_event=None):
            fid = Path(child).parent.name
            if mode == 'run':
                calls[fid] += 1
                if fid == 'id1' and calls[fid] == 1:
                    raise RuntimeError('Simulated Imaris 10.1 crash')

        def fake_verify(child, update_latest=False):
            job = Path(child).parent
            m = json.loads(Path(child).read_text(encoding='utf-8'))
            row = m['approved'][0]
            core.atomic_json(job / 'results.json', {
                'results': [{'row': row, 'engulfed_um3': 2.0, 'total_um3': 10.0, 'percent': 20.0, 'valid': True, 'flags': []}]
            })
            core.atomic_json(job / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': str(job / 'f.ims')}]})

        with patch.object(batch_runner, 'convert', side_effect=fake_convert), \
             patch.object(batch_runner, 'existing_field', return_value=None), \
             patch.object(batch_runner, 'worker', side_effect=fake_worker), \
             patch.object(batch_runner, 'verify', side_effect=fake_verify), \
             patch.object(batch_runner, 'set_keep_awake', return_value=True), \
             patch.object(resources, 'sample', return_value={'system_disk_free_gb': 100.0, 'output_disk_free_gb': 100.0, 'available_ram_gb': 16.0, 'total_ram_gb': 32.0, 'imaris_ram_gb': 1.0, 'cache_gb': 0.1}), \
             patch.object(resources, 'cleanup', return_value={'removed': [], 'bytes': 0}):
            res = batch_runner.run(m_path, lambda _c: None, {}, export_excel=False, continue_on_error=True, max_field_retries=1, retry_delay_sec=0.0)
        self.assertTrue(res['complete'])
        self.assertEqual(calls, {'id1': 2, 'id2': 1})
        st = json.loads((run_dir / 'batch_state.json').read_text(encoding='utf-8'))
        self.assertEqual(st['status'], 'complete')
        self.assertEqual(st['fields'][0]['retry_count'], 1)

    def test_batch_persists_complete_before_deleting_conversion(self):
        import completion_recovery

        run_dir, manifest = self._setup_two_field_batch()
        field_job = run_dir / 'field_jobs' / 'id1'
        converted = self.data / 'converted_sources' / 'id1' / 'f1_src_1234.ims'
        converted.parent.mkdir(parents=True)
        converted.write_bytes(b'converted source')
        saw_verified_cleanup = False

        class PowerLoss(BaseException):
            pass

        def worker(mode, child, *_args, **_kwargs):
            if mode == 'release':
                core.atomic_json(Path(child).parent / 'released.json', {'dataset_released': True})

        def verify(child, **_kwargs):
            job = Path(child).parent
            field = job / 'field'
            field.mkdir()
            final = field / 'f1_result_1234.ims'
            final.write_bytes(b'final IMS')
            core.atomic_json(field / 'field_verified.json', {'final_ims': str(final)})
            core.atomic_json(job / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': str(final)}]})

        real_cleanup = resources.cleanup

        def cleanup(job, *args, **kwargs):
            nonlocal saw_verified_cleanup
            if job == field_job:
                state = json.loads((run_dir / 'batch_state.json').read_text(encoding='utf-8'))
                self.assertEqual(state['fields'][0]['status'], 'complete')
                real_cleanup(job, *args, **kwargs)
                self.assertFalse(converted.exists())
                saw_verified_cleanup = True
                raise PowerLoss
            return real_cleanup(job, *args, **kwargs)

        with patch.object(batch_runner, 'convert', return_value={
            'converted': str(converted), 'converted_sha256': core.sha256(converted),
            'native_metadata': {'id': 'id1'}, 'z_order': 'same_verified',
        }), patch.object(batch_runner, 'worker', side_effect=worker), \
             patch.object(batch_runner, 'verify', side_effect=verify), \
             patch.object(batch_runner, 'set_keep_awake', return_value=True), \
             patch.object(batch_runner, '_set_keep_awake', return_value=True), \
             patch.object(resources, 'sample', return_value={}), \
             patch.object(resources, 'violations', return_value=[]), \
             patch.object(resources, 'cleanup', side_effect=cleanup):
            with self.assertRaises(PowerLoss):
                batch_runner.run(manifest, lambda _child: None, {}, export_excel=False)
        self.assertTrue(saw_verified_cleanup)

        # An older interrupted version can have the same evidence but a stale status.
        checkpoint = run_dir / 'batch_state.json'
        state = json.loads(checkpoint.read_text(encoding='utf-8'))
        state['fields'][0]['status'] = 'verifying'
        core.atomic_json(checkpoint, state)
        with patch.object(batch_runner, 'set_keep_awake', return_value=True), \
             patch.object(batch_runner, '_set_keep_awake', return_value=True), \
             patch.object(resources, 'sample', return_value={}), \
             patch.object(resources, 'violations', return_value=[]), \
             patch.object(resources, 'cleanup', side_effect=PowerLoss), \
             patch.object(batch_runner, 'convert') as convert, \
             patch.object(completion_recovery, 'verify_single_field_job') as verify_existing:
            with self.assertRaises(PowerLoss):
                batch_runner.run(manifest, lambda _child: None, {}, export_excel=False)
        verify_existing.assert_called_once_with(field_job, field_job / 'execution_manifest.json')
        convert.assert_not_called()
        state = json.loads(checkpoint.read_text(encoding='utf-8'))
        self.assertEqual(state['fields'][0]['status'], 'complete')

    def test_p1_8_continue_on_error_produces_partial_failed_with_checkpoints(self):
        run_dir, m_path = self._setup_two_field_batch()
        calls = {'id1': 0, 'id2': 0}

        def fake_convert(field, **_kw):
            return {
                'z_order': 'same_verified',
                'converted': str(self.sandbox / (field['name'] + '.ims')),
                'native_metadata': {'id': field['id']},
                'converted_sha256': '0' * 64,
            }

        def fake_worker(mode, child, parent, state, live, stop_event=None):
            fid = Path(child).parent.name
            if mode == 'run':
                calls[fid] += 1
                if fid == 'id1':
                    raise RuntimeError('Persistent bad image crash')

        def fake_verify(child, update_latest=False):
            job = Path(child).parent
            m = json.loads(Path(child).read_text(encoding='utf-8'))
            row = m['approved'][0]
            core.atomic_json(job / 'results.json', {
                'results': [{'row': row, 'engulfed_um3': 2.0, 'total_um3': 10.0, 'percent': 20.0, 'valid': True, 'flags': []}]
            })
            core.atomic_json(job / 'final_verified.json', {'complete': True, 'fields': [{'final_ims': str(job / 'f.ims')}]})

        with patch.object(batch_runner, 'convert', side_effect=fake_convert), \
             patch.object(batch_runner, 'existing_field', return_value=None), \
             patch.object(batch_runner, 'worker', side_effect=fake_worker), \
             patch.object(batch_runner, 'verify', side_effect=fake_verify), \
             patch.object(batch_runner, 'set_keep_awake', return_value=True), \
             patch.object(resources, 'sample', return_value={'system_disk_free_gb': 100.0, 'output_disk_free_gb': 100.0, 'available_ram_gb': 16.0, 'total_ram_gb': 32.0, 'imaris_ram_gb': 1.0, 'cache_gb': 0.1}), \
             patch.object(resources, 'cleanup', return_value={'removed': [], 'bytes': 0}):
            res = batch_runner.run(m_path, lambda _c: None, {}, export_excel=False, continue_on_error=True, max_field_retries=1, retry_delay_sec=0.0)
        self.assertTrue(res['partial_failed'])
        self.assertEqual(res['failed_fields'], ['id1'])
        self.assertEqual(res['completed_count'], 1)
        self.assertEqual(calls, {'id1': 2, 'id2': 1})
        st = json.loads((run_dir / 'batch_state.json').read_text(encoding='utf-8'))
        self.assertEqual(st['status'], 'partial_failed')
        self.assertEqual(st['fields'][0]['status'], 'failed')
        self.assertEqual(st['fields'][1]['status'], 'complete')

    # ---------------- P1-11 & P1-12: Dual thread pools & JOBS eviction ----------------
    def test_p1_11_12_dual_pools_and_jobs_cap(self):
        gate = threading.Event()
        imaris_started = threading.Event()

        def slow_imaris():
            imaris_started.set()
            gate.wait(timeout=3)
            return 'imaris-ok'

        j_imaris = web_app.job_submit(slow_imaris, pool='imaris')['job']
        self.assertTrue(imaris_started.wait(timeout=2))
        # IO pool MUST finish immediately without waiting for IMARIS_POOL
        j_io = web_app.job_submit(lambda: 'io-ok', pool='io')['job']
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with web_app.JOBS_LOCK:
                if web_app.JOBS[j_io]['status'] == 'done':
                    break
            time.sleep(0.02)
        with web_app.JOBS_LOCK:
            self.assertEqual(web_app.JOBS[j_io]['status'], 'done')
            self.assertIn('queued_at', web_app.JOBS[j_io])
            self.assertIn('started_at', web_app.JOBS[j_io])
        gate.set()

        # Verify JOBS eviction cap
        with web_app.JOBS_LOCK:
            for i in range(web_app.MAX_JOBS_RETAINED + 25):
                web_app.JOBS[f'fake-{i}'] = {'id': f'fake-{i}', 'status': 'done', 'ts': float(i)}
        web_app.job_submit(lambda: 'ok', pool='io')
        with web_app.JOBS_LOCK:
            self.assertLessEqual(len(web_app.JOBS), web_app.MAX_JOBS_RETAINED)

    # ---------------- P1-13 & P1-15: Drive enumeration & atomic config ----------------
    def test_p1_13_15_system_drive_and_atomic_write(self):
        with patch.dict(os.environ, {'SystemDrive': 'D:'}):
            self.assertEqual(resources._system_drive_root(), 'D:\\')
        drives = local_env._fixed_drives()
        self.assertTrue(len(drives) >= 1 and all(len(d) == 2 and d[1] == ':' for d in drives))

        cfg_p = self.sandbox / 'atomic_test.json'
        local_env.atomic_write_json(cfg_p, {'ok': True, 'v': 42})
        self.assertEqual(json.loads(cfg_p.read_text(encoding='utf-8')), {'ok': True, 'v': 42})
        self.assertEqual(list(self.sandbox.glob('atomic_test.json.*.tmp')), [])

    # ---------------- P1-16: /api/save during running batch ----------------
    def test_p1_16_save_guards_method_and_returns_notice_while_running(self):
        s = core.state()
        s['fields'] = [{
            'id': 'f1', 'name': 'img.oib', 'path': str(self.sandbox / 'img.oib'), 'format': 'OIB',
            'size_xyz': [64, 64, 5], 'spacing_xyz_um': [0.2, 0.2, 1.0],
            'channels': ['DAPI', 'MOAB2', 'IBA1', 'CD68'],
            'status': 'unreviewed', 'preview_ready': False, 'review_note': '', 'next_roi_number': 1,
            'sample': {'group': '', 'mouse_id': '', 'section_id': '', 'field_id': ''},
            'rois': [],
        }]
        s = core.commit(s)

        server = ThreadingHTTPServer(('127.0.0.1', 0), web_app.Handler)
        port = server.server_port
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            def post(path, body):
                req = urllib.request.Request(
                    f'http://127.0.0.1:{port}{path}',
                    data=json.dumps(body).encode('utf-8'),
                    headers={'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{port}'},
                    method='POST',
                )
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode('utf-8'))
                except urllib.error.HTTPError as err:
                    return err.code, json.loads(err.read().decode('utf-8'))

            analysis_manager.LIVE['running'] = True

            # 1. Modifying method threshold while running MUST be rejected
            payload_bad = sample_registry.decorate(core.state())
            payload_bad['method']['roles']['target']['threshold'] = 999
            code, body = post('/api/save', payload_bad)
            self.assertEqual(code, 400)
            self.assertIn('分析方案与全局 Z 范围已锁定', body['error'])

            # 2. Modifying z_policy while running MUST be rejected
            payload_bad_z = sample_registry.decorate(core.state())
            payload_bad_z['z_policy']['range'] = [1, 4]
            code, body = post('/api/save', payload_bad_z)
            self.assertEqual(code, 400)
            self.assertIn('分析方案与全局 Z 范围已锁定', body['error'])

            # 3. Modifying ROI / note while running succeeds AND includes running_batch_notice
            payload_roi = sample_registry.decorate(core.state())
            payload_roi['fields'][0]['review_note'] = 'edited during batch'
            code, body = post('/api/save', payload_roi)
            self.assertEqual(code, 200)
            self.assertIn('下一批次生效', body.get('running_batch_notice', ''))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
