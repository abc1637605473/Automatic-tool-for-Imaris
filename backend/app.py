"""Run the local editor, with clean route-table dispatch and idle guards."""
import argparse
import copy
import functools
import json
import logging
from logging.handlers import RotatingFileHandler
import mimetypes
import os
import subprocess
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import analysis_manager
import core
import directories
import excel_delivery
import maintenance
import resources
import sample_registry
from engine import calibration, local_env
from version import TOOL_VERSION

ROOT = core.ROOT
IO_POOL = ThreadPoolExecutor(max_workers=2)
IMARIS_POOL = ThreadPoolExecutor(max_workers=1)
POOL = IO_POOL  # backwards-compatible alias
JOBS = {}
JOBS_LOCK = threading.Lock()
MAX_JOBS_RETAINED = 200
_CONSOLE_HANDLER_REF = None

GET_ROUTES = {}
POST_ROUTES = {}


def get_route(path):
    """Register a GET API handler in GET_ROUTES."""
    def decorator(fn):
        GET_ROUTES[path] = fn
        return fn
    return decorator


def post_route(path):
    """Register a POST API handler in POST_ROUTES."""
    def decorator(fn):
        POST_ROUTES[path] = fn
        return fn
    return decorator


def requires_idle(message, lock=False):
    """Reject mutations while a batch run is starting or active."""
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            if lock:
                with analysis_manager.LOCK:
                    if analysis_manager.LIVE.get('running') or analysis_manager.LIVE.get('starting'):
                        raise ValueError(message)
                    return fn(*args, **kwargs)
            if analysis_manager.is_busy():
                raise ValueError(message)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def _install_console_ctrl_handler():
    """On Windows console close/shutdown, request safe batch stop before exiting."""
    global _CONSOLE_HANDLER_REF
    if os.name != 'nt':
        return
    try:
        import ctypes
        from ctypes import wintypes

        HANDLER_TYPE = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        @HANDLER_TYPE
        def _on_ctrl(ctrl_type):
            if ctrl_type in (0, 2, 5, 6):  # CTRL_C, CTRL_CLOSE, CTRL_LOGOFF, CTRL_SHUTDOWN
                try:
                    analysis_manager.stop()
                except Exception:
                    pass
            return False

        _CONSOLE_HANDLER_REF = _on_ctrl
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_CONSOLE_HANDLER_REF, True)
    except Exception:
        pass


def current_desktop_name():
    try:
        import ctypes
        u = ctypes.windll.user32
        k = ctypes.windll.kernel32
        hdesk = u.GetThreadDesktop(k.GetCurrentThreadId())
        buf = ctypes.create_unicode_buffer(256)
        needed = ctypes.c_ulong()
        if u.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value or 'Default'
    except Exception:
        pass
    return 'Default'


def job_submit(fn, pool='io'):
    jid = uuid.uuid4().hex
    now_ts = time.time()
    executor = IMARIS_POOL if pool == 'imaris' else IO_POOL
    with JOBS_LOCK:
        stale = [
            k for k, v in JOBS.items()
            if v.get('status') in ('done', 'error') and now_ts - v.get('ts', 0) > 1800
        ]
        for k in stale:
            JOBS.pop(k, None)
        if len(JOBS) >= MAX_JOBS_RETAINED:
            finished = sorted(
                ((v.get('ts', 0), k) for k, v in JOBS.items() if v.get('status') in ('done', 'error')),
                key=lambda pair: pair[0],
            )
            excess = len(JOBS) - MAX_JOBS_RETAINED + 1
            for _, k in finished[:max(0, excess)]:
                JOBS.pop(k, None)
        JOBS[jid] = {'id': jid, 'status': 'working', 'pool': pool, 'queued_at': now_ts, 'ts': now_ts}

    def run():
        with JOBS_LOCK:
            if jid in JOBS:
                JOBS[jid]['started_at'] = time.time()
        try:
            result = fn()
            with JOBS_LOCK:
                if jid in JOBS:
                    JOBS[jid].update(status='done', result=result, ts=time.time())
        except Exception as exc:
            logging.exception('Background job %s', jid)
            with JOBS_LOCK:
                if jid in JOBS:
                    JOBS[jid].update(status='error', error=str(exc), ts=time.time())

    executor.submit(run)
    return {'job': jid}


# ==================== GET Route Handlers ====================

@get_route('/api/state')
def _get_state(_handler, _qs):
    return {
        'state': sample_registry.decorate(core.state()),
        'root': str(ROOT),
        'data_dir': str(core.DATA),
        'desktop': current_desktop_name(),
        'version': TOOL_VERSION,
        'supports_run_output': True,
        'can_restore_reset': maintenance.has_restore_snapshot(),
        'stage': 'sample classification and review',
    }


@get_route('/api/analysis')
def _get_analysis(_handler, qs):
    run = qs.get('run', [''])[0]
    return analysis_manager.status(run or None)


@get_route('/api/directories')
def _get_directories(_handler, _qs):
    return directories.config()


@get_route('/api/resources')
def _get_resources(_handler, _qs):
    return {
        'policy': resources.policy(),
        'sample': resources.sample(full=True),
        'presets': {
            'low_ram_8gb': resources.LOW_RAM_DEFAULTS,
            'workstation': resources.DEFAULTS,
        },
    }


@get_route('/api/environment')
def _get_environment(_handler, _qs):
    return calibration.environment_status()


@get_route('/api/environment/cal-image')
def _get_cal_image(handler, qs):
    name = qs.get('name', [''])[0]
    if name not in ('cal_step1.png', 'cal_step2.png', 'cal_step1_panel.png', 'cal_step2_panel.png'):
        handler.json({'error': '[E_CAL_IMAGE] 未知校准截图名称'}, 404)
        return None
    img = (ROOT / 'runtime/native_captures' / name).resolve()
    if not img.is_file():
        handler.json({'error': '[E_CAL_IMAGE] 校准截图尚未生成'}, 404)
        return None
    handler.send_bytes(img.read_bytes(), 'image/png')
    return None


@get_route('/api/jobs')
def _get_jobs(_handler, qs):
    jid = qs.get('id', [''])[0]
    with JOBS_LOCK:
        entry = JOBS.get(jid)
        return copy.deepcopy(entry) if entry is not None else {'status': 'error', 'error': '[E_JOB_NOT_FOUND] 未知后台任务'}


# ==================== POST Route Handlers ====================

@post_route('/api/samples/preview')
def _post_samples_preview(_handler, obj):
    return sample_registry.preview(obj)


@post_route('/api/samples/config')
@requires_idle('统计运行中，请在完成或安全停止后修改实验组与样本分类', lock=True)
def _post_samples_config(_handler, obj):
    return {'state': sample_registry.save_config(obj)}


@post_route('/api/samples/apply')
@requires_idle('统计运行中，请在完成或安全停止后修改实验组与样本分类', lock=True)
def _post_samples_apply(_handler, obj):
    return {'state': sample_registry.apply_preview(obj)}


@post_route('/api/samples/manual')
@requires_idle('统计运行中，请在完成或安全停止后修改实验组与样本分类', lock=True)
def _post_samples_manual(_handler, obj):
    return {'state': sample_registry.manual(obj)}


@post_route('/api/samples/batch-assign')
@requires_idle('统计运行中，请在完成或安全停止后修改实验组与样本分类', lock=True)
def _post_samples_batch_assign(_handler, obj):
    return {'state': sample_registry.batch_assign(obj)}


@post_route('/api/fields/delete-preview')
def _post_fields_delete_preview(_handler, obj):
    import field_registry
    return field_registry.preview(obj)


@post_route('/api/fields/delete')
@requires_idle('统计运行中，请在本批次完成或安全停止后再删除或恢复视野', lock=True)
def _post_fields_delete(_handler, obj):
    import field_registry
    result = field_registry.remove(obj)
    result['state'] = sample_registry.decorate(result['state'])
    return result


@post_route('/api/fields/restore')
@requires_idle('统计运行中，请在本批次完成或安全停止后再删除或恢复视野', lock=True)
def _post_fields_restore(_handler, obj):
    import field_registry
    result = field_registry.restore(obj)
    result['state'] = sample_registry.decorate(result['state'])
    return result


@post_route('/api/directories/pick')
def _post_directories_pick(_handler, _obj):
    return directories.pick()


@post_route('/api/directories/save')
def _post_directories_save(_handler, obj):
    return directories.save(
        obj['path'],
        obj.get('recursive', False),
        obj.get('formats'),
        obj.get('group', ''),
        obj.get('group_mode', 'manual'),
    )


@post_route('/api/directories/scan')
@requires_idle('统计运行中，请先安全停止后再扫描新目录')
def _post_directories_scan(_handler, obj):
    return job_submit(lambda: directories.scan(obj['id']))


@post_route('/api/directories/remove')
@requires_idle('统计运行中，请在完成或安全停止后再移除目录记录', lock=True)
def _post_directories_remove(_handler, obj):
    return maintenance.remove_directory(obj['id'])


@post_route('/api/files/pick')
def _post_files_pick(_handler, obj):
    return maintenance.pick_files(obj.get('formats'))


@post_route('/api/maintenance/reset')
@requires_idle('统计运行中，请先安全停止后再清理工具内部记录', lock=True)
def _post_maintenance_reset(_handler, obj):
    return maintenance.reset_internal(obj)


@post_route('/api/maintenance/restore')
@requires_idle('统计运行中，请先安全停止后再恢复记录', lock=True)
def _post_maintenance_restore(_handler, _obj):
    return maintenance.restore_last_reset()


@post_route('/api/maintenance/pick-legacy-dir')
def _post_maintenance_pick_legacy(_handler, _obj):
    return maintenance.pick_legacy_folder()


@post_route('/api/maintenance/import-legacy-dir')
@requires_idle('统计运行中，请先安全停止后再导入旧版目录数据', lock=True)
def _post_maintenance_import_legacy(_handler, obj):
    return maintenance.import_legacy_directory(obj.get('path', ''))


@post_route('/api/resources')
def _post_resources(_handler, obj):
    return {'policy': resources.save_policy(obj)}


def _export_excel_job(obj, by_mouse=False):
    run = analysis_manager.resolve_run(obj.get('run'))
    if not run or not (run / 'final_verified.json').exists():
        raise ValueError('[E_EXPORT_UNVERIFIED] 请先完成统计核验后再导出 Excel')
    if analysis_manager.repair_status(run):
        raise ValueError('[E_DELIVERY_REPAIR] 该批次统计或交付文件不完整，需要修复后再导出 Excel')
    manifest_file = run / 'execution_manifest.json'
    if not manifest_file.is_file():
        fv_obj, _ = analysis_manager._read_json_safe(run / 'final_verified.json', expect_dict=True)
        fallback_manifest = run / 'manifest.json'
        is_modern = (
            (run / 'batch_state.json').exists()
            or (run / 'field_jobs').exists()
            or (isinstance(fv_obj, dict) and fv_obj.get('batch_format') == 'field_queue_v1')
        )
        if (
            not is_modern
            and fallback_manifest.is_file()
            and isinstance(fv_obj, dict)
            and fv_obj.get('manifest_sha256') == core.sha256(fallback_manifest)
        ):
            manifest_file = fallback_manifest
        else:
            raise ValueError('[E_RECOVERY_BAD_MANIFEST] 该批次缺少执行清单，无法核验或导出 Excel')
    from completion_recovery import RecoveryError, ensure_complete
    try:
        ensure_complete({'run_dir': str(run), 'manifest': str(manifest_file)}, repair_delivery=False)
    except RecoveryError as exc:
        core.atomic_json(
            run / 'repair_state.json',
            {
                'status': 'needs_repair',
                'error': str(exc),
                'damaged_fields': exc.damaged_fields,
                'repairable': exc.repairable,
                'delivery_only': exc.delivery_only,
                'damaged_deliveries': exc.damaged_deliveries,
            },
        )
        analysis_manager._invalidate_history_cache()
        raise ValueError('[E_DELIVERY_REPAIR] 该批次统计或交付文件需要修复：%s' % exc) from exc

    def export_excel():
        if by_mouse:
            from excel_delivery import export_by_mouse
            return export_by_mouse(run)
        from excel_delivery import export_workbook
        return {'path': str(export_workbook(run))}

    return job_submit(export_excel)


@post_route('/api/analysis/verify')
@requires_idle('统计运行中，请先安全停止后再核验批次完整性')
def _post_analysis_verify(_handler, obj):
    return analysis_manager.verify_batch(obj.get('run') or obj.get('run_id') or None)


@post_route('/api/analysis/excel')
@requires_idle('批次运行中，完成后自动导出 Excel')
def _post_analysis_excel(_handler, obj):
    return _export_excel_job(obj, by_mouse=False)


@post_route('/api/analysis/excel-by-mouse')
@requires_idle('批次运行中，完成后自动导出 Excel')
def _post_analysis_excel_by_mouse(_handler, obj):
    return _export_excel_job(obj, by_mouse=True)


@post_route('/api/add')
@requires_idle('统计运行中，请先安全停止后再添加新原图')
def _post_add(_handler, obj):
    raw = obj.get('paths', '')
    paths = [p.strip().strip('"') for p in raw.splitlines() if p.strip()]
    if not paths:
        raise ValueError('请输入源文件或目录路径')
    files = []
    for v in paths:
        p = Path(v)
        if p.is_dir():
            files.extend(sorted(p.glob('*.oib')) + sorted(p.glob('*.nd2')) + sorted(p.glob('*.ims')))
        else:
            files.append(p)
    if not files:
        raise ValueError('目录中没有 OIB、ND2 或 IMS 文件')
    return job_submit(lambda: {'fields': len(core.register(files)['fields'])})


@post_route('/api/prepare')
@requires_idle('批次运行中已暂停生成新预览，可浏览已有预览；结束后再打开新视野')
def _post_prepare(_handler, obj):
    fid = obj['id']

    def prepare():
        field = next((f for f in core.state()['fields'] if f['id'] == fid), None)
        if field is None:
            raise ValueError('[E_FIELD_NOT_FOUND] 未找到指定视野，可能已被移除')
        updates = core.prepare_preview(field)
        with core.LOCK:
            s = core.state()
            target = next((f for f in s['fields'] if f['id'] == fid), None)
            if target is None:
                raise ValueError('[E_FIELD_NOT_FOUND] 视野在预览生成期间已被移除')
            target.update(updates)
            core.commit(s)
        return {'field': fid}

    return job_submit(prepare)


@post_route('/api/save')
def _post_save(_handler, obj):
    # Global lock hierarchy: ALWAYS acquire analysis_manager.LOCK before core.LOCK to prevent AB-BA deadlocks.
    with analysis_manager.LOCK:
        is_running = bool(analysis_manager.LIVE.get('running') or analysis_manager.LIVE.get('starting'))
        with core.LOCK:
            if is_running:
                cur = core.state()
                inc_m = core.validate_method(obj.get('method'), cur['fields'])
                cur_m = core.validate_method(cur['method'], cur['fields'])
                for k in ('confirmed', 'confirmed_at', 'template_defaults_acknowledged'):
                    inc_m.pop(k, None)
                    cur_m.pop(k, None)
                if inc_m != cur_m or obj.get('z_policy', cur.get('z_policy')) != cur.get('z_policy'):
                    raise ValueError('统计运行中，分析方案与全局 Z 范围已锁定；您可以继续调整单个视野 ROI，修改将在下一批次生效')
            saved = sample_registry.decorate(core.commit(core.apply_edits(core.state(), obj)))
    resp = {'state': saved}
    if is_running:
        resp['running_batch_notice'] = '当前批次正使用启动时的选区快照，本次修改已保存并将在下一批次生效'
    return resp


@post_route('/api/analysis/start')
def _post_analysis_start(_handler, obj):
    return analysis_manager.start(
        skip_completed=bool(obj.get('skip_completed', True)),
        output_dir=obj.get('output_dir'),
        continue_on_error=bool(obj.get('continue_on_error', True)),
        repair=bool(obj.get('repair', False)),
        run_id=obj.get('run_id') or None,
    )


@post_route('/api/analysis/stop')
def _post_analysis_stop(_handler, _obj):
    return analysis_manager.stop()


@post_route('/api/environment/imaris-path')
@requires_idle('统计运行中，请先停止后再修改 Imaris 路径')
def _post_env_imaris_path(_handler, obj):
    return local_env.set_imaris_install(obj.get('path', ''))


@post_route('/api/environment/pick-imaris')
def _post_env_pick_imaris(_handler, _obj):
    token = uuid.uuid4().hex
    p = ROOT / 'runtime' / ('folder_picker_' + token + '.json')
    env = os.environ.copy()
    env.update(TEMP=str(ROOT / 'runtime/temp'), TMP=str(ROOT / 'runtime/temp'))
    try:
        result = subprocess.run(
            [
                'powershell.exe', '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass',
                '-File', str(ROOT / 'Select-Folder.ps1'),
                '-OutputFile', str(p),
                '-InitialPath', r'C:\Program Files\Bitplane',
                '-Description', '请选择 Imaris 10.1 主安装目录（包含 Imaris.exe）',
            ],
            cwd=ROOT,
            env=env,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if result.returncode or not p.exists():
            raise RuntimeError('目录选择窗口未能打开：' + result.stderr.decode('utf-8', 'replace'))
        picked = json.loads(p.read_text(encoding='utf-8-sig'))
        if not picked.get('cancelled') and picked.get('path'):
            picked.update(local_env.set_imaris_install(picked['path']))
        return picked
    finally:
        p.unlink(missing_ok=True)


@post_route('/api/environment/xt-check')
@requires_idle('统计运行中，请先停止后再自检')
def _post_env_xt_check(_handler, _obj):
    return job_submit(calibration.run_xt_check, pool='imaris')


@post_route('/api/environment/calibrate-start')
@requires_idle('统计运行中，请先停止后再校准')
def _post_env_calibrate_start(_handler, _obj):
    return job_submit(calibration.start_calibration, pool='imaris')


@post_route('/api/environment/calibrate-edit')
@requires_idle('统计运行中，请先停止后再校准')
def _post_env_calibrate_edit(_handler, obj):
    return calibration.click_edit_step(obj['x'], obj['y'])


@post_route('/api/environment/calibrate-unify')
@requires_idle('统计运行中，请先停止后再校准')
def _post_env_calibrate_unify(_handler, obj):
    return job_submit(lambda: calibration.click_unify_step(obj['x'], obj['y']), pool='imaris')


@post_route('/api/environment/restore-registry')
@requires_idle('统计运行中，请先停止后再还原注册表')
def _post_env_restore_registry(_handler, _obj):
    return calibration.restore_registry()


@post_route('/api/analysis/open')
def _post_analysis_open(_handler, obj):
    directory = analysis_manager.resolve_run(obj.get('run'))
    if not directory:
        raise ValueError('尚无统计任务')
    resolved_dir = directory.resolve()
    if not resolved_dir.is_dir():
        raise ValueError('[E_RUN_NOT_DIR] 目标统计批次目录不存在或不是文件夹')
    allowed_roots = (ROOT.resolve(), core.DATA.resolve())
    is_custom_batch = False
    if not any(r in resolved_dir.parents or resolved_dir == r for r in allowed_roots):
        from engine.output_route import checked
        checked(directory)
        if directory.name != 'batch':
            raise ValueError('输出目录不在本项目内')
        is_custom_batch = True
    open_dir = resolved_dir
    try:
        delivery_dir = excel_delivery.output_dir_for_run(resolved_dir).resolve()
        if delivery_dir.is_dir():
            if any(r in delivery_dir.parents or delivery_dir == r for r in allowed_roots):
                open_dir = delivery_dir
            elif is_custom_batch:
                from engine.output_route import checked
                checked(delivery_dir)
                open_dir = delivery_dir
    except Exception:
        open_dir = resolved_dir
    os.startfile(str(open_dir))
    return {'path': str(open_dir), 'run_dir': str(resolved_dir)}


@post_route('/api/confirm-method')
@requires_idle('统计运行中，请先停止后再确认或变更分析方案', lock=True)
def _post_confirm_method(_handler, obj):
    with core.LOCK:
        s = core.state()
        if obj.get('revision') != s['revision']:
            raise ValueError('REVISION_CONFLICT：请刷新后继续')
        core.validate_method(s['method'], s['fields'])
        if not s['fields']:
            raise ValueError('请先添加原图并核对实际通道')
        for f in s['fields']:
            if any(r['channel'] > len(f['channels']) for r in s['method']['roles'].values()):
                raise ValueError('通道超出文件范围：' + f['name'])
        ack_defaults = bool(obj.get('acknowledge_template_defaults', False))
        if core.is_template_default_thresholds(s['method']):
            if not ack_defaults and not s['method'].get('template_defaults_acknowledged'):
                raise ValueError(
                    'TEMPLATE_DEFAULTS_UNCONFIRMED：当前三个通道阈值仍为初始示例值（MOAB2=1481 / IBA1=1200 / CD68=1881）。'
                    '请根据您的实验图像修改实际阈值，或勾选“确认适用该示例默认阈值”后重新提交。'
                )
            s['method']['template_defaults_acknowledged'] = True
        else:
            s['method']['template_defaults_acknowledged'] = False
        s['method']['confirmed'] = True
        s['method']['confirmed_at'] = core.now()
        return {'state': sample_registry.decorate(core.commit(s))}


@post_route('/api/export')
def _post_export(_handler, _obj):
    return core.export_review()


@post_route('/api/import')
@requires_idle('统计运行中，请先安全停止后再导入选区文件', lock=True)
def _post_import(_handler, obj):
    return {'state': sample_registry.decorate(core.import_review(obj))}


@post_route('/api/freeze')
def _post_freeze(_handler, _obj):
    return job_submit(core.freeze)


@post_route('/api/open-output')
def _post_open_output(_handler, _obj):
    folder = (core.DATA / 'exports').resolve()
    folder.mkdir(parents=True, exist_ok=True)
    os.startfile(str(folder))
    return {'path': str(folder)}


@post_route('/api/shutdown')
@requires_idle('统计正在运行，请先请求安全停止并等待完成')
def _post_shutdown(handler, _obj):
    handler.json({'stopping': True, 'root': str(ROOT)})
    threading.Thread(target=handler.server.shutdown, daemon=True).start()
    return None


# ==================== HTTP Request Handler ====================

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logging.info(fmt, *args)

    def common(self):
        host = self.headers.get('Host', '')
        if host not in ('127.0.0.1:%d' % self.server.server_port, 'localhost:%d' % self.server.server_port):
            raise ValueError('[E_HOST_MISMATCH] 请求 Host 与本地服务不匹配')
        origin = self.headers.get('Origin')
        if origin and origin != 'http://' + host:
            raise ValueError('[E_ORIGIN_BLOCKED] 仅接受本页面发起的本地请求')

    def send_bytes(self, data, kind='application/json; charset=utf-8', code=200):
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header(
            'Content-Security-Policy',
            "default-src 'self'; img-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(data)

    def json(self, obj, code=200):
        self.send_bytes(json.dumps(obj, ensure_ascii=False, allow_nan=False).encode('utf-8'), code=code)

    def do_GET(self):
        try:
            self.common()
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            handler_fn = GET_ROUTES.get(path)
            if handler_fn is not None:
                result = handler_fn(self, qs)
                if result is not None:
                    self.json(result)
                return
            if path.startswith('/previews/'):
                root = core.DATA / 'previews'
                rel_sub = urllib.parse.unquote(path[len('/previews/'):])
            else:
                root = ROOT / 'web'
                rel_sub = 'index.html' if path == '/' else urllib.parse.unquote(path).lstrip('/')
            if (
                not rel_sub
                or rel_sub.startswith(('/', '\\'))
                or ':' in rel_sub
                or '\\' in rel_sub
                or any(part in ('..', '') for part in rel_sub.split('/'))
            ):
                self.json({'error': '[E_NOT_FOUND] 未找到请求的资源'}, 404)
                return
            p = (root / rel_sub).resolve()
            if root.resolve() not in p.parents or not p.is_file():
                self.json({'error': '[E_NOT_FOUND] 未找到请求的资源'}, 404)
                return
            self.send_bytes(p.read_bytes(), mimetypes.guess_type(str(p))[0] or 'application/octet-stream')
        except (ConnectionAbortedError, BrokenPipeError):
            pass
        except Exception as exc:
            self.json({'error': str(exc)}, 400)

    def do_POST(self):
        try:
            self.common()
            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                raise ValueError('[E_CONTENT_TYPE] 需要 application/json 请求')
            try:
                length = int(self.headers.get('Content-Length', '0'))
            except ValueError as exc:
                raise ValueError('[E_BAD_CONTENT_LENGTH] 无效的 Content-Length 请求头') from exc
            if length < 0 or length > 8 * 1024 * 1024:
                raise ValueError('[E_PAYLOAD_TOO_LARGE] 请求体大小不合法或超过 8 MB 上限')
            try:
                obj = json.loads(self.rfile.read(length) or b'{}')
            except ValueError as exc:
                raise ValueError('[E_BAD_JSON] 请求体不是合法的 JSON 格式') from exc
            if not isinstance(obj, dict):
                raise ValueError('[E_BAD_JSON] 请求体必须为 JSON 对象')
            path = urllib.parse.urlsplit(self.path).path
            handler_fn = POST_ROUTES.get(path)
            if handler_fn is None:
                if path.startswith('/api/samples/'):
                    raise ValueError('[E_UNKNOWN_SAMPLE_ACTION] 未知样本操作')
                self.json({'error': '[E_UNKNOWN_ENDPOINT] 未知接口路径'}, 404)
                return
            result = handler_fn(self, obj)
            if result is not None:
                self.json(result)
        except Exception as exc:
            logging.exception('POST %s', self.path)
            self.json({'error': str(exc)}, 409 if 'REVISION_CONFLICT' in str(exc) else 400)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data-dir')
    parser.add_argument('--no-server-record', action='store_true')
    args = parser.parse_args()
    if args.data_dir:
        directory = core.validate_data_dir(args.data_dir)
        core.DATA = directory
        os.environ['MOAB2_DATA_DIR'] = str(directory)
        directory.mkdir(parents=True, exist_ok=True)
    log_file = ROOT / 'logs' / 'server.log'
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    _install_console_ctrl_handler()
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    if not args.no_server_record:
        core.atomic_json(
            ROOT / 'runtime' / 'server.json',
            {
                'pid': os.getpid(),
                'port': server.server_port,
                'desktop': current_desktop_name(),
                'url': 'http://127.0.0.1:%d/' % server.server_port,
                'root': str(ROOT),
                'version': TOOL_VERSION,
            },
        )
    print('ROI editor: http://127.0.0.1:%d/' % server.server_port, flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
