"""Short native I/O alias via hidden NTFS directory junctions (zero virtual drives)."""
import ctypes
import hashlib
import json
import ntpath
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from engine.local_env import atomic_write_json, is_within_roots

RECORD = ROOT / 'runtime' / 'native_alias.json'
LEGACY_DRIVE_RECORD = ROOT / 'runtime' / 'native_drive.json'
_FILE_ATTRIBUTE_HIDDEN = 0x2
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
# These are the current-user values written by Start-Imaris-Local.ps1.
_IMARIS_CACHE_KEYS = (
    ('DataBlockCaching', 'FilePath'),
    ('Files', 'TemporaryPath'),
    ('DataManagementSystem', 'CacheLocation'),
)


def needs_alias(path=ROOT):
    s = str(Path(path).resolve())
    return any(ord(ch) >= 128 for ch in s) or len(s) >= 180


def _is_reparse_dir(path):
    try:
        st = Path(path).lstat()
    except OSError:
        return False
    attrs = getattr(st, 'st_file_attributes', 0)
    return stat.S_ISDIR(st.st_mode) and bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def _set_hidden(path):
    if os.name != 'nt':
        return
    try:
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        if attrs != -1 and not (attrs & _FILE_ATTRIBUTE_HIDDEN):
            ctypes.windll.kernel32.SetFileAttributesW(str(path), attrs | _FILE_ATTRIBUTE_HIDDEN)
    except Exception:
        pass


def _imaris_cache_paths():
    if os.name != 'nt':
        return
    import winreg

    root = r'Software\Bitplane\Imaris x64 10.1'
    for section, name in _IMARIS_CACHE_KEYS:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, root + '\\' + section) as key:
                value, kind = winreg.QueryValueEx(key, name)
        except FileNotFoundError:
            continue
        if isinstance(value, str) and value.strip():
            yield winreg.ExpandEnvironmentStrings(value) if kind == winreg.REG_EXPAND_SZ else value


def _normalized_registry_path(value):
    value = value.strip().strip('"').replace('/', '\\')
    if value[:8].upper() == '\\\\?\\UNC\\':
        value = '\\\\' + value[8:]
    elif value.startswith('\\\\?\\'):
        value = value[4:]
    return ntpath.normcase(ntpath.normpath(value))


def _remove_junction_only(path):
    """Remove an NTFS directory junction without touching anything inside its target."""
    p = Path(path)
    if not _is_reparse_dir(p):
        return False
    alias = _normalized_registry_path(str(p))
    for value in _imaris_cache_paths():
        cache_path = _normalized_registry_path(value)
        if cache_path == alias or cache_path.startswith(alias + '\\'):
            raise PermissionError('Imaris cache settings still reference the directory junction.')
    os.rmdir(str(p))
    parent = p.parent
    if parent.name == '.moab2_io' and parent.is_dir():
        try:
            os.rmdir(str(parent))
        except OSError:
            pass
    return True


def _candidate_alias_bases():
    candidates = []
    custom = os.environ.get('MOAB2_ALIAS_DIR', '').strip()
    if custom:
        candidates.append(Path(custom).expanduser())
    if os.name == 'nt':
        root_abs = Path(os.path.abspath(str(ROOT)))
        if root_abs.drive and root_abs.drive.isascii():
            candidates.append(Path(root_abs.drive + '\\') / '.moab2_io')
        pub = os.environ.get('PUBLIC', r'C:\Users\Public').strip()
        if pub:
            candidates.append(Path(pub) / '.moab2_io')
        local_app = os.environ.get('LOCALAPPDATA', '').strip()
        if local_app:
            candidates.append(Path(local_app) / '.moab2_io')
    seen = set()
    out = []
    for base in candidates:
        try:
            full = os.path.abspath(str(base))
        except OSError:
            continue
        if not full.isascii() or len(full) >= 120:
            continue
        key = os.path.normcase(full)
        if key not in seen:
            seen.add(key)
            out.append(Path(full))
    return out


def _deterministic_link_name(root):
    norm = os.path.normcase(os.path.abspath(str(Path(root).resolve())))
    return 'm2_' + hashlib.sha256(norm.encode('utf-8')).hexdigest()[:10]


def save_alias_config(record):
    p = ROOT / 'workspace_config.json'
    if p.exists():
        try:
            cfg = json.loads(p.read_text(encoding='utf-8'))
            want = record.get('alias_root') if record else None
            changed = 'native_drive' in cfg
            cfg.pop('native_drive', None)
            if want and cfg.get('native_alias') != want:
                cfg['native_alias'] = want
                changed = True
            elif not want and 'native_alias' in cfg:
                cfg.pop('native_alias', None)
                changed = True
            if changed:
                atomic_write_json(p, cfg)
        except (OSError, ValueError):
            pass


save_drive_config = save_alias_config


def release_alias():
    released = None
    if RECORD.exists():
        try:
            old = json.loads(RECORD.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            old = {}
        alias_root = old.get('alias_root')
        if alias_root:
            p = Path(alias_root)
            if _is_reparse_dir(p):
                try:
                    if (not p.exists() or os.path.samefile(str(p), str(ROOT))) and _remove_junction_only(p):
                        released = str(p)
                except OSError:
                    # Keep the alias record so cleanup can be retried after restoring the registry.
                    return {'released': None, 'retained': str(p)}
        try:
            RECORD.unlink()
        except OSError:
            pass
    if LEGACY_DRIVE_RECORD.exists():
        try:
            LEGACY_DRIVE_RECORD.unlink()
        except OSError:
            pass
    save_alias_config(None)
    return {'released': released}


def ensure_alias(allow_fallback=True):
    if not needs_alias(ROOT):
        if RECORD.exists() or LEGACY_DRIVE_RECORD.exists():
            release_alias()
        else:
            save_alias_config(None)
        return {
            'alias_root': None,
            'physical_root': str(ROOT),
            'kind': 'direct',
            'verified_same_directory': True,
            'note': 'Direct pure-ASCII path; no path alias needed.',
        }
    if os.name != 'nt':
        return {
            'alias_root': None,
            'physical_root': str(ROOT),
            'kind': 'direct',
            'verified_same_directory': False,
            'note': 'Non-Windows host; using direct workspace path.',
        }
    if RECORD.exists():
        try:
            old = json.loads(RECORD.read_text(encoding='utf-8'))
            alias_root = str(old.get('alias_root') or '').strip()
            if (
                alias_root
                and alias_root.isascii()
                and _is_reparse_dir(alias_root)
                and os.path.isdir(alias_root)
                and os.path.samefile(alias_root, str(ROOT))
            ):
                if LEGACY_DRIVE_RECORD.exists():
                    try:
                        LEGACY_DRIVE_RECORD.unlink()
                    except OSError:
                        pass
                save_alias_config(old)
                return old
        except (OSError, ValueError):
            pass

    root_resolved = str(ROOT.resolve())
    link_name = _deterministic_link_name(ROOT)
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    for base in _candidate_alias_bases():
        try:
            base.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        if base.name == '.moab2_io':
            _set_hidden(base)
        link = base / link_name
        if not str(link).isascii() or len(str(link)) >= 180:
            continue
        reused = False
        if link.exists() or _is_reparse_dir(link):
            if _is_reparse_dir(link):
                try:
                    if link.exists() and os.path.samefile(str(link), root_resolved):
                        reused = True
                except OSError:
                    reused = False
                if not reused:
                    try:
                        _remove_junction_only(link)
                    except OSError:
                        continue
            else:
                continue
        if not reused:
            result = subprocess.run(
                ['cmd.exe', '/d', '/c', 'mklink', '/J', str(link), root_resolved],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
            if result.returncode:
                continue
            if not _is_reparse_dir(link) or not os.path.isdir(str(link)):
                continue
            try:
                if not os.path.samefile(str(link), root_resolved):
                    continue
            except OSError:
                continue
        record = {
            'alias_root': str(link),
            'physical_root': str(ROOT),
            'kind': 'ntfs_junction',
            'verified_same_directory': True,
            'note': 'Hidden NTFS directory junction alias; no virtual drive letter is created and all files remain in physical_root.',
        }
        atomic_write_json(RECORD, record)
        if LEGACY_DRIVE_RECORD.exists():
            try:
                LEGACY_DRIVE_RECORD.unlink()
            except OSError:
                pass
        save_alias_config(record)
        return record

    if allow_fallback:
        return {
            'alias_root': None,
            'physical_root': str(ROOT),
            'kind': 'direct',
            'verified_same_directory': False,
            'note': 'NTFS junction unavailable; using direct workspace path.',
        }
    raise RuntimeError(
        '[E_ALIAS_UNAVAILABLE] 无法为中文/超长路径创建隐藏 NTFS 目录联接，请将工具移至纯英文短路径（如 D:\\MOAB2_ROI_Tool）'
    )


def converter_temp(cfg):
    """Return the local temp directory using a verified short ASCII spelling."""
    temp = ROOT / 'runtime' / 'temp'
    if not temp.is_dir() or not os.path.samefile(cfg['temp'], temp):
        raise ValueError('转换器临时目录与当前工具不一致')
    if RECORD.is_file():
        record = json.loads(RECORD.read_text(encoding='utf-8'))
        alias_root = str(record.get('alias_root') or '').strip()
        if not alias_root or not alias_root.isascii() or not Path(alias_root).is_absolute():
            raise ValueError('转换器临时目录的短路径别名记录无效')
        mapped = Path(alias_root)
        alias = mapped / 'runtime' / 'temp'
        if (
            not _is_reparse_dir(mapped)
            or not mapped.is_dir()
            or not alias.is_dir()
            or not mapped.samefile(ROOT)
            or not alias.samefile(temp)
        ):
            raise ValueError('转换器临时目录的短路径别名映射已失效')
        return str(alias)
    if str(temp).isascii() and not needs_alias(ROOT):
        return str(temp)
    raise ValueError('转换器需要当前会话已核验的短 ASCII 临时目录')


def native(path):
    p = Path(path).resolve()
    root = ROOT.resolve()
    if p != root and root not in p.parents:
        try:
            from engine.output_route import worker_path
        except ImportError:
            from output_route import worker_path
        if worker_path(path):
            return str(p)
        if is_within_roots(p):
            return str(p)
        raise ValueError('[E_NATIVE_PATH_OOB] 原生 I/O 路径超出当前工具目录及用户数据目录范围')
    record = ensure_alias(allow_fallback=True)
    alias_root = record.get('alias_root')
    if not alias_root:
        return str(p)
    alias = str(Path(alias_root) / p.relative_to(root))
    parent = Path(alias) if p.exists() else Path(alias).parent
    actual = p if p.exists() else p.parent
    if not actual.exists():
        return str(p)
    try:
        if not os.path.samefile(str(parent), str(actual)):
            return str(p)
    except OSError:
        return str(p)
    return alias


if __name__ == '__main__':
    if '--release' in sys.argv[1:]:
        record = release_alias()
    else:
        record = ensure_alias(allow_fallback=True)
    try:
        print(json.dumps(record, ensure_ascii=False), flush=True)
    except UnicodeEncodeError:
        print(json.dumps(record, ensure_ascii=True), flush=True)
