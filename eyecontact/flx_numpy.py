"""
flx_numpy.py - TensorFlow-free inference for the eye-contact-cnn "flx" gaze-warping model.

Re-implements gaze_correction_system/flx.py (DeepWarp-style coarse+fine flow network)
from https://github.com/dtoyoda10/eye-contact-cnn using only NumPy, so JARVIS does not
need TensorFlow 1.x / dlib. Weights were exported once from the repo's checkpoints
(weights/warping_model/flx/12/{L,R}) into flx_L.npz / flx_R.npz.

    m = FlxModel("flx_L.npz")
    out = m.predict(img, fp, angles)
        img    (48, 64, 3)   eye crop, BGR, 0..1
        fp     (48, 64, 12)  anchor maps (x,y offsets of 6 eye landmarks)
        angles (2,)          [vertical, horizontal] correction angle in degrees
        out    (48, 64, 3)   redirected eye crop, 0..1
"""
import numpy as np

BN_EPS = 1e-5


def _conv(x, w):
    """'same' convolution, stride 1.  x: HxWxCi   w: kh,kw,Ci,Co"""
    kh, kw, ci, co = w.shape
    H, W, _ = x.shape
    if kh == 1 and kw == 1:
        return (x.reshape(H * W, ci) @ w.reshape(ci, co)).reshape(H, W, co)
    xp = np.pad(x, ((kh // 2, kh // 2), (kw // 2, kw // 2), (0, 0)))
    cols = np.empty((H * W, kh * kw * ci), np.float32)
    n = 0
    for i in range(kh):
        for j in range(kw):
            cols[:, n * ci:(n + 1) * ci] = xp[i:i + H, j:j + W].reshape(H * W, ci)
            n += 1
    return (cols @ w.reshape(kh * kw * ci, co)).reshape(H, W, co)


def _avgpool2_s2(x):                       # 2x2, stride 2 (even sizes)
    H, W, C = x.shape
    return x.reshape(H // 2, 2, W // 2, 2, C).mean(axis=(1, 3))


def _avgpool2_s1_same(x):
    """2x2 average, stride 1, TF 'SAME' (pad bottom/right, padded cells not counted)."""
    H, W, C = x.shape
    xp = np.zeros((H + 1, W + 1, C), x.dtype); xp[:H, :W] = x
    cnt = np.zeros((H + 1, W + 1, 1), x.dtype); cnt[:H, :W] = 1
    s = xp[:H, :W] + xp[1:, :W] + xp[:H, 1:] + xp[1:, 1:]
    c = cnt[:H, :W] + cnt[1:, :W] + cnt[:H, 1:] + cnt[1:, 1:]
    return s / c


def _bilinear(img, gx, gy):
    """Exactly TF interpolate() from transformation.py (grid in [-1,1] -> pixels via .5*(x+1)*size)."""
    H, W, C = img.shape
    x = .5 * (gx + 1.0) * W
    y = .5 * (gy + 1.0) * H
    x0 = np.floor(x).astype(np.int32); x1 = x0 + 1
    y0 = np.floor(y).astype(np.int32); y1 = y0 + 1
    x0 = np.clip(x0, 0, W - 1); x1 = np.clip(x1, 0, W - 1)
    y0 = np.clip(y0, 0, H - 1); y1 = np.clip(y1, 0, H - 1)
    a = img[y0, x0]; b = img[y1, x0]; c = img[y0, x1]; d = img[y1, x1]
    x0f, x1f, y0f, y1f = (v.astype(np.float32) for v in (x0, x1, y0, y1))
    wa = ((x1f - x) * (y1f - y))[..., None]
    wb = ((x1f - x) * (y - y0f))[..., None]
    wc = ((x - x0f) * (y1f - y))[..., None]
    wd = ((x - x0f) * (y - y0f))[..., None]
    return wa * a + wb * b + wc * c + wd * d


class FlxModel:
    def __init__(self, npz_path):
        d = np.load(npz_path)
        self.w = {k: d[k].astype(np.float32) for k in d.files}
        self.bn = {}
        for k in self.w:
            if k.endswith("__bn_layer__gamma"):
                p = k[:-len("gamma")]
                sc = self.w[p + "gamma"] / np.sqrt(self.w[p + "moving_variance"] + BN_EPS)
                self.bn[p] = (sc.astype(np.float32),
                              (self.w[p + "beta"] - self.w[p + "moving_mean"] * sc).astype(np.float32))

    def _blk(self, x, name):                       # conv -> relu -> batch-norm
        y = np.maximum(_conv(x, self.w[name + "__cnn__kernel"]), 0.0)
        sc, sh = self.bn[name + "__bn_layer__"]
        return y * sc + sh

    def _trans(self, x, scope):
        b0 = self._blk(x, f"{scope}__cnn_blk_0")
        b1 = self._blk(b0, f"{scope}__cnn_blk_1")
        b2 = self._blk(np.concatenate([b0, b1], 2), f"{scope}__cnn_blk_2")
        b3 = self._blk(np.concatenate([b0, b1, b2], 2), f"{scope}__cnn_blk_3")
        return _conv(b3, self.w[f"{scope}__cnn_4__kernel"])

    def predict(self, img, fp, ang):
        w = self.w
        img = img.astype(np.float32); fp = fp.astype(np.float32)
        H, W, _ = img.shape
        # angle encoder
        a = np.asarray(ang, np.float32).reshape(1, 2)
        for i in range(3):
            a = np.maximum(a @ w[f"encoder__dnn_blk_{i}__dnn__kernel"] + w[f"encoder__dnn_blk_{i}__dnn__bias"], 0.0)
        agl_map = np.broadcast_to(a.reshape(1, 1, -1), (H, W, a.shape[1]))
        igt = np.concatenate([img, fp, agl_map], 2)
        # coarse
        c = np.tanh(self._trans(_avgpool2_s2(igt), "warping_module__coarse_level"))
        c = np.repeat(np.repeat(c, 2, 0), 2, 1)
        c = _avgpool2_s1_same(c)
        # fine
        fine = self._trans(np.concatenate([igt, c], 2), "warping_module__fine_level")
        flow = np.tanh(fine[..., :2]); lcm_in = fine[..., 2:]
        gy, gx = np.meshgrid(np.linspace(-1, 1, H, dtype=np.float32),
                             np.linspace(-1, 1, W, dtype=np.float32), indexing="ij")
        cfw = _bilinear(img, gx + flow[..., 0], gy + flow[..., 1])
        # light correction map
        l0 = self._blk(lcm_in, "lcm_module__cnn_blk_0")
        l1 = self._blk(l0, "lcm_module__cnn_blk_1")
        z = _conv(l1, w["lcm_module__cnn_2__kernel"])
        z = np.exp(z - z.max(2, keepdims=True)); z /= z.sum(2, keepdims=True)
        return (cfw * z[..., :1] + z[..., 1:2]).astype(np.float32)
