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
    with core.LOCK:
        try:
            saved = core.read_project_json(p)
        except (FileNotFoundError, ValueError):
            saved = {}
    return {**base, **(saved if isinstance(saved, dict) else {})}


def save_policy(values):
    if not isinstance(values, dict) or values.keys() - DEFAULTS.keys():
        raise ValueError('[E_RESOURCE_LIMIT] 资源策略包含未知配置项')
    with core.LOCK:
        p = {**policy(), **values}
        for k in DEFAULTS:
            if k == 'cleanup_intermediates':
                valid = type(p[k]) is bool
            elif k == 'recycle_every_n_fields':
                valid = type(p[k]) is int and 0 <= p[k] <= 100000
            else:
                valid = type(p[k]) in (float, int) and 0.1 <= p[k] <= 100000
            if not valid:
                raise ValueError('[E_RESOURCE_LIMIT] 资源配置无效：' + k)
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
        'output_disk_free_gb': min(shutil.disk_usage(core.ROOT).free, shutil.disk_usage(core.DATA).free) / GB,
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


def safe_child(path, root):
    """Return a lexical child only when no part of its path redirects elsewhere."""
    path = Path(os.path.abspath(path))
    root = Path(os.path.abspath(root))
    if root not in path.parents:
        return None
    try:
        if path.resolve() != path:
            return None
        cursor = path
        while cursor != root.parent:
            try:
                info = cursor.lstat()
            except FileNotFoundError:
                pass
            else:
                if getattr(info, 'st_file_attributes', 0) & 0x400:
                    return None
            cursor = cursor.parent
    except (OSError, RuntimeError):
        return None
    return path


def field_result_references(job):
    """Read the result paths retained by the current field's checkpoints."""
    files = [job / 'final_verified.json', job / 'ims_publish_pending.json']
    files += list(job.glob('*/field_verified.json')) + list(job.glob('*/field_pending_verification.json'))
    return _recorded_final_paths(files)


def _recorded_final_paths(files):
    paths = set()
    for file in files:
        try:
            data = json.loads(file.read_text(encoding='utf-8'))
            entries = [data, *data.get('fields', ())]
            for entry in entries:
                for key in ('final_ims', 'retire'):
                    if entry.get(key):
                        paths.add(Path(entry[key]).resolve())
        except FileNotFoundError:
            continue
        except (OSError, ValueError, AttributeError, TypeError, RuntimeError):
            return None
    return paths


def other_batch_result_references(folder):
    """Preserve legacy results that an earlier implementation let batches share."""
    runs = core.DATA / 'runs'
    patterns = (
        '*/final_verified.json', '*/*/field_verified.json', '*/*/field_pending_verification.json',
        '*/field_jobs/*/final_verified.json', '*/field_jobs/*/*/field_verified.json',
        '*/field_jobs/*/*/field_pending_verification.json',
    )
    files = (p for pattern in patterns for p in runs.glob(pattern) if not p.is_relative_to(folder))
    return _recorded_final_paths(files)


def remove_scratch(path, root):
    path = safe_child(path, root)
    if path is None:
        return None
    try:
        if path.is_file() and exclusive_available(path):
            size = path.stat().st_size
            path.unlink()
            return size
    except OSError:
        pass
    return None


def _converted_in_use(job, base, path):
    if base != core.DATA.resolve():
        return False
    for manifest in (base / 'runs').glob('*/field_jobs/*/execution_manifest.json'):
        if manifest.parent == job:
            continue
        try:
            data = json.loads(manifest.read_text(encoding='utf-8'))
            for row in data['approved']:
                if row.get('converted_source') and Path(row['converted_source']).resolve() == path:
                    verified = manifest.parent / row['native_metadata']['id'] / 'field_verified.json'
                    if not verified.is_file():
                        return True
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            return True
    return False


def cleanup(job_dir, source_hash, released, enabled=None, batch_folder=None):
    if enabled is None:
        enabled = policy()['cleanup_intermediates']
    result = {'removed': [], 'bytes': 0}
    if not released or not enabled:
        return result
    root = Path(os.path.abspath(job_dir))
    if batch_folder:
        from engine.output_route import checked
        allowed_roots = (checked(batch_folder),)
        if root.parent != allowed_roots[0] / 'field_jobs':
            raise ValueError('[E_CLEANUP_PATH] 清理路径与指定批次不符')
    else:
        allowed_roots = (core.ROOT.resolve(), core.DATA.resolve())
    if (not any(safe_child(root, base) for base in allowed_roots)
            or not list(root.glob('*/field_verified.json'))):
        raise ValueError('[E_CLEANUP_UNVERIFIED] 仅允许清理工具目录内已通过核验的任务中间文件')

    candidates = {}
    for pattern in ('*/imported_*.ims', '*/native_preflight_*.ims', 'pf_*.ims'):
        candidates.update((p, root) for p in root.glob(pattern))
    keep_finals = field_result_references(root)
    if keep_finals:
        ims = {p for pattern in ('*/*_result_*.ims', '*/failure_checkpoint_*.ims', 'failure_checkpoint_*.ims')
               for p in root.glob(pattern) if p not in keep_finals}
        external = other_batch_result_references(root.parent.parent) if ims else set()
        if external is not None:
            candidates.update((p, root) for p in ims - external)
    for base in allowed_roots:
        for ext in ('.oib', '.nd2'):
            candidates[base / 'inputs' / (source_hash[:20] + ext)] = base / 'inputs'

    converted = set()
    originals = set()
    try:
        manifest = json.loads((root / 'execution_manifest.json').read_text(encoding='utf-8'))
        rows = manifest.get('approved', ())
        originals = {Path(row['path']).resolve() for row in rows if row.get('path')}
        for row in rows:
            path_value = row.get('converted_source')
            if not path_value or row.get('source_sha256', source_hash) != source_hash:
                continue
            for base in allowed_roots:
                conv_dir = base / 'converted_sources' / root.name
                path = safe_child(path_value, conv_dir)
                if (path is not None and path.parent == conv_dir and path.match('*_src_*.ims')
                        and path not in originals and not _converted_in_use(root, base, path)):
                    candidates[path] = conv_dir
                    converted.add(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        pass

    emptied = set()
    for path, boundary in candidates.items():
        if path in originals:
            continue
        size = remove_scratch(path, boundary)
        if size is None:
            continue
        result['bytes'] += size
        result['removed'].append(str(path))
        if path in converted:
            emptied.add(path.parent)

    for folder in emptied:
        try:
            if any(folder.glob('*.ims')):
                continue
            for name in ('verified.json', 'converter_arguments.json', 'wrapper_arguments.json', 'converter.log'):
                remove_scratch(folder / name, folder)
            folder.rmdir()
        except OSError:
            pass
    return result
