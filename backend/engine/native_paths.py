"""Short native I/O alias; every alias is proved to resolve inside this tool folder."""
import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from engine.local_env import atomic_write_json, is_within_roots
RECORD = ROOT / 'runtime' / 'native_drive.json'


def needs_alias(path=ROOT):
    s = str(Path(path).resolve())
    return any(ord(ch) >= 128 for ch in s) or len(s) >= 180


def save_drive_config(record):
    p = ROOT / 'workspace_config.json'
    if p.exists():
        try:
            cfg = json.loads(p.read_text(encoding='utf-8'))
            want = record.get('drive') if record else None
            if want and cfg.get('native_drive') != want:
                cfg['native_drive'] = want
                atomic_write_json(p, cfg)
            elif not want and 'native_drive' in cfg:
                cfg.pop('native_drive', None)
                atomic_write_json(p, cfg)
        except (OSError, ValueError):
            pass


def release_alias():
    if not RECORD.exists():
        save_drive_config(None)
        return {'released': None}
    try:
        old = json.loads(RECORD.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        old = {}
    drive = old.get('drive')
    if drive and os.path.isdir(drive + '\\'):
        try:
            if os.path.samefile(drive + '\\', str(ROOT)):
                subprocess.run(['subst.exe', drive, '/D'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except OSError:
            pass
    try:
        RECORD.unlink()
    except OSError:
        pass
    save_drive_config(None)
    return {'released': drive}


def ensure_alias(allow_fallback=True):
    if not needs_alias(ROOT):
        if RECORD.exists():
            release_alias()
        else:
            save_drive_config(None)
        return {'drive': None, 'physical_root': str(ROOT), 'verified_same_directory': True,
                'note': 'Direct pure-ASCII path; no virtual subst drive needed.'}
    if RECORD.exists():
        try:
            old = json.loads(RECORD.read_text(encoding='utf-8'))
            if (
                old.get('drive')
                and os.path.isdir(old['drive'] + '\\')
                and os.path.samefile(old['drive'] + '\\', str(ROOT))
            ):
                save_drive_config(old)
                return old
        except (OSError, ValueError):
            pass
    # Reuse any already-mounted subst drive pointing to this same physical directory first.
    for letter in 'RSTUVWXYZQPONMLKJIHG':
        drive = letter + ':'
        buf = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.QueryDosDeviceW(drive, buf, len(buf)):
            if buf.value.startswith('\\??\\') and os.path.isdir(drive + '\\'):
                try:
                    if os.path.samefile(drive + '\\', str(ROOT)):
                        record = {
                            'drive': drive,
                            'physical_root': str(ROOT),
                            'verified_same_directory': True,
                            'note': 'Temporary DOS drive alias; all files physically remain under physical_root. No data are moved.',
                        }
                        atomic_write_json(RECORD, record)
                        save_drive_config(record)
                        return record
                except OSError:
                    pass
            continue
        result = subprocess.run(['subst.exe', drive, str(ROOT)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode:
            continue
        try:
            if not os.path.samefile(drive + '\\', str(ROOT)):
                continue
        except OSError:
            continue
        record = {
            'drive': drive,
            'physical_root': str(ROOT),
            'verified_same_directory': True,
            'note': 'Temporary DOS drive alias; all files physically remain under physical_root. No data are moved.',
        }
        atomic_write_json(RECORD, record)
        save_drive_config(record)
        return record
    if allow_fallback:
        return {'drive': None, 'physical_root': str(ROOT), 'verified_same_directory': False,
                'note': 'subst unavailable; using direct workspace path'}
    raise RuntimeError('[E_SUBST_EXHAUSTED] 没有可用的空闲虚拟盘符用于映射中文/长路径，请将工具移至短英文路径（如 D:\\MOAB2_ROI_Tool）')


def converter_temp(cfg):
    """Return the local temp directory using a verified short ASCII spelling."""
    temp = ROOT / 'runtime' / 'temp'
    if not temp.is_dir() or not os.path.samefile(cfg['temp'], temp):
        raise ValueError('转换器临时目录与当前工具不一致')
    if RECORD.is_file():
        record = json.loads(RECORD.read_text(encoding='utf-8'))
        drive = record.get('drive', '')
        if len(drive) != 2 or drive[0] not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' or drive[1] != ':':
            raise ValueError('转换器临时目录的盘符记录无效')
        mapped = Path(drive + '/')
        alias = mapped / 'runtime' / 'temp'
        if not mapped.is_dir() or not alias.is_dir() or not mapped.samefile(ROOT) or not alias.samefile(temp):
            raise ValueError('转换器临时目录的盘符映射已失效')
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
    if not record.get('drive'):
        return str(p)
    alias = record['drive'] + '\\' + str(p.relative_to(root))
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
    record = ensure_alias(allow_fallback=True)
    try:
        print(json.dumps(record, ensure_ascii=False), flush=True)
    except UnicodeEncodeError:
        print(json.dumps(record, ensure_ascii=True), flush=True)
