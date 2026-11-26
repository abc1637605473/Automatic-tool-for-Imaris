"""Directory-based metadata registration; never load entire images during scanning."""
import json
import os
import subprocess
import uuid
from pathlib import Path

import core


def config():
    p = core.DATA / 'directories.json'
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else {'sources': []}


def save(path, recursive=False, formats=None, group='', group_mode='manual'):
    p = Path(path).expanduser().resolve(strict=True)
    if not p.is_dir():
        raise ValueError('请选择文件夹')
    formats = ['.oib', '.nd2', '.ims'] if formats is None else formats
    if not formats or any(x not in ('.oib', '.nd2', '.ims') for x in formats):
        raise ValueError('请勾选 OIB、ND2 或 IMS')
    if group_mode not in ('manual', 'subfolder'):
        raise ValueError('未知目录分组方式')
    if group_mode == 'subfolder':
        group = ''
    with core.LOCK:
        import sample_registry
        if group and group not in sample_registry.configuration(core.state())['groups']:
            raise ValueError('目录所属实验组未登记，请先建立实验组')
        cfg = config()
        old = next((s for s in cfg['sources'] if s['path'] == str(p)), None)
        record = {
            'id': uuid.uuid5(uuid.NAMESPACE_URL, str(p)).hex[:16],
            'path': str(p),
            'recursive': bool(recursive),
            'formats': formats,
            'group': group,
            'group_mode': group_mode,
        }
        if old:
            old.update(record)
        else:
            cfg['sources'].append(record)
        core.atomic_json(core.DATA / 'directories.json', cfg)
    return record


def pick():
    token = uuid.uuid4().hex
    p = core.ROOT / 'runtime' / ('folder_picker_' + token + '.json')
    cfg = config()
    initial = cfg['sources'][0]['path'] if cfg['sources'] else str(core.ROOT.parent.parent)
    env = os.environ.copy()
    env.update(TEMP=str(core.ROOT / 'runtime/temp'), TMP=str(core.ROOT / 'runtime/temp'))
    try:
        result = subprocess.run(
            [
                'powershell.exe', '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass',
                '-File', str(core.ROOT / 'Select-Folder.ps1'),
                '-OutputFile', str(p),
                '-InitialPath', initial,
            ],
            cwd=core.ROOT,
            env=env,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if result.returncode or not p.exists():
            raise RuntimeError('目录选择窗口未能打开：' + result.stderr.decode('utf-8', 'replace'))
        return json.loads(p.read_text(encoding='utf-8-sig'))
    finally:
        p.unlink(missing_ok=True)


def scan(source_id, exclusions_override=None):
    cfg = config()
    source = next((s for s in cfg['sources'] if s['id'] == source_id), None)
    if not source:
        raise ValueError('未设置的数据目录')
    root = Path(source['path']).resolve(strict=True)
    exclusions = [core.ROOT.resolve()]
    w = core.ROOT / 'workspace_config.json'
    if w.exists():
        history = json.loads(w.read_text(encoding='utf-8')).get('historical_results_read_only')
        if history:
            exclusions.append(Path(history).resolve())
    if exclusions_override is not None:
        exclusions = list(exclusions_override)

    candidates = []
    if source['recursive']:
        for folder, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [
                d for d in dirs
                if not any(
                    (Path(folder) / d).resolve() == x or x in (Path(folder) / d).resolve().parents
                    for x in exclusions
                )
            ]
            for f in files:
                if Path(f).suffix.lower() in source['formats']:
                    candidates.append(Path(folder) / f)
    else:
        candidates = [
            p for p in root.iterdir()
            if p.is_file() and p.suffix.lower() in source['formats']
        ]
    candidates = sorted({
        p.resolve() for p in candidates
        if not any(p.resolve() == x or x in p.resolve().parents for x in exclusions)
    })

    added = []
    issues = []
    unchanged = 0
    prepared = []
    deleted_skipped = 0
    initial = core.state()
    deleted = core.deleted_source_keys(initial)
    for path in candidates:
        if core.source_key(path) in deleted:
            deleted_skipped += 1
            continue
        old = next((f for f in initial['fields'] if Path(f['path']).resolve() == path), None)
        if old:
            stat = path.stat()
            if stat.st_size == old['source_size'] and stat.st_mtime_ns == old['source_mtime_ns']:
                unchanged += 1
            else:
                issues.append({'path': str(path), 'error': '原图大小或修改时间已变更，保留旧选区并等待核对'})
            continue
        try:
            field = core.inspect_source(path, fingerprint=False)
        except Exception as exc:
            issues.append({'path': str(path), 'error': str(exc)})
            continue
        field['directory_id'] = source_id
        prepared.append(field)

    with core.LOCK:
        state = core.state()
        known = {Path(f['path']).resolve() for f in state['fields']}
        deleted = core.deleted_source_keys(state)
        import sample_registry
        cfg_sample = sample_registry.configuration(state)
        subfolder_mode = source.get('group_mode') == 'subfolder'
        for field in prepared:
            if core.source_key(field['path']) in deleted:
                deleted_skipped += 1
                continue
            resolved_fp = Path(field['path']).resolve()
            if resolved_fp in known:
                continue
            assigned_group = source.get('group', '')
            rel = resolved_fp.relative_to(root)
            if subfolder_mode:
                assigned_group = rel.parts[0] if len(rel.parts) >= 2 else root.name
                if assigned_group and assigned_group.casefold() not in {g.casefold() for g in cfg_sample['groups']}:
                    cfg_sample['groups'].append(assigned_group)
                    state['sample_config'] = sample_registry.validate_config(cfg_sample)
                elif assigned_group:
                    assigned_group = next(g for g in cfg_sample['groups'] if g.casefold() == assigned_group.casefold())
            sample_registry.initialize(field, state, assigned_group)
            if subfolder_mode:
                if not field['sample']['group'].strip():
                    field['sample']['group'] = assigned_group
                if len(rel.parts) >= 3 and not field['sample']['mouse_id'].strip():
                    field['sample']['mouse_id'] = rel.parts[1]
                field['folder_group'] = assigned_group
            state['fields'].append(field)
            known.add(resolved_fp)
            added.append(field['id'])
        if added:
            state['method']['confirmed'] = False
            state['method']['template_defaults_acknowledged'] = False
            core.commit(state)

    report = {
        'source_id': source_id,
        'path': str(root),
        'scanned_at': core.now(),
        'found': len(candidates),
        'added': len(added),
        'unchanged': unchanged,
        'deleted_skipped': deleted_skipped,
        'issues': issues,
        'added_ids': added,
    }
    with core.LOCK:
        cfg = config()
        target_src = next((s for s in cfg['sources'] if s['id'] == source_id), None)
        if target_src is not None:
            target_src['last_scan'] = report
            core.atomic_json(core.DATA / 'directories.json', cfg)
    return report
