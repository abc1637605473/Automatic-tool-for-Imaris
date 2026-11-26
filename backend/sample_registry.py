"""User-defined groups, conservative filename parsing and sample eligibility."""
import copy
import json
import re
import uuid
from pathlib import Path

import core

KEYS = ('group', 'mouse_id', 'section_id', 'field_id')


def reporting_rows(rows, manifest, snapshot):
    """Read legacy filename-order mouse IDs from the frozen sample metadata."""
    if (manifest.get('organization_mode')
            or (snapshot.get('sample_config') or {}).get('organization_mode') != 'filename_order'):
        return rows
    fields = snapshot.get('fields')
    fields = [field for field in fields if isinstance(field, dict)] if isinstance(fields, list) else []
    by_path = {field.get('path'): field for field in fields if field.get('path')}
    by_id = {field.get('id'): field for field in fields if field.get('id')}
    resolved = []
    for row in rows:
        field_id = str(row.get('key') or '').rpartition('/')[0]
        field = by_path.get(row.get('path')) or by_id.get(field_id)
        if field is not None:
            mouse_id = str((field.get('sample') or {}).get('mouse_id') or '').strip()
        else:
            mouse_id = str(row.get('mouse_id') or '').strip()
            if mouse_id == Path(row.get('image') or row.get('path') or '').stem:
                mouse_id = ''
        resolved.append({**row, 'mouse_id': mouse_id})
    return resolved


def reporting_unit(rows):
    return 'file' if any(not str(row.get('mouse_id') or '').strip() for row in rows) else 'mouse'


def configuration(state):
    if 'sample_config' in state:
        cfg = copy.deepcopy(state['sample_config'])
        cfg.setdefault('organization_mode', 'hierarchy')
        return cfg
    groups = sorted({f['sample']['group'] for f in state['fields'] if f['sample']['group'].strip()})
    return dict(
        groups=groups,
        separator='-',
        mouse_parts=2,
        group_in_name=True,
        mouse_allowlist=[],
        section_max=None,
        field_max=None,
        organization_mode='hierarchy',
    )


def validate_config(value):
    groups = value.get('groups')
    if (
        not isinstance(groups, list)
        or len(groups) > 200
        or any(not isinstance(g, str) or not g.strip() or len(g) > 100 or '\n' in g or '\r' in g for g in groups)
    ):
        raise ValueError('实验组需逐行填写，每组名称不为空且不超过 100 字')
    groups = [g.strip() for g in groups]
    if len({g.casefold() for g in groups}) != len(groups):
        raise ValueError('实验组名称重复（不区分大小写）')
    if value.get('separator') not in ('-', '_'):
        raise ValueError('分隔符请选择 - 或 _')
    parts = value.get('mouse_parts')
    if type(parts) is not int or not 1 <= parts <= 8:
        raise ValueError('鼠号段数须为 1–8 的整数')
    if type(value.get('group_in_name')) is not bool:
        raise ValueError('请选择文件名是否包含实验组')
    mode = value.get('organization_mode', 'hierarchy')
    if mode not in ('hierarchy', 'filename_order'):
        raise ValueError('未知统计分组模式')
    allowed = value.get('mouse_allowlist', [])
    if not isinstance(allowed, list) or len(allowed) > 5000 or any(not isinstance(x, str) or not x.strip() for x in allowed):
        raise ValueError('合法鼠号名单格式错误')
    result = dict(
        groups=groups,
        separator=value['separator'],
        mouse_parts=parts,
        group_in_name=value['group_in_name'],
        mouse_allowlist=list(dict.fromkeys(x.strip() for x in allowed)),
        organization_mode=mode,
    )
    for key in ('section_max', 'field_max'):
        v = value.get(key)
        if v is not None and (type(v) is not int or not 1 <= v <= 100000):
            raise ValueError('编号上限需留空或填写正整数')
        result[key] = v
    return result


def revision(state, payload):
    if payload.get('revision') != state['revision']:
        raise ValueError('REVISION_CONFLICT：样本信息已有修改，请刷新并重新预览')


def sample_errors(sample, cfg):
    errors = []
    if sample.get('group') not in cfg['groups']:
        errors.append('实验组未登记或未填写')
    mouse = sample.get('mouse_id', '').strip()
    if not mouse:
        errors.append('缺少小鼠编号')
    elif cfg['mouse_allowlist'] and mouse not in cfg['mouse_allowlist']:
        errors.append('小鼠编号不在合法名单中')
    for key, label, limit in [('section_id', '脑片', cfg['section_max']), ('field_id', '视野', cfg['field_max'])]:
        value = sample.get(key, '')
        if not re.fullmatch(r'[0-9]+', value) or int(value) <= 0:
            errors.append(label + '编号须为正整数')
        elif limit is not None and int(value) > limit:
            errors.append(label + '编号超过设置上限 ' + str(limit))
    return errors


def parse(name, cfg, assigned_group=''):
    stem = Path(name).stem
    sep = cfg['separator']
    errors = []
    sample = dict(group='', mouse_id='', section_id='', field_id='')
    groups = cfg['groups']
    matched = []
    for g in groups:
        for delim in (sep, ' '):
            if stem.casefold().startswith((g + delim).casefold()):
                matched.append((g, delim))
    if assigned_group and assigned_group not in groups:
        errors.append('目录指定的实验组未登记')
    if cfg['group_in_name']:
        if matched:
            group, delim = max(matched, key=lambda item: (len(item[0]), item[1] == sep))
            sample['group'] = group
            tail = stem[len(group) + len(delim):].lstrip(sep + ' ')
            if assigned_group and assigned_group != group:
                errors.append('文件名实验组与目录指定组别不一致')
        else:
            tail = ''
            errors.append('文件名未匹配已登记实验组及分隔符')
    else:
        sample['group'] = assigned_group
        tail = stem
        if not assigned_group:
            errors.append('文件名不含组别，请为目录或本次识别指定实验组')
    parts = tail.split(sep)
    if len(parts) != cfg['mouse_parts'] + 2 or any(not p.strip() for p in parts):
        errors.append('鼠号、脑片、视野段数不符：需要 ' + str(cfg['mouse_parts'] + 2) + ' 段，请检查多余或缺少的分隔符')
    else:
        sample.update(mouse_id=sep.join(parts[:-2]), section_id=parts[-2], field_id=parts[-1])
    errors.extend(sample_errors(sample, cfg))
    return sample, list(dict.fromkeys(errors))


def initialize(field, state, assigned_group=''):
    sample, issues = parse(field['name'], configuration(state), assigned_group)
    field.update(sample=sample, sample_parse=dict(mode='filename', issues=issues, at=core.now()))
    return field


def identity(sample):
    # Numeric spelling variants (01/1) denote the same brain section or field.
    values = [sample.get(k, '').strip() for k in KEYS]
    values[:2] = [v.casefold() for v in values[:2]]
    # Older imports stored the group prefix inside mouse_id (E2-F-4); newer
    # rules keep mouse_id as F-4. Treat both spellings as a potential duplicate.
    for separator in ('-', '_'):
        prefix = values[0] + separator
        if values[0] and values[1].startswith(prefix):
            values[1] = values[1][len(prefix):]
            break
    values[2:] = [str(int(v)) if re.fullmatch(r'[0-9]+', v) else v for v in values[2:]]
    return json.dumps(values, ensure_ascii=False, separators=(',', ':'))


def report(state):
    cfg = configuration(state)
    checks = {}
    identities = {}
    preferred = state.get('sample_sources', {})
    if cfg.get('organization_mode') == 'filename_order':
        for f in state['fields']:
            checks[f['id']] = dict(
                reasons=[],
                duplicate_ids=[],
                primary_id=None,
                source_alternative=False,
                needs_review=False,
                eligible=f['status'] != 'excluded',
            )
        return checks
    for f in state['fields']:
        errors = list(f.get('sample_parse', {}).get('issues', [])) + sample_errors(f['sample'], cfg)
        checks[f['id']] = dict(
            reasons=list(dict.fromkeys(errors)),
            duplicate_ids=[],
            primary_id=None,
            source_alternative=False,
        )
        if not sample_errors(f['sample'], cfg) and f['status'] not in ('excluded', 'empty'):
            identities.setdefault(identity(f['sample']), []).append(f)
    for key, fields in identities.items():
        if len(fields) < 2:
            continue
        ids = [f['id'] for f in fields]
        primary = preferred.get(key)
        if primary not in ids:
            primary = None
        for f in fields:
            item = checks[f['id']]
            item.update(duplicate_ids=ids, primary_id=primary)
            item['source_alternative'] = bool(primary and f['id'] != primary)
            if f['id'] != primary:
                item['reasons'].append(
                    '同组、同鼠、同脑片、同视野存在重复文件；请指定一个统计来源'
                    if primary is None
                    else '该视野已指定另一文件为统计来源'
                )
    for f in state['fields']:
        c = checks[f['id']]
        c['needs_review'] = (
            bool(c['reasons'])
            and f['status'] != 'excluded'
            and not (c['source_alternative'] and len(c['reasons']) == 1)
        )
        c['eligible'] = not c['reasons'] and f['status'] != 'excluded'
    return checks


def decorate(state):
    result = copy.deepcopy(state)
    checks = report(state)
    for f in result['fields']:
        f['sample_review'] = checks[f['id']]
    result['sample_config'] = configuration(state)
    result['sample_review_summary'] = dict(
        pending_fields=sum(c['needs_review'] for c in checks.values()),
        eligible_fields=sum(c['eligible'] for c in checks.values()),
        alternative_fields=sum(c['source_alternative'] for c in checks.values()),
    )
    if isinstance(result.get('method'), dict):
        result['method']['is_template_defaults'] = core.is_template_default_thresholds(result['method'])
        result['method'].setdefault('template_defaults_acknowledged', False)
        result['method_warnings'] = core.method_channel_warnings(result['method'], result.get('fields') or [])
    return result


def save_config(payload):
    with core.LOCK:
        state = core.state()
        revision(state, payload)
        state['sample_config'] = validate_config(payload['config'])
        return decorate(core.commit(state))


def preview(payload):
    with core.LOCK:
        state = core.state()
        revision(state, payload)
        checks = report(state)
        scope = payload.get('scope', 'pending')
        if scope not in ('pending', 'all', 'current'):
            raise ValueError('未知识别范围')
        rows = []
        proposed = copy.deepcopy(state)
        source_groups = {s['id']: s.get('group', '') for s in __import__('directories').config()['sources']}
        for f in proposed['fields']:
            if scope == 'pending' and not checks[f['id']]['needs_review']:
                continue
            if scope == 'current' and f['id'] != payload.get('id'):
                continue
            before = copy.deepcopy(f['sample'])
            group = payload.get('group', '') or source_groups.get(f.get('directory_id'), '')
            initialize(f, proposed, group)
            rows.append(dict(
                id=f['id'],
                name=f['name'],
                before=before,
                sample=copy.deepcopy(f['sample']),
                sample_parse=copy.deepcopy(f['sample_parse']),
            ))
        after = report(proposed)
        for row in rows:
            row['review'] = after[row['id']]
        token = uuid.uuid4().hex
        plan = dict(id=token, revision=state['revision'], rows=rows, at=core.now())
        core.atomic_json(core.DATA / 'sample_previews' / (token + '.json'), plan)
        return plan


def apply_preview(payload):
    token = payload.get('preview_id', '')
    if not isinstance(token, str) or not re.fullmatch('[0-9a-f]{32}', token):
        raise ValueError('识别预览无效，请重新预览')
    with core.LOCK:
        state = core.state()
        revision(state, payload)
        plan = json.loads((core.DATA / 'sample_previews' / (token + '.json')).read_text(encoding='utf-8'))
        if plan['revision'] != state['revision']:
            raise ValueError('REVISION_CONFLICT：预览已过期，请重新识别')
        ids = payload.get('ids')
        rows = {r['id']: r for r in plan['rows']}
        if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids) or any(x not in rows for x in ids):
            raise ValueError('请选择本次预览中的视野')
        state.setdefault('sample_config', configuration(state))
        for f in state['fields']:
            if f['id'] in ids:
                row = rows[f['id']]
                f.update(sample=row['sample'], sample_parse=row['sample_parse'])
        return decorate(core.commit(state))


def manual(payload):
    with core.LOCK:
        state = core.state()
        revision(state, payload)
        cfg = configuration(state)
        state.setdefault('sample_config', cfg)
        field = next((f for f in state['fields'] if f['id'] == payload.get('id')), None)
        if field is None:
            raise ValueError('视野不存在')
        sample = payload.get('sample')
        if (
            not isinstance(sample, dict)
            or set(sample) != set(KEYS)
            or any(not isinstance(v, str) or len(v) > 200 for v in sample.values())
        ):
            raise ValueError('样本信息格式错误')
        field.update(
            sample={k: v.strip() for k, v in sample.items()},
            sample_parse=dict(mode='manual', issues=[], at=core.now()),
        )
        if payload.get('primary'):
            errors = sample_errors(field['sample'], cfg)
            if errors:
                raise ValueError('请先补正样本信息：' + '；'.join(errors))
            state.setdefault('sample_sources', {})[identity(field['sample'])] = field['id']
        return decorate(core.commit(state))


def _nat_key(name):
    parts = re.split(r'(\d+)', str(name or ''))
    return tuple((0, int(p)) if p.isdigit() else (1, p.casefold()) for p in parts)


def batch_assign(payload):
    with core.LOCK:
        state = core.state()
        revision(state, payload)
        cfg = configuration(state)
        ids = payload.get('ids') or []
        if not isinstance(ids, list) or not ids:
            raise ValueError('请先勾选至少一个视野')
        id_set = set(ids)
        by = {f['id']: f for f in state['fields']}
        missing = [x for x in ids if x not in by]
        if missing:
            raise ValueError('包含未知视野：' + missing[0])
        group = (payload.get('group') or '').strip()
        mouse_id = (payload.get('mouse_id') or '').strip()
        section_id = (payload.get('section_id') or '').strip()
        auto_field = bool(payload.get('auto_field_id', False))
        start_num = int(payload.get('start_field_id') or 1)
        if start_num < 1:
            raise ValueError('起始视野编号必须为正整数')
        if group and group.casefold() not in {g.casefold() for g in cfg['groups']}:
            cfg['groups'].append(group)
        elif group:
            group = next(g for g in cfg['groups'] if g.casefold() == group.casefold())
        state['sample_config'] = validate_config(cfg)

        targets = sorted([by[i] for i in id_set], key=lambda f: _nat_key(f.get('name', '')))
        for idx, f in enumerate(targets, start=start_num):
            s = dict(f['sample'])
            if group:
                s['group'] = group
            if mouse_id:
                s['mouse_id'] = mouse_id
            if section_id:
                s['section_id'] = section_id
            if auto_field:
                s['field_id'] = str(idx)
            f.update(sample=s, sample_parse=dict(mode='batch', issues=[], at=core.now()))
        return decorate(core.commit(state))
