"""Tests for portable env discovery, ND2 support, 8 GB RAM defaults, and 2K/high-DPI calibration."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import core
import directories
import resources
import sample_registry
from engine import local_env, prepare_run, session_profile


class FakeND2File:
    def __init__(self, arr, sizes, voxel=(0.25, 0.25, 1.0), channels=('DAPI', 'MOAB2', 'IBA1', 'CD68'), is_rgb=False):
        self._arr = arr
        self.sizes = sizes
        self.shape = arr.shape
        self._voxel = voxel
        self.is_rgb = is_rgb
        self.metadata = SimpleNamespace(
            channels=[SimpleNamespace(channel=SimpleNamespace(name=n)) for n in channels]
        )

    def voxel_size(self):
        return self._voxel

    def asarray(self):
        return self._arr

    def to_dask(self):
        arr = self._arr

        class _Lazy:
            def __getitem__(self, item):
                sub = arr[item]
                return SimpleNamespace(compute=lambda: sub)

        return _Lazy()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class PortableAndND2Tests(unittest.TestCase):
    def setUp(self):
        self.old_data = core.DATA
        short_base = (
            Path(os.environ['LOCALAPPDATA']) / 'Temp'
            if os.name == 'nt' and os.environ.get('LOCALAPPDATA')
            else Path(tempfile.gettempdir())
        )
        short_base.mkdir(parents=True, exist_ok=True)
        self._tmpdir = tempfile.TemporaryDirectory(prefix='m2port_', dir=str(short_base))
        self.tmp_root = Path(self._tmpdir.name)
        core.DATA = self.tmp_root / 'data'
        core.DATA.mkdir(parents=True, exist_ok=True)
        import excel_delivery
        self._excel_delivery = excel_delivery
        self._old_excel_tool_root = excel_delivery.TOOL_ROOT
        excel_delivery.TOOL_ROOT = self.tmp_root

    def tearDown(self):
        core.DATA = self.old_data
        self._excel_delivery.TOOL_ROOT = self._old_excel_tool_root
        self._tmpdir.cleanup()

    def test_local_env_and_invalid_imaris_rejection(self):
        with patch.dict(os.environ, {'MOAB2_PYTHON37': ''}):
            cfg = local_env.load_config(persist=False)
        self.assertEqual(Path(cfg['workspace']), ROOT)
        expected_py37 = ROOT / 'runtime' / 'python37' / 'python.exe'
        self.assertEqual(Path(cfg['python37']), expected_py37)
        if expected_py37.is_file():
            self.assertTrue(Path(cfg['python37']).is_file())
        expected_py_modern = ROOT / 'runtime' / 'python313' / 'python.exe'
        if expected_py_modern.is_file() or sys.version_info[:2] == (3, 13):
            self.assertTrue(Path(cfg['python_modern']).is_file())
        else:
            self.assertEqual(Path(cfg['python_modern']), expected_py_modern)
        with self.assertRaises(ValueError):
            local_env.set_imaris_install(str(core.DATA))

        # Selecting ...\XT, ...\XT\python3, or parent ...\Bitplane should resolve to Imaris 10.1.0 root
        fake_root = core.DATA / 'Bitplane' / 'Imaris 10.1.0'
        (fake_root / 'XT' / 'python3').mkdir(parents=True, exist_ok=True)
        for exe in ('Imaris.exe', 'ImarisConvert.exe'):
            (fake_root / exe).write_bytes(b'exe')
        (fake_root / 'XT' / 'python3' / 'ImarisLib.py').write_text('# mock', encoding='utf-8')
        orig_cfg_path = local_env.CONFIG_PATH
        local_env.CONFIG_PATH = core.DATA / 'workspace_config.json'
        try:
            for chosen in (fake_root, fake_root / 'XT', fake_root / 'XT' / 'python3', fake_root.parent):
                res = local_env.set_imaris_install(str(chosen))
                self.assertEqual(Path(res['imaris_install']).resolve(), fake_root.resolve())
                self.assertTrue(res['name_matches_10_1'])
        finally:
            local_env.CONFIG_PATH = orig_cfg_path

    def test_nd2_metadata_preview_directory_scan_and_channel_verify(self):
        src_dir = core.DATA / 'nd2_src'
        src_dir.mkdir(parents=True, exist_ok=True)
        nd2_path = src_dir / 'E2-M01-1-1.nd2'
        nd2_path.write_bytes(b'fake-nd2-bytes')
        arr = np.zeros((1, 4, 3, 24, 32), dtype=np.uint16)  # T, Z, C, Y, X
        arr[0, 1, 1, 10, 12] = 4000
        arr[0, 2, 2, 5, 6] = 2500
        sizes = {'T': 1, 'Z': 4, 'C': 3, 'Y': 24, 'X': 32}

        with patch.object(core.nd2, 'ND2File', side_effect=lambda p: FakeND2File(arr, sizes, (0.3, 0.3, 1.2), ('DAPI', 'MOAB2', 'IBA1'))), \
             patch('sample_registry.configuration', return_value={
                 'groups': ['E2'], 'separator': '-', 'mouse_parts': 1, 'group_in_name': True,
                 'mouse_allowlist': [], 'section_max': None, 'field_max': None,
             }):
            d = directories.save(src_dir, False, ['.nd2'], 'E2')
            self.assertEqual(d['formats'], ['.nd2'])
            scan = directories.scan(d['id'], [])
            self.assertEqual(scan['added'], 1)
            field = core.state()['fields'][0]
            self.assertEqual(field['format'], 'ND2')
            self.assertEqual(field['size_xyz'], [32, 24, 4])
            self.assertEqual(field['channels'], ['DAPI', 'MOAB2', 'IBA1'])

            prev = core.prepare_preview(field)
            self.assertTrue(prev['preview_ready'])
            self.assertTrue((core.DATA / 'previews' / field['id'] / 'c2_z2.png').is_file())

            # Test streaming channel verification against synthetic converted IMS (reversed Z)
            ims_path = core.DATA / 'converted.ims'
            norm = arr[0]  # Z, C, Y, X
            with core.h5py.File(ims_path, 'w') as f:
                im = f.create_group('DataSetInfo/Image')
                for k, v in {'X': '32', 'Y': '24', 'Z': '4', 'Unit': 'um', 'ExtMin0': '0', 'ExtMax0': str(32 * 0.3), 'ExtMin1': '0', 'ExtMax1': str(24 * 0.3), 'ExtMin2': '0', 'ExtMax2': str(4 * 1.2)}.items():
                    im.attrs[k] = np.array(list(v.encode()), dtype='u1').view('S1')
                for ci in range(3):
                    f.create_group(f'DataSetInfo/Channel {ci}').attrs['Name'] = f'Ch{ci}'.encode()
                    f.create_dataset(f'DataSet/ResolutionLevel 0/TimePoint 0/Channel {ci}/Data', data=norm[::-1, ci])
            native_meta = core.inspect_source(ims_path)
            same, rev, dtype_str = prepare_run._verify_conversion_channels(field, native_meta)
            self.assertFalse(same)
            self.assertTrue(rev)
            self.assertEqual(dtype_str, 'uint16')

    def test_xt_python_override_and_failure_before_start(self):
        from engine import calibration
        missing = self.tmp_root / 'missing python' / 'python.exe'
        with patch.dict(os.environ, {'MOAB2_PYTHON37': str(missing)}):
            cfg = local_env.load_config(persist=False)
        self.assertEqual(cfg['python37'], str(missing))
        with patch.object(calibration.local_env, 'load_config', return_value=cfg), patch.object(calibration, 'native_windows') as windows:
            with self.assertRaisesRegex(ValueError, 'E_XT_PYTHON'):
                calibration.ensure_managed_imaris()
            windows.assert_not_called()
        with patch.dict(os.environ, {'MOAB2_PYTHON37': 'relative\\python.exe'}), \
             patch.object(calibration, 'native_windows', return_value=[]):
            status = calibration.environment_status()
            self.assertFalse(status['python37_found'])
            with self.assertRaisesRegex(ValueError, 'E_XT_PYTHON'):
                local_env.check_xt_python({'python37': status['python37']})
        with self.assertRaisesRegex(ValueError, '64 位 Python 3.7'):
            local_env.check_xt_python({'python37': sys.executable})

    def test_nd2_rejects_multipoint_and_rgb(self):
        p = core.DATA / 'multi.nd2'
        p.write_bytes(b'multi')
        arr = np.zeros((2, 3, 2, 8, 8), dtype=np.uint16)
        with patch.object(core.nd2, 'ND2File', return_value=FakeND2File(arr, {'P': 2, 'Z': 3, 'C': 2, 'Y': 8, 'X': 8})):
            with self.assertRaisesRegex(ValueError, '多视野位点'):
                core.inspect_source(p)
        with patch.object(core.nd2, 'ND2File', return_value=FakeND2File(arr[0], {'Z': 3, 'C': 2, 'Y': 8, 'X': 8}, is_rgb=True)):
            with self.assertRaisesRegex(ValueError, 'RGB'):
                core.inspect_source(p)

    def test_low_ram_8gb_defaults_and_nd2_cleanup(self):
        with patch('resources._total_ram_gb', return_value=8.0):
            pol = resources.policy()
            self.assertEqual(pol['max_imaris_ram_gb'], 6.0)
            self.assertEqual(pol['min_available_ram_gb'], 0.2)
            self.assertTrue(pol['cleanup_intermediates'])

        # Synthetic filename with a hyphenated group, a space and a two-part mouse ID
        cfg = sample_registry.validate_config({
            'groups': ['Demo-Ctrl'], 'separator': '-', 'mouse_parts': 2, 'group_in_name': True,
            'mouse_allowlist': [], 'section_max': None, 'field_max': None,
        })
        sample, errs = sample_registry.parse('Demo-Ctrl M 001-DEMO-1-1.nd2', cfg)
        self.assertEqual(errs, [])
        self.assertEqual(sample, {'group': 'Demo-Ctrl', 'mouse_id': 'M 001-DEMO', 'section_id': '1', 'field_id': '1'})

        # Pure ASCII path should NOT need subst virtual drives (R:/S:)
        from engine import native_paths
        self.assertFalse(native_paths.needs_alias(Path(r'D:\Tools\MOAB2_ROI_Tool_Portable')))
        self.assertTrue(native_paths.needs_alias(Path(r'D:\LabData\示例批次\Tool')))

        # Readable .ims stem helper and outputs/.../Imaris结果文件 export
        self.assertEqual(prepare_run._safe_ascii_stem('Demo-Ctrl M 001-DEMO-1-1.nd2'), 'Demo-Ctrl_M_001-DEMO-1-1')
        import batch_runner
        run_dir = core.DATA / 'run_readable'
        job_dir = run_dir / 'field_jobs' / 'f1'
        (job_dir / 'field').mkdir(parents=True, exist_ok=True)
        final_ims = job_dir / 'field' / 'Demo-Ctrl_M_001-DEMO-1-1_result_abcd.ims'
        final_ims.write_bytes(b'ims-result')
        (job_dir / 'final_verified.json').write_text(json.dumps({'fields': [{'final_ims': str(final_ims)}]}), encoding='utf-8')
        core.atomic_json(final_ims.parent / 'field_verified.json', {
            'final_ims': str(final_ims), 'final_sha256': core.sha256(final_ims),
            'saved_parameters_verified': True, 'raw_channels_unchanged': True,
        })
        orig_root = core.ROOT
        core.ROOT = core.DATA
        try:
            res = batch_runner.export_readable_ims(run_dir, {'fields': [{'id': 'f1', 'image': 'Demo-Ctrl M 001-DEMO-1-1.nd2'}]})
            self.assertEqual(res['count'], 1)
            self.assertEqual(Path(res['files'][0]).name, 'Demo-Ctrl M 001-DEMO-1-1.ims')
            self.assertTrue(Path(res['files'][0]).is_file())
        finally:
            core.ROOT = orig_root

    def test_2k_high_dpi_calibration_profile(self):
        s = {'pid': 99999, 'hwnd': 1, 'client_size': [2560, 1360], 'dpi': 144}
        before = core.DATA / 'step1.png'
        after = core.DATA / 'step2.png'
        im_b = Image.new('RGB', (2560, 1360), (30, 30, 30))
        im_a = Image.new('RGB', (2560, 1360), (30, 30, 30))
        # Draw high-contrast mock Edit / Unify buttons so contrast check passes
        for px in range(140, 160):
            for py in range(810, 830):
                im_b.putpixel((px, py), (180, 180, 180))
                im_a.putpixel((px, py), (80, 220, 140))
        for px in range(170, 215):
            for py in range(1042, 1058):
                im_a.putpixel((px, py), (220, 220, 220) if (px + py) % 2 else (60, 60, 60))
        im_b.save(before)
        im_a.save(after)
        orig_root = session_profile.ROOT
        session_profile.ROOT = core.DATA
        try:
            with self.assertRaisesRegex(ValueError, '纯色'):
                session_profile.save_calibrated_profile(s, before, before, [150, 820], [190, 1050])
            prof = session_profile.save_calibrated_profile(
                s, before, after, [150, 820], [190, 1050],
                imaris_version='Imaris 10.1.0', imaris_install=r'C:\Program Files\Bitplane\Imaris 10.1.0',
            )
            self.assertEqual(prof['client_size'], [2560, 1360])
            self.assertEqual(prof['dpi'], 144)
            self.assertEqual(prof['edit'], [150, 820])
            self.assertEqual(prof['unify'], [190, 1050])
            self.assertEqual(prof['imaris_version'], 'Imaris 10.1.0')
            st = session_profile.profile_status()
            self.assertTrue(st['calibrated'])

            # Verify verify_current skips re-toggling if Unify is already visible and handles slight shift
            with patch.object(session_profile, 'binding', return_value=dict(s)), \
                 patch.object(session_profile, 'capture', side_effect=lambda _s, p: im_a.save(p)), \
                 patch.object(session_profile.u, 'PostMessageW') as post_mock:
                res = session_profile.verify_current(s['pid'], persist=False)
                self.assertTrue(res['buttons_verified'])
                self.assertGreaterEqual(res['unify_anchor_similarity'], 0.84)
                post_mock.assert_not_called()
        finally:
            session_profile.ROOT = orig_root

        # Test click_edit_step foreground activation fallback & unchanged panel detection
        from engine import calibration
        cal_dir = core.DATA / 'runtime' / 'native_captures'
        cal_dir.mkdir(parents=True, exist_ok=True)
        im_b.crop((0, 0, 400, 1200)).save(cal_dir / 'cal_step1.png')
        im_b.crop((0, 0, 400, 1200)).save(cal_dir / 'cal_step1_panel.png')
        (cal_dir / 'cal_state.json').write_text(json.dumps({
            'pid': s['pid'], 'hwnd': 1, 'client_size': [2560, 1360], 'dpi': 144,
            'step1_image': str(cal_dir / 'cal_step1.png'),
        }), encoding='utf-8')
        orig_cal_root = calibration.ROOT
        calibration.ROOT = core.DATA
        try:
            # First capture unchanged -> activates foreground & retries; second capture shows panel switch
            caps = [im_b.crop((0, 0, 400, 1200)), im_a.crop((0, 0, 400, 1200))]
            idx = {'n': 0}

            def _cap_seq(_s, p):
                img = caps[min(idx['n'], len(caps) - 1)]
                idx['n'] += 1
                img.save(p)
                img.save(Path(p).with_name(Path(p).stem + '_panel.png'))

            with patch.object(calibration, 'binding', return_value=dict(s)), \
                 patch.object(calibration, 'capture', side_effect=_cap_seq), \
                 patch.object(calibration.u, 'GetForegroundWindow', return_value=999), \
                 patch.object(calibration.u, 'ShowWindow'), \
                 patch.object(calibration.u, 'SetForegroundWindow') as fg_mock, \
                 patch.object(calibration.u, 'PostMessageW'), \
                 patch.object(calibration.time, 'sleep'):
                out = calibration.click_edit_step(150, 820)
                self.assertIn('panel_url', out)
                self.assertEqual(fg_mock.call_count, 2)  # Imaris foreground + restore browser

            # When both captures remain unchanged -> raises clear Chinese error
            with patch.object(calibration, 'binding', return_value=dict(s)), \
                 patch.object(calibration, 'capture', side_effect=lambda _s, p: (caps[0].save(p), caps[0].save(Path(p).with_name(Path(p).stem + '_panel.png')))), \
                 patch.object(calibration.u, 'GetForegroundWindow', return_value=999), \
                 patch.object(calibration.u, 'ShowWindow'), \
                 patch.object(calibration.u, 'SetForegroundWindow'), \
                 patch.object(calibration.u, 'PostMessageW'), \
                 patch.object(calibration.time, 'sleep'):
                with self.assertRaisesRegex(ValueError, '未检测到面板切换'):
                    calibration.click_edit_step(150, 820)
        finally:
            calibration.ROOT = orig_cal_root

    def test_filename_order_mode_freeze(self):
        # Unstructured filenames like img10.ims, img2.ims should pass and freeze in natural order.
        s = core.default_state()
        for idx, name in enumerate(['img10.ims', 'img2.ims']):
            p = core.DATA / name
            x, y, z, c = 16, 16, 4, 3
            a = np.zeros((z, c, y, x), dtype=np.uint16)
            with core.h5py.File(p, 'w') as f:
                im = f.create_group('DataSetInfo/Image')
                for k, v in {'X': str(x), 'Y': str(y), 'Z': str(z), 'Unit': 'um', 'ExtMin0': '0', 'ExtMax0': '16', 'ExtMin1': '0', 'ExtMax1': '16', 'ExtMin2': '0', 'ExtMax2': '4'}.items():
                    im.attrs[k] = np.array(list(v.encode()), dtype='u1').view('S1')
                for ci in range(c):
                    f.create_group(f'DataSetInfo/Channel {ci}').attrs['Name'] = f'Ch{ci}'.encode()
                    f.create_dataset(f'DataSet/ResolutionLevel 0/TimePoint 0/Channel {ci}/Data', data=a[:, ci])
            fld = core.inspect_source(p)
            fld['sample'] = {'group': '', 'mouse_id': '', 'section_id': '', 'field_id': ''}
            fld['status'] = 'selected'
            fld['rois'] = [{'id': 'ROI001', 'roi': [1, 8, 1, 8, 1, 4], 'decision': 'keep', 'z_confirmed': True}]
            s['fields'].append(fld)
        s['sample_config'] = sample_registry.validate_config({
            'groups': [], 'separator': '-', 'mouse_parts': 1, 'group_in_name': True,
            'mouse_allowlist': [], 'section_max': None, 'field_max': None,
            'organization_mode': 'filename_order',
        })
        s['z_policy'] = {'mode': 'global', 'range': [1, 4]}
        s['method']['roles']['target']['channel'] = 1
        s['method']['roles']['cell']['channel'] = 2
        s['method']['roles']['compartment']['channel'] = 3
        s['method']['confirmed'] = True
        core.commit(s)

        rep = sample_registry.report(core.state())
        self.assertTrue(all(v['eligible'] and not v['needs_review'] for v in rep.values()))
        frozen = core.freeze()
        manifest = json.loads(Path(frozen['manifest']).read_text(encoding='utf-8'))
        self.assertEqual([r['image'] for r in manifest['approved']], ['img2.ims', 'img10.ims'])
        self.assertEqual(manifest['statistical_unit'], 'file')
        self.assertEqual([r['mouse_id'] for r in manifest['approved']], ['', ''])

    def test_filename_order_file_mode_excel_csv_and_by_mouse_rejection(self):
        import openpyxl
        import completion_recovery
        from excel_delivery import export_by_mouse, export_workbook

        s = core.default_state()
        for name in ('mouse01_field01.ims', 'mouse01_field02.ims'):
            p = core.DATA / name
            with core.h5py.File(p, 'w') as f:
                im = f.create_group('DataSetInfo/Image')
                for k, v in {'X': '12', 'Y': '12', 'Z': '4', 'Unit': 'um', 'ExtMin0': '0', 'ExtMax0': '12', 'ExtMin1': '0', 'ExtMax1': '12', 'ExtMin2': '0', 'ExtMax2': '4'}.items():
                    im.attrs[k] = np.array(list(v.encode()), dtype='u1').view('S1')
                for ci in range(3):
                    f.create_group(f'DataSetInfo/Channel {ci}').attrs['Name'] = f'Ch{ci}'.encode()
                    f.create_dataset(f'DataSet/ResolutionLevel 0/TimePoint 0/Channel {ci}/Data', data=np.zeros((4, 12, 12), dtype=np.uint16))
            fld = core.inspect_source(p)
            fld['sample'] = {'group': '', 'mouse_id': '', 'section_id': '', 'field_id': ''}
            fld['status'] = 'selected'
            fld['rois'] = [{'id': 'ROI001', 'roi': [1, 6, 1, 6, 1, 4], 'decision': 'keep', 'z_confirmed': True}]
            s['fields'].append(fld)
        s['sample_config'] = sample_registry.validate_config({
            'groups': [], 'separator': '-', 'mouse_parts': 1, 'group_in_name': True,
            'mouse_allowlist': [], 'section_max': None, 'field_max': None,
            'organization_mode': 'filename_order',
        })
        s['z_policy'] = {'mode': 'global', 'range': [1, 4]}
        s['method']['roles']['target']['channel'] = 1
        s['method']['roles']['cell']['channel'] = 2
        s['method']['roles']['compartment']['channel'] = 3
        s['method']['confirmed'] = True
        core.commit(s)

        frozen = core.freeze()
        run_dir = Path(frozen['manifest']).parent
        manifest = json.loads(Path(frozen['manifest']).read_text(encoding='utf-8'))
        self.assertEqual(manifest['statistical_unit'], 'file')

        results = [{
            'row': row,
            'engulfed_um3': 20.0,
            'total_um3': 100.0,
            'percent': 20.0,
            'valid': True,
            'verified': True,
            'native_roi': row['roi'],
            'flags': [],
            'cd68_um3': 50.0,
            'iba1_um3': 200.0,
            'cd68_iba1_ratio': 0.25,
        } for row in manifest['approved']]
        core.atomic_json(run_dir / 'results.json', {'method': manifest['method'], 'results': results})
        core.atomic_json(run_dir / 'final_verified.json', {
            'complete': True, 'roi_count': 2, 'field_count': 2, 'statistical_unit': 'file',
        })
        completion_recovery._write_summary_csvs(run_dir, results, force_create=True)
        self.assertTrue((run_dir / 'ROI_results.csv').is_file())
        self.assertTrue((run_dir / 'field_summary.csv').is_file())
        self.assertFalse((run_dir / 'mouse_summary.csv').exists())
        self.assertFalse((run_dir / 'section_summary.csv').exists())

        wb_path = Path(export_workbook(run_dir))
        rep_path = wb_path.parent / 'verification_report.json'
        rep = json.loads(rep_path.read_text(encoding='utf-8'))
        self.assertEqual(rep['statisticalUnit'], 'file')
        self.assertIsNone(rep.get('mouseCount'))
        self.assertEqual(len(rep.get('fileSummary') or []), 2)
        self.assertTrue(completion_recovery._valid_excel_delivery(
            run_dir, wb_path, rep_path, results={r['row']['key']: r for r in results},
        ))
        wb = openpyxl.load_workbook(wb_path)
        try:
            self.assertEqual(wb.sheetnames, ['文件汇总', '全部ROI明细', '参数与质控'])
        finally:
            wb.close()

        with self.assertRaisesRegex(ValueError, 'E_MOUSE_ID_UNSPECIFIED'):
            export_by_mouse(run_dir)

    def test_subfolder_auto_group_and_batch_assign(self):
        root_dir = core.DATA / 'exp_dirs'
        for sub, fname in [('WT_ctrl', 'a1.ims'), ('AD_model', 'b2.ims'), ('AD_model', 'b10.ims')]:
            d = root_dir / sub
            d.mkdir(parents=True, exist_ok=True)
            p = d / fname
            with core.h5py.File(p, 'w') as f:
                im = f.create_group('DataSetInfo/Image')
                for k, v in {'X': '12', 'Y': '12', 'Z': '3', 'Unit': 'um', 'ExtMin0': '0', 'ExtMax0': '12', 'ExtMin1': '0', 'ExtMax1': '12', 'ExtMin2': '0', 'ExtMax2': '3'}.items():
                    im.attrs[k] = np.array(list(v.encode()), dtype='u1').view('S1')
                for ci in range(3):
                    f.create_group(f'DataSetInfo/Channel {ci}').attrs['Name'] = f'Ch{ci}'.encode()
                    f.create_dataset(f'DataSet/ResolutionLevel 0/TimePoint 0/Channel {ci}/Data', data=np.zeros((3, 12, 12), dtype=np.uint16))

        src = directories.save(root_dir, recursive=True, formats=['.ims'], group='', group_mode='subfolder')
        res = directories.scan(src['id'], [])
        self.assertEqual(res['added'], 3)
        st = core.state()
        self.assertEqual(set(st['sample_config']['groups']), {'WT_ctrl', 'AD_model'})
        by_name = {f['name']: f for f in st['fields']}
        self.assertEqual(by_name['a1.ims']['sample']['group'], 'WT_ctrl')
        self.assertEqual(by_name['b2.ims']['sample']['group'], 'AD_model')

        ad_ids = [by_name['b10.ims']['id'], by_name['b2.ims']['id']]
        updated = sample_registry.batch_assign({
            'revision': st['revision'],
            'ids': ad_ids,
            'group': 'AD_verified',
            'mouse_id': 'M07',
            'section_id': '2',
            'auto_field_id': True,
        })
        by_id = {f['id']: f for f in updated['fields']}
        self.assertEqual(by_id[by_name['b2.ims']['id']]['sample'], {'group': 'AD_verified', 'mouse_id': 'M07', 'section_id': '2', 'field_id': '1'})
        self.assertEqual(by_id[by_name['b10.ims']['id']]['sample'], {'group': 'AD_verified', 'mouse_id': 'M07', 'section_id': '2', 'field_id': '2'})
        self.assertIn('AD_verified', updated['sample_config']['groups'])
        self.assertTrue(updated['fields'][1]['sample_review']['eligible'])

    def test_nd2_zero_dask_read_frame_and_asarray_fallback(self):
        arr = np.arange(4 * 3 * 8 * 10, dtype=np.uint16).reshape((4, 3, 8, 10))  # Z, C, Y, X
        p = core.DATA / 'rf.nd2'
        p.write_bytes(b'rf-nd2')
        st = p.stat()
        fld = {
            'id': 'f_rf', 'path': str(p), 'format': 'ND2', 'size_xyz': [10, 8, 4],
            'source_size': st.st_size, 'source_mtime_ns': st.st_mtime_ns,
        }

        class _FrameND2(FakeND2File):
            def read_frame(self, zi):
                return self._arr[zi]  # C, Y, X

            def to_dask(self):
                raise AssertionError('to_dask should not be called when read_frame is available')

        with patch.object(core.nd2, 'ND2File', return_value=_FrameND2(arr, {'Z': 4, 'C': 3, 'Y': 8, 'X': 10})):
            vol = core.read_channel_volume(fld, 2)
            self.assertEqual(vol.shape, (4, 8, 10))
            self.assertTrue(np.array_equal(vol, arr[:, 2]))

        class _NoDaskND2(FakeND2File):
            def to_dask(self):
                raise ModuleNotFoundError("No module named 'dask'")

        with patch.object(core.nd2, 'ND2File', return_value=_NoDaskND2(arr, {'Z': 4, 'C': 3, 'Y': 8, 'X': 10})):
            vol = core.read_channel_volume(fld, 1)
            self.assertEqual(vol.shape, (4, 8, 10))
            self.assertTrue(np.array_equal(vol, arr[:, 1]))

    def test_capture_fallback_and_admin_error(self):
        from engine import native_session

        def _fake_rect(h, ref):
            # Fill RECT (left, top, right, bottom)
            obj = ref._obj
            obj.left, obj.top, obj.right, obj.bottom = 0, 0, 1200, 800
            return 1

        out_path = core.DATA / 'cap_test.png'
        fake_img = Image.new('RGB', (1200, 800), (40, 60, 80))
        sess = {'hwnd': 12345, 'client_size': [1200, 800]}
        with patch.object(native_session.u, 'IsIconic', return_value=0), \
             patch.object(native_session.u, 'GetClientRect', side_effect=_fake_rect), \
             patch.object(native_session.u, 'GetWindowRect', side_effect=_fake_rect), \
             patch.object(native_session.u, 'ClientToScreen', return_value=1), \
             patch.object(native_session.u, 'GetWindowDC', return_value=1), \
             patch.object(native_session.u, 'ReleaseDC', return_value=1), \
             patch.object(native_session.g, 'CreateCompatibleDC', return_value=2), \
             patch.object(native_session.g, 'CreateCompatibleBitmap', return_value=3), \
             patch.object(native_session.g, 'SelectObject', return_value=4), \
             patch.object(native_session.g, 'DeleteObject', return_value=1), \
             patch.object(native_session.g, 'DeleteDC', return_value=1), \
             patch.object(native_session._u_err, 'PrintWindow', return_value=0), \
             patch.object(native_session, '_grab_client_screen', return_value=fake_img):
            native_session.capture(sess, out_path)
            self.assertTrue(out_path.is_file())
            self.assertTrue(out_path.with_name('cap_test_panel.png').is_file())

    def test_project_naming_skip_completed_and_cd68_iba1_ratio(self):
        import batch_runner
        from excel_delivery import export_workbook
        import openpyxl

        # 1) Create two valid .ims files and configure project_name
        s = core.default_state()
        s['project_name'] = 'MOAB2_Batch1'
        fields = []
        for idx, fname in enumerate(['G1-M01-1-1.ims', 'G1-M01-1-2.ims'], start=1):
            p = core.DATA / fname
            with core.h5py.File(p, 'w') as f:
                im = f.create_group('DataSetInfo/Image')
                for k, v in {'X': '12', 'Y': '12', 'Z': '3', 'Unit': 'um', 'ExtMin0': '0', 'ExtMax0': '12', 'ExtMin1': '0', 'ExtMax1': '12', 'ExtMin2': '0', 'ExtMax2': '3'}.items():
                    im.attrs[k] = np.array(list(v.encode()), dtype='u1').view('S1')
                for ci in range(4):
                    f.create_group(f'DataSetInfo/Channel {ci}').attrs['Name'] = f'Ch{ci}'.encode()
                    f.create_dataset(f'DataSet/ResolutionLevel 0/TimePoint 0/Channel {ci}/Data', data=np.zeros((3, 12, 12), dtype=np.uint16))
            fld = core.inspect_source(p, fingerprint=True)
            fld['sample'] = {'group': 'G1', 'mouse_id': 'M01', 'section_id': '1', 'field_id': str(idx)}
            fld['status'] = 'selected'
            fld['rois'] = [{'id': 'ROI001', 'roi': [1, 6, 1, 6, 1, 3], 'decision': 'keep', 'z_confirmed': True}]
            fields.append(fld)
        s['fields'] = fields
        s['sample_config'] = sample_registry.validate_config({
            'groups': ['G1'], 'separator': '-', 'mouse_parts': 1, 'group_in_name': True,
            'mouse_allowlist': [], 'section_max': None, 'field_max': None,
        })
        s['z_policy'] = {'mode': 'global', 'range': [1, 3]}
        s['method']['roles']['target']['channel'] = 2
        s['method']['roles']['cell']['channel'] = 3
        s['method']['roles']['compartment']['channel'] = 4
        s['method']['confirmed'] = True
        core.commit(s)

        # 2) Simulate field 1 already reconstructed + completed in an earlier run (even without converted_sources)
        old_run = core.DATA / 'runs' / '20261117_090000_old001'
        old_job = old_run / 'field_jobs' / 'f1'
        (old_job / 'field').mkdir(parents=True, exist_ok=True)
        final_ims = old_job / 'field' / 'G1-M01-1-1_result_1111.ims'
        final_ims.write_bytes(b'completed-ims')
        old_row = {'path': fields[0]['path'], 'source_sha256': fields[0]['source_sha256'], 'candidate_id': 'ROI001', 'roi': [1, 6, 1, 6, 1, 3], **fields[0]['sample']}
        old_res = {
            'row': old_row, 'verified': True, 'engulfed_um3': 10.0, 'total_um3': 100.0, 'percent': 10.0, 'valid': True,
            'stages': {'cell': {'volume_um3': 200.0}, 'compartment': {'volume_um3': 50.0}, 'engulfed': {'volume_um3': 10.0}, 'total': {'volume_um3': 100.0}},
        }
        (old_run / 'execution_manifest.json').write_text(json.dumps({'method': s['method']}), encoding='utf-8')
        (old_job / 'results.json').write_text(json.dumps({'results': [old_res]}), encoding='utf-8')
        (old_job / 'field' / 'field_verified.json').write_text(json.dumps({
            'saved_parameters_verified': True,
            'raw_channels_unchanged': True,
            'final_ims': str(final_ims),
            'final_sha256': core.sha256(final_ims),
            'results': [old_res],
        }), encoding='utf-8')

        done = batch_runner.find_completed_paths(core.state())
        self.assertEqual(done, {str(Path(fields[0]['path']).resolve())})

        # prepare_batch(skip_completed=True) skips field 1 and queues ONLY field 2
        m_path = Path(batch_runner.prepare_batch(skip_completed=True))
        manifest = json.loads(m_path.read_text(encoding='utf-8'))
        self.assertEqual(manifest['project_name'], 'MOAB2_Batch1')
        self.assertEqual([r['image'] for r in manifest['approved']], ['G1-M01-1-2.ims'])
        self.assertEqual(len(manifest['skipped_completed']), 1)

        # If field 2 is also completed, skip_completed=True refuses duplicate processing clearly
        old_job2 = old_run / 'field_jobs' / 'f2'
        (old_job2 / 'field').mkdir(parents=True, exist_ok=True)
        final_ims2 = old_job2 / 'field' / 'G1-M01-1-2_result_2222.ims'
        final_ims2.write_bytes(b'completed-ims-2')
        old_row2 = {'path': fields[1]['path'], 'source_sha256': fields[1]['source_sha256'], 'candidate_id': 'ROI001', 'roi': [1, 6, 1, 6, 1, 3], **fields[1]['sample']}
        old_res2 = {
            'row': old_row2, 'verified': True, 'engulfed_um3': 10.0, 'total_um3': 100.0, 'percent': 10.0, 'valid': True,
            'stages': {'cell': {'volume_um3': 200.0}, 'compartment': {'volume_um3': 50.0}, 'engulfed': {'volume_um3': 10.0}, 'total': {'volume_um3': 100.0}},
        }
        (old_job2 / 'results.json').write_text(json.dumps({'results': [old_res2]}), encoding='utf-8')
        (old_job2 / 'field' / 'field_verified.json').write_text(json.dumps({
            'saved_parameters_verified': True, 'raw_channels_unchanged': True,
            'final_ims': str(final_ims2), 'final_sha256': core.sha256(final_ims2),
            'results': [old_res2],
        }), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '无需重复统计'):
            batch_runner.prepare_batch(skip_completed=True)

        # 3) Verify CD68/IBA1 ratio + named workbook in excel_delivery
        run_xl = core.DATA / 'xl_ci_run'
        run_xl.mkdir(parents=True, exist_ok=True)
        xl_rows = [
            {
                'row': {'key': 'G1/M01/ROI001', 'image': 'G1-M01-1-1.ims', 'group': 'G1', 'mouse_id': 'M01', 'section_id': '1', 'field_id': '1', 'candidate_id': 'ROI001', 'roi': [1, 6, 1, 6, 1, 3], 'native_roi': [1, 6, 1, 6, 1, 3], 'flags': []},
                'engulfed_um3': 20.0, 'total_um3': 100.0, 'percent': 20.0, 'valid': True, 'verified': True,
                'cd68_um3': 250.0, 'iba1_um3': 1000.0, 'cd68_iba1_ratio': 0.25,
            },
            {
                'row': {'key': 'G1/M01/ROI002', 'image': 'G1-M01-1-2.ims', 'group': 'G1', 'mouse_id': 'M01', 'section_id': '1', 'field_id': '2', 'candidate_id': 'ROI002', 'roi': [1, 6, 1, 6, 1, 3], 'native_roi': [1, 6, 1, 6, 1, 3], 'flags': []},
                'engulfed_um3': 40.0, 'total_um3': 100.0, 'percent': 40.0, 'valid': True, 'verified': True,
                'stages': {'cell': {'volume_um3': 2000.0}, 'compartment': {'volume_um3': 1000.0}, 'engulfed': {'volume_um3': 40.0}, 'total': {'volume_um3': 100.0}},
            },
        ]
        (run_xl / 'results.json').write_text(json.dumps({'method': s['method'], 'results': xl_rows}), encoding='utf-8')
        (run_xl / 'project_snapshot.json').write_text(json.dumps({'project_name': 'MOAB2_Batch1', 'coordinate_system': 'source_voxels_1based_inclusive_xyz', 'z_policy': s['z_policy'], 'fields': []}), encoding='utf-8')
        (run_xl / 'manifest.json').write_text(json.dumps({'project_name': 'MOAB2_Batch1', 'method': s['method'], 'summary': {'roi_count': 2}}), encoding='utf-8')
        (run_xl / 'final_verified.json').write_text(json.dumps({'complete': True, 'roi_count': 2, 'field_count': 2, 'statistical_unit': 'mouse'}), encoding='utf-8')
        wb_path = Path(export_workbook(run_xl))
        self.assertEqual(wb_path.name, 'MOAB2_Batch1_统计汇总.xlsx')
        rep = json.loads((wb_path.parent / 'verification_report.json').read_text(encoding='utf-8'))
        ms = rep['mouseSummary'][0]
        self.assertAlmostEqual(ms['meanCd68Iba1'], 0.375, places=6)
        self.assertAlmostEqual(ms['weightedCd68Iba1'], 1250.0 / 3000.0, places=6)
        wb = openpyxl.load_workbook(wb_path)
        try:
            self.assertEqual(wb['小鼠汇总']['I4'].value, 'CD68/IBA1比值均值')
            self.assertAlmostEqual(wb['小鼠汇总']['I5'].value, 0.375, places=6)
            self.assertAlmostEqual(wb['全部ROI明细']['U4'].value, 0.25, places=6)
            self.assertAlmostEqual(wb['全部ROI明细']['U5'].value, 0.5, places=6)
            self.assertEqual(wb['参数与质控']['A6'].value, 'MOAB2通道/阈值')
        finally:
            wb.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
