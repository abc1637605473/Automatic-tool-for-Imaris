"""Monitor disk, cache and physical memory. Never delete files used by any process."""
import ctypes
import json
import os
import shutil
from ctypes import wintypes
from pathlib import Path

import core

GB = 1024 ** 3
DEFAULTS = {
    'min_system_free_gb': 3.0,
    'min_output_free_gb': 5.0,
    'min_available_ram_gb': 1.0,
    'max_cache_gb': 20.0,
    'max_imaris_ram_gb': 10.0,
    'recycle_imaris_ram_gb': 6.0,
    'recycle_min_available_ram_gb': 2.0,
    'recycle_every_n_fields': 15,
    'cleanup_intermediates': True,
}
LOW_RAM_DEFAULTS = {
    'min_system_free_gb': 2.0,
    'min_output_free_gb': 3.0,
    'min_available_ram_gb': 0.2,
    'max_cache_gb': 10.0,
    'max_imaris_ram_gb': 6.0,
    'recycle_imaris_ram_gb': 2.5,
    'recycle_min_available_ram_gb': 1.2,
    'recycle_every_n_fields': 8,
    'cleanup_intermediates': True,
}


class MEMORY(ctypes.Structure):
    _fields_ = [('length', wintypes.DWORD), ('load', wintypes.DWORD)] + [
        (n, ctypes.c_ulonglong)
        for n in (
            'total',
            'available',
            'page_total',
            'page_available',
            'virtual_total',
            'virtual_available',
            'extended',
        )
    ]


class COUNTERS(ctypes.Structure):
    _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
        (n, ctypes.c_size_t)
        for n in (
            'peak_working',
            'working',
            'peak_paged',
            'paged',
            'peak_nonpaged',
            'nonpaged',
            'pagefile',
            'peak_pagefile',
        )
    ]


def _total_ram_gb():
    try:
        m = MEMORY()
        m.length = ctypes.sizeof(m)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.total / GB
    except Exception:
        return 16.0


def default_policy():
    return dict(LOW_RAM_DEFAULTS if _total_ram_gb() <= 10.5 else DEFAULTS)


def policy():
    p = core.DATA / 'resource_policy.json'
    base = default_policy()
    saved = json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}
    return {**base, **saved}


def save_policy(values):
    p = {**policy(), **values}
    for k in DEFAULTS:
        if k == 'cleanup_intermediates':
            continue
        if type(p[k]) not in (float, int) or not 0.1 <= p[k] <= 100000:
            raise ValueError('[E_RESOURCE_LIMIT] 资源限额必须为有效正数：' + k)
    core.atomic_json(core.DATA / 'resource_policy.json', p)
    return p


def working_set(pid):
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.OpenProcess(0x410, False, pid)
    if not h:
        return 0
    try:
        c = COUNTERS()
        c.cb = ctypes.sizeof(c)
        fn = ctypes.windll.psapi.GetProcessMemoryInfo
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(COUNTERS), wintypes.DWORD]
        return c.working if fn(h, ctypes.byref(c), c.cb) else 0
    finally:
        k.CloseHandle(h)


class _FILETIME(ctypes.Structure):
    _fields_ = [('low', wintypes.DWORD), ('high', wintypes.DWORD)]


def current_imaris_pid():
    """Return tracked managed Imaris PID if its window is still valid, else None."""
    if os.name != 'nt':
        return None
    session = core.ROOT / 'runtime/native_session.json'
    if not session.exists():
        return None
    try:
        s = json.loads(session.read_text(encoding='utf-8'))
        if not isinstance(s, dict) or not s.get('pid') or not s.get('hwnd'):
            return None
        pid = int(s['pid'])
        actual = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(int(s['hwnd']), ctypes.byref(actual))
        if actual.value == pid and pid > 0:
            return pid
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def process_cpu_seconds(pid):
    """Return cumulative kernel+user CPU seconds for a Windows process, or None."""
    if os.name != 'nt' or not pid:
        return None
    try:
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k.OpenProcess(0x1000, False, int(pid))
        if not h:
            return None
        try:
            creation = _FILETIME()
            exit_t = _FILETIME()
            kernel = _FILETIME()
            user = _FILETIME()
            if not k.GetProcessTimes(h, ctypes.byref(creation), ctypes.byref(exit_t), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            k_ticks = (kernel.high << 32) | kernel.low
            u_ticks = (user.high << 32) | user.low
            return (k_ticks + u_ticks) * 1e-7
        finally:
            k.CloseHandle(h)
    except Exception:
        return None


def should_recycle(s, p, fields_since_recycle=0):
    """Return non-empty list of reasons when managed Imaris should gracefully restart between fields."""
    imaris_ram = float(s.get('imaris_ram_gb') or 0.0)
    if imaris_ram <= 0.1:
        return []
    base = default_policy()
    rec_ram = float(p.get('recycle_imaris_ram_gb', base['recycle_imaris_ram_gb']))
    rec_avail = float(p.get('recycle_min_available_ram_gb', base['recycle_min_available_ram_gb']))
    every_n = int(p.get('recycle_every_n_fields', base['recycle_every_n_fields']))
    reasons = []
    if imaris_ram >= rec_ram:
        reasons.append('Imaris 内存已达 %.2f GB（自动回收阈值 %.2f GB）' % (imaris_ram, rec_ram))
    avail_ram = float(s.get('available_ram_gb') or 0.0)
    if avail_ram <= rec_avail and imaris_ram >= min(1.5, rec_ram * 0.5):
        reasons.append('系统可用内存降至 %.2f GB（自动回收阈值 %.2f GB）' % (avail_ram, rec_avail))
    if every_n >= 1 and int(fields_since_recycle) >= every_n:
        reasons.append('已连续处理 %d 个视野（定期回收周期 %d）' % (int(fields_since_recycle), every_n))
    return reasons


def size_tree(path):
    total = 0
    for folder, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs if not Path(folder, d).is_symlink()]
        for name in files:
            try:
                total += Path(folder, name).stat().st_size
            except OSError:
                pass
    return total


def _system_drive_root():
    return os.environ.get('SystemDrive', 'C:').rstrip('\\/') + '\\'


def sample(full=False):
    m = MEMORY()
    m.length = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    record = {
        'at': core.now(),
        'system_disk_free_gb': shutil.disk_usage(_system_drive_root()).free / GB,
        'output_disk_free_gb': shutil.disk_usage(core.ROOT).free / GB,
        'available_ram_gb': m.available / GB,
        'total_ram_gb': m.total / GB,
        'imaris_ram_gb': 0.0,
    }
    session = core.ROOT / 'runtime/native_session.json'
    if session.exists():
        try:
            s = json.loads(session.read_text(encoding='utf-8'))
            if isinstance(s, dict) and 'hwnd' in s and 'pid' in s:
                actual = wintypes.DWORD()
                ctypes.windll.user32.GetWindowThreadProcessId(int(s['hwnd']), ctypes.byref(actual))
                if actual.value == int(s['pid']):
                    record['imaris_ram_gb'] = working_set(int(s['pid'])) / GB
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if full:
        cache_roots = [
            core.ROOT / 'runtime/cache',
            core.ROOT / 'runtime/temp',
            core.ROOT / 'inputs',
            core.DATA / 'converted_sources',
        ]
        record['cache_gb'] = sum(size_tree(p) for p in cache_roots) / GB
        for pattern in ('**/imported_*.ims', '**/native_preflight_*.ims', '**/pf_*.ims'):
            for p in (core.DATA / 'runs').glob(pattern):
                try:
                    record['cache_gb'] += p.stat().st_size / GB
                except OSError:
                    pass
        temp = Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData/Local'))) / 'Temp'
        files = list(temp.glob('ImarisDataCache64-*')) if temp.is_dir() else []
        temp_bytes = 0
        temp_count = 0
        for p in files:
            try:
                if p.is_file():
                    temp_bytes += p.stat().st_size
                    temp_count += 1
            except OSError:
                continue
        record['system_temp_imaris_files'] = temp_count
        record['system_temp_imaris_gb'] = temp_bytes / GB
    return record


def violations(s, p):
    checks = [
        ('system_disk_free_gb', 'min_system_free_gb', '系统盘剩余空间'),
        ('output_disk_free_gb', 'min_output_free_gb', '项目盘剩余空间'),
        ('available_ram_gb', 'min_available_ram_gb', '可用运行内存'),
    ]
    messages = [label + '低于设定下限' for key, limit, label in checks if s[key] < p[limit]]
    if s['imaris_ram_gb'] > p['max_imaris_ram_gb']:
        messages.append('Imaris 运行内存超过设定上限')
    if s.get('cache_gb', 0) > p['max_cache_gb']:
        messages.append('项目缓存超过设定上限')
    return messages


def append_log(folder, record):
    with (Path(folder) / 'resources.jsonl').open('a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False) + '\n')


def exclusive_available(path):
    k = ctypes.windll.kernel32
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    if h == wintypes.HANDLE(-1).value:
        return False
    k.CloseHandle(h)
    return True


def cleanup(job_dir, source_hash, released, enabled=None, batch_folder=None):
    if enabled is None:
        enabled = policy()['cleanup_intermediates']
    if not released or not enabled:
        return {'removed': [], 'bytes': 0}
    root = Path(job_dir).resolve()
    if batch_folder:
        from engine.output_route import checked
        allowed_roots = (checked(batch_folder),)
        if root.parent != allowed_roots[0] / 'field_jobs':
            raise ValueError('[E_CLEANUP_PATH] 清理路径与指定批次不符')
    else:
        allowed_roots = (core.ROOT.resolve(), core.DATA.resolve())
    verified_files = list(root.glob('*/field_verified.json'))
    if not any(a in root.parents for a in allowed_roots) or not verified_files:
        raise ValueError('[E_CLEANUP_UNVERIFIED] 仅允许清理工具目录内已通过核验的任务中间文件')
    keep_finals = set()
    for vf in verified_files:
        try:
            rec = json.loads(vf.read_text(encoding='utf-8'))
            if isinstance(rec, dict) and isinstance(rec.get('final_ims'), str) and rec['final_ims']:
                keep_finals.add(Path(rec['final_ims']).resolve())
        except (OSError, ValueError, TypeError):
            pass
    candidates = (
        list(root.glob('*/imported_*.ims'))
        + list(root.glob('*/native_preflight_*.ims'))
        + list(root.glob('*/failure_checkpoint_*.ims'))
        + list(root.glob('failure_checkpoint_*.ims'))
        + list(root.glob('pf_*.ims'))
    )
    if keep_finals:
        for res_ims in root.glob('*/*_result_*.ims'):
            try:
                if res_ims.resolve() not in keep_finals:
                    candidates.append(res_ims)
            except OSError:
                pass
    for base in allowed_roots:
        for ext in ('.oib', '.nd2'):
            staged = base / 'inputs' / (source_hash[:20] + ext)
            if staged.exists():
                candidates.append(staged)
    conv_roots = [(base / 'converted_sources').resolve() for base in allowed_roots]
    converted_candidates = set()
    job_man = root / 'execution_manifest.json'
    if job_man.is_file():
        try:
            jm = json.loads(job_man.read_text(encoding='utf-8'))
            for row in (jm.get('approved') or ()):
                if not isinstance(row, dict):
                    continue
                cs = row.get('converted_source')
                if not cs or not isinstance(cs, str):
                    continue
                try:
                    cp = Path(cs).resolve()
                except OSError:
                    continue
                if any(cr in cp.parents for cr in conv_roots):
                    candidates.append(cp)
                    converted_candidates.add(cp)
        except (OSError, ValueError, TypeError):
            pass
    removed = []
    count = 0
    seen = set()
    unlinked_conv_dirs = set()
    for p in candidates:
        p = p.resolve()
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        if not any(a in p.parents for a in allowed_roots) or not p.is_file() or not exclusive_available(p):
            continue
        size = p.stat().st_size
        p.unlink()
        count += size
        removed.append(str(p))
        if p in converted_candidates and any(cr == p.parent.parent for cr in conv_roots):
            unlinked_conv_dirs.add(p.parent)
    for conv_sub in unlinked_conv_dirs:
        if not conv_sub.is_dir():
            continue
        for meta_name in ('verified.json', 'converter_arguments.json', 'wrapper_arguments.json', 'converter.log'):
            mp = conv_sub / meta_name
            try:
                if mp.is_file() and not mp.is_symlink() and exclusive_available(mp):
                    mp.unlink()
            except OSError:
                pass
        try:
            if not any(conv_sub.iterdir()):
                conv_sub.rmdir()
        except OSError:
            pass
    return {'removed': removed, 'bytes': count}
