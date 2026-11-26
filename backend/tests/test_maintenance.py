"""Unit tests for safe internal maintenance (reset & restore) and directory removal."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import core
import directories
import maintenance


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = sandbox / 'tool'
        self.data = self.root / 'data'
        self.data.mkdir(parents=True)
        (self.root / 'runtime' / 'temp').mkdir(parents=True)
        (self.root / 'outputs').mkdir(parents=True)
        self.raw_dir = sandbox / 'raw_images'
        self.raw_dir.mkdir()
        self.raw_file = self.raw_dir / 'WT-M01-S1-01.oib'
        self.raw_file.write_bytes(b'original-raw-image')
        self.output_excel = self.root / 'outputs' / 'summary.xlsx'
        self.output_excel.write_bytes(b'final-excel')

        self.enterContext(patch.object(core, 'ROOT', self.root))
        self.enterContext(patch.object(core, 'DATA', self.data))

        s = core.state()
        s['fields'] = [{
            'id': 'f1',
            'name': 'WT-M01-S1-01.oib',
            'path': str(self.raw_file),
            'format': 'OIB',
            'size_xyz': [100, 100, 9],
            'spacing_xyz_um': [0.2, 0.2, 1.0],
            'channels': ['DAPI', 'MOAB2', 'IBA1', 'CD68'],
            'status': 'selected',
            'preview_ready': True,
            'sample': {'group': 'WT', 'mouse_id': 'M01', 'section_id': '1', 'field_id': '1'},
            'rois': [{'id': 'R1', 'roi': [10, 50, 10, 50, 1, 9], 'decision': 'keep', 'note': 'n1'}],
        }]
        core.commit(s)
        core.atomic_json(self.data / 'directories.json', {
            'sources': [{'id': 'd1', 'path': str(self.raw_dir), 'recursive': True, 'formats': ['.oib'], 'group': '', 'group_mode': 'subfolder'}]
        })
        (self.data / 'previews' / 'f1').mkdir(parents=True)
        (self.data / 'previews' / 'f1' / 'c2_mip.png').write_bytes(b'preview-png')
        (self.root / 'runtime' / 'temp' / 'scratch.tmp').write_bytes(b'temp-bytes')
        (self.data / 'runs' / 'run1').mkdir(parents=True)
        (self.data / 'runs' / 'run1' / 'results.json').write_text('{"ok":true}', encoding='utf-8')

    def test_reset_rois_only_and_restore(self):
        res = maintenance.reset_internal({'clear_rois_only': True})
        self.assertEqual(len(res['state']['fields']), 1)
        self.assertEqual(res['state']['fields'][0]['rois'], [])
        self.assertEqual(res['state']['fields'][0]['status'], 'unreviewed')
        self.assertTrue(res['can_restore'])
        restored = maintenance.restore_last_reset()
        self.assertEqual(len(restored['state']['fields'][0]['rois']), 1)
        self.assertEqual(restored['state']['fields'][0]['status'], 'selected')

    def test_full_internal_reset_never_touches_raw_or_outputs_or_runs(self):
        res = maintenance.reset_internal({
            'clear_directories_and_fields': True,
            'clear_rois_only': True,
            'clear_internal_cache': True,
            'reset_groups_and_rules': True,
        })
        self.assertEqual(res['state']['fields'], [])
        self.assertEqual(res['directories']['sources'], [])
        self.assertGreater(res['cleared_bytes'], 0)
        self.assertFalse((self.data / 'previews' / 'f1' / 'c2_mip.png').exists())
        self.assertFalse((self.root / 'runtime' / 'temp' / 'scratch.tmp').exists())
        # Raw source, outputs/, and data/runs/ MUST remain untouched
        self.assertEqual(self.raw_file.read_bytes(), b'original-raw-image')
        self.assertEqual(self.output_excel.read_bytes(), b'final-excel')
        self.assertTrue((self.data / 'runs' / 'run1' / 'results.json').is_file())

        restored = maintenance.restore_last_reset()
        self.assertEqual(len(restored['state']['fields']), 1)
        self.assertEqual(len(restored['directories']['sources']), 1)

    def test_remove_directory(self):
        cfg = maintenance.remove_directory('d1')
        self.assertEqual(cfg['sources'], [])
        self.assertEqual(self.raw_file.read_bytes(), b'original-raw-image')

    def test_import_legacy_directory_and_undo(self):
        # Create a mock legacy tool folder with data/project.json, directories.json, and previews
        legacy_root = self.root.parent / 'MOAB2_ROI_Tool_v0_3_Old'
        legacy_data = legacy_root / 'data'
        legacy_data.mkdir(parents=True)
        legacy_proj = core.default_state()
        legacy_proj['project_name'] = 'Legacy_MOAB2_Batch'
        legacy_proj['method']['roles']['target']['threshold'] = 1650
        legacy_proj['method']['confirmed'] = True
        legacy_proj['fields'] = [{
            'id': 'leg_f1',
            'name': 'WT-M02-S1-01.oib',
            'path': str(self.raw_file),
            'format': 'OIB',
            'size_xyz': [100, 100, 9],
            'spacing_xyz_um': [0.2, 0.2, 1.0],
            'channels': ['DAPI', 'MOAB2', 'IBA1', 'CD68'],
            'status': 'selected',
            'preview_ready': True,
            'review_note': 'legacy note',
            'next_roi_number': 2,
            'sample': {'group': 'WT', 'mouse_id': 'M02', 'section_id': '1', 'field_id': '1'},
            'rois': [{'id': 'ROI001', 'roi': [5, 25, 5, 25, 1, 9], 'decision': 'keep', 'note': 'old roi'}],
        }]
        core.atomic_json(legacy_data / 'project.json', legacy_proj)
        core.atomic_json(legacy_data / 'directories.json', {
            'sources': [{'id': 'leg_d1', 'path': str(self.raw_dir), 'recursive': False, 'formats': ['.oib'], 'group': 'WT', 'group_mode': 'manual'}]
        })
        (legacy_data / 'previews' / 'leg_f1').mkdir(parents=True)
        (legacy_data / 'previews' / 'leg_f1' / 'c2_mip.png').write_bytes(b'legacy-preview-png')

        res = maintenance.import_legacy_directory(str(legacy_root))
        self.assertEqual(res['field_count'], 1)
        self.assertEqual(res['roi_count'], 1)
        self.assertEqual(res['copied_previews'], 1)
        self.assertEqual(res['state']['project_name'], 'Legacy_MOAB2_Batch')
        self.assertEqual(res['state']['method']['roles']['target']['threshold'], 1650)
        # Imported method must require re-confirmation before batch run
        self.assertFalse(res['state']['method']['confirmed'])
        self.assertTrue((self.data / 'previews' / 'leg_f1' / 'c2_mip.png').is_file())
        self.assertTrue(res['can_restore'])

        # Undo restores the state prior to legacy import
        undone = maintenance.restore_last_reset()
        self.assertEqual(undone['state']['fields'][0]['id'], 'f1')


if __name__ == '__main__':
    unittest.main(verbosity=2)
