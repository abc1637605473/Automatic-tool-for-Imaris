"""Validation shared by the portable Python and ImarisXT runtimes."""
import os
import stat
from pathlib import Path

WORK = Path(__file__).resolve().parents[1] / 'work'


def checked(path):
    p = Path(path)
    reserved = getattr(os.path, 'isreserved', lambda name: Path(name).is_reserved())
    if any(':' in part or part.rstrip(' .') != part or reserved(part) for part in p.parts[1:]):
        raise ValueError('[E_OUTPUT_PATH] 输出路径含有不安全的名称')
    if not p.is_absolute() or '..' in p.parts or WORK not in p.parents:
        raise ValueError('[E_OUTPUT_PATH] 请选择工具 work 目录下独立的本地输出目录')
    for component in (p,) + tuple(p.parents):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 1024:
            raise ValueError('输出路径不能经过链接或重解析点')
    return p


def reserve(parent, fields):
    parent = checked(parent)
    if not parent.is_dir() or any(parent.iterdir()):
        raise ValueError('本次输出目录必须是已存在的空目录')
    for field in fields:
        source = Path(field['path']).resolve().parent
        if source == parent or source in parent.parents or parent in source.parents:
            raise ValueError('输出与源目录不能混用')
    folder = parent / 'batch'
    folder.mkdir(exist_ok=False)
    checked(folder)
    if set(parent.iterdir()) != {folder}:
        raise ValueError('输出目录已由其他任务使用')
    return folder


def existing_batch(parent):
    """Return an existing resumable custom batch folder under parent, None if empty, or raise if invalid."""
    import json
    parent = checked(parent)
    if not parent.is_dir():
        raise ValueError('本次输出目录必须是已存在的目录')
    entries = list(parent.iterdir())
    if not entries:
        return None
    folder = parent / 'batch'
    if set(entries) != {folder} or not folder.is_dir():
        raise ValueError('本次输出目录非空且不含可恢复的批次检查点')
    checked(folder)
    manifest_file = folder / 'execution_manifest.json'
    snapshot_file = folder / 'project_snapshot.json'
    if not manifest_file.is_file() or not snapshot_file.is_file():
        raise ValueError('指定输出目录缺少可恢复的批次清单或选区快照')
    try:
        manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
        output_batch = manifest.get('output_batch')
        if not output_batch or checked(output_batch).resolve() != folder.resolve():
            raise ValueError('指定输出目录中的批次清单路径不匹配')
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError('指定输出目录中的批次清单无效或已损坏') from exc
    return folder


def worker_path(path):
    value = os.environ.get('MOAB2_RUN_OUTPUT')
    if not value:
        return False
    root = checked(value)
    p = checked(path)
    return root.name == 'batch' and (p == root or root in p.parents)
