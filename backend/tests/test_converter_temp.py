import json
import os
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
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
    def test_prefer_explicit_ascii_alias_base(self):
        with patch.object(native_paths, 'ROOT', Path(r'C:\Studies\中文')), \
             patch.dict(os.environ, {'MOAB2_ALIAS_DIR': r'C:\test_aliases', 'PUBLIC': '', 'LOCALAPPDATA': ''}):
            self.assertEqual(native_paths._candidate_alias_bases(),
                             [Path(r'C:\test_aliases'), Path(r'C:\.moab2_io')])

    @unittest.skipUnless(os.name == 'nt', 'NTFS directory junctions are Windows-only')
    def test_unicode_alias_base_falls_back(self):
        with patch.object(native_paths, 'ROOT', Path(r'C:\Studies\中文')), \
             patch.dict(os.environ, {'MOAB2_ALIAS_DIR': r'C:\实验\联接', 'PUBLIC': '', 'LOCALAPPDATA': ''}):
            self.assertEqual(native_paths._candidate_alias_bases(), [Path(r'C:\.moab2_io')])

    @unittest.skipUnless(os.name == 'nt', 'NTFS directory junctions are Windows-only')
    def test_current_user_cache_paths_include_expandable_values(self):
        import winreg

        cache_paths = {
            'FilePath': (r'C:\alias\data', winreg.REG_SZ),
            'TemporaryPath': (r'%MOAB2_TEST_CACHE%\temp', winreg.REG_EXPAND_SZ),
            'CacheLocation': (r'C:\alias\arena', winreg.REG_SZ),
        }
        with patch.object(winreg, 'OpenKey', side_effect=lambda hive, key: nullcontext(key)) as open_key, \
             patch.object(winreg, 'QueryValueEx', side_effect=lambda key, name: cache_paths[name]), \
             patch.dict(os.environ, {'MOAB2_TEST_CACHE': r'C:\alias'}):
            self.assertEqual(list(native_paths._imaris_cache_paths()),
                             [r'C:\alias\data', r'C:\alias\temp', r'C:\alias\arena'])
        self.assertEqual([c.args for c in open_key.call_args_list], [
            (winreg.HKEY_CURRENT_USER, r'Software\Bitplane\Imaris x64 10.1\DataBlockCaching'),
            (winreg.HKEY_CURRENT_USER, r'Software\Bitplane\Imaris x64 10.1\Files'),
            (winreg.HKEY_CURRENT_USER, r'Software\Bitplane\Imaris x64 10.1\DataManagementSystem'),
        ])

    @unittest.skipUnless(os.name == 'nt', 'NTFS directory junctions are Windows-only')
    def test_release_keeps_junction_until_cache_stops_referencing_it(self):
        with tempfile.TemporaryDirectory(prefix='m2j_') as tmp:
            root = Path(tmp) / 'tool'
            root.mkdir()
            marker = root / 'keep_me.txt'
            marker.write_text('preserve', encoding='utf-8')
            alias = Path(tmp) / 'test_alias'
            record = root / 'native_alias.json'
            record.write_text(json.dumps({'alias_root': str(alias)}), encoding='utf-8')
            subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(alias), str(root)],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=True)
            try:
                with patch.object(native_paths, 'ROOT', root), \
                     patch.object(native_paths, 'RECORD', record), \
                     patch.object(native_paths, 'LEGACY_DRIVE_RECORD', root / 'native_drive.json'), \
                     patch.object(native_paths, '_imaris_cache_paths') as paths:
                    paths.return_value = [str(alias / 'runtime' / 'temp').upper().replace('\\', '/')]
                    self.assertEqual(native_paths.release_alias(), {'released': None, 'retained': str(alias)})
                    self.assertTrue(alias.samefile(root))
                    self.assertTrue(record.is_file())

                    paths.side_effect = PermissionError('registry access denied')
                    self.assertEqual(native_paths.release_alias(), {'released': None, 'retained': str(alias)})
                    self.assertTrue(alias.samefile(root))
                    self.assertTrue(record.is_file())

                    paths.side_effect = None
                    paths.return_value = [str(alias.with_name('test_alias_other') / 'cache')]
                    self.assertEqual(native_paths.release_alias()['released'], str(alias))
                    self.assertFalse(alias.exists())
                    self.assertFalse(record.exists())
                    self.assertEqual(marker.read_text(encoding='utf-8'), 'preserve')
            finally:
                if native_paths._is_reparse_dir(alias):
                    os.rmdir(alias)

    @unittest.skipUnless(os.name == 'nt', 'NTFS directory junctions are Windows-only')
    def test_hidden_ntfs_junction_alias_roundtrip_and_safe_release(self):
        with tempfile.TemporaryDirectory(prefix='m2j_') as tmp:
            tmp_path = Path(tmp)
            alias_base = tmp_path / 'alias_base'
            if not str(alias_base).isascii() or len(str(alias_base)) >= 120:
                self.skipTest('Roundtrip needs a short ASCII temporary directory for the junction')
            root = tmp_path / '中文工作目录_测试'
            temp = root / 'runtime' / 'temp'
            temp.mkdir(parents=True)
            marker = temp / 'keep_me.txt'
            marker.write_text('precious-data', encoding='utf-8')
            record_file = root / 'runtime' / 'native_alias.json'
            with patch.object(native_paths, 'ROOT', root), \
                 patch.object(native_paths, 'RECORD', record_file), \
                 patch.object(native_paths, 'LEGACY_DRIVE_RECORD', root / 'runtime' / 'native_drive.json'), \
                 patch.object(native_paths, '_candidate_alias_bases', return_value=[alias_base]), \
                 patch.object(native_paths, '_imaris_cache_paths', return_value=()):
                expected_alias = alias_base / native_paths._deterministic_link_name(root)
                try:
                    record = native_paths.ensure_alias(allow_fallback=False)
                    alias_root = Path(record['alias_root'])
                    self.assertEqual(record['kind'], 'ntfs_junction')
                    self.assertEqual(alias_root, expected_alias)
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
                    self.assertEqual(marker.read_text(encoding='utf-8'), 'precious-data')
                finally:
                    if native_paths._is_reparse_dir(expected_alias):
                        os.rmdir(expected_alias)
