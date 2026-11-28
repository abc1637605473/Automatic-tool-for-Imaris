"""Connect the editor to a single native Imaris worker with saved-file verification."""
import copy
from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path
import core
import resources
from engine import local_env
from engine.prepare_run import prepare
from engine.verify_run import verify
from engine.native_paths import ensure_alias

ROOT = core.ROOT
LOCK = threading.Lock()
_HISTORY_CACHE_LOCK = threading.Lock()
_HISTORY_CACHE = {}
THREAD = None
LIVE = {'running': False}
STOP_EVENT = threading.Event()


def _read_json_safe(path, expect_dict=True):
    """Safely parse JSON without letting a single corrupt file break callers."""
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError) as exc:
        return None, str(exc)
    if expect_dict and not isinstance(data, dict):
        return None, 'JSON 根节点应为对象'
    return data, None


def _file_stat_sig(path):
    try:
        st = Path(path).stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _custom_run_id(folder):
    digest = hashlib.sha256(str(Path(folder).resolve()).encode('utf-8')).hexdigest()[:12]
    return 'custom_' + digest


def _is_valid_run_dir(folder):
    resolved = Path(folder).resolve()
    runs_dir = (core.DATA / 'runs').resolve()
    if resolved.parent == runs_dir:
        return resolved.is_dir()
    if resolved.name == 'batch':
        try:
            from engine import output_route
            output_route.checked(resolved)
            return resolved.is_dir()
        except ValueError:
            return False
    return False


def register_custom_run(folder):
    """Persist validated custom work/ output batches so status/history/repair can rediscover them."""
    from engine import output_route
    resolved = output_route.checked(folder).resolve()
    if resolved.name != 'batch':
        raise ValueError('自定义输出批次目录无效')
    run_id = _custom_run_id(resolved)
    reg_path = core.DATA / 'custom_runs.json'
    existing_raw, _ = _read_json_safe(reg_path, expect_dict=False)
    items = existing_raw if isinstance(existing_raw, list) else []
    filtered = [
        x for x in items
        if isinstance(x, dict) and x.get('id') != run_id and x.get('run_dir') != str(resolved)
    ]
    entry = {
        'id': run_id,
        'run_dir': str(resolved),
        'output_dir': str(resolved.parent),
        'created_at': core.now(),
    }
    filtered.insert(0, entry)
    core.atomic_json(reg_path, filtered[:100])
    return run_id


def _load_custom_runs():
    reg_path = core.DATA / 'custom_runs.json'
    if not reg_path.exists():
        return []
    raw, _ = _read_json_safe(reg_path, expect_dict=False)
    if not isinstance(raw, list):
        return []
    from engine import output_route
    valid = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict) or not item.get('run_dir'):
            continue
        try:
            folder = output_route.checked(item['run_dir']).resolve()
        except ValueError:
            continue
        if folder.name != 'batch' or not (folder / 'execution_manifest.json').is_file():
            continue
        rid = str(item.get('id') or _custom_run_id(folder))
        if rid in seen:
            continue
        seen.add(rid)
        valid.append({
            'id': rid,
            'run_dir': str(folder),
            'output_dir': str(folder.parent),
            'created_at': str(item.get('created_at') or ''),
        })
    return valid


def _validate_batch_state_struct(data):
    """Ensure parsed batch_state.json has expected dict/list/string shapes."""
    if not isinstance(data, dict):
        return False, '批次检查点根节点应为 JSON 对象'
    if 'status' in data and data['status'] is not None and not isinstance(data['status'], str):
        return False, '批次检查点 status 字段类型无效'
    fields = data.get('fields')
    if fields is not None:
        if not isinstance(fields, list):
            return False, '批次检查点 fields 应为列表'
        for item in fields:
            if not isinstance(item, dict) or not isinstance(item.get('source'), str) or not isinstance(item.get('id'), str):
                return False, '批次检查点视野条目格式无效'
    return True, None


def _inspect_run_status(directory):
    """Determine a run directory's status without raising on corrupt or structurally invalid files."""
    directory = Path(directory)
    final = directory / 'final_verified.json'
    batch = directory / 'batch_state.json'
    err = None
    if batch.exists():
        data, b_err = _read_json_safe(batch, expect_dict=True)
        if b_err:
            st_val = 'needs_repair'
            err = '[E_CORRUPT_BATCH_STATE] 批次检查点损坏：%s' % b_err
        else:
            ok_struct, struct_err = _validate_batch_state_struct(data)
            if not ok_struct:
                st_val = 'needs_repair'
                err = '[E_CORRUPT_BATCH_STATE] 批次检查点结构无效：%s' % struct_err
            else:
                st_val = data.get('status') or 'prepared'
    elif final.exists():
        _, f_err = _read_json_safe(final, expect_dict=True)
        if f_err:
            st_val = 'needs_repair'
            err = '[E_CORRUPT_FINAL_VERIFIED] 核验摘要损坏：%s' % f_err
        else:
            st_val = 'complete'
    else:
        st_val = 'prepared'
    return st_val, err


def _history_entry_for_dir(run_id_key, directory, extra=None):
    directory = Path(directory)
    files = ('execution_manifest.json', 'batch_state.json', 'final_verified.json', 'repair_state.json',
             'excel_publish_pending.json', 'delivery_publish_pending.json', 'excel_export_path.json')
    sig = tuple(_file_stat_sig(directory / name) for name in files)
    extra_sig = tuple(sorted((extra or {}).items()))
    cache_key = (str(directory.resolve()), run_id_key, extra_sig)
    with _HISTORY_CACHE_LOCK:
        hit = _HISTORY_CACHE.get(cache_key)
        if hit and hit['sig'] == sig:
            return copy.deepcopy(hit['entry'])

    st_val, inspect_err = _inspect_run_status(directory)
    entry = {'id': run_id_key, 'status': st_val}
    manifest, _ = _read_json_safe(directory / 'execution_manifest.json', expect_dict=True)
    if manifest and isinstance(manifest.get('method'), dict):
        from batch_runner import frozen_execution_profile
        entry.update(frozen_execution_profile(directory, manifest, verify_digests=False))
    rep = repair_status(directory)
    if rep:
        entry.update(rep)
    if inspect_err:
        entry['status'] = 'needs_repair'
        entry.setdefault('error', inspect_err)
    if extra:
        entry.update(extra)

    with _HISTORY_CACHE_LOCK:
        if len(_HISTORY_CACHE) >= 256:
            _HISTORY_CACHE.clear()
        _HISTORY_CACHE[cache_key] = {'sig': sig, 'entry': copy.deepcopy(entry)}
    return entry


def busy_locked():
    return bool(LIVE.get('running') or LIVE.get('starting') or LIVE.get('xt_check'))


def is_busy():
    with LOCK:
        return busy_locked()


@contextmanager
def idle_commit(message):
    # Commit guards take the batch lock before the project lock.
    with LOCK:
        if busy_locked():
            raise ValueError(message)
        yield


def run_exclusive_xt_check(check):
    with idle_commit('统计运行中，请先停止后再自检'):
        LIVE['xt_check'] = True
    try:
        return check()
    finally:
        with LOCK:
            LIVE.pop('xt_check', None)


def set_live(**kw):
    """Thread-safe update of LIVE state dict."""
    with LOCK:
        LIVE.update(kw)


def selection_signature(project, include_global_z=True):
    import sample_registry
    reviews = sample_registry.report(project)
    method = {
        k: project['method'][k]
        for k in ('roles', 'smooth_um', 'automatic_threshold', 'background_subtraction', 'split_touching_objects')
    }
    method.update(core.execution_method_profile(project.get('method'), project, default_legacy=True))
    selected = []
    for f in project['fields']:
        kept = [{'id': r['id'], 'roi': r['roi']} for r in f['rois'] if r['decision'] == 'keep']
        if f['status'] == 'selected' and kept:
            selected.append({
                'id': f['id'],
                'source_sha256': f['source_sha256'],
                'sample': f['sample'],
                'rois': kept,
                'sample_eligible': reviews[f['id']]['eligible'],
            })
    payload = {
        'method': method,
        'fields': selected,
    }
    if include_global_z:
        payload['global_z'] = project.get('z_policy', {}).get('range', [1, 9])
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def load_latest():
    p = core.DATA / 'latest_analysis.json'
    if not p.exists():
        return None
    data, _ = _read_json_safe(p, expect_dict=True)
    return data


def frozen_snapshot_signature(snapshot, manifest_path, include_global_z=True):
    from batch_runner import frozen_execution_profile

    path = Path(manifest_path)
    manifest, error = _read_json_safe(path, expect_dict=True)
    if error:
        return None
    profile = frozen_execution_profile(path.parent, manifest)
    return selection_signature({**snapshot, 'method': {**snapshot['method'], **profile}},
                               include_global_z=include_global_z)


def manifest_matches_eligible(project, manifest_path, allow_skipped=True):
    """Older frozen jobs must not bypass a newly introduced sample hold."""
    import sample_registry
    checks = sample_registry.report(project)
    by_field_id = {}
    by_path = {}
    expected = set()
    for f in project['fields']:
        if f['status'] != 'selected' or not checks[f['id']]['eligible']:
            continue
        f_keys = {
            f['id'] + '/' + r['id']
            for r in f['rois']
            if r['decision'] == 'keep'
        }
        if not f_keys:
            continue
        expected.update(f_keys)
        by_field_id[f['id']] = f_keys
        if f.get('path'):
            try:
                by_path[str(Path(f['path']).resolve())] = f_keys
            except OSError:
                pass
    if not expected:
        return False
    manifest, err = _read_json_safe(manifest_path, expect_dict=True)
    if err or not isinstance(manifest.get('approved'), list):
        return False
    if isinstance(manifest.get('method'), dict) or 'volume_aggregation' in manifest or 'mask_scope' in manifest:
        from batch_runner import frozen_execution_profile
        if frozen_execution_profile(Path(manifest_path).parent, manifest) != core.execution_method_profile(project.get('method'), project):
            return False
    try:
        keys = [r['key'] for r in manifest['approved']]
    except (KeyError, TypeError):
        return False
    if not keys or len(keys) != len(set(keys)):
        return False
    approved_set = set(keys)
    if approved_set == expected:
        return True
    skipped_items = manifest.get('skipped_completed') or []
    if not allow_skipped or not isinstance(skipped_items, list) or not skipped_items:
        return False
    if not approved_set.issubset(expected):
        return False
    skipped_keys = set()
    for item in skipped_items:
        if not isinstance(item, dict):
            return False
        matched = None
        if item.get('path'):
            try:
                matched = by_path.get(str(Path(item['path']).resolve()))
            except OSError:
                matched = None
        if matched is None and item.get('id'):
            matched = by_field_id.get(item['id'])
        if not matched:
            return False
        if matched & approved_set:
            return False
        skipped_keys.update(matched)
    return (approved_set | skipped_keys) == expected


def resolve_run(run_id=None):
    if not run_id:
        latest = load_latest()
        if not latest or not latest.get('run_dir'):
            return None
        folder = Path(latest['run_dir']).resolve()
        if not _is_valid_run_dir(folder):
            return None
        return folder
    rid = str(run_id)
    for item in _load_custom_runs():
        if item['id'] == rid:
            folder = Path(item['run_dir']).resolve()
            if folder.is_dir():
                return folder
    folder = (core.DATA / 'runs' / rid).resolve()
    if folder.parent != (core.DATA / 'runs').resolve() or not folder.is_dir():
        raise ValueError('[E_RUN_NOT_FOUND] 未知统计批次')
    return folder


def _invalidate_history_cache():
    with _HISTORY_CACHE_LOCK:
        _HISTORY_CACHE.clear()


def verify_batch(run_id=None):
    """Explicitly run deep completion & delivery integrity check on a target or historical batch."""
    if is_busy():
        raise ValueError('统计运行中，请先安全停止后再核验批次完整性')
    target_dir = resolve_run(run_id)
    if not target_dir or not _is_valid_run_dir(target_dir):
        raise ValueError('[E_RUN_NOT_FOUND] 未找到可核验的批次目录')
    target_dir = Path(target_dir).resolve()
    manifest_path = target_dir / 'execution_manifest.json'
    if not manifest_path.is_file():
        fv_obj, _ = _read_json_safe(target_dir / 'final_verified.json', expect_dict=True)
        fallback_manifest = target_dir / 'manifest.json'
        is_modern = (
            (target_dir / 'batch_state.json').exists()
            or (target_dir / 'field_jobs').exists()
            or (isinstance(fv_obj, dict) and fv_obj.get('batch_format') == 'field_queue_v1')
        )
        if (
            not is_modern
            and fallback_manifest.is_file()
            and isinstance(fv_obj, dict)
            and fv_obj.get('manifest_sha256') == core.sha256(fallback_manifest)
        ):
            manifest_path = fallback_manifest
        else:
            raise ValueError('[E_RECOVERY_BAD_MANIFEST] 该批次缺少执行清单，无法核验')
    rid = _custom_run_id(target_dir) if target_dir.name == 'batch' else target_dir.name
    from batch_runner import recover_ims_publications
    from completion_recovery import RecoveryError, ensure_complete, verify_single_field_job
    bs_path = target_dir / 'batch_state.json'
    fv_path = target_dir / 'final_verified.json'
    if bs_path.is_file() and not fv_path.is_file():
        bs_obj, bs_err = _read_json_safe(bs_path, expect_dict=True)
        if bs_err:
            raise ValueError('[E_CORRUPT_BATCH_STATE] 批次检查点损坏：%s' % bs_err)
        if bs_obj.get('status') != 'complete':
            recover_ims_publications(target_dir, bs_obj)
            from engine import verify_run
            damaged = []
            for item in (bs_obj.get('fields') or []):
                if not isinstance(item, dict) or item.get('status') not in ('complete', 'needs_repair'):
                    continue
                job = (target_dir / 'field_jobs' / item.get('id', '')).resolve()
                child = job / 'execution_manifest.json'
                try:
                    if not child.is_file():
                        raise ValueError('[E_RECOVERY_BAD_MANIFEST] 视野缺少执行清单')
                    child_obj = json.loads(child.read_text(encoding='utf-8'))
                    has_conv = all(
                        r.get('converted_source') and Path(r['converted_source']).is_file()
                        for r in (child_obj.get('approved') or [])
                    )
                    if has_conv:
                        verify_run.verify(child, update_latest=False)
                    else:
                        verify_single_field_job(job, child)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    damaged.append({
                        'id': item.get('id', ''),
                        'source': item.get('source', ''),
                        'image': item.get('image', ''),
                        'error': str(exc),
                    })
            if damaged:
                core.atomic_json(
                    target_dir / 'repair_state.json',
                    {
                        'status': 'needs_repair',
                        'error': damaged[0]['error'],
                        'damaged_fields': damaged,
                        'repairable': True,
                        'delivery_only': False,
                        'damaged_deliveries': [],
                    },
                )
                _invalidate_history_cache()
                return {
                    'verified': False,
                    'needs_repair': True,
                    'run_id': rid,
                    'repairable': True,
                    'delivery_only': False,
                    'damaged_fields': damaged,
                    'damaged_deliveries': [],
                    'error': damaged[0]['error'],
                }
            raise ValueError('[E_BATCH_INCOMPLETE] 该批次尚未完成全部视野，已完成视野核验正常，请点击“继续”完成剩余视野后再执行整批核验')
    try:
        rec_stats, rec_deliv, linked = ensure_complete(
            {'run_dir': str(target_dir), 'manifest': str(manifest_path)},
            repair_delivery=False,
        )
    except RecoveryError as exc:
        core.atomic_json(
            target_dir / 'repair_state.json',
            {
                'status': 'needs_repair',
                'error': str(exc),
                'damaged_fields': exc.damaged_fields,
                'repairable': exc.repairable,
                'delivery_only': exc.delivery_only,
                'damaged_deliveries': exc.damaged_deliveries,
            },
        )
        _invalidate_history_cache()
        return {
            'verified': False,
            'needs_repair': True,
            'run_id': rid,
            'repairable': exc.repairable,
            'delivery_only': exc.delivery_only,
            'damaged_fields': exc.damaged_fields,
            'damaged_deliveries': exc.damaged_deliveries,
            'error': str(exc),
        }
    (target_dir / 'repair_state.json').unlink(missing_ok=True)
    _invalidate_history_cache()
    resp = {
        'verified': True,
        'needs_repair': False,
        'run_id': rid,
        'recovered_statistics': bool(rec_stats),
        'recovered_delivery': bool(rec_deliv),
    }
    if linked:
        resp['existing_linked_files'] = linked
    return resp


def repair_status(folder):
    folder = Path(folder)
    marker = folder / 'repair_state.json'
    if marker.exists():
        data, err = _read_json_safe(marker, expect_dict=True)
        if err:
            return {'status': 'needs_repair', 'error': '[E_REPAIR_STATE] 修复状态文件损坏：%s' % err}
        data.setdefault('status', 'needs_repair')
        return data
    from completion_recovery import pending_delivery
    if pending_delivery(folder):
        return {'status': 'needs_repair', 'error': '[E_DELIVERY_PENDING] Excel 或 IMS 交付未完成，可继续交付',
                'repairable': True, 'delivery_only': True}
    return {}


def status(run_id=None):
    with LOCK:
        live_snap = copy.deepcopy(dict(LIVE))
    latest = load_latest()
    if latest and latest.get('run_dir') and not _is_valid_run_dir(latest['run_dir']):
        latest = None
    result = {**live_snap, 'latest': latest, 'results': [], 'history': [], 'field_states': []}
    import sample_registry
    checks = sample_registry.report(core.state())
    result['sample_review_pending_fields'] = sum(c['needs_review'] for c in checks.values())
    history_entries = []
    for directory in sorted((core.DATA / 'runs').glob('*'), reverse=True):
        if not directory.is_dir() or not (directory / 'execution_manifest.json').exists():
            continue
        history_entries.append(_history_entry_for_dir(directory.name, directory))
    for custom in _load_custom_runs():
        folder = Path(custom['run_dir'])
        history_entries.append(
            _history_entry_for_dir(
                custom['id'],
                folder,
                extra={'custom': True, 'output_dir': custom['output_dir']},
            )
        )
    result['history'] = history_entries
    if run_id:
        directory = resolve_run(run_id)
        st_val, inspect_err = _inspect_run_status(directory)
        latest = {
            'id': _custom_run_id(directory) if directory.name == 'batch' else directory.name,
            'run_dir': str(directory),
            'manifest': str(directory / 'execution_manifest.json'),
            'status': st_val,
        }
        if directory.name == 'batch':
            latest['output_dir'] = str(directory.parent)
        if inspect_err:
            latest['status'] = 'needs_repair'
            latest['error'] = inspect_err
        final = directory / 'final_verified.json'
        if final.exists():
            ver, ver_err = _read_json_safe(final, expect_dict=True)
            if ver is not None:
                latest['verification'] = ver
            elif ver_err and not latest.get('error'):
                latest['status'] = 'needs_repair'
                latest['error'] = '[E_CORRUPT_FINAL_VERIFIED] 核验摘要损坏：%s' % ver_err
        result['latest'] = latest
    elif latest and latest.get('run_dir'):
        ldir = Path(latest['run_dir'])
        latest['id'] = _custom_run_id(ldir) if ldir.name == 'batch' else ldir.name
        if ldir.name == 'batch':
            latest['output_dir'] = str(ldir.parent)
    if latest and latest.get('run_dir'):
        rep = repair_status(latest['run_dir'])
        latest.update(rep)
        folder = Path(latest['run_dir'])
        progress = folder / 'progress.json'
        if progress.exists():
            prog_data, _ = _read_json_safe(progress, expect_dict=True)
            if prog_data is not None:
                result['progress'] = prog_data
        r = folder / 'results.json'
        parts = []
        if r.exists():
            parts = [r]
        elif (folder / 'batch_state.json').exists():
            parts = list(folder.glob('field_jobs/*/results.json'))
        raw = []
        for part in parts:
            part_data, part_err = _read_json_safe(part, expect_dict=True)
            if part_data and isinstance(part_data.get('results'), list):
                raw.extend(part_data['results'])
            elif part_err and not latest.get('error'):
                latest['status'] = 'needs_repair'
                latest['error'] = '[E_CORRUPT_RESULTS] 统计结果文件损坏：%s' % part_err

        snapshot = folder / 'project_snapshot.json'
        saved, _ = _read_json_safe(snapshot, expect_dict=True) if snapshot.is_file() else (None, None)
        manifest_path = folder / 'execution_manifest.json'
        if not manifest_path.is_file():
            manifest_path = folder / 'manifest.json'
        manifest, _ = _read_json_safe(manifest_path, expect_dict=True) if manifest_path.is_file() else (None, None)
        manifest = manifest or {}
        raw = [x for x in raw if isinstance(x, dict) and isinstance(x.get('row'), dict)]
        report_rows = sample_registry.reporting_rows([x['row'] for x in raw], manifest, saved or {})
        approved = manifest.get('approved')
        frozen_rows = sample_registry.reporting_rows(
            [row for row in approved if isinstance(row, dict)], manifest, saved or {},
        ) if isinstance(approved, list) else []
        if frozen_rows or report_rows:
            result['statistical_unit'] = sample_registry.reporting_unit(frozen_rows or report_rows)
        frozen_by_source = {row.get('path'): row for row in frozen_rows if row.get('path')}

        def _ci_fields(x):
            st = x.get('stages') or {}
            cd68 = x.get('cd68_um3') if x.get('cd68_um3') is not None else (st.get('compartment') or {}).get('volume_um3')
            iba1 = x.get('iba1_um3') if x.get('iba1_um3') is not None else (st.get('cell') or {}).get('volume_um3')
            ratio = (
                x.get('cd68_iba1_ratio')
                if x.get('cd68_iba1_ratio') is not None
                else ((cd68 / iba1) if (iba1 and iba1 > 0 and cd68 is not None) else None)
            )
            return {'cd68_um3': cd68, 'iba1_um3': iba1, 'cd68_iba1_ratio': ratio}

        parsed_rows = []
        for x, row_meta in zip(raw, report_rows):
            parsed_rows.append({
                **{k: row_meta.get(k, '') for k in ('group', 'mouse_id', 'section_id', 'field_id', 'image')},
                'source': row_meta.get('path', ''),
                'roi_id': row_meta.get('candidate_id', ''),
                'engulfed_um3': x.get('engulfed_um3'),
                'total_um3': x.get('total_um3'),
                'percent': x.get('percent'),
                **_ci_fields(x),
                'valid': x.get('valid'),
            })
        result['results'] = parsed_rows
        if saved:
            if saved and isinstance(saved.get('fields'), list):
                try:
                    current = core.state()
                    result['matches_current_selection'] = (
                        selection_signature(saved) == selection_signature(current)
                        and manifest_matches_eligible(current, latest.get('manifest'), allow_skipped=True)
                    )
                    saved_reviews = sample_registry.report(saved)
                    done = {row['source'] for row in result['results']}
                    result['field_states'] = [
                        {
                            **(f.get('sample') or {}),
                            'image': f.get('name', ''),
                            'source': f.get('path', ''),
                            'status': (
                                'complete'
                                if f.get('path') in done
                                else 'needs_review'
                                if saved_reviews[f['id']]['needs_review']
                                else 'source_alternative'
                                if saved_reviews[f['id']]['source_alternative']
                                else f.get('status', 'unreviewed')
                            ),
                            'roi_count': len(f.get('rois') or ()),
                        }
                        for f in saved['fields']
                        if isinstance(f, dict) and isinstance(f.get('id'), str)
                    ]
                except (TypeError, KeyError, ValueError, AttributeError):
                    if not latest.get('error'):
                        latest['status'] = 'needs_repair'
                        latest['error'] = '[E_CORRUPT_SNAPSHOT] 历史批次快照结构无效'
        damaged_by_id = {
            d.get('id'): d.get('error')
            for d in (latest.get('damaged_fields') or ())
            if isinstance(d, dict) and d.get('id')
        }
        damaged_by_src = {
            d.get('source'): d.get('error')
            for d in (latest.get('damaged_fields') or ())
            if isinstance(d, dict) and d.get('source')
        }
        batch = folder / 'batch_state.json'
        if batch.exists():
            batch_data, batch_err = _read_json_safe(batch, expect_dict=True)
            ok_struct, struct_err = _validate_batch_state_struct(batch_data) if batch_data is not None else (False, batch_err)
            if ok_struct and isinstance(batch_data.get('fields'), list):
                result['batch'] = batch_data
                for bf in result['batch']['fields']:
                    frozen_row = frozen_by_source.get(bf.get('source'))
                    if frozen_row is not None and 'mouse_id' in frozen_row:
                        bf['mouse_id'] = frozen_row['mouse_id']
                    if bf.get('id') in damaged_by_id:
                        bf['status'] = 'needs_repair'
                        bf['error'] = damaged_by_id[bf['id']]
                by = {f['source']: f for f in result['batch']['fields']}
                for f in result['field_states']:
                    if f['source'] in by:
                        f.update(by[f['source']])
                    elif f['source'] in damaged_by_src:
                        f['status'] = 'needs_repair'
                        f['error'] = damaged_by_src[f['source']]
                result['resources'] = result['batch'].get('resources')
            elif (batch_err or struct_err) and not latest.get('error'):
                latest['status'] = 'needs_repair'
                latest['error'] = '[E_CORRUPT_BATCH_STATE] 批次检查点损坏：%s' % (batch_err or struct_err)
        if not result.get('resources'):
            result['resources'] = resources.sample(full=True)
    if not result.get('resources'):
        result['resources'] = resources.sample(full=True)
    try:
        from batch_runner import find_completed_paths
        result['source_errors'] = []
        result['completed_sources'] = sorted(
            find_completed_paths(core.state(), verify_hashes=False, source_errors=result['source_errors'])
        )
    except Exception:
        result['completed_sources'] = []
    return result


def native_windows():
    from engine.calibration import native_windows as _nw
    return _nw(restore_minimized=False)


def command(mode, manifest, logname):
    manifest = Path(manifest)
    batch_root = manifest.parent.parent.parent
    if (batch_root / 'batch_state.json').exists():
        from batch_runner import worker
        state = json.loads((batch_root / 'batch_state.json').read_text(encoding='utf-8'))
        worker(mode, manifest, batch_root, state, LIVE, stop_event=STOP_EVENT, live_lock=LOCK)
        if (STOP_EVENT.is_set() or (batch_root / 'STOP_REQUESTED').exists()) and mode != 'release':
            raise InterruptedError('已请求安全停止')
        return
    cfg = local_env.load_config(persist=True)
    env = os.environ.copy()
    env.update(TEMP=cfg['temp'], TMP=cfg['temp'], PYTHONDONTWRITEBYTECODE='1', MOAB2_DATA_DIR=str(core.DATA))
    out = Path(manifest).parent
    with (out / logname).open('a', encoding='utf-8') as f:
        try:
            result = subprocess.run(
                [cfg['python37'], '-B', '-X', 'utf8', str(ROOT / 'engine/xt_worker.py'), mode, '--manifest', str(manifest), '--app-id', '0'],
                cwd=ROOT,
                env=env,
                stdout=f,
                stderr=subprocess.STDOUT,
                timeout=7200,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError('[E_XT_TIMEOUT] Imaris 单任务执行超时（超过 7200 秒），已保留日志：' + str(out / logname))
    if result.returncode:
        raise RuntimeError('[E_XT_FAILED] Imaris 执行失败，检查点和日志已保留：' + str(out / logname))


def ensure_native_session(manifest):
    try:
        u = ctypes.windll.user32
        k = ctypes.windll.kernel32
        buf = ctypes.create_unicode_buffer(256)
        needed = ctypes.c_ulong()
        if u.GetUserObjectInformationW(u.GetThreadDesktop(k.GetCurrentThreadId()), 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            if buf.value.startswith('exebox-'):
                raise RuntimeError(
                    '[E_ISOLATED_DESKTOP] 当前后端服务运行在后台隔离桌面(%s)而非您的主屏幕，无法在桌面上拉起 Imaris 窗口。'
                    '请双击文件夹中的【启动选区工具.cmd】从主桌面重新打开工具后再点击开始统计。' % buf.value
                )
    except RuntimeError:
        raise
    except Exception:
        pass
    windows = native_windows()
    p = ROOT / 'runtime/native_session.json'
    if len(windows) > 1:
        raise ValueError('[E_MULTI_IMARIS] 检测到多个 Imaris 窗口，请保留本工具实例后重试')
    old, read_error = _read_json_safe(p, expect_dict=True)
    if p.exists() and read_error:
        raise ValueError('[E_IMARIS_OWNER] 受管 Imaris 会话记录无法读取，请关闭 Imaris 后检查记录：' + read_error)
    old = old or {}
    ensure_alias(allow_fallback=True)
    cfg = local_env.load_config(persist=True)
    local_env.check_xt_python(cfg)
    if not local_env.is_valid_imaris_install(cfg.get('imaris_install')):
        raise ValueError('[E_IMARIS_PATH] 未找到有效的 Imaris 10.1 安装目录，请先在统计页面设置 Imaris 路径')
    launched_fresh = False
    owned_pid = old.get('pid')
    owned_creation = old.get('creation_filetime')
    has_owner = type(owned_pid) is int and owned_pid > 0 and type(owned_creation) is int and owned_creation > 0
    actual_creation = _process_creation_filetime(owned_pid) if has_owner else 0
    if not windows and actual_creation is None:
        raise RuntimeError('[E_IMARIS_OWNER] 无法确认上次启动的 Imaris 是否已退出，暂缓启动新实例')
    if not windows and (not has_owner or actual_creation != owned_creation):
        # A GUI child can inherit the PowerShell stdout pipe and hold it open until it exits.
        scratch = ROOT / 'runtime' / 'temp'
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=scratch) as launch_log:
            try:
                proc = subprocess.run(
                    ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ROOT / 'Start-Imaris-Local.ps1'), '-ManagedJson'],
                    cwd=ROOT, stdout=launch_log, stderr=subprocess.STDOUT, timeout=60,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError('[E_IMARIS_START_TIMEOUT] 启动受管 Imaris 超时（超过 60 秒），请检查系统权限或 Imaris 路径') from exc
            launch_log.seek(0)
            output = launch_log.read().decode('utf-8', 'replace')
        if proc.returncode:
            raise RuntimeError(output)
        try:
            launch = json.loads(output.strip().splitlines()[-1])
            owned_pid = int(launch['ProcessId'])
            owned_creation = int(launch['StartFileTime'])
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            raise RuntimeError('[E_IMARIS_OWNER] 无法确认启动的 Imaris 进程身份') from exc
        if owned_pid <= 0 or owned_creation <= 0 or _process_creation_filetime(owned_pid) != owned_creation:
            raise RuntimeError('[E_IMARIS_OWNER] 无法核实启动的 Imaris 进程身份')
        old = {'pid': owned_pid, 'creation_filetime': owned_creation, 'status': 'starting', 'started_at': core.now()}
        core.atomic_json(p, old)
        launched_fresh = True
    if not windows:
        for _ in range(80):
            windows = native_windows()
            if windows:
                break
            time.sleep(0.25)
        time.sleep(1.0)
    if not windows:
        raise RuntimeError('[E_WIN_NOT_READY] Imaris 主窗口未就绪')
    if (len(windows) != 1 or type(owned_pid) is not int or windows[0]['pid'] != owned_pid
            or type(owned_creation) is not int or owned_creation <= 0
            or _process_creation_filetime(owned_pid) != owned_creation):
        raise ValueError('[E_UNMANAGED_IMARIS] 无法证明当前 Imaris 由本工具启动，请保存并关闭后由工具启动')
    ready = False
    probe_deadline = time.monotonic() + 45
    for _ in range(15):
        remaining = probe_deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            probe = subprocess.run(
                [cfg['python37'], '-B', '-X', 'utf8', str(ROOT / 'engine/xt_worker.py'), 'inspect'],
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=min(10, remaining),
            )
            try:
                apps = json.loads(probe.stdout)
                ready = probe.returncode == 0 and isinstance(apps, list) and any(
                    isinstance(app, dict) and app.get('app_id') == 0 for app in apps)
            except (ValueError, TypeError):
                ready = False
        except subprocess.TimeoutExpired:
            ready = False
        if ready:
            break
        time.sleep(0.35)
    if not ready:
        raise RuntimeError('[E_XT_NOT_READY] ImarisXT 连接尚未就绪，未提交建面')
    if launched_fresh:
        time.sleep(1.5)
    session_data = dict(old) if isinstance(old, dict) else {}
    session_data.update(
        pid=owned_pid,
        creation_filetime=owned_creation,
        hwnd=windows[0]['hwnd'],
        client_size=windows[0]['client_size'],
        aggregation_mode='fragment_sum',
        status='ready',
        verified_at=core.now(),
    )
    core.atomic_json(p, session_data)


def _pid_alive(pid):
    if not pid or os.name != 'nt':
        return False
    try:
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.GetExitCodeProcess.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            return bool(k.GetExitCodeProcess(h, ctypes.byref(code)) and code.value == 259)
        finally:
            k.CloseHandle(h)
    except Exception:
        return False


def _process_creation_filetime(pid):
    """Return creation FILETIME, zero for an absent PID, or None if its identity is unreadable."""
    if not pid or os.name != 'nt':
        return None
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return 0 if ctypes.get_last_error() == 87 else None
    try:
        exit_code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return None
        if exit_code.value != 259:
            return 0
        created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                      ctypes.byref(system), ctypes.byref(user)):
            return None
        return (created.dwHighDateTime << 32) | created.dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def recycle_native_session(reason='', force_kill=False, idle_file=None):
    session_path = ROOT / 'runtime' / 'native_session.json'
    old, _ = _read_json_safe(session_path, expect_dict=True)
    old = old or {}
    pid = old.get('pid')
    expected = old.get('creation_filetime')
    if type(pid) is not int or type(expected) is not int or pid <= 0 or expected <= 0:
        raise RuntimeError('[E_IMARIS_OWNER] 无法证明 Imaris 进程归属，已保留当前会话')
    actual = _process_creation_filetime(pid)
    if actual is None:
        raise RuntimeError('[E_IMARIS_OWNER] 无法确认 Imaris 进程状态，已保留当前会话')
    if actual == expected:
        if force_kill or not idle_file:
            raise RuntimeError('[E_IMARIS_RECYCLE_UNSAFE] Imaris 仍在使用当前场景，已保留检查点并暂停')
        cfg = local_env.load_config(persist=False)
        try:
            subprocess.run(
                [cfg['python37'], '-B', '-X', 'utf8', str(ROOT / 'engine/xt_worker.py'),
                 'quit', '--app-id', '0', '--idle-file', str(idle_file)],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=25,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            actual = _process_creation_filetime(pid)
            if actual is not None and actual != expected:
                break
            time.sleep(0.3)
        if actual is None or actual == expected:
            raise RuntimeError('[E_IMARIS_RECYCLE_TIMEOUT] 未确认受管 Imaris 已退出，已保留当前会话')
    for name in ('pid', 'hwnd', 'creation_filetime', 'status', 'started_at'):
        old.pop(name, None)
    core.atomic_json(session_path, old)
    return {'recycled': True, 'reason': str(reason)}


def prepare_field_repair(folder, damaged_fields):
    """Reset ONLY damaged fields in an interrupted/damaged complete batch while preserving intact fields."""
    from batch_runner import IMS_PUBLICATION

    folder = Path(folder).resolve()
    damaged_ids = {d.get('id') for d in damaged_fields if isinstance(d, dict) and d.get('id')}
    damaged_sources = {d.get('source') for d in damaged_fields if isinstance(d, dict) and d.get('source')}
    if not damaged_ids and not damaged_sources:
        raise ValueError('未识别到可修复的受损视野')
    state_path = folder / 'batch_state.json'
    state, err = _read_json_safe(state_path, expect_dict=True)
    if err or not isinstance(state.get('fields'), list):
        raise ValueError('缺少可修复的批次检查点：%s' % (err or state_path))
    reset_ids = []
    for item in state['fields']:
        if item.get('id') in damaged_ids or item.get('source') in damaged_sources:
            item['status'] = 'queued'
            item['error'] = None
            item['reused'] = False
            reset_ids.append(item['id'])
            job = folder / 'field_jobs' / item['id']
            if job.is_dir():
                for fname in ('execution_manifest.json', 'results.json', 'final_verified.json', 'preflight.json',
                              'worker_completed.json', 'released.json', IMS_PUBLICATION):
                    (job / fname).unlink(missing_ok=True)
                for p in (
                    list(job.glob('*/field_verified.json'))
                    + list(job.glob('*/field_pending_verification.json'))
                    + list(job.glob('*/saved_metadata.json'))
                    + list(job.glob('*/provisional.json'))
                ):
                    p.unlink(missing_ok=True)
    if not reset_ids:
        raise ValueError('未在检查点中找到对应受损视野')
    state['pending_repair_fields'] = list(reset_ids)
    state['replace_delivery_fields'] = list(reset_ids)
    state['repaired_fields'] = list(reset_ids)
    state['status'] = 'queued'
    state.pop('error', None)
    core.atomic_json(state_path, state)
    for fname in ('final_verified.json', 'results.json', 'repair_state.json'):
        (folder / fname).unlink(missing_ok=True)
    manifest_file = folder / 'execution_manifest.json'
    prev_latest = load_latest()
    is_default_run = folder.parent == (core.DATA / 'runs').resolve()
    points_here = bool(prev_latest and prev_latest.get('run_dir') and Path(prev_latest['run_dir']).resolve() == folder)
    if is_default_run or points_here:
        latest_entry = {'run_dir': str(folder), 'manifest': str(manifest_file), 'status': 'queued'}
        if prev_latest and points_here and prev_latest.get('output_dir'):
            latest_entry['output_dir'] = prev_latest['output_dir']
        elif folder.name == 'batch':
            latest_entry['output_dir'] = str(folder.parent)
        core.atomic_json(core.DATA / 'latest_analysis.json', latest_entry)
    return str(manifest_file)


def _verify_resumed_sources(current, manifest_path):
    """Force full SHA-256 verification on all sources before resuming any batch checkpoint."""
    import sample_registry
    eligible = sample_registry.report(current)
    for f in current['fields']:
        if f['status'] == 'selected' and eligible[f['id']]['eligible'] and any(r['decision'] == 'keep' for r in f['rois']):
            core.unchanged(f, full=True)
    manifest_obj, m_err = _read_json_safe(manifest_path, expect_dict=True)
    if m_err or not isinstance(manifest_obj.get('approved'), list):
        raise ValueError('[E_RESUME_MANIFEST] 续跑执行清单损坏，无法继续：%s' % (m_err or manifest_path))
    checked_pairs = set()
    for row in manifest_obj['approved']:
        if not isinstance(row, dict):
            continue
        p_str = row.get('path')
        digest = row.get('source_sha256')
        if p_str and digest and (p_str, digest) not in checked_pairs:
            p = Path(p_str)
            if not p.is_file() or core.sha256(p) != digest:
                raise ValueError('[E_SOURCE_CHANGED] 源文件与冻结清单指纹不一致，已阻止续跑：%s' % (row.get('image') or p.name))
            checked_pairs.add((p_str, digest))


def start(skip_completed=True, output_dir=None, continue_on_error=True, repair=False, run_id=None):
    global THREAD
    with LOCK:
        if LIVE.get('xt_check'):
            raise ValueError('ImarisXT 正在自检，请完成后再开始跑批')
        if busy_locked():
            return {'already_running': True}
        STOP_EVENT.clear()
        LIVE['starting'] = True
    try:
        with core.LOCK:
            current = copy.deepcopy(core.state())
        latest = load_latest()
        routed_manifest = None
        if repair:
            target_dir = None
            if run_id:
                try:
                    target_dir = resolve_run(run_id).resolve()
                except ValueError as exc:
                    raise ValueError('[E_REPAIR_TARGET_MISMATCH] 指定的修复批次不存在：%s' % run_id) from exc
            if output_dir:
                from engine import output_route
                skip_completed = False
                existing_out = output_route.existing_batch(output_dir)
                if existing_out is None:
                    raise ValueError('[E_REPAIR_TARGET_MISMATCH] 指定的修复目标目录为空，未找到可修复批次，已拒绝新建任务')
                existing_out = existing_out.resolve()
                if target_dir is not None and existing_out != target_dir:
                    raise ValueError('[E_REPAIR_TARGET_MISMATCH] 修复目标批次与指定的输出目录不一致，已拒绝执行')
                target_dir = existing_out
            if target_dir is None:
                if not latest or not latest.get('run_dir') or not _is_valid_run_dir(latest['run_dir']):
                    raise ValueError('[E_REPAIR_TARGET_MISMATCH] 未找到可修复的批次记录')
                target_dir = Path(latest['run_dir']).resolve()
            if not (target_dir / 'execution_manifest.json').is_file():
                raise ValueError('[E_REPAIR_TARGET_MISMATCH] 修复目标目录缺少执行清单：%s' % target_dir)
            from completion_recovery import ensure_complete, pending_delivery
            if pending_delivery(target_dir):
                manifest_path = target_dir / 'execution_manifest.json'
                recovered, delivered, linked = ensure_complete(
                    {'run_dir': str(target_dir), 'manifest': str(manifest_path)},
                    repair_delivery=True, recover_excel_pending=True,
                )
                _invalidate_history_cache()
                return {'reused_complete': True, 'recovered_statistics': recovered,
                        'recovered_delivery': delivered, 'existing_linked_files': linked,
                        'path': str(target_dir)}
            if target_dir.name == 'batch':
                register_custom_run(target_dir)
            st_val, _ = _inspect_run_status(target_dir)
            latest = {
                'id': _custom_run_id(target_dir) if target_dir.name == 'batch' else target_dir.name,
                'run_dir': str(target_dir),
                'manifest': str(target_dir / 'execution_manifest.json'),
                'status': st_val,
            }
            if target_dir.name == 'batch':
                latest['output_dir'] = str(target_dir.parent)
            snapshot = target_dir / 'project_snapshot.json'
            snap_obj, _ = _read_json_safe(snapshot, expect_dict=True) if snapshot.exists() else (None, 'missing')
            allow_skip_match = False if (output_dir or target_dir.name == 'batch') else True
            if (
                not snap_obj
                or selection_signature(current, include_global_z=False) != frozen_snapshot_signature(snap_obj, latest['manifest'], include_global_z=False)
                or not manifest_matches_eligible(current, latest['manifest'], allow_skipped=allow_skip_match)
            ):
                raise ValueError('[E_REPAIR_TARGET_MISMATCH] 待修复批次与当前选区或方法方案不一致，无法直接修复')
        elif output_dir:
            from engine import output_route
            skip_completed = False
            existing_batch = output_route.existing_batch(output_dir)
            if existing_batch is not None:
                register_custom_run(existing_batch)
                st_val, _ = _inspect_run_status(existing_batch)
                latest = {
                    'id': _custom_run_id(existing_batch),
                    'run_dir': str(existing_batch),
                    'manifest': str(existing_batch / 'execution_manifest.json'),
                    'status': st_val,
                    'output_dir': str(existing_batch.parent),
                }
                snapshot = existing_batch / 'project_snapshot.json'
                snap_obj, _ = _read_json_safe(snapshot, expect_dict=True) if snapshot.exists() else (None, 'missing')
                if not snap_obj or selection_signature(current) != frozen_snapshot_signature(snap_obj, latest['manifest']) or not manifest_matches_eligible(current, latest['manifest'], allow_skipped=False):
                    raise ValueError('指定的输出目录已有不同选区的批次记录，请更换新的空目录或恢复对应选区后再继续')
            else:
                latest = None
        elif latest and (not latest.get('run_dir') or Path(latest['run_dir']).resolve().parent != (core.DATA / 'runs').resolve()):
            latest = None
        if not current['method'].get('confirmed'):
            raise ValueError('请先确认本任务的通道与参数方案')
        core.validate_method(current['method'], current['fields'])
        if latest and latest.get('status') == 'complete':
            snapshot = Path(latest['run_dir']) / 'project_snapshot.json'
            snap_obj, _ = _read_json_safe(snapshot, expect_dict=True) if snapshot.exists() else (None, 'missing')
            allow_skip_match = (True if not (output_dir or latest.get('output_dir')) else False) if repair else skip_completed
            inc_gz = not repair
            if (
                snap_obj
                and selection_signature(current, include_global_z=inc_gz) == frozen_snapshot_signature(snap_obj, latest['manifest'], include_global_z=inc_gz)
                and manifest_matches_eligible(current, latest.get('manifest'), allow_skipped=allow_skip_match)
            ):
                import sample_registry
                eligible = sample_registry.report(current)
                for f in current['fields']:
                    if f['status'] == 'selected' and eligible[f['id']]['eligible']:
                        core.unchanged(f, full=True)
                from completion_recovery import RecoveryError, ensure_complete
                try:
                    recovered, recovered_delivery, linked = ensure_complete(latest, repair_delivery=False)
                except RecoveryError as exc:
                    core.atomic_json(
                        Path(latest['run_dir']) / 'repair_state.json',
                        {
                            'status': 'needs_repair',
                            'error': str(exc),
                            'damaged_fields': exc.damaged_fields,
                            'repairable': exc.repairable,
                            'delivery_only': exc.delivery_only,
                            'damaged_deliveries': exc.damaged_deliveries,
                        },
                    )
                    if not repair:
                        raise ValueError('已完成批次的统计或核验文件需要修复：%s' % exc) from exc
                    if exc.delivery_only:
                        delivery_meta = {}
                        rec_stats, rec_deliv, linked_now = ensure_complete(latest, repair_delivery=True, delivery_meta=delivery_meta)
                        (Path(latest['run_dir']) / 'repair_state.json').unlink(missing_ok=True)
                        resp = {'reused_complete': True, 'recovered_delivery': bool(rec_deliv), 'path': latest['run_dir']}
                        if rec_stats:
                            resp['recovered_statistics'] = True
                        if linked_now:
                            resp['existing_linked_files'] = linked_now
                        if delivery_meta.get('quarantined_conflicts'):
                            resp['quarantined_conflicts'] = delivery_meta['quarantined_conflicts']
                        return resp
                    if not exc.repairable or not exc.damaged_fields:
                        raise ValueError('该批次缺少可按视野修复的检查点信息：%s' % exc) from exc
                    cfg = local_env.load_config(persist=True)
                    if not local_env.is_valid_imaris_install(cfg.get('imaris_install')):
                        raise ValueError('未检测到有效的 Imaris 10.1 安装目录，请先在统计页面设置 Imaris 安装目录')
                    routed_manifest = prepare_field_repair(latest['run_dir'], exc.damaged_fields)
                    latest['manifest'] = routed_manifest
                    latest['status'] = 'queued'
                except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, RuntimeError) as exc:
                    core.atomic_json(Path(latest['run_dir']) / 'repair_state.json', {'status': 'needs_repair', 'error': str(exc), 'repairable': False})
                    raise ValueError('已完成批次的统计或核验文件需要修复：%s' % exc) from exc
                else:
                    (Path(latest['run_dir']) / 'repair_state.json').unlink(missing_ok=True)
                    response = {'reused_complete': True, 'path': latest['run_dir']}
                    if recovered:
                        response['recovered_statistics'] = True
                    if recovered_delivery:
                        response['recovered_delivery'] = True
                    if linked:
                        response['existing_linked_files'] = linked
                    return response
        from batch_runner import find_completed_paths, prepare_batch
        resume_latest = bool(routed_manifest)
        if not resume_latest and latest and latest.get('status') != 'complete':
            folder = Path(latest['run_dir'])
            snapshot = folder / 'project_snapshot.json'
            snap_obj, _ = _read_json_safe(snapshot, expect_dict=True) if snapshot.exists() else (None, 'missing')
            allow_skip_resume = (True if not (output_dir or latest.get('output_dir')) else False) if repair else skip_completed
            inc_gz_resume = not repair
            if (
                snap_obj
                and selection_signature(current, include_global_z=inc_gz_resume) == frozen_snapshot_signature(snap_obj, latest['manifest'], include_global_z=inc_gz_resume)
                and manifest_matches_eligible(current, latest.get('manifest'), allow_skipped=allow_skip_resume)
            ):
                resume_latest = True
                if output_dir or repair:
                    routed_manifest = latest.get('manifest')
        if repair and not resume_latest:
            raise ValueError('[E_REPAIR_TARGET_MISMATCH] 未找到与当前选区匹配的待修复批次检查点，已拒绝创建新批次')
        if resume_latest and latest:
            _verify_resumed_sources(current, routed_manifest or latest.get('manifest'))
        if repair and latest and latest.get('status') != 'complete':
            rep_info = repair_status(latest['run_dir'])
            if rep_info.get('repairable') and rep_info.get('damaged_fields'):
                cfg_chk = local_env.load_config(persist=True)
                if not local_env.is_valid_imaris_install(cfg_chk.get('imaris_install')):
                    raise ValueError('未检测到有效的 Imaris 10.1 安装目录，请先在统计页面设置 Imaris 安装目录')
                routed_manifest = prepare_field_repair(latest['run_dir'], rep_info['damaged_fields'])
                latest['manifest'] = routed_manifest
                latest['status'] = 'queued'
        if not resume_latest and skip_completed:
            import sample_registry
            eligible = sample_registry.report(current)
            selected_paths = {str(Path(f['path']).resolve()) for f in current['fields'] if f['status'] == 'selected' and eligible[f['id']]['eligible'] and any(r['decision'] == 'keep' for r in f['rois'])}
            # Fast metadata pre-check first; only perform full SHA-256 verification synchronously when all selected fields appear done
            fast_done = find_completed_paths(current, verify_hashes=False)
            if selected_paths and selected_paths.issubset(fast_done):
                done_paths = find_completed_paths(current, verify_hashes=True)
                if selected_paths.issubset(done_paths):
                    raise ValueError('当前所选的 %d 个视野均已重构并完成数据输出，无需重复统计（如需合并全量重导 Excel，请取消勾选“跳过已重构并出数的视野”）' % len(selected_paths))
        cfg = local_env.load_config(persist=True)
        if not local_env.is_valid_imaris_install(cfg.get('imaris_install')):
            raise ValueError('未检测到有效的 Imaris 10.1 安装目录，请先在统计页面设置 Imaris 安装目录')
        if output_dir and not routed_manifest:
            routed_manifest = prepare_batch(output_dir=output_dir, project_snapshot=current)
        with LOCK:
            LIVE.clear()
            LIVE.update(
                running=True,
                stage='核验源文件指纹与准备选区快照',
                error=None,
                run_dir=str(Path(routed_manifest).parent) if routed_manifest else (str(latest['run_dir']) if resume_latest and latest else ''),
            )
    finally:
        with LOCK:
            LIVE.pop('starting', None)

    def run(latest=latest, frozen_project=current, initial_manifest=routed_manifest, do_resume=resume_latest):
        manifest = initial_manifest
        final_live = {'running': False, 'run_dir': ''}
        try:
            ensure_alias()
            if STOP_EVENT.is_set():
                raise InterruptedError('已请求安全停止')
            if not manifest and do_resume and latest:
                manifest = latest.get('manifest')
            if not manifest:
                set_live(stage='核验源文件 SHA-256 指纹与历史完成状态')
                manifest = prepare_batch(skip_completed=skip_completed, output_dir=output_dir, project_snapshot=frozen_project)
            run_folder = Path(manifest).parent
            set_live(run_dir=str(run_folder))
            if STOP_EVENT.is_set():
                (run_folder / 'STOP_REQUESTED').write_text(core.now(), encoding='utf-8')
                raise InterruptedError('已请求安全停止')
            stop_file = run_folder / 'STOP_REQUESTED'
            if stop_file.exists():
                stop_file.unlink()
            if (run_folder / 'batch_state.json').exists():
                from batch_runner import run as run_batch
                outcome = run_batch(
                    manifest,
                    ensure_native_session,
                    LIVE,
                    stop_event=STOP_EVENT,
                    continue_on_error=continue_on_error,
                    max_field_retries=2,
                    live_lock=LOCK,
                    recycle_session=recycle_native_session,
                )
                if isinstance(outcome, dict) and outcome.get('paused'):
                    final_live = {'running': False, 'run_dir': '', 'stage': 'Imaris 会话已暂停，可从检查点继续', 'error': outcome['error']}
                elif isinstance(outcome, dict) and outcome.get('partial_failed'):
                    final_live = {'running': False, 'run_dir': '', 'stage': '部分视野已完成并保留检查点，存在失败视野可重试', 'error': outcome.get('error')}
                else:
                    final_live = {'running': False, 'run_dir': '', 'stage': '批量完成并通过核验、已导出 Excel'}
                return
            if not (run_folder / 'worker_completed.json').exists():
                from batch_runner import set_keep_awake
                set_keep_awake(True)
                try:
                    set_live(stage='核实当前 Imaris 会话')
                    ensure_native_session(manifest)
                    set_live(stage='执行串联掩膜统计')
                    command('run', manifest, 'worker.log')
                finally:
                    set_keep_awake(False)
            set_live(stage='回读结果核验')
            verify(manifest)
            final_live = {'running': False, 'run_dir': '', 'stage': '已完成并通过核验'}
        except Exception as exc:
            requested = bool(
                STOP_EVENT.is_set()
                or (manifest and (Path(manifest).parent / 'STOP_REQUESTED').exists())
            )
            if not manifest:
                final_live = {
                    'running': False,
                    'run_dir': '',
                    'stage': '已安全停止' if requested else '新批次准备失败，已有结果保留',
                    'error': None if requested else str(exc),
                }
                return
            latest_rec = load_latest()
            if latest_rec and Path(latest_rec['run_dir']).resolve() == Path(manifest).parent.resolve():
                try:
                    verify(latest_rec['manifest'], allow_incomplete=True)
                except Exception:
                    pass
                latest_rec.update(status='stopped' if requested else 'failed', error=None if requested else str(exc))
                core.atomic_json(core.DATA / 'latest_analysis.json', latest_rec)
            final_live = {
                'running': False,
                'run_dir': '',
                'stage': '已安全停止' if requested else '已停止，保留检查点',
                'error': None if requested else str(exc),
            }
        finally:
            set_live(**final_live)

    THREAD = threading.Thread(target=run, daemon=True)
    THREAD.start()
    return {'started': True, 'run_dir': str(Path(routed_manifest).parent)} if routed_manifest else {'started': True}


def stop():
    with LOCK:
        live_dir = LIVE.get('run_dir')
        was_running = bool(LIVE.get('running'))
        was_starting = bool(LIVE.get('starting'))
    if not was_running and not was_starting:
        return {'requested': False}
    STOP_EVENT.set()
    targets = set()
    if live_dir and Path(live_dir).is_dir():
        targets.add(Path(live_dir).resolve())
    elif was_running and not was_starting:
        latest = load_latest()
        if latest and latest.get('run_dir') and Path(latest['run_dir']).is_dir():
            targets.add(Path(latest['run_dir']).resolve())
    for folder in targets:
        try:
            (folder / 'STOP_REQUESTED').write_text(core.now(), encoding='utf-8')
        except OSError:
            pass
    return {'requested': True}
