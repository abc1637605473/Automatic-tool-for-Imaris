"""Validate completed statistics and recover their aggregate from verified records."""
import csv
import io
import json
import math
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from pathlib import Path

import h5py

import core
from core import path_for_io
from sample_registry import reporting_rows, reporting_unit


FILE_SHEET = '文件汇总'
ANIMAL_UNSPECIFIED = '未指定'
FILE_SUMMARY_HEADERS = ['图像', '源文件', '小鼠编号', '已核验ROI数', '有效ROI数', '有效ROI百分比算术均值 (0–100)', '体积加权比 (0–100)',
                        'Engulfed体积合计 (µm³)', 'Total体积合计 (µm³)', 'CD68/IBA1比值均值', 'CD68/IBA1体积加权比值',
                        'CD68体积合计 (µm³)', 'IBA1体积合计 (µm³)']
FILE_SUMMARY_KEYS = ('image', 'source', 'mouse', 'n', 'validN', 'meanPercent', 'weightedPercent', 'sumEngulfed',
                     'sumTotal', 'meanCd68Iba1', 'weightedCd68Iba1', 'sumCd68', 'sumIba1')


class RecoveryError(ValueError):
    """Recovery validation error carrying repairable per-field or delivery damage metadata."""

    def __init__(self, message, damaged_fields=None, repairable=False, delivery_only=False, damaged_deliveries=None):
        super().__init__(message)
        self.damaged_fields = list(damaged_fields or ())
        self.repairable = bool(repairable)
        self.delivery_only = bool(delivery_only)
        self.damaged_deliveries = list(damaged_deliveries or ())


def _object(path):
    value = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('[E_JSON_OBJECT] 核验文件格式无效（应为 JSON 对象）')
    return value


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _child_row_matches(parent_row, child_row):
    """Verify child manifest row matches frozen parent row, allowing measured Z mapping status."""
    for k, v in parent_row.items():
        if k == 'native_mapping_status':
            actual = child_row.get(k)
            if actual == v:
                continue
            if v == 'conversion_required_and_axis_mapping_unverified' and actual in ('same_verified', 'reversed_verified'):
                continue
            if v == 'native_ims' and actual in ('native_ims', 'same_verified'):
                continue
            return False
        elif child_row.get(k) != v:
            return False
    status = child_row.get('native_mapping_status')
    if status in ('native_ims', 'same_verified', 'reversed_verified') and 'roi' in parent_row and 'size_xyz' in parent_row:
        if 'native_roi' not in child_row:
            return False
        try:
            expected_native = core.native_roi(parent_row['roi'], parent_row['size_xyz'], status)
        except ValueError:
            return False
        if child_row.get('native_roi') != expected_native:
            return False
    return True


def _canonical_native_roi(row, ref_row=None):
    base = ref_row if isinstance(ref_row, dict) else (row if isinstance(row, dict) else {})
    row_dict = row if isinstance(row, dict) else {}
    status = base.get('native_mapping_status') or row_dict.get('native_mapping_status')
    roi_box = base.get('roi') if isinstance(base.get('roi'), list) else row_dict.get('roi')
    size_xyz = base.get('size_xyz') if isinstance(base.get('size_xyz'), list) else row_dict.get('size_xyz')
    if status in ('native_ims', 'same_verified', 'reversed_verified') and isinstance(roi_box, list) and isinstance(size_xyz, list):
        try:
            return core.native_roi(roi_box, size_xyz, status)
        except ValueError as exc:
            raise ValueError('[E_RECOVERY_ROI_MISMATCH] 冻结 ROI 转换到原生坐标失败') from exc
    return base.get('native_roi') or row_dict.get('native_roi') or roi_box


def _validate_result_metrics(result, expected_row=None):
    """Cross-check derived ROI metrics, stage volumes and 6-bound ROI coordinates inside recovery."""
    row = result.get('row') if isinstance(result.get('row'), dict) else {}
    ref_row = expected_row if isinstance(expected_row, dict) else row
    canonical_native = _canonical_native_roi(row, ref_row)
    if canonical_native is not None:
        if row.get('native_roi') is not None and list(row['native_roi']) != list(canonical_native):
            raise ValueError('[E_RECOVERY_ROI_MISMATCH] 视野核验记录 row.native_roi 与冻结转换坐标不一致')
        if result.get('native_roi') is not None and list(result['native_roi']) != list(canonical_native):
            raise ValueError('[E_RECOVERY_ROI_MISMATCH] 视野核验记录顶层 native_roi 与嵌套冻结坐标不一致')
    canonical_source = ref_row.get('roi') if isinstance(ref_row.get('roi'), list) else row.get('roi')
    if canonical_source is not None:
        if row.get('roi') is not None and list(row['roi']) != list(canonical_source):
            raise ValueError('[E_RECOVERY_ROI_MISMATCH] 视野核验记录 row.roi 与冻结坐标不一致')
        if result.get('source_roi') is not None and list(result['source_roi']) != list(canonical_source):
            raise ValueError('[E_RECOVERY_ROI_MISMATCH] 视野核验记录顶层 source_roi 与冻结坐标不一致')
    if type(result.get('valid')) is not bool:
        raise ValueError('[E_RECOVERY_INVALID_NUM] 视野核验记录缺少 valid 布尔标志')
    eng = result.get('engulfed_um3')
    tot = result.get('total_um3')
    if not _number(eng) or not _number(tot) or eng < 0 or tot < 0:
        raise ValueError('[E_RECOVERY_INVALID_NUM] 视野核验记录中的统计数值无效')
    stages = result.get('stages')
    ref_eng = float(eng)
    ref_tot = float(tot)
    if isinstance(stages, dict) and stages:
        for req_k, top_v in (('engulfed', eng), ('total', tot)):
            st = stages.get(req_k)
            if not isinstance(st, dict) or not _number(st.get('volume_um3')):
                raise ValueError('[E_RECOVERY_METRICS_MISMATCH] 核验记录阶段体积缺失或无效')
            if not math.isclose(st['volume_um3'], top_v, rel_tol=1e-6, abs_tol=1e-6):
                raise ValueError('[E_RECOVERY_METRICS_MISMATCH] ROI 百分比与核验体积不一致')
        ref_eng = float(stages['engulfed']['volume_um3'])
        ref_tot = float(stages['total']['volume_um3'])
    expected_valid = ref_tot > 0
    if result['valid'] is not expected_valid:
        raise ValueError('[E_RECOVERY_METRICS_MISMATCH] valid 标志与分母体积不一致')
    if 'flags' in result:
        actual_flags = result.get('flags')
        if not isinstance(actual_flags, list):
            raise ValueError('[E_RECOVERY_FLAGS_MISMATCH] 核验记录质控标记 flags 与冻结边界及体积关系不一致')
        allowed_base = set(ref_row.get('flags') or [])
        actual_set = set(actual_flags)
        for flg in actual_flags:
            if flg == 'numerator_exceeds_denominator':
                if not (ref_eng > ref_tot):
                    raise ValueError('[E_RECOVERY_FLAGS_MISMATCH] 核验记录质控标记 flags 与冻结边界及体积关系不一致')
            elif flg not in allowed_base:
                raise ValueError('[E_RECOVERY_FLAGS_MISMATCH] 核验记录质控标记 flags 与冻结边界及体积关系不一致')
        if ref_eng > ref_tot and 'numerator_exceeds_denominator' not in actual_set:
            raise ValueError('[E_RECOVERY_FLAGS_MISMATCH] 核验记录质控标记 flags 与冻结边界及体积关系不一致')
        if 'source_roi' in result and not allowed_base.issubset(actual_set):
            raise ValueError('[E_RECOVERY_FLAGS_MISMATCH] 核验记录质控标记 flags 与冻结边界及体积关系不一致')
    if 'invalid_reason' in result:
        expected_reason = None if expected_valid else 'zero_denominator'
        if result.get('invalid_reason') != expected_reason:
            raise ValueError('[E_RECOVERY_FLAGS_MISMATCH] 核验记录 invalid_reason 与有效标志不一致')
    pct = result.get('percent')
    if expected_valid:
        if not _number(pct) or not math.isclose(pct, ref_eng / ref_tot * 100.0, rel_tol=0.0, abs_tol=1e-7):
            raise ValueError('[E_RECOVERY_METRICS_MISMATCH] ROI 百分比与核验体积不一致')
    elif pct is not None:
        raise ValueError('[E_RECOVERY_METRICS_MISMATCH] 零分母 ROI 的百分比必须为空')
    if isinstance(stages, dict) and stages:
        comp = stages.get('compartment')
        if isinstance(comp, dict) and _number(comp.get('volume_um3')) and result.get('cd68_um3') is not None:
            if not _number(result['cd68_um3']) or not math.isclose(result['cd68_um3'], comp['volume_um3'], rel_tol=1e-6, abs_tol=1e-6):
                raise ValueError('[E_RECOVERY_METRICS_MISMATCH] cd68_um3 与 compartment 阶段体积不一致')
        cell = stages.get('cell')
        if isinstance(cell, dict) and _number(cell.get('volume_um3')) and result.get('iba1_um3') is not None:
            if not _number(result['iba1_um3']) or not math.isclose(result['iba1_um3'], cell['volume_um3'], rel_tol=1e-6, abs_tol=1e-6):
                raise ValueError('[E_RECOVERY_METRICS_MISMATCH] iba1_um3 与 cell 阶段体积不一致')
        if isinstance(comp, dict) and isinstance(cell, dict) and _number(comp.get('volume_um3')) and _number(cell.get('volume_um3')) and 'cd68_iba1_ratio' in result:
            c_vol = comp['volume_um3']
            i_vol = cell['volume_um3']
            ratio = result['cd68_iba1_ratio']
            if i_vol > 0:
                if not _number(ratio) or not math.isclose(ratio, c_vol / i_vol, rel_tol=1e-6, abs_tol=1e-6):
                    raise ValueError('[E_RECOVERY_METRICS_MISMATCH] cd68_iba1_ratio 与 stage 体积比值不一致')
            elif ratio is not None:
                raise ValueError('[E_RECOVERY_METRICS_MISMATCH] IBA1 为零时 cd68_iba1_ratio 必须为空')


def _verify_record_against_ims(final_path, record, manifest_obj):
    """Cross-check verified JSON stage records directly against saved HDF5 Surface metadata & volumes."""
    final_path = Path(final_path)
    results_list = record.get('results') or []
    has_scene = False
    if h5py.is_hdf5(final_path):
        with h5py.File(final_path, 'r') as f:
            has_scene = 'Scene8/Content' in f
    needs_surface_check = has_scene or any(isinstance(r, dict) and r.get('names') for r in results_list)
    if not needs_surface_check:
        return
    if not h5py.is_hdf5(final_path):
        return

    from engine.inspect_ims import read_surfaces
    from engine import verify_run

    try:
        surfaces = read_surfaces(final_path)
    except Exception as exc:
        raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 无法读取主 IMS Surface 元数据：%s' % exc) from exc
    by = {s['name']: s for s in surfaces}
    ch_names, ch_shapes = verify_run._read_channel_layout(final_path)

    roi_indices = {}
    per_path_counts = {}
    for m_row in (manifest_obj or {}).get('approved', []):
        p_key = str(m_row.get('path') or '')
        idx_val = per_path_counts.get(p_key, 0)
        roi_indices[m_row['key']] = idx_val
        per_path_counts[p_key] = idx_val + 1

    m_obj = (manifest_obj or {}).get('method') if isinstance(manifest_obj, dict) else None
    m_obj = m_obj if isinstance(m_obj, dict) else {}
    expected_agg = m_obj.get('volume_aggregation') or m_obj.get('aggregation_mode') or ((manifest_obj or {}).get('volume_aggregation') if isinstance(manifest_obj, dict) else None)
    expected_scope = m_obj.get('mask_scope') or ((manifest_obj or {}).get('mask_scope') if isinstance(manifest_obj, dict) else None)

    for r in results_list:
        row = r.get('row') or {}
        stages = r.get('stages')
        names = r.get('names')
        if not isinstance(stages, dict) or not isinstance(names, dict):
            raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 核验记录缺少阶段与 Surface 映射')
        roi_idx = roi_indices.get(row.get('key'), 0)
        spec_by_stage = verify_run._expected_stage_spec(manifest_obj, row, roi_idx) if manifest_obj else None
        expected_roi = _canonical_native_roi(row)
        if r.get('native_roi') is not None and expected_roi is not None and list(r['native_roi']) != list(expected_roi):
            raise ValueError('[E_RECOVERY_ROI_MISMATCH] 视野核验记录顶层 native_roi 与冻结转换坐标不一致')
        if row.get('native_roi') is not None and expected_roi is not None and list(row['native_roi']) != list(expected_roi):
            raise ValueError('[E_RECOVERY_ROI_MISMATCH] 视野核验记录 row.native_roi 与冻结转换坐标不一致')
        seen_names = set()
        seen_identities = set()
        for stage in ('cell', 'compartment', 'engulfed', 'total'):
            name = names.get(stage)
            st = stages.get(stage)
            if not name or not isinstance(st, dict) or not _number(st.get('volume_um3')):
                raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 阶段核验记录不完整：' + stage)
            if spec_by_stage is not None:
                spec = spec_by_stage[stage]
                if name != spec['name']:
                    raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 阶段 Surface 名称与冻结契约不一致：' + str(name))
            if name in seen_names or name not in by:
                raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 主 IMS 缺少或重复阶段 Surface：' + str(name))
            seen_names.add(name)
            s = by[name]
            ident = (s.get('hdf5_group'), s.get('id'))
            if ident in seen_identities:
                raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 主 IMS 中多个阶段共用同一 Surface：' + str(name))
            seen_identities.add(ident)
            active = [a['roi_gui_xyz_inclusive'] for a in s.get('rois', []) if a.get('active')]
            if expected_roi and (not s.get('parameters_available') or not s.get('roi_enabled') or active != [expected_roi]):
                raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 主 IMS Surface ROI 与选区不一致：' + name)
            if spec_by_stage is not None:
                spec = spec_by_stage[stage]
                if st.get('source_channel') != spec['source_channel'] or s.get('source_channel_1based') != spec['source_channel']:
                    raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 主 IMS Surface 通道与冻结契约不一致：' + name)
                size_xyz = row.get('size_xyz') or (row.get('native_metadata') or {}).get('size_xyz')
                if not isinstance(size_xyz, (list, tuple)) or len(size_xyz) != 3:
                    raise ValueError('[E_VERIFY_MASK_CHANNEL] 核验记录缺少有效图像尺寸 size_xyz：' + name)
                verify_run._verify_mask_channel(spec, ch_names, ch_shapes, size_xyz)
                if (
                    not _number(st.get('threshold'))
                    or not math.isclose(float(st['threshold']), spec['threshold'], rel_tol=0.0, abs_tol=1e-8)
                    or not math.isclose(float(s.get('stored_manual_threshold', -1)), spec['threshold'], rel_tol=0.0, abs_tol=1e-8)
                ):
                    raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 主 IMS Surface 阈值与冻结方案不一致：' + name)
                if (
                    not _number(st.get('smooth_um'))
                    or not math.isclose(float(st['smooth_um']), spec['smooth_um'], rel_tol=0.0, abs_tol=1e-8)
                    or not math.isclose(float(s.get('smooth_um', -1)), spec['smooth_um'], rel_tol=0.0, abs_tol=1e-8)
                ):
                    raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 主 IMS Surface 平滑参数与冻结方案不一致：' + name)
            if 'objects' in st and (not isinstance(s.get('objects'), int) or s['objects'] < 0 or s['objects'] != st.get('objects')):
                raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 主 IMS Surface 对象数与核验记录不一致：' + name)
            if expected_agg == core.VOLUME_AGGREGATION:
                st_agg = st.get('aggregation')
                if st_agg is not None and st_agg != core.VOLUME_AGGREGATION:
                    raise ValueError('[E_RECOVERY_METHOD_MISMATCH] 主 IMS 阶段体积聚合方式与执行清单不一致：' + name)
                pieces = st.get('pieces_before_unify')
                if isinstance(pieces, int) and isinstance(s.get('objects'), int) and pieces != s['objects']:
                    raise ValueError('[E_RECOVERY_METHOD_MISMATCH] 主 IMS 碎片求和模式对象数与建面碎片数不一致（疑似旧 Unify 结果）：' + name)
                if st_agg is None and isinstance(pieces, int):
                    raise ValueError('[E_RECOVERY_METHOD_MISMATCH] 主 IMS 阶段缺少 fragment_sum 聚合标记（疑似旧 Unify 结果）：' + name)
            elif expected_agg is not None and st.get('aggregation') not in (None, expected_agg):
                raise ValueError('[E_RECOVERY_METHOD_MISMATCH] 主 IMS 阶段体积聚合方式与执行清单不一致：' + name)
            if expected_scope is not None and st.get('mask_scope') not in (None, expected_scope):
                raise ValueError('[E_RECOVERY_METHOD_MISMATCH] 主 IMS 阶段掩膜范围与执行清单不一致：' + name)
            if not math.isclose(float(s.get('saved_volume_sum', -1)), float(st['volume_um3']), rel_tol=1e-6, abs_tol=1e-6):
                raise ValueError('[E_RECOVERY_IMS_SURFACE_MISMATCH] 主 IMS HDF5 真实体积与核验 JSON 不一致：' + name)


def _nat_key(value):
    parts = re.split(r'(\d+)', str(value or ''))
    return tuple((0, int(p)) if p.isdigit() else (1, p.casefold()) for p in parts)


def _same_batch_identity(recorded_dir_str, folder):
    if not recorded_dir_str:
        return False
    rec = Path(str(recorded_dir_str))
    if rec.name != folder.name:
        return False
    if folder.name == 'batch':
        return rec.parent.name == folder.parent.name
    return True


def _mouse_sheet_titles(expected_mice):
    from excel_delivery import _safe_sheet_part
    used = {'小鼠汇总', '全部ROI明细', '参数与质控'}
    titles = {}
    for idx, m in enumerate(expected_mice):
        base = _safe_sheet_part('%s-%s' % (m['group'], m['mouse']))[:25] or ('mouse_%d' % (idx + 1))
        name = base
        suffix = 2
        while name in used:
            tail = '_%d' % suffix
            suffix += 1
            name = '%s%s' % (base[:31 - len(tail)], tail)
        used.add(name)
        titles[(m['group'], m['mouse'])] = name
    return titles


def file_summary(roi_records):
    grouped = {}
    for rec in roi_records:
        identity = rec['source'] or (rec['image'], rec['group'], rec['mouse'], rec['section'], rec['field'])
        grouped.setdefault(identity, []).append(rec)
    summaries = []
    for rows in sorted(grouped.values(), key=lambda records: (_nat_key(records[0]['image']), records[0]['source'])):
        first = rows[0]
        valid = [row for row in rows if row['valid']]
        ratios = [row for row in rows if row['cd68Iba1'] is not None]
        eng = sum(row['engulfed'] for row in valid)
        total = sum(row['total'] for row in valid)
        cd68 = sum(row['cd68'] for row in ratios) if ratios else None
        iba1 = sum(row['iba1'] for row in ratios) if ratios else None
        summaries.append({
            'image': first['image'], 'source': first['source'], 'mouse': first['mouse'],
            'n': len(rows), 'validN': len(valid),
            'meanPercent': sum(row['percent'] for row in valid) / len(valid) if valid else None,
            'weightedPercent': eng / total * 100.0 if total > 0 else None,
            'sumEngulfed': eng, 'sumTotal': total,
            'meanCd68Iba1': sum(row['cd68Iba1'] for row in ratios) / len(ratios) if ratios else None,
            'weightedCd68Iba1': cd68 / iba1 if iba1 else None,
            'sumCd68': cd68, 'sumIba1': iba1,
        })
    return summaries


def _expected_delivery_summary(results, report_rows, file_mode):
    roi_records = []
    for x, r in zip(results, report_rows):
        stages = x.get('stages') or {}
        eng = (
            float(stages['engulfed']['volume_um3'])
            if isinstance(stages.get('engulfed'), dict) and _number(stages['engulfed'].get('volume_um3'))
            else float(x['engulfed_um3'])
        )
        tot = (
            float(stages['total']['volume_um3'])
            if isinstance(stages.get('total'), dict) and _number(stages['total'].get('volume_um3'))
            else float(x['total_um3'])
        )
        pct = (eng / tot * 100.0) if (x.get('valid') is True and tot > 0) else None
        cd68 = (
            float(stages['compartment']['volume_um3'])
            if isinstance(stages.get('compartment'), dict) and _number(stages['compartment'].get('volume_um3'))
            else (float(x['cd68_um3']) if _number(x.get('cd68_um3')) else None)
        )
        iba1 = (
            float(stages['cell']['volume_um3'])
            if isinstance(stages.get('cell'), dict) and _number(stages['cell'].get('volume_um3'))
            else (float(x['iba1_um3']) if _number(x.get('iba1_um3')) else None)
        )
        cd68_iba1 = (cd68 / iba1) if (iba1 is not None and iba1 > 0 and cd68 is not None) else None
        source_box = r.get('roi') or x.get('source_roi') or _canonical_native_roi(r) or x.get('native_roi') or []
        native_box = _canonical_native_roi(r) or x.get('native_roi') or source_box
        mapping_status = str(
            r.get('native_mapping_status')
            or x.get('native_mapping_status')
            or ('same_verified' if list(source_box) == list(native_box) else '')
        )
        flags = list(dict.fromkeys(list(r.get('flags') or []) + list(x.get('flags') or [])))
        roi_records.append({
            'group': str(r.get('group') or ''),
            'mouse': str(r.get('mouse_id') or ''),
            'section': str(r.get('section_id') or ''),
            'field': str(r.get('field_id') or ''),
            'roi': str(r.get('candidate_id') or ''),
            'image': str(r.get('image') or ''),
            'source': str(r.get('path') or ''),
            'x0': float(source_box[0]) if len(source_box) > 0 and _number(source_box[0]) else None,
            'x1': float(source_box[1]) if len(source_box) > 1 and _number(source_box[1]) else None,
            'y0': float(source_box[2]) if len(source_box) > 2 and _number(source_box[2]) else None,
            'y1': float(source_box[3]) if len(source_box) > 3 and _number(source_box[3]) else None,
            'z0': float(source_box[4]) if len(source_box) > 4 and _number(source_box[4]) else None,
            'z1': float(source_box[5]) if len(source_box) > 5 and _number(source_box[5]) else None,
            'nativeZ0': float(native_box[4]) if len(native_box) > 4 and _number(native_box[4]) else None,
            'nativeZ1': float(native_box[5]) if len(native_box) > 5 and _number(native_box[5]) else None,
            'zMappingStatus': mapping_status,
            'engulfed': eng,
            'total': tot,
            'percent': pct,
            'cd68': cd68,
            'iba1': iba1,
            'cd68Iba1': cd68_iba1,
            'valid': bool(x.get('valid') is True and pct is not None),
            'flags': '；'.join(flags),
        })
    roi_records.sort(key=lambda a: (
        a['group'].casefold(), a['mouse'].casefold(),
        _nat_key(a['section']), _nat_key(a['field']), _nat_key(a['roi']),
    ))
    if file_mode:
        summary = file_summary(roi_records)
        return roi_records, summary, len(summary)
    seen_mice = {}
    for rec in roi_records:
        mk = (rec['group'], rec['mouse'])
        seen_mice.setdefault(mk, []).append(rec)
    mouse_summary = []
    for mk in sorted(seen_mice, key=lambda a: (a[0].casefold(), a[1].casefold())):
        rows = seen_mice[mk]
        good = [r for r in rows if r['valid']]
        good_ci = [r for r in rows if r['cd68Iba1'] is not None]
        sum_eng = sum(r['engulfed'] for r in good)
        sum_tot = sum(r['total'] for r in good)
        sum_cd68 = sum((r['cd68'] or 0.0) for r in good_ci) if good_ci else None
        sum_iba1 = sum((r['iba1'] or 0.0) for r in good_ci) if good_ci else None
        mouse_summary.append({
            'group': mk[0],
            'mouse': mk[1],
            'n': len(rows),
            'validN': len(good),
            'meanPercent': (sum(r['percent'] for r in good) / len(good)) if good else None,
            'weightedPercent': (sum_eng / sum_tot * 100.0) if sum_tot > 0 else None,
            'sumEngulfed': sum_eng,
            'sumTotal': sum_tot,
            'meanCd68Iba1': (sum(r['cd68Iba1'] for r in good_ci) / len(good_ci)) if good_ci else None,
            'weightedCd68Iba1': (sum_cd68 / sum_iba1) if (sum_iba1 and sum_iba1 > 0) else None,
            'sumCd68': sum_cd68,
            'sumIba1': sum_iba1,
        })
    field_count = len({(r['group'], r['mouse'], r['section'], r['field']) for r in roi_records})
    return roi_records, mouse_summary, field_count


def _close_or_eq(actual, expected):
    if expected is None:
        return actual is None
    return _number(actual) and math.isclose(actual, expected, rel_tol=1e-5, abs_tol=1e-6)


def _valid_percent_cell_format(cell):
    return '%' not in str(getattr(cell, 'number_format', '') or '')


def _valid_excel_delivery(folder, target, report, results=None, check_run_copy=True):
    """Verify delivered .xlsx, archive run_copy, XML parts, verification_report.json, and all cell/unit values."""
    folder = core._win_long_path(folder)
    target = path_for_io(target)
    report = path_for_io(report)
    run_copy = folder / target.name
    if not target.is_file() or not report.is_file():
        return False
    if check_run_copy:
        if not run_copy.is_file():
            return False
        try:
            if core.sha256(run_copy) != core.sha256(target):
                return False
        except OSError:
            return False
    try:
        with zipfile.ZipFile(target, 'r') as zf:
            if zf.testzip() is not None:
                return False
            names = set(zf.namelist())
            for req_part in ('xl/workbook.xml', '[Content_Types].xml', 'xl/_rels/workbook.xml.rels'):
                if req_part not in names:
                    return False
            for member in names:
                if member == '[Content_Types].xml' or member.endswith('.xml') or member.endswith('.rels'):
                    ET.fromstring(zf.read(member))
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile, ET.ParseError):
        return False
    try:
        rep = _object(report)
        if not rep:
            return False
    except (OSError, ValueError, TypeError):
        return False

    if not results:
        return False
    try:
        manifest_ref = _object(folder / 'manifest.json') if (folder / 'manifest.json').is_file() else {}
        exec_path = folder / 'execution_manifest.json'
        exec_manifest = _object(exec_path) if exec_path.is_file() else manifest_ref
        snapshot_ref = _object(folder / 'project_snapshot.json') if (folder / 'project_snapshot.json').is_file() else {}
    except (OSError, ValueError, TypeError):
        return False
    verified_results = [x for x in results.values() if x.get('verified') is True]
    report_rows = reporting_rows([x.get('row') or {} for x in verified_results], exec_manifest, snapshot_ref)
    statistical_unit = reporting_unit(report_rows)
    file_mode = statistical_unit == 'file'
    expected_rois, expected_summary, expected_field_count = _expected_delivery_summary(verified_results, report_rows, file_mode)
    expected_mice = [] if file_mode else expected_summary
    if (
        rep.get('verifiedRoiCount') != len(expected_rois)
        or rep.get('fieldCount') != expected_field_count
        or (rep.get('mouseCount') is not None if file_mode else rep.get('mouseCount') != len(expected_mice))
        or rep.get('percentCrossCheck') != 'passed'
        or rep.get('xlsxZipIntegrity') != 'passed'
    ):
        return False
    if rep.get('statisticalUnit', 'mouse') != statistical_unit:
        return False
    if file_mode:
        reported = rep.get('fileSummary')
        if not isinstance(reported, list) or len(reported) != len(expected_summary):
            return False
        for actual, expected_file in zip(reported, expected_summary):
            if not isinstance(actual, dict) or any(actual.get(key) != expected_file[key] for key in FILE_SUMMARY_KEYS[:5]):
                return False
            if any(not _close_or_eq(actual.get(key), expected_file[key]) for key in FILE_SUMMARY_KEYS[5:]):
                return False
    rec_run_dir = rep.get('sourceRunDir') or rep.get('runDir') or ''
    if not _same_batch_identity(rec_run_dir, folder):
        return False
    rec_wb = rep.get('savedWorkbookPath') or rep.get('outputPath') or ''
    if not rec_wb or Path(str(rec_wb)).name != target.name:
        return False
    rep_mice = rep.get('mouseSummary')
    if not isinstance(rep_mice, list) or len(rep_mice) != len(expected_mice):
        return False
    for got_m, exp_m in zip(rep_mice, expected_mice):
        if not isinstance(got_m, dict):
            return False
        if (
            got_m.get('group') != exp_m['group']
            or got_m.get('mouse') != exp_m['mouse']
            or got_m.get('n') != exp_m['n']
            or got_m.get('validN') != exp_m['validN']
            or not _close_or_eq(got_m.get('meanPercent'), exp_m['meanPercent'])
            or not _close_or_eq(got_m.get('weightedPercent'), exp_m['weightedPercent'])
            or not _close_or_eq(got_m.get('sumEngulfed'), exp_m['sumEngulfed'])
            or not _close_or_eq(got_m.get('sumTotal'), exp_m['sumTotal'])
            or not _close_or_eq(got_m.get('meanCd68Iba1'), exp_m['meanCd68Iba1'])
            or not _close_or_eq(got_m.get('weightedCd68Iba1'), exp_m['weightedCd68Iba1'])
            or not _close_or_eq(got_m.get('sumCd68'), exp_m['sumCd68'])
            or not _close_or_eq(got_m.get('sumIba1'), exp_m['sumIba1'])
        ):
            return False

    import openpyxl
    wb = None
    try:
        wb = openpyxl.load_workbook(target, data_only=True, read_only=True)
        mouse_titles = _mouse_sheet_titles(expected_mice)
        req_sheets = {FILE_SHEET if file_mode else '小鼠汇总', '全部ROI明细', '参数与质控'} | set(mouse_titles.values())
        if not req_sheets.issubset(set(wb.sheetnames)):
            return False
        if file_mode and set(wb.sheetnames) != req_sheets:
            return False
        qc_ws = wb['参数与质控']
        qc_map = {}
        for row in qc_ws.iter_rows(min_row=1, max_col=2, values_only=True):
            if not row or row[0] is None:
                continue
            key_name = str(row[0])
            if key_name == '质控状态':
                break
            qc_map[key_name] = row[1]
        if not _same_batch_identity(str(qc_map.get('run_dir') or ''), folder):
            return False
        final_ref = _object(folder / 'final_verified.json') if (folder / 'final_verified.json').is_file() else {}
        results_ref = _object(folder / 'results.json') if (folder / 'results.json').is_file() else {}
        if (final_ref or file_mode) and str(qc_map.get('统计单位') or '') != statistical_unit:
            return False
        if snapshot_ref and 'coordinate_system' in snapshot_ref:
            if str(qc_map.get('ROI坐标系') or '') != str(snapshot_ref.get('coordinate_system') or ''):
                return False
        m_ref = results_ref.get('method') or exec_manifest.get('method') or manifest_ref.get('method')
        exp_agg, exp_scope, exp_agg_label, exp_scope_label = core.execution_method_labels(m_ref, exec_manifest or manifest_ref, verified_results)
        has_explicit_exec_method = bool(
            (isinstance(m_ref, dict) and ('volume_aggregation' in m_ref or 'mask_scope' in m_ref))
            or 'volume_aggregation' in exec_manifest
            or 'mask_scope' in exec_manifest
        )
        if (has_explicit_exec_method or 'volumeAggregation' in rep) and rep.get('volumeAggregation') != exp_agg:
            return False
        if (has_explicit_exec_method or 'maskScope' in rep) and rep.get('maskScope') != exp_scope:
            return False
        if (has_explicit_exec_method or '体积聚合方式' in qc_map) and str(qc_map.get('体积聚合方式') or '') != exp_agg_label:
            return False
        if (has_explicit_exec_method or '掩膜范围' in qc_map) and str(qc_map.get('掩膜范围') or '') != exp_scope_label:
            return False
        if isinstance(m_ref, dict):
            roles_ref = m_ref.get('roles') or {}
            for role_key, default_prot in (('target', 'MOAB2'), ('cell', 'IBA1'), ('compartment', 'CD68')):
                role_obj = roles_ref.get(role_key) or {}
                role_label = '%s通道/阈值' % (role_obj.get('protein') or default_prot)
                exp_role_val = '%s / %s' % (role_obj.get('channel', ''), role_obj.get('threshold', ''))
                if str(qc_map.get(role_label) or '') != exp_role_val:
                    return False
            exp_smooth = float(m_ref['smooth_um']) if _number(m_ref.get('smooth_um')) else None
            if not _close_or_eq(qc_map.get('平滑 (µm)'), exp_smooth):
                return False
            for m_key, qc_label in (
                ('automatic_threshold', '自动阈值'),
                ('background_subtraction', '背景扣除'),
                ('split_touching_objects', '拆分接触对象'),
            ):
                if str(qc_map.get(qc_label) or '') != ('是' if m_ref.get(m_key) else '否'):
                    return False

        if file_mode:
            file_ws = wb[FILE_SHEET]
            header = next(file_ws.iter_rows(min_row=4, max_row=4, max_col=len(FILE_SUMMARY_HEADERS), values_only=True), ())
            if list(header) != FILE_SUMMARY_HEADERS:
                return False
            file_rows = list(file_ws.iter_rows(min_row=5, max_col=len(FILE_SUMMARY_HEADERS)))
            if len(file_rows) != len(expected_summary):
                return False
            for row, expected_file in zip(file_rows, expected_summary):
                if not _valid_percent_cell_format(row[5]) or not _valid_percent_cell_format(row[6]):
                    return False
                expected_ids = (expected_file['image'], expected_file['source'], expected_file['mouse'] or ANIMAL_UNSPECIFIED)
                if tuple(str(cell.value or '') for cell in row[:3]) != expected_ids:
                    return False
                if tuple(cell.value for cell in row[3:5]) != (expected_file['n'], expected_file['validN']):
                    return False
                if any(not _close_or_eq(cell.value, expected_file[key]) for cell, key in zip(row[5:], FILE_SUMMARY_KEYS[5:])):
                    return False

        sum_ws = wb['小鼠汇总'] if not file_mode else None
        exp_sum_headers = [
            '组别', '小鼠', '已核验ROI数', '有效ROI数', '有效ROI百分比算术均值 (0–100)', '体积加权比 (0–100)',
            'Engulfed体积合计 (µm³)', 'Total体积合计 (µm³)', 'CD68/IBA1比值均值', 'CD68/IBA1体积加权比值',
            'CD68体积合计 (µm³)', 'IBA1体积合计 (µm³)',
        ]
        sum_hdr_row = next(sum_ws.iter_rows(min_row=4, max_row=4, max_col=12, values_only=True), None) if sum_ws else None
        if not file_mode and (not sum_hdr_row or [str(v or '') for v in sum_hdr_row] != exp_sum_headers):
            return False
        got_mice = []
        for row in sum_ws.iter_rows(min_row=5, max_col=12, values_only=False) if sum_ws else ():
            if not row or (row[0].value is None and row[1].value is None):
                continue
            got_mice.append(row)
        if len(got_mice) != len(expected_mice):
            return False
        for row, exp_m in zip(got_mice, expected_mice):
            if not _valid_percent_cell_format(row[4]) or not _valid_percent_cell_format(row[5]):
                return False
            if (
                str(row[0].value or '') != exp_m['group']
                or str(row[1].value or '') != exp_m['mouse']
                or row[2].value != exp_m['n']
                or row[3].value != exp_m['validN']
                or not _close_or_eq(row[4].value, exp_m['meanPercent'])
                or not _close_or_eq(row[5].value, exp_m['weightedPercent'])
                or not _close_or_eq(row[6].value, exp_m['sumEngulfed'])
                or not _close_or_eq(row[7].value, exp_m['sumTotal'])
                or not _close_or_eq(row[8].value, exp_m['meanCd68Iba1'])
                or not _close_or_eq(row[9].value, exp_m['weightedCd68Iba1'])
                or not _close_or_eq(row[10].value, exp_m['sumCd68'])
                or not _close_or_eq(row[11].value, exp_m['sumIba1'])
            ):
                return False

        detail_ws = wb['全部ROI明细']
        exp_detail_legacy = [
            '组别', '小鼠', '脑片', '视野', 'ROI', '图像',
            'X起始(voxel)', 'X结束(voxel)', 'Y起始(voxel)', 'Y结束(voxel)', 'Z起始(voxel)', 'Z结束(voxel)',
            'Engulfed (µm³)', 'Total (µm³)', '百分比(0–100)', '有效', '已核验', 'flags',
            'CD68 (µm³)', 'IBA1 (µm³)', 'CD68/IBA1比值',
        ]
        exp_detail_new = exp_detail_legacy + ['Imaris原生Z起始(voxel)', 'Imaris原生Z结束(voxel)', 'Z映射状态']
        all_same_z = all(_close_or_eq(r['z0'], r['nativeZ0']) and _close_or_eq(r['z1'], r['nativeZ1']) for r in expected_rois)
        if file_mode:
            exp_detail_new.append('源文件')
        raw_detail_hdr = next(detail_ws.iter_rows(min_row=3, max_row=3, max_col=len(exp_detail_new), values_only=True), None)
        if not raw_detail_hdr:
            return False
        detail_hdr = [str(v or '') for v in raw_detail_hdr]
        while detail_hdr and detail_hdr[-1] == '':
            detail_hdr.pop()
        if detail_hdr == exp_detail_new:
            has_native_cols = True
        elif not file_mode and check_run_copy and all_same_z and detail_hdr == exp_detail_legacy:
            has_native_cols = False
        else:
            return False
        detail_col_count = len(exp_detail_new) if has_native_cols else len(exp_detail_legacy)
        got_rois = []
        for row in detail_ws.iter_rows(min_row=4, max_col=detail_col_count, values_only=False):
            if not row or (row[0].value is None and row[1].value is None and row[4].value is None):
                continue
            got_rois.append(row)
        if len(got_rois) != len(expected_rois):
            return False
        for row, exp_r in zip(got_rois, expected_rois):
            if len(row) < detail_col_count or not _valid_percent_cell_format(row[14]):
                return False
            expected_mouse = exp_r['mouse'] or (ANIMAL_UNSPECIFIED if file_mode else '')
            if (
                str(row[0].value or '') != exp_r['group']
                or str(row[1].value or '') != expected_mouse
                or str(row[2].value or '') != exp_r['section']
                or str(row[3].value or '') != exp_r['field']
                or str(row[4].value or '') != exp_r['roi']
                or str(row[5].value or '') != exp_r['image']
                or not _close_or_eq(row[6].value, exp_r['x0'])
                or not _close_or_eq(row[7].value, exp_r['x1'])
                or not _close_or_eq(row[8].value, exp_r['y0'])
                or not _close_or_eq(row[9].value, exp_r['y1'])
                or not _close_or_eq(row[10].value, exp_r['z0'])
                or not _close_or_eq(row[11].value, exp_r['z1'])
                or not _close_or_eq(row[12].value, exp_r['engulfed'])
                or not _close_or_eq(row[13].value, exp_r['total'])
                or not _close_or_eq(row[14].value, exp_r['percent'])
                or bool(row[15].value) is not exp_r['valid']
                or bool(row[16].value) is not True
                or str(row[17].value or '') != exp_r['flags']
                or not _close_or_eq(row[18].value, exp_r['cd68'])
                or not _close_or_eq(row[19].value, exp_r['iba1'])
                or not _close_or_eq(row[20].value, exp_r['cd68Iba1'])
            ):
                return False
            if has_native_cols:
                if (
                    not _close_or_eq(row[21].value, exp_r['nativeZ0'])
                    or not _close_or_eq(row[22].value, exp_r['nativeZ1'])
                    or str(row[23].value or '') != exp_r['zMappingStatus']
                ):
                    return False
            if file_mode and str(row[24].value or '') != exp_r['source']:
                return False

        exp_mouse_headers = ['记录类型'] + (exp_detail_new if has_native_cols else exp_detail_legacy)
        mouse_col_count = 25 if has_native_cols else 22
        for mk, title in mouse_titles.items():
            m_ws = wb[title]
            raw_m_hdr = next(m_ws.iter_rows(min_row=4, max_row=4, max_col=mouse_col_count, values_only=True), None)
            if not raw_m_hdr:
                return False
            m_hdr = [str(v or '') for v in raw_m_hdr]
            while m_hdr and m_hdr[-1] == '':
                m_hdr.pop()
            if m_hdr != exp_mouse_headers:
                return False
            exp_m_rois = [r for r in expected_rois if (r['group'], r['mouse']) == mk]
            expected_sheet_rows = []
            sections = sorted({r['section'] for r in exp_m_rois}, key=_nat_key)
            for sec in sections:
                sec_rows = [r for r in exp_m_rois if r['section'] == sec]
                expected_sheet_rows.append(('脑片', sec_rows[0]['group'], mk[1], sec, '', None))
                fields = sorted({r['field'] for r in sec_rows}, key=_nat_key)
                for fld in fields:
                    fld_rows = [r for r in sec_rows if r['field'] == fld]
                    expected_sheet_rows.append(('视野', fld_rows[0]['group'], mk[1], sec, fld, None))
                    for r in sorted(fld_rows, key=lambda x: _nat_key(x['roi'])):
                        expected_sheet_rows.append(('ROI', r['group'], r['mouse'], r['section'], r['field'], r))
            got_sheet_rows = []
            for row in m_ws.iter_rows(min_row=5, max_col=mouse_col_count, values_only=False):
                if not row or all(c.value is None or str(c.value) == '' for c in row):
                    continue
                got_sheet_rows.append(row)
            if len(got_sheet_rows) != len(expected_sheet_rows):
                return False
            blank_cols = (7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 19, 20, 21, 22, 23) if has_native_cols else (7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 19, 20, 21)
            for row, exp_item in zip(got_sheet_rows, expected_sheet_rows):
                if len(row) < mouse_col_count:
                    return False
                rec_type, exp_g, exp_m_id, exp_sec, exp_fld, exp_r = exp_item
                if (
                    str(row[0].value or '') != rec_type
                    or str(row[1].value or '') != exp_g
                    or str(row[2].value or '') != exp_m_id
                    or str(row[3].value or '') != exp_sec
                    or str(row[4].value or '') != exp_fld
                ):
                    return False
                if rec_type in ('脑片', '视野'):
                    if str(row[5].value or '') != '' or str(row[6].value or '') != '' or str(row[18].value or '') != '':
                        return False
                    if has_native_cols and str(row[24].value or '') != '':
                        return False
                    if any(row[col_i].value is not None for col_i in blank_cols):
                        return False
                    continue
                if not _valid_percent_cell_format(row[15]):
                    return False
                if (
                    str(row[5].value or '') != exp_r['roi']
                    or str(row[6].value or '') != exp_r['image']
                    or not _close_or_eq(row[7].value, exp_r['x0'])
                    or not _close_or_eq(row[8].value, exp_r['x1'])
                    or not _close_or_eq(row[9].value, exp_r['y0'])
                    or not _close_or_eq(row[10].value, exp_r['y1'])
                    or not _close_or_eq(row[11].value, exp_r['z0'])
                    or not _close_or_eq(row[12].value, exp_r['z1'])
                    or not _close_or_eq(row[13].value, exp_r['engulfed'])
                    or not _close_or_eq(row[14].value, exp_r['total'])
                    or not _close_or_eq(row[15].value, exp_r['percent'])
                    or bool(row[16].value) is not exp_r['valid']
                    or bool(row[17].value) is not True
                    or str(row[18].value or '') != exp_r['flags']
                    or not _close_or_eq(row[19].value, exp_r['cd68'])
                    or not _close_or_eq(row[20].value, exp_r['iba1'])
                    or not _close_or_eq(row[21].value, exp_r['cd68Iba1'])
                ):
                    return False
                if has_native_cols:
                    if (
                        not _close_or_eq(row[22].value, exp_r['nativeZ0'])
                        or not _close_or_eq(row[23].value, exp_r['nativeZ1'])
                        or str(row[24].value or '') != exp_r['zMappingStatus']
                    ):
                        return False
    except Exception:
        return False
    finally:
        if wb is not None:
            wb.close()
    return True


def verify_single_field_job(job, child_path):
    """Verify an intact completed field job without requiring converted_sources if already verified."""
    job = Path(job).resolve()
    child_path = Path(child_path).resolve()
    child = _object(child_path)
    child_rows = _rows(child)
    digest = core.sha256(child_path)
    final_summary = _object(job / 'final_verified.json')
    finals = {Path(field['final_ims']).resolve() for field in final_summary['fields']}
    if not finals:
        raise ValueError('[E_RECOVERY_IMS_MISMATCH] 缺少视野核验 IMS 记录')
    res = _verified_results(job, child_path, child_rows, set(finals), manifest_obj=child)
    results_obj = _object(job / 'results.json')
    rows = results_obj.get('results') or []
    if len(rows) != len(res) or {row['row']['key']: row for row in rows} != res:
        raise ValueError('[E_RECOVERY_ROI_MISMATCH] 视野汇总结果与核验记录不一致')
    return res


def _verified_results(folder, manifest_path, expected, final_paths, manifest_obj=None):
    digest = core.sha256(manifest_path)
    manifest_data = manifest_obj if manifest_obj is not None else _object(manifest_path)
    results = {}
    records = sorted(folder.glob('*/field_verified.json'))
    if not records:
        raise ValueError('[E_RECOVERY_NO_VERIFIED] 缺少视野核验记录')
    for path in records:
        record = _object(path)
        if (record['manifest_sha256'] != digest
                or record['saved_parameters_verified'] is not True
                or record['raw_channels_unchanged'] is not True):
            raise ValueError('[E_RECOVERY_MANIFEST_MISMATCH] 视野核验记录与执行清单不一致')
        final = Path(record['final_ims']).resolve()
        if final not in final_paths or core.sha256(final) != record['final_sha256']:
            raise ValueError('[E_RECOVERY_IMS_CHANGED] 核验后的 IMS 文件缺失或已变化')
        final_paths.remove(final)
        _verify_record_against_ims(final, record, manifest_data)
        for result in record['results']:
            row = result['row']
            key = row['key']
            if key in results or row != expected.get(key) or result.get('verified') is not True:
                raise ValueError('[E_RECOVERY_ROI_MISMATCH] 视野核验记录中的 ROI 不一致')
            _validate_result_metrics(result, expected_row=expected.get(key))
            results[key] = result
    if results.keys() != expected.keys():
        raise ValueError('[E_RECOVERY_ROI_INCOMPLETE] 视野核验记录未覆盖全部 ROI')
    return results


def _rows(manifest):
    rows = {row['key']: row for row in manifest['approved']}
    if not rows or len(rows) != len(manifest['approved']):
        raise ValueError('[E_RECOVERY_BAD_MANIFEST] 执行清单缺少 ROI 或含重复 ROI')
    return rows


def _delivery(folder, verification, state, results=None, repair_delivery=False, delivery_meta=None):
    linked = []
    recovered = False
    readable = verification.get('readable_ims')
    if readable is not None:
        paths = [Path(name).absolute() for name in readable['files']]
        finals = [Path(field['final_ims']) for field in verification['fields']]
        if len(set(paths)) != len(paths) or len(paths) != len(finals):
            raise ValueError('[E_RECOVERY_IMS_LIST] IMS 交付清单不完整或有重复')
        if any(not path.is_file() for path in paths):
            if state is None:
                raise ValueError('[E_RECOVERY_NO_CHECKPOINT] 缺少可恢复 IMS 交付的批次检查点')
            from batch_runner import export_readable_ims
            try:
                res_ims = export_readable_ims(folder, state, expected_files=set(paths), quarantine_conflicts=repair_delivery)
            except ValueError as exc:
                if '交付位置已有不同内容的文件' in str(exc) and not repair_delivery:
                    raise RecoveryError(
                        str(exc),
                        damaged_fields=[],
                        repairable=True,
                        delivery_only=True,
                        damaged_deliveries=[str(p) for p in paths],
                    ) from exc
                raise
            if delivery_meta is not None and res_ims.get('quarantined_conflicts'):
                delivery_meta.setdefault('quarantined_conflicts', []).extend(res_ims['quarantined_conflicts'])
            recovered = True
        if state is not None and all(path.is_file() for path in paths) and not recovered:
            from batch_runner import export_readable_ims
            try:
                res_ims = export_readable_ims(folder, state, expected_files=set(paths), quarantine_conflicts=repair_delivery)
            except ValueError as exc:
                if '交付位置已有不同内容的文件' in str(exc) and not repair_delivery:
                    raise RecoveryError(
                        str(exc),
                        damaged_fields=[],
                        repairable=True,
                        delivery_only=True,
                        damaged_deliveries=[str(p) for p in paths],
                    ) from exc
                raise
            if res_ims.get('quarantined_conflicts'):
                if delivery_meta is not None:
                    delivery_meta.setdefault('quarantined_conflicts', []).extend(res_ims['quarantined_conflicts'])
                recovered = True
        def identity(path):
            info = path.stat()
            return info.st_dev, info.st_ino
        final_ids = {identity(final) for final in finals}
        final_resolved = {final.resolve() for final in finals}
        linked = [str(path) for path in paths if identity(path) in final_ids and path.resolve() not in final_resolved]
    workbook = verification.get('workbook')
    if workbook is not None:
        from excel_delivery import output_dir_for_run
        target = Path(workbook).absolute()
        if target.parent != output_dir_for_run(folder).absolute() or path_for_io(target).is_symlink():
            raise ValueError('[E_WORKBOOK_PATH] 汇总 Excel 交付目标路径异常，已拒绝覆盖')
        report = target.parent / 'verification_report.json'
        journal = folder / 'excel_publish_pending.json'
        if path_for_io(journal).exists() or not _valid_excel_delivery(folder, target, report, results=results):
            _publish_excel(folder, target, report, journal, results=results)
            recovered = True
    return recovered, linked


def _publish_excel(folder, target, report, journal, results=None):
    import excel_delivery as ed_mod
    from excel_delivery import export_workbook
    import os
    import shutil
    target_io = path_for_io(target)
    report_io = path_for_io(report)
    journal_io = path_for_io(journal)
    target_parent_io = core._win_long_path(target.parent)
    target_parent_io.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.xr-', dir=target_parent_io) as staging_io:
        staging = target.parent / Path(staging_io).name
        try:
            book = Path(export_workbook(folder, staging, target.name, record_in_run=False))
        except ValueError as exc:
            if 'E_EXCEL_VERIFY_FAILED' in str(exc):
                raise RecoveryError(
                    str(exc),
                    damaged_fields=[],
                    repairable=True,
                    delivery_only=True,
                    damaged_deliveries=[str(target)],
                ) from exc
            raise
        book_io = path_for_io(book)
        staged_report = path_for_io(book.parent / report.name)
        data = _object(staged_report)
        data.update(savedWorkbookPath=str(target), outputPath=str(target))
        core.atomic_json(staged_report, data)
        if results and hasattr(ed_mod, '_build_workbook_pure'):
            if not _valid_excel_delivery(folder, book, staged_report, results=results, check_run_copy=False):
                raise RecoveryError(
                    '[E_EXCEL_VERIFY_FAILED] 新生成的 Excel 工作簿未通过独立内容与层级核验，已拒绝发布并保留原交付文件',
                    damaged_fields=[],
                    repairable=True,
                    delivery_only=True,
                    damaged_deliveries=[str(target)],
                )
        core.atomic_json(journal, {'workbook': str(target)})
        run_copy = folder / target.name
        run_copy_io = path_for_io(run_copy)
        needs_run_copy = run_copy_io.resolve() != target_io.resolve()
        had_all_existing = target_io.is_file() and report_io.is_file() and (not needs_run_copy or run_copy_io.is_file())
        bak_target = ed_mod._backup_existing_file(target, target.parent, '.xpub_out-') if had_all_existing else None
        bak_report = ed_mod._backup_existing_file(report, target.parent, '.xpub_rep-') if had_all_existing else None
        bak_runcopy = ed_mod._backup_existing_file(run_copy, folder, '.xpub_rc-') if (had_all_existing and needs_run_copy) else None
        with tempfile.NamedTemporaryFile(dir=core._win_long_path(folder), delete=False) as temporary:
            staged_copy = Path(temporary.name)
        committed = []
        try:
            shutil.copy2(book_io, staged_copy)
            os.replace(book_io, target_io)
            if had_all_existing:
                committed.append((target, bak_target))
            os.replace(staged_report, report_io)
            if had_all_existing:
                committed.append((report, bak_report))
            if needs_run_copy:
                os.replace(staged_copy, run_copy_io)
                if had_all_existing:
                    committed.append((run_copy, bak_runcopy))
            core.atomic_json(folder / 'excel_export_path.json', {
                'workbook': str(target), 'run_copy': str(run_copy), 'verification_report': str(report)})
            journal_io.unlink(missing_ok=True)
        except Exception as exc:
            if had_all_existing:
                unrolled = ed_mod._rollback_replaced_files(committed)
                if not unrolled:
                    journal_io.unlink(missing_ok=True)
                else:
                    core.atomic_json(journal, {
                        'workbook': str(target),
                        'partial_updated': unrolled,
                        'error': str(exc),
                    })
            raise
        finally:
            staged_copy.unlink(missing_ok=True)
            for bak in (bak_target, bak_report, bak_runcopy):
                if bak is not None:
                    bak.unlink(missing_ok=True)


def _validate_run_folder(folder, manifest_path, manifest=None):
    is_default = folder.parent == (core.DATA / 'runs').resolve()
    if is_default:
        if manifest_path.parent != folder:
            raise ValueError('[E_RECOVERY_PATH] 执行清单不在已完成批次目录内')
        return
    if folder.name == 'batch':
        from engine import output_route
        output_route.checked(folder)
        if manifest_path.parent != folder:
            raise ValueError('[E_RECOVERY_PATH] 执行清单不在已完成批次目录内')
        if manifest is not None:
            routed = manifest.get('output_batch')
            if not routed or output_route.checked(routed).resolve() != folder:
                raise ValueError('[E_RECOVERY_PATH] 自定义输出批次路径不匹配')
        return
    raise ValueError('[E_RECOVERY_PATH] 执行清单不在已完成批次目录内')


def _write_summary_csvs(folder, ordered_results, force_create=False, report_rows=None, statistical_unit=None):
    """Write the CSVs for the applicable reporting unit from the verified ROI metrics."""
    if not ordered_results:
        return False
    csv_names = ('ROI_results.csv', 'field_summary.csv', 'section_summary.csv', 'mouse_summary.csv')
    has_csv_contract = (
        force_create
        or any((folder / name).is_file() for name in csv_names)
        or any(isinstance(r.get('stages'), dict) for r in ordered_results)
    )
    if not has_csv_contract:
        return False
    if report_rows is None:
        report_rows = [r['row'] for r in ordered_results]
    file_mode = (statistical_unit or reporting_unit(report_rows)) == 'file'
    rows = []
    for r, row in zip(ordered_results, report_rows):
        box = row.get('roi') or [None] * 6
        stages = r.get('stages') or {}
        cd68_v = r.get('cd68_um3') if r.get('cd68_um3') is not None else (stages.get('compartment') or {}).get('volume_um3')
        iba1_v = r.get('iba1_um3') if r.get('iba1_um3') is not None else (stages.get('cell') or {}).get('volume_um3')
        ci_ratio = (
            r.get('cd68_iba1_ratio')
            if r.get('cd68_iba1_ratio') is not None
            else ((cd68_v / iba1_v) if (iba1_v and iba1_v > 0 and cd68_v is not None) else None)
        )
        rows.append({
            'group': row.get('group', ''),
            'mouse_id': row.get('mouse_id', ''),
            'section_id': row.get('section_id', ''),
            'field_id': row.get('field_id', ''),
            'image': row.get('image', ''),
            'roi_id': row.get('candidate_id', ''),
            'Xmin': box[0],
            'Xmax': box[1],
            'Ymin': box[2],
            'Ymax': box[3],
            'Zmin': box[4],
            'Zmax': box[5],
            'engulfed_um3': r['engulfed_um3'],
            'total_um3': r['total_um3'],
            'percent': r['percent'],
            'cd68_um3': cd68_v,
            'iba1_um3': iba1_v,
            'cd68_iba1_ratio': ci_ratio,
            'valid': r['valid'],
            'flags': '；'.join(r.get('flags') or []),
        })
        if file_mode:
            rows[-1]['source'] = row.get('path', '')
            rows[-1]['animal_identity'] = 'specified' if rows[-1]['mouse_id'] else 'unspecified'

    payloads = {}
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator='\r\n')
    w.writeheader()
    w.writerows(rows)
    payloads['ROI_results.csv'] = buf.getvalue().encode('utf-8-sig')

    levels = (('field', ['group', 'mouse_id', 'section_id', 'field_id', 'image', 'source', 'animal_identity']),) if file_mode else (
        ('field', ['group', 'mouse_id', 'section_id', 'field_id']),
        ('section', ['group', 'mouse_id', 'section_id']),
        ('mouse', ['group', 'mouse_id']),
    )
    for level, keys in levels:
        grouped = defaultdict(list)
        for rec in rows:
            grouped[tuple(rec[k] for k in keys)].append(rec)
        summary_rows = []
        for key, values in grouped.items():
            valid_rows = [rec for rec in values if rec['valid']]
            den = sum(rec['total_um3'] for rec in valid_rows)
            num = sum(rec['engulfed_um3'] for rec in valid_rows)
            ci_valid = [rec for rec in values if rec.get('cd68_iba1_ratio') is not None]
            cd68_sum = sum((rec.get('cd68_um3') or 0.0) for rec in ci_valid)
            iba1_sum = sum((rec.get('iba1_um3') or 0.0) for rec in ci_valid)
            summary_rows.append({
                **dict(zip(keys, key)),
                'roi_count': len(values),
                'valid_roi_count': len(valid_rows),
                'mean_plaque_percent': sum(rec['percent'] for rec in valid_rows) / len(valid_rows) if valid_rows else None,
                'volume_weighted_percent': num / den * 100 if den else None,
                'engulfed_sum_um3': num,
                'total_sum_um3': den,
                'mean_cd68_iba1_ratio': sum(rec['cd68_iba1_ratio'] for rec in ci_valid) / len(ci_valid) if ci_valid else None,
                'weighted_cd68_iba1_ratio': cd68_sum / iba1_sum if iba1_sum > 0 else None,
                'cd68_sum_um3': cd68_sum if ci_valid else None,
                'iba1_sum_um3': iba1_sum if ci_valid else None,
            })
        sbuf = io.StringIO()
        sw = csv.DictWriter(sbuf, fieldnames=list(summary_rows[0]), lineterminator='\r\n')
        sw.writeheader()
        sw.writerows(summary_rows)
        payloads[level + '_summary.csv'] = sbuf.getvalue().encode('utf-8-sig')

    changed = False
    for name, expected_bytes in payloads.items():
        target = folder / name
        if target.is_file():
            try:
                if target.read_bytes() == expected_bytes:
                    continue
            except OSError:
                pass
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(expected_bytes)
        try:
            tmp_path.replace(target)
        finally:
            tmp_path.unlink(missing_ok=True)
        changed = True
    if file_mode:
        for name in ('section_summary.csv', 'mouse_summary.csv'):
            target = folder / name
            if target.is_file():
                target.unlink()
                changed = True
    return changed


DELIVERY_PENDING = 'delivery_publish_pending.json'


def pending_delivery(folder):
    folder = path_for_io(Path(folder))
    if any((folder / name).is_file() for name in (DELIVERY_PENDING, 'excel_publish_pending.json')):
        return True
    # Older builds could finish publishing Excel and then lose the IMS repair entry.
    try:
        state = _object(folder / 'batch_state.json')
        summary = _object(folder / 'final_verified.json')
        return (state.get('status') in ('exporting', 'failed', 'running', 'stopped')
                and bool(state.get('fields')) and all(item.get('status') == 'complete' for item in state['fields'])
                and summary.get('complete') is True and bool(summary.get('workbook') or (folder / 'excel_export_path.json').is_file())
                and not summary.get('readable_ims'))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def ensure_complete(latest, repair_delivery=False, delivery_meta=None, recover_excel_pending=False):
    """Verify completed artifacts and repair missing data from verified records."""
    folder = Path(latest['run_dir']).resolve()
    manifest_path = Path(latest['manifest']).resolve()
    _validate_run_folder(folder, manifest_path)
    manifest = _object(manifest_path)
    _validate_run_folder(folder, manifest_path, manifest)
    expected = _rows(manifest)
    state_path = folder / 'batch_state.json'
    state = _object(state_path) if state_path.is_file() or manifest.get('batch_format') == 'field_queue_v1' else None
    if state is not None:
        from batch_runner import recover_ims_publications
        recover_ims_publications(folder, state)
    verification = _object(folder / 'final_verified.json')
    if (verification['complete'] is not True
            or verification['manifest_sha256'] != core.sha256(manifest_path)
            or verification['roi_count'] != len(expected)):
        raise ValueError('[E_RECOVERY_SUMMARY_MISMATCH] 批次核验摘要与执行清单不一致')
    fields = verification['fields']
    final_paths = {Path(field['final_ims']).resolve() for field in fields}
    if len(final_paths) != len(fields) or len(fields) != verification['field_count']:
        raise ValueError('[E_RECOVERY_IMS_MISMATCH] 批次核验摘要中的 IMS 列表不一致')

    if state is not None:
        if state['status'] != 'complete' and not (
            recover_excel_pending and state['status'] in ('exporting', 'failed', 'running', 'stopped')
            and pending_delivery(folder)
            and all(item['status'] == 'complete' for item in state['fields'])
        ):
            raise ValueError('[E_RECOVERY_BATCH_INCOMPLETE] 批次检查点未完成')
        results = {}
        damaged = []
        for item in state['fields']:
            try:
                if item['status'] != 'complete':
                    raise ValueError('[E_RECOVERY_FIELD_INCOMPLETE] 仍有未完成视野')
                job = (folder / 'field_jobs' / item['id']).resolve()
                if job.parent != (folder / 'field_jobs').resolve():
                    raise ValueError('[E_RECOVERY_JOB_PATH] 视野检查点路径无效')
                child_path = job / 'execution_manifest.json'
                child = _object(child_path)
                child_rows = _rows(child)
                source_keys = {key for key, row in expected.items() if row['path'] == item['source']}
                if (child['method'] != manifest['method'] or child_rows.keys() != source_keys
                        or any(key in results or not _child_row_matches(expected[key], row)
                               for key, row in child_rows.items())):
                    raise ValueError('[E_RECOVERY_CHILD_MISMATCH] 视野执行清单与批次不一致')
                results.update(_verified_results(job, child_path, child_rows, final_paths, manifest_obj=child))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                damaged.append({
                    'id': item.get('id', ''),
                    'source': item.get('source', ''),
                    'image': item.get('image', ''),
                    'error': str(exc),
                })
        if damaged:
            raise RecoveryError(damaged[0]['error'], damaged_fields=damaged, repairable=True)
    else:
        results = _verified_results(folder, manifest_path, expected, final_paths, manifest_obj=manifest)
    if results.keys() != expected.keys() or final_paths:
        raise ValueError('[E_RECOVERY_COVERAGE] 核验记录未覆盖本批次的全部 ROI 和 IMS')

    ordered_results = [results[key] for key in expected]
    path = folder / 'results.json'
    valid = False
    csv_order = ordered_results
    try:
        aggregate = _object(path)
        rows = aggregate['results']
        valid = (aggregate['method'] == manifest['method'] and len(rows) == len(results)
                 and {row['row']['key']: row for row in rows} == results)
        if valid:
            csv_order = rows
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if not valid:
        core.atomic_json(path, {'method': manifest['method'], 'results': ordered_results})
    snapshot_path = folder / 'project_snapshot.json'
    saved = _object(snapshot_path) if snapshot_path.is_file() else {}
    report_rows = reporting_rows([r['row'] for r in csv_order], manifest, saved)
    statistical_unit = reporting_unit(report_rows)
    recorded_unit = verification.get('statistical_unit')
    filename_order = (manifest.get('organization_mode') or (saved.get('sample_config') or {}).get('organization_mode')) == 'filename_order'
    unit_repaired = recorded_unit != statistical_unit and (recorded_unit is not None or filename_order)
    if unit_repaired:
        verification['statistical_unit'] = statistical_unit
        core.atomic_json(folder / 'final_verified.json', verification)
    csv_repaired = _write_summary_csvs(folder, csv_order, force_create=(not valid or unit_repaired), report_rows=report_rows)
    journal = path_for_io(folder / DELIVERY_PENDING)
    if recover_excel_pending:
        if not journal.is_file():
            core.atomic_json(journal, {'manifest_sha256': verification['manifest_sha256']})
    needs_workbook = recover_excel_pending and not verification.get('workbook')
    if needs_workbook:
        from excel_delivery import export_workbook
        verification['workbook'] = str(export_workbook(folder))
        core.atomic_json(folder / 'final_verified.json', verification)
    recovered_delivery, linked = _delivery(
        folder, verification, state, results=results, repair_delivery=repair_delivery, delivery_meta=delivery_meta
    )
    if recover_excel_pending and state is not None and not verification.get('readable_ims'):
        from batch_runner import export_readable_ims
        verification['readable_ims'] = export_readable_ims(
            folder, state,
            replace_field_ids=set(state.get('replace_delivery_fields') or state.get('repaired_fields') or ()) or None,
            quarantine_conflicts=repair_delivery,
            move_master=bool((state.get('policy') or {}).get('cleanup_intermediates', True)),
        )
        verification = _object(folder / 'final_verified.json') | {'readable_ims': verification['readable_ims']}
        core.atomic_json(folder / 'final_verified.json', verification)
        recovered_delivery = True
    if recover_excel_pending and state is not None and state['status'] != 'complete':
        state.update(status='complete', keep_awake_active=False, updated_at=core.now())
        for key in ('error', 'pending_repair_fields', 'replace_delivery_fields', 'repaired_fields'):
            state.pop(key, None)
        core.atomic_json(state_path, state)
    if recover_excel_pending:
        latest_path = core.DATA / 'latest_analysis.json'
        if latest_path.is_file():
            latest_record = _object(latest_path)
            if Path(latest_record.get('run_dir') or '').resolve() == folder:
                latest_record.update(status='complete', verification=verification)
                latest_record.pop('error', None)
                core.atomic_json(latest_path, latest_record)
        path_for_io(folder / 'repair_state.json').unlink(missing_ok=True)
        journal.unlink(missing_ok=True)
    return (not valid) or unit_repaired or csv_repaired, recovered_delivery or needs_workbook, linked
