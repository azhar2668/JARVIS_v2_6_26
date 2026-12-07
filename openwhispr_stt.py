"""
openwhispr_stt.py - OpenWhispr speech-to-text engine for JARVIS.

Replaces the PyAudio / SpeechRecognition microphone pipeline (the part that was
failing) with the same architecture OpenWhispr uses:

    microphone  ->  16 kHz mono PCM16  ->  WAV  ->  whisper.cpp `whisper-server`
                                                    (POST /inference, local, offline)

Taken from OpenWhispr (https://github.com/OpenWhispr/openwhispr, MIT licence):
  * the whisper.cpp server binary (OpenWhispr/whisper.cpp release 0.0.11)
  * the whisper-server launch flags and /inference request format
  * the decoder anti-hallucination thresholds (entropy 2.8 / logprob -1.25)
  * the ggml model files (Hugging Face ggerganov/whisper.cpp)

Microphone capture no longer needs PyAudio. Backends, tried in order:
    1. Qt Multimedia (QAudioSource, native Windows WASAPI) - ships inside PyQt6
    2. sounddevice
    3. PyAudio (legacy, only if both of the above fail)

Drop-in classes, same signals/attributes the JARVIS UI already uses:
    VoiceEngine          push-to-talk   (heard, status)
    LiveDictationEngine  live dictation (partial, final, status)

Self-test (run this first if the mic ever misbehaves):
    python openwhispr_stt.py --selftest
"""

import os, sys, io, re, json, time, wave, uuid, queue, atexit, socket, struct, math
import zipfile, threading, subprocess, platform, collections, logging
import http.client, urllib.request
from array import array
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

# ── Settings ───────────────────────────────────────────────────────
WHISPER_CPP_TAG = "0.0.11"                      # same pin OpenWhispr uses
WHISPER_CPP_REPO = "OpenWhispr/whisper.cpp"
HF_MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{name}.bin"
MODEL_MIN_BYTES = {"tiny": 70e6, "base": 135e6, "small": 440e6, "medium": 1.4e9}
VALID_MODELS = ("tiny", "tiny.en", "base", "base.en", "small", "small.en",
                "medium", "medium.en")
DEFAULT_MODEL = "base.en"
SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000   # 320
PREROLL_MS = 300                                 # audio kept from before the key press
# OpenWhispr decoder thresholds (cuts "Thank you for watching" hallucinations)
INFERENCE_DECODER_FIELDS = {"entropy_thold": "2.8", "logprob_thold": "-1.25"}

_IS_WIN = os.name == "nt"
_HERE = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent)
_DATA = Path.home() / ".jarvis_openwhispr"       # model + fallback binary live here
_PID_FILE = _DATA / "whisper-server.pid"
_SERVER_LOG = _DATA / "whisper-server.log"

log = logging.getLogger("JARVIS.openwhispr")
_load_cfg = lambda: {}
_MIC_OPEN = [0]          # shared with jarvis_v9._MIC_OPEN (set in init())


def init(app_log=None, load_cfg=None, mic_open=None):
    """Called once by jarvis_v9.py so we share its logger / config / PortAudio guard."""
    global log, _load_cfg, _MIC_OPEN
    if app_log is not None: log = app_log
    if load_cfg is not None: _load_cfg = load_cfg
    if mic_open is not None: _MIC_OPEN = mic_open
    _diag(f"openwhispr_stt loaded from {__file__} (python {sys.version.split()[0]})")
    try:
        if _cfg("voice_prefetch", True):
            threading.Thread(target=_prefetch, args=(4,), daemon=True, name="ow_prefetch").start()
    except Exception:
        pass


def _cfg(key, default):
    try:
        v = _load_cfg().get(key, default)
        return default if v is None else v
    except Exception:
        return default


def _diag(msg):
    """Own trail in ~/.jarvis_openwhispr/voice.log - survives even if the main log is hidden."""
    try:
        _DATA.mkdir(parents=True, exist_ok=True)
        f = _DATA / "voice.log"
        if f.exists() and f.stat().st_size > 400_000:
            f.replace(_DATA / "voice.old.log")
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass


_GOOGLE = [False]            # True -> use online Google STT instead of local whisper


def _google_ok():
    try:
        import speech_recognition  # noqa
        return bool(_cfg("voice_online_fallback", True))
    except Exception:
        return False


def _google_stt(pcm):
    import speech_recognition as sr
    lang = str(_cfg("voice_language", "en"))
    if "-" not in lang: lang = {"en": "en-US"}.get(lang, lang)
    r = sr.Recognizer()
    try:
        return _clean_text(r.recognize_google(sr.AudioData(bytes(pcm), SAMPLE_RATE, 2), language=lang))
    except sr.UnknownValueError:
        return ""


def _local_files_ready():
    try:
        return bool(_find_server_binary() and _find_model(_model_name()))
    except Exception:
        return False


def transcribe_any(pcm, partial=False):
    """Local whisper-server first; online Google STT as a safety net."""
    if _GOOGLE[0]:
        if _local_files_ready():                     # model finished downloading -> switch over
            try:
                _Server.ensure(); _GOOGLE[0] = False
                _diag("switched from online STT to local whisper")
            except Exception as e:
                _diag(f"local engine still unavailable: {e}")
        if _GOOGLE[0]:
            return "" if partial else _google_stt(pcm)
    try:
        return _Server.transcribe(pcm)
    except Exception as e:
        if _google_ok() and not partial:
            _diag(f"local transcribe failed ({e}); using online STT")
            return _google_stt(pcm)
        raise


# ═══════════════════════════════════════════════════════════════════
#  Binary + model download
# ═══════════════════════════════════════════════════════════════════
def _server_asset():
    """(zip name, exe name) for this platform, or None if unsupported."""
    mach = platform.machine().lower()
    if _IS_WIN and mach in ("amd64", "x86_64"):
        return ("whisper-server-win32-x64-cpu.zip", "whisper-server-win32-x64-cpu.exe")
    if sys.platform.startswith("linux") and mach in ("amd64", "x86_64"):
        return ("whisper-server-linux-x64-cpu.zip", "whisper-server-linux-x64-cpu")
    return None


_dl_lock = threading.RLock()      # one download at a time (prefetch vs. first key press)


def _http_download(url, dest, progress=None, min_bytes=0):
    dest = Path(dest); dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "JARVIS-OpenWhispr/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0; last = 0.0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk: break
            f.write(chunk); got += len(chunk)
            if progress and total and time.time() - last > 0.4:
                last = time.time(); progress(got, total)
    size = part.stat().st_size
    if (total and size != total) or size < min_bytes:
        try: part.unlink()
        except Exception: pass
        raise IOError(f"incomplete download ({size} of {total or min_bytes} bytes)")
    os.replace(part, dest)


def _find_server_binary(download=False, status=None):
    asset = _server_asset()
    if not asset:
        raise RuntimeError(f"No whisper-server build for {sys.platform}/{platform.machine()}")
    zip_name, exe = asset
    for d in (_HERE / "openwhispr" / "bin", _DATA / "bin"):
        p = d / exe
        if p.is_file(): return p
    if not download:
        return None
    with _dl_lock:
        return _download_server_binary(zip_name, exe, status)


def _download_server_binary(zip_name, exe, status):
    for d in (_HERE / "openwhispr" / "bin", _DATA / "bin"):
        if (d / exe).is_file(): return d / exe
    # not bundled -> fetch the same release OpenWhispr ships
    url = f"https://github.com/{WHISPER_CPP_REPO}/releases/download/{WHISPER_CPP_TAG}/{zip_name}"
    if status: status("⏳ Getting voice engine…")
    log.info(f"openwhispr: downloading {url}")
    bindir = _DATA / "bin"; bindir.mkdir(parents=True, exist_ok=True)
    zpath = bindir / zip_name
    _http_download(url, zpath, min_bytes=500_000)
    with zipfile.ZipFile(zpath) as z:
        for n in z.namelist():
            base = os.path.basename(n)
            if base and not n.endswith("/"):
                with z.open(n) as src, open(bindir / base, "wb") as dst:
                    dst.write(src.read())
    try: zpath.unlink()
    except Exception: pass
    p = bindir / exe
    if not _IS_WIN:
        os.chmod(p, 0o755)
    if not p.is_file():
        raise RuntimeError("whisper-server missing from downloaded archive")
    return p


def _model_name():
    n = str(_cfg("voice_model_size", DEFAULT_MODEL)).strip().lower()
    return n if n in VALID_MODELS else DEFAULT_MODEL


def _find_model(name, download=False, status=None):
    fname = f"ggml-{name}.bin"
    min_b = MODEL_MIN_BYTES[name.split(".")[0]]
    for d in (_HERE / "openwhispr" / "models", _DATA / "models"):
        p = d / fname
        if p.is_file() and p.stat().st_size >= min_b: return p
    if not download:
        return None
    with _dl_lock:
        dest = _DATA / "models" / fname
        if dest.is_file() and dest.stat().st_size >= min_b: return dest
        url = HF_MODEL_URL.format(name=name)
        log.info(f"openwhispr: downloading model {url}")
        def prog(got, total):
            if status: status(f"⏳ Voice model {got * 100 // total}%")
        if status: status("⏳ Voice model 0%")
        _http_download(url, dest, progress=prog, min_bytes=int(min_b))
        return dest


_prefetch_lock = threading.Lock()
def _prefetch(delay=0):
    """Download binary + model in the background so the first key press is instant."""
    time.sleep(delay)
    if not _prefetch_lock.acquire(blocking=False): return
    try:
        _find_server_binary(download=True)
        _find_model(_model_name(), download=True)
        log.info("openwhispr: voice engine files ready")
    except Exception as e:
        log.warning(f"openwhispr prefetch: {e}")
    finally:
        _prefetch_lock.release()


# ═══════════════════════════════════════════════════════════════════
#  whisper-server process (shared by every engine)
# ═══════════════════════════════════════════════════════════════════
def _pid_alive_is_server(pid):
    try:
        if _IS_WIN:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, timeout=5,
                                 creationflags=0x08000000).stdout.lower()
            return "whisper-server" in out
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return b"whisper-server" in f.read()
    except Exception:
        return False


def _kill_pid(pid):
    try:
        if _IS_WIN:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                           timeout=8, creationflags=0x08000000)
        else:
            os.kill(pid, 9)
    except Exception:
        pass


def _kill_stale_server():
    """A previous JARVIS that was hard-killed can leave a whisper-server behind."""
    try:
        pid = int(_PID_FILE.read_text().strip())
        if pid != os.getpid() and _pid_alive_is_server(pid):
            log.info(f"openwhispr: killing stale whisper-server pid {pid}")
            _kill_pid(pid)
    except Exception:
        pass
    try: _PID_FILE.unlink()
    except Exception: pass


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def _wav_bytes(pcm16):
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SAMPLE_RATE)
        w.writeframes(bytes(pcm16))
    return bio.getvalue()


_NOISE_TAGS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[\u266a\u266b\u2669\u266c]+", re.I)
_HALLUC = re.compile(r"^(thank you\.?|thanks for watching\.?|thank you for watching\.?|you\.?|bye\.?|"
                     r"subtitles by .*|www\..*|please subscribe\.?)$", re.I)
def _clean_text(t):
    """Strip Whisper non-speech tags: (crowd chattering) [MUSIC] *sigh* notes, leading '- ', known hallucinations."""
    t = _NOISE_TAGS.sub(" ", t or "")
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^[-\u2013\u2014\s.,]+", "", t).strip()
    if _HALLUC.match(t) or not re.search(r"[A-Za-z0-9\u0900-\u097F]", t):
        return ""
    return t


class _Server:
    """Singleton wrapper around one whisper-server child process."""
    _start_lock = threading.RLock()
    proc = None; port = None; key = None; logf = None

    @classmethod
    def alive(cls):
        return cls.proc is not None and cls.proc.poll() is None

    @classmethod
    def ensure(cls, status=None):
        """Make sure a server is running for the configured model/language."""
        name, lang = _model_name(), str(_cfg("voice_language", "en"))
        if name.endswith(".en"): lang = "en"
        key = (name, lang)
        with cls._start_lock:
            if cls.alive() and cls.key == key:
                return cls.port
            cls.shutdown()
            _kill_stale_server()
            exe = _find_server_binary(download=True, status=status)
            model = _find_model(name, download=True, status=status)
            if status: status("⏳ Loading voice model…")
            threads = int(_cfg("voice_threads", min(8, max(2, (os.cpu_count() or 4) // 2))))
            port = _free_port()
            args = [str(exe), "--model", str(model), "--host", "127.0.0.1",
                    "--port", str(port), "--threads", str(threads),
                    "--language", lang, "--max-len", "4096"]        # flags from OpenWhispr
            env = dict(os.environ)
            env["PATH"] = str(exe.parent) + os.pathsep + env.get("PATH", "")
            if not _IS_WIN:
                env["LD_LIBRARY_PATH"] = str(exe.parent) + os.pathsep + env.get("LD_LIBRARY_PATH", "")
            _DATA.mkdir(parents=True, exist_ok=True)
            cls.logf = open(_SERVER_LOG, "wb")
            cls.proc = subprocess.Popen(
                args, cwd=str(exe.parent), env=env, stdin=subprocess.DEVNULL,
                stdout=cls.logf, stderr=subprocess.STDOUT,
                creationflags=0x08000000 if _IS_WIN else 0)
            try: _PID_FILE.write_text(str(cls.proc.pid))
            except Exception: pass
            cls.port, cls.key = port, key
            log.info(f"openwhispr: whisper-server pid={cls.proc.pid} port={port} model={name}")
            # wait until it answers (model load)
            t0 = time.time()
            while time.time() - t0 < 90:
                if cls.proc.poll() is not None:
                    tail = cls._log_tail()
                    cls.proc = None
                    raise RuntimeError(f"whisper-server exited ({tail})")
                try:
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                    c.request("GET", "/"); r = c.getresponse(); r.read(); c.close()
                    if r.status == 200:
                        log.info(f"openwhispr: server ready in {time.time() - t0:.1f}s")
                        return port
                except Exception:
                    pass
                time.sleep(0.15)
            cls.shutdown()
            raise RuntimeError("whisper-server did not start in 90 s")

    @classmethod
    def _log_tail(cls):
        try:
            cls.logf.flush()
            return Path(_SERVER_LOG).read_text(errors="ignore").strip().splitlines()[-1][:120]
        except Exception:
            return "see " + str(_SERVER_LOG)

    @classmethod
    def shutdown(cls):
        p, cls.proc = cls.proc, None
        if p is not None and p.poll() is None:
            try: p.terminate(); p.wait(timeout=3)
            except Exception:
                try: p.kill()
                except Exception: pass
        try:
            if cls.logf: cls.logf.close()
        except Exception: pass
        cls.logf = None
        try: _PID_FILE.unlink()
        except Exception: pass

    @classmethod
    def transcribe(cls, pcm16, language=None, prompt=None):
        """POST /inference exactly like OpenWhispr's whisperServer.js."""
        port = cls.port if cls.alive() else cls.ensure()
        lang = language or ("en" if _model_name().endswith(".en") else str(_cfg("voice_language", "en")))
        boundary = f"----WhisperBoundary{uuid.uuid4().hex}"
        parts = []
        def field(name, value):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                      f'filename="audio.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode())
        parts.append(_wav_bytes(pcm16)); parts.append(b"\r\n")
        field("language", lang)
        for k, v in INFERENCE_DECODER_FIELDS.items(): field(k, v)
        if prompt: field("prompt", prompt)
        field("response_format", "json")
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)
        last = None
        for attempt in range(2):
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
                c.request("POST", "/inference", body=body,
                          headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
                r = c.getresponse(); data = r.read().decode("utf-8", "replace"); c.close()
                if r.status != 200:
                    raise RuntimeError(f"whisper-server HTTP {r.status}: {data[:120]}")
                return _clean_text(json.loads(data).get("text", ""))
            except (ConnectionError, OSError, http.client.HTTPException) as e:
                last = e
                if attempt == 0:                      # server died -> restart once
                    log.warning(f"openwhispr: server request failed ({e}); restarting")
                    cls.shutdown(); port = cls.ensure()
        raise last


atexit.register(_Server.shutdown)


# ═══════════════════════════════════════════════════════════════════
#  Microphone capture backends (all deliver 16 kHz mono PCM16 bytes)
# ═══════════════════════════════════════════════════════════════════
class _Resampler:
    """Any (rate, channels, sample format) -> 16 kHz mono int16, chunk by chunk."""
    def __init__(self, rate, channels, kind):
        self.rate, self.ch, self.kind = rate, channels, kind    # kind: i16 f32 i32 u8
        self.pos = 0.0; self.tail = None; self.rem = b""
        self.fsize = {"i16": 2, "f32": 4, "i32": 4, "u8": 1}[kind] * channels
        if (rate != SAMPLE_RATE or channels != 1 or kind != "i16"):
            import numpy  # noqa  (only needed when the device can't give 16k mono int16)

    def __call__(self, raw):
        raw = self.rem + raw
        n = len(raw) // self.fsize * self.fsize          # keep whole sample frames only
        self.rem = raw[n:]; raw = raw[:n]
        if self.rate == SAMPLE_RATE and self.ch == 1 and self.kind == "i16":
            return raw
        if not raw: return b""
        import numpy as np
        dt = {"i16": "<i2", "f32": "<f4", "i32": "<i4", "u8": "u1"}[self.kind]
        x = np.frombuffer(raw, dtype=dt)
        if self.ch > 1: x = x.reshape(-1, self.ch).mean(axis=1)
        x = x.astype(np.float32)
        x = {"i16": x / 32768.0, "i32": x / 2147483648.0, "u8": (x - 128.0) / 128.0, "f32": x}[self.kind]
        if self.rate != SAMPLE_RATE:
            if self.tail is not None: x = np.concatenate([self.tail, x])
            step = self.rate / float(SAMPLE_RATE)
            if len(x) < 2:
                self.tail = x; return b""
            n = int((len(x) - 1 - self.pos) / step) + 1
            if n <= 0:
                self.tail = x; return b""
            idx = self.pos + step * np.arange(n)
            y = np.interp(idx, np.arange(len(x)), x)
            nxt = self.pos + step * n; used = int(nxt)
            self.tail = x[used:]; self.pos = nxt - used
            x = y.astype(np.float32)
        return (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _saved_mic_name(idx):
    """cfg['mic_index'] is a PyAudio device index; turn it into a device NAME so it
    can be matched on backends that number devices differently."""
    if idx is None or idx < 0: return None
    out = []
    def _f():
        try:
            import speech_recognition as sr
            names = sr.Microphone.list_microphone_names()
            if 0 <= idx < len(names): out.append(names[idx])
        except Exception:
            pass
    t = threading.Thread(target=_f, daemon=True); t.start(); t.join(3)
    return out[0] if out else None


def _is_loopback_name(n):
    n = (n or "").lower()
    return any(k in n for k in ("stereo mix", "loopback", "what u hear", "wave out mix", "mixed output"))


def _name_match(want, have):
    w, h = _norm(want), _norm(have)
    return bool(w and h and (w in h or h in w))


class _QtCapture:
    label = "Qt/WASAPI"
    def __init__(self, want_name):
        self.want = want_name; self.src = None; self.io = None; self.conv = None
    def start(self):
        from PyQt6.QtCore import QCoreApplication
        if QCoreApplication.instance() is None:
            raise RuntimeError("Qt application not running")
        from PyQt6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices, QAudio
        devs = list(QMediaDevices.audioInputs())
        if not devs:
            raise RuntimeError("no microphone found (Windows: Settings > Privacy > Microphone)")
        dev = None
        if self.want:
            for d in devs:
                if _name_match(self.want, d.description()): dev = d; break
        matched = dev is not None
        if dev is None: dev = QMediaDevices.defaultAudioInput()
        if dev.isNull(): dev = devs[0]
        if matched:
            pass
        elif _is_loopback_name(dev.description()):
            alt = [d for d in devs if not _is_loopback_name(d.description())]
            if alt:
                _diag(f"default input '{dev.description()}' is a loopback/Stereo Mix - using '{alt[0].description()}' as mic")
                dev = alt[0]
        fmt = QAudioFormat()
        fmt.setSampleRate(SAMPLE_RATE); fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not dev.isFormatSupported(fmt): fmt = dev.preferredFormat()
        sf = QAudioFormat.SampleFormat
        kind = {sf.Int16: "i16", sf.Float: "f32", sf.Int32: "i32", sf.UInt8: "u8"}.get(fmt.sampleFormat())
        if kind is None: raise RuntimeError("unsupported sample format")
        self.conv = _Resampler(fmt.sampleRate(), fmt.channelCount(), kind)
        self.src = QAudioSource(dev, fmt)
        self.io = self.src.start()
        if self.io is None or self.src.error() != QAudio.Error.NoError:
            raise RuntimeError(f"QAudioSource error {self.src.error()}")
        self.label = f"Qt/WASAPI: {dev.description()} @{fmt.sampleRate()}Hz"
    def pump(self):
        from PyQt6.QtCore import QCoreApplication, QEventLoop
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 5)
        data = bytes(self.io.readAll())
        return self.conv(data) if data else b""
    def stop(self):
        try:
            if self.src: self.src.stop()
        except Exception: pass
        self.src = self.io = None


class _SDCapture:
    label = "sounddevice"
    def __init__(self, want_name):
        self.want = want_name; self.stream = None
        self.q = collections.deque(); self.conv = None
    def start(self):
        import sounddevice as sd
        dev = None
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0 and self.want and _name_match(self.want, d["name"]):
                dev = i; break
        last = None
        for rate in (SAMPLE_RATE, None):
            try:
                info = (sd.query_devices(dev, "input") if dev is not None
                        else sd.query_devices(kind="input"))
                r = rate or int(info["default_samplerate"])
                self.conv = _Resampler(r, 1, "i16")
                self.stream = sd.RawInputStream(
                    samplerate=r, channels=1, dtype="int16", device=dev, blocksize=r // 50,
                    callback=lambda indata, frames, t, status: self.q.append(bytes(indata)))
                self.stream.start()
                _MIC_OPEN[0] += 1
                self.label = f"sounddevice: {info['name']} @{r}Hz"
                return
            except Exception as e:
                last = e; self.stream = None
        raise RuntimeError(str(last))
    def pump(self):
        time.sleep(0.005)
        out = []
        while self.q: out.append(self.conv(self.q.popleft()))
        return b"".join(out)
    def stop(self):
        try:
            if self.stream:
                self.stream.stop(); self.stream.close(); _MIC_OPEN[0] = max(0, _MIC_OPEN[0] - 1)
        except Exception: pass
        self.stream = None


class _PACapture:
    label = "PyAudio"
    def __init__(self, want_name, index=-1):
        self.want = want_name; self.index = index
        self.pa = None; self.stream = None; self.q = collections.deque(); self.conv = None
    def start(self):
        import pyaudio
        self.pa = pyaudio.PyAudio()
        dev = self.index if self.index is not None and self.index >= 0 else None
        last = None
        for rate in (SAMPLE_RATE, 44100, 48000):
            try:
                self.conv = _Resampler(rate, 1, "i16")
                self.stream = self.pa.open(
                    format=pyaudio.paInt16, channels=1, rate=rate, input=True,
                    input_device_index=dev, frames_per_buffer=rate // 50,
                    stream_callback=lambda d, f, t, s: (self.q.append(d), (None, pyaudio.paContinue))[1])
                self.stream.start_stream()
                _MIC_OPEN[0] += 1
                self.label = f"PyAudio @{rate}Hz"
                return
            except Exception as e:
                last = e; self.stream = None
        raise RuntimeError(str(last))
    def pump(self):
        time.sleep(0.005)
        out = []
        while self.q: out.append(self.conv(self.q.popleft()))
        return b"".join(out)
    def stop(self):
        try:
            if self.stream:
                self.stream.stop_stream(); self.stream.close(); _MIC_OPEN[0] = max(0, _MIC_OPEN[0] - 1)
        except Exception: pass
        try:
            if self.pa: self.pa.terminate()
        except Exception: pass
        self.stream = self.pa = None


_QT_PROBE = r"""
import sys, time
from PyQt6.QtCore import QCoreApplication
from PyQt6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices
app = QCoreApplication([])
if not QMediaDevices.audioInputs(): print("NODEV"); sys.exit(3)
d = QMediaDevices.defaultAudioInput()
f = QAudioFormat(); f.setSampleRate(16000); f.setChannelCount(1)
f.setSampleFormat(QAudioFormat.SampleFormat.Int16)
if not d.isFormatSupported(f): f = d.preferredFormat()
s = QAudioSource(d, f); io = s.start()
t = time.time(); n = 0
while time.time() - t < 3.0 and n == 0:
    app.processEvents(); n += len(bytes(io.readAll())); time.sleep(0.01)
s.stop(); print("OK", n); sys.exit(0 if n > 0 else 4)
"""
_qt_ok = [None]; _qt_ok_t = [0.0]


def _qt_backend_ok():
    """A native crash in Qt Multimedia would take JARVIS down with it, so the first
    time we try it in a throw-away child process. Result is cached per session."""
    if _qt_ok[0] is True: return True
    if _qt_ok[0] is False and time.time() - _qt_ok_t[0] < 60: return False   # retry once a minute
    if getattr(sys, "frozen", False):          # bundled exe: can't re-run ourselves with -c
        _qt_ok[0] = True; return True
    try:
        r = subprocess.run([sys.executable, "-c", _QT_PROBE], capture_output=True, text=True,
                           timeout=30, creationflags=0x08000000 if _IS_WIN else 0,
                           env=dict(os.environ, QT_LOGGING_RULES="*=false"))
        _qt_ok[0] = r.returncode in (0, 4)       # 4 = opened fine, no data yet (slow device)
        log.info(f"openwhispr: Qt audio probe rc={r.returncode} {r.stdout.strip()[:40]}")
        _diag(f"Qt audio probe rc={r.returncode} {r.stdout.strip()[:40]} {r.stderr.strip()[-120:]}")
    except Exception as e:
        log.warning(f"openwhispr: Qt audio probe failed: {e}")
        _qt_ok[0] = False
    return _qt_ok[0]


class _WinMMCapture:
    """Windows-only, zero dependencies: waveIn (MME) on the default recording device."""
    label = "winmm (default mic)"
    NBUF, BUFMS = 12, 40
    def __init__(self, want_name):
        self.h = None; self.hdrs = []; self.bufs = []; self.i = 0
    def start(self):
        if not _IS_WIN: raise RuntimeError("winmm is Windows-only")
        import ctypes
        from ctypes import wintypes as wt
        self.ct = ctypes
        w = ctypes.WinDLL("winmm"); self.w = w
        class WAVEFORMATEX(ctypes.Structure):
            _fields_ = [("wFormatTag", wt.WORD), ("nChannels", wt.WORD), ("nSamplesPerSec", wt.DWORD),
                        ("nAvgBytesPerSec", wt.DWORD), ("nBlockAlign", wt.WORD),
                        ("wBitsPerSample", wt.WORD), ("cbSize", wt.WORD)]
        class WAVEHDR(ctypes.Structure):
            _fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wt.DWORD),
                        ("dwBytesRecorded", wt.DWORD), ("dwUser", ctypes.c_size_t),
                        ("dwFlags", wt.DWORD), ("dwLoops", wt.DWORD),
                        ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]
        self.WAVEHDR = WAVEHDR
        HP = ctypes.POINTER(WAVEHDR)
        w.waveInOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), wt.UINT,
                                 ctypes.POINTER(WAVEFORMATEX), ctypes.c_size_t, ctypes.c_size_t, wt.DWORD]
        w.waveInOpen.restype = wt.UINT
        for fn in ("waveInPrepareHeader", "waveInAddBuffer", "waveInUnprepareHeader"):
            getattr(w, fn).argtypes = [ctypes.c_void_p, HP, wt.UINT]; getattr(w, fn).restype = wt.UINT
        for fn in ("waveInStart", "waveInReset", "waveInClose"):
            getattr(w, fn).argtypes = [ctypes.c_void_p]; getattr(w, fn).restype = wt.UINT
        fmt = WAVEFORMATEX(1, 1, SAMPLE_RATE, SAMPLE_RATE * 2, 2, 16, 0)
        h = ctypes.c_void_p()
        rc = w.waveInOpen(ctypes.byref(h), 0xFFFFFFFF, ctypes.byref(fmt), 0, 0, 0)   # WAVE_MAPPER
        if rc != 0: raise RuntimeError(f"waveInOpen error {rc}")
        self.h = h
        size = SAMPLE_RATE * 2 * self.BUFMS // 1000
        for _ in range(self.NBUF):
            buf = ctypes.create_string_buffer(size)
            hdr = WAVEHDR(ctypes.addressof(buf), size, 0, 0, 0, 0, None, 0)
            if w.waveInPrepareHeader(h, ctypes.byref(hdr), ctypes.sizeof(hdr)) != 0:
                raise RuntimeError("waveInPrepareHeader failed")
            if w.waveInAddBuffer(h, ctypes.byref(hdr), ctypes.sizeof(hdr)) != 0:
                raise RuntimeError("waveInAddBuffer failed")
            self.bufs.append(buf); self.hdrs.append(hdr)
        if w.waveInStart(h) != 0: raise RuntimeError("waveInStart failed")
    def pump(self):
        time.sleep(0.01)
        out = []
        for _ in range(self.NBUF):
            hdr = self.hdrs[self.i]
            if not (hdr.dwFlags & 1):            # WHDR_DONE
                break
            out.append(self.ct.string_at(hdr.lpData, hdr.dwBytesRecorded))
            self.w.waveInAddBuffer(self.h, self.ct.byref(hdr), self.ct.sizeof(hdr))
            self.i = (self.i + 1) % self.NBUF
        return b"".join(out)
    def stop(self):
        try:
            if self.h:
                self.w.waveInReset(self.h)
                for hdr in self.hdrs:
                    self.w.waveInUnprepareHeader(self.h, self.ct.byref(hdr), self.ct.sizeof(hdr))
                self.w.waveInClose(self.h)
        except Exception: pass
        self.h = None


def _open_capture(mic_index, status=None, stop_evt=None):
    """Open the first microphone backend that actually delivers audio."""
    want = _saved_mic_name(mic_index)
    order = str(_cfg("voice_capture_backend", "auto")).lower()
    makers = {"qt": lambda: _QtCapture(want), "winmm": lambda: _WinMMCapture(want),
              "sounddevice": lambda: _SDCapture(want), "pyaudio": lambda: _PACapture(want, mic_index)}
    names = ["qt", "winmm", "sounddevice", "pyaudio"] if order == "auto" else [order]
    errors = []
    for n in names:
        if stop_evt is not None and stop_evt.is_set(): break
        if n == "qt" and not _qt_backend_ok():
            errors.append("qt: no usable audio input"); continue
        cap = makers[n]()
        try:
            cap.start()
            got = b""; t0 = time.time()
            while time.time() - t0 < 4.0 and not got:       # does it really deliver data?
                got = cap.pump(); time.sleep(0.02)
            if not got:
                raise RuntimeError("opened but no audio arrived")
            log.info(f"openwhispr: mic capture OK via {cap.label}")
            _diag(f"mic capture OK via {cap.label}")
            cap._first = got
            return cap
        except Exception as e:
            errors.append(f"{n}: {e}")
            _diag(f"capture backend {n} failed: {e}")
            log.warning(f"openwhispr: capture backend {n} failed: {e}")
            try: cap.stop()
            except Exception: pass
    raise RuntimeError("; ".join(errors) or "no capture backend")


# ═══════════════════════════════════════════════════════════════════
#  Shared engine plumbing: framing + energy VAD
# ═══════════════════════════════════════════════════════════════════
def _frame_db(frame):
    a = array("h"); a.frombytes(frame)
    if not a: return -120.0
    if sys.byteorder == "big": a.byteswap()
    rms = math.sqrt(sum(s * s for s in a) / len(a))
    return 20.0 * math.log10(rms / 32768.0 + 1e-9)


class _Vad:
    """Adaptive energy gate: speech = clearly above the recent noise floor."""
    def __init__(self):
        self.floor = collections.deque(maxlen=150)      # ~3 s of quiet frames
    def threshold(self):
        if len(self.floor) < 10: return -45.0
        s = sorted(self.floor)
        return max(-52.0, s[len(s) // 5] + 10.0)
    def is_speech(self, db):
        thr = self.threshold()
        sp = db > thr
        if not sp: self.floor.append(db)
        return sp


class _MicEngine(object):
    """Mixin: opens the mic + whisper-server, hands out 20 ms frames."""
    _instances = []
    def _ow_start(self):
        for o in list(_MicEngine._instances):           # one live engine of each kind
            if o is not self and type(o) is type(self) and o.isRunning(): o._stop_evt.set()
        _MicEngine._instances = [o for o in _MicEngine._instances if o.isRunning()] + [self]
    def _ow_open(self):
        self.status.emit("⏳ Opening mic…")
        try:
            cap = _open_capture(self.mic_index, stop_evt=self._stop_evt)
        except Exception as e:
            log.error(f"openwhispr: no microphone backend worked: {e}")
            raise RuntimeError("No mic - check Windows Privacy > Microphone")
        _GOOGLE[0] = False
        if not _local_files_ready() and _google_ok():
            # first run: don't make the user wait for the 142 MB download
            _GOOGLE[0] = True
            threading.Thread(target=_prefetch, daemon=True, name="ow_prefetch").start()
            _diag("local model not downloaded yet - using online STT meanwhile")
            self.status.emit("🎙 Ready (online STT while voice model downloads)")
            return cap
        self.status.emit("⏳ Starting voice engine…")
        try:
            _Server.ensure(status=self.status.emit)
        except Exception as e:
            log.error(f"openwhispr: voice engine start failed: {e}")
            _diag(f"voice engine start failed: {e}")
            if _google_ok():
                _GOOGLE[0] = True
                self.status.emit("🎙 Ready (online STT - offline engine unavailable)")
                return cap
            cap.stop()
            raise RuntimeError(f"Voice engine: {str(e)[:45]} (see {_SERVER_LOG.name})")
        return cap
    def _frames(self, cap):
        """Yield (frame_bytes, db) forever; also detects a muted/blocked mic."""
        buf = bytearray(getattr(cap, "_first", b""))
        quiet_since = time.time(); warned = False
        fbytes = FRAME_SAMPLES * 2
        while not self._stop_evt.is_set():
            data = cap.pump()
            if data: buf.extend(data)
            while len(buf) >= fbytes:
                fr = bytes(buf[:fbytes]); del buf[:fbytes]
                db = _frame_db(fr)
                if db > -90: quiet_since = time.time()
                elif not warned and time.time() - quiet_since > 6:
                    warned = True
                    self.status.emit("⚠ Mic silent — check Windows Privacy > Microphone")
                yield fr, db
            if not data: time.sleep(0.005)


# ═══════════════════════════════════════════════════════════════════
#  VoiceEngine - push to talk  (drop-in for the old class)
# ═══════════════════════════════════════════════════════════════════
class VoiceEngine(_MicEngine, QThread):
    heard  = pyqtSignal(str)
    status = pyqtSignal(str)

    def __init__(self, mic_index=-1):
        super().__init__()
        self.mic_index  = mic_index
        self._stop_evt  = threading.Event()
        self._recording = False
        self._stopper   = None
        self._ready_evt = threading.Event()
        self._last_empty = False

    # public API used by the JARVIS UI -------------------------------
    def stop(self):
        self._stop_evt.set(); self._recording = False

    def start_recording(self):
        self._recording = True
        log.info("VoiceEngine(OpenWhispr): recording ON")

    def stop_recording(self):
        self._recording = False
        log.info("VoiceEngine(OpenWhispr): recording OFF")

    # engine thread ---------------------------------------------------
    def run(self):
        self._ow_start()
        log.info(f"VoiceEngine(OpenWhispr) start - mic={self.mic_index}")
        cap = None
        try:
            cap = self._ow_open()
        except Exception as e:
            log.error(f"VoiceEngine(OpenWhispr) open failed: {e}")
            self.status.emit(f"⚠ Voice: {str(e)[:70]}")
            self._ready_evt.set(); return
        self.status.emit("🎙 Ready — hold Shift or Space to talk")
        self._ready_evt.set()

        vad = _Vad()
        preroll = collections.deque(maxlen=PREROLL_MS // FRAME_MS)
        buf = bytearray(); speech_frames = 0; silence_ms = 0
        peak_db = -120.0; had_speech = False; active = False
        latched = False            # auto-sent while the key is still down
        started = 0.0
        end_ms = int(_cfg("voice_silence_ms", 1500))
        MAX_S = 60
        try:
            for fr, db in self._frames(cap):
                rec = self._recording
                sp = vad.is_speech(db)
                if latched:                                  # wait for the UI to release
                    if not rec:
                        latched = False
                        if self._last_empty:
                            self.status.emit("⚠ Didn't catch that — hold Shift and try again")
                    preroll.append(fr); continue
                if rec and not active:                       # key pressed
                    active = True; started = time.time(); self._last_empty = False
                    buf = bytearray(b"".join(preroll)); speech_frames = 0
                    silence_ms = 0; peak_db = -120.0; had_speech = False
                    self.status.emit("🔴 Listening…")
                if not active:
                    preroll.append(fr); continue
                buf.extend(fr)
                peak_db = max(peak_db, db)
                if sp: speech_frames += 1; silence_ms = 0; had_speech = True
                else:  silence_ms += FRAME_MS
                released = not rec
                auto = had_speech and silence_ms >= end_ms
                if released or auto or time.time() - started > MAX_S:
                    pcm = bytes(buf); active = False; buf = bytearray()
                    if not released: latched = True          # UI calls stop_recording() after text
                    if (speech_frames >= 3 or peak_db > -45) and len(pcm) > FRAME_SAMPLES * 2 * 10:
                        threading.Thread(target=self._transcribe, args=(pcm,),
                                         daemon=True, name="ow_recog").start()
                    else:
                        log.info(f"openwhispr: no speech (peak {peak_db:.0f} dB)")
                        self._last_empty = True
                        self.status.emit("⚠ No speech heard — hold Shift and try again")
        except Exception:
            import traceback
            log.error(f"VoiceEngine(OpenWhispr) loop:\n{traceback.format_exc()}")
            self.status.emit("⚠ Voice error — see log")
        finally:
            try: cap.stop()
            except Exception: pass

    def _transcribe(self, pcm):
        text = ""
        try:
            if self._stop_evt.is_set(): return
            self.status.emit("🔍 Processing…")
            t0 = time.time()
            text = _clean_text(transcribe_any(pcm))
            log.info(f"openwhispr: {len(pcm) / 32000:.1f}s audio -> '{text[:60]}' in {time.time() - t0:.2f}s")
        except Exception as e:
            log.error(f"openwhispr transcribe: {e}")
            _diag(f"transcribe error: {e}")
            self.status.emit(f"⚠ Voice: {str(e)[:60]}")
            return
        finally:
            self._recording = False
        if self._stop_evt.is_set(): return
        if len(text) >= 2:
            self.heard.emit(text[0].upper() + text[1:])
            self.status.emit("🎙 Ready — hold Shift/Space to talk")
        else:
            self._last_empty = True
            self.status.emit("⚠ Didn't catch that — hold Shift and try again")


# ═══════════════════════════════════════════════════════════════════
#  LiveDictationEngine - words appear while you speak
# ═══════════════════════════════════════════════════════════════════
class LiveDictationEngine(_MicEngine, QThread):
    partial = pyqtSignal(str)
    final   = pyqtSignal(str)
    status  = pyqtSignal(str)

    def __init__(self, mic_index=-1):
        super().__init__()
        self.mic_index  = mic_index
        self._stop_evt  = threading.Event()
        self._ready_evt = threading.Event()
        self._jobs = queue.Queue()
        self._done = set()

    def stop(self):
        self._stop_evt.set()

    def set_muted(self, on):
        """Hold-to-mute: while muted every frame is dropped (nothing is captured)."""
        self._muted = bool(on)

    def _worker(self):
        while not self._stop_evt.is_set():
            try: kind, pid, pcm = self._jobs.get(timeout=0.2)
            except queue.Empty: continue
            if kind == "partial" and (pid in self._done or not self._jobs.empty()):
                continue                                   # stale / newer job waiting
            try:
                text = transcribe_any(pcm, partial=(kind == "partial"))
                if kind != "partial": text = _clean_text(text)
            except Exception as e:
                log.warning(f"dictation transcribe: {e}"); continue
            if self._stop_evt.is_set() or len(text) < 1: continue
            if kind == "partial":
                if pid not in self._done and re.search(r"\w", text): self.partial.emit(text)
            else:
                self._done.add(pid)
                if re.search(r"\w", text): self.final.emit(text)

    def run(self):
        self._ow_start()
        log.info(f"LiveDictationEngine(OpenWhispr) start - mic={self.mic_index}")
        cap = None
        try:
            cap = self._ow_open()
        except Exception as e:
            log.error(f"dictation open failed: {e}")
            self.status.emit(f"⚠ No mic: {str(e)[:60]}")
            self._ready_evt.set(); return
        self.status.emit(getattr(self, "READY_MSG", "🎙 Dictating — speak now"))
        self._ready_evt.set()
        threading.Thread(target=self._worker, daemon=True, name="ow_dict_worker").start()

        vad = _Vad()
        preroll = collections.deque(maxlen=PREROLL_MS // FRAME_MS)
        buf = bytearray(); in_phrase = False; silence_ms = 0
        pid = 0; last_partial = 0.0; phrase_t0 = 0.0
        END_MS, PARTIAL_EVERY, MAX_PHRASE_S = getattr(self, "END_MS", 700), 1.0, 25
        _partials = getattr(self, "PARTIALS", True)
        try:
            for fr, db in self._frames(cap):
                if getattr(self, "_muted", False):           # I'm talking: capture nothing
                    in_phrase = False; buf = bytearray(); silence_ms = 0; preroll.clear()
                    continue
                sp = vad.is_speech(db)
                if sp:
                    if not in_phrase:
                        in_phrase = True; phrase_t0 = last_partial = time.time()
                        buf = bytearray(b"".join(preroll)); pid += 1
                    buf.extend(fr); silence_ms = 0
                elif in_phrase:
                    buf.extend(fr); silence_ms += FRAME_MS
                else:
                    preroll.append(fr); continue
                now = time.time()
                if in_phrase and (silence_ms >= END_MS or now - phrase_t0 > MAX_PHRASE_S):
                    if len(buf) > FRAME_SAMPLES * 2 * 12:
                        self._jobs.put(("final", pid, bytes(buf)))
                    else:
                        self._done.add(pid)
                    in_phrase = False; buf = bytearray(); silence_ms = 0
                elif _partials and in_phrase and now - last_partial >= PARTIAL_EVERY and len(buf) > SAMPLE_RATE * 2 * 0.6:
                    last_partial = now
                    self._jobs.put(("partial", pid, bytes(buf)))
        except Exception:
            import traceback
            log.error(f"LiveDictationEngine(OpenWhispr) loop:\n{traceback.format_exc()}")
            self.status.emit("⚠ Dictation error — see log")
        finally:
            try: cap.stop()
            except Exception: pass
            log.info("LiveDictationEngine(OpenWhispr) clean exit")
            self.status.emit("")



# ═══════════════════════════════════════════════════════════════════
#  System audio (what the speakers play: YouTube, Teams, Zoom, Meet)
#  WASAPI loopback via pyaudiowpatch (installed by install.bat) -> Stereo Mix fallback.
#  The old code did `import pyaudio`, which has NO loopback devices.
# ═══════════════════════════════════════════════════════════════════
class _WPatchLoopback:
    label = "WASAPI loopback"
    def __init__(self): self.pa = None; self.stream = None; self.q = collections.deque(); self.conv = None
    @staticmethod
    def find():
        import pyaudiowpatch as pa
        p = pa.PyAudio()
        try:
            w = p.get_host_api_info_by_type(pa.paWASAPI)
            spk = p.get_device_info_by_index(w["defaultOutputDevice"])
            if spk.get("isLoopbackDevice"): return dict(spk)
            for lb in p.get_loopback_device_info_generator():
                if spk["name"] in lb["name"]: return dict(lb)
            for lb in p.get_loopback_device_info_generator(): return dict(lb)
        finally:
            p.terminate()
        raise RuntimeError("no WASAPI loopback device")
    def start(self):
        import pyaudiowpatch as pa
        d = self.find()
        self.pa = pa.PyAudio()
        ch = max(1, int(d["maxInputChannels"])); rate = int(d["defaultSampleRate"])
        self.conv = _Resampler(rate, ch, "i16")
        def cb(in_data, frames, t, status):
            self.q.append(in_data); return (None, pa.paContinue)
        self.stream = self.pa.open(format=pa.paInt16, channels=ch, rate=rate, input=True,
                                   input_device_index=int(d["index"]), frames_per_buffer=1024,
                                   stream_callback=cb)
        self.stream.start_stream()
        self.label = f"WASAPI loopback: {d['name']} @{rate}Hz"
        self.name = d["name"]
    def pump(self):
        out = []
        while self.q: out.append(self.q.popleft())
        time.sleep(0.01)
        return self.conv(b"".join(out)) if out else b""
    def stop(self):
        try:
            if self.stream: self.stream.stop_stream(); self.stream.close()
        except Exception: pass
        try:
            if self.pa: self.pa.terminate()
        except Exception: pass
        self.stream = self.pa = None


def _open_loopback(stop_evt=None):
    errors = []
    makers = [("wasapi-loopback", lambda: _WPatchLoopback()),
              ("stereo-mix", lambda: _QtCapture("stereo mix")),
              ("what-u-hear", lambda: _QtCapture("what u hear"))]
    for n, mk in makers:
        if stop_evt is not None and stop_evt.is_set(): break
        cap = None
        try:
            cap = mk(); cap.start()
            got = b""; t0 = time.time()
            # loopback delivers nothing while the PC is silent, so "opened" is enough
            while time.time() - t0 < 1.5 and not got:
                got = cap.pump(); time.sleep(0.02)
            cap._first = got
            _diag(f"system audio OK via {getattr(cap, 'label', n)}")
            return cap
        except Exception as e:
            errors.append(f"{n}: {e}"); _diag(f"system audio backend {n} failed: {e}")
            try: cap and cap.stop()
            except Exception: pass
    raise RuntimeError("; ".join(errors))


class AlwaysListenEngine(LiveDictationEngine):
    """Hands-free: mic stays open, every finished phrase -> `final` (no partials, shorter pause)."""
    END_MS = 400
    PARTIALS = False
    READY_MSG = "\U0001f442 Always listening"


class SystemAudioEngine(QThread):
    heard  = pyqtSignal(str)
    status = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._stop_evt = threading.Event(); self._ready_evt = threading.Event()
        self._recording = False; self._jobs = queue.Queue()

    def stop(self):          self._stop_evt.set()
    def start_capture(self): self._recording = True
    def stop_capture(self):  self._recording = False

    @staticmethod
    def find_loopback_device():
        """(index, name, rate) for the Tools-panel label; (None, None, None) if nothing usable."""
        try:
            d = _WPatchLoopback.find()
            return int(d["index"]), d["name"], int(d["defaultSampleRate"])
        except Exception as e:
            _diag(f"find_loopback_device: pyaudiowpatch: {e}")
        try:
            from PyQt6.QtMultimedia import QMediaDevices
            for d in QMediaDevices.audioInputs():
                if _is_loopback_name(d.description()): return 0, d.description(), 48000
        except Exception: pass
        return None, None, None

    def _worker(self):
        while not self._stop_evt.is_set():
            try: pcm = self._jobs.get(timeout=0.2)
            except queue.Empty: continue
            try:
                text = _clean_text(transcribe_any(pcm))
                if len(text) >= 2:
                    log.info(f"SystemAudio heard: {text[:60]}")
                    self.heard.emit(text[0].upper() + text[1:])
            except Exception as e:
                log.warning(f"system audio transcribe: {e}"); _diag(f"system audio transcribe: {e}")

    def run(self):
        self._ow_log("SystemAudioEngine(OpenWhispr) start")
        try:
            cap = _open_loopback(self._stop_evt)
        except Exception as e:
            self.status.emit("\u26a0 No loopback device \u2014 pip install pyaudiowpatch, or enable Stereo Mix")
            _diag(f"system audio: no backend: {e}")
            self._ready_evt.set(); return
        _GOOGLE[0] = False
        try:
            if not _local_files_ready() and _google_ok():
                _GOOGLE[0] = True
                threading.Thread(target=_prefetch, daemon=True, name="ow_prefetch").start()
            else:
                try: _Server.ensure()
                except Exception as e:
                    _diag(f"system audio: local engine unavailable: {e}")
                    if _google_ok(): _GOOGLE[0] = True
        except Exception: pass
        self.status.emit(f"\U0001f50a Listening to speakers: {getattr(cap, 'label', '')[:40]}")
        self._ready_evt.set()
        threading.Thread(target=self._worker, daemon=True, name="ow_sys_worker").start()
        vad = _Vad(); preroll = collections.deque(maxlen=PREROLL_MS // FRAME_MS)
        buf = bytearray(); in_phrase = False; silence_ms = 0; t0 = 0.0
        END_MS, MAX_S = 900, 30
        fbytes = FRAME_SAMPLES * 2; pend = bytearray(getattr(cap, "_first", b""))
        try:
            while not self._stop_evt.is_set():
                data = cap.pump()
                if data: pend.extend(data)
                elif not pend: time.sleep(0.005)
                while len(pend) >= fbytes:
                    fr = bytes(pend[:fbytes]); del pend[:fbytes]
                    sp = vad.is_speech(_frame_db(fr))
                    if sp:
                        if not in_phrase:
                            in_phrase = True; t0 = time.time(); buf = bytearray(b"".join(preroll))
                        buf.extend(fr); silence_ms = 0
                    elif in_phrase:
                        buf.extend(fr); silence_ms += FRAME_MS
                    else:
                        preroll.append(fr); continue
                    if in_phrase and (silence_ms >= END_MS or time.time() - t0 > MAX_S):
                        if len(buf) > SAMPLE_RATE * 2 * 0.6: self._jobs.put(bytes(buf))
                        in_phrase = False; buf = bytearray(); silence_ms = 0
        except Exception:
            import traceback
            log.error(f"SystemAudio loop:\n{traceback.format_exc()}")
            self.status.emit("\u26a0 System audio error \u2014 see log")
        finally:
            try: cap.stop()
            except Exception: pass
            self.status.emit("")

    def _ow_log(self, m):
        try: log.info(m)
        except Exception: pass
        _diag(m)


# ═══════════════════════════════════════════════════════════════════
#  Self-test:  python openwhispr_stt.py --selftest
# ═══════════════════════════════════════════════════════════════════
def _selftest():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    global log; log = logging.getLogger("selftest")
    from PyQt6.QtCore import QCoreApplication
    app = QCoreApplication.instance() or QCoreApplication(sys.argv)
    print("== 1. whisper-server binary / model")
    print("   binary:", _find_server_binary(download=True, status=print))
    print("   model :", _find_model(_model_name(), download=True, status=print))
    print("== 2. microphone (speak for 4 seconds)")
    cap = _open_capture(-1)
    print("   backend:", cap.label)
    pcm = bytearray(); t0 = time.time()
    while time.time() - t0 < 4:
        pcm.extend(cap.pump()); time.sleep(0.01)
    cap.stop()
    peak = max((_frame_db(bytes(pcm[i:i + 640])) for i in range(0, len(pcm) - 640, 640)), default=-120)
    print(f"   captured {len(pcm) / 32000:.1f}s, loudest frame {peak:.0f} dB",
          "(OK)" if peak > -60 else "(SILENT - check Windows microphone privacy / device)")
    print("== 3. transcription")
    _Server.ensure(status=print)
    print("   text:", repr(_Server.transcribe(bytes(pcm))))
    _Server.shutdown()


if __name__ == "__main__":
    if "--selftest" in sys.argv: _selftest()
    else: print(__doc__)
