"""Machine-independent workspace configuration and Imaris 10.1.* discovery (Py 3.7+ compatible)."""
import ctypes
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'workspace_config.json'


def _win_long_path(path):
    p = Path(path)
    if os.name != 'nt':
        return p
    full = os.path.abspath(str(p))
    if full.startswith('\\\\?\\'):
        return Path(full)
    if full.startswith('\\\\'):
        return Path('\\\\?\\UNC\\' + full[2:])
    return Path('\\\\?\\' + full)


def atomic_write_json(path, obj):
    """Atomically write JSON with fsync + os.replace (Py 3.7+ compatible)."""
    target = _win_long_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_name(target.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with pending.open('w', encoding='utf-8', newline='\n') as f:
            json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        last_err = None
        for attempt in range(5):
            try:
                os.replace(str(pending), str(target))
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


def _is_safe_external_data_dir(directory):
    """Validate an external user data directory (Py 3.7+ compatible)."""
    d = Path(directory).expanduser().resolve()
    if d == d.parent:
        return False
    if os.name == 'nt':
        sys_root = Path(os.environ.get('SystemRoot', r'C:\Windows')).resolve()
        if d == sys_root or sys_root in d.parents:
            return False
        for env_key in ('ProgramFiles', 'ProgramFiles(x86)'):
            pf = os.environ.get(env_key)
            if pf:
                pf_p = Path(pf).resolve()
                if d == pf_p or pf_p in d.parents:
                    return False
    return True


def allowed_data_roots():
    """Return resolved safe roots (tool ROOT plus optional external MOAB2_DATA_DIR / user_data_dir)."""
    roots = [ROOT.resolve()]
    candidates = []
    env_dir = os.environ.get('MOAB2_DATA_DIR', '').strip()
    if env_dir:
        candidates.append(env_dir)
    if CONFIG_PATH.is_file():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                custom = str(raw.get('user_data_dir') or '').strip()
                if custom:
                    candidates.append(custom)
        except (OSError, ValueError):
            pass
    for cand in candidates:
        try:
            p = Path(cand).expanduser().resolve()
            if _is_safe_external_data_dir(p) and p not in roots:
                roots.append(p)
        except OSError:
            continue
    return tuple(roots)


def is_within_roots(path, roots=None):
    """Return True if resolved path equals or is nested under one of the allowed roots."""
    p = Path(path).resolve()
    check_roots = roots if roots is not None else allowed_data_roots()
    for r in check_roots:
        if p == r or r in p.parents:
            return True
    return False


def _fixed_drives():
    """Enumerate all mounted local fixed drive letters (falling back to C..H)."""
    if os.name == 'nt':
        try:
            k = ctypes.windll.kernel32
            mask = int(k.GetLogicalDrives())
            drives = []
            for idx in range(26):
                if mask & (1 << idx):
                    letter = chr(ord('A') + idx) + ':'
                    # DRIVE_FIXED == 3
                    if k.GetDriveTypeW(letter + '\\') == 3:
                        drives.append(letter)
            if drives:
                return tuple(drives)
        except Exception:
            pass
    return ('C:', 'D:', 'E:', 'F:', 'G:', 'H:')


REQUIRED_IMARIS_FILES = (
    'Imaris.exe',
    'ImarisConvert.exe',
    os.path.join('XT', 'python3', 'ImarisLib.py'),
)


def missing_imaris_files(path):
    if not path:
        return list(REQUIRED_IMARIS_FILES)
    p = Path(path)
    if not p.is_dir():
        return list(REQUIRED_IMARIS_FILES)
    return [rel for rel in REQUIRED_IMARIS_FILES if not (p / rel).is_file()]


def is_valid_imaris_install(path):
    return len(missing_imaris_files(path)) == 0


def _registry_imaris_candidates():
    if os.name != 'nt':
        return []
    try:
        import winreg
    except ImportError:
        return []
    found = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for base in (
            r'SOFTWARE\Bitplane',
            r'SOFTWARE\WOW6432Node\Bitplane',
            r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
        ):
            try:
                key = winreg.OpenKey(hive, base)
            except OSError:
                continue
            try:
                i = 0
                while True:
                    try:
                        name = winreg.EnumKey(key, i)
                        i += 1
                    except OSError:
                        break
                    if 'imaris' not in name.lower():
                        continue
                    try:
                        sub = winreg.OpenKey(key, name)
                    except OSError:
                        continue
                    try:
                        if 'Uninstall' in base:
                            try:
                                disp, _ = winreg.QueryValueEx(sub, 'DisplayName')
                                if '10.1' not in str(disp):
                                    continue
                            except OSError:
                                continue
                        elif '10.1' not in name:
                            continue
                        for val_name in ('InstallLocation', 'Path', 'InstallDir', 'DisplayIcon'):
                            try:
                                val, _ = winreg.QueryValueEx(sub, val_name)
                            except OSError:
                                continue
                            s = str(val).strip().strip('"')
                            if s.lower().endswith('.exe'):
                                s = str(Path(s).parent)
                            if s:
                                found.append(s)
                    finally:
                        winreg.CloseKey(sub)
            finally:
                winreg.CloseKey(key)
    return found


def _resolve_imaris_root(path):
    """Resolve an Imaris 10.1 root from the install dir, parent Bitplane dir, or XT subfolder."""
    if not path:
        return None
    p = Path(path).expanduser()
    candidates = [p, p.parent, p.parent.parent]
    if p.is_dir():
        candidates.extend(sorted(p.glob('Imaris*10.1*'), reverse=True))
        candidates.extend(sorted(p.glob('Imaris*'), reverse=True))
    for cand in candidates:
        if is_valid_imaris_install(cand):
            return str(cand.resolve())
    return None


def discover_imaris_10_1():
    candidates = _registry_imaris_candidates()
    for drive in _fixed_drives():
        for base in (
            drive + '\\Program Files\\Bitplane',
            drive + '\\Program Files (x86)\\Bitplane',
            drive + '\\Bitplane',
            drive + '\\Program Files',
            drive + '\\',
        ):
            bp = Path(base)
            if bp.is_dir():
                try:
                    for child in sorted(bp.glob('Imaris*10.1*'), reverse=True):
                        candidates.append(str(child))
                except OSError:
                    pass
    seen = set()
    for cand in candidates:
        resolved = _resolve_imaris_root(cand)
        if not resolved:
            continue
        norm = os.path.normcase(resolved)
        if norm in seen:
            continue
        seen.add(norm)
        return resolved
    return None


def _default_python_modern():
    embedded = ROOT / 'runtime' / 'python313' / 'python.exe'
    if embedded.is_file():
        return str(embedded)
    if sys.version_info[:2] == (3, 13):
        return sys.executable
    return str(embedded)


def _xt_python():
    override = os.environ.get('MOAB2_PYTHON37', '').strip()
    if not override:
        return str(ROOT / 'runtime' / 'python37' / 'python.exe')
    return str(Path(override).expanduser())


def check_xt_python(cfg):
    """Validate the XT interpreter before starting Imaris or editing cache settings."""
    path = cfg['python37']
    hint = '请安装 64 位 Python 3.7 并设置 MOAB2_PYTHON37，或补齐便携版 runtime/python37 后重启工具。'
    if not Path(path).is_absolute():
        raise ValueError('[E_XT_PYTHON] MOAB2_PYTHON37 需要填写 python.exe 的完整绝对路径。%s' % hint)
    if not Path(path).is_file():
        raise ValueError('[E_XT_PYTHON] 找不到解释器 %s。%s' % (path, hint))
    try:
        probe = subprocess.run(
            [path, '-I', '-B', '-S', '-c', 'import sys; print(sys.version_info[:2] == (3, 7) and sys.maxsize > 2**32)'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('[E_XT_PYTHON] 无法启动解释器 %s。%s' % (path, hint)) from exc
    if probe.returncode or probe.stdout.strip() != b'True':
        raise ValueError('[E_XT_PYTHON] 需要 64 位 Python 3.7，当前配置为 %s。%s' % (path, hint))


def load_config(persist=False):
    existing = {}
    if CONFIG_PATH.is_file():
        try:
            existing = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            existing = {}

    imaris_install = existing.get('imaris_install')
    if not is_valid_imaris_install(imaris_install):
        imaris_install = discover_imaris_10_1() or ''

    cfg = {
        'workspace': str(ROOT),
        'scratch': str(ROOT / 'work'),
        'python37': _xt_python(),
        'python_modern': _default_python_modern(),
        'dependencies': str(ROOT / 'runtime' / 'deps'),
        'results': str(ROOT / 'results'),
        'pip_cache': str(ROOT / 'runtime' / 'pip-cache'),
        'temp': str(ROOT / 'runtime' / 'temp'),
        'imaris_data_cache': str(ROOT / 'runtime' / 'cache' / 'imaris_data'),
        'imaris_arena_cache': str(ROOT / 'runtime' / 'cache' / 'imaris_arena'),
        'imaris_install': imaris_install,
        'python37_args': ['-X', 'utf8'],
        'thresholds': existing.get('thresholds', {'IBA1': 1200, 'MOAB2': 1481, 'CD68': 1881}),
        'smooth_um': existing.get('smooth_um', 0.2),
    }

    if existing.get('user_data_dir'):
        cfg['user_data_dir'] = str(existing['user_data_dir'])

    alias_record = ROOT / 'runtime' / 'native_alias.json'
    if alias_record.is_file():
        try:
            alias_root = str(json.loads(alias_record.read_text(encoding='utf-8')).get('alias_root') or '').strip()
            if alias_root and alias_root.isascii() and os.path.isdir(alias_root) and os.path.samefile(alias_root, str(ROOT)):
                cfg['native_alias'] = alias_root
        except (OSError, ValueError):
            pass

    if persist:
        for rel in (
            'work',
            'results',
            'runtime/pip-cache',
            'runtime/temp',
            'runtime/cache/imaris_data',
            'runtime/cache/imaris_arena',
        ):
            (ROOT / rel).mkdir(parents=True, exist_ok=True)
        text = json.dumps(cfg, ensure_ascii=False, indent=2)
        if not CONFIG_PATH.is_file() or CONFIG_PATH.read_text(encoding='utf-8') != text:
            atomic_write_json(CONFIG_PATH, cfg)
    return cfg


def set_imaris_install(path):
    raw = str(Path(path).expanduser().resolve())
    p = _resolve_imaris_root(raw)
    if not p:
        missing = '、'.join(missing_imaris_files(raw))
        raise ValueError('所选目录缺少必需文件（%s）：%s。请右键桌面 Imaris 图标 -> 打开文件所在的位置，选择包含 Imaris.exe 的主安装目录。' % (missing, raw))
    exe_ver_ok = '10.1' in Path(p).name
    cfg = load_config(persist=False)
    cfg['imaris_install'] = p
    atomic_write_json(CONFIG_PATH, cfg)
    return {'imaris_install': p, 'name_matches_10_1': exe_ver_ok}


if __name__ == '__main__':
    payload = load_config(persist=True)
    try:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    except UnicodeEncodeError:
        print(json.dumps(payload, ensure_ascii=True, indent=2))
