"""Bind/capture the current native Imaris window using PrintWindow, never old handles."""
import argparse
import ctypes
import json
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import core
from PIL import Image, ImageGrab, ImageStat

u = ctypes.windll.user32
g = ctypes.windll.gdi32
u.SetProcessDPIAware()
_u_err = ctypes.WinDLL('user32', use_last_error=True)
_u_err.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
_u_err.PrintWindow.restype = wintypes.BOOL


def process_exe_name(pid):
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    k.QueryFullProcessImageNameW.restype = wintypes.BOOL
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name.lower()
        return ''
    finally:
        k.CloseHandle(h)


def binding(pid):
    windows = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def collect(hwnd, _param):
        actual = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(actual))
        title = ctypes.create_unicode_buffer(4096)
        u.GetWindowTextW(hwnd, title, len(title))
        rc = wintypes.RECT()
        u.GetClientRect(hwnd, ctypes.byref(rc))
        if actual.value == pid and u.IsWindowVisible(hwnd) and 'Imaris' in title.value and rc.right > 800 and rc.bottom > 500:
            windows.append({
                'hwnd': int(hwnd),
                'pid': pid,
                'title': title.value,
                'client_size': [rc.right, rc.bottom],
                'dpi': u.GetDpiForWindow(hwnd),
                'buttons_verified': False,
                'bound_at': core.now(),
            })
        return True

    u.EnumWindows(collect, 0)
    if not windows:
        raise RuntimeError('[E_WIN_NOT_FOUND] 未找到可见的 Imaris 主窗口（PID=%s），请展开 Imaris 主界面后重试' % pid)
    windows.sort(
        key=lambda w: ('imaris x64' in w['title'].lower(), w['client_size'][0] * w['client_size'][1]),
        reverse=True,
    )
    return windows[0]


def is_workstation_locked():
    """Return True if the interactive Windows desktop appears locked or inaccessible."""
    try:
        u.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        u.OpenInputDesktop.restype = wintypes.HANDLE
        u.CloseDesktop.argtypes = [wintypes.HANDLE]
        u.CloseDesktop.restype = wintypes.BOOL
        hdesk = u.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
        if not hdesk:
            return True
        try:
            buf = ctypes.create_unicode_buffer(256)
            needed = ctypes.c_ulong()
            if u.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
                return buf.value.strip().lower() not in ('default', '')
            return False
        finally:
            u.CloseDesktop(hdesk)
    except Exception:
        return False


def _is_blank_or_uniform(img):
    """Return True if a capture is all-black, all-white, or a single uniform render-failure frame."""
    if img is None or img.getbbox() is None:
        return True
    if img.getextrema() == ((255, 255), (255, 255), (255, 255)):
        return True
    try:
        stat = ImageStat.Stat(img.convert('L'))
        return float(stat.stddev[0]) < 1.5
    except Exception:
        return False


def restore_client_size(hwnd, target_w, target_h):
    """Attempt to restore an Imaris window to its calibrated client area dimensions."""
    try:
        h = int(hwnd)
        if not u.IsWindow(h):
            return False
        if u.IsIconic(h) or u.IsZoomed(h):
            u.ShowWindow(h, 9)  # SW_RESTORE
            time.sleep(0.25)
        rc = wintypes.RECT()
        wr = wintypes.RECT()
        if not u.GetClientRect(h, ctypes.byref(rc)) or not u.GetWindowRect(h, ctypes.byref(wr)):
            return False
        if [rc.right, rc.bottom] == [int(target_w), int(target_h)]:
            return True
        dw = (wr.right - wr.left) - rc.right
        dh = (wr.bottom - wr.top) - rc.bottom
        SWP_NOMOVE = 0x0002
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        u.SetWindowPos(
            h, 0, wr.left, wr.top, int(target_w) + dw, int(target_h) + dh,
            SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE,
        )
        time.sleep(0.3)
        rc2 = wintypes.RECT()
        u.GetClientRect(h, ctypes.byref(rc2))
        return [rc2.right, rc2.bottom] == [int(target_w), int(target_h)]
    except Exception:
        return False


def _grab_client_screen(h, x0, y0, cw, ch):
    if u.IsIconic(h):
        u.ShowWindow(h, 9)
        time.sleep(0.3)
    u.SetForegroundWindow(h)
    time.sleep(0.25)
    img = ImageGrab.grab(bbox=(x0, y0, x0 + cw, y0 + ch), all_screens=True)
    if img.size != (cw, ch):
        return None
    rgb = img.convert('RGB')
    if _is_blank_or_uniform(rgb):
        return None
    return rgb


def capture(session, path):
    h = session['hwnd']
    if u.IsIconic(h):
        u.ShowWindow(h, 9)
        time.sleep(0.35)
    rc = wintypes.RECT()
    u.GetClientRect(h, ctypes.byref(rc))
    if [rc.right, rc.bottom] != session['client_size']:
        raise ValueError('[E_WIN_LAYOUT_CHANGED] Imaris 窗口尺寸已发生变化，请恢复窗口大小或重新校准')
    wr = wintypes.RECT()
    u.GetWindowRect(h, ctypes.byref(wr))
    w = wr.right - wr.left
    hh = wr.bottom - wr.top
    if w <= 0 or hh <= 0:
        raise RuntimeError('[E_WIN_SIZE_INVALID] Imaris 窗口当前尺寸无效，请先在桌面上展开显示 Imaris 主窗口')
    pt = wintypes.POINT(0, 0)
    u.ClientToScreen(h, ctypes.byref(pt))
    ox = pt.x - wr.left
    oy = pt.y - wr.top

    u.GetWindowDC.argtypes = [wintypes.HWND]
    u.GetWindowDC.restype = wintypes.HDC
    u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    g.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g.CreateCompatibleDC.restype = wintypes.HDC
    g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    g.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
    g.SelectObject.restype = wintypes.HANDLE
    g.DeleteObject.argtypes = [wintypes.HANDLE]
    g.DeleteDC.argtypes = [wintypes.HDC]

    class BIH(ctypes.Structure):
        _fields_ = [
            ('biSize', wintypes.DWORD),
            ('biWidth', wintypes.LONG),
            ('biHeight', wintypes.LONG),
            ('biPlanes', wintypes.WORD),
            ('biBitCount', wintypes.WORD),
            ('biCompression', wintypes.DWORD),
            ('biSizeImage', wintypes.DWORD),
            ('biXPelsPerMeter', wintypes.LONG),
            ('biYPelsPerMeter', wintypes.LONG),
            ('biClrUsed', wintypes.DWORD),
            ('biClrImportant', wintypes.DWORD),
        ]

    g.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(BIH),
        wintypes.UINT,
    ]

    result = None
    last_err = 0
    dc = u.GetWindowDC(h)
    mem = g.CreateCompatibleDC(dc)
    bmp = g.CreateCompatibleBitmap(dc, w, hh)
    old = g.SelectObject(mem, bmp)
    try:
        info = BIH()
        info.biSize = ctypes.sizeof(BIH)
        info.biWidth = w
        info.biHeight = -hh
        info.biPlanes = 1
        info.biBitCount = 32
        buf = ctypes.create_string_buffer(w * hh * 4)
        for flag in (2, 0):
            ctypes.set_last_error(0)
            ok = _u_err.PrintWindow(h, mem, flag)
            if ok:
                if g.GetDIBits(mem, bmp, 0, hh, buf, ctypes.byref(info), 0):
                    image = Image.frombytes('RGB', (w, hh), buf.raw, 'raw', 'BGRX')
                    cropped = image.crop((ox, oy, ox + rc.right, oy + rc.bottom))
                    if not _is_blank_or_uniform(cropped):
                        result = cropped
                        break
            else:
                last_err = ctypes.get_last_error() or last_err
    finally:
        g.SelectObject(mem, old)
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(h, dc)

    if result is None:
        if last_err == 5:
            raise RuntimeError('[E_CAPTURE_DENIED] Imaris 窗口截图被系统权限拦截（拒绝访问）：请勿以“管理员身份”单独启动 Imaris，建议关闭 Imaris 后由本工具自动启动。')
        result = _grab_client_screen(h, pt.x, pt.y, rc.right, rc.bottom)
    if result is None:
        if is_workstation_locked():
            raise RuntimeError('[E_CAPTURE_LOCKED] 检测到系统处于锁屏或屏幕关闭状态，导致无法读取 Imaris 界面（PrintWindow code=%s）。请解锁屏幕并在跑批期间不要按 Win+L 锁屏。' % last_err)
        raise RuntimeError('[E_CAPTURE_FAILED] 无法截取 Imaris 界面（PrintWindow code=%s）：请确保 Imaris 主窗口已展开可见、未被锁屏或遮挡后重试' % last_err)

    path = Path(path)
    result.save(path)
    dpi = max(96, int(session.get('dpi', 96)))
    panel_w = min(rc.right, int(round(720 * dpi / 96.0)))
    result.crop((0, 0, panel_w, rc.bottom)).save(path.with_name(path.stem + '_panel.png'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--pid', type=int)
    parser.add_argument('--label', default='current')
    parser.add_argument('--edit', nargs=2, type=int)
    parser.add_argument('--unify', nargs=2, type=int)
    parser.add_argument('--click-edit', action='store_true')
    parser.add_argument('--cancel-save', action='store_true')
    args = parser.parse_args()
    p = ROOT / 'runtime/native_session.json'
    s = binding(args.pid) if args.pid else json.loads(p.read_text(encoding='utf-8'))
    title = ctypes.create_unicode_buffer(4096)
    u.GetWindowTextW(s['hwnd'], title, len(title))
    s['title'] = title.value
    if args.edit:
        s['edit'] = args.edit
    if args.unify:
        s['unify'] = args.unify
    if args.click_edit:
        x, y = s['edit']
        lp = (y << 16) | x
        u.PostMessageW(s['hwnd'], 0x201, 1, lp)
        u.PostMessageW(s['hwnd'], 0x202, 0, lp)
        time.sleep(0.4)
    if args.cancel_save:
        actual = wintypes.DWORD()
        u.GetWindowThreadProcessId(s['hwnd'], ctypes.byref(actual))
        if actual.value != s['pid']:
            raise RuntimeError('[E_WIN_PID_CHANGED] Imaris 窗口进程已变更，取消按键操作')
        u.PostMessageW(s['hwnd'], 0x100, 0x1b, 0)
        u.PostMessageW(s['hwnd'], 0x101, 0x1b, 0)
        time.sleep(0.5)
    folder = ROOT / 'runtime/native_captures'
    folder.mkdir(exist_ok=True)
    path = folder / (str(s['pid']) + '_' + args.label + '.png')
    capture(s, path)
    s['last_capture'] = str(path)
    core.atomic_json(p, s)
    try:
        print(json.dumps(s, ensure_ascii=False), flush=True)
    except UnicodeEncodeError:
        print(json.dumps(s, ensure_ascii=True), flush=True)
