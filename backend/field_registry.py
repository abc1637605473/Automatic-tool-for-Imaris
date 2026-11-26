"""Remove editable field records, retaining recoverable metadata and all files."""
import copy
import uuid
import core


def scope_fields(state, payload):
    scope = payload.get('scope')
    if scope not in ('field', 'section', 'mouse'):
        raise ValueError('未知删除范围')
    anchor = next((f for f in state['fields'] if f['id'] == payload.get('id')), None)
    if anchor is None:
        raise ValueError('视野已变更，请刷新列表')
    keys = ('group', 'mouse_id', 'section_id') if scope == 'section' else ('group', 'mouse_id')
    fields = [anchor] if scope == 'field' else [f for f in state['fields'] if all(f['sample'][k] == anchor['sample'][k] for k in keys)]
    sample = anchor['sample']
    label = (sample['group'] or '未填写组别') + ' / ' + (sample['mouse_id'] or '未填写小鼠')
    if scope in ('section', 'field'):
        label += ' / 脑片 ' + (sample['section_id'] or '未填写')
    if scope == 'field':
        label += ' / ' + (sample['field_id'] or anchor['name'])
    return fields, label


def check_revision(state, payload):
    if payload.get('revision') != state['revision']:
        raise ValueError('REVISION_CONFLICT：列表或选区已变更，请刷新后重新确认删除范围')


def preview(payload):
    with core.LOCK:
        state = core.state()
        check_revision(state, payload)
        fields, label = scope_fields(state, payload)
        return {'revision': state['revision'], 'scope': payload['scope'], 'id': payload['id'],
                'label': label, 'field_ids': [f['id'] for f in fields], 'field_count': len(fields),
                'roi_count': sum(len(f['rois']) for f in fields),
                'kept_count': sum(r['decision'] == 'keep' for f in fields for r in f['rois']),
                'names': [f['name'] for f in fields]}


def remove(payload):
    with core.LOCK:
        state = core.state()
        check_revision(state, payload)
        fields, label = scope_fields(state, payload)
        ids = {f['id'] for f in fields}
        supplied = payload.get('field_ids')
        if not isinstance(supplied, list) or len(supplied) != len(ids) or set(supplied) != ids:
            raise ValueError('删除范围与确认内容不一致，请重新确认')
        state.setdefault('deleted_field_batches', []).append({
            'id': uuid.uuid4().hex, 'at': core.now(), 'scope': payload['scope'], 'label': label,
            'fields': copy.deepcopy(fields), 'positions': {f['id']: i for i, f in enumerate(state['fields']) if f['id'] in ids}})
        state['fields'] = [f for f in state['fields'] if f['id'] not in ids]
        return {'state': core.commit(state), 'removed': len(fields)}


def restore(payload):
    with core.LOCK:
        state = core.state()
        check_revision(state, payload)
        batches = state.get('deleted_field_batches', [])
        if not batches or payload.get('batch_id') != batches[-1]['id']:
            raise ValueError('可恢复的删除记录已变更，请刷新列表')
        batch = batches[-1]
        known_ids = {f['id'] for f in state['fields']}
        known_paths = {core.source_key(f['path']) for f in state['fields']}
        restored = copy.deepcopy(batch['fields'])
        zrange = state['z_policy']['range']
        for f in restored:
            if f['id'] in known_ids or core.source_key(f['path']) in known_paths:
                raise ValueError('原图已重新登记，请先核对重复视野：' + f['name'])
            for r in f['rois']:
                r['roi'][4:6] = zrange
                core.roi_api(r['roi'], f['size_xyz'])
                r.update(z_confirmed=True, z_source='global')
        # Reinsert at former positions; source files, previews and frozen runs stay untouched.
        for f in sorted(restored, key=lambda f: batch['positions'][f['id']]):
            state['fields'].insert(min(batch['positions'][f['id']], len(state['fields'])), f)
        batches.pop()
        return {'state': core.commit(state), 'restored': len(restored)}
