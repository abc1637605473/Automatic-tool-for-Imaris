"""Regression tests for P0-1, P0-3, P0-4, and P0-5 hardening items."""
import hashlib
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import app as web_app
import batch_runner
import core
import maintenance
import sample_registry
from engine import local_env


class P0HardeningTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.sandbox / 'tool'
        self.data = self.root / 'data'
        self.data.mkdir(parents=True)
        (self.root / 'runtime' / 'temp').mkdir(parents=True)
        (self.root / 'outputs').mkdir(parents=True)
        self.enterContext(patch.object(core, 'ROOT', self.root))
        self.enterContext(patch.object(core, 'DATA', self.data))

    # ---------------- P0-1 ----------------
    def test_p0_1_keep_awake_flags(self):
        calls = []
        with patch('ctypes.windll.kernel32.SetThreadExecutionState', side_effect=lambda flags: calls.append(flags) or 1):
            self.assertTrue(batch_runner.set_keep_awake(True))
            self.assertTrue(batch_runner.set_keep_awake(False))
        self.assertEqual(calls, [0x80000003, 0x80000000])

    # ---------------- P0-3 ----------------
    def test_p0_3_scripts_and_readme_unblock_coverage(self):
        real_root = Path(__file__).resolve().parents[1]
        for script_name in ('Start-Tool.ps1', 'Stop-Tool.ps1', 'Restore-Imaris-Registry.ps1', 'Start-Imaris-Local.ps1'):
            txt = (real_root / script_name).read_text(encoding='utf-8')
            self.assertIn('Unblock-File', txt, f'{script_name} missing Unblock-File')
        readme = (real_root / 'README.md').read_text(encoding='utf-8')
        self.assertIn('Zone.Identifier', readme)
        self.assertIn('Unblock-File', readme)

    # ---------------- P0-4 ----------------
    def test_p0_4_external_data_dir_validation(self):
        ext = self.sandbox / 'external_user_data'
        self.assertEqual(core.validate_data_dir(ext), ext.resolve())
        with self.assertRaisesRegex(ValueError, '根目录'):
            core.validate_data_dir('C:\\')
        if os.name == 'nt':
            with self.assertRaisesRegex(ValueError, 'Windows 系统目录'):
                core.validate_data_dir(os.environ.get('SystemRoot', r'C:\Windows'))

    def test_p0_4_full_legacy_migration_runs_outputs_profile(self):
        legacy_root = self.sandbox / 'MOAB2_Old_v03'
        legacy_data = legacy_root / 'data'
        legacy_runs = legacy_data / 'runs' / '20261120_run1'
        field_dir = legacy_runs / 'field_jobs' / 'abc123' / 'field'
        field_dir.mkdir(parents=True)
        (legacy_data / 'previews' / 'f1').mkdir(parents=True)
        (legacy_data / 'previews' / 'f1' / 'c2_mip.png').write_bytes(b'png')
        (legacy_root / 'outputs' / 'Proj_20261120_run1').mkdir(parents=True)
        (legacy_root / 'outputs' / 'Proj_20261120_run1' / 'summary.xlsx').write_bytes(b'xlsx')
        prof_dir = legacy_root / 'runtime' / 'native_profile'
        prof_dir.mkdir(parents=True)
        core.atomic_json(prof_dir / 'profile.json', {'edit': [10, 20], 'unify': [30, 40], 'client_size': [1000, 800], 'dpi': 96})
        for fn in ('edit_inactive.png', 'edit_active.png', 'unify_label.png'):
            (prof_dir / fn).write_bytes(b'anchor')

        raw_img = self.sandbox / 'img1.oib'
        raw_img.write_bytes(b'raw-oib')
        proj = core.default_state()
        proj['fields'] = [{
            'id': 'f1', 'name': 'img1.oib', 'path': str(raw_img), 'format': 'OIB',
            'size_xyz': [64, 64, 5], 'spacing_xyz_um': [0.2, 0.2, 1.0],
            'channels': ['DAPI', 'MOAB2', 'IBA1', 'CD68'],
            'status': 'selected', 'preview_ready': True, 'review_note': '', 'next_roi_number': 2,
            'sample': {'group': 'WT', 'mouse_id': 'M1', 'section_id': '1', 'field_id': '1'},
            'rois': [{'id': 'R1', 'roi': [1, 10, 1, 10, 1, 5], 'decision': 'keep', 'note': ''}],
        }]
        core.atomic_json(legacy_data / 'project.json', proj)
        core.atomic_json(legacy_data / 'directories.json', {'sources': []})
        core.atomic_json(legacy_data / 'resource_policy.json', {'min_available_ram_gb': 0.5})

        # Populate run manifest & field_verified.json referencing legacy_data path
        row_obj = {
            'key': 'f1::R1',
            'path': str(raw_img),
            'source_sha256': core.sha256(raw_img),
            'candidate_id': 'R1',
            'roi': [1, 10, 1, 10, 1, 5],
            'converted_source': str(legacy_data / 'converted_sources' / 'img1.ims'),
        }
        manifest_bytes = json.dumps({'approved': [row_obj], 'method': proj['method']}).encode('utf-8')
        manifest_path = legacy_runs / 'field_jobs' / 'abc123' / 'execution_manifest.json'
        manifest_path.write_bytes(manifest_bytes)
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        legacy_final_ims = field_dir / 'final_field.ims'
        legacy_final_ims.write_bytes(b'ims-content')
        core.atomic_json(field_dir / 'field_verified.json', {
            'manifest_sha256': manifest_sha,
            'final_ims': str(legacy_final_ims),
            'final_sha256': core.sha256(legacy_final_ims),
            'saved_parameters_verified': True,
            'raw_channels_unchanged': True,
            'results': [{
                'row': row_obj,
                'verified': True,
                'valid': True,
                'engulfed_um3': 10.0,
                'total_um3': 40.0,
                'percent': 25.0,
            }],
        })
        core.atomic_json(legacy_data / 'latest_analysis.json', {
            'run_dir': str(legacy_runs),
            'manifest': str(legacy_runs / 'execution_manifest.json'),
            'status': 'complete',
        })

        res = maintenance.import_legacy_directory(str(legacy_root))
        self.assertEqual(res['copied_runs'], 1)
        self.assertEqual(res['copied_outputs'], 1)
        self.assertFalse(res.get('copied_profile', False))

        # Migrated execution_manifest.json SHA-256 MUST stay unchanged while field_verified.json final_ims is rewritten
        # AND results[*].row MUST stay identical to execution_manifest.json so completion_recovery._verified_results passes!
        new_manifest = self.data / 'runs' / '20261120_run1' / 'field_jobs' / 'abc123' / 'execution_manifest.json'
        self.assertEqual(core.sha256(new_manifest), manifest_sha)
        new_fv = json.loads((self.data / 'runs' / '20261120_run1' / 'field_jobs' / 'abc123' / 'field' / 'field_verified.json').read_text(encoding='utf-8'))
        self.assertTrue(new_fv['final_ims'].startswith(str(self.data.resolve())))
        self.assertTrue(Path(new_fv['final_ims']).is_file())
        self.assertEqual(new_fv['results'][0]['row'], row_obj)

        import completion_recovery
        verified = completion_recovery._verified_results(
            new_manifest.parent,
            new_manifest,
            {'f1::R1': row_obj},
            {Path(new_fv['final_ims']).resolve()},
        )
        self.assertIn('f1::R1', verified)

        new_la = json.loads((self.data / 'latest_analysis.json').read_text(encoding='utf-8'))
        self.assertTrue(new_la['run_dir'].startswith(str(self.data.resolve())))
        self.assertTrue((self.root / 'outputs' / 'Proj_20261120_run1' / 'summary.xlsx').is_file())
        self.assertFalse((self.root / 'runtime' / 'native_profile' / 'profile.json').exists())
        self.assertTrue((self.data / 'resource_policy.json').is_file())

        # Undo restores previous latest_analysis absence
        maintenance.restore_last_reset()
        self.assertFalse((self.data / 'latest_analysis.json').exists())

    # ---------------- P0-5 ----------------
    def test_p0_5_backend_template_defaults_enforcement_via_http(self):
        s = core.state()
        s['fields'] = [{
            'id': 'f1', 'name': 'sample.oib', 'path': str(self.sandbox / 'sample.oib'), 'format': 'OIB',
            'size_xyz': [64, 64, 5], 'spacing_xyz_um': [0.2, 0.2, 1.0],
            'channels': ['DAPI', 'MOAB2', 'IBA1', 'CD68'],
            'status': 'unreviewed', 'preview_ready': False, 'review_note': '', 'next_roi_number': 1,
            'sample': {'group': '', 'mouse_id': '', 'section_id': '', 'field_id': ''},
            'rois': [],
        }]
        s = core.commit(s)

        # Channel warning check: mapping IBA1 to DAPI channel produces a warning
        bad_m = json.loads(json.dumps(s['method']))
        bad_m['roles']['cell']['channel'] = 1
        warns = core.method_channel_warnings(bad_m, s['fields'])
        self.assertTrue(any('DAPI' in w for w in warns))

        # Start ephemeral local HTTP server using app.Handler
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

            # 1. Confirming default thresholds WITHOUT acknowledge_template_defaults MUST be rejected
            code, body = post('/api/confirm-method', {'revision': s['revision']})
            self.assertEqual(code, 400)
            self.assertIn('TEMPLATE_DEFAULTS_UNCONFIRMED', body['error'])

            # 2. Forging template_defaults_acknowledged via /api/save MUST be stripped/reset
            forged = sample_registry.decorate(core.state())
            forged['method']['template_defaults_acknowledged'] = True
            forged['method']['confirmed'] = True
            code, saved = post('/api/save', forged)
            self.assertEqual(code, 200)
            self.assertFalse(saved['state']['method']['confirmed'])
            self.assertFalse(saved['state']['method']['template_defaults_acknowledged'])
            self.assertTrue(saved['state']['method']['is_template_defaults'])

            # 3. Confirming WITH acknowledge_template_defaults=True succeeds and persists
            code, confirmed = post('/api/confirm-method', {
                'revision': saved['state']['revision'],
                'acknowledge_template_defaults': True,
            })
            self.assertEqual(code, 200)
            self.assertTrue(confirmed['state']['method']['confirmed'])
            self.assertTrue(confirmed['state']['method']['template_defaults_acknowledged'])

            # 4. Modifying a threshold away from template defaults resets confirmed, then confirms WITHOUT ack flag
            edited = confirmed['state']
            edited['method']['roles']['target']['threshold'] = 1600
            code, saved2 = post('/api/save', edited)
            self.assertEqual(code, 200)
            self.assertFalse(saved2['state']['method']['confirmed'])
            self.assertFalse(saved2['state']['method']['is_template_defaults'])

            code, confirmed2 = post('/api/confirm-method', {'revision': saved2['state']['revision']})
            self.assertEqual(code, 200)
            self.assertTrue(confirmed2['state']['method']['confirmed'])
            self.assertFalse(confirmed2['state']['method']['template_defaults_acknowledged'])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
