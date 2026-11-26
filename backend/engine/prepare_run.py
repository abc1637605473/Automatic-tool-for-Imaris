"""Freeze user ROI, convert sources (OIB / ND2 / IMS) and prove source-to-native coordinate mapping."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'engine'))
import core
import local_env
import numpy as np


def _safe_ascii_stem(filename):
    clean = re.sub(r'[^A-Za-z0-9._-]+', '_', Path(filename).stem).strip('._-')
    return (clean or 'field')[:48]


def _verify_conversion_channels(field, native_meta):
    """Compare raw vs converted channel-by-channel so 8 GB PCs don't hold two 4D stacks in RAM."""
    c_count = len(field['channels'])
    all_same = True
    all_reverse = True
    dtype_str = None
    for ch in range(c_count):
        raw_c = core.read_channel_volume(field, ch)
        conv_c = core.read_channel_volume(native_meta, ch)
        dtype_str = dtype_str or str(raw_c.dtype)
        if all_same and not np.array_equal(raw_c, conv_c):
            all_same = False
        if all_reverse and not np.array_equal(raw_c[::-1], conv_c):
            all_reverse = False
        del raw_c, conv_c
        if not all_same and not all_reverse:
            break
    return all_same, all_reverse, dtype_str


def convert(field, force_native=False, batch_folder=None):
    core.unchanged(field, full=True)
    folder = (batch_folder or core.DATA) / 'converted_sources' / field['id']
    folder.mkdir(parents=True, exist_ok=True)
    verification = folder / 'verified.json'
    if verification.exists() and not force_native:
        old = json.loads(verification.read_text(encoding='utf-8'))
        if old['source_sha256'] == field['source_sha256'] and Path(old['converted']).is_file() and core.sha256(old['converted']) == old['converted_sha256']:
            return old
    target = folder / ('%s_src_%s.ims' % (_safe_ascii_stem(field['name']), uuid.uuid4().hex[:4]))
    reused_native_conversion = None
    if field['format'] == 'IMS':
        shutil.copy2(field['path'], target)
    else:
        cfg = local_env.load_config(persist=True)
        if not local_env.is_valid_imaris_install(cfg.get('imaris_install')):
            raise RuntimeError('未找到有效的 Imaris 10.1 安装目录，请先在统计页面配置 Imaris 路径')
        ext = '.nd2' if field['format'] == 'ND2' else '.oib'
        imaris_fmt = 'NikonND2' if field['format'] == 'ND2' else 'OlympusOIB'
        staged = (batch_folder or ROOT) / 'inputs' / (field['source_sha256'][:20] + ext)
        staged.parent.mkdir(parents=True, exist_ok=True)
        need_stage = True
        if staged.exists():
            try:
                if core.sha256(staged) == field['source_sha256']:
                    need_stage = False
            except OSError:
                need_stage = True
        if need_stage:
            staged_tmp = staged.with_name(staged.name + '.' + uuid.uuid4().hex[:8] + '.tmp')
            try:
                shutil.copy2(field['path'], staged_tmp)
                os.replace(str(staged_tmp), str(staged))
            finally:
                if staged_tmp.exists():
                    try:
                        staged_tmp.unlink()
                    except OSError:
                        pass
        if core.sha256(staged) != field['source_sha256']:
            raise ValueError('[E_STAGE_HASH] 暂存输入文件 SHA-256 指纹不匹配，请检查磁盘读写或重试')
        argfile = folder / 'converter_arguments.json'
        core.atomic_json(argfile, {'arguments': ['-i', str(staged), '-if', imaris_fmt, '-o', str(target), '-nt', '2']})
        wrapperfile = folder / 'wrapper_arguments.json'
        core.atomic_json(wrapperfile, {'arguments': ['-B', '-X', 'utf8', str(ROOT / 'engine/convert_cli.py'), str(argfile)]})
        cmd = [
            'powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
            '-File', str(ROOT / 'Run-Local.ps1'),
            '-Executable', cfg['python_modern'],
            '-ArgumentsFile', str(wrapperfile),
        ]
        env = os.environ.copy()
        env['MOAB2_DATA_DIR'] = str(core.DATA)
        try:
            if batch_folder:
                env.update(MOAB2_RUN_OUTPUT=str(batch_folder), TEMP=cfg['temp'], TMP=cfg['temp'])
                cmd = [cfg['python_modern'], '-B', '-X', 'utf8', str(ROOT / 'engine/convert_cli.py'), str(argfile)]
                result = subprocess.run(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
            else:
                result = subprocess.run(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
        except subprocess.TimeoutExpired:
            raise RuntimeError('[E_CONVERT_TIMEOUT] 原图格式转换超时（超过 600 秒）：' + field['name'])
        (folder / 'converter.log').write_bytes(result.stdout)
        if result.returncode or not target.exists():
            if force_native:
                raise RuntimeError('[E_CONVERTER_FAILED] 原生 ImarisConvert 转换失败，请检查 converter.log 日志')
            history = Path(cfg.get('historical_results_read_only', '__absent__')) if cfg.get('historical_results_read_only') else Path('__absent__')
            candidates = list(history.glob('*/converted_sources/' + Path(field['name']).stem + '.ims')) if history.is_dir() else []
            if not candidates:
                raise RuntimeError('转换失败：' + field['name'] + '；请检查 ImarisConvert 日志（converter.log）或提供已转换 IMS')
            reused_native_conversion = str(candidates[0].resolve())
            shutil.copy2(candidates[0], target)

    native_meta = core.inspect_source(target)
    if native_meta['size_xyz'] != field['size_xyz'] or len(native_meta['channels']) != len(field['channels']):
        raise ValueError('转换后尺寸或通道数改变')
    if not np.allclose(native_meta['spacing_xyz_um'], field['spacing_xyz_um'], rtol=1e-6, atol=1e-6):
        raise ValueError('转换后的物理标定不一致')
    same, reverse, dtype_str = _verify_conversion_channels(field, native_meta)
    if not same and not reverse:
        raise ValueError('转换后原始通道体素不保真，禁止统计')
    if field['format'] == 'IMS':
        zorder = 'native_ims'
    elif same and not reverse:
        zorder = 'same_verified'
    elif reverse and not same:
        zorder = 'reversed_verified'
    else:
        raise ValueError('Z 方向无法唯一确定，需另行核验')
    out = {
        'source': field['path'],
        'source_sha256': field['source_sha256'],
        'converted': str(target),
        'converted_sha256': native_meta['source_sha256'],
        'native_metadata': native_meta,
        'z_order': zorder,
        'all_source_channels_voxel_equal': True,
        'physical_spacing_equal': True,
        'XY_unchanged': True,
        'dtype': dtype_str,
        'channel_count': len(field['channels']),
        'reused_native_conversion': reused_native_conversion,
        'converter_log': str(folder / 'converter.log'),
    }
    core.atomic_json(verification, out)
    print('CONVERSION_VERIFIED', field['name'], zorder, flush=True)
    return out


def prepare(frozen=None):
    info = core.freeze() if frozen is None else {'manifest': str(frozen), 'path': str(Path(frozen).parent)}
    manifest = json.loads(Path(info['manifest']).read_text(encoding='utf-8'))
    snapshot = json.loads((Path(info['path']) / 'project_snapshot.json').read_text(encoding='utf-8'))
    fields = {f['path']: f for f in snapshot['fields']}
    conversions = {}
    for row in manifest['approved']:
        if row['path'] not in conversions:
            conversions[row['path']] = convert(fields[row['path']])
        c = conversions[row['path']]
        row['native_roi'] = core.native_roi(row['roi'], row['size_xyz'], c['z_order'])
        row['native_mapping_status'] = c['z_order']
        row['converted_source'] = c['converted']
        row['native_metadata'] = c['native_metadata']
        row['converted_sha256'] = c['converted_sha256']
    manifest['execution_status'] = 'ready_for_native_session_validation'
    manifest['conversions'] = conversions
    path = Path(info['path']) / 'execution_manifest.json'
    core.atomic_json(path, manifest)
    core.atomic_json(core.DATA / 'latest_analysis.json', {'run_dir': info['path'], 'manifest': str(path), 'status': 'prepared'})
    print('EXECUTION_MANIFEST', path, flush=True)
    return str(path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--frozen')
    parser.add_argument('--native-probe', action='store_true')
    args = parser.parse_args()
    if args.native_probe:
        convert(core.state()['fields'][0], force_native=True)
    else:
        prepare(args.frozen)
