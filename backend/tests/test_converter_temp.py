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
            with patch.object(native_paths,'ROOT',root), patch.object(native_paths,'RECORD',root/'missing'):
                with self.assertRaises(ValueError):
                    native_paths.converter_temp({'temp':str(temp)})

    def test_stale_mapping_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            temp = root/'runtime/temp'
            temp.mkdir(parents=True)
            record = root/'mapping.json'
            record.write_text('{"drive":"C:"}', encoding='utf8')
            with patch.object(native_paths,'ROOT',root), patch.object(native_paths,'RECORD',record):
                with self.assertRaises(ValueError):
                    native_paths.converter_temp({'temp':str(temp)})

    def test_proven_mapping_used(self):
        with patch.object(native_paths.RECORD.__class__, 'is_file',return_value=True), patch.object(Path,'read_text',return_value='{"drive":"S:"}'), patch.object(Path,'is_dir',return_value=True), patch('os.path.samefile',return_value=True), patch.object(Path,'samefile',return_value=True):
            self.assertEqual(native_paths.converter_temp({'temp':str(native_paths.ROOT/'runtime/temp')}),str(Path('S:/runtime/temp')))
