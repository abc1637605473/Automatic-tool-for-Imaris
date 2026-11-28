"""Independent saved-file verification and hierarchical CSV reports (modern Python)."""
import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import core
from engine.inspect_ims import read_surfaces
import h5py
import numpy as np


def _finite_nonneg(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _validate_stage_metrics(r):
    """Cross-check derived ROI metrics against verified per-stage Imaris volumes."""
    stages = r.get('stages')
    names = r.get('names')
    req = ('cell', 'compartment', 'engulfed', 'total')
    if not isinstance(stages, dict) or not isinstance(names, dict):
        raise ValueError('[E_VERIFY_STAGES] 核验记录缺少阶段元数据或体积数据')
    if not all(k in stages and k in names for k in req):
        raise ValueError('[E_VERIFY_STAGES] 核验记录缺少完整四阶段建面数据')
    for k in req:
        st = stages[k]
        if not isinstance(st, dict) or not _finite_nonneg(st.get('volume_um3')):
            raise ValueError('[E_VERIFY_STAGES] 阶段体积数值无效：' + k)
    eng_v = float(stages['engulfed']['volume_um3'])
    tot_v = float(stages['total']['volume_um3'])
    iba1_v = float(stages['cell']['volume_um3'])
    cd68_v = float(stages['compartment']['volume_um3'])
    if not _finite_nonneg(r.get('engulfed_um3')) or not math.isclose(r['engulfed_um3'], eng_v, rel_tol=1e-6, abs_tol=1e-6):
        raise ValueError('[E_VERIFY_METRICS_MISMATCH] 吞噬体积与已核验 engulfed 阶段体积不一致')
    if not _finite_nonneg(r.get('total_um3')) or not math.isclose(r['total_um3'], tot_v, rel_tol=1e-6, abs_tol=1e-6):
        raise ValueError('[E_VERIFY_METRICS_MISMATCH] 总目标体积与已核验 total 阶段体积不一致')
    expected_valid = tot_v > 0
    if type(r.get('valid')) is not bool or r.get('valid') is not expected_valid:
        raise ValueError('[E_VERIFY_METRICS_MISMATCH] 有效标记 valid 与分母体积不一致')
    pct = r.get('percent')
    if expected_valid:
        expected_pct = eng_v / tot_v * 100.0
        if not _finite_nonneg(pct) or not math.isclose(pct, expected_pct, rel_tol=0.0, abs_tol=1e-7):
            raise ValueError('[E_VERIFY_METRICS_MISMATCH] ROI 百分比与已核验阶段体积比值不一致')
    elif pct is not None:
        raise ValueError('[E_VERIFY_METRICS_MISMATCH] 分母为零的无效 ROI 百分比必须为空')
    if r.get('cd68_um3') is not None:
        if not _finite_nonneg(r['cd68_um3']) or not math.isclose(r['cd68_um3'], cd68_v, rel_tol=1e-6, abs_tol=1e-6):
            raise ValueError('[E_VERIFY_METRICS_MISMATCH] cd68_um3 与已核验 compartment 阶段体积不一致')
    if r.get('iba1_um3') is not None:
        if not _finite_nonneg(r['iba1_um3']) or not math.isclose(r['iba1_um3'], iba1_v, rel_tol=1e-6, abs_tol=1e-6):
            raise ValueError('[E_VERIFY_METRICS_MISMATCH] iba1_um3 与已核验 cell 阶段体积不一致')
    if 'cd68_iba1_ratio' in r:
        ratio = r['cd68_iba1_ratio']
        if iba1_v > 0:
            expected_ratio = cd68_v / iba1_v
            if not _finite_nonneg(ratio) or not math.isclose(ratio, expected_ratio, rel_tol=1e-6, abs_tol=1e-6):
                raise ValueError('[E_VERIFY_METRICS_MISMATCH] cd68_iba1_ratio 与已核验阶段体积比值不一致')
        elif ratio is not None:
            raise ValueError('[E_VERIFY_METRICS_MISMATCH] IBA1 体积为零时 cd68_iba1_ratio 必须为空')


def _expected_stage_spec(manifest, row, roi_index):
    """Derive canonical 4-stage surface names, channels, thresholds and smoothing from frozen manifest."""
    method = manifest.get('method') or {}
    roles = method.get('roles') or {}
    n_ch = len((row.get('native_metadata') or {}).get('channels') or [])
    if n_ch <= 0:
        raise ValueError('[E_VERIFY_CHANNEL] 冻结清单缺少原始通道数元数据')
    cid = str(row.get('candidate_id') or '')
    stem = 'MR_' + cid
    smooth = float(method.get('smooth_um', 0.0))
    cell_ch = int(roles['cell']['channel'])
    comp_ch = n_ch + 2 * roi_index + 1
    eng_ch = n_ch + 2 * roi_index + 2
    tot_ch = int(roles['target']['channel'])
    return {
        'cell': {
            'name': stem + '_cell',
            'source_channel': cell_ch,
            'threshold': float(roles['cell']['threshold']),
            'smooth_um': smooth,
            'mask_name': None,
        },
        'compartment': {
            'name': stem + '_compartment',
            'source_channel': comp_ch,
            'threshold': float(roles['compartment']['threshold']),
            'smooth_um': smooth,
            'mask_name': stem + '_CD68_in_cell',
        },
        'engulfed': {
            'name': stem + '_engulfed',
            'source_channel': eng_ch,
            'threshold': float(roles['target']['threshold']),
            'smooth_um': smooth,
            'mask_name': stem + '_target_in_compartment',
        },
        'total': {
            'name': stem + '_total',
            'source_channel': tot_ch,
            'threshold': float(roles['target']['threshold']),
            'smooth_um': smooth,
            'mask_name': None,
        },
    }


def _read_channel_layout(ims_path):
    """Read 1-based channel names and level-0 data shapes without loading voxels."""
    names = {}
    shapes = {}
    with h5py.File(ims_path, 'r') as f:
        info = f.get('DataSetInfo')
        if info is None:
            return names, shapes
        for key in info.keys():
            if not key.startswith('Channel '):
                continue
            try:
                idx = int(key.split(' ', 1)[1]) + 1
            except (IndexError, ValueError):
                continue
            raw = info[key].attrs.get('Name', '')
            if isinstance(raw, bytes):
                val = raw.decode('utf-8', errors='replace').rstrip('\x00')
            elif hasattr(raw, 'dtype') and getattr(raw.dtype, 'kind', '') == 'S':
                val = raw.tobytes().decode('utf-8', errors='replace').rstrip('\x00')
            elif hasattr(raw, 'shape') and getattr(raw, 'shape', ()):
                parts = []
                for elem in raw.flat:
                    parts.append(elem.decode('utf-8', errors='replace') if isinstance(elem, bytes) else str(elem))
                val = ''.join(parts).rstrip('\x00')
            else:
                val = str(raw).rstrip('\x00')
            names[idx] = val
            dataset = f.get('DataSet/ResolutionLevel 0/TimePoint 0/Channel %d/Data' % (idx - 1))
            if isinstance(dataset, h5py.Dataset):
                shapes[idx] = dataset.shape
    return names, shapes


def _verify_mask_channel(spec, names, shapes, size_xyz):
    expected = spec['mask_name']
    if expected is None:
        return
    channel = spec['source_channel']
    if names.get(channel) != expected:
        raise ValueError('[E_VERIFY_MASK_CHANNEL] 掩膜通道 %d 缺少预期名称 %s（实际：%r）'
                         % (channel, expected, names.get(channel)))
    shape = shapes.get(channel)
    # Imaris pads the storage blocks, so the saved array may extend past the logical dimensions.
    expected_zyx = tuple(reversed(size_xyz))
    if shape is None or len(shape) != 3 or any(actual < needed for actual, needed in zip(shape, expected_zyx)):
        raise ValueError('[E_VERIFY_MASK_CHANNEL] 掩膜通道 %d 数据缺失或尺寸不足（预期至少 %s，实际 %s）'
                         % (channel, expected_zyx, shape))


def verify(path, allow_incomplete=False, update_latest=True):
    path = Path(path).resolve()
    out = path.parent
    manifest = json.loads(path.read_text(encoding='utf-8'))
    m_method = manifest.get('method') or {}
    expected_agg = m_method.get('volume_aggregation') or m_method.get('aggregation_mode') or manifest.get('volume_aggregation')
    expected_scope = m_method.get('mask_scope') or manifest.get('mask_scope')
    digest = core.sha256(path)
    all_results = []
    fields = []
    verified_source_hashes = {}
    verified_channel_pairs = set()
    field_roi_indices = {}
    approved_by_key = {}
    per_path_counts = {}
    for m_row in manifest['approved']:
        p_key = str(m_row.get('path') or '')
        idx_val = per_path_counts.get(p_key, 0)
        field_roi_indices[m_row['key']] = idx_val
        approved_by_key[m_row['key']] = m_row
        per_path_counts[p_key] = idx_val + 1

    for pending in out.glob('*/field_pending_verification.json'):
        record = json.loads(pending.read_text(encoding='utf-8'))
        if record['manifest_sha256'] != digest:
            raise ValueError('[E_VERIFY_MANIFEST] 执行清单在统计后发生变动，拒绝采信结果')
        final = Path(record['final_ims'])
        final_resolved = final.resolve()
        metadata = read_surfaces(final)
        by = {s['name']: s for s in metadata}
        ch_names, ch_shapes = _read_channel_layout(final)
        for r in record['results']:
            row = r.get('row')
            if not isinstance(row, dict) or row.get('key') not in field_roi_indices:
                raise ValueError('[E_VERIFY_MANIFEST] 结果包含未登记的 ROI：' + str((row or {}).get('key')))
            frozen_row = approved_by_key[row['key']]
            for k, expected_val in frozen_row.items():
                if row.get(k) != expected_val:
                    raise ValueError(
                        '[E_VERIFY_ROW_MISMATCH] 待核验 ROI 样本归属或选区边界与冻结清单不一致：%s (%s)'
                        % (row['key'], k)
                    )
            map_status = frozen_row.get('native_mapping_status')
            if map_status in ('native_ims', 'same_verified', 'reversed_verified') and 'roi' in frozen_row and 'size_xyz' in frozen_row:
                expected_native_roi = core.native_roi(frozen_row['roi'], frozen_row['size_xyz'], map_status)
                if frozen_row.get('native_roi') != expected_native_roi or row.get('native_roi') != expected_native_roi:
                    raise ValueError('[E_VERIFY_ROW_MISMATCH] 待核验 ROI 原生坐标与冻结转换结果不一致：' + str(row['key']))
            native_roi = frozen_row['native_roi']
            if r.get('native_roi') is not None and r.get('native_roi') != native_roi:
                raise ValueError('[E_VERIFY_ROW_MISMATCH] 待核验顶层 native_roi 与冻结选区边界不一致：' + str(row['key']))
            if r.get('source_roi') is not None and r.get('source_roi') != frozen_row['roi']:
                raise ValueError('[E_VERIFY_ROW_MISMATCH] 待核验顶层 source_roi 与冻结选区边界不一致：' + str(row['key']))
            r['row'] = dict(frozen_row)
            row = r['row']
            source = Path(row['converted_source'])
            source_resolved = source.resolve()
            src_hash = verified_source_hashes.get(source_resolved)
            if src_hash is None:
                src_hash = core.sha256(source)
                verified_source_hashes[source_resolved] = src_hash
            if src_hash != row['converted_sha256']:
                raise ValueError('[E_VERIFY_SOURCE] 转换后的中间 IMS 文件已被修改，核验失败')
            x, y, z = row['size_xyz']
            n_ch = len(row['native_metadata']['channels'])
            pair_key = (source_resolved, final_resolved, (x, y, z), n_ch)
            if pair_key not in verified_channel_pairs:
                with h5py.File(source, 'r') as a, h5py.File(final, 'r') as b:
                    for channel in range(n_ch):
                        key = 'DataSet/ResolutionLevel 0/TimePoint 0/Channel %d/Data' % channel
                        if key not in b:
                            raise ValueError(
                                '[E_VERIFY_RAW_CHANNEL] 原始图像通道 %d 在结果 IMS 中缺失（可能文件被外部或 Imaris 误保存覆盖）：%s'
                                % (channel + 1, final.name)
                            )
                        ds_a = a[key]
                        ds_b = b[key]
                        if len(ds_b.shape) < 3 or ds_b.shape[0] < z or ds_b.shape[1] < y or ds_b.shape[2] < x:
                            raise ValueError(
                                '[E_VERIFY_RAW_CHANNEL] 原始图像通道 %d 尺寸不匹配（预期至少 %dx%dx%d，实际 %s，可能结果 IMS 被外部或 Imaris 误保存覆盖）：%s'
                                % (channel + 1, z, y, x, tuple(ds_b.shape), final.name)
                            )
                        for zi in range(z):
                            if not np.array_equal(ds_a[zi, :y, :x], ds_b[zi, :y, :x]):
                                raise ValueError('[E_VERIFY_RAW_CHANNEL] 原始图像通道 %d 体素内容发生改变，核验失败' % (channel + 1))
                verified_channel_pairs.add(pair_key)
            _validate_stage_metrics(r)
            spec_by_stage = _expected_stage_spec(manifest, row, field_roi_indices[row['key']])
            seen_names = set()
            seen_identities = set()
            for stage in ('cell', 'compartment', 'engulfed', 'total'):
                spec = spec_by_stage[stage]
                name = r['names'].get(stage)
                if name != spec['name']:
                    raise ValueError('[E_VERIFY_SURFACE_IDENTITY] 阶段 %s 的 Surface 名称与冻结契约不一致：%r' % (stage, name))
                if name in seen_names or name not in by:
                    raise ValueError('[E_VERIFY_SURFACE_IDENTITY] 阶段 Surface 名称缺失或重复：' + str(name))
                seen_names.add(name)
                s = by[name]
                ident = (s.get('hdf5_group'), s.get('id'))
                if ident in seen_identities:
                    raise ValueError('[E_VERIFY_SURFACE_IDENTITY] 多个阶段指向同一底层 Surface 对象：' + str(name))
                seen_identities.add(ident)
                intended = r['stages'][stage]
                active = [a['roi_gui_xyz_inclusive'] for a in s.get('rois', []) if a['active']]
                if not s.get('parameters_available') or not s['roi_enabled'] or active != [native_roi]:
                    raise ValueError('[E_VERIFY_ROI] 保存的 Surface ROI 与选区不一致：' + name)
                if intended.get('source_channel') != spec['source_channel'] or s['source_channel_1based'] != spec['source_channel']:
                    raise ValueError('[E_VERIFY_CHANNEL] 保存的建面来源通道不一致：' + name)
                _verify_mask_channel(spec, ch_names, ch_shapes, (x, y, z))
                if (
                    s['automatic_threshold']
                    or s['background_subtraction']
                    or s['split_touching_objects']
                    or s['threshold_upper_enabled']
                    or not s['threshold_lower_enabled']
                ):
                    raise ValueError('[E_VERIFY_OPTIONS] 保存的建面算法开关与规范不一致：' + name)
                if (
                    not _finite_nonneg(intended.get('threshold'))
                    or not math.isclose(float(intended['threshold']), spec['threshold'], rel_tol=0.0, abs_tol=1e-8)
                    or not math.isclose(s['stored_manual_threshold'], spec['threshold'], rel_tol=0.0, abs_tol=1e-8)
                ):
                    raise ValueError('[E_VERIFY_THRESHOLD] 保存的建面阈值与方案不一致：' + name)
                if (
                    not _finite_nonneg(intended.get('smooth_um'))
                    or not math.isclose(float(intended['smooth_um']), spec['smooth_um'], rel_tol=0.0, abs_tol=1e-8)
                    or not math.isclose(s['smooth_um'], spec['smooth_um'], rel_tol=0.0, abs_tol=1e-8)
                ):
                    raise ValueError('[E_VERIFY_SMOOTH] 保存的平滑参数与方案不一致：' + name)
                if spec['smooth_um'] > 0 and not s['smooth_enabled']:
                    raise ValueError('[E_VERIFY_SMOOTH_OFF] 保存的 Surface 未开启平滑：' + name)
                if not isinstance(s.get('objects'), int) or s['objects'] < 0 or s['objects'] != intended['objects']:
                    raise ValueError('[E_VERIFY_OBJECT_COUNT] 保存的 Surface 对象数与核验记录不一致：' + name)
                if expected_agg == core.VOLUME_AGGREGATION:
                    st_agg = intended.get('aggregation')
                    if st_agg is not None and st_agg != core.VOLUME_AGGREGATION:
                        raise ValueError('[E_VERIFY_METHOD_MISMATCH] 阶段体积聚合方式与执行清单不一致：%s (%r)' % (name, st_agg))
                    pieces = intended.get('pieces_before_unify')
                    if isinstance(pieces, int) and pieces != s['objects']:
                        raise ValueError('[E_VERIFY_METHOD_MISMATCH] 碎片求和模式对象数与建面碎片数不一致（疑似旧 Unify 结果）：%s (%d != %d)' % (name, pieces, s['objects']))
                    if st_agg is None and isinstance(pieces, int):
                        raise ValueError('[E_VERIFY_METHOD_MISMATCH] 阶段缺少 fragment_sum 聚合标记（疑似旧 Unify 结果）：' + name)
                elif expected_agg is not None and intended.get('aggregation') not in (None, expected_agg):
                    raise ValueError('[E_VERIFY_METHOD_MISMATCH] 阶段体积聚合方式与执行清单不一致：' + name)
                if expected_scope is not None and intended.get('mask_scope') not in (None, expected_scope):
                    raise ValueError('[E_VERIFY_METHOD_MISMATCH] 阶段掩膜范围与执行清单不一致：' + name)
                if not math.isclose(s.get('saved_volume_sum', 0), intended['volume_um3'], rel_tol=1e-6, abs_tol=1e-6):
                    raise ValueError('[E_VERIFY_VOLUME] HDF5 回读体积与 Imaris API 读数不一致：' + name)
            eng_v = float(r['stages']['engulfed']['volume_um3'])
            tot_v = float(r['stages']['total']['volume_um3'])
            iba1_v = float(r['stages']['cell']['volume_um3'])
            cd68_v = float(r['stages']['compartment']['volume_um3'])
            r['engulfed_um3'] = eng_v
            r['total_um3'] = tot_v
            r['valid'] = bool(tot_v > 0)
            r['percent'] = (eng_v / tot_v * 100.0) if r['valid'] else None
            if 'cd68_um3' in r and r['cd68_um3'] is not None:
                r['cd68_um3'] = cd68_v
            if 'iba1_um3' in r and r['iba1_um3'] is not None:
                r['iba1_um3'] = iba1_v
            if 'cd68_iba1_ratio' in r:
                r['cd68_iba1_ratio'] = (cd68_v / iba1_v) if iba1_v > 0 else None
            r['verified'] = True
            r['source_roi'] = list(row['roi'])
            r['native_roi'] = list(native_roi)
            r['flags'] = list(row.get('flags', []))
            if r['engulfed_um3'] > r['total_um3']:
                r['flags'].append('numerator_exceeds_denominator')
            r['invalid_reason'] = None if r['valid'] else 'zero_denominator'
            r['verification'] = 'Saved CreationParameters, native object count, Volume and all raw channels verified'
            all_results.append(r)
        core.atomic_json(pending.parent / 'saved_metadata.json', {'image': str(final), 'surfaces': metadata})
        record.update(raw_channels_unchanged=True, saved_parameters_verified=True, final_sha256=core.sha256(final))
        core.atomic_json(pending.parent / 'field_verified.json', record)
        fields.append({'final_ims': str(final), 'roi_count': len(record['results'])})

    expected = {r['key'] for r in manifest['approved']}
    actual = [r['row']['key'] for r in all_results]
    if len(set(actual)) != len(actual) or not set(actual).issubset(expected):
        raise ValueError('[E_VERIFY_DUPLICATE_ROI] 核验记录中存在重复或未登记的 ROI 结果')
    if set(actual) != expected:
        if allow_incomplete:
            return {'complete': False, 'verified_roi_count': len(actual), 'expected_roi_count': len(expected)}
        raise ValueError('[E_VERIFY_MISSING_ROI] 核验记录缺少部分 ROI 结果')

    core.atomic_json(out / 'results.json', {'method': manifest['method'], 'results': all_results})
    from completion_recovery import _write_summary_csvs
    from sample_registry import reporting_rows, reporting_unit
    snapshot_path = out / 'project_snapshot.json'
    if not snapshot_path.is_file() and out.parent.name == 'field_jobs':
        snapshot_path = out.parent.parent / 'project_snapshot.json'
    saved = json.loads(snapshot_path.read_text(encoding='utf-8')) if snapshot_path.is_file() else {}
    report_rows = reporting_rows([r['row'] for r in all_results], manifest, saved)
    statistical_unit = manifest.get('statistical_unit') or reporting_unit(report_rows)
    _write_summary_csvs(out, all_results, force_create=True, report_rows=report_rows, statistical_unit=statistical_unit)

    vol_agg, mask_scope, _, _ = core.execution_method_labels(manifest.get('method'), manifest, all_results)
    verification = {
        'complete': True,
        'roi_count': len(all_results),
        'field_count': len(fields),
        'pending_rois_not_submitted': manifest['summary']['pending_rois'],
        'global_z': manifest.get('z_policy'),
        'original_channels_unchanged': True,
        'saved_roi_channels_threshold_smoothing_verified': True,
        'native_volume_units_and_counts_verified': True,
        'manifest_sha256': digest,
        'fields': fields,
        'statistical_unit': statistical_unit,
        'volume_aggregation': vol_agg,
        'mask_scope': mask_scope,
        'interpretation': manifest['method']['interpretation'],
    }
    core.atomic_json(out / 'final_verified.json', verification)
    if update_latest:
        core.atomic_json(
            core.DATA / 'latest_analysis.json',
            {'run_dir': str(out), 'manifest': str(path), 'status': 'complete', 'verification': verification},
        )
    try:
        print(json.dumps(verification, ensure_ascii=False, indent=2), flush=True)
    except UnicodeEncodeError:
        print(json.dumps(verification, ensure_ascii=True, indent=2), flush=True)
    return verification


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('manifest')
    args = parser.parse_args()
    verify(args.manifest)
