import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import native_paths


class ConverterTempTests(unittest.TestCase):
    def test_missing_mapping_rejected_for_unicode_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / '中文'
            temp = root / 'runtime/temp'
            temp.mkdir(parents=True)
            with patch.object(native_paths, 'ROOT', root), patch.object(native_paths, 'RECORD', root / 'missing'):
                with self.assertRaises(ValueError):
                    native_paths.converter_temp({'temp': str(temp)})

    def test_stale_or_non_junction_mapping_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            temp = root / 'runtime/temp'
            temp.mkdir(parents=True)
            record = root / 'mapping.json'
            # Pointing to a normal directory (not an NTFS junction) or a missing path must be rejected
            fake_dir = root / 'not_a_junction'
            fake_dir.mkdir()
            record.write_text(json.dumps({'alias_root': str(fake_dir)}), encoding='utf8')
            with patch.object(native_paths, 'ROOT', root), patch.object(native_paths, 'RECORD', record):
                with self.assertRaises(ValueError):
                    native_paths.converter_temp({'temp': str(temp)})

    @unittest.skipUnless(os.name == 'nt', 'NTFS directory junctions are Windows-only')
    def test_hidden_ntfs_junction_alias_roundtrip_and_safe_release(self):
        short_base = Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'Temp'
        short_base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='m2j_', dir=str(short_base)) as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / '中文工作目录_测试'
            temp = root / 'runtime' / 'temp'
            temp.mkdir(parents=True)
            marker = temp / 'keep_me.txt'
            marker.write_text('precious-data', encoding='utf-8')
            record_file = root / 'runtime' / 'native_alias.json'
            alias_base = tmp_path / 'alias_base'

            with patch.object(native_paths, 'ROOT', root), \
                 patch.object(native_paths, 'RECORD', record_file), \
                 patch.object(native_paths, 'LEGACY_DRIVE_RECORD', root / 'runtime' / 'native_drive.json'), \
                 patch.dict(os.environ, {'MOAB2_ALIAS_DIR': str(alias_base)}):
                record = native_paths.ensure_alias(allow_fallback=False)
                alias_root = Path(record['alias_root'])
                self.assertEqual(record['kind'], 'ntfs_junction')
                self.assertTrue(record['alias_root'].isascii())
                self.assertTrue(alias_root.is_relative_to(alias_base))
                self.assertTrue(native_paths._is_reparse_dir(alias_root))
                self.assertTrue(os.path.samefile(str(alias_root), str(root)))

                got_temp = Path(native_paths.converter_temp({'temp': str(temp)}))
                self.assertTrue(str(got_temp).isascii())
                self.assertTrue(os.path.samefile(str(got_temp), str(temp)))

                got_native = Path(native_paths.native(marker))
                self.assertTrue(str(got_native).isascii())
                self.assertTrue(os.path.samefile(str(got_native), str(marker)))

                released = native_paths.release_alias()
                self.assertEqual(released['released'], str(alias_root))
                self.assertFalse(alias_root.exists())
                self.assertFalse(record_file.exists())
                # Target files inside physical root must remain completely intact!
                self.assertEqual(marker.read_text(encoding='utf-8'), 'precious-data')
