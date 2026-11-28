"""Local, source-coordinate ROI editor. No Imaris operations in this version."""
import copy
import csv
import hashlib
import json
import logging
import math
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def validate_data_dir(path):
    """Validate a user data directory (inside tool dir or an external safe user folder)."""
    directory = Path(path).expanduser().resolve()
    if directory == directory.parent:
        raise ValueError('用户数据目录不能设为磁盘根目录：' + str(directory))
    if os.name == 'nt':
        sys_root = Path(os.environ.get('SystemRoot', r'C:\Windows')).resolve()
        if directory == sys_root or sys_root in directory.parents:
            raise ValueError('用户数据目录不能位于 Windows 系统目录内：' + str(directory))
        for env_key in ('ProgramFiles', 'ProgramFiles(x86)'):
            pf = os.environ.get(env_key)
            if pf:
                pf_p = Path(pf).resolve()
                if directory == pf_p or pf_p in directory.parents:
                    raise ValueError('用户数据目录不能位于 Program Files 系统目录内：' + str(directory))
    return directory


def _resolve_initial_data_dir():
    env_dir = os.environ.get('MOAB2_DATA_DIR', '').strip()
    if env_dir:
        return validate_data_dir(env_dir)
    cfg_path = ROOT / 'workspace_config.json'
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
            custom = str(cfg.get('user_data_dir') or '').strip()
            if custom:
                return validate_data_dir(custom)
        except (OSError, ValueError):
            pass
    return ROOT / 'data'


DATA = _resolve_initial_data_dir()
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
sys.dont_write_bytecode = True
for key in ('TEMP', 'TMP'):
    os.environ[key] = str(ROOT / 'runtime' / 'temp')
for folder in (DATA, ROOT / 'runtime' / 'temp', ROOT / 'logs'):
    folder.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT / 'runtime' / 'deps'))

import numpy as np
import h5py
import nd2
import oiffile
from PIL import Image
from version import SCHEMA_VERSION, TOOL_VERSION

SCHEMA = 'manual-roi-review-v1'
COORDINATES = 'source_voxels_1based_inclusive_xyz'
LOCK = threading.RLock()


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%S%z')


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def _win_long_path(path, *, force=True):
    p = Path(path)
    if os.name != 'nt':
        return p
    full = os.path.abspath(str(p))
    if full.startswith('\\\\?\\'):
        return Path(full)
    # Win32 directory creation can fail at MAX_PATH - 12 even before file I/O fails.
    if not force and len(full.encode('utf-16-le', 'surrogatepass')) < 248 * 2:
        return p
    if full.startswith('\\\\'):
        return Path('\\\\?\\UNC\\' + full[2:])
    return Path('\\\\?\\' + full)


def path_for_io(path):
    """Use an extended Windows path where legacy file or directory limits can apply."""
    return _win_long_path(path, force=False)


def atomic_json(path, value, *, create_only=False):
    path = _win_long_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with pending.open('w', encoding='utf-8', newline='\n') as f:
            json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        if create_only:
            if os.name == 'nt':
                pending.rename(path)
            else:
                os.link(pending, path)
            return
        last_err = None
        for attempt in range(5):
            try:
                os.replace(pending, path)
                last_err = None
                break
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.05 * (attempt + 1))
        if last_err is not None:
            raise last_err
    finally:
        if pending.exists():
            try:
                pending.unlink()
            except OSError:
                pass


TEMPLATE_DEFAULT_THRESHOLDS = {'target': 1481, 'cell': 1200, 'compartment': 1881}
VOLUME_AGGREGATION = 'fragment_sum'
MASK_SCOPE = 'roi'
LEGACY_VOLUME_AGGREGATION = 'unify'
LEGACY_MASK_SCOPE = 'full_frame'
VOLUME_AGGREGATION_LABELS = {
    'fragment_sum': 'fragment_sum（碎片体积直接求和）',
    'unify': 'unify（Unify 合并单一对象）',
}
MASK_SCOPE_LABELS = {
    'roi': 'roi（ROI 局部掩膜）',
    'full_frame': 'full_frame（全图掩膜）',
}


def execution_method_profile(method, manifest=None, *, default_legacy=True):
    """Resolve canonical volume aggregation and mask scope for signature and compatibility checks."""
    m = method if isinstance(method, dict) else {}
    man = manifest if isinstance(manifest, dict) else {}
    agg = m.get('volume_aggregation') or m.get('aggregation_mode') or man.get('volume_aggregation')
    scope = m.get('mask_scope') or man.get('mask_scope')
    if not agg:
        agg = LEGACY_VOLUME_AGGREGATION if default_legacy else VOLUME_AGGREGATION
    if not scope:
        scope = LEGACY_MASK_SCOPE if default_legacy else MASK_SCOPE
    return {'volume_aggregation': str(agg).strip(), 'mask_scope': str(scope).strip()}


def execution_method_labels(method, manifest=None, results=None):
    """Resolve (volume_aggregation, mask_scope, agg_label, scope_label) for reporting and audit."""
    m = method if isinstance(method, dict) else {}
    man = manifest if isinstance(manifest, dict) else {}
    agg = m.get('volume_aggregation') or m.get('aggregation_mode') or man.get('volume_aggregation')
    scope = m.get('mask_scope') or man.get('mask_scope')
    if (not agg or not scope) and results:
        for entry in results:
            if not isinstance(entry, dict):
                continue
            stages = entry.get('stages')
            if not isinstance(stages, dict):
                continue
            for st in stages.values():
                if not isinstance(st, dict):
                    continue
                if not agg and st.get('aggregation'):
                    agg = str(st['aggregation']).strip()
                if not scope and st.get('mask_scope'):
                    scope = str(st['mask_scope']).strip()
            if agg and scope:
                break
    if not agg:
        agg = LEGACY_VOLUME_AGGREGATION
    if not scope:
        scope = MASK_SCOPE if agg == VOLUME_AGGREGATION else LEGACY_MASK_SCOPE
    agg = str(agg).strip()
    scope = str(scope).strip()
    return (
        agg,
        scope,
        VOLUME_AGGREGATION_LABELS.get(agg, agg),
        MASK_SCOPE_LABELS.get(scope, scope),
    )


def is_template_default_thresholds(method):
    if not isinstance(method, dict):
        return False
    roles = method.get('roles')
    if not isinstance(roles, dict):
        return False
    for role_key, expected in TEMPLATE_DEFAULT_THRESHOLDS.items():
        role = roles.get(role_key)
        if not isinstance(role, dict):
            return False
        t = role.get('threshold')
        if type(t) not in (int, float) or float(t) != float(expected):
            return False
    return True


def method_channel_warnings(method, fields):
    """Inspect mapped channels against image channel names/counts and return non-blocking warnings."""
    warnings = []
    if not isinstance(method, dict) or not fields:
        return warnings
    roles = method.get('roles') or {}
    # Check channel count consistency across fields
    counts = {len(f.get('channels') or []) for f in fields if f.get('channels')}
    if len(counts) > 1:
        warnings.append('检测到不同视野的通道数量不一致（%s），请核对每个通道映射是否正确' % ' / '.join(str(c) for c in sorted(counts)))
    sample_channels = next((f.get('channels') for f in fields if f.get('channels')), None)
    if sample_channels:
        norm_names = [str(c or '').strip().lower() for c in sample_channels]
        for role_key, role in roles.items():
            ch = role.get('channel')
            prot = str(role.get('protein') or '').strip()
            if not isinstance(ch, int) or ch < 1 or ch > len(norm_names) or not prot:
                continue
            ch_label = norm_names[ch - 1]
            # Warn if mapped channel is explicitly labeled DAPI (nuclear stain)
            if 'dapi' in ch_label and 'dapi' not in prot.lower():
                warnings.append('角色「%s」映射到 Ch%d（%s），疑似核染 DAPI 通道，请确认是否选错通道' % (prot, ch, sample_channels[ch - 1]))
            # Warn if protein name appears explicitly in a DIFFERENT channel label
            p_low = prot.lower()
            if p_low not in ch_label:
                for idx, lbl in enumerate(norm_names, start=1):
                    if idx != ch and p_low in lbl:
                        warnings.append('角色「%s」当前映射到 Ch%d（%s），但 Ch%d 通道名称包含 %s，请核对通道映射' % (prot, ch, sample_channels[ch - 1], idx, prot))
                        break
    return warnings


def default_state():
    return {'schema': SCHEMA, 'schema_version': SCHEMA_VERSION, 'tool_version': TOOL_VERSION,
            'coordinate_system': COORDINATES, 'revision': 0,
            'project_name': '',
            'created_at': now(), 'updated_at': now(), 'fields': [],
            'z_policy': {'mode': 'global', 'range': [1, 9]},
            'method': {'roles': {'target': {'protein': 'MOAB2', 'channel': 2, 'threshold': 1481},
                                 'cell': {'protein': 'IBA1', 'channel': 3, 'threshold': 1200},
                                 'compartment': {'protein': 'CD68', 'channel': 4, 'threshold': 1881}},
                       'smooth_um': 0.2, 'confirmed': False,
                       'template_defaults_acknowledged': False,
                       'selection_rule': '', 'parameter_note': '',
                       'automatic_threshold': False, 'background_subtraction': False,
                       'split_touching_objects': False,
                       'volume_aggregation': VOLUME_AGGREGATION,
                       'mask_scope': MASK_SCOPE,
                       'interpretation': '串联掩膜、平滑和重新建面的吞噬相关体积分数'}}


def migrate_state(raw):
    """Losslessly upgrade legacy project.json (v0.1–v0.3) by backfilling newly added keys."""
    if not isinstance(raw, dict):
        return default_state()
    base = default_state()
    migrated = copy.deepcopy(raw)
    for key in ('schema', 'coordinate_system', 'revision', 'project_name', 'created_at', 'updated_at', 'fields', 'z_policy'):
        if key not in migrated or migrated[key] is None:
            migrated[key] = copy.deepcopy(base[key])
    if not isinstance(migrated.get('z_policy'), dict) or 'range' not in migrated['z_policy']:
        migrated['z_policy'] = copy.deepcopy(base['z_policy'])
    migrated['z_policy'].setdefault('mode', 'global')

    # Backfill method keys without altering existing user settings
    if not isinstance(migrated.get('method'), dict):
        migrated['method'] = copy.deepcopy(base['method'])
    else:
        for mk, mv in base['method'].items():
            if mk == 'roles':
                if not isinstance(migrated['method'].get('roles'), dict):
                    migrated['method']['roles'] = copy.deepcopy(mv)
                else:
                    for rk, rv in mv.items():
                        cur_role = migrated['method']['roles'].get(rk)
                        if not isinstance(cur_role, dict):
                            migrated['method']['roles'][rk] = copy.deepcopy(rv)
                        else:
                            for rsub, rval in rv.items():
                                if rsub not in cur_role or cur_role[rsub] is None:
                                    cur_role[rsub] = copy.deepcopy(rval)
            elif mk not in migrated['method'] or migrated['method'][mk] is None:
                migrated['method'][mk] = copy.deepcopy(mv)

    # Backfill per-field keys for v0.1/v0.2 projects
    if not isinstance(migrated.get('fields'), list):
        migrated['fields'] = []
    for f in migrated['fields']:
        if not isinstance(f, dict):
            continue
        f.setdefault('status', 'unreviewed')
        f.setdefault('preview_ready', False)
        f.setdefault('review_note', '')
        f.setdefault('next_roi_number', 1)
        f.setdefault('rois', [])
        if not isinstance(f.get('sample'), dict):
            f['sample'] = {'group': '', 'mouse_id': '', 'section_id': '', 'field_id': ''}
        else:
            for sk in ('group', 'mouse_id', 'section_id', 'field_id'):
                if sk not in f['sample'] or f['sample'][sk] is None:
                    f['sample'][sk] = ''

    migrated['schema_version'] = SCHEMA_VERSION
    migrated.setdefault('tool_version', TOOL_VERSION)
    return migrated


def read_project_json(path):
    path = path_for_io(path)
    for attempt in range(5):
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05 * (attempt + 1))


def _quarantine_corrupt_project(path):
    stamp = time.strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:6]
    dest = path.with_name('project.json.corrupt.' + stamp)
    os.replace(path_for_io(path), path_for_io(dest))
    return str(dest)


def _recover_from_history(hist_dir):
    hist_dir = path_for_io(hist_dir)
    try:
        snaps = sorted(
            (p for p in hist_dir.iterdir() if p.suffix == '.json' and p.name != 'last_reset_snapshot.json'),
            reverse=True,
        )
    except FileNotFoundError:
        return None
    for snap in snaps:
        try:
            parsed = read_project_json(snap)
            if isinstance(parsed, dict) and isinstance(parsed.get('fields'), list):
                return migrate_state(parsed), snap.name
        except (ValueError, FileNotFoundError):
            continue
    return None


def state():
    with LOCK:
        p = DATA / 'project.json'
        try:
            raw = read_project_json(p)
            if not isinstance(raw, dict):
                raise ValueError('project.json 根对象不是 JSON 字典')
            return migrate_state(raw)
        except FileNotFoundError as exc:
            # Confirm the parent is reachable and the file really is absent.
            path_for_io(p.parent).stat()
            try:
                path_for_io(p).lstat()
            except FileNotFoundError:
                fresh = default_state()
                try:
                    atomic_json(p, fresh, create_only=True)
                except FileExistsError:
                    return state()
                return fresh
            raise exc
        except ValueError as exc:
            # Look for a usable backup before moving the original. I/O errors leave it in place.
            recovered = _recover_from_history(DATA / 'history')
            quarantined = _quarantine_corrupt_project(p)
            restored, snap_name = recovered if recovered is not None else (default_state(), '')
            restored['recovered_from_backup'] = {
                'at': now(), 'snapshot': snap_name, 'corrupt_file': quarantined, 'error': str(exc),
            }
            logging.critical('project.json damaged (%s); quarantined to %s; history snapshot: %s',
                             exc, quarantined, snap_name or '(none)')
            atomic_json(p, restored)
            return restored


def commit(s):
    """Caller must hold LOCK. Preserve previous snapshots before atomic replacement."""
    previous = DATA / 'project.json'
    try:
        old = read_project_json(previous)
        if not isinstance(old, dict):
            raise ValueError('project.json 根对象不是 JSON 字典')
    except FileNotFoundError as exc:
        path_for_io(previous.parent).stat()
        try:
            path_for_io(previous).lstat()
        except FileNotFoundError:
            old = None
        else:
            raise exc
    if old is not None:
        hist_dir = DATA / 'history'
        rev_num = int(old.get('revision', 0)) if isinstance(old.get('revision'), int) else 0
        atomic_json(hist_dir / ('%06d_%s.json' % (rev_num, uuid.uuid4().hex[:8])), old)
        try:
            snaps = sorted(
                p for p in path_for_io(hist_dir).glob('*.json')
                if p.name != 'last_reset_snapshot.json' and not p.name.endswith('.tmp')
            )
            for stale in snaps[:-100]:
                stale.unlink(missing_ok=True)
        except OSError:
            pass
    s['revision'] += 1
    s['updated_at'] = now()
    if old is None:
        atomic_json(previous, s, create_only=True)
    else:
        atomic_json(previous, s)
    return s


def attr_text(value):
    a = np.asarray(value)
    if a.dtype.kind == 'S':
        return b''.join(a.ravel().tolist()).decode('utf-8', 'replace').rstrip('\x00')
    return str(a.item()) if a.size == 1 else str(value)


def unit_um(value, unit):
    unit = str(unit).strip().lower().replace('μ', 'µ')
    scale = {'nm': .001, 'um': 1., 'µm': 1., 'micrometer': 1., 'mm': 1000., 'm': 1e6}.get(unit)
    if scale is None:
        raise ValueError('不支持或缺失的空间单位：%s' % unit)
    return float(value) * scale


def oib_metadata(path):
    with oiffile.OifFile(path) as f:
        axes, shape = f.axes, tuple(int(v) for v in f.shape)
        sizes = dict(zip(axes, shape))
        if any(sizes[k] != 1 for k in sizes if k not in 'ZCYX'):
            raise ValueError('首版只支持单时间点 ZCYX 数据，实际：%s %s' % (axes, shape))
        if any(k not in sizes for k in 'ZYX') or sizes['Z'] < 2:
            raise ValueError('需要至少两层 Z 的三维图像')
        channels = sizes.get('C', 1)
        main = f.mainfile
        ref = main['Reference Image Parameter']
        spacing = []
        # Olympus Reference Image conversion values use the unit recorded in that section.
        axis_meta = {}
        for section in main:
            if str(section).startswith('Axis ') and str(section).endswith(' Parameters Common'):
                d = main[section]
                code = str(d.get('AxisCode', '')).strip('"')
                axis_meta[code] = d
        for axis in 'XYZ':
            d = axis_meta.get(axis)
            if not d:
                raise ValueError('OIB 缺少 %s 轴物理标定' % axis)
            count = sizes[axis]
            # The reference-image values are actual per-pixel XY sizes; axis endpoints
            # in this format describe a width, whereas Z endpoints describe plane centers.
            if axis in 'XY':
                key = 'WidthConvertValue' if axis == 'X' else 'HeightConvertValue'
                val = float(ref[key])
                unit = ref.get('WidthUnit' if axis == 'X' else 'HeightUnit', d.get('UnitName', ''))
                spacing.append(unit_um(val, unit))
            else:
                spacing.append(unit_um(abs(float(d['EndPosition']) - float(d['StartPosition'])) / (count - 1), d['UnitName']))
        dyes = []
        for i in range(1, channels + 1):
            info = main.get('Channel %d Parameters' % i, {})
            dyes.append(str(info.get('DyeName', 'Channel %d' % i)))
        return {'format': 'OIB', 'axes': axes, 'shape': list(shape),
                'size_xyz': [sizes[a] for a in 'XYZ'], 'channels': dyes,
                'spacing_xyz_um': spacing,
                'axis_mapping': {'XY': 'source order', 'Z': 'source acquisition order; conversion not yet verified'},
                'z_endpoints': {k: axis_meta['Z'].get(k) for k in ('StartPosition', 'EndPosition', 'UnitName')}}


def ims_metadata(path):
    with h5py.File(path, 'r') as f:
        im = {k: attr_text(v) for k, v in f['DataSetInfo/Image'].attrs.items()}
        base = f['DataSet/ResolutionLevel 0']
        tps = [k for k in base if k.startswith('TimePoint ')]
        if len(tps) != 1 or tps != ['TimePoint 0']:
            raise ValueError('首版仅支持单时间点 IMS')
        sizes = [int(im[a]) for a in 'XYZ']
        if sizes[2] < 2:
            raise ValueError('需要至少两层 Z 的三维 IMS')
        spacing = [unit_um((float(im['ExtMax%d' % i]) - float(im['ExtMin%d' % i])) / sizes[i], im.get('Unit', '')) for i in range(3)]
        cs = sorted([k for k in base['TimePoint 0'] if k.startswith('Channel ')], key=lambda s: int(s.split()[-1]))
        dyes = []
        for i in range(len(cs)):
            attrs = f['DataSetInfo/Channel %d' % i].attrs
            dyes.append(attr_text(attrs.get('Name', ('Channel %d' % (i + 1)).encode())))
        return {'format': 'IMS', 'axes': 'ZCYX', 'shape': [sizes[2], len(cs), sizes[1], sizes[0]],
                'size_xyz': sizes, 'channels': dyes, 'spacing_xyz_um': spacing,
                'extents': {k: im[k] for k in im if k.startswith('Ext')},
                'axis_mapping': {'XY': 'native IMS order', 'Z': 'native IMS order'}}


def nd2_metadata(path):
    with nd2.ND2File(path) as f:
        if f.is_rgb:
            raise ValueError('首版仅支持分通道灰度（非 RGB）ND2 数据')
        sizes = dict(f.sizes)
        if sizes.get('P', 1) != 1:
            raise ValueError('检测到多视野位点 ND2（P=%d），首版仅支持单视野文件，请先拆分后再导入' % sizes['P'])
        if any(sizes[k] != 1 for k in sizes if k not in 'ZCYX'):
            raise ValueError('首版只支持单时间点单视野 ZCYX 数据，实际：%s' % sizes)
        if any(k not in sizes for k in 'ZYX') or sizes['Z'] < 2:
            raise ValueError('需要至少两层 Z 的三维图像')
        channels = sizes.get('C', 1)
        vx, vy, vz = f.voxel_size()
        spacing = [float(vx), float(vy), float(vz)]
        if any(not math.isfinite(v) or v <= 0 for v in spacing):
            raise ValueError('ND2 缺少有效的 XYZ 物理标定：%s' % spacing)
        dyes = []
        meta_channels = list(getattr(getattr(f, 'metadata', None), 'channels', None) or [])
        for i in range(channels):
            name = None
            if i < len(meta_channels):
                ch_obj = getattr(meta_channels[i], 'channel', None)
                name = getattr(ch_obj, 'name', None)
            dyes.append(str(name).strip() if name else ('Channel %d' % (i + 1)))
        raw_axes = ''.join(f.sizes.keys())
        return {'format': 'ND2', 'axes': raw_axes, 'shape': [int(v) for v in f.shape],
                'size_xyz': [int(sizes[a]) for a in 'XYZ'], 'channels': dyes,
                'spacing_xyz_um': spacing,
                'axis_mapping': {'XY': 'source order', 'Z': 'source acquisition order; conversion not yet verified'}}


def inspect_source(path, fingerprint=True):
    p = Path(path).expanduser().resolve(strict=True)
    ext = p.suffix.lower()
    if not p.is_file() or ext not in ('.oib', '.nd2', '.ims'):
        raise ValueError('仅支持 OIB / ND2 / IMS 文件：%s' % p)
    before = p.stat()
    if ext == '.oib':
        m = oib_metadata(p)
    elif ext == '.nd2':
        m = nd2_metadata(p)
    else:
        m = ims_metadata(p)
    if not all(math.isfinite(v) and v > 0 for v in m['spacing_xyz_um']):
        raise ValueError('空间标定必须是有效正数')
    m.update(path=str(p), name=p.name, source_sha256=sha256(p) if fingerprint else None,
             source_size=before.st_size, source_mtime_ns=before.st_mtime_ns)
    if (p.stat().st_size, p.stat().st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        raise ValueError('读取过程中源文件发生变化')
    m['id'] = hashlib.sha256((str(p) + (m['source_sha256'] or str(before.st_size)+':'+str(before.st_mtime_ns))).encode('utf-8')).hexdigest()[:20]
    parts = p.stem.split('-')
    sample = {'group': '', 'mouse_id': '', 'section_id': '', 'field_id': p.stem}
    if len(parts) == 5:
        sample = {'group': parts[0], 'mouse_id': '-'.join(parts[:3]), 'section_id': parts[3], 'field_id': parts[4]}
    m.update(sample=sample, status='unreviewed', review_note='', rois=[], next_roi_number=1, preview_ready=False)
    return m


def unchanged(field, full=False):
    p = Path(field['path'])
    s = p.stat()
    if s.st_size != field['source_size'] or s.st_mtime_ns != field['source_mtime_ns']:
        raise ValueError('源文件已变化，请重新添加：%s' % p.name)
    if full and sha256(p) != field['source_sha256']:
        raise ValueError('源文件内容与登记指纹不一致：%s' % p.name)


def _normalize_axes(a, axes):
    for i in range(len(axes) - 1, -1, -1):
        if axes[i] not in 'ZCYX':
            a = np.take(a, 0, axis=i)
            axes = axes[:i] + axes[i + 1:]
    if 'C' not in axes:
        a = np.expand_dims(a, -1)
        axes += 'C'
    return np.transpose(a, [axes.index(k) for k in 'ZCYX'])


def read_volume(field):
    unchanged(field)
    if field['format'] == 'OIB':
        with oiffile.OifFile(field['path']) as f:
            a = f.asarray()
        a = _normalize_axes(a, field['axes'])
    elif field['format'] == 'ND2':
        with nd2.ND2File(field['path']) as f:
            a = f.asarray()
            axes = ''.join(f.sizes.keys())
        a = _normalize_axes(a, axes)
    else:
        x, y, z = field['size_xyz']
        with h5py.File(field['path'], 'r') as f:
            a = np.stack([f['DataSet/ResolutionLevel 0/TimePoint 0/Channel %d/Data' % i][:z, :y, :x] for i in range(len(field['channels']))], axis=1)
    if list(a.shape) != [field['size_xyz'][2], len(field['channels']), field['size_xyz'][1], field['size_xyz'][0]]:
        raise ValueError('体素数组形状与元数据不一致')
    if a.dtype.kind not in 'uif' or not np.isfinite(a).all():
        raise ValueError('不支持此像素类型或存在非有限值')
    unchanged(field)
    return a


def read_channel_volume(field, channel_index):
    """Read a single channel (Z, Y, X) to keep peak RAM low on 8 GB machines."""
    unchanged(field)
    x, y, z = field['size_xyz']
    if field['format'] == 'IMS':
        with h5py.File(field['path'], 'r') as f:
            arr = np.asarray(f['DataSet/ResolutionLevel 0/TimePoint 0/Channel %d/Data' % channel_index][:z, :y, :x])
    elif field['format'] == 'ND2':
        with nd2.ND2File(field['path']) as f:
            sizes = dict(f.sizes)
            axes = ''.join(sizes.keys())
            if hasattr(f, 'read_frame') and 'Z' in sizes and all(sizes[k] == 1 for k in sizes if k not in 'ZCYX'):
                # Stream one Z plane at a time without requiring optional dask.
                c_count = sizes.get('C', 1)
                planes = []
                for zi in range(z):
                    frame = np.asarray(f.read_frame(zi))
                    if c_count > 1:
                        if frame.shape == (c_count, y, x):
                            frame = frame[channel_index]
                        else:
                            raise ValueError('[E_ND2_FRAME_AXES] 无法确认 ND2 帧的 C/Y/X 布局：%s' % (frame.shape,))
                    planes.append(frame)
                arr = np.stack(planes, axis=0)
            else:
                sl = [channel_index if ax == 'C' else (slice(None) if ax in 'ZYX' else 0) for ax in axes]
                try:
                    d = f.to_dask()
                    arr = np.asarray(d[tuple(sl)].compute())
                except ImportError:
                    arr = np.asarray(f.asarray())[tuple(sl)]
                rem = ''.join(ax for ax in axes if ax in 'ZYX')
                arr = np.transpose(arr, [rem.index(k) for k in 'ZYX'])
    else:
        arr = read_volume(field)[:, channel_index]
    if list(arr.shape) != [z, y, x]:
        raise ValueError('单通道体素数组形状与元数据不一致')
    if arr.dtype.kind not in 'uif' or not np.isfinite(arr).all():
        raise ValueError('不支持此像素类型或存在非有限值')
    return arr


def prepare_preview(field):
    from resources import safe_child
    dest = safe_child(DATA / 'previews' / field['id'], DATA / 'previews')
    if dest is None or dest.parent != DATA / 'previews':
        raise ValueError('[E_PREVIEW_PATH] 浏览图目录无效')
    dest.mkdir(parents=True, exist_ok=True)
    if not field.get('source_sha256'):
        field['source_sha256'] = sha256(field['path'])
    z_count = field['size_xyz'][2]
    c_count = len(field['channels'])
    windows = []
    dtype_str = None

    def save_png(pixels, name):
        target = _win_long_path(dest / name)
        staged = target.with_name('.preview-' + uuid.uuid4().hex + '.tmp')
        try:
            Image.fromarray(pixels).save(staged, format='PNG')
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)

    # Stream one channel at a time to reduce RAM footprint on 8 GB PCs.
    whole = read_volume(field) if field['format'] == 'OIB' else None
    try:
        for c in range(c_count):
            raw = whole[:, c] if whole is not None else read_channel_volume(field, c)
            dtype_str = dtype_str or str(raw.dtype)
            lo = min(0., float(raw.min()))
            hi = max(float(np.percentile(raw, 99.9)), lo + 1)
            scale = 255.0 / (hi - lo)
            windows.append({'channel': c + 1, 'low': lo, 'high': hi})
            mip_acc = None
            for z in range(z_count):
                sl = np.uint8(np.clip((raw[z].astype(np.float32) - lo) * scale, 0, 255))
                save_png(sl, 'c%d_z%d.png' % (c + 1, z + 1))
                mip_acc = sl if mip_acc is None else np.maximum(mip_acc, sl)
            save_png(mip_acc, 'c%d_mip.png' % (c + 1))
            del raw
    finally:
        del whole
    atomic_json(dest / 'metadata.json', {'source_sha256': field['source_sha256'], 'windows': windows,
                                       'dtype': dtype_str, 'size_xyz': field['size_xyz'],
                                       'note': 'Display-only 8-bit previews; no segmentation or intensity modification of the source'})
    return {'preview_ready': True, 'display_windows': windows, 'dtype': dtype_str, 'source_sha256': field['source_sha256']}


def roi_api(roi, sizes):
    if not isinstance(roi, list) or len(roi) != 6 or any(type(v) is not int for v in roi):
        raise ValueError('ROI 必须为六个整数：Xmin Xmax Ymin Ymax Zmin Zmax')
    for k, size in enumerate(sizes):
        low, high = roi[2*k:2*k+2]
        if not 1 <= low <= high <= size:
            raise ValueError('ROI 坐标超出图像范围或顺序错误')
    return [[roi[0]-1, roi[2]-1, roi[4]-1, 0, roi[1]-1, roi[3]-1, roi[5]-1, 0]]


def native_roi(roi, sizes, z_order):
    roi_api(roi, sizes)
    r = list(roi)
    if z_order == 'reversed_verified':
        r[4:6] = [sizes[2] - roi[5] + 1, sizes[2] - roi[4] + 1]
    elif z_order not in ('native_ims', 'same_verified'):
        raise ValueError('尚未核验源图像到 Imaris 的 Z 顺序，不能提交统计')
    return r


def validate_method(m, fields):
    if not isinstance(m, dict):
        raise ValueError('方法配置缺失')
    if not isinstance(m.get('roles'), dict) or set(m['roles']) != {'cell', 'compartment', 'target'}:
        raise ValueError('必须设置细胞、区室、目标三个角色')
    channels = []
    for role in m['roles'].values():
        if not isinstance(role.get('protein'), str) or not role['protein'].strip():
            raise ValueError('蛋白名称不能为空')
        c = role.get('channel')
        if type(c) is not int or c < 1:
            raise ValueError('通道编号必须是从 1 开始的整数')
        channels.append(c)
        t = role.get('threshold')
        if type(t) not in (int, float) or not math.isfinite(t) or t < 0:
            raise ValueError('阈值必须为有效非负数')
    if len(set(channels)) != 3:
        raise ValueError('三个角色需要不同通道')
    smooth = m.get('smooth_um')
    if type(smooth) not in (int, float) or not math.isfinite(smooth) or smooth < 0:
        raise ValueError('平滑值必须为有效非负数')
    for flag in ('automatic_threshold', 'background_subtraction', 'split_touching_objects'):
        if m.get(flag) is not False:
            raise ValueError('本版固定关闭自动阈值、背景扣除和 Split touching Objects')
    vol_agg = m.get('volume_aggregation')
    if vol_agg is not None and vol_agg != VOLUME_AGGREGATION:
        raise ValueError('本版固定使用碎片体积求和（fragment_sum），不支持：%r' % (vol_agg,))
    scope = m.get('mask_scope')
    if scope is not None and scope != MASK_SCOPE:
        raise ValueError('本版固定使用 ROI 局部掩膜（roi），不支持：%r' % (scope,))
    cleaned = copy.deepcopy(m)
    cleaned.pop('is_template_defaults', None)
    cleaned['volume_aggregation'] = VOLUME_AGGREGATION
    cleaned['mask_scope'] = MASK_SCOPE
    return cleaned


def apply_edits(s, payload):
    if payload.get('revision') != s['revision']:
        raise ValueError('REVISION_CONFLICT：另一个页面已保存，请刷新后继续')
    if 'sample_config' not in s:
        import sample_registry
        s['sample_config']=sample_registry.configuration(s)
    m = validate_method(payload['method'], s['fields'])
    prev_m = copy.deepcopy(s['method'])
    prev_m.pop('is_template_defaults', None)
    prev_m.setdefault('volume_aggregation', VOLUME_AGGREGATION)
    prev_m.setdefault('mask_scope', MASK_SCOPE)
    m.setdefault('template_defaults_acknowledged', False)
    prev_m.setdefault('template_defaults_acknowledged', False)
    if m != prev_m:
        m['confirmed'] = False  # confirmation is only assigned by explicit method confirmation
        m['template_defaults_acknowledged'] = False
    s['method'] = m
    old_policy = s.get('z_policy')
    policy = copy.deepcopy(payload.get('z_policy', old_policy or {'mode': 'global', 'range': [1, 9]}))
    zrange = policy.get('range')
    if policy.get('mode') != 'global' or not isinstance(zrange, list) or len(zrange) != 2 or any(type(v) is not int for v in zrange) or not 1 <= zrange[0] <= zrange[1]:
        raise ValueError('全局 Z 范围必须为有效的起止层整数')
    s['z_policy'] = policy
    if 'project_name' in payload:
        pname = str(payload.get('project_name') or '').strip()[:80]
        if '\n' in pname or '\r' in pname:
            raise ValueError('项目名称不能包含换行符')
        s['project_name'] = pname
    edits = payload.get('fields', [])
    by = {f['id']: f for f in s['fields']}
    if len({f['id'] for f in edits}) != len(edits):
        raise ValueError('视野 ID 重复')
    for incoming in edits:
        if incoming['id'] not in by:
            raise ValueError('未知视野，不能替换源文件身份')
        f = by[incoming['id']]
        status = incoming.get('status', 'unreviewed')
        if status not in ('unreviewed', 'selected', 'empty', 'excluded'):
            raise ValueError('未知视野状态')
        sample = incoming.get('sample', {})
        if set(sample) != {'group', 'mouse_id', 'section_id', 'field_id'} or any(not isinstance(v, str) or len(v)>200 for v in sample.values()):
            raise ValueError('样本信息格式错误')
        sample = {k: v.strip() for k, v in sample.items()}
        if sample != f['sample']:
            f['sample_parse'] = {'mode': 'manual', 'issues': [], 'at': now()}
        seen = set()
        rois = copy.deepcopy(incoming.get('rois', []))
        if not isinstance(rois, list):
            raise ValueError('ROI 列表格式错误')
        for r in rois:
            if not isinstance(r, dict):
                raise ValueError('ROI 条目格式错误')
            raw_roi = r.get('roi')
            if not isinstance(raw_roi, list) or len(raw_roi) != 6:
                raise ValueError('ROI 必须为 6 个整数坐标')
            raw_roi[4:6] = zrange
            r['z_confirmed'] = True
            r['z_source'] = 'global'
            if not isinstance(r.get('id'), str) or not r['id'] or r['id'] in seen:
                raise ValueError('ROI 编号为空或重复')
            seen.add(r['id'])
            roi_api(raw_roi, f['size_xyz'])
            if r.get('decision') not in ('pending', 'keep'):
                raise ValueError('未知 ROI 状态')
        if status in ('empty', 'excluded') and rois:
            raise ValueError('仍有 ROI 时不能标为无合格目标或排除，请先处理框')
        if status != 'selected' and any(r['decision'] == 'keep' for r in rois):
            raise ValueError('已确认 ROI 所在视野必须标记为已选区')
        f.update(sample=copy.deepcopy(sample), status=status, rois=copy.deepcopy(rois),
                 review_note=str(incoming.get('review_note', '')),
                 next_roi_number=max(int(incoming.get('next_roi_number', 1)), f['next_roi_number']))
    if policy != old_policy:
        for field in s['fields']:
            for roi in field['rois']:
                bounds = list(roi['roi'])
                bounds[4:6] = zrange
                roi_api(bounds, field['size_xyz'])
                roi.update(roi=bounds, z_confirmed=True, z_source='global')
    return s


def update(payload):
    with LOCK:
        s = apply_edits(state(), payload)
        return commit(s)


def source_key(path):
    return os.path.normcase(str(Path(path).resolve()))


def deleted_source_keys(s):
    return {source_key(f['path']) for batch in s.get('deleted_field_batches', []) for f in batch['fields']}


def register(paths):
    from analysis_manager import idle_commit, is_busy

    if is_busy():
        raise ValueError('统计运行中，请先结束当前批次再添加原图')
    inspected = [inspect_source(p) for p in paths]
    with idle_commit('统计已开始，本次原图添加未保存'), LOCK:
        s = state()
        if any(source_key(f['path']) in deleted_source_keys(s) for f in inspected):
            raise ValueError('所选原图已从视野列表删除，请使用“恢复上次删除”恢复其原有选区')
        known = {f['id'] for f in s['fields']}
        added = False
        for f in inspected:
            same_path=next((row for row in s['fields'] if Path(row['path']).resolve()==Path(f['path']).resolve()),None)
            if same_path is not None:
                if same_path.get('source_sha256') not in (None, f['source_sha256']):
                    raise ValueError('同一路径的原图内容已改变，保留旧选区，请核对来源：' + f['name'])
                if same_path['rois'] and any(same_path.get(key) != f.get(key)
                                             for key in ('size_xyz', 'channels', 'spacing_xyz_um')):
                    raise ValueError('原图尺寸、通道或物理标定已改变，已保留原有选区：' + f['name'])
                same_path.update(source_size=f['source_size'],source_mtime_ns=f['source_mtime_ns'],source_sha256=f['source_sha256'])
                continue
            if f['id'] not in known:
                import sample_registry
                sample_registry.initialize(f,s)
                s['fields'].append(f)
                known.add(f['id'])
                added = True
            else:
                old = next(row for row in s['fields'] if row['id'] == f['id'])
                old.update(source_size=f['source_size'], source_mtime_ns=f['source_mtime_ns'])
        if added:
            s['method']['confirmed'] = False
            s['method']['template_defaults_acknowledged'] = False
        return commit(s)


def export_review():
    with LOCK:
        s = state()
        name = time.strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:6]
        dest = DATA / 'exports' / name
        atomic_json(dest / 'rois.json', s)
        with (dest / 'rois.csv').open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['source', 'source_sha256', 'group', 'mouse_id', 'section_id', 'field_id', 'field_status', 'roi_id', 'decision', 'Xmin', 'Xmax', 'Ymin', 'Ymax', 'Zmin', 'Zmax', 'z_confirmed', 'note'])
            for field in s['fields']:
                for r in field['rois'] or [None]:
                    writer.writerow([field['name'], field['source_sha256'], *[field['sample'][k] for k in ('group','mouse_id','section_id','field_id')], field['status'], r['id'] if r else '', r['decision'] if r else '', *(r['roi'] if r else ['']*6), r.get('z_confirmed', False) if r else '', r.get('note', '') if r else field['review_note']])
        return {'path': str(dest), 'json': str(dest / 'rois.json'), 'csv': str(dest / 'rois.csv')}


def import_review(obj):
    with LOCK:
        s = state()
        if obj.get('schema') != SCHEMA or obj.get('coordinate_system') != COORDINATES:
            raise ValueError('请导入本工具导出的 manual-roi-review-v1 文件；旧候选审批格式需专用转换')
        by = {f['id']: f for f in s['fields']}
        edits = []
        for f in obj.get('fields', []):
            current = by.get(f['id'])
            expected = f.get('source_sha256')
            if current is None or not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
                raise ValueError('导入包含未登记的视野或缺少有效原图 SHA-256，请先核验同一原图')
            if current.get('source_sha256') is None:
                unchanged(current)
                if sha256(current['path']) == expected:
                    current['source_sha256'] = expected
            if current.get('source_sha256') != expected:
                raise ValueError('导入的原图内容与项目记录不一致')
            unchanged(current, full=True)
            edits.append(f)
        payload = {'revision': s['revision'], 'method': obj['method'], 'fields': edits,
                   'z_policy': obj.get('z_policy', s.get('z_policy'))}
        s = apply_edits(s, payload)
        s['method']['confirmed'] = False
        s['method']['template_defaults_acknowledged'] = False
        s['last_import'] = {'at': now(), 'source_revision': obj.get('revision')}
        return commit(s)


def infer_project_name(s):
    explicit = str(s.get('project_name') or '').strip()
    if explicit:
        return explicit
    dir_cfg = DATA / 'directories.json'
    if dir_cfg.is_file():
        try:
            sources = json.loads(dir_cfg.read_text(encoding='utf-8')).get('sources') or []
            if sources and sources[0].get('path'):
                return Path(sources[0]['path']).name[:60]
        except (OSError, ValueError):
            pass
    groups = [g for g in (s.get('sample_config') or {}).get('groups') or [] if g]
    if groups:
        return '_'.join(groups[:3])[:60]
    return ''


def resolved_export_sample(field, org_mode, ordered_index, identities, check_hierarchy_duplicate=False):
    """Resolve final exported sample metadata consistently across freeze and skip-matching."""
    export_sample = {
        k: str((field.get('sample') or {}).get(k) or '').strip()
        for k in ('group', 'mouse_id', 'section_id', 'field_id')
    }
    if org_mode == 'filename_order':
        base_group = export_sample['group'] or '按文件名顺序'
        base_mouse = export_sample['mouse_id']
        base_section = export_sample['section_id'] or '1'
        base_field = export_sample['field_id'] or str(ordered_index)
        cand_id = (base_group, base_mouse, base_section, base_field)
        if cand_id in identities and identities[cand_id] != field['path']:
            suffix = 2
            while (base_group, base_mouse, base_section, '%s_%d' % (base_field, suffix)) in identities:
                suffix += 1
            base_field = '%s_%d' % (base_field, suffix)
            cand_id = (base_group, base_mouse, base_section, base_field)
        identities[cand_id] = field['path']
        return {
            'group': base_group,
            'mouse_id': base_mouse,
            'section_id': base_section,
            'field_id': base_field,
        }
    identity = tuple(export_sample[k] for k in ('group', 'mouse_id', 'section_id', 'field_id'))
    if check_hierarchy_duplicate and identity in identities and identities[identity] != field['path']:
        raise ValueError('两个源文件使用相同组别/小鼠/脑片/视野编号，请先核对样本信息')
    identities[identity] = field['path']
    return export_sample


def freeze(skip_paths=None, output_dir=None, project_snapshot=None):
    with LOCK:
        s = copy.deepcopy(project_snapshot) if project_snapshot is not None else state()
    skip_set = {str(Path(p).resolve()) for p in (skip_paths or ())}
    skipped_completed = []
    import sample_registry
    cfg = sample_registry.configuration(s)
    org_mode = cfg.get('organization_mode', 'hierarchy')
    review=sample_registry.report(s)
    waiting=[{'id':f['id'],'image':f['name'],'path':f['path'],**f['sample'],'roi_count':len(f['rois']),'reasons':review[f['id']]['reasons']} for f in s['fields'] if review[f['id']]['needs_review']]
    alternatives=[{'id':f['id'],'image':f['name'],'path':f['path'],**f['sample'],'roi_count':len(f['rois']),'reasons':review[f['id']]['reasons']} for f in s['fields'] if review[f['id']]['source_alternative']]
    if not s['method'].get('confirmed'):
        raise ValueError('请先明确确认通道对应关系和参数方案')
    if org_mode == 'hierarchy':
        sample_keys = {}
        for f in s['fields']:
            if not review[f['id']]['eligible']:
                continue
            if f['status'] != 'selected' or not any(r['decision'] == 'keep' for r in f['rois']):
                continue
            key = tuple(f['sample'][k] for k in ('group', 'mouse_id', 'section_id', 'field_id'))
            if key in sample_keys and sample_keys[key] != f['path']:
                raise ValueError('多个原图使用了相同的组别/小鼠/脑片/视野编号，请核对：' + f['name'])
            sample_keys[key] = f['path']
    s['method'] = validate_method(s['method'], s['fields'])
    kept = []
    identities = {}
    ordered_fields = sorted(s['fields'], key=lambda f: sample_registry._nat_key(f.get('name', ''))) if org_mode == 'filename_order' else s['fields']
    for f_idx, f in enumerate(ordered_fields, start=1):
        if not review[f['id']]['eligible']:
            continue
        if f['status'] != 'selected' or not any(r['decision'] == 'keep' for r in f['rois']):
            continue
        if org_mode == 'hierarchy' and any(not v.strip() for v in f['sample'].values()):
            raise ValueError('请补齐样本信息：' + f['name'])
        export_sample = resolved_export_sample(f, org_mode, f_idx, identities, check_hierarchy_duplicate=(org_mode == 'hierarchy'))
        if str(Path(f['path']).resolve()) in skip_set:
            skipped_completed.append({'id': f['id'], 'image': f['name'], 'path': f['path']})
            continue
        if not f.get('source_sha256'):
            raise ValueError('请先打开此视野生成预览并核验原图：' + f['name'])
        unchanged(f, full=True)
        for r in f['rois']:
            if r['decision'] != 'keep':
                continue
            roi_api(r['roi'], f['size_xyz'])
            if not r.get('z_confirmed'):
                raise ValueError('ROI 的 Z 范围尚未明确确认')
            if s['z_policy']['mode'] == 'global' and r['roi'][4:6] != s['z_policy']['range']:
                raise ValueError('ROI 的 Z 范围与已确认的全局 Z 不一致，请检查选区：' + f['name'])
            if any(v['channel'] > len(f['channels']) for v in s['method']['roles'].values()):
                raise ValueError('通道配置超出此文件范围：' + f['name'])
            xy = r['roi']
            flags = []
            if xy[0] == 1 or xy[1] == f['size_xyz'][0] or xy[2] == 1 or xy[3] == f['size_xyz'][1]:
                flags.append('ROI 框到达 XY 采集边缘；目标是否截断需人工判断')
            if xy[4] == 1 or xy[5] == f['size_xyz'][2]:
                flags.append('ROI 范围含 Z 采集边界；不等于已证实目标接触边界')
            for other in f['rois']:
                if other['id'] == r['id'] or other['decision'] != 'keep':
                    continue
                b = other['roi']
                if all(max(xy[2*k], b[2*k]) <= min(xy[2*k+1], b[2*k+1]) for k in range(3)):
                    flags.append('与 %s 的三维框相交，未据此证明信号重复' % other['id'])
            kept.append({'key': f['id'] + '/' + r['id'], 'image': f['name'], 'path': f['path'],
                         **export_sample, 'candidate_id': r['id'], 'roi': r['roi'],
                         'source_sha256': f['source_sha256'], 'size_xyz': f['size_xyz'],
                         'spacing_xyz_um': f['spacing_xyz_um'], 'source_format': f['format'],
                         'roi_api_if_native_order': roi_api(r['roi'], f['size_xyz']),
                         'native_mapping_status': 'native_ims' if f['format'] == 'IMS' else 'conversion_required_and_axis_mapping_unverified',
                         'selection_method': 'manual_final_rectangle', 'review': copy.deepcopy(r), 'flags': flags})
    if not kept:
        if skipped_completed:
            raise ValueError('当前所选的 %d 个视野均已重构并完成数据输出，无需重复统计（如需合并生成全量表，请取消勾选“跳过已重构并出数的视野”）' % len(skipped_completed))
        raise ValueError('没有可统计的已纳入 ROI；'+('有 %d 个待核对视野，请先补正样本信息或指定重复文件的统计来源。'%len(waiting) if waiting else '请先框选 ROI。'))
    with LOCK:
        if project_snapshot is None and state()['revision'] != s['revision']:
            raise ValueError('REVISION_CONFLICT：冻结期间项目已更新，请刷新后重试')
        runid = time.strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:6]
        out = DATA / 'runs' / runid
        if output_dir:
            from engine.output_route import reserve
            out = reserve(output_dir, s['fields'])
        snapshot = copy.deepcopy(s)
        project_name = infer_project_name(s)
        digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
        manifest = {'schema': 'manual-roi-imaris-handoff-v1', 'created_at': now(), 'coordinate_system': COORDINATES,
                    'project_name': project_name, 'organization_mode': org_mode,
                    'statistical_unit': sample_registry.reporting_unit(kept),
                    'volume_aggregation': s['method']['volume_aggregation'],
                    'mask_scope': s['method']['mask_scope'],
                    'execution_status': 'not_submitted_to_imaris', 'snapshot_sha256': digest,
                    'method': s['method'], 'z_policy': s.get('z_policy'), 'approved': kept,
                    'skipped_completed': skipped_completed,
                    'sample_review_pending':waiting,
                    'sample_alternative_sources':alternatives,
                    'summary': {'roi_count': len(kept), 'field_count': len({r['path'] for r in kept}),
                                'skipped_completed_fields': len(skipped_completed),
                                'sample_review_pending_fields':len(waiting),'sample_review_pending_rois':sum(f['roi_count'] for f in waiting),
                                'alternative_source_fields':len(alternatives),
                                'unreviewed_fields': sum(f['status']=='unreviewed' for f in s['fields']),
                                'pending_rois': sum(r['decision']=='pending' for f in s['fields'] for r in f['rois'])},
                    'note': '选区交接文件；本版本未执行 Imaris 建面或体积统计。OIB 局部 Z 在转换映射核验前禁止提交。'}
        if output_dir:
            manifest['output_batch'] = str(out)
        atomic_json(out / 'project_snapshot.json', snapshot)
        atomic_json(out / 'manifest.json', manifest)
        atomic_json(out / '待核对未纳入视野.json',{'pending':waiting,'alternative_sources':alternatives})
        atomic_json(out / 'handoff_verified.json', {'coordinate_bounds_valid': True, 'source_hashes_match': True,
                                                    'method_confirmed': True, 'imaris_roi_match_verified': False,
                                                    'imaris_statistics_completed': False})
        return {'path': str(out), 'manifest': str(out / 'manifest.json'), 'summary': manifest['summary']}
