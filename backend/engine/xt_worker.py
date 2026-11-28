"""Python 3.7 ImarisXT worker (fragment-sum volume aggregation, ROI-scoped masking)."""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import time
import traceback
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from engine import local_env
from engine.native_paths import native
from engine.output_route import worker_path

CFG = local_env.load_config(persist=False)
for key in ('TEMP', 'TMP'):
    os.environ[key] = native(CFG['temp'])
if not local_env.is_valid_imaris_install(CFG.get('imaris_install')):
    raise RuntimeError('[E_IMARIS_PATH] 未配置有效的 Imaris 10.1 安装目录，请先在统计页面设置 Imaris 路径')
os.environ['PATH'] = CFG['imaris_install'] + os.pathsep + os.environ.get('PATH', '')
_DEPS37 = ROOT / 'runtime' / 'deps37'
if _DEPS37.is_dir() and str(_DEPS37) not in sys.path:
    sys.path.insert(0, str(_DEPS37))
try:
    import numpy as np
except ImportError:
    np = None
sys.path.insert(0, str(Path(CFG['imaris_install']) / 'XT' / 'python3'))
sys.path.insert(0, str(Path(CFG['imaris_install']) / 'XT' / 'python3' / 'private'))
import ImarisLib
import Imaris


def write(path, value):
    p = Path(path).resolve()
    if not local_env.is_within_roots(p) and not worker_path(p):
        raise ValueError('[E_XT_OUTSIDE_ROOT] 输出路径超出工具目录及用户数据目录安全边界')
    local_env.atomic_write_json(p, value)


def heartbeat(out, kind, **values):
    if out is None:
        return
    row = {'utc': datetime.datetime.utcnow().isoformat() + 'Z', 'event': kind, **values}
    write(Path(out) / 'progress.json', row)


def event(out, kind, **values):
    row = {'utc': datetime.datetime.utcnow().isoformat() + 'Z', 'event': kind, **values}
    with (out / 'events.jsonl').open('a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
    write(out / 'progress.json', row)
    print(kind, json.dumps(values, ensure_ascii=True), flush=True)


def surfaces(app):
    fac = app.GetFactory()

    def walk(container):
        for i in range(container.GetNumberOfChildren()):
            node = container.GetChild(i)
            s = fac.ToSurfaces(node)
            if s:
                yield s
            else:
                child = fac.ToDataContainer(node)
                if child:
                    for x in walk(child):
                        yield x

    return list(walk(app.GetSurpassScene()))


def find(app, name):
    rows = [s for s in surfaces(app) if s.GetName() == name]
    if len(rows) > 1:
        raise ValueError('[E_XT_DUP_SURFACE] Imaris 场景中存在重复命名的 Surface：' + name)
    return rows[0] if rows else None


def dimensions(ds):
    return [ds.GetSizeX(), ds.GetSizeY(), ds.GetSizeZ()]


def roi_api(r):
    return [[r[0] - 1, r[2] - 1, r[4] - 1, 0, r[1] - 1, r[3] - 1, r[5] - 1, 0]]


def save(app, path):
    path = Path(path)
    if path.exists():
        raise ValueError('[E_XT_IMS_EXISTS] 目标 IMS 文件已存在，拒绝覆盖：' + str(path))
    app.FileSave(native(path), '')
    end = time.time() + 180
    while time.time() < end:
        if path.exists() and path.stat().st_size > 1000 and os.path.samefile(app.GetCurrentFileName(), str(path)):
            return
        time.sleep(0.3)
    raise TimeoutError('[E_XT_SAVE_TIMEOUT] Imaris 保存 IMS 超时（>180秒）：' + str(path))


def open_data(app, path, metadata, expected_channels):
    target = native(path)
    last_exc = None
    for attempt in range(3):
        try:
            app.FileOpen(target, '')
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            time.sleep(1.0)
    if last_exc is not None:
        raise last_exc
    end = time.time() + 120
    while time.time() < end:
        ds = app.GetDataSet()
        if (
            ds
            and app.GetCurrentFileName()
            and os.path.samefile(app.GetCurrentFileName(), str(path))
            and dimensions(ds) == metadata['size_xyz']
            and ds.GetSizeC() == expected_channels
            and ds.GetSizeT() == 1
        ):
            return ds
        time.sleep(0.3)
    raise TimeoutError('[E_XT_OPEN_TIMEOUT] Imaris 打开图像超时或尺寸/通道不匹配：' + str(path))


def bind_app(lib, app_id):
    app = lib.GetApplication(app_id)
    if not app:
        raise RuntimeError('[E_XT_NO_APP] 未连接到 Imaris 主程序（app_id=%s），请确认 Imaris 已打开且 4029 端口正常' % app_id)
    if '10.1.' not in app.GetVersion():
        raise RuntimeError('[E_XT_VERSION] 当前仅支持已验证的 Imaris 10.1（实际版本：%s）' % app.GetVersion())
    return app


def _detach_idle_file(app):
    idle_dir = ROOT / 'runtime' / 'temp'
    idle_dir.mkdir(parents=True, exist_ok=True)
    idle_path = idle_dir / ('batch_idle_' + uuid.uuid4().hex[:6] + '.ims')
    app.FileSave(native(idle_path), '')
    end = time.time() + 15
    while time.time() < end:
        if idle_path.exists() and idle_path.stat().st_size > 1000:
            if not hasattr(app, 'GetCurrentFileName'):
                break
            cur = app.GetCurrentFileName()
            if cur:
                try:
                    if os.path.samefile(cur, str(idle_path)):
                        break
                except OSError:
                    pass
        time.sleep(0.2)
    else:
        raise RuntimeError('[E_XT_RELEASE_FAILED] 无法将 Imaris 当前活动文件切换至临时空闲文件，已阻止继续释放')
    idle_resolved = idle_path.resolve()
    for old in idle_dir.glob('batch_idle_*.ims'):
        try:
            if old.resolve() != idle_resolved:
                old.unlink()
        except OSError:
            pass
    return str(idle_path)


def _reset_idle_scene(app, detach_file=False):
    factory = app.GetFactory()
    small = factory.CreateDataSet()
    small.Create(Imaris.tType.eTypeUInt16, 2, 2, 2, 1, 1)
    small.SetExtendMinX(0.0)
    small.SetExtendMaxX(2.0)
    small.SetExtendMinY(0.0)
    small.SetExtendMaxY(2.0)
    small.SetExtendMinZ(0.0)
    small.SetExtendMaxZ(2.0)
    small.SetDataVolumeAs1DArrayShorts([0, 0, 0, 0, 0, 0, 0, 0], 0, 0)
    app.SetDataSet(small)
    empty = factory.CreateDataContainer()
    empty.SetName('Batch idle')
    app.SetSurpassScene(empty)
    if detach_file or hasattr(app, 'FileSave'):
        return _detach_idle_file(app)
    return None


def _xt_check_scene_is_safe(app):
    current = app.GetCurrentFileName()
    ds = app.GetDataSet()
    scene = app.GetSurpassScene()
    if scene is not None and scene.GetNumberOfChildren() != 0:
        return False
    if not current:
        return ds is None or not all(dimensions(ds))
    idle_dir = (ROOT / 'runtime' / 'temp').resolve()
    current_path = Path(current).resolve()
    return (
        current_path.parent == idle_dir and current_path.name.startswith('batch_idle_')
        and current_path.suffix.lower() == '.ims' and current_path.is_file()
        and ds is not None and dimensions(ds) == [2, 2, 2]
        and ds.GetSizeC() == ds.GetSizeT() == 1 and str(ds.GetType()) == 'eTypeUInt16'
        and list(ds.GetDataVolumeAs1DArrayShorts(0, 0)) == [0] * 8
    )


def _norm_vol_unit(unit_text):
    return str(unit_text or '').strip().replace('\u00b3', '^3').replace('\u03bc', '\u00b5')


def measure(s, app=None):
    n = int(s.GetNumberOfSurfaces())
    if n == 0:
        return {'objects': 0, 'volume_um3': 0.0, 'unit': 'um^3'}
    ds_unit = ''
    if app is not None:
        try:
            ds_unit = str(app.GetDataSet().GetUnit() or '').strip().replace('\u03bc', '\u00b5')
        except Exception:
            ds_unit = ''
    if ds_unit not in ('um', '\u00b5m', ''):
        raise ValueError('[E_XT_UNIT] 图像空间标定单位非微米（um），实际为：%r' % (ds_unit,))
    valid_units = {'um^3', '\u00b5m^3', ''}
    st = None
    norm_units = []
    for _ in range(25):
        st = s.GetStatisticsByName('Volume')
        vals = list(getattr(st, 'mValues', []) or [])
        units = list(getattr(st, 'mUnits', []) or [])
        norm_units = [_norm_vol_unit(u) for u in units]
        if len(vals) == n and set(norm_units).issubset(valid_units):
            return {'objects': n, 'volume_um3': float(sum(vals)), 'unit': (units[0] if units else 'um^3') or 'um^3'}
        time.sleep(0.25)
    # Fallback: scan full statistics table in case GetStatisticsByName lagged or localized.
    all_st = s.GetStatistics()
    vol_vals = [v for name, v in zip(all_st.mNames, all_st.mValues) if name in ('Volume', '体积')]
    vol_units_raw = [u for name, u in zip(all_st.mNames, all_st.mUnits) if name in ('Volume', '体积')]
    vol_units = [_norm_vol_unit(u) for u in vol_units_raw]
    if len(vol_vals) == n and set(vol_units).issubset(valid_units):
        return {'objects': n, 'volume_um3': float(sum(vol_vals)), 'unit': (vol_units_raw[0] if vol_units_raw else 'um^3') or 'um^3'}
    avail = sorted(set(getattr(all_st, 'mNames', [])))[:20]
    raise ValueError(
        '[E_XT_VOLUME_STATS] 读取原生 Volume 体积统计异常（对象数=%s，返回值数量=%s，单位=%s，兜底数量=%s，图像单位=%r，可用统计项=%s）'
        % (n, len(st.mValues) if st else -1, list(getattr(st, 'mUnits', [])), len(vol_vals), ds_unit, avail)
    )


def detect(app, name, channel, threshold, smooth, roi):
    s = find(app, name)
    if s:
        return s
    s = app.GetImageProcessing().DetectSurfaces(app.GetDataSet(), roi_api(roi), channel - 1, smooth, 0, False, threshold, '')
    s.SetName(name)
    app.GetSurpassScene().AddChild(s, -1)
    return s


def _as_bytes(seq):
    if isinstance(seq, (bytes, bytearray)):
        return seq
    if isinstance(seq, str):
        return seq.encode('latin-1')
    return bytes((v if isinstance(v, int) else ord(v)) for v in seq)


def _apply_mask_slice(raw_z, mv_z, kind):
    if np is not None:
        mv_arr = np.frombuffer(_as_bytes(mv_z), dtype=np.uint8)
        if kind == 'eTypeUInt8':
            raw_arr = np.frombuffer(_as_bytes(raw_z), dtype=np.uint8)
            return np.where(mv_arr != 0, raw_arr, 0).astype(np.uint8, copy=False).tobytes()
        if kind == 'eTypeUInt16':
            # ImarisXT represents UInt16 voxel bits as signed Ice shorts on the wire.
            raw_arr = np.asarray(raw_z, dtype=np.int16)
            return np.where(mv_arr != 0, raw_arr, 0).tolist()
        if kind == 'eTypeFloat':
            raw_arr = np.asarray(raw_z, dtype=np.float32)
            return np.where(mv_arr != 0, raw_arr, 0.0).tolist()
    mv_bytes = _as_bytes(mv_z)
    if kind == 'eTypeUInt8':
        raw_bytes = _as_bytes(raw_z)
        return bytes(rv if mb else 0 for rv, mb in zip(raw_bytes, mv_bytes))
    return [v if mb else 0 for v, mb in zip(raw_z, mv_bytes)]


def mask(app, s, source, target, name, out=None, roi=None):
    """Z-slice streaming mask (ROI-scoped when roi is provided, vectorized with NumPy when available)."""
    ds = app.GetDataSet()
    kind = str(ds.GetType())
    funcs = {'eTypeUInt8': ('Bytes', 'Bytes'), 'eTypeUInt16': ('Shorts', 'Shorts'), 'eTypeFloat': ('Floats', 'Floats')}
    if kind not in funcs:
        raise ValueError('[E_XT_PIXEL_TYPE] 不支持的图像像素位深类型：' + kind)
    get_type, set_type = funcs[kind]
    sx, sy, sz = dimensions(ds)
    has_obj = s.GetNumberOfSurfaces() > 0

    use_roi = False
    if isinstance(roi, (list, tuple)) and len(roi) == 6:
        x0, x1, y0, y1, z0, z1 = [int(v) for v in roi]
        if 1 <= x0 <= x1 <= sx and 1 <= y0 <= y1 <= sy and 1 <= z0 <= z1 <= sz:
            use_roi = True

    if use_roi:
        ox, oy, oz = x0 - 1, y0 - 1, z0 - 1
        nx, ny, nz = x1 - x0 + 1, y1 - y0 + 1, z1 - z0 + 1
    else:
        ox, oy, oz = 0, 0, 0
        nx, ny, nz = sx, sy, sz

    m = None
    try:
        if has_obj:
            time.sleep(0.05)
            ext_min_x, ext_max_x = ds.GetExtendMinX(), ds.GetExtendMaxX()
            ext_min_y, ext_max_y = ds.GetExtendMinY(), ds.GetExtendMaxY()
            ext_min_z, ext_max_z = ds.GetExtendMinZ(), ds.GetExtendMaxZ()
            if use_roi:
                vx = (ext_max_x - ext_min_x) / float(sx)
                vy = (ext_max_y - ext_min_y) / float(sy)
                vz = (ext_max_z - ext_min_z) / float(sz)
                box = [
                    ext_min_x + ox * vx,
                    ext_min_y + oy * vy,
                    ext_min_z + oz * vz,
                    ext_min_x + x1 * vx,
                    ext_min_y + y1 * vy,
                    ext_min_z + z1 * vz,
                ]
            else:
                box = [ext_min_x, ext_min_y, ext_min_z, ext_max_x, ext_max_y, ext_max_z]
            m = s.GetMask(*(box + [nx, ny, nz, 0]))
        get_sub = getattr(ds, 'GetDataSubVolumeAs1DArray' + get_type)
        set_sub = getattr(ds, 'SetDataSubVolumeAs1DArray' + set_type)
        zero_slice = bytes(nx * ny) if kind == 'eTypeUInt8' else ([0.0] * (nx * ny) if kind == 'eTypeFloat' else [0] * (nx * ny))
        heartbeat(out, 'STAGE_MASK_START', name=name, slices=nz)
        for z_rel in range(nz):
            z_abs = oz + z_rel
            if not has_obj:
                set_sub(zero_slice, ox, oy, z_abs, target - 1, 0, nx, ny, 1)
                heartbeat(out, 'STAGE_MASK_SLICE', name=name, z=z_rel + 1, slices=nz)
                continue
            raw_z = get_sub(ox, oy, z_abs, source - 1, 0, nx, ny, 1)
            mv_z = m.GetDataSubVolumeAs1DArrayBytes(0, 0, z_rel, 0, 0, nx, ny, 1)
            vals_z = _apply_mask_slice(raw_z, mv_z, kind)
            set_sub(vals_z, ox, oy, z_abs, target - 1, 0, nx, ny, 1)
            heartbeat(out, 'STAGE_MASK_SLICE', name=name, z=z_rel + 1, slices=nz)
    finally:
        m = None
    ds.SetChannelName(target - 1, name)
    app.SetChannelVisibility(target - 1, False)


def prefix(row):
    return 'MR_' + row['candidate_id']


def initialize(app, rows, fd, out=None):
    row = rows[0]
    metadata = row['native_metadata']
    c = len(metadata['channels'])
    heartbeat(out, 'FIELD_OPENING', source=row['converted_source'])
    open_data(app, row['converted_source'], metadata, c)
    save(app, fd / ('imported_' + uuid.uuid4().hex[:6] + '.ims'))
    ds = app.GetDataSet()
    clone = ds.Clone()
    clone.SetSizeC(c + 2 * len(rows))
    app.SetDataSet(clone)
    ds = app.GetDataSet()
    for k, r in enumerate(rows):
        ds.SetChannelName(c + 2 * k, prefix(r) + '_CD68_in_cell')
        ds.SetChannelName(c + 2 * k + 1, prefix(r) + '_target_in_compartment')
    heartbeat(out, 'FIELD_INITIALIZED', channels=c + 2 * len(rows))
    ds = None
    clone = None
    return c


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['inspect', 'xt-check', 'run', 'release', 'quit'])
    parser.add_argument('--manifest')
    parser.add_argument('--idle-file')
    parser.add_argument('--app-id', type=int, default=0)
    args = parser.parse_args()
    lock = None
    if args.mode != 'inspect':
        import msvcrt
        lock_path = ROOT / 'runtime' / 'imaris_operation.lock'
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock = lock_path.open('a+b')
        if lock.tell() == 0:
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError('[E_XT_LOCKED] 已有另一个 Imaris 统计任务正在运行，请等待其结束')
    lib = ImarisLib.ImarisLib()
    try:
        if args.mode == 'inspect':
            srv = lib.GetServer()
            if not srv:
                print('[]', flush=True)
                return
            items = []
            for i in range(srv.GetNumberOfObjects()):
                try:
                    ident = srv.GetObjectID(i)
                    a = lib.GetApplication(ident)
                    if not a:
                        continue
                    ds = a.GetDataSet()
                    items.append({'app_id': ident, 'version': a.GetVersion(), 'file': a.GetCurrentFileName(), 'size_xyz': dimensions(ds) if ds else None})
                except Exception:
                    continue
            print(json.dumps(items, ensure_ascii=True), flush=True)
            return

        if args.mode == 'quit':
            app = lib.GetApplication(args.app_id)
            expected = Path(args.idle_file).resolve() if args.idle_file else None
            idle_root = (ROOT / 'runtime' / 'temp').resolve()
            current = app.GetCurrentFileName() if app else ''
            ds = app.GetDataSet() if app else None
            if (expected is None or expected.parent != idle_root or not expected.name.startswith('batch_idle_')
                    or not current or ds is None or dimensions(ds) != [2, 2, 2]
                    or not os.path.samefile(current, str(expected))):
                raise ValueError('[E_XT_QUIT_UNSAFE] 当前不是已确认的批次空闲场景，拒绝退出')
            app.Quit()
            return

        app = bind_app(lib, args.app_id)
        if args.mode == 'xt-check':
            if not _xt_check_scene_is_safe(app):
                raise RuntimeError('[E_XT_CHECK_ACTIVE_SCENE] 请保存并关闭当前场景，再运行 ImarisXT 建面自检')
            factory = app.GetFactory()
            ds = factory.CreateDataSet()
            ds.Create(Imaris.tType.eTypeUInt16, 2, 2, 2, 1, 1)
            ds.SetExtendMinX(0.0)
            ds.SetExtendMaxX(2.0)
            ds.SetExtendMinY(0.0)
            ds.SetExtendMaxY(2.0)
            ds.SetExtendMinZ(0.0)
            ds.SetExtendMaxZ(2.0)
            ds.SetDataVolumeAs1DArrayShorts([0, 0, 0, 0, 0, 0, 0, 2500], 0, 0)
            try:
                app.SetDataSet(ds)
                s = app.GetImageProcessing().DetectSurfaces(app.GetDataSet(), [[0, 0, 0, 0, 1, 1, 1, 0]], 0, 0.2, 0, False, 1000.0, '')
                if s is None:
                    raise RuntimeError('[E_XT_LICENSE] DetectSurfaces 返回空值，请检查本机 ImarisXT 模块授权是否有效')
            finally:
                _reset_idle_scene(app)
            print(json.dumps({'xt_ok': True, 'version': app.GetVersion()}, ensure_ascii=True), flush=True)
            return

        path = Path(args.manifest).resolve()
        manifest = json.loads(path.read_text(encoding='utf-8'))
        out = path.parent
        if not local_env.is_within_roots(out) and not worker_path(out):
            raise ValueError('[E_XT_RUN_OUTSIDE] 运行目录超出工具安全范围')
        if args.mode == 'release':
            pending = list(out.glob('*/field_pending_verification.json'))
            finals = [json.loads(p.read_text(encoding='utf-8'))['final_ims'] for p in pending]
            active = app.GetCurrentFileName()
            if not active or not any(os.path.samefile(active, f) for f in finals):
                raise ValueError('[E_XT_RELEASE_MISMATCH] 拒绝释放未保存或非当前任务的数据集')
            idle_file = _reset_idle_scene(app, detach_file=True)
            if dimensions(app.GetDataSet()) != [2, 2, 2]:
                raise RuntimeError('[E_XT_RELEASE_FAILED] 无法确认 Imaris 已释放当前数据集')
            after_file = app.GetCurrentFileName()
            if after_file:
                try:
                    if os.path.samefile(after_file, active):
                        raise RuntimeError('[E_XT_RELEASE_FAILED] Imaris 当前活动路径仍指向已保存结果文件，拒绝确认释放')
                except OSError:
                    pass
            write(
                out / 'released.json',
                {
                    'dataset_released': True,
                    'saved_file': active,
                    'detached_to': after_file or idle_file,
                    'replacement_size_xyz': [2, 2, 2],
                },
            )
            event(out, 'DATASET_RELEASED', size_xyz=[2, 2, 2])
            return

        signature = hashlib.sha256(path.read_bytes()).hexdigest()
        method = manifest.get('method') or {}
        vol_agg = method.get('volume_aggregation') or manifest.get('volume_aggregation')
        mask_scope = method.get('mask_scope') or manifest.get('mask_scope')
        if vol_agg is not None and vol_agg != 'fragment_sum':
            raise ValueError('[E_XT_METHOD_MISMATCH] 当前工作进程仅支持 fragment_sum，不兼容执行清单：%r' % (vol_agg,))
        if mask_scope is not None and mask_scope != 'roi':
            raise ValueError('[E_XT_METHOD_MISMATCH] 当前工作进程仅支持 roi 局部掩膜，不兼容执行清单：%r' % (mask_scope,))
        roles = method['roles']
        smooth = method['smooth_um']
        groups = {}
        for r in manifest['approved']:
            groups.setdefault(r['path'], []).append(r)

        completed = []
        try:
            for source, rows in groups.items():
                fd = out / rows[0]['native_metadata']['id']
                fd.mkdir(exist_ok=True)
                verified = fd / 'field_verified.json'
                if verified.exists():
                    old = json.loads(verified.read_text(encoding='utf-8'))
                    if old.get('manifest_sha256') != signature:
                        raise ValueError('[E_XT_MANIFEST_MISMATCH] 已完成视野所属执行清单与当前批次不一致')
                    completed.extend(old['results'])
                    event(out, 'FIELD_REUSED', source=source)
                    continue
                c = len(rows[0]['native_metadata']['channels'])
                initialize(app, rows, fd, out=out)
                results = []
                for k, r in enumerate(rows):
                    stem = prefix(r)
                    roi = r['native_roi']
                    stages = {}
                    names = {}
                    pipeline = [
                        ('cell', roles['cell']['channel'], roles['cell']['threshold']),
                        ('compartment', c + 2 * k + 1, roles['compartment']['threshold']),
                        ('engulfed', c + 2 * k + 2, roles['target']['threshold']),
                        ('total', roles['target']['channel'], roles['target']['threshold']),
                    ]
                    for stage, ch, threshold in pipeline:
                        if (out / 'STOP_REQUESTED').exists():
                            raise InterruptedError('[E_SAFE_STOP] 已在安全检查点边界暂停执行')
                        name = stem + '_' + stage
                        heartbeat(out, 'STAGE_DETECT', roi=r['candidate_id'], stage=stage)
                        s = detect(app, name, ch, threshold, smooth, roi)
                        pieces = int(s.GetNumberOfSurfaces())
                        heartbeat(out, 'STAGE_MEASURE', roi=r['candidate_id'], stage=stage)
                        value = measure(s, app)
                        value.update(
                            source_channel=ch,
                            threshold=threshold,
                            smooth_um=smooth,
                            pieces_before_unify=pieces,
                            aggregation='fragment_sum',
                            mask_scope='roi',
                        )
                        stages[stage] = value
                        names[stage] = name
                        if stage == 'cell':
                            mask(app, s, roles['compartment']['channel'], c + 2 * k + 1, stem + '_CD68_in_cell', out=out, roi=roi)
                        if stage == 'compartment':
                            mask(app, s, roles['target']['channel'], c + 2 * k + 2, stem + '_target_in_compartment', out=out, roi=roi)
                        event(out, 'STAGE_MEASURED', source=source, roi=r['candidate_id'], stage=stage, **value)
                    num = stages['engulfed']['volume_um3']
                    den = stages['total']['volume_um3']
                    iba1_v = stages['cell']['volume_um3']
                    cd68_v = stages['compartment']['volume_um3']
                    results.append({
                        'row': r, 'names': names, 'stages': stages,
                        'engulfed_um3': num, 'total_um3': den,
                        'percent': num / den * 100 if den else None, 'valid': den > 0,
                        'cd68_um3': cd68_v, 'iba1_um3': iba1_v,
                        'cd68_iba1_ratio': (cd68_v / iba1_v) if iba1_v > 0 else None,
                    })
                    write(fd / 'provisional.json', results)
                for s in surfaces(app):
                    s.SetSelectedIndices([])
                for i in range(app.GetDataSet().GetSizeC()):
                    app.SetChannelVisibility(i, i in [roles['cell']['channel'] - 1, roles['target']['channel'] - 1])
                stem_safe = re.sub(r'[^A-Za-z0-9._-]+', '_', Path(rows[0].get('image', 'field')).stem).strip('._-')[:48] or 'field'
                final = fd / ('%s_result_%s.ims' % (stem_safe, uuid.uuid4().hex[:4]))
                heartbeat(out, 'FIELD_SAVING', final_ims=str(final))
                save(app, final)
                write(fd / 'field_pending_verification.json', {'manifest_sha256': signature, 'final_ims': str(final), 'results': results})
                completed.extend(results)
                event(out, 'FIELD_SAVED_FOR_VERIFICATION', source=source, final_ims=str(final))
            write(out / 'worker_completed.json', {'manifest_sha256': signature, 'roi_count': len(completed), 'field_count': len(groups)})
            event(out, 'WORKER_COMPLETE', roi_count=len(completed))
        except Exception as exc:
            event(out, 'FAILED', error=str(exc), traceback=traceback.format_exc())
            try:
                if not isinstance(exc, InterruptedError):
                    save(app, out / ('failure_checkpoint_' + uuid.uuid4().hex[:6] + '.ims'))
            except Exception:
                pass
            raise
    finally:
        lib.Disconnect()
        if lock:
            lock.close()


if __name__ == '__main__':
    main()
