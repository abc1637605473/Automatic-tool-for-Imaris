"""One field at a time: prepare, run, release, verify, checkpoint and clean scratch."""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
import core
import resources
from sample_registry import reporting_rows, reporting_unit
from engine import local_env
from engine.prepare_run import convert
from engine.verify_run import verify


def frozen_execution_profile(folder, manifest, *, verify_digests=True):
    """Infer the method of early v0.5 runs from their verified records when the manifest has no tags."""
    method = manifest.get('method') or {}
    profile = core.execution_method_profile(method, manifest)
    if any(method.get(key) or manifest.get(key) for key in profile) or method.get('aggregation_mode'):
        return profile

    saw_fragment_record = False
    for path in Path(folder).glob('field_jobs/*/*/field_verified.json'):
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
            child_manifest = path.parent.parent / 'execution_manifest.json'
            if (record.get('saved_parameters_verified') is not True or record.get('raw_channels_unchanged') is not True
                    or (verify_digests and record.get('manifest_sha256') != core.sha256(child_manifest))):
                return profile
            results = record['results']
            if not results:
                return profile
            for result in results:
                stages = result['stages']
                for key in ('cell', 'compartment', 'engulfed', 'total'):
                    stage = stages[key]
                    if (stage.get('aggregation') != core.VOLUME_AGGREGATION
                            or stage.get('mask_scope', core.MASK_SCOPE) != core.MASK_SCOPE
                            or type(stage.get('objects')) is not int
                            or stage.get('pieces_before_unify') != stage['objects']):
                        return profile
            saw_fragment_record = True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return profile
    if saw_fragment_record:
        # The untagged fragment_sum worker used ROI masking in both mask stages.
        return {'volume_aggregation': core.VOLUME_AGGREGATION, 'mask_scope': core.MASK_SCOPE}
    return profile


def _method_sig_dict(method, manifest=None):
    m = {k: method[k] for k in ('roles', 'smooth_um', 'automatic_threshold', 'background_subtraction', 'split_touching_objects')}
    m.update(core.execution_method_profile(method, manifest, default_legacy=True))
    return m


def _record_matches_execution_method(record, target_profile):
    """Ensure cached/verified stage records match the requested aggregation mode and mask scope."""
    target_agg = target_profile.get('volume_aggregation')
    target_scope = target_profile.get('mask_scope')
    for entry in record.get('results') or ():
        if not isinstance(entry, dict):
            continue
        stages = entry.get('stages')
        if not isinstance(stages, dict) or not stages:
            continue
        for st in stages.values():
            if not isinstance(st, dict):
                continue
            agg = st.get('aggregation')
            scope = st.get('mask_scope')
            pieces = st.get('pieces_before_unify')
            objs = st.get('objects')
            if target_agg == core.VOLUME_AGGREGATION:
                if agg is not None and agg != core.VOLUME_AGGREGATION:
                    return False
                if isinstance(pieces, int) and isinstance(objs, int) and pieces != objs:
                    return False
                if agg is None and isinstance(pieces, int):
                    # Legacy Unify workers wrote pieces_before_unify without aggregation='fragment_sum'.
                    return False
            elif agg is not None and agg != target_agg:
                return False
            if scope is not None and target_scope and scope != target_scope:
                return False
    return True


def signature(rows, method, manifest=None):
    m = _method_sig_dict(method, manifest)
    r = [{k: x[k] for k in ('key', 'path', 'source_sha256', 'roi', 'group', 'mouse_id', 'section_id', 'field_id')} for x in rows]
    return hashlib.sha256(json.dumps({'method': m, 'rows': sorted(r, key=lambda x: x['key'])}, sort_keys=True).encode('utf-8')).hexdigest()


def _roi_content_sig(rows, method, manifest=None):
    m = _method_sig_dict(method, manifest)
    r = [
        {
            'path': str(Path(x['path']).resolve()) if x.get('path') else '',
            'source_sha256': x['source_sha256'],
            'candidate_id': x['candidate_id'],
            'roi': x['roi'],
        }
        for x in rows
    ]
    return hashlib.sha256(json.dumps({'method': m, 'rows': sorted(r, key=lambda x: x['candidate_id'])}, sort_keys=True).encode('utf-8')).hexdigest()


def _roi_skip_sig(rows, method, manifest=None):
    m = _method_sig_dict(method, manifest)
    r = [
        {
            'path': str(Path(x['path']).resolve()) if x.get('path') else '',
            'source_sha256': x['source_sha256'],
            'candidate_id': x['candidate_id'],
            'roi': x['roi'],
            'group': str(x.get('group') or '').strip(),
            'mouse_id': str(x.get('mouse_id') or '').strip(),
            'section_id': str(x.get('section_id') or '').strip(),
            'field_id': str(x.get('field_id') or '').strip(),
        }
        for x in rows
    ]
    return hashlib.sha256(
        json.dumps({'method': m, 'rows': sorted(r, key=lambda x: x['candidate_id'])}, sort_keys=True, ensure_ascii=False).encode('utf-8')
    ).hexdigest()


def existing_field(rows, method, allow_missing_converted=False):
    for path, digest in {(row['path'], row['source_sha256']) for row in rows}:
        if core.sha256(path) != digest:
            raise ValueError('源文件内容与登记指纹不一致，请重新添加：%s' % Path(path).name)
    target_profile = core.execution_method_profile(method, default_legacy=True)
    target_content = _roi_content_sig(rows, method)
    fallback = None
    for manifest in sorted((core.DATA / 'runs').glob('*/execution_manifest.json'), reverse=True):
        try:
            from analysis_manager import repair_status
            if repair_status(manifest.parent):
                continue
            m = json.loads(manifest.read_text(encoding='utf-8'))
            m = {**m, **frozen_execution_profile(manifest.parent, m)}
            for record_path in manifest.parent.glob('**/field_verified.json'):
                record = json.loads(record_path.read_text(encoding='utf-8'))
                old = [x['row'] for x in record['results']]
                if _roi_content_sig(old, m['method'], m) != target_content:
                    continue
                if not _record_matches_execution_method(record, target_profile):
                    continue
                if not record.get('saved_parameters_verified') or not record.get('raw_channels_unchanged'):
                    continue
                if not Path(record['final_ims']).exists() or core.sha256(record['final_ims']) != record.get('final_sha256'):
                    continue
                if any(not Path(r['converted_source']).exists() or core.sha256(r['converted_source']) != r['converted_sha256'] for r in old):
                    if allow_missing_converted and fallback is None:
                        cand = copy.deepcopy(record)
                        cand['_needs_reconvert_for_verify'] = True
                        fallback = cand
                    continue
                return record
        except (OSError, ValueError, KeyError):
            continue
    return fallback


def _cached_sha256(path, cache=None):
    p = Path(path).resolve()
    if cache is not None and p in cache:
        return cache[p]
    digest = core.sha256(p)
    if cache is not None:
        cache[p] = digest
    return digest


def _record_skip_conflict(issue_out, run_dir, err_msg, *, delivery_only=False, damaged_fields=None, damaged_deliveries=None):
    if issue_out is not None and not issue_out.get('error'):
        issue_out.update({
            'run_dir': str(run_dir),
            'delivery_only': bool(delivery_only),
            'damaged_fields': list(damaged_fields or ()),
            'damaged_deliveries': list(damaged_deliveries or ()),
            'error': str(err_msg),
        })


def _run_delivery_complete(run_dir, verify_hashes=True, delivery_issue_out=None, hash_cache=None):
    """Verify a historical run directory is genuinely published and complete (or legacy test fixture)."""
    from analysis_manager import repair_status
    rep = repair_status(run_dir)
    if rep:
        _record_skip_conflict(
            delivery_issue_out,
            run_dir,
            rep.get('error') or '[E_SKIP_CONFLICT] 历史批次标记为需要修复',
            delivery_only=bool(rep.get('delivery_only')),
            damaged_fields=rep.get('damaged_fields'),
            damaged_deliveries=rep.get('damaged_deliveries'),
        )
        return False
    from completion_recovery import pending_delivery
    if pending_delivery(run_dir):
        _record_skip_conflict(delivery_issue_out, run_dir, '[E_DELIVERY_PENDING] Excel 或 IMS 交付尚未完成',
                              delivery_only=True)
        return False
    batch_file = run_dir / 'batch_state.json'
    fv_file = run_dir / 'final_verified.json'
    if not batch_file.exists():
        if fv_file.exists():
            try:
                fv = json.loads(fv_file.read_text(encoding='utf-8'))
                ok = isinstance(fv, dict) and fv.get('complete') is True
                if not ok:
                    _record_skip_conflict(delivery_issue_out, run_dir, '[E_RECOVERY_BATCH_INCOMPLETE] 历史批次未完成核验')
                return ok
            except (OSError, ValueError, TypeError):
                return False
        return True
    try:
        bs = json.loads(batch_file.read_text(encoding='utf-8'))
        fv = json.loads(fv_file.read_text(encoding='utf-8')) if fv_file.exists() else None
    except (OSError, ValueError, TypeError):
        return False
    if not isinstance(bs, dict) or bs.get('status') != 'complete':
        _record_skip_conflict(delivery_issue_out, run_dir, '[E_RECOVERY_BATCH_INCOMPLETE] 历史批次状态未完成')
        return False
    if not isinstance(fv, dict) or fv.get('complete') is not True:
        _record_skip_conflict(delivery_issue_out, run_dir, '[E_RECOVERY_BATCH_INCOMPLETE] 历史批次缺少完成核验摘要')
        return False
    requires_delivery = (
        bs.get('format') == 'field_queue_v1'
        or 'workbook' in fv
        or 'readable_ims' in fv
    )
    if not requires_delivery:
        return True
    wb = fv.get('workbook')
    if not wb or not Path(wb).is_file():
        _record_skip_conflict(delivery_issue_out, run_dir, '[E_EXCEL_MISSING] 历史批次缺少已交付的 Excel 工作簿')
        return False
    wb_path = Path(wb)
    report_path = wb_path.parent / 'verification_report.json'
    run_copy = run_dir / wb_path.name
    if not report_path.is_file() or not run_copy.is_file():
        _record_skip_conflict(delivery_issue_out, run_dir, '[E_EXCEL_MISSING] 历史批次缺少核验报告或归档工作簿')
        return False
    readable = fv.get('readable_ims')
    fields_meta = fv.get('fields') or []
    bs_fields = bs.get('fields') or []
    if not isinstance(readable, dict) or not isinstance(readable.get('files'), list):
        _record_skip_conflict(delivery_issue_out, run_dir, '[E_RECOVERY_IMS_LIST] 历史批次缺少可读 IMS 交付清单')
        return False
    if len(readable['files']) != len(fields_meta) or any(not Path(p).is_file() for p in readable['files']):
        _record_skip_conflict(
            delivery_issue_out,
            run_dir,
            '[E_RECOVERY_IMS_LIST] 历史批次交付 IMS 文件缺失或数量不匹配',
            delivery_only=True,
            damaged_deliveries=[str(p) for p in readable['files'] if not Path(p).is_file()],
        )
        return False
    if not verify_hashes:
        return True
    try:
        import completion_recovery
        agg = json.loads((run_dir / 'results.json').read_text(encoding='utf-8'))
        res_map = {r['row']['key']: r for r in agg.get('results', []) if isinstance(r, dict) and r.get('row')}
        if not completion_recovery._valid_excel_delivery(run_dir, wb_path, report_path, results=res_map):
            _record_skip_conflict(delivery_issue_out, run_dir, '[E_EXCEL_INVALID] 历史批次 Excel 工作簿与核验记录不一致')
            return False
        if len(bs_fields) == len(readable['files']) and bs_fields:
            bad_deliveries = []
            damaged_master = []
            for item, deliv_p in zip(bs_fields, readable['files']):
                job_dir = run_dir / 'field_jobs' / item.get('id', '')
                fvs = list(job_dir.glob('*/field_verified.json'))
                if len(fvs) != 1:
                    damaged_master.append({'id': item.get('id', ''), 'source': item.get('source', ''), 'image': item.get('image', ''), 'error': '[E_RECOVERY_NO_VERIFIED] 缺少视野核验记录'})
                    continue
                rec = json.loads(fvs[0].read_text(encoding='utf-8'))
                master_p = Path(rec.get('final_ims', ''))
                expected_sha = rec.get('final_sha256')
                if not master_p.is_file() or not expected_sha or _cached_sha256(master_p, hash_cache) != expected_sha:
                    damaged_master.append({'id': item.get('id', ''), 'source': item.get('source', ''), 'image': item.get('image', ''), 'error': '[E_RECOVERY_IMS_CHANGED] 主 IMS 已变化或丢失'})
                    continue
                if Path(deliv_p).is_symlink() or _cached_sha256(deliv_p, hash_cache) != expected_sha:
                    bad_deliveries.append(str(deliv_p))
            if damaged_master:
                _record_skip_conflict(
                    delivery_issue_out,
                    run_dir,
                    damaged_master[0]['error'],
                    delivery_only=False,
                    damaged_fields=damaged_master,
                )
                return False
            if bad_deliveries:
                _record_skip_conflict(
                    delivery_issue_out,
                    run_dir,
                    '交付位置已有不同内容或已损坏的 IMS 文件，需要修复或隔离重启：%s' % bad_deliveries[0],
                    delivery_only=True,
                    damaged_deliveries=bad_deliveries,
                )
                return False
    except (OSError, ValueError, TypeError, KeyError) as exc:
        _record_skip_conflict(delivery_issue_out, run_dir, '[E_SKIP_CONFLICT] 历史批次交付完整性校验失败：%s' % exc)
        return False
    return True


def find_completed_paths(project, verify_hashes=True, source_errors=None, conflict_issues=None):
    """Return resolved source paths that already have a verified .ims + output data for current ROIs, method & sample identity."""
    import sample_registry
    method = project.get('method') or {}
    if not method.get('confirmed'):
        return set()
    org_mode = (project.get('sample_config') or {}).get('organization_mode', 'hierarchy')
    reviews = sample_registry.report(project)
    ordered_fields = (
        sorted(project.get('fields', []), key=lambda f: sample_registry._nat_key(f.get('name', '')))
        if org_mode == 'filename_order'
        else project.get('fields', [])
    )
    identities = {}
    by_path = {}
    for f_idx, f in enumerate(ordered_fields, start=1):
        if f.get('status') != 'selected' or not reviews.get(f['id'], {}).get('eligible'):
            continue
        export_sample = core.resolved_export_sample(f, org_mode, f_idx, identities)
        kept = [r for r in f.get('rois', []) if r.get('decision') == 'keep']
        if not kept or not f.get('source_sha256'):
            continue
        try:
            core.unchanged(f, full=verify_hashes)
        except (OSError, ValueError) as exc:
            if source_errors is None:
                raise
            source_errors.append({'id': f['id'], 'source': f['path'], 'error': str(exc)})
            continue
        fake_rows = [
            {
                'path': f['path'],
                'source_sha256': f['source_sha256'],
                'candidate_id': r['id'],
                'roi': r['roi'],
                **export_sample,
            }
            for r in kept
        ]
        by_path[str(Path(f['path']).resolve())] = _roi_skip_sig(fake_rows, method)
    if not by_path:
        return set()
    target_profile = core.execution_method_profile(method, project, default_legacy=True)
    completed = set()
    wanted_sigs = set(by_path.values())
    candidate_conflicts = {}
    hash_cache = {}
    for manifest_file in sorted((core.DATA / 'runs').glob('*/execution_manifest.json'), reverse=True):
        if len(completed) == len(by_path) and not candidate_conflicts:
            break
        try:
            run_dir = manifest_file.parent
            m = json.loads(manifest_file.read_text(encoding='utf-8'))
            m = {**m, **frozen_execution_profile(run_dir, m, verify_digests=verify_hashes)}
            snapshot_path = run_dir / 'project_snapshot.json'
            saved = json.loads(snapshot_path.read_text(encoding='utf-8')) if snapshot_path.is_file() else {}
            matching_records = []
            for record_path in run_dir.glob('field_jobs/**/field_verified.json'):
                record = json.loads(record_path.read_text(encoding='utf-8'))
                if not record.get('saved_parameters_verified') or not record.get('raw_channels_unchanged'):
                    continue
                if not ((record_path.parent / 'results.json').is_file() or (record_path.parent.parent / 'results.json').is_file()):
                    continue
                final_p = Path(record.get('final_ims', ''))
                if not final_p.is_file():
                    continue
                old_rows = [x['row'] for x in record.get('results', []) if x.get('row')]
                if not old_rows:
                    continue
                sig = _roi_skip_sig(reporting_rows(old_rows, m, saved), m.get('method') or {}, m)
                if sig not in wanted_sigs:
                    continue
                if not _record_matches_execution_method(record, target_profile):
                    continue
                matched_paths = [p_str for p_str, want_sig in by_path.items() if want_sig == sig]
                if all(p_str in completed for p_str in matched_paths):
                    continue
                matching_records.append((record_path, record, final_p, old_rows, matched_paths))
            if not matching_records:
                continue
            delivery_issue = {}
            delivery_ok = _run_delivery_complete(
                run_dir,
                verify_hashes=verify_hashes,
                delivery_issue_out=delivery_issue,
                hash_cache=hash_cache,
            )
            if not delivery_ok and not verify_hashes:
                continue
            agg_by_key = None
            agg_file = run_dir / 'results.json'
            if verify_hashes and agg_file.is_file():
                try:
                    agg_obj = json.loads(agg_file.read_text(encoding='utf-8'))
                    agg_by_key = {r['row']['key']: r for r in (agg_obj.get('results') or []) if isinstance(r, dict) and r.get('row')}
                except (OSError, ValueError, TypeError, KeyError):
                    agg_by_key = {}
            for record_path, record, final_p, old_rows, matched_paths in matching_records:
                field_err = None
                if verify_hashes:
                    if _cached_sha256(final_p, hash_cache) != record.get('final_sha256'):
                        field_err = '[E_RECOVERY_IMS_CHANGED] 主 IMS 已变化或与指纹不一致'
                    else:
                        import completion_recovery
                        child_manifest_path = record_path.parent.parent / 'execution_manifest.json'
                        child_manifest = json.loads(child_manifest_path.read_text(encoding='utf-8')) if child_manifest_path.is_file() else m
                        try:
                            completion_recovery._verify_record_against_ims(final_p, record, child_manifest)
                            for res_entry in record.get('results', []):
                                completion_recovery._validate_result_metrics(res_entry)
                                if agg_by_key is not None:
                                    r_key = (res_entry.get('row') or {}).get('key')
                                    if r_key not in agg_by_key or agg_by_key[r_key] != res_entry:
                                        raise ValueError('[E_RECOVERY_ROI_MISMATCH] 视野核验记录与已发表统计汇总冲突')
                        except (OSError, ValueError, TypeError, KeyError) as exc:
                            field_err = str(exc)
                if delivery_ok and field_err is None:
                    for p_str in matched_paths:
                        completed.add(p_str)
                elif verify_hashes:
                    err_text = field_err or delivery_issue.get('error') or '[E_SKIP_CONFLICT] 历史完成批次核验冲突'
                    is_deliv_only = bool(field_err is None and delivery_issue.get('delivery_only'))
                    dmg_fields = []
                    if field_err is not None:
                        dmg_fields = [{
                            'id': record_path.parent.parent.name,
                            'source': old_rows[0].get('path', ''),
                            'image': old_rows[0].get('image', ''),
                            'error': field_err,
                        }]
                    elif delivery_issue.get('damaged_fields'):
                        dmg_fields = delivery_issue['damaged_fields']
                    for p_str in matched_paths:
                        if p_str not in completed and p_str not in candidate_conflicts:
                            candidate_conflicts[p_str] = {
                                'run_dir': str(run_dir),
                                'run_id': run_dir.name,
                                'path': p_str,
                                'delivery_only': is_deliv_only,
                                'damaged_fields': dmg_fields,
                                'damaged_deliveries': delivery_issue.get('damaged_deliveries', []) if field_err is None else [],
                                'error': err_text,
                            }
        except (OSError, ValueError, KeyError):
            continue
    if verify_hashes and candidate_conflicts:
        by_run = {}
        for p_str, info in candidate_conflicts.items():
            if p_str in completed:
                continue
            if conflict_issues is not None:
                conflict_issues.append(info)
            by_run.setdefault(info['run_dir'], info)
        for rdir_str, info in by_run.items():
            rdir = Path(rdir_str)
            if not (rdir / 'repair_state.json').exists():
                core.atomic_json(
                    rdir / 'repair_state.json',
                    {
                        'status': 'needs_repair',
                        'error': info['error'],
                        'damaged_fields': info['damaged_fields'],
                        'repairable': True,
                        'delivery_only': info['delivery_only'],
                        'damaged_deliveries': info['damaged_deliveries'],
                    },
                )
        try:
            import analysis_manager
            analysis_manager._invalidate_history_cache()
        except Exception:
            pass
    return completed


def prepare_batch(skip_completed=False, output_dir=None, project_snapshot=None):
    snap = copy.deepcopy(project_snapshot) if project_snapshot is not None else core.state()
    conflict_issues = []
    skip_paths = (
        find_completed_paths(snap, conflict_issues=conflict_issues)
        if skip_completed and not output_dir
        else None
    )
    if conflict_issues:
        first = conflict_issues[0]
        raise ValueError(
            '[E_SKIP_CONFLICT] 历史完成批次（%s）存在核验或交付冲突，已阻止跳过并标记修复：%s'
            % (first['run_id'], first['error'])
        )
    info = core.freeze(skip_paths=skip_paths, output_dir=output_dir, project_snapshot=snap)
    folder = Path(info['path'])
    manifest = json.loads(Path(info['manifest']).read_text(encoding='utf-8'))
    manifest['execution_status'] = 'queued_by_field'
    manifest['batch_format'] = 'field_queue_v1'
    path = folder / 'execution_manifest.json'
    core.atomic_json(path, manifest)
    groups = {}
    for row in manifest['approved']:
        groups.setdefault(row['path'], []).append(row)
    state = {
        'format': 'field_queue_v1',
        'status': 'queued',
        'created_at': core.now(),
        'project_name': manifest.get('project_name', ''),
        'skipped_completed': manifest.get('skipped_completed', []),
        'fields': [],
        'policy': resources.policy(),
    }
    if output_dir:
        state['output_batch'] = str(folder)
    for source, rows in groups.items():
        state['fields'].append({
            'id': hashlib.sha256(source.encode()).hexdigest()[:16],
            'source': source,
            'image': rows[0]['image'],
            'group': rows[0]['group'],
            'mouse_id': rows[0]['mouse_id'],
            'section_id': rows[0]['section_id'],
            'field_id': rows[0]['field_id'],
            'roi_count': len(rows),
            'status': 'queued',
        })
    core.atomic_json(folder / 'batch_state.json', state)
    if output_dir:
        import analysis_manager
        analysis_manager.register_custom_run(folder)
    core.atomic_json(core.DATA / 'latest_analysis.json', {'run_dir': str(folder), 'manifest': str(path), 'status': 'queued'})
    return str(path)


def update(folder, state, item=None, status=None, **values):
    if item is not None:
        if status:
            item['status'] = status
        item.update(values)
    state['updated_at'] = core.now()
    core.atomic_json(folder / 'batch_state.json', state)


def deferred_cleanup(folder, state):
    if not state['policy']['cleanup_intermediates']:
        return
    for item in state['fields']:
        job = Path(folder) / 'field_jobs' / item['id']
        if item['status'] != 'complete' or not (job / 'released.json').exists():
            continue
        try:
            released = json.loads((job / 'released.json').read_text(encoding='utf-8'))
            m = json.loads((job / 'execution_manifest.json').read_text(encoding='utf-8'))
            if released.get('dataset_released') is not True:
                continue
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
            continue
        result = resources.cleanup(
            job,
            m['approved'][0]['source_sha256'],
            True,
            True,
            batch_folder=state.get('output_batch'),
        )
        previous = item.setdefault('cleanup', {'removed': [], 'bytes': 0})
        previous['removed'].extend(result['removed'])
        previous['bytes'] += result['bytes']
    update(folder, state)


def _is_stop_requested(folder, stop_event=None):
    return bool((stop_event is not None and stop_event.is_set()) or (Path(folder) / 'STOP_REQUESTED').exists())


def _bind_job_object(proc):
    """Attach worker subprocess to a Windows Job Object with KILL_ON_JOB_CLOSE so no orphan xt_worker survives server exit."""
    if os.name != 'nt':
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _BasicLimit(ctypes.Structure):
            _fields_ = [
                ('PerProcessUserTimeLimit', ctypes.c_int64),
                ('PerJobUserTimeLimit', ctypes.c_int64),
                ('LimitFlags', wintypes.DWORD),
                ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t),
                ('ActiveProcessLimit', wintypes.DWORD),
                ('Affinity', ctypes.c_size_t),
                ('PriorityClass', wintypes.DWORD),
                ('SchedulingClass', wintypes.DWORD),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ('r', 'w', 'o', 'rt', 'wt', 'ot')]

        class _ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ('BasicLimitInformation', _BasicLimit),
                ('IoInfo', _IoCounters),
                ('ProcessMemoryLimit', ctypes.c_size_t),
                ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t),
                ('PeakJobMemoryUsed', ctypes.c_size_t),
            ]

        k = ctypes.windll.kernel32
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.SetInformationJobObject.restype = wintypes.BOOL
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.AssignProcessToJobObject.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL

        hjob = k.CreateJobObjectW(None, None)
        if not hjob:
            return None
        info = _ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(hjob, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k.CloseHandle(hjob)
            return None
        if not k.AssignProcessToJobObject(hjob, wintypes.HANDLE(int(proc._handle))):
            k.CloseHandle(hjob)
            return None
        return hjob
    except Exception:
        return None


def _close_job_object(hjob):
    if hjob and os.name == 'nt':
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.windll.kernel32
            k.CloseHandle.argtypes = [wintypes.HANDLE]
            k.CloseHandle(hjob)
        except Exception:
            pass


STALL_TIMEOUT_SEC = 120.0
STALL_CPU_IDLE_SEC = 60.0
STALL_WITHOUT_CPU_TIMEOUT_SEC = 240.0


class _RecyclePaused(RuntimeError):
    pass


def _recycle_or_pause(recycle_session, reason, idle_file=None):
    try:
        if idle_file is None:
            recycle_session(reason=reason)
        else:
            recycle_session(reason=reason, idle_file=idle_file)
    except (RuntimeError, OSError) as exc:
        raise _RecyclePaused(
            '[E_BATCH_RECYCLE_PAUSED] 无法安全重启 Imaris，已保留检查点。请保存并关闭当前 Imaris 后继续。'
            '\n原始原因：%s\n回收失败：%s' % (reason, exc)
        ) from exc


def _live_update(live, live_lock=None, **kw):
    if live_lock is not None:
        with live_lock:
            live.update(kw)
    else:
        live.update(kw)


def _job_activity_markers(job):
    markers = []
    for name in ('progress.json', 'events.jsonl', 'worker.log'):
        p = job / name
        try:
            st = p.stat()
            markers.append((name, st.st_mtime_ns, st.st_size))
        except OSError:
            markers.append((name, None, None))
    ims_count = 0
    ims_bytes = 0
    try:
        for p in job.rglob('*.ims'):
            try:
                ims_count += 1
                ims_bytes += p.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    markers.append(('ims', ims_count, ims_bytes))
    return tuple(markers)


def _cleanup_retry_scratch(job, enabled):
    """Clear per-attempt markers; keep any IMS that is still referenced."""
    for name in ('preflight.json', 'worker_completed.json', 'released.json', 'progress.json'):
        resources.remove_scratch(job / name, job)
    if not enabled:
        return
    keep = resources.field_result_references(job)
    if keep is None:
        return
    results = set(job.glob('*/*_result_*.ims')) - keep
    external = resources.other_batch_result_references(job.parent.parent) if results else set()
    if external is not None:
        for path in results - external:
            resources.remove_scratch(path, job)
    for pattern in ('pf_*.ims', 'native_preflight_*.ims', '*/native_preflight_*.ims'):
        for path in job.glob(pattern):
            if path not in keep:
                resources.remove_scratch(path, job)


def worker(mode, manifest, parent, state, live, stop_event=None, live_lock=None):
    cfg = local_env.load_config(persist=True)
    job = Path(manifest).parent
    env = os.environ.copy()
    env.update(TEMP=cfg['temp'], TMP=cfg['temp'], PYTHONDONTWRITEBYTECODE='1', MOAB2_DATA_DIR=str(core.DATA))
    if Path(parent, 'batch_state.json').is_file() and state.get('output_batch'):
        env['MOAB2_RUN_OUTPUT'] = str(parent)
    hjob = None
    with (job / 'worker.log').open('a', encoding='utf-8') as log:
        proc = subprocess.Popen(
            [cfg['python37'], '-B', '-X', 'utf8', str(core.ROOT / 'engine/xt_worker.py'), mode, '--manifest', str(manifest), '--app-id', '0'],
            cwd=core.ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        hjob = _bind_job_object(proc)
        try:
            sampled = 0
            stop_time = None
            started = time.monotonic()
            last_activity = started
            last_markers = _job_activity_markers(job)
            last_cpu = None
            zero_cpu_since = None
            while proc.poll() is None:
                now = time.monotonic()
                if _is_stop_requested(parent, stop_event):
                    (parent / 'STOP_REQUESTED').touch()
                    (job / 'STOP_REQUESTED').touch()
                    stop_time = stop_time or now
                if now - sampled >= 5:
                    snap = resources.sample(full=True)
                    resources.append_log(parent, snap)
                    state['resources'] = snap
                    _live_update(live, live_lock, resources=snap)
                    problems = resources.violations(snap, state['policy'])
                    if problems and mode == 'run':
                        state['resource_stop_reason'] = problems
                        (parent / 'STOP_REQUESTED').touch()
                        (job / 'STOP_REQUESTED').touch()
                        stop_time = stop_time or now
                    update(parent, state)
                    sampled = now
                if not stop_time and mode in ('run', 'release') and (now - last_activity >= STALL_TIMEOUT_SEC or now - sampled < 0.3):
                    cur_markers = _job_activity_markers(job)
                    if cur_markers != last_markers:
                        last_markers = cur_markers
                        last_activity = now
                        zero_cpu_since = None
                    imaris_pid = resources.current_imaris_pid()
                    cur_cpu = resources.process_cpu_seconds(imaris_pid) if imaris_pid else None
                    if cur_cpu is not None:
                        if last_cpu is not None and (cur_cpu - last_cpu) < 0.05:
                            zero_cpu_since = zero_cpu_since or now
                        else:
                            zero_cpu_since = None
                        last_cpu = cur_cpu
                    else:
                        last_cpu = None
                        zero_cpu_since = None
                    idle_sec = now - last_activity
                    cpu_deadlocked = (
                        idle_sec >= STALL_TIMEOUT_SEC
                        and zero_cpu_since is not None
                        and (now - zero_cpu_since) >= STALL_CPU_IDLE_SEC
                    )
                    unobservable_stall = cur_cpu is None and idle_sec >= STALL_WITHOUT_CPU_TIMEOUT_SEC
                    if cpu_deadlocked or unobservable_stall:
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            try:
                                proc.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                pass
                        raise RuntimeError(
                            '[E_IMARIS_STALLED] 连续 %.0f 秒没有可确认的进展，已停止当前视野的 XT 工作进程'
                            % idle_sec
                        )
                if now - started > 7200 or (stop_time and now - stop_time > 90):
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            pass
                    raise RuntimeError('[E_WORKER_TIMEOUT] 工作进程未在限定时间内退出，已保留已核验视野与当前日志')
                time.sleep(0.25)
        finally:
            _close_job_object(hjob)
    if proc.returncode:
        raise RuntimeError('[E_WORKER_EXIT] Imaris 当前视野执行停止，详见 ' + str(job / 'worker.log'))


IMS_PUBLICATION = 'ims_publish_pending.json'


def _ims_delivery_dir(folder, state):
    from excel_delivery import output_dir_for_run

    target = output_dir_for_run(folder)
    is_routed = bool(state.get('output_batch')) or target.name == 'delivery'
    if (not is_routed and core.ROOT != Path(__file__).resolve().parent
            and not Path(folder).is_relative_to((Path(__file__).resolve().parent / 'tests' / 'artifacts').resolve())):
        target = core.ROOT / 'outputs' / target.name
    return target / 'Imaris结果文件'


def _copy_verified_ims(source, destination, expected_hash, replace=False):
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.ims-', suffix='.tmp',
                                     delete=False) as staging:
        temp = Path(staging.name)
    try:
        shutil.copy2(source, temp)
        if core.sha256(temp) != expected_hash:
            raise ValueError('IMS 副本核验失败：%s' % destination)
        if replace:
            os.replace(temp, destination)
        else:
            temp.rename(destination)
    finally:
        temp.unlink(missing_ok=True)


def _finish_ims_publication(folder, job, field_index, out_dir, references):
    journal_path = resources.safe_child(job / IMS_PUBLICATION, folder / 'field_jobs')
    if journal_path is None:
        raise ValueError('[E_IMS_PUBLISH_PATH] IMS 交付记录不在本批次视野目录内')
    journal = json.loads(journal_path.read_text(encoding='utf-8'))
    source = Path(journal['source'])
    destination = Path(journal['destination'])
    expected_hash = journal['sha256']
    record_path = resources.safe_child(job / journal['record'], job)
    if (destination.parent != out_dir or resources.safe_child(destination, out_dir) is None
            or not source.is_absolute() or record_path is None
            or record_path.parent.parent != job or record_path.name != 'field_verified.json'):
        raise ValueError('[E_IMS_PUBLISH_PATH] IMS 交付记录包含无效路径')

    if not destination.is_file() and not destination.exists() and source.is_file():
        if core.sha256(source) == expected_hash:
            _copy_verified_ims(source, destination, expected_hash)
    if not destination.is_file() or core.sha256(destination) != expected_hash:
        if journal.get('committed'):
            return
        raise ValueError('[E_IMS_PUBLISH_CHANGED] IMS 交付尚未提交，交付文件缺失或已变化：%s' % destination)

    def update_path(entry, key, required=True):
        current = Path(entry[key]).resolve() if entry.get(key) else None
        if current == destination:
            return False
        if current != source:
            if required:
                raise ValueError('[E_IMS_PUBLISH_REFERENCE] IMS 交付记录与核验路径不一致')
            return False
        entry[key] = str(destination)
        return True

    if not journal.get('committed'):
        record = json.loads(record_path.read_text(encoding='utf-8'))
        if (record.get('final_sha256') != expected_hash or record.get('saved_parameters_verified') is not True
                or record.get('raw_channels_unchanged') is not True):
            raise ValueError('[E_IMS_PUBLISH_REFERENCE] IMS 交付记录与核验指纹不一致')
        if update_path(record, 'final_ims'):
            core.atomic_json(record_path, record)
        for name, key in (('field_pending_verification.json', 'final_ims'), ('saved_metadata.json', 'image')):
            path = resources.safe_child(record_path.parent / name, job)
            if path is not None and path.is_file():
                obj = json.loads(path.read_text(encoding='utf-8'))
                if update_path(obj, key, required=False):
                    core.atomic_json(path, obj)
        summary_path = job / 'final_verified.json'
        summary = json.loads(summary_path.read_text(encoding='utf-8'))
        if update_path(summary['fields'][0], 'final_ims'):
            core.atomic_json(summary_path, summary)
        batch_summary = folder / 'final_verified.json'
        if batch_summary.is_file():
            verification = json.loads(batch_summary.read_text(encoding='utf-8'))
            if update_path(verification['fields'][field_index], 'final_ims'):
                core.atomic_json(batch_summary, verification)
        journal['committed'] = True
        core.atomic_json(journal_path, journal)

    if journal.get('retire'):
        if (Path(journal['retire']) != source or source.parent != record_path.parent
                or not source.match('*_result_*.ims') or resources.safe_child(source, job) is None):
            raise ValueError('[E_IMS_PUBLISH_PATH] 待清理的 IMS 路径无效')
        if source.exists():
            external = references()
            if (external is None or source in external or core.sha256(source) != expected_hash
                    or resources.remove_scratch(source, job) is None):
                return
    journal_path.unlink(missing_ok=True)


def _publication_references(folder):
    # Load legacy cross-batch references only if a source will actually be retired.
    loaded = False
    paths = None

    def references():
        nonlocal loaded, paths
        if not loaded:
            paths = resources.other_batch_result_references(folder)
            loaded = True
        return paths

    return references


def recover_ims_publications(folder, state):
    folder = Path(folder).resolve()
    if not any(folder.glob('field_jobs/*/' + IMS_PUBLICATION)):
        return
    target = _ims_delivery_dir(folder, state)
    references = _publication_references(folder)
    for index, item in enumerate(state['fields']):
        job = folder / 'field_jobs' / item['id']
        if (job / IMS_PUBLICATION).is_file():
            _finish_ims_publication(folder, job, index, target, references)


def export_readable_ims(folder, state, expected_files=None, replace_field_ids=None, quarantine_conflicts=False, move_master=False, moved_out=None):
    """Publish an SHA-verified IMS per field and, if requested, retire the internal master."""
    folder = Path(folder).resolve()
    out_dir = _ims_delivery_dir(folder, state)
    out_dir.mkdir(parents=True, exist_ok=True)
    recover_ims_publications(folder, state)
    references = _publication_references(folder)
    used = set()
    exported = []
    existing_links = []
    quarantined = []
    replace_set = set(replace_field_ids or ())
    for index, item in enumerate(state['fields']):
        job = folder / 'field_jobs' / item['id']
        vfile = job / 'final_verified.json'
        if not vfile.is_file():
            raise ValueError('缺少视野 %s 的 IMS 核验摘要' % item['id'])
        try:
            vf_data = json.loads(vfile.read_text(encoding='utf-8'))
            final_src = Path(vf_data['fields'][0]['final_ims'])
            rec_pairs = [(p, json.loads(p.read_text(encoding='utf-8'))) for p in job.glob('*/field_verified.json')]
            matches = [
                (p, r) for p, r in rec_pairs
                if Path(r['final_ims']).resolve() == final_src.resolve()
                and r.get('saved_parameters_verified') is True
                and r.get('raw_channels_unchanged') is True
            ]
            if len(matches) != 1 or not matches[0][1].get('final_sha256'):
                raise ValueError('缺少唯一的 IMS 核验指纹')
            match_rec_path, match_rec = matches[0]
            expected_hash = match_rec['final_sha256']
            if core.sha256(final_src) != expected_hash:
                raise ValueError('已核验的 IMS 文件已变化')
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise ValueError('无法交付视野 %s 的 IMS：%s' % (item['id'], exc)) from exc
        base_stem = Path(item.get('image') or final_src.stem).stem
        cand_name = base_stem + '.ims'
        idx = 2
        while cand_name.casefold() in used:
            cand_name = '%s__%d.ims' % (base_stem, idx)
            idx += 1
        used.add(cand_name.casefold())
        dst = out_dir / cand_name
        if move_master and (resources.safe_child(dst, out_dir) is None
                            or resources.safe_child(job / IMS_PUBLICATION, folder / 'field_jobs') is None):
            raise ValueError('[E_IMS_PUBLISH_PATH] IMS 交付路径包含无效目录或联接')
        if expected_files is not None and dst.absolute() not in expected_files:
            raise ValueError('IMS 交付位置与已核验的交付记录不一致')
        need_write = False
        if dst.exists() or dst.is_symlink():
            if not dst.is_file() or dst.is_symlink() or core.sha256(dst) != expected_hash:
                if item['id'] in replace_set and dst.is_file() and not dst.is_symlink():
                    need_write = True
                elif quarantine_conflicts and dst.is_file() and not dst.is_symlink():
                    backup = dst.with_name('%s.conflict.%s_%s.ims' % (dst.stem, time.strftime('%Y%m%d_%H%M%S'), uuid.uuid4().hex[:6]))
                    os.replace(dst, backup)
                    quarantined.append(str(backup))
                    need_write = True
                else:
                    raise ValueError('交付位置已有不同内容的文件，已保留：%s' % dst)
            elif dst.samefile(final_src) and dst.resolve() != final_src.resolve():
                existing_links.append(str(dst))
        else:
            need_write = True
        if need_write:
            _copy_verified_ims(final_src, dst, expected_hash, replace=item['id'] in replace_set and dst.exists())
        if move_master and dst.resolve() != final_src.resolve():
            final_resolved = final_src.resolve()
            retire = (final_resolved.parent == match_rec_path.parent
                      and resources.safe_child(final_src, job) is not None
                      and final_src.match('*_result_*.ims'))
            core.atomic_json(job / IMS_PUBLICATION, {
                'source': str(final_resolved),
                'destination': str(dst),
                'record': str(match_rec_path.relative_to(job)),
                'sha256': expected_hash,
                'retire': str(final_resolved) if retire else None,
            })
            _finish_ims_publication(folder, job, index, out_dir, references)
            if moved_out is not None and retire:
                moved_out[str(final_resolved)] = str(dst)
        exported.append(str(dst))
    if expected_files is not None and {Path(p).absolute() for p in exported} != expected_files:
        raise ValueError('IMS 交付清单未覆盖全部已记录的文件')
    result = {'directory': str(out_dir), 'count': len(exported), 'files': exported}
    if existing_links:
        result['existing_linked_files'] = existing_links
    if quarantined:
        result['quarantined_conflicts'] = quarantined
    return result


def set_keep_awake(enable: bool) -> bool:
    """Prevent Windows from sleeping or turning off the display during unattended Imaris batch runs."""
    if os.name != 'nt':
        return False
    try:
        import ctypes
        import logging
        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        ES_DISPLAY_REQUIRED = 0x00000002
        flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if enable else ES_CONTINUOUS
        prev = ctypes.windll.kernel32.SetThreadExecutionState(flags)
        if not prev:
            logging.warning('SetThreadExecutionState(%s) returned 0', hex(flags))
            return False
        return True
    except Exception as exc:
        import logging
        logging.warning('SetThreadExecutionState failed: %s', exc)
        return False


_set_keep_awake = set_keep_awake


def run(manifest_path, ensure_session, live, export_excel=True, stop_event=None, continue_on_error=False, max_field_retries=1, retry_delay_sec=3.0, live_lock=None, recycle_session=None):
    path = Path(manifest_path).resolve()
    folder = path.parent
    manifest = json.loads(path.read_text(encoding='utf-8'))
    exec_profile = frozen_execution_profile(folder, manifest)
    if exec_profile['volume_aggregation'] != core.VOLUME_AGGREGATION or exec_profile['mask_scope'] != core.MASK_SCOPE:
        raise ValueError(
            '[E_METHOD_MISMATCH] 该批次执行方法（volume_aggregation=%s, mask_scope=%s）与当前版本（%s, %s）不一致，'
            '已阻止跨方法续跑或混用，请新建批次重新统计'
            % (exec_profile['volume_aggregation'], exec_profile['mask_scope'], core.VOLUME_AGGREGATION, core.MASK_SCOPE)
        )
    state = json.loads((folder / 'batch_state.json').read_text(encoding='utf-8'))
    snapshot = json.loads((folder / 'project_snapshot.json').read_text(encoding='utf-8'))
    source_map = {f['path']: f for f in snapshot['fields']}
    keep_awake_ok = set_keep_awake(True)
    state['status'] = 'running'
    state['keep_awake_active'] = keep_awake_ok
    state.pop('resource_stop_reason', None)
    state.pop('error', None)
    update(folder, state)
    failed_items = []
    if 'pending_repair_fields' in state:
        pending_repairs = set(state.get('pending_repair_fields') or ())
    else:
        pending_repairs = set(state.get('repaired_fields') or ())
    replace_deliveries = set(state.get('replace_delivery_fields') or state.get('repaired_fields') or ())
    fields_since_recycle = 0
    try:
        recover_ims_publications(folder, state)
        for item in state['fields']:
            if _is_stop_requested(folder, stop_event):
                raise InterruptedError('已请求安全停止')
            snap = resources.sample(full=True)
            state['resources'] = snap
            resources.append_log(folder, snap)
            problems = resources.violations(snap, state['policy'])
            if problems:
                state['resource_stop_reason'] = problems
                raise RuntimeError('；'.join(problems))
            rows = [r for r in manifest['approved'] if r['path'] == item['source']]
            job = folder / 'field_jobs' / item['id']
            job.mkdir(parents=True, exist_ok=True)
            child = job / 'execution_manifest.json'
            _live_update(live, live_lock, stage='处理 ' + item['image'], active_field=item['id'])
            expected_src_sha = rows[0].get('source_sha256')
            if expected_src_sha:
                src_path = Path(item['source'])
                if not src_path.is_file() or core.sha256(src_path) != expected_src_sha:
                    raise ValueError('[E_SOURCE_CHANGED] 源文件内容与冻结指纹不一致，已阻止继续执行：%s' % item['image'])
            verified_checkpoint = False
            if (item['status'] in ('verifying', 'failed', 'stopped') and item['id'] not in pending_repairs
                    and child.is_file() and (job / 'released.json').is_file()
                    and (job / 'final_verified.json').is_file()):
                # Older versions could clean an already verified field before marking it complete.
                import completion_recovery
                try:
                    completion_recovery.verify_single_field_job(job, child)
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                else:
                    verified_checkpoint = True
                    update(folder, state, item, 'complete', manifest=str(child), verified_at=core.now(), error=None)
            if item['status'] == 'complete' and child.exists() and item['id'] not in pending_repairs:
                try:
                    child_obj = json.loads(child.read_text(encoding='utf-8'))
                    has_conv = all(r.get('converted_source') and Path(r['converted_source']).is_file() for r in child_obj.get('approved', []))
                    if not verified_checkpoint:
                        if has_conv:
                            verify(child, update_latest=False)
                        else:
                            import completion_recovery
                            completion_recovery.verify_single_field_job(job, child)
                except (OSError, ValueError, KeyError, TypeError) as verify_exc:
                    update(folder, state, item, 'needs_repair', error=str(verify_exc))
                    core.atomic_json(
                        folder / 'repair_state.json',
                        {
                            'status': 'needs_repair',
                            'error': str(verify_exc),
                            'damaged_fields': [{
                                'id': item['id'],
                                'source': item['source'],
                                'image': item.get('image', ''),
                                'error': str(verify_exc),
                            }],
                            'repairable': True,
                            'delivery_only': False,
                            'damaged_deliveries': [],
                        },
                    )
                    try:
                        import analysis_manager
                        analysis_manager._invalidate_history_cache()
                    except Exception:
                        pass
                    raise
                update(folder, state, item, reused=True)
                deferred_cleanup(folder, state)
                continue
            if child.exists() and item['status'] != 'complete':
                try:
                    c_obj = json.loads(child.read_text(encoding='utf-8'))
                    c_rows = c_obj.get('approved') or []
                    valid_child = (
                        len(c_rows) == len(rows)
                        and all(r.get('source_sha256') == expected_src_sha for r in c_rows)
                        and all(
                            r.get('converted_source')
                            and Path(r['converted_source']).is_file()
                            and core.sha256(r['converted_source']) == r.get('converted_sha256')
                            for r in c_rows
                        )
                    )
                except (OSError, ValueError, TypeError):
                    valid_child = False
                if not valid_child:
                    child.unlink(missing_ok=True)
            update(folder, state, item, 'preparing', error=None)
            cached = (
                None
                if (manifest.get('output_batch') or item['id'] in pending_repairs)
                else existing_field(rows, manifest['method'], allow_missing_converted=True)
            )
            if not child.exists():
                try:
                    m = copy.deepcopy(manifest)
                    m['approved'] = copy.deepcopy(rows)
                    m['summary'] = {'roi_count': len(rows), 'field_count': 1, 'pending_rois': 0, 'unreviewed_fields': 0}
                    reconvert_cached = bool(cached and cached.get('_needs_reconvert_for_verify'))
                    if cached and not reconvert_cached:
                        native_by_key = {r['row']['key']: r['row'] for r in cached['results']}
                        native_by_cid = {r['row'].get('candidate_id'): r['row'] for r in cached['results'] if r['row'].get('candidate_id')}
                        for row in m['approved']:
                            old = native_by_key.get(row['key']) or native_by_cid[row['candidate_id']]
                            for k in ('native_roi', 'native_mapping_status', 'converted_source', 'native_metadata', 'converted_sha256'):
                                row[k] = old[k]
                    else:
                        if manifest.get('output_batch'):
                            c = convert(source_map[item['source']], force_native=True, batch_folder=folder)
                        else:
                            c = convert(source_map[item['source']])
                        for row in m['approved']:
                            row.update(
                                native_roi=core.native_roi(row['roi'], row['size_xyz'], c['z_order']),
                                native_mapping_status=c['z_order'],
                                converted_source=c['converted'],
                                native_metadata=c['native_metadata'],
                                converted_sha256=c['converted_sha256'],
                            )
                        if reconvert_cached:
                            old_by_cid = {r['row'].get('candidate_id'): r['row'] for r in cached['results'] if r.get('row')}
                            old_by_key = {r['row']['key']: r['row'] for r in cached['results'] if r.get('row')}
                            compatible = all(
                                (old_by_key.get(row['key']) or old_by_cid.get(row['candidate_id'], {})).get('native_mapping_status') == row['native_mapping_status']
                                and (old_by_key.get(row['key']) or old_by_cid.get(row['candidate_id'], {})).get('native_roi') == row['native_roi']
                                for row in m['approved']
                            )
                            if not compatible:
                                cached = None
                    for row in m['approved']:
                        row['native_metadata'].setdefault('source_dataset_id', row['native_metadata']['id'])
                        row['native_metadata']['id'] = 'field'
                    core.atomic_json(child, m)
                except Exception as prep_exc:
                    if isinstance(prep_exc, InterruptedError) or _is_stop_requested(folder, stop_event) or state.get('resource_stop_reason'):
                        raise
                    if continue_on_error:
                        update(folder, state, item, 'failed', error=str(prep_exc))
                        failed_items.append(item)
                        continue
                    raise
            if cached:
                cached.pop('_needs_reconvert_for_verify', None)
                m = json.loads(child.read_text(encoding='utf-8'))
                record = copy.deepcopy(cached)
                record['manifest_sha256'] = core.sha256(child)
                by_key = {r['key']: r for r in m['approved']}
                by_cid = {r['candidate_id']: r for r in m['approved']}
                for r in record['results']:
                    old_r = r['row']
                    r['row'] = by_key.get(old_r.get('key')) or by_cid[old_r['candidate_id']]
                dest = job / m['approved'][0]['native_metadata']['id']
                dest.mkdir(exist_ok=True)
                core.atomic_json(dest / 'field_pending_verification.json', record)
                update(folder, state, item, 'verifying', reused=True)
                verify(child, update_latest=False)
            else:
                total_attempts = max(1, int(max_field_retries) + 1)
                field_succeeded = False
                for attempt in range(1, total_attempts + 1):
                    stop = job / 'STOP_REQUESTED'
                    if stop.exists():
                        stop.unlink()
                    try:
                        update(folder, state, item, 'running', reused=False, attempt=attempt)
                        ensure_session(child)
                        w_kw = {'stop_event': stop_event}
                        if live_lock is not None:
                            w_kw['live_lock'] = live_lock
                        worker('run', child, folder, state, live, **w_kw)
                        update(folder, state, item, 'releasing')
                        worker('release', child, folder, state, live, **w_kw)
                        update(folder, state, item, 'verifying')
                        verify(child, update_latest=False)
                        field_succeeded = True
                        break
                    except Exception as field_exc:
                        if isinstance(field_exc, InterruptedError) or _is_stop_requested(folder, stop_event) or state.get('resource_stop_reason'):
                            raise
                        if attempt < total_attempts and item.get('status') != 'verifying':
                            item['retry_count'] = attempt
                            item['last_retry_error'] = str(field_exc)
                            _live_update(
                                live,
                                live_lock,
                                stage='视野 %s 执行异常，即将自动重启 Imaris 会话重试 (%d/%d)...' % (
                                    item['image'],
                                    attempt + 1,
                                    total_attempts,
                                ),
                            )
                            update(folder, state, item, 'retrying', error=str(field_exc))
                            if recycle_session is not None:
                                _recycle_or_pause(recycle_session, str(field_exc))
                                fields_since_recycle = 0
                            _cleanup_retry_scratch(job, state['policy']['cleanup_intermediates'])
                            wait_end = time.monotonic() + max(0.0, float(retry_delay_sec))
                            while time.monotonic() < wait_end:
                                if _is_stop_requested(folder, stop_event):
                                    raise InterruptedError('已请求安全停止')
                                time.sleep(min(0.25, max(0.0, wait_end - time.monotonic())))
                            continue
                        if continue_on_error:
                            update(folder, state, item, 'failed', error=str(field_exc))
                            failed_items.append(item)
                            break
                        raise
                if not field_succeeded:
                    continue
            pending_repairs.discard(item['id'])
            if 'pending_repair_fields' in state or 'repaired_fields' in state:
                state['pending_repair_fields'] = sorted(pending_repairs)
                state['repaired_fields'] = sorted(pending_repairs)
            update(folder, state, item, 'complete', verified_at=core.now(), manifest=str(child), error=None)
            deferred_cleanup(folder, state)
            if not item.get('reused'):
                fields_since_recycle += 1
            if recycle_session is not None and any(it.get('status') != 'complete' for it in state['fields']):
                post_snap = resources.sample(full=False)
                rec_reasons = resources.should_recycle(post_snap, state['policy'], fields_since_recycle)
                receipt = job / 'released.json'
                released = json.loads(receipt.read_text(encoding='utf-8')) if receipt.is_file() else {}
                idle_file = released.get('detached_to') if released.get('dataset_released') is True else None
                if rec_reasons and idle_file:
                    _live_update(live, live_lock, stage='已完成 %s，正在自动重启 Imaris 释放内存（%s）...' % (item['image'], rec_reasons[0]))
                    _recycle_or_pause(recycle_session, '；'.join(rec_reasons), idle_file=idle_file)
                    fields_since_recycle = 0
                    after_snap = resources.sample(full=True)
                    state['resources'] = after_snap
                    resources.append_log(folder, after_snap)
                    _live_update(live, live_lock, resources=after_snap)
                    update(folder, state)

        if failed_items:
            ok_count = sum(1 for it in state['fields'] if it.get('status') == 'complete')
            err_msg = '%d 个视野执行失败（其余 %d 个已完成并保留检查点，点击“继续”将自动仅重跑失败视野）' % (len(failed_items), ok_count)
            state['status'] = 'partial_failed'
            state['keep_awake_active'] = False
            state['error'] = err_msg
            update(folder, state)
            core.atomic_json(
                core.DATA / 'latest_analysis.json',
                {'run_dir': str(folder), 'manifest': str(path), 'status': 'partial_failed', 'error': err_msg},
            )
            return {
                'complete': False,
                'partial_failed': True,
                'completed_count': ok_count,
                'failed_fields': [it['id'] for it in failed_items],
                'error': err_msg,
            }

        verification = combine(path, state)
        from completion_recovery import DELIVERY_PENDING
        delivery_journal = core.path_for_io(folder / DELIVERY_PENDING)
        if export_excel:
            core.atomic_json(delivery_journal, {'manifest_sha256': verification['manifest_sha256']})
        state['status'] = 'exporting'
        update(folder, state)
        if export_excel:
            from excel_delivery import export_workbook
            workbook = export_workbook(folder)
            verification['workbook'] = str(workbook)
            core.atomic_json(folder / 'final_verified.json', verification)
            readable = export_readable_ims(
                folder,
                state,
                replace_field_ids=replace_deliveries or None,
                move_master=bool(state['policy'].get('cleanup_intermediates', True)),
            )
            verification = json.loads((folder / 'final_verified.json').read_text(encoding='utf-8'))
            verification.update(workbook=str(workbook), readable_ims=readable)
            core.atomic_json(folder / 'final_verified.json', verification)
        state['status'] = 'complete'
        state['keep_awake_active'] = False
        state.pop('pending_repair_fields', None)
        state.pop('replace_delivery_fields', None)
        state.pop('repaired_fields', None)
        state.pop('error', None)
        (folder / 'repair_state.json').unlink(missing_ok=True)
        update(folder, state)
        core.atomic_json(
            core.DATA / 'latest_analysis.json',
            {'run_dir': str(folder), 'manifest': str(path), 'status': 'complete', 'verification': verification},
        )
        if export_excel:
            delivery_journal.unlink(missing_ok=True)
        return verification
    except Exception as exc:
        paused_for_session = isinstance(exc, _RecyclePaused)
        stopped = paused_for_session or _is_stop_requested(folder, stop_event)
        for item in state['fields']:
            if item['status'] in ('preparing', 'running', 'retrying', 'releasing', 'verifying'):
                error = item.get('last_retry_error', str(exc)) if paused_for_session else str(exc)
                item.update(status='stopped' if stopped else 'failed', error=error)
        state['status'] = 'stopped' if stopped else 'failed'
        state['keep_awake_active'] = False
        state['error'] = str(exc)
        update(folder, state)
        core.atomic_json(
            core.DATA / 'latest_analysis.json',
            {'run_dir': str(folder), 'manifest': str(path), 'status': state['status'], 'error': str(exc)},
        )
        if paused_for_session:
            return {'complete': False, 'paused': True, 'error': str(exc)}
        raise
    finally:
        _set_keep_awake(False)


def combine(path, state):
    path = Path(path)
    folder = path.parent
    m = json.loads(path.read_text(encoding='utf-8'))
    results = []
    fields = []
    for item in state['fields']:
        if item['status'] != 'complete':
            raise ValueError('仍有未完成视野')
        job = folder / 'field_jobs' / item['id']
        p = json.loads((job / 'results.json').read_text(encoding='utf-8'))
        v = json.loads((job / 'final_verified.json').read_text(encoding='utf-8'))
        if not v['complete']:
            raise ValueError('视野未通过核验')
        results.extend(p['results'])
        fields.extend(v['fields'])
    expected = {r['key'] for r in m['approved']}
    actual = [r['row']['key'] for r in results]
    if len(actual) != len(set(actual)) or set(actual) != expected:
        raise ValueError('ROI 覆盖不完整或重复')
    core.atomic_json(folder / 'results.json', {'method': m['method'], 'results': results})

    from completion_recovery import _write_summary_csvs
    snapshot_path = folder / 'project_snapshot.json'
    saved = json.loads(snapshot_path.read_text(encoding='utf-8')) if snapshot_path.is_file() else {}
    report_rows = reporting_rows([r['row'] for r in results], m, saved)
    statistical_unit = reporting_unit(report_rows)
    _write_summary_csvs(folder, results, force_create=True, report_rows=report_rows)

    vol_agg, mask_scope, _, _ = core.execution_method_labels(m.get('method'), m, results)
    v = {
        'complete': True,
        'roi_count': len(results),
        'field_count': len(state['fields']),
        'pending_rois_not_submitted': m['summary']['pending_rois'],
        'global_z': m.get('z_policy'),
        'original_channels_unchanged': True,
        'saved_roi_channels_threshold_smoothing_verified': True,
        'native_volume_units_and_counts_verified': True,
        'fields': fields,
        'manifest_sha256': core.sha256(path),
        'statistical_unit': statistical_unit,
        'volume_aggregation': vol_agg,
        'mask_scope': mask_scope,
        'interpretation': m['method']['interpretation'],
        'batch_format': 'field_queue_v1',
    }
    core.atomic_json(folder / 'final_verified.json', v)
    return v
