"""사진 한 장 → 3D 카메라 움직임 클립 (무료, CPU).
깊이 추정(Depth Anything V2 small, ONNX) → 깊이 기반 시차(패럴랙스) 워핑.
AI가 새 내용을 그려 넣지 않는다: 원본 픽셀만 깊이에 따라 다르게 움직인다.
사용: python publisher/photo3d.py in.jpg out.mp4 --move push|orbit_l|orbit_r|rise|reveal --sec 3
"""
import argparse, os, subprocess, urllib.request
import numpy as np, cv2

MODEL_URL = "https://github.com/fabio-sim/Depth-Anything-ONNX/releases/download/v2.0.0/depth_anything_v2_vits.onnx"
MODEL = os.environ.get("DEPTH_MODEL", os.path.expanduser("~/.cache/yeodigo/dav2_vits.onnx"))
W, H, FPS = 1080, 1920, 30
def set_size(w, h):
    global W, H
    W, H = w, h
    if hasattr(grade, "v"): del grade.v

def load_model():
    import onnxruntime as ort
    if not os.path.exists(MODEL):
        os.makedirs(os.path.dirname(MODEL), exist_ok=True)
        urllib.request.urlretrieve(MODEL_URL, MODEL)
    return ort.InferenceSession(MODEL, providers=["CPUExecutionProvider"])

def depth(sess, img):
    h, w = img.shape[:2]
    x = cv2.resize(img, (518, 518), interpolation=cv2.INTER_CUBIC)[:, :, ::-1].astype(np.float32) / 255
    x = (x - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]
    x = x.transpose(2, 0, 1)[None].astype(np.float32)
    d = sess.run(None, {sess.get_inputs()[0].name: x})[0].squeeze()
    d = cv2.resize(d, (w, h), interpolation=cv2.INTER_CUBIC)
    lo, hi = np.percentile(d, 1), np.percentile(d, 99)
    d = np.clip((d - lo) / (hi - lo + 1e-6), 0, 1)           # 1 = 가까움
    d = d.astype(np.float32); d = cv2.bilateralFilter(d, 9, 0.1, 9)   # 경계는 살리고 면은 매끈하게
    d = cv2.dilate(d, np.ones((7, 7), np.uint8))                # 앞 물체 가장자리 번짐(후광) 줄이기
    return cv2.GaussianBlur(d, (0, 0), 2)

def crop916(img, d, margin=1.18):
    """9:16로 자르고 움직임 여유분(margin)만큼 크게."""
    h, w = img.shape[:2]
    ar = H / W
    tw, th = (w, int(w * ar)) if w * ar <= h else (int(h / ar), h)
    x0, y0 = (w - tw) // 2, (h - th) // 2
    img, d = img[y0:y0+th, x0:x0+tw], d[y0:y0+th, x0:x0+tw]
    sw, sh = int(W * margin), int(H * margin)
    return cv2.resize(img, (sw, sh), interpolation=cv2.INTER_LANCZOS4), cv2.resize(d, (sw, sh))

MOVES = {  # zoom(전체 확대), par(깊이 비례 확대=입체감), tx/ty(깊이 비례 이동), rot(도)
    "push":    dict(zoom=0.16, par=0.24, tx=0,    ty=0,    rot=0),
    "walk":    dict(zoom=0.22, par=0.32, tx=0,    ty=-20,  rot=0),
    "walk_l":  dict(zoom=0.20, par=0.28, tx=-70,  ty=-15,  rot=-0.6),
    "walk_r":  dict(zoom=0.20, par=0.28, tx=70,   ty=-15,  rot=0.6),
    "orbit_l": dict(zoom=0.08, par=0.12, tx=-150, ty=0,    rot=-1.6),
    "orbit_r": dict(zoom=0.08, par=0.12, tx=150,  ty=0,    rot=1.6),
    "rise":    dict(zoom=0.07, par=0.10, tx=0,    ty=-170, rot=0),
    "reveal":  dict(zoom=-0.16, par=-0.18, tx=0,  ty=0,    rot=0),
    "push_l":  dict(zoom=0.14, par=0.20, tx=-90,  ty=0,    rot=-0.8),
    "push_r":  dict(zoom=0.14, par=0.20, tx=90,   ty=0,    rot=0.8),
}

def ease(t):  # 걷는 것처럼 거의 일정한 속도(시작만 살짝 부드럽게)
    return t if t > 0.08 else t * t / 0.16 + 0.04 * (t / 0.08)

def frames(img, d, move, n):
    m = MOVES[move]
    sh, sw = img.shape[:2]
    cx, cy = sw / 2, sh / 2
    oy, ox = (sh - H) / 2, (sw - W) / 2
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    xo, yo = xx + ox - cx, yy + oy - cy
    start = 0.20 if m["zoom"] < 0 else 0.0   # reveal은 확대 상태에서 시작
    for i in range(n):
        t = ease(i / max(1, n - 1))
        a = np.deg2rad(m["rot"] * t); ca, sa = np.cos(a), np.sin(a)
        rx, ry = ca * xo + sa * yo, -sa * xo + ca * yo
        sx, sy = rx.copy(), ry.copy()
        for _ in range(4):  # x_out = s(d)*x_src + T*d  →  역방향으로 반복 풀기
            dd = cv2.remap(d, (sx + cx).astype(np.float32), (sy + cy).astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            s = 1 + start + t * m["zoom"] + t * m["par"] * dd
            sx = (rx - t * m["tx"] * dd) / s
            sy = (ry - t * m["ty"] * dd) / s
        yield cv2.remap(img, (sx + cx).astype(np.float32), (sy + cy).astype(np.float32), cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)

def grade(f):
    """가벼운 색보정 + 비네팅(모든 장면 통일감)."""
    f = f.astype(np.float32) / 255
    f = np.clip((f - 0.5) * 1.06 + 0.5 + 0.01, 0, 1)
    f = np.clip(f * np.array([0.96, 1.0, 1.05], np.float32), 0, 1)   # 따뜻한 톤(BGR: 파랑↓ 빨강↑)
    hsv = cv2.cvtColor(f, cv2.COLOR_BGR2HSV); hsv[..., 1] = np.clip(hsv[..., 1] * 1.08, 0, 1); f = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    if not hasattr(grade, "v"):
        yy, xx = np.mgrid[0:H, 0:W]; r = np.sqrt(((xx - W/2) / (W/2))**2 + ((yy - H/2) / (H/2))**2)
        grade.v = (1 - 0.18 * np.clip(r - 0.55, 0, 1) ** 1.5)[..., None].astype(np.float32)
    return (np.clip(f * grade.v, 0, 1) * 255).astype(np.uint8)

def render(src, out, move="push", sec=3.0, sess=None):
    img = cv2.imread(src)
    sess = sess or load_model()
    d = depth(sess, img)
    img, d = crop916(img, d)
    p = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                          "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", out], stdin=subprocess.PIPE)
    for f in frames(img, d, move, int(sec * FPS)):
        p.stdin.write(grade(f).tobytes())
    p.stdin.close(); p.wait()
    return d

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("src"); ap.add_argument("out")
    ap.add_argument("--move", default="push", choices=list(MOVES)); ap.add_argument("--sec", type=float, default=3.0)
    ap.add_argument("--depth-png")
    a = ap.parse_args()
    d = render(a.src, a.out, a.move, a.sec)
    if a.depth_png: cv2.imwrite(a.depth_png, (d * 255).astype(np.uint8))
