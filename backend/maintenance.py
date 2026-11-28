"""Safe internal tool maintenance: reset records/caches with undo snapshot, never touching raw sources or outputs."""
import copy
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import core
import directories
import resources
import sample_registry


SNAPSHOT_NAME = 'last_reset_snapshot.json'


def _snapshot_path():
    return core.DATA / 'history' / SNAPSHOT_NAME


def has_restore_snapshot():
    return _snapshot_path().is_file()


def _safe_remove_dir_contents(folder: Path, allowed_root: Path):
    removed_bytes = 0
    removed_files = 0
    boundary = resources.safe_child(folder, allowed_root)
    if boundary is None:
        raise ValueError('拒绝清理缓存边界之外或经过联接的路径：%s' % folder)
    if not boundary.is_dir():
        return removed_bytes, removed_files
    children = []
    for location, dirs, files in os.walk(boundary, topdown=True, followlinks=False):
        root = Path(location)
        dirs[:] = [name for name in dirs if resources.safe_child(root / name, boundary) is not None]
        children.extend(root / name for name in dirs)
        for name in files:
            size = resources.remove_scratch(root / name, boundary)
            if size is not None:
                removed_bytes += size
                removed_files += 1
    for path in reversed(children):
        if resources.safe_child(path, boundary) is not None:
            try:
                path.rmdir()
            except OSError:
                pass
    return removed_bytes, removed_files


def _copy_legacy_tree(source, destination):
    def ignore_links(directory, names):
        return [name for name in names if resources.safe_child(Path(directory) / name, source) is None]

    shutil.copytree(source, destination, ignore=ignore_links)


def reset_internal(options: dict):
    """Clear selected internal tool records/caches. Never touches raw source images or outputs/."""
    clear_dirs = bool(options.get('clear_directories_and_fields'))
    clear_rois = bool(options.get('clear_rois_only'))
    clear_cache = bool(options.get('clear_internal_cache'))
    reset_groups = bool(options.get('reset_groups_and_rules'))

    if not any((clear_dirs, clear_rois, clear_cache, reset_groups)):
        raise ValueError('请至少勾选一项要清理的内部记录')

    with core.LOCK:
        cur_state = core.state()
        cur_dirs = directories.config()
        if clear_dirs or clear_rois or reset_groups:
            core.atomic_json(_snapshot_path(), {
                'saved_at': core.now(),
                'project': copy.deepcopy(cur_state),
                'directories': copy.deepcopy(cur_dirs),
            })

        next_state = copy.deepcopy(cur_state)
        mutated_state = False

        if clear_dirs:
            next_state['fields'] = []
            next_state['deleted_field_batches'] = []
            if 'method' in next_state and isinstance(next_state['method'], dict):
                next_state['method']['confirmed'] = False
                next_state['method']['template_defaults_acknowledged'] = False
            core.atomic_json(core.DATA / 'directories.json', {'sources': []})
            mutated_state = True
        elif clear_rois:
            for f in next_state.get('fields', []):
                f['rois'] = []
                if f.get('status') in ('selected', 'empty', 'excluded'):
                    f['status'] = 'unreviewed'
            mutated_state = True

        if reset_groups:
            next_state['sample_config'] = sample_registry.configuration({'fields': []})
            if 'method' in next_state and isinstance(next_state['method'], dict):
                next_state['method']['confirmed'] = False
                next_state['method']['template_defaults_acknowledged'] = False
            mutated_state = True

        if mutated_state:
            cur_state = core.commit(next_state)

    cleared_bytes = 0
    cleared_files = 0
    if clear_cache:
        allowed_data = core.DATA.resolve()
        allowed_root = core.ROOT.resolve()
        # Strictly regenerable internal caches only; NEVER touch outputs/ or data/runs/ or raw images
        targets = [
            (core.DATA / 'previews', allowed_data),
            (core.DATA / 'converted_sources', allowed_data),
        ]
        # Only clear install-level runtime/inputs scratch when using the default install data directory
        if allowed_data == (allowed_root / 'data').resolve():
            targets.extend([
                (core.ROOT / 'runtime' / 'temp', allowed_root),
                (core.ROOT / 'runtime' / 'cache', allowed_root),
                (core.ROOT / 'inputs', allowed_root),
            ])
        for folder, boundary in targets:
            b, n = _safe_remove_dir_contents(folder, boundary)
            cleared_bytes += b
            cleared_files += n
        # Mark preview_ready=False for any remaining fields whose preview pngs were just removed
        with core.LOCK:
            s = core.state()
            changed = False
            for f in s.get('fields', []):
                if f.get('preview_ready'):
                    f['preview_ready'] = False
                    changed = True
            if changed:
                cur_state = core.commit(s)

    can_res = has_restore_snapshot()
    return {
        'state': sample_registry.decorate(cur_state),
        'directories': directories.config(),
        'cleared_bytes': cleared_bytes,
        'cleared_files': cleared_files,
        'can_restore': can_res,
        'can_restore_reset': can_res,
    }


def restore_last_reset():
    snap_path = _snapshot_path()
    with core.LOCK:
        try:
            snap = core.read_project_json(snap_path)
        except FileNotFoundError:
            raise ValueError('没有可恢复的历史清空快照') from None
        cur = core.state()
        restored = core.migrate_state(snap['project'])
        restored['revision'] = cur.get('revision', 0)
        # Re-verify preview PNG existence on disk (cache may have been cleared in the reset)
        for f in restored.get('fields', []):
            if f.get('preview_ready'):
                pdir = core.DATA / 'previews' / str(f.get('id', ''))
                if not pdir.is_dir() or not any(pdir.glob('*.png')):
                    f['preview_ready'] = False
        committed = core.commit(restored)
        core.atomic_json(core.DATA / 'directories.json', snap.get('directories', {'sources': []}))
        if 'has_latest_analysis' in snap:
            la_path = core.DATA / 'latest_analysis.json'
            if snap['has_latest_analysis'] and snap.get('latest_analysis') is not None:
                core.atomic_json(la_path, snap['latest_analysis'])
            else:
                la_path.unlink(missing_ok=True)
    try:
        snap_path.unlink()
    except OSError:
        pass
    return {
        'state': sample_registry.decorate(committed),
        'directories': directories.config(),
        'can_restore': False,
        'can_restore_reset': False,
    }


def remove_directory(source_id: str):
    with core.LOCK:
        cfg = directories.config()
        before = len(cfg.get('sources', []))
        cfg['sources'] = [s for s in cfg.get('sources', []) if s.get('id') != source_id]
        if len(cfg['sources']) == before:
            raise ValueError('未找到要移除的数据目录')
        core.atomic_json(core.DATA / 'directories.json', cfg)
        return cfg


def pick_legacy_folder():
    """Open native Windows FolderBrowserDialog to pick a previous version tool directory."""
    token = uuid.uuid4().hex
    out_file = core.ROOT / 'runtime' / ('folder_picker_' + token + '.json')
    out_file.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(TEMP=str(core.ROOT / 'runtime/temp'), TMP=str(core.ROOT / 'runtime/temp'))
    try:
        res = subprocess.run(
            [
                'powershell.exe', '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass',
                '-File', str(core.ROOT / 'Select-Folder.ps1'),
                '-OutputFile', str(out_file),
                '-InitialPath', str(core.ROOT.parent),
                '-Description', '选择旧版本 MOAB2 选区工具文件夹（或其中的 data 目录）以导入历史选区与配置',
            ],
            cwd=core.ROOT,
            env=env,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if res.returncode or not out_file.exists():
            raise RuntimeError('目录选择窗口未能打开：' + res.stderr.decode('utf-8', 'replace'))
        return json.loads(out_file.read_text(encoding='utf-8-sig'))
    finally:
        out_file.unlink(missing_ok=True)


def _rewrite_legacy_paths(obj, replacements):
    """Rewrite absolute legacy path prefixes inside migrated run JSON metadata."""
    if isinstance(obj, str):
        norm = os.path.normcase(obj)
        for old_p, new_p in replacements:
            old_norm = os.path.normcase(old_p)
            if norm == old_norm:
                return new_p
            if norm.startswith(old_norm + '\\') or norm.startswith(old_norm + '/'):
                return new_p + obj[len(old_p):]
        return obj
    if isinstance(obj, list):
        return [_rewrite_legacy_paths(v, replacements) for v in obj]
    if isinstance(obj, dict):
        return {k: _rewrite_legacy_paths(v, replacements) for k, v in obj.items()}
    return obj


def _rewrite_run_metadata(run_dir: Path, replacements):
    """Rewrite path references in migrated run records without touching execution_manifest.json or row snapshots."""
    full_targets = [
        run_dir / 'batch_state.json',
        run_dir / 'final_verified.json',
        run_dir / 'excel_export_path.json',
    ]
    full_targets.extend(run_dir.glob('field_jobs/*/final_verified.json'))
    for fp in full_targets:
        if not fp.is_file():
            continue
        try:
            raw = json.loads(fp.read_text(encoding='utf-8'))
            updated = _rewrite_legacy_paths(raw, replacements)
            if updated != raw:
                core.atomic_json(fp, updated)
        except (OSError, ValueError):
            continue
    # For field_verified.json, ONLY rewrite top-level final_ims so results[*].row stays byte-identical
    # to execution_manifest.json (required by completion_recovery._verified_results row == expected[key]).
    seen_verified = set()
    for pattern in ('field_jobs/**/field_verified.json', '*/field_verified.json'):
        for fp in run_dir.glob(pattern):
            if not fp.is_file():
                continue
            key = str(fp.resolve())
            if key in seen_verified:
                continue
            seen_verified.add(key)
            try:
                raw = json.loads(fp.read_text(encoding='utf-8'))
                if isinstance(raw, dict) and isinstance(raw.get('final_ims'), str):
                    new_final = _rewrite_legacy_paths(raw['final_ims'], replacements)
                    if new_final != raw['final_ims']:
                        raw['final_ims'] = new_final
                        core.atomic_json(fp, raw)
            except (OSError, ValueError):
                continue


def import_legacy_directory(source_path: str):
    """Safely migrate project.json, directories.json, previews, runs, outputs, and calibration profile."""
    raw = str(source_path or '').strip().strip('"')
    if not raw:
        raise ValueError('请选择旧版本工具目录路径')
    cand = Path(raw).resolve()
    if not cand.exists():
        raise ValueError('所选路径不存在：%s' % cand)
    if cand.is_file() and cand.name == 'project.json':
        legacy_data = cand.parent
    elif (cand / 'data' / 'project.json').is_file():
        legacy_data = (cand / 'data').resolve()
    elif (cand / 'project.json').is_file():
        legacy_data = cand
    else:
        raise ValueError('在所选目录中未找到 data/project.json 或 project.json：%s' % cand)

    legacy_root = legacy_data.parent if legacy_data.name.lower() == 'data' else None

    if legacy_data == core.DATA.resolve():
        raise ValueError('所选目录正是当前正在运行的工具数据目录，无需重复导入')

    proj_file = legacy_data / 'project.json'
    try:
        incoming_proj = json.loads(proj_file.read_text(encoding='utf-8'))
    except Exception as exc:
        raise ValueError('无法读取旧版 project.json：%s' % exc) from exc

    if not isinstance(incoming_proj, dict) or not isinstance(incoming_proj.get('fields'), list):
        raise ValueError('[E_LEGACY_FORMAT] 旧版 project.json 格式无效（缺少 fields 列表）')
    imported_fields = [*incoming_proj['fields']]
    for deletion in incoming_proj.get('deleted_field_batches') or ():
        if not isinstance(deletion, dict) or not isinstance(deletion.get('fields'), list):
            raise ValueError('[E_LEGACY_FORMAT] 旧项目的删除历史格式无效')
        imported_fields.extend(deletion['fields'])
    for field in imported_fields:
        if (not isinstance(field, dict) or not isinstance(field.get('id'), str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', field['id'])):
            raise ValueError('[E_LEGACY_FIELD_ID] 旧项目包含无效视野编号，已拒绝导入')
    field_ids = [field['id'] for field in incoming_proj['fields']]
    if len(field_ids) != len(set(field_ids)):
        raise ValueError('[E_LEGACY_FIELD_ID] 旧项目包含重复视野编号')
    incoming_proj = core.migrate_state(incoming_proj)
    import_warnings = []

    dirs_file = legacy_data / 'directories.json'
    incoming_dirs = {'sources': []}
    if dirs_file.is_file():
        try:
            parsed_dirs = json.loads(dirs_file.read_text(encoding='utf-8'))
            if isinstance(parsed_dirs, dict) and isinstance(parsed_dirs.get('sources'), list):
                incoming_dirs = parsed_dirs
        except (OSError, ValueError) as exc:
            import_warnings.append('旧版 directories.json 读取失败，已跳过目录配置：%s' % exc)

    copied_runs = 0
    copied_outputs = 0
    copied_profile = False

    with core.LOCK:
        cur_state = core.state()
        cur_dirs = directories.config()
        la_file = core.DATA / 'latest_analysis.json'
        cur_latest = None
        has_cur_latest = la_file.is_file()
        if has_cur_latest:
            try:
                cur_latest = json.loads(la_file.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                cur_latest = None
        core.atomic_json(_snapshot_path(), {
            'saved_at': core.now(),
            'project': copy.deepcopy(cur_state),
            'directories': copy.deepcopy(cur_dirs),
            'has_latest_analysis': has_cur_latest,
            'latest_analysis': cur_latest,
        })

        base = core.default_state()
        base['project_name'] = str(incoming_proj.get('project_name') or cur_state.get('project_name') or '')[:80]
        if isinstance(incoming_proj.get('z_policy'), dict):
            base['z_policy'] = copy.deepcopy(incoming_proj['z_policy'])
        if isinstance(incoming_proj.get('method'), dict):
            try:
                candidate = copy.deepcopy(incoming_proj['method'])
                if core.execution_method_profile(candidate) != core.execution_method_profile(core.default_state()['method']):
                    import_warnings.append('已沿用旧项目的通道及阈值，执行方式已更新，请重新确认分析方案。')
                candidate.update(volume_aggregation=core.VOLUME_AGGREGATION, mask_scope=core.MASK_SCOPE)
                m = core.validate_method(candidate, incoming_proj['fields'])
                m['confirmed'] = False
                m['template_defaults_acknowledged'] = False
                base['method'] = m
            except ValueError as exc:
                import_warnings.append('旧版分析方案参数校验未通过，已回退默认方案请手动核对：%s' % exc)
        base['fields'] = copy.deepcopy(incoming_proj['fields'])
        base['deleted_field_batches'] = copy.deepcopy(incoming_proj.get('deleted_field_batches') or [])
        if isinstance(incoming_proj.get('sample_sources'), dict):
            base['sample_sources'] = copy.deepcopy(incoming_proj['sample_sources'])
        if isinstance(incoming_proj.get('sample_config'), dict):
            try:
                base['sample_config'] = sample_registry.validate_config(incoming_proj['sample_config'])
            except Exception:
                base['sample_config'] = sample_registry.configuration(base)
        else:
            base['sample_config'] = sample_registry.configuration(base)
        base['revision'] = cur_state.get('revision', 0)

        # 1. Copy existing preview PNGs from legacy_data/previews if present
        copied_previews = 0
        legacy_previews = legacy_data / 'previews'
        target_previews = core.DATA / 'previews'
        for f in base['fields']:
            fid = str(f.get('id') or '')
            if not fid:
                continue
            src_p = resources.safe_child(legacy_previews / fid, legacy_data)
            dst_p = resources.safe_child(target_previews / fid, core.DATA)
            f['preview_ready'] = False
            if src_p is None or dst_p is None:
                import_warnings.append('已跳过经过联接的浏览图目录：' + fid)
                continue
            copied = False
            for png in src_p.glob('*.png'):
                src_file = resources.safe_child(png, src_p)
                dst_file = resources.safe_child(dst_p / png.name, dst_p)
                if src_file is None or dst_file is None or not src_file.is_file():
                    continue
                try:
                    dst_p.mkdir(parents=True, exist_ok=True)
                    pending = dst_p / ('.preview-' + uuid.uuid4().hex + '.tmp')
                    try:
                        shutil.copy2(src_file, pending)
                        os.replace(pending, dst_file)
                    finally:
                        pending.unlink(missing_ok=True)
                    copied = True
                except OSError:
                    continue
            if copied:
                copied_previews += 1
            f['preview_ready'] = any(resources.safe_child(item, dst_p) is not None
                                     and item.is_file() for item in dst_p.glob('*.png'))

        # 2. Migrate historical data/runs/ and rewrite internal absolute paths (without altering execution_manifest.json)
        replacements = [(str(legacy_data.resolve()), str(core.DATA.resolve()))]
        if legacy_root is not None:
            replacements.append((str((legacy_root / 'outputs').resolve()), str((core.ROOT / 'outputs').resolve())))
        replacements.sort(key=lambda pair: len(pair[0]), reverse=True)

        legacy_runs = legacy_data / 'runs'
        target_runs = core.DATA / 'runs'
        if resources.safe_child(legacy_runs, legacy_data) is not None and legacy_runs.is_dir():
            target_runs.mkdir(parents=True, exist_ok=True)
            for run_entry in sorted(legacy_runs.iterdir()):
                if resources.safe_child(run_entry, legacy_runs) is None or not run_entry.is_dir():
                    continue
                dst_run = target_runs / run_entry.name
                if resources.safe_child(dst_run, core.DATA) is None or dst_run.exists():
                    continue
                try:
                    _copy_legacy_tree(run_entry, dst_run)
                    _rewrite_run_metadata(dst_run, replacements)
                    copied_runs += 1
                except OSError as exc:
                    import_warnings.append('历史批次 %s 复制失败：%s' % (run_entry.name, exc))
                    continue

        legacy_latest = legacy_data / 'latest_analysis.json'
        if legacy_latest.is_file() and (copied_runs > 0 or not la_file.is_file()):
            try:
                parsed_latest = json.loads(legacy_latest.read_text(encoding='utf-8'))
                rewritten_latest = _rewrite_legacy_paths(parsed_latest, replacements)
                rd = rewritten_latest.get('run_dir')
                if rd and Path(rd).is_dir():
                    core.atomic_json(la_file, rewritten_latest)
            except (OSError, ValueError):
                pass

        # 3. Migrate resource_policy.json if absent in target
        legacy_policy = legacy_data / 'resource_policy.json'
        target_policy = core.DATA / 'resource_policy.json'
        if legacy_policy.is_file() and not target_policy.is_file():
            try:
                shutil.copy2(legacy_policy, target_policy)
            except OSError:
                pass

        # 4. Migrate outputs/ deliverables (non-destructive: skip existing names)
        if legacy_root is not None:
            legacy_outputs = legacy_root / 'outputs'
            target_outputs = core.ROOT / 'outputs'
            if (resources.safe_child(legacy_outputs, legacy_root) is not None and legacy_outputs.is_dir()
                    and legacy_outputs.resolve() != target_outputs.resolve()):
                target_outputs.mkdir(parents=True, exist_ok=True)
                for out_entry in sorted(legacy_outputs.iterdir()):
                    if resources.safe_child(out_entry, legacy_outputs) is None:
                        continue
                    dst_out = target_outputs / out_entry.name
                    if resources.safe_child(dst_out, core.ROOT) is None or dst_out.exists():
                        continue
                    try:
                        if out_entry.is_dir():
                            _copy_legacy_tree(out_entry, dst_out)
                        elif out_entry.is_file():
                            shutil.copy2(out_entry, dst_out)
                        else:
                            continue
                        copied_outputs += 1
                    except OSError as exc:
                        import_warnings.append('历史交付物 %s 复制失败：%s' % (out_entry.name, exc))
                        continue

            # Legacy runtime/native_profile/ calibration anchors are no longer needed in fragment-sum mode.
            copied_profile = False

        committed = core.commit(base)
        core.atomic_json(core.DATA / 'directories.json', incoming_dirs)

    roi_count = sum(len(f.get('rois') or []) for f in committed.get('fields', []))
    return {
        'state': sample_registry.decorate(committed),
        'directories': directories.config(),
        'imported_from': str(legacy_data),
        'field_count': len(committed.get('fields', [])),
        'roi_count': roi_count,
        'copied_previews': copied_previews,
        'copied_runs': copied_runs,
        'copied_outputs': copied_outputs,
        'copied_profile': copied_profile,
        'warnings': import_warnings,
        'can_restore': has_restore_snapshot(),
        'can_restore_reset': has_restore_snapshot(),
    }


def pick_files(formats=None):
    """Open native Windows multi-file OpenFileDialog for .oib / .nd2 / .ims."""
    allowed = [f.lower() if f.startswith('.') else '.' + f.lower() for f in (formats or ['.oib', '.nd2', '.ims'])]
    allowed = [f for f in allowed if f in ('.oib', '.nd2', '.ims')] or ['.oib', '.nd2', '.ims']
    patterns = ';'.join('*' + ext for ext in allowed)
    label = ' / '.join(ext.lstrip('.').upper() for ext in allowed)
    flt = f'Microscopy Images ({label})|{patterns}|All Files (*.*)|*.*'

    token = uuid.uuid4().hex
    out_file = core.ROOT / 'runtime' / ('file_picker_' + token + '.json')
    out_file.parent.mkdir(parents=True, exist_ok=True)
    cfg = directories.config()
    initial = cfg['sources'][0]['path'] if cfg.get('sources') else str(core.ROOT.parent.parent)

    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.OpenFileDialog; "
        "$d.Multiselect = $true; "
        "$d.Title = '选择原始共聚焦图像文件'; "
        f"$d.Filter = '{flt}'; "
        "if (Test-Path -LiteralPath $env:MOAB2_PICK_INIT) { $d.InitialDirectory = $env:MOAB2_PICK_INIT }; "
        "$res = $d.ShowDialog(); "
        "if ($res -eq [System.Windows.Forms.DialogResult]::OK) { "
        "$obj = @{ cancelled = $false; paths = @($d.FileNames) } "
        "} else { $obj = @{ cancelled = $true; paths = @() } }; "
        "$obj | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath $env:MOAB2_PICK_OUT -Encoding UTF8"
    )
    env = os.environ.copy()
    env.update(
        TEMP=str(core.ROOT / 'runtime/temp'),
        TMP=str(core.ROOT / 'runtime/temp'),
        MOAB2_PICK_INIT=initial,
        MOAB2_PICK_OUT=str(out_file),
    )
    try:
        res = subprocess.run(
            ['powershell.exe', '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass', '-Command', ps],
            cwd=core.ROOT,
            env=env,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if res.returncode or not out_file.exists():
            raise RuntimeError('文件选择窗口未能打开：' + res.stderr.decode('utf-8', 'replace'))
        return json.loads(out_file.read_text(encoding='utf-8-sig'))
    finally:
        out_file.unlink(missing_ok=True)
