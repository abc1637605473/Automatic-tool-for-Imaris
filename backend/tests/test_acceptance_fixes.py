"""Regression tests for full-stack acceptance audit fixes (BC-1..3, BM-1..8, Minor)."""
import copy
import json
import os
import shutil
import tempfile
import threading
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
import directories
import maintenance
import resources
from engine import local_env, native_paths, output_route


class AcceptanceBackendFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.tmp / 'data'
        self.data.mkdir(parents=True, exist_ok=True)
        self.enterContext(patch.object(core, 'DATA', self.data))
        with analysis_manager.LOCK:
            self._orig_live = copy.deepcopy(analysis_manager.LIVE)
            analysis_manager.LIVE.clear()
            analysis_manager.LIVE['running'] = False

    def tearDown(self):
        with analysis_manager.LOCK:
            analysis_manager.LIVE.clear()
            analysis_manager.LIVE.update(self._orig_live)

    def test_bc1_external_data_dir_allowed_in_engine_and_resources(self):
        ext_data = (self.tmp / 'external_user_data').resolve()
        ext_data.mkdir(parents=True, exist_ok=True)
        job_dir = ext_data / 'runs' / 'run_ext' / 'field_jobs' / 'f1'
        sub = job_dir / 'field'
        sub.mkdir(parents=True, exist_ok=True)
        core.atomic_json(sub / 'field_verified.json', {'ok': True})
        imp = sub / 'imported_tmp.ims'
        imp.write_bytes(b'dummy')
        with patch.dict(os.environ, {'MOAB2_DATA_DIR': str(ext_data)}):
            roots = local_env.allowed_data_roots()
            self.assertIn(ext_data, roots)
            self.assertTrue(local_env.is_within_roots(ext_data / 'converted_sources' / 'a.ims'))
            resolved = native_paths.native(ext_data / 'converted_sources' / 'a.ims')
            self.assertEqual(Path(resolved).resolve(), (ext_data / 'converted_sources' / 'a.ims').resolve())
        with patch.object(core, 'DATA', ext_data):
            res = resources.cleanup(job_dir, 'a' * 64, released=True, enabled=True)
            self.assertEqual(len(res['removed']), 1)
            self.assertFalse(imp.exists())

    def test_bc2_corrupt_project_json_recovers_from_history(self):
        st = core.state()
        st['project_name'] = 'RecoveredProject'
        st['method']['roles']['target']['threshold'] = 2222
        with core.LOCK:
            core.commit(st)
            st2 = core.state()
            st2['project_name'] = 'SecondCommit'
            core.commit(st2)
        # Corrupt active project.json
        (self.data / 'project.json').write_text('{corrupt truncated json', encoding='utf-8')
        restored = core.state()
        self.assertEqual(restored['project_name'], 'RecoveredProject')
        self.assertEqual(restored['method']['roles']['target']['threshold'], 2222)
        self.assertIn('recovered_from_backup', restored)
        corrupt_files = list(self.data.glob('project.json.corrupt.*'))
        self.assertEqual(len(corrupt_files), 1)

    def test_bc3_import_legacy_directory_preserves_v01_custom_thresholds(self):
        legacy_root = self.tmp / 'legacy_v01'
        legacy_data = legacy_root / 'data'
        legacy_data.mkdir(parents=True, exist_ok=True)
        # Legacy v0.1 project missing automatic_threshold / background_subtraction / split_touching_objects / field status
        legacy_proj = {
            'project_name': 'OldExp',
            'method': {
                'roles': {
                    'target': {'protein': 'MOAB2', 'channel': 2, 'threshold': 3100},
                    'cell': {'protein': 'IBA1', 'channel': 3, 'threshold': 1650},
                    'compartment': {'protein': 'CD68', 'channel': 4, 'threshold': 2400},
                },
                'smooth_um': 0.25,
                'confirmed': True,
            },
            'fields': [{
                'id': 'f_old',
                'name': 'WT_M1_S1_F1.oib',
                'path': str(self.tmp / 'WT_M1_S1_F1.oib'),
                'format': 'OIB',
                'size_xyz': [64, 64, 5],
                'spacing_xyz_um': [0.2, 0.2, 1.0],
                'channels': ['DAPI', 'MOAB2', 'IBA1', 'CD68'],
                'sample': {'group': 'WT', 'mouse_id': 'M1', 'section_id': 'S1'},
            }],
        }
        core.atomic_json(legacy_data / 'project.json', legacy_proj)
        res = maintenance.import_legacy_directory(str(legacy_root))
        imported_method = res['state']['method']
        self.assertEqual(imported_method['roles']['target']['threshold'], 3100)
        self.assertEqual(imported_method['roles']['cell']['threshold'], 1650)
        self.assertEqual(imported_method['roles']['compartment']['threshold'], 2400)
        self.assertFalse(imported_method['confirmed'])
        self.assertFalse(imported_method['template_defaults_acknowledged'])
        self.assertEqual(res['warnings'], [])

    def test_bm5_output_route_work_inside_portable_root(self):
        self.assertEqual(output_route.WORK, core.ROOT / 'work')
        with self.assertRaises(ValueError) as ctx:
            output_route.checked(self.tmp / 'outside')
        self.assertNotIn(str(output_route.WORK), str(ctx.exception))
        self.assertNotIn(str(self.tmp), str(ctx.exception))
        self.assertIn('[E_OUTPUT_PATH]', str(ctx.exception))

    def test_bm6_resources_sample_tolerates_corrupt_native_session(self):
        sess = core.ROOT / 'runtime' / 'native_session.json'
        existed = sess.exists()
        backup = sess.read_bytes() if existed else None
        try:
            sess.parent.mkdir(parents=True, exist_ok=True)
            sess.write_text('{broken', encoding='utf-8')
            snap = resources.sample(full=False)
            self.assertEqual(snap['imaris_ram_gb'], 0.0)
        finally:
            if existed and backup is not None:
                sess.write_bytes(backup)
            else:
                sess.unlink(missing_ok=True)

    def test_bm8_filename_order_disambiguates_colliding_stems(self):
        import test_core
        template, _ = test_core.CoreChecks().fixture()
        dir_a = self.tmp / 'dirA'
        dir_b = self.tmp / 'dirB'
        dir_a.mkdir()
        dir_b.mkdir()
        p_a = dir_a / 'same.ims'
        p_b = dir_b / 'same.ims'
        shutil.copy2(template['path'], p_a)
        shutil.copy2(template['path'], p_b)
        st = core.state()
        st['sample_config'] = {
            'organization_mode': 'filename_order',
            'groups': ['WT'],
            'mouse_regex': r'(?i)(?:^|[_\-\s])(M\d+)(?:$|[_\-\s])',
            'section_regex': r'(?i)(?:^|[_\-\s])(S\d+)(?:$|[_\-\s])',
            'field_regex': r'(?i)(?:^|[_\-\s])(F\d+)(?:$|[_\-\s])',
        }
        st['method']['roles']['target']['channel'] = 1
        st['method']['roles']['cell']['channel'] = 2
        st['method']['roles']['compartment']['channel'] = 3
        st['method']['confirmed'] = True
        st['z_policy']['range'] = [1, 5]
        for idx, p in enumerate((p_a, p_b), start=1):
            f = copy.deepcopy(template)
            f.update(
                id='fid_%d' % idx,
                name='same.ims',
                path=str(p),
                source_mtime_ns=p.stat().st_mtime_ns,
                status='selected',
                sample={'group': '', 'mouse_id': '', 'section_id': '', 'field_id': 'same'},
                rois=[{'id': 'R1', 'roi': [2, 20, 3, 21, 1, 5], 'decision': 'keep', 'z_confirmed': True}],
            )
            st['fields'].append(f)
        with core.LOCK:
            core.commit(st)
        frozen = core.freeze()
        manifest = json.loads(Path(frozen['manifest']).read_text(encoding='utf-8'))
        identities = {
            (r['group'], r['mouse_id'], r['section_id'], r['field_id'])
            for r in manifest['approved']
        }
        self.assertEqual(len(identities), 2)

    def test_bm1_bm3_http_hardening_and_idle_guards(self):
        srv = ThreadingHTTPServer(('127.0.0.1', 0), web_app.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = f'http://127.0.0.1:{port}'

        def post_raw(path, raw_bytes, content_length=None):
            h = {'Content-Type': 'application/json', 'Origin': base}
            if content_length is not None:
                h['Content-Length'] = str(content_length)
            r = urllib.request.Request(base + path, data=raw_bytes, headers=h, method='POST')
            try:
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, resp.read().decode('utf-8')
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode('utf-8')

        try:
            # Non-dict JSON body rejected cleanly
            code, txt = post_raw('/api/save', b'[1,2,3]')
            self.assertEqual(code, 400)
            self.assertIn('[E_BAD_JSON]', txt)

            # UNC / colon static probe rejected with 404 before .resolve()
            r_unc = urllib.request.Request(base + '/previews///evil/share/a.png')
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(r_unc, timeout=5)
            self.assertEqual(ctx.exception.code, 404)

            # Starting state blocks /api/import and /api/confirm-method via @requires_idle
            analysis_manager.set_live(running=False, starting=True)
            for ep in ('/api/import', '/api/confirm-method', '/api/add'):
                c, m = post_raw(ep, b'{}')
                self.assertEqual(c, 400)
                self.assertIn('运行中', m)

            # _get_jobs returns detached copy
            with web_app.JOBS_LOCK:
                web_app.JOBS['copy_test'] = {'id': 'copy_test', 'status': 'done', 'result': {'k': 1}}
            snap = web_app._get_jobs(None, {'id': ['copy_test']})
            snap['result']['k'] = 999
            with web_app.JOBS_LOCK:
                self.assertEqual(web_app.JOBS['copy_test']['result']['k'], 1)
                web_app.JOBS.pop('copy_test', None)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_bm4_batch_convert_error_honors_continue_on_error(self):
        run_dir = self.data / 'runs' / 'conv_fail_run'
        run_dir.mkdir(parents=True, exist_ok=True)
        src1 = self.tmp / 'bad.oib'
        src1.write_bytes(b'bad')
        src_sha = core.sha256(src1)
        manifest_path = run_dir / 'execution_manifest.json'
        core.atomic_json(manifest_path, {
            'approved': [{
                'key': 'f1/R1',
                'path': str(src1),
                'image': 'bad.oib',
                'roi': [1, 10, 1, 10, 1, 5],
                'size_xyz': [64, 64, 5],
                'source_sha256': src_sha,
            }],
            'method': core.default_state()['method'],
            'summary': {'roi_count': 1, 'field_count': 1},
        })
        core.atomic_json(run_dir / 'project_snapshot.json', {
            'fields': [{'id': 'f1', 'name': 'bad.oib', 'path': str(src1), 'format': 'OIB', 'source_sha256': src_sha}],
        })
        core.atomic_json(run_dir / 'batch_state.json', {
            'status': 'prepared',
            'policy': resources.DEFAULTS,
            'fields': [{'id': 'f1', 'source': str(src1), 'image': 'bad.oib', 'status': 'queued'}],
        })
        live = {'running': True}
        with patch.object(batch_runner, 'convert', side_effect=RuntimeError('[E_CONVERTER_FAILED] 坏图')), \
             patch.object(batch_runner, 'existing_field', return_value=None), \
             patch.object(resources, 'sample', return_value={'system_disk_free_gb': 100, 'output_disk_free_gb': 100, 'available_ram_gb': 16, 'imaris_ram_gb': 0.0, 'cache_gb': 0.0}), \
             patch.object(batch_runner, 'set_keep_awake', return_value=True):
            outcome = batch_runner.run(manifest_path, lambda _m: None, live, continue_on_error=True)
        self.assertTrue(outcome['partial_failed'])
        bs = json.loads((run_dir / 'batch_state.json').read_text(encoding='utf-8'))
        self.assertEqual(bs['status'], 'partial_failed')
        self.assertEqual(bs['fields'][0]['status'], 'failed')
        self.assertIn('[E_CONVERTER_FAILED]', bs['fields'][0]['error'])


if __name__ == '__main__':
    unittest.main()
