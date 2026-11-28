"""Local Imaris 10.1 environment diagnostics and XT verification (no UI clicking)."""
import ctypes
import json
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'engine'))
import core
import local_env
import native_paths
import resources

u = ctypes.windll.user32
if hasattr(u, 'SetProcessDPIAware'):
    u.SetProcessDPIAware()


def process_exe_name(pid):
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    k.QueryFullProcessImageNameW.restype = wintypes.BOOL
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name.lower()
        return ''
    finally:
        k.CloseHandle(h)


def binding(pid):
    windows = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def collect(hwnd, _param):
        actual = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(actual))
        title = ctypes.create_unicode_buffer(4096)
        u.GetWindowTextW(hwnd, title, len(title))
        rc = wintypes.RECT()
        u.GetClientRect(hwnd, ctypes.byref(rc))
        if actual.value == pid and u.IsWindowVisible(hwnd) and 'Imaris' in title.value and rc.right > 800 and rc.bottom > 500:
            windows.append({
                'hwnd': int(hwnd),
                'pid': pid,
                'title': title.value,
                'client_size': [rc.right, rc.bottom],
                'dpi': u.GetDpiForWindow(hwnd),
                'bound_at': core.now(),
            })
        return True

    u.EnumWindows(collect, 0)
    if not windows:
        raise RuntimeError('[E_WIN_NOT_FOUND] 未找到可见的 Imaris 主窗口（PID=%s），请展开 Imaris 主界面后重试' % pid)
    windows.sort(
        key=lambda w: ('imaris x64' in w['title'].lower(), w['client_size'][0] * w['client_size'][1]),
        reverse=True,
    )
    return windows[0]


def native_windows(restore_minimized=False):
    by_pid = {}
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def callback(h, param):
        if not u.IsWindowVisible(h):
            return True
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        t = ctypes.create_unicode_buffer(1024)
        u.GetWindowTextW(h, t, len(t))
        exe = process_exe_name(pid.value)
        is_imaris_proc = (exe == 'imaris.exe') if exe else ('Imaris x64' in t.value)
        if is_imaris_proc and 'Imaris' in t.value:
            if restore_minimized and u.IsIconic(h):
                u.ShowWindow(h, 9)  # SW_RESTORE
                time.sleep(0.3)
            r = wintypes.RECT()
            u.GetClientRect(h, ctypes.byref(r))
            if r.right > 800 and r.bottom > 500:
                cand = {'pid': pid.value, 'hwnd': int(h), 'title': t.value, 'client_size': [r.right, r.bottom]}
                prev = by_pid.get(pid.value)
                score = ('imaris x64' in t.value.lower(), r.right * r.bottom)
                if prev is None or score > ('imaris x64' in prev['title'].lower(), prev['client_size'][0] * prev['client_size'][1]):
                    by_pid[pid.value] = cand
        return True

    u.EnumWindows(callback, 0)
    return list(by_pid.values())


def _imaris_process_running():
    return subprocess.run(
        ['powershell.exe', '-NoProfile', '-Command', 'if (Get-Process -Name Imaris -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).returncode == 0


def ensure_managed_imaris(allow_existing_if_matching=True, require_window=True):
    native_paths.ensure_alias(allow_fallback=True)
    cfg = local_env.load_config(persist=True)
    local_env.check_xt_python(cfg)
    if not local_env.is_valid_imaris_install(cfg.get('imaris_install')):
        raise RuntimeError('未找到有效的 Imaris 10.1 安装目录，请先手动选择 Imaris 安装文件夹')
    windows = native_windows(restore_minimized=True)
    p = ROOT / 'runtime' / 'native_session.json'
    if len(windows) > 1:
        raise ValueError('检测到多个 Imaris.exe 实例窗口（PID：%s），请仅保留一个 Imaris 主程序后重试' % ', '.join(str(w['pid']) for w in windows))
    old = json.loads(p.read_text(encoding='utf-8')) if p.is_file() else {}
    imaris_running = _imaris_process_running()
    launched_fresh = False
    if not windows and not imaris_running:
        try:
            proc = subprocess.run(
                ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ROOT / 'Start-Imaris-Local.ps1')],
                cwd=str(ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError('[E_IMARIS_START_TIMEOUT] 启动受管 Imaris 超时（超过 60 秒），请检查 Imaris 安装与系统权限')
        if proc.returncode:
            raise RuntimeError(proc.stdout.decode('utf-8', 'replace'))
        launched_fresh = True
        for _ in range(80):
            windows = native_windows(restore_minimized=True)
            if windows:
                break
            time.sleep(0.25)
        time.sleep(1.0)
    if windows:
        if old.get('pid') != windows[0]['pid'] and not allow_existing_if_matching:
            raise ValueError('当前 Imaris 不是本工具管理的实例，请保存并关闭后由本工具重新启动')
        s = binding(windows[0]['pid'])
        core.atomic_json(p, s)
    elif require_window:
        if imaris_running:
            raise RuntimeError('检测到 Imaris 进程正在运行，但未找到主窗口（可能处于最小化、托盘或弹窗阻塞状态），请切到 Imaris 主界面后重试')
        raise RuntimeError('Imaris 主窗口未就绪')

    ready = False
    last_err = ''
    for _ in range(15):
        try:
            probe = subprocess.run(
                [cfg['python37'], '-B', '-X', 'utf8', str(ROOT / 'engine/xt_worker.py'), 'inspect'],
                cwd=str(ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=25,
            )
            out_txt = probe.stdout.decode('utf-8', 'replace').strip()
            try:
                ready = probe.returncode == 0 and any(x['app_id'] == 0 for x in json.loads(out_txt))
                if not ready and out_txt:
                    last_err = out_txt
            except (ValueError, TypeError):
                ready = False
                last_err = out_txt
        except subprocess.TimeoutExpired:
            ready = False
            last_err = 'xt_worker inspect 超时（可能 Imaris 当前弹出模态对话框或旧 ImarisServerIce 残留卡住，请关闭 Imaris 并重试）'
        if ready:
            break
        time.sleep(0.4)
    if not ready:
        ice_missing = not (Path(cfg['imaris_install']) / 'ImarisServerIce.exe').is_file()
        ice_hint = '\n注意：所选 Imaris 目录中未找到 ImarisServerIce.exe；若无法连接 4029 端口，请检查是否被杀毒软件隔离或安装不完整。' if ice_missing else ''
        detail = ('\n' + last_err) if last_err else ''
        raise RuntimeError('ImarisXT 连接未就绪（请确认 Imaris 已完全打开、无阻塞弹窗且 4029 端口正常）' + ice_hint + detail)
    if launched_fresh:
        time.sleep(1.5)
    return (windows[0]['pid'] if windows else None), cfg


def _run_xt_check_once():
    from analysis_manager import ensure_native_session

    ensure_native_session(None)
    session = json.loads((ROOT / 'runtime' / 'native_session.json').read_text(encoding='utf-8'))
    pid, cfg = session['pid'], local_env.load_config(persist=False)
    res = subprocess.run(
        [cfg['python37'], '-B', '-X', 'utf8', str(ROOT / 'engine/xt_worker.py'), 'xt-check'],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=35,
    )
    return pid, cfg, res


def run_xt_check():
    pid, cfg, res = _run_xt_check_once()
    out = res.stdout.decode('utf-8', 'replace').strip()
    transient_markers = ('ConnectionLostException', 'ConnectionRefusedException', 'E_XT_NO_APP')
    if res.returncode and any(marker in out for marker in transient_markers):
        time.sleep(0.8)
        if not _imaris_process_running():
            pid, cfg, res = _run_xt_check_once()
            out = res.stdout.decode('utf-8', 'replace').strip()
    if res.returncode:
        if 'E_XT_CHECK_ACTIVE_SCENE' in out:
            raise RuntimeError('[E_XT_CHECK_ACTIVE_SCENE] 请保存并关闭当前场景，再运行 ImarisXT 建面自检')
        record = {'xt_ok': False, 'python37': cfg['python37'], 'imaris_install': cfg['imaris_install'], 'error': out, 'checked_at': core.now()}
        core.atomic_json(ROOT / 'runtime' / 'xt_check.json', record)
        raise RuntimeError('ImarisXT 模块验证失败（请确认许可证包含 ImarisXT 且当前版本为 10.1）：\n' + out)
    payload = json.loads(out.splitlines()[-1])
    record = {
        'xt_ok': True,
        'python37': cfg['python37'],
        'version': payload.get('version', ''),
        'imaris_install': cfg['imaris_install'],
        'pid': pid,
        'checked_at': core.now(),
    }
    core.atomic_json(ROOT / 'runtime' / 'xt_check.json', record)
    return record


def _registry_backup_exists():
    return (
        (ROOT / 'runtime' / 'registry_backup' / 'imaris_registry_before.json').is_file()
        or (ROOT / 'logs' / 'imaris_registry_before.json').is_file()
    )


def environment_status():
    cfg = local_env.load_config(persist=True)
    imaris_ok = local_env.is_valid_imaris_install(cfg.get('imaris_install'))
    py37_path = Path(cfg['python37'])
    py37_ok = py37_path.is_absolute() and py37_path.is_file()
    xt_file = ROOT / 'runtime' / 'xt_check.json'
    xt = {}
    if xt_file.is_file():
        try:
            raw = json.loads(xt_file.read_text(encoding='utf-8'))
            if (raw.get('imaris_install') == cfg.get('imaris_install')
                    and raw.get('python37') == cfg['python37'] and py37_ok):
                xt = raw
        except (OSError, ValueError):
            pass
    windows = native_windows()
    sample = resources.sample(full=False)
    total_ram = sample.get('total_ram_gb', 0)
    return {
        'imaris_install': cfg.get('imaris_install', ''),
        'imaris_found': imaris_ok,
        'python37': cfg['python37'],
        'python37_found': py37_ok,
        'xt': xt,
        'aggregation_mode': 'fragment_sum',
        'system': {
            'total_ram_gb': round(total_ram, 2),
            'available_ram_gb': round(sample.get('available_ram_gb', 0), 2),
            'recommended_preset': 'low_ram_8gb' if total_ram and total_ram <= 10.5 else 'workstation',
            'imaris_windows_open': len(windows),
        },
        'registry_backup_exists': _registry_backup_exists(),
    }


def restore_registry():
    script = ROOT / 'Restore-Imaris-Registry.ps1'
    if not script.is_file():
        raise FileNotFoundError('缺少恢复脚本：' + str(script))
    proc = subprocess.run(
        ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    out = proc.stdout.decode('utf-8', 'replace').strip()
    if proc.returncode:
        raise RuntimeError(out)
    return {'restored': True, 'message': out}
