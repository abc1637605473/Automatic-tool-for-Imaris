"""Regression tests for Backend P2 refactoring (route table, versioning/migration, Chinese error codes, PEP 8)."""
import json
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
import core
import version


class P2BackendRefactorTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.sandbox / 'tool'
        self.data = self.root / 'data'
        self.data.mkdir(parents=True)
        (self.root / 'runtime' / 'temp').mkdir(parents=True)
        self.enterContext(patch.object(core, 'ROOT', self.root))
        self.enterContext(patch.object(core, 'DATA', self.data))
        analysis_manager.LIVE.clear()
        analysis_manager.LIVE['running'] = False

    def tearDown(self):
        analysis_manager.LIVE.clear()
        analysis_manager.LIVE['running'] = False

    def test_p2_19_version_and_legacy_schema_migration(self):
        # Write a minimal v0.1-style project.json missing modern fields
        legacy_v01 = {
            'revision': 7,
            'method': {
                'roles': {
                    'target': {'protein': 'MOAB2', 'channel': 2, 'threshold': 1600},
                    'cell': {'protein': 'IBA1', 'channel': 3, 'threshold': 1100},
                    'compartment': {'protein': 'CD68', 'channel': 4, 'threshold': 1900},
                },
                'smooth_um': 0.25,
                'confirmed': True,
            },
            'fields': [{
                'id': 'legacy1',
                'name': 'old.oib',
                'path': 'D:/old.oib',
                'channels': ['DAPI', 'MOAB2', 'IBA1', 'CD68'],
                'sample': {'group': 'WT', 'mouse_id': 'M1'},
                'rois': [{'id': 'R1', 'roi': [1, 10, 1, 10, 1, 5], 'decision': 'keep'}],
            }],
        }
        core.atomic_json(self.data / 'project.json', legacy_v01)

        loaded = core.state()
        self.assertEqual(loaded['schema_version'], version.SCHEMA_VERSION)
        self.assertEqual(loaded['revision'], 7)
        self.assertEqual(loaded['project_name'], '')
        self.assertEqual(loaded['z_policy'], {'mode': 'global', 'range': [1, 9]})
        # Existing user thresholds & ROIs preserved losslessly
        self.assertEqual(loaded['method']['roles']['target']['threshold'], 1600)
        self.assertEqual(loaded['method']['smooth_um'], 0.25)
        self.assertIn('template_defaults_acknowledged', loaded['method'])
        self.assertIn('automatic_threshold', loaded['method'])
        self.assertEqual(loaded['fields'][0]['rois'][0]['id'], 'R1')
        self.assertEqual(loaded['fields'][0]['sample']['field_id'], '')
        self.assertEqual(loaded['fields'][0]['review_note'], '')
        self.assertEqual(loaded['fields'][0]['next_roi_number'], 1)

    def test_p2_18_20_route_table_requires_idle_and_chinese_error_codes(self):
        self.assertIn('/api/state', web_app.GET_ROUTES)
        self.assertIn('/api/save', web_app.POST_ROUTES)
        self.assertIn('/api/confirm-method', web_app.POST_ROUTES)

        server = ThreadingHTTPServer(('127.0.0.1', 0), web_app.Handler)
        port = server.server_port
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            def call(method, path, body=None):
                data = json.dumps(body).encode('utf-8') if body is not None else None
                headers = {'Origin': f'http://127.0.0.1:{port}'}
                if data is not None:
                    headers['Content-Type'] = 'application/json'
                req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data, headers=headers, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode('utf-8'))
                except urllib.error.HTTPError as err:
                    return err.code, json.loads(err.read().decode('utf-8'))

            code, st = call('GET', '/api/state')
            self.assertEqual(code, 200)
            self.assertEqual(st['version'], version.TOOL_VERSION)

            code, err = call('POST', '/api/nonexistent', {})
            self.assertEqual(code, 404)
            self.assertIn('[E_UNKNOWN_ENDPOINT]', err['error'])

            # @requires_idle blocks mutations while running
            analysis_manager.LIVE['running'] = True
            code, err2 = call('POST', '/api/environment/imaris-path', {'path': 'C:/'})
            self.assertEqual(code, 400)
            self.assertIn('统计运行中', err2['error'])
        finally:
            server.shutdown()
            server.server_close()

    def test_p2_17_no_semicolon_statement_chaining_in_all_backend_modules(self):
        import tokenize

        real_root = Path(__file__).resolve().parents[1]
        targets = sorted(list(real_root.glob('*.py')) + list((real_root / 'engine').glob('*.py')))
        self.assertGreater(len(targets), 10)
        for path in targets:
            with path.open('rb') as f:
                for tok in tokenize.tokenize(f.readline):
                    if tok.type == tokenize.OP and tok.string == ';':
                        self.fail(f'Found semicolon statement chaining in {path.name}:{tok.start[0]}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
