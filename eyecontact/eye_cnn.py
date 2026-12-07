"""
eye_cnn.py - eye-contact (gaze redirection) for JARVIS, based on
https://github.com/dtoyoda10/eye-contact-cnn  (DeepWarp-style "flx" model).

Pipeline (same as the repo's regz_socket_MP_FD.py, minus TensorFlow/dlib/sockets):
    68 face landmarks -> crop each eye -> 48x64 patch + anchor maps
    -> screen/camera geometry gives the correction angle (V,H)
    -> CNN warps the eye so it looks into the camera -> blended back into the frame
"""
import os, time, math
from pathlib import Path
import numpy as np
import cv2

from .flx_numpy import FlxModel

_DIR = Path(__file__).resolve().parent
SIZE_I = (48, 64)                    # (h, w) network input
# (left-corner, right-corner, anchor landmark order) exactly as in the repo
_EYES = {"L": (42, 45, [45, 44, 43, 42, 47, 46]),
         "R": (36, 39, [36, 37, 38, 39, 40, 41])}


class EyeContactCNN:
    def __init__(self, cfg=None):
        cfg = cfg or {}
        self.models = {"L": FlxModel(_DIR / "flx_L.npz"), "R": FlxModel(_DIR / "flx_R.npz")}
        self.f640 = float(cfg.get("eyecontact_focal", 650.0))        # focal length @640px width
        self.ipd = float(cfg.get("eyecontact_ipd_cm", 6.3))          # inter-pupillary distance
        off = float(cfg.get("eyecontact_cam_offset_cm", 10.0))       # camera height above screen centre
        self.Pc = (0.0, -abs(off), -1.0)                             # camera pos (x,y,z) cm, y up = negative
        self.max_v = 30.0; self.max_h = 12.0                         # range the model was trained on
        self.ema_ms = 0.0; self.skip = 1; self._n = 0; self._cache = {}

    # ── geometry: how far must the eyes be rotated? (repo: shifting_angles_estimator) ──
    def angles(self, R_le, R_re, W, H):
        f = self.f640 * W / 640.0
        d = math.hypot(R_le[0] - R_re[0], R_le[1] - R_re[1])
        if d < 4: return None
        pe_z = -(f * self.ipd) / d
        pe_x = -abs(pe_z) * (R_le[0] + R_re[0] - W) / (2 * f) + self.Pc[0]
        pe_y = abs(pe_z) * (R_le[1] + R_re[1] - H) / (2 * f) + self.Pc[1]
        pw = (0.0, 0.0, 0.0)                                         # user looks at screen centre
        a_w2z_x = math.degrees(math.atan((pw[0] - pe_x) / (pw[2] - pe_z)))
        a_w2z_y = math.degrees(math.atan((pw[1] - pe_y) / (pw[2] - pe_z)))
        a_z2c_x = math.degrees(math.atan((pe_x - self.Pc[0]) / (self.Pc[2] - pe_z)))
        a_z2c_y = math.degrees(math.atan((pe_y - self.Pc[1]) / (self.Pc[2] - pe_z)))
        v = max(-self.max_v, min(self.max_v, a_w2z_y + a_z2c_y))
        h = max(-self.max_h, min(self.max_h, a_w2z_x + a_z2c_x))
        return [v, h]

    # ── eye crop + anchor maps (repo: get_inputs) ────────────────────
    @staticmethod
    def _inputs(frame, pts, pos):
        lc, rc, fp_seq = _EYES[pos]
        H, W = frame.shape[:2]
        cx = (pts[rc][0] + pts[lc][0]) * 0.5
        cy = (pts[rc][1] + pts[lc][1]) * 0.5
        eye_len = abs(pts[rc][0] - pts[lc][0])
        if eye_len < 8: return None
        d5w = eye_len * 3 / 4; bh = 1.5 * d5w
        y0, y1 = int(cy - bh * 7 / 12), int(cy + bh * 5 / 12)
        x0, x1 = int(cx - d5w), int(cx + d5w)
        if y0 < 0 or x0 < 0 or y1 > H or x1 > W or y1 - y0 < 8 or x1 - x0 < 8: return None
        crop = frame[y0:y1, x0:x1]
        oh, ow = crop.shape[:2]
        img = cv2.resize(crop, (SIZE_I[1], SIZE_I[0])).astype(np.float32) / 255.0
        xs = np.arange(SIZE_I[1], dtype=np.float32)[None, :]
        ys = np.arange(SIZE_I[0], dtype=np.float32)[:, None]
        maps = []
        for d in fp_seq:
            rx = int((pts[d][0] - x0) * SIZE_I[1] / ow)
            ry = int((pts[d][1] - y0) * SIZE_I[0] / oh)
            maps.append(np.broadcast_to(xs - rx, SIZE_I)); maps.append(np.broadcast_to(ys - ry, SIZE_I))
        fp = np.stack(maps, 2).astype(np.float32)
        return img, fp, (cx, cy), (oh, ow), (y0, x0)

    @staticmethod
    def _blend(frame, pred01, LT, size, strength):
        y0, x0 = LT; h, w = size
        pred = cv2.resize(pred01, (w, h), interpolation=cv2.INTER_LINEAR) * 255.0
        # drop the network's unreliable border (repo: pixel_cut=[3,4]) and fade the rest in
        cy, cx = max(3, round(h * 0.0625)), max(4, round(w * 0.0625))
        k = max(2, round(0.06 * min(h, w)))
        m = np.zeros((h, w), np.float32)
        m[cy + k:h - cy - k, cx + k:w - cx - k] = 1.0
        m = cv2.GaussianBlur(m, (0, 0), k / 2.5)[..., None] * strength
        roi = frame[y0:y0 + h, x0:x0 + w].astype(np.float32)
        frame[y0:y0 + h, x0:x0 + w] = np.clip(roi * (1 - m) + pred * m, 0, 255).astype(np.uint8)

    # ── public: correct one face in-place ────────────────────────────
    def correct(self, frame, pts, strength=1.0, fid=0):
        """pts: (68,2) landmarks.  Returns True if the eyes were processed."""
        H, W = frame.shape[:2]
        li = self._inputs(frame, pts, "L"); ri = self._inputs(frame, pts, "R")
        if li is None or ri is None: return False
        ang = self.angles(li[2], ri[2], W, H)
        if ang is None: return False
        if abs(ang[0]) < 1.0 and abs(ang[1]) < 1.0: return True      # already looking at camera
        self._n += 1
        cache = self._cache.get(fid)
        reuse = (self.skip > 1 and cache is not None and self._n % self.skip != 0 and
                 all(math.hypot(a[2][0] - b[0], a[2][1] - b[1]) < 0.12 * a[3][1]
                     for a, b in ((li, cache["c"]["L"]), (ri, cache["c"]["R"]))))
        if reuse:
            preds = cache["p"]
        else:
            t0 = time.time()
            preds = {"L": self.models["L"].predict(li[0], li[1], ang),
                     "R": self.models["R"].predict(ri[0], ri[1], ang)}
            ms = (time.time() - t0) * 1000
            self.ema_ms = ms if self.ema_ms == 0 else 0.9 * self.ema_ms + 0.1 * ms
            self.skip = 2 if self.ema_ms > 45 else 1                  # keep the camera at full fps
            self._cache[fid] = {"p": preds, "c": {"L": li[2], "R": ri[2]}}
        s = max(0.0, min(1.0, strength))
        self._blend(frame, preds["L"], li[4], li[3], s)
        self._blend(frame, preds["R"], ri[4], ri[3], s)
        return True
