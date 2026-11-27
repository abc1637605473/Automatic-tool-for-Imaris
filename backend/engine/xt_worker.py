"""Python 3.7 ImarisXT worker. Native Unify is triggered only in a verified session."""
import argparse
import ctypes
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback
import uuid
from ctypes import wintypes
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


def click(session, point):
    u = ctypes.windll.user32
    u.SetProcessDPIAware()
    h = int(session['hwnd'])
    if not u.IsWindow(h) or u.IsIconic(h):
        raise RuntimeError('[E_WIN_MINIMIZED] Imaris 窗口不可用或已最小化，请保持主窗口展开可见')
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    if pid.value != session['pid']:
        raise RuntimeError('[E_WIN_PID_CHANGED] Imaris 窗口进程 PID 已变更，请重新核验会话')
    r = wintypes.RECT()
    u.GetClientRect(h, ctypes.byref(r))
    if [r.right, r.bottom] != session['client_size']:
        raise RuntimeError('[E_WIN_LAYOUT_CHANGED] Imaris 窗口尺寸已变更，请恢复窗口大小或重新校准')
    if u.GetDpiForWindow(h) != session['dpi']:
        raise RuntimeError('[E_WIN_DPI_CHANGED] 显示器 DPI 缩放已变更，请重新校准 Edit / Unify 按钮')
    x, y = point
    if not 0 <= x < r.right or not 0 <= y < r.bottom:
        raise ValueError('[E_WIN_POINT_OOB] 按钮点击坐标超出 Imaris 窗口客户区范围')
    lp = (y << 16) | x
    if not u.PostMessageW(h, 0x201, 1, lp) or not u.PostMessageW(h, 0x202, 0, lp):
        raise RuntimeError('[E_WIN_CLICK_FAILED] 向 Imaris 发送鼠标点击消息失败，请确认未以管理员身份单独启动 Imaris')


def _valid_xy_point(value):
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(type(v) is int for v in value)
    )


def _apply_checked_session(session, stdout_bytes):
    """Apply refreshed coordinates/window info from session_profile.py --check-only stdout."""
    text = (stdout_bytes or b'').decode('utf-8', 'replace').strip()
    if not text:
        return session
    try:
        parsed = json.loads(text)
    except ValueError:
        return session
    if not isinstance(parsed, dict):
        return session
    for pt_key in ('edit', 'unify', 'client_size'):
        val = parsed.get(pt_key)
        if _valid_xy_point(val):
            session[pt_key] = list(val)
    hwnd_val = parsed.get('hwnd')
    if type(hwnd_val) is int and hwnd_val:
        session['hwnd'] = hwnd_val
    return session


def unify(app, s, out, session, allow_preflight=False):
    pieces = s.GetNumberOfSurfaces()
    if pieces < 2:
        return pieces
    if not session.get('buttons_verified') and not allow_preflight:
        raise RuntimeError('[E_UNIFY_UNVERIFIED] 本次会话尚未验证 Edit / Unify 原生按钮')
    app.SetSurpassSelection(s)
    s.SetSelectedIndices(list(range(pieces)))
    if list(s.GetSelectedIndices()) != list(range(pieces)):
        raise RuntimeError('[E_UNIFY_SELECT] 无法在 Imaris 中全选 Surface 碎片')
    if (ROOT / 'runtime/native_profile/profile.json').exists():
        try:
            guard = subprocess.run(
                [CFG['python_modern'], '-B', '-X', 'utf8', str(ROOT / 'engine/session_profile.py'), str(session['pid']), '--check-only'],
                cwd=str(ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError('[E_UNIFY_GUARD_TIMEOUT] 点击前按钮实时校验超时（超过 30 秒），请检查 Imaris 窗口是否卡死或被遮挡')
        if guard.returncode:
            err_detail = ((guard.stdout or b'') + b'\n' + (guard.stderr or b'')).decode('utf-8', 'replace').strip()
            raise RuntimeError('[E_UNIFY_GUARD] 点击前按钮实时校验未通过：' + err_detail)
        _apply_checked_session(session, guard.stdout)
    current_file = app.GetCurrentFileName()
    click(session, session['edit'])
    time.sleep(0.25)
    click(session, session['unify'])
    heartbeat(out, 'UNIFY_CLICKED', surface=s.GetName(), pieces_before=pieces)
    end = time.time() + 45
    while time.time() < end:
        if app.GetCurrentFileName() != current_file:
            raise RuntimeError('[E_UNIFY_FILE_CHANGED] 执行 Unify 期间 Imaris 当前打开文件发生变化')
        if s.GetNumberOfSurfaces() == 1:
            time.sleep(0.25)
            event(
                out,
                'NATIVE_UNIFY_API_VERIFIED',
                surface=s.GetName(),
                pieces_before=pieces,
                objects_after=1,
                pid=session['pid'],
                hwnd=session['hwnd'],
            )
            s.SetSelectedIndices([])
            return pieces
        time.sleep(0.15)
    raise RuntimeError('[E_UNIFY_TIMEOUT] 原生 Unify 在 45 秒内未合并为 1 个对象（请勿遮挡 Imaris 面板或重新校准）：' + s.GetName())


def _norm_vol_unit(unit_text):
    return str(unit_text or '').strip().replace('\u00b3', '^3').replace('\u03bc', '\u00b5')


def measure(s, app=None):
    n = s.GetNumberOfSurfaces()
    if n > 1:
        raise ValueError('[E_UNIFY_INCOMPLETE] Unify 合并未完成，当前对象碎片数仍为 %d' % n)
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
    # Imaris may take a brief moment to recompute statistics right after Unify merges many pieces.
    for _ in range(25):
        st = s.GetStatisticsByName('Volume')
        norm_units = [_norm_vol_unit(u) for u in getattr(st, 'mUnits', [])]
        if len(st.mValues) == 1 and set(norm_units).issubset(valid_units):
            return {'objects': n, 'volume_um3': st.mValues[0], 'unit': st.mUnits[0] or 'um^3'}
        time.sleep(0.25)
    # Fallback: scan full statistics table in case GetStatisticsByName lagged or localized.
    all_st = s.GetStatistics()
    vol_vals = [v for name, v in zip(all_st.mNames, all_st.mValues) if name in ('Volume', '体积')]
    vol_units = [_norm_vol_unit(u) for name, u in zip(all_st.mNames, all_st.mUnits) if name in ('Volume', '体积')]
    if len(vol_vals) == 1 and set(vol_units).issubset(valid_units):
        return {'objects': n, 'volume_um3': vol_vals[0], 'unit': vol_units[0] or 'um^3'}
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
    app.SetSurpassSelection(s)
    s.SetSelectedIndices(list(range(s.GetNumberOfSurfaces())))
    return s


def mask(app, s, source, target, name, out=None):
    """Z-slice streaming mask to stay well within 8 GB RAM on lab PCs."""
    ds = app.GetDataSet()
    kind = str(ds.GetType())
    funcs = {'eTypeUInt8': ('Bytes', 'Bytes'), 'eTypeUInt16': ('Shorts', 'Shorts'), 'eTypeFloat': ('Floats', 'Floats')}
    if kind not in funcs:
        raise ValueError('[E_XT_PIXEL_TYPE] 不支持的图像像素位深类型：' + kind)
    get_type, set_type = funcs[kind]
    sx, sy, sz = dimensions(ds)
    has_obj = s.GetNumberOfSurfaces() > 0
    m = None
    try:
        if has_obj:
            time.sleep(0.05)
            ext = [getattr(ds, 'GetExtend' + b + a)() for b in ('Min', 'Max') for a in 'XYZ']
            m = s.GetMask(*(ext + [sx, sy, sz, 0]))
        get_sub = getattr(ds, 'GetDataSubVolumeAs1DArray' + get_type)
        set_sub = getattr(ds, 'SetDataSubVolumeAs1DArray' + set_type)
        zero_slice = bytes(sx * sy) if kind == 'eTypeUInt8' else [0] * (sx * sy)
        heartbeat(out, 'STAGE_MASK_START', name=name, slices=sz)
        for z in range(sz):
            if not has_obj:
                set_sub(zero_slice, 0, 0, z, target - 1, 0, sx, sy, 1)
                heartbeat(out, 'STAGE_MASK_SLICE', name=name, z=z + 1, slices=sz)
                continue
            raw_z = get_sub(0, 0, z, source - 1, 0, sx, sy, 1)
            mv_z = m.GetDataSubVolumeAs1DArrayBytes(0, 0, z, 0, 0, sx, sy, 1)
            vals_z = [v if (mv_z[i] if isinstance(mv_z[i], int) else ord(mv_z[i])) else 0 for i, v in enumerate(raw_z)]
            if kind == 'eTypeUInt8':
                vals_z = bytes((v if isinstance(v, int) else ord(v)) for v in vals_z)
            set_sub(vals_z, 0, 0, z, target - 1, 0, sx, sy, 1)
            heartbeat(out, 'STAGE_MASK_SLICE', name=name, z=z + 1, slices=sz)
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


def _build_calibration_scene(app):
    """Create a tiny 32x32x8 synthetic stack with 2 separated bright blocks."""
    factory = app.GetFactory()
    scene = factory.CreateDataContainer()
    scene.SetName('Calibration')
    ds = factory.CreateDataSet()
    sx, sy, sz = 32, 32, 8
    ds.Create(Imaris.tType.eTypeUInt16, sx, sy, sz, 1, 1)
    ds.SetExtendMinX(0.0)
    ds.SetExtendMaxX(float(sx))
    ds.SetExtendMinY(0.0)
    ds.SetExtendMaxY(float(sy))
    ds.SetExtendMinZ(0.0)
    ds.SetExtendMaxZ(float(sz))
    vol = [0] * (sx * sy * sz)
    for z in range(2, 6):
        for y in range(4, 10):
            for x in range(4, 10):
                vol[z * sx * sy + y * sx + x] = 3000
        for y in range(20, 26):
            for x in range(20, 26):
                vol[z * sx * sy + y * sx + x] = 3000
    ds.SetDataVolumeAs1DArrayShorts(vol, 0, 0)
    app.SetDataSet(ds)
    app.SetSurpassScene(scene)
    s = app.GetImageProcessing().DetectSurfaces(app.GetDataSet(), [[0, 0, 0, 0, sx - 1, sy - 1, sz - 1, 0]], 0, 0.2, 0, False, 1000.0, '')
    s.SetName('CAL_UNIFY_TEST')
    app.GetSurpassScene().AddChild(s, -1)
    pieces = s.GetNumberOfSurfaces()
    if pieces < 2:
        raise RuntimeError('[E_CAL_PIECES] 校准测试场景未生成多个 Surface 碎片（当前=%d）' % pieces)
    app.SetSurpassSelection(s)
    s.SetSelectedIndices(list(range(pieces)))
    return s, pieces


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['inspect', 'xt-check', 'cal-prepare', 'cal-test-unify', 'prepare', 'unify-preflight', 'run', 'release', 'quit'])
    parser.add_argument('--manifest')
    parser.add_argument('--app-id', type=int, default=0)
    parser.add_argument('--edit', nargs=2, type=int)
    parser.add_argument('--unify', nargs=2, type=int)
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
            app = None
            try:
                app = lib.GetApplication(args.app_id)
            except Exception:
                app = None
            if not app:
                print(json.dumps({'quit': False, 'reason': 'no_app'}, ensure_ascii=True), flush=True)
                return
            try:
                cur_ds = app.GetDataSet()
                cur_file = app.GetCurrentFileName() if hasattr(app, 'GetCurrentFileName') else ''
                already_idle = (
                    cur_ds is not None
                    and dimensions(cur_ds) == [2, 2, 2]
                    and bool(cur_file)
                    and Path(cur_file).name.startswith('batch_idle_')
                )
            except Exception:
                already_idle = False
            if not already_idle:
                try:
                    _reset_idle_scene(app, detach_file=True)
                except Exception:
                    pass
            try:
                app.Quit()
            except Exception:
                pass
            print(json.dumps({'quit': True}, ensure_ascii=True), flush=True)
            return

        app = bind_app(lib, args.app_id)
        if args.mode == 'xt-check':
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
            app.SetDataSet(ds)
            s = app.GetImageProcessing().DetectSurfaces(app.GetDataSet(), [[0, 0, 0, 0, 1, 1, 1, 0]], 0, 0.2, 0, False, 1000.0, '')
            if s is None:
                raise RuntimeError('[E_XT_LICENSE] DetectSurfaces 返回空值，请检查本机 ImarisXT 模块授权是否有效')
            _reset_idle_scene(app)
            print(json.dumps({'xt_ok': True, 'version': app.GetVersion()}, ensure_ascii=True), flush=True)
            return

        if args.mode == 'cal-prepare':
            s, pieces = _build_calibration_scene(app)
            print(json.dumps({'surface': s.GetName(), 'pieces': pieces}, ensure_ascii=True), flush=True)
            return

        if args.mode == 'cal-test-unify':
            session = json.loads((ROOT / 'runtime/native_session.json').read_text(encoding='utf-8'))
            if args.edit:
                session['edit'] = args.edit
            if args.unify:
                session['unify'] = args.unify
            s = find(app, 'CAL_UNIFY_TEST')
            if not s or s.GetNumberOfSurfaces() < 2:
                s, pieces = _build_calibration_scene(app)
            else:
                pieces = s.GetNumberOfSurfaces()
            app.SetSurpassSelection(s)
            s.SetSelectedIndices(list(range(pieces)))
            click(session, session['edit'])
            time.sleep(0.35)
            click(session, session['unify'])
            end = time.time() + 25
            while time.time() < end:
                if s.GetNumberOfSurfaces() == 1:
                    _reset_idle_scene(app)
                    print(json.dumps({'passed': True, 'pieces_before': pieces, 'objects_after': 1}, ensure_ascii=True), flush=True)
                    return
                time.sleep(0.15)
            raise RuntimeError('Unify 校准验证失败：点击后对象碎片数仍为 %d，请确认点击坐标是否准确' % s.GetNumberOfSurfaces())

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
        roles = manifest['method']['roles']
        smooth = manifest['method']['smooth_um']
        groups = {}
        for r in manifest['approved']:
            groups.setdefault(r['path'], []).append(r)

        if args.mode == 'prepare':
            rows = next(iter(groups.values()))
            fd = out / rows[0]['native_metadata']['id']
            fd.mkdir(exist_ok=True)
            previous = out / 'preflight.json'
            if previous.exists():
                old = json.loads(previous.read_text(encoding='utf-8'))
                if old['manifest_sha256'] == signature and Path(old['checkpoint']).exists():
                    open_data(app, old['checkpoint'], rows[0]['native_metadata'], len(rows[0]['native_metadata']['channels']) + 2 * len(rows))
                    s = find(app, old['surface'])
                    if s is None:
                        raise RuntimeError('[E_XT_SURFACE_MISSING] 预检断点文件中未找到预期 Surface 对象：' + str(old['surface']))
                    app.SetSurpassSelection(s)
                    s.SetSelectedIndices(list(range(s.GetNumberOfSurfaces())))
                    event(out, 'PREFLIGHT_REUSED', surface=s.GetName(), pieces=s.GetNumberOfSurfaces())
                    return
            initialize(app, rows, fd)
            r = rows[0]
            s = detect(app, prefix(r) + '_cell', roles['cell']['channel'], roles['cell']['threshold'], smooth, r['native_roi'])
            checkpoint = fd / ('native_preflight_' + uuid.uuid4().hex[:6] + '.ims')
            save(app, checkpoint)
            write(out / 'preflight.json', {'manifest_sha256': signature, 'checkpoint': str(checkpoint), 'field_path': r['path'], 'surface': s.GetName(), 'pieces': s.GetNumberOfSurfaces()})
            event(out, 'PREFLIGHT_READY', surface=s.GetName(), pieces=s.GetNumberOfSurfaces(), checkpoint=str(checkpoint))
            return

        session = json.loads((ROOT / 'runtime/native_session.json').read_text(encoding='utf-8'))
        if args.mode == 'unify-preflight':
            p = json.loads((out / 'preflight.json').read_text(encoding='utf-8'))
            s = find(app, p['surface'])
            if not s:
                raise ValueError('[E_CAL_MISSING_SURFACE] 缺少预检校准 Surface 对象')
            unify(app, s, out, session, True)
            preflight_measurement = measure(s, app)
            verified_checkpoint = out / ('pf_' + uuid.uuid4().hex[:6] + '.ims')
            save(app, verified_checkpoint)
            p['checkpoint'] = str(verified_checkpoint)
            p['native_unify_api_verified'] = True
            write(out / 'preflight.json', p)
            session['buttons_verified'] = True
            session['verified_at'] = datetime.datetime.utcnow().isoformat() + 'Z'
            write(ROOT / 'runtime/native_session.json', session)
            event(out, 'SESSION_UNIFY_VERIFIED', measurement=preflight_measurement)
            return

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
                preflight = out / 'preflight.json'
                p = json.loads(preflight.read_text(encoding='utf-8')) if preflight.exists() else None
                if p and p['field_path'] == source and p['manifest_sha256'] == signature:
                    expected_c = c + 2 * len(rows)
                    already_open = False
                    try:
                        cur_ds = app.GetDataSet()
                        cur_file = app.GetCurrentFileName() if hasattr(app, 'GetCurrentFileName') else ''
                        already_open = (
                            cur_ds is not None
                            and bool(cur_file)
                            and os.path.samefile(cur_file, p['checkpoint'])
                            and dimensions(cur_ds) == rows[0]['native_metadata']['size_xyz']
                            and cur_ds.GetSizeC() == expected_c
                        )
                    except Exception:
                        already_open = False
                    if not already_open:
                        open_data(app, p['checkpoint'], rows[0]['native_metadata'], expected_c)
                else:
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
                        pieces = unify(app, s, out, session)
                        heartbeat(out, 'STAGE_MEASURE', roi=r['candidate_id'], stage=stage)
                        value = measure(s, app)
                        value.update(source_channel=ch, threshold=threshold, smooth_um=smooth, pieces_before_unify=pieces)
                        stages[stage] = value
                        names[stage] = name
                        if stage == 'cell':
                            mask(app, s, roles['compartment']['channel'], c + 2 * k + 1, stem + '_CD68_in_cell', out=out)
                        if stage == 'compartment':
                            mask(app, s, roles['target']['channel'], c + 2 * k + 2, stem + '_target_in_compartment', out=out)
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
