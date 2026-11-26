"""Dynamic PrintWindow calibration and verification for the local Imaris layout (any screen/DPI)."""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'engine'))
import core
from engine import local_env
from native_session import binding, capture, is_workstation_locked, restore_client_size, u
import numpy as np
from PIL import Image


def _imaris_exe_fingerprint(imaris_install):
    if not imaris_install:
        return {}
    try:
        exe = Path(imaris_install) / 'Imaris.exe'
        if exe.is_file():
            st = exe.stat()
            return {'imaris_exe_mtime_ns': int(st.st_mtime_ns), 'imaris_exe_size': int(st.st_size)}
    except OSError:
        pass
    return {}


def _clamp_point(pt, size):
    return [
        max(0, min(int(size[0]) - 1, int(round(pt[0])))),
        max(0, min(int(size[1]) - 1, int(round(pt[1])))),
    ]


def _clamp_box(x, y, half_w, half_h, width, height):
    x0 = max(0, int(round(x)) - half_w)
    y0 = max(0, int(round(y)) - half_h)
    x1 = min(width, int(round(x)) + half_w)
    y1 = min(height, int(round(y)) + half_h)
    if x1 - x0 < 6 or y1 - y0 < 6:
        raise ValueError('校准点过于靠近窗口边缘或超出窗口范围')
    return [x0, y0, x1, y1]


def save_calibrated_profile(session, before_img, after_edit_img, edit_pt, unify_pt, imaris_version='', imaris_install=''):
    before_path = Path(before_img)
    after_path = Path(after_edit_img)
    with Image.open(before_path) as im_b, Image.open(after_path) as im_a:
        im_before = im_b.copy()
        im_after = im_a.copy()
    w, h = im_before.size
    dpi = max(96, int(session.get('dpi', 96)))
    scale = dpi / 96.0
    edit_hw = max(9, int(round(10 * scale)))
    edit_hh = max(9, int(round(10 * scale)))
    unify_hw = max(22, int(round(28 * scale)))
    unify_hh = max(10, int(round(12 * scale)))
    edit_box = _clamp_box(edit_pt[0], edit_pt[1], edit_hw, edit_hh, w, h)
    unify_box = _clamp_box(unify_pt[0], unify_pt[1], unify_hw, unify_hh, w, h)
    unify_crop = im_after.crop(unify_box)
    if float(np.std(np.asarray(unify_crop.convert('L'), dtype=float))) < 2.5:
        raise ValueError('校准点附近的 Unify 区域几乎为纯色，请放大面板并点击 Unify 按钮正中心重试')
    folder = ROOT / 'runtime' / 'native_profile'
    folder.mkdir(parents=True, exist_ok=True)
    im_before.crop(edit_box).save(folder / 'edit_inactive.png')
    im_after.crop(edit_box).save(folder / 'edit_active.png')
    unify_crop.save(folder / 'unify_label.png')
    resolved_install = str(imaris_install or session.get('imaris_install') or '')
    exe_fp = _imaris_exe_fingerprint(resolved_install)
    profile = {
        'client_size': session['client_size'],
        'dpi': session['dpi'],
        'edit': [int(round(edit_pt[0])), int(round(edit_pt[1]))],
        'unify': [int(round(unify_pt[0])), int(round(unify_pt[1]))],
        'edit_box': edit_box,
        'unify_box': unify_box,
        'imaris_version': str(imaris_version or session.get('imaris_version') or ''),
        'imaris_install': resolved_install,
        **exe_fp,
        'source_verified_pid': session['pid'],
        'calibrated_at': core.now(),
        'verification': 'Interactive calibration + PrintWindow anchors + API-confirmed native Unify',
    }
    core.atomic_json(folder / 'profile.json', profile)
    return profile


def create_profile():
    s = json.loads((ROOT / 'runtime/native_session.json').read_text(encoding='utf-8'))
    if not s.get('buttons_verified'):
        raise ValueError('[E_PROFILE_UNVERIFIED] 需要先通过 API 核验的原生 Imaris 会话才能创建校准档案')
    styles = ROOT / 'runtime/native_captures' / ('%d_restarted_preflight.png' % s['pid'])
    edits = ROOT / 'runtime/native_captures' / ('%d_restarted_edit.png' % s['pid'])
    cfg = local_env.load_config(persist=False)
    xt_file = ROOT / 'runtime' / 'xt_check.json'
    xt_ver = ''
    if xt_file.is_file():
        try:
            xt_ver = str(json.loads(xt_file.read_text(encoding='utf-8')).get('version') or '')
        except (OSError, ValueError):
            xt_ver = ''
    return save_calibrated_profile(
        s,
        styles,
        edits,
        s['edit'],
        s['unify'],
        imaris_version=xt_ver,
        imaris_install=cfg.get('imaris_install', ''),
    )


def similarity(a, b):
    a = np.asarray(a.convert('L'), dtype=float).ravel()
    b = np.asarray(b.convert('L'), dtype=float).ravel()
    a -= a.mean()
    b -= b.mean()
    den = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.dot(a, b) / den) if den else 0.0


def profile_status():
    p_file = ROOT / 'runtime/native_profile/profile.json'
    if not p_file.is_file():
        return {'calibrated': False}
    try:
        p = json.loads(p_file.read_text(encoding='utf-8'))
        req = [ROOT / 'runtime/native_profile' / name for name in ('edit_inactive.png', 'edit_active.png', 'unify_label.png')]
        ok = all(f.is_file() for f in req) and bool(p.get('edit')) and bool(p.get('unify'))
        return {'calibrated': ok, **p}
    except (OSError, ValueError):
        return {'calibrated': False}


def _best_match_with_offset(img, box, ref):
    w, h = img.size
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    best_score = similarity(img.crop((x0, y0, x1, y1)), ref)
    best_dx, best_dy = 0, 0
    if best_score >= 0.84:
        return best_score, best_dx, best_dy
    offsets = (0, -4, 4, -8, 8, -12, 12)
    for dy in offsets:
        for dx in offsets:
            if dx == 0 and dy == 0:
                continue
            nx0 = max(0, min(w - bw, x0 + dx))
            ny0 = max(0, min(h - bh, y0 + dy))
            score = similarity(img.crop((nx0, ny0, nx0 + bw, ny0 + bh)), ref)
            if score > best_score:
                best_score = score
                best_dx = nx0 - x0
                best_dy = ny0 - y0
    return best_score, best_dx, best_dy


def _best_match(img, box, ref):
    return _best_match_with_offset(img, box, ref)[0]


def _validate_profile_imaris_metadata(profile):
    cfg = local_env.load_config(persist=False)
    cur_install = str(cfg.get('imaris_install') or '')
    prof_install = str(profile.get('imaris_install') or '')
    if prof_install and cur_install:
        try:
            if Path(prof_install).resolve() != Path(cur_install).resolve():
                raise ValueError('当前 Imaris 安装路径与已校准档案不一致，请先在统计页面重新校准 Edit / Unify 按钮')
        except OSError:
            pass
    if cur_install and (profile.get('imaris_exe_mtime_ns') is not None or profile.get('imaris_exe_size') is not None):
        cur_fp = _imaris_exe_fingerprint(cur_install)
        if cur_fp:
            if (
                (profile.get('imaris_exe_mtime_ns') is not None and cur_fp.get('imaris_exe_mtime_ns') != profile.get('imaris_exe_mtime_ns'))
                or (profile.get('imaris_exe_size') is not None and cur_fp.get('imaris_exe_size') != profile.get('imaris_exe_size'))
            ):
                raise ValueError('检测到本机 Imaris.exe 文件已更新或重装，已校准按钮档案失效，请重新校准 Edit / Unify')
    prof_ver = str(profile.get('imaris_version') or '')
    xt_file = ROOT / 'runtime' / 'xt_check.json'
    if prof_ver and xt_file.is_file():
        try:
            xt = json.loads(xt_file.read_text(encoding='utf-8'))
            cur_ver = str(xt.get('version') or '')
            xt_inst = str(xt.get('imaris_install') or '')
            if cur_ver and (not cur_install or not xt_inst or Path(xt_inst).resolve() == Path(cur_install).resolve()):
                if cur_ver != prof_ver:
                    raise ValueError('当前 Imaris 版本(%s)与已校准版本(%s)不一致，请重新校准 Edit / Unify' % (cur_ver, prof_ver))
        except (OSError, ValueError) as exc:
            if '版本' in str(exc):
                raise


def verify_current(pid, persist=True):
    folder = ROOT / 'runtime/native_profile'
    p_file = folder / 'profile.json'
    if not p_file.is_file():
        raise ValueError('当前电脑尚未校准 Imaris 的 Edit / Unify 按钮位置，请先在统计页面完成一次引导校准')
    p = json.loads(p_file.read_text(encoding='utf-8'))
    _validate_profile_imaris_metadata(p)
    s = binding(pid)
    if s['dpi'] == p['dpi'] and s['client_size'] != p['client_size']:
        if restore_client_size(s['hwnd'], p['client_size'][0], p['client_size'][1]):
            s = binding(pid)
            s['auto_restored_client_size'] = True
    if s['client_size'] != p['client_size'] or s['dpi'] != p['dpi']:
        raise ValueError('Imaris 窗口尺寸(%s)或 DPI(%s) 与已校准布局(%s, DPI %s)不符，请恢复窗口大小或重新校准' % (
            s['client_size'], s['dpi'], p['client_size'], p['dpi']))
    before = ROOT / 'runtime/native_captures' / ('%d_auto_before.png' % pid)
    before.parent.mkdir(parents=True, exist_ok=True)
    capture(s, before)
    with Image.open(before) as _bi:
        before_img = _bi.copy()
    if float(np.std(np.asarray(before_img.convert('L'), dtype=float))) < 1.5:
        lock_hint = '（检测到系统可能处于锁屏或熄屏状态）' if is_workstation_locked() else ''
        raise ValueError('当前 Imaris 截图为纯色/黑屏%s，无法识别按钮，请确保桌面已解锁且 Imaris 主窗口可见' % lock_hint)
    edit_matches = []
    for name in ('edit_inactive', 'edit_active'):
        with Image.open(folder / (name + '.png')) as _ref:
            edit_matches.append(_best_match_with_offset(before_img, p['edit_box'], _ref))
    edit_score, edit_dx, edit_dy = max(edit_matches, key=lambda item: item[0])
    if edit_score < 0.84:
        lock_hint = '（检测到系统可能处于锁屏或熄屏状态，请解锁屏幕并在跑批期间不要锁屏）' if is_workstation_locked() else ''
        raise ValueError('当前截图未匹配到原生 Edit 控件（相似度 %.2f）%s，请勿遮挡面板或重新校准' % (edit_score, lock_hint))
    s['edit'] = _clamp_point([p['edit'][0] + edit_dx, p['edit'][1] + edit_dy], s['client_size'])
    s['edit_offset'] = [edit_dx, edit_dy]
    with Image.open(folder / 'unify_label.png') as _uref:
        unify_ref = _uref.copy()
    pre_unify, unify_dx, unify_dy = _best_match_with_offset(before_img, p['unify_box'], unify_ref)
    after = ROOT / 'runtime/native_captures' / ('%d_auto_edit.png' % pid)
    if pre_unify >= 0.84:
        after = before
        unify_score = pre_unify
    else:
        x, y = s['edit']
        lp = (y << 16) | x
        unify_score = 0.0
        unify_dx, unify_dy = 0, 0
        for attempt, waits in enumerate(((0.45, 0.55, 0.75), (0.65,))):
            if attempt == 1:
                u.ShowWindow(s['hwnd'], 9)
                u.SetForegroundWindow(s['hwnd'])
                time.sleep(0.2)
            u.PostMessageW(s['hwnd'], 0x201, 1, lp)
            u.PostMessageW(s['hwnd'], 0x202, 0, lp)
            for delay in waits:
                time.sleep(delay)
                capture(s, after)
                with Image.open(after) as after_img:
                    unify_score, unify_dx, unify_dy = _best_match_with_offset(after_img, p['unify_box'], unify_ref)
                if unify_score >= 0.84:
                    break
            if unify_score >= 0.84:
                break
        if unify_score < 0.84:
            lock_hint = '（检测到系统可能处于锁屏或熄屏状态，请解锁屏幕并在跑批期间不要锁屏）' if is_workstation_locked() else ''
            raise ValueError('当前截图未匹配到原生 Unify 控件（相似度 %.2f）%s，请检查界面布局或重新校准' % (unify_score, lock_hint))
    s['unify'] = _clamp_point([p['unify'][0] + unify_dx, p['unify'][1] + unify_dy], s['client_size'])
    s['unify_offset'] = [unify_dx, unify_dy]
    s['fresh_capture_verified'] = True
    s['edit_anchor_similarity'] = edit_score
    s['unify_anchor_similarity'] = unify_score
    s['last_capture'] = str(after)
    s['buttons_verified'] = True
    if persist:
        core.atomic_json(ROOT / 'runtime/native_session.json', s)
    return s


if __name__ == '__main__':
    if '--create' in sys.argv:
        create_profile()
        print('PROFILE_CREATED')
    else:
        payload = verify_current(int(sys.argv[1]), '--check-only' not in sys.argv)
        try:
            print(json.dumps(payload, ensure_ascii=False))
        except UnicodeEncodeError:
            print(json.dumps(payload, ensure_ascii=True))
