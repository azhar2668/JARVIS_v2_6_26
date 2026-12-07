"""
JARVIS v2.5.2 — Production Build
Features: 6-AI race mode · PTT voice · teleprompter · stealth · resume/JD
New in v9.8: mic _cb race fixed with release-timestamp window (3s grace)
             · lower pause_threshold (0.3s) for faster PTT response
             · 🗂 cache browser button — search, preview, reuse, delete entries
             · 👁 eye rest overlay (20-20-20 rule, 20s countdown, configurable)
             · 🪑 posture reminder (configurable interval, status bar alert)
New in v9.7: 1000-entry LRU cache · quit confirmation · session_id mic fix
New in v9.6: live word-by-word voice dictation (Vosk, types into input box)
             · Ctrl+Shift+M hide/show real mouse cursor (manual toggle)
             · Ctrl+= / Ctrl+- live transparency adjustment
             · fixed PTT mic race condition · QThread crash-safety guards
             · safe ctypes Win32 call signatures
New in v9.5: Ctrl+Shift+Q hard kill · Page Up focus · ~ click-through toggle
             429 fallback chain · Whisper-style VAD · auto-start on boot
"""

import sys, os, json, re, threading, subprocess, platform, time, hashlib

# True when running as a bundled .exe (PyInstaller) rather than a .py file —
# several places below need to behave differently in that case, since
# there's no separate script file sitting next to the running program.
IS_FROZEN = getattr(sys, "frozen", False)

# ── Auto-reopen supervisor ───────────────────────────────────────
# Started normally, this process becomes a tiny supervisor that runs JARVIS
# as a child (`--child`) and relaunches it within ~0.5 s if it dies for any
# reason (native crash, kill, hang-kill). A deliberate quit (Quit button /
# Ctrl+Shift+Q → exit code 0) or "already running" (exit 0) stops it.
# Crash-loop guard: >6 crashes inside 60 s → give up so it can't spin forever.
# Disable with env JARVIS_NO_SUPERVISOR=1 or the --no-supervisor flag.
_QUIT_MARK = os.path.join(os.path.expanduser("~"), ".jarvis_quit_requested")
def _mark_quit():
    """Written just before a deliberate exit (Quit button / Ctrl+Shift+Q / already-running)."""
    try:
        with open(_QUIT_MARK, "w") as f: f.write(str(os.getpid()))
    except Exception: pass

def _supervise():
    import subprocess as _sp, time as _t
    try: os.remove(_QUIT_MARK)
    except Exception: pass
    sup_log = os.path.join(os.path.expanduser("~"), "jarvis_supervisor.log")
    def _slog(m):
        try:
            with open(sup_log, "a", encoding="utf-8") as f:
                f.write(f"{_t.strftime('%Y-%m-%d %H:%M:%S')} {m}\n")
        except Exception: pass
    if IS_FROZEN: base = [sys.executable]
    else:         base = [sys.executable, os.path.abspath(__file__)]
    extra = [a for a in sys.argv[1:] if a != "--child"]
    cmd = base + extra + ["--child"]
    flags = 0x08000000 if os.name == "nt" else 0          # CREATE_NO_WINDOW
    starts = []
    _slog(f"supervisor start pid={os.getpid()}")
    while True:
        now = _t.time()
        starts = [t for t in starts if now - t < 60] + [now]
        if len(starts) > 6:
            _slog("crash loop (>6 starts in 60s) — supervisor giving up"); return 1
        try:
            p = _sp.Popen(cmd, creationflags=flags)
            _slog(f"child started pid={p.pid}")
            code = p.wait()
        except Exception as e:
            _slog(f"supervisor error: {e}"); return 1
        if code == 0 and os.path.exists(_QUIT_MARK):
            try: os.remove(_QUIT_MARK)
            except Exception: pass
            _slog("child exited normally (quit) — supervisor done"); return 0
        if code == 0:
            _slog("child exited with code 0 but NO quit was requested — auto-closed unexpectedly, reopening")
            _t.sleep(0.5); continue
        _slog(f"child died code={code} (0x{code & 0xFFFFFFFF:08X}) — reopening")
        _t.sleep(0.5)

if (__name__ == "__main__" and "--child" not in sys.argv
        and "--no-supervisor" not in sys.argv
        and os.environ.get("JARVIS_NO_SUPERVISOR") != "1"):
    sys.exit(_supervise())

# Child process: don't let Windows pop its "has stopped working" dialog on a
# crash (it would keep the dead process alive and block the reopen).
if os.name == "nt":
    try:
        import ctypes as _ct
        _ct.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
    except Exception: pass
import traceback, logging, signal, struct, math, atexit
import urllib.request, urllib.parse
try:
    import psutil
    _HAS_PSUTIL = True
except ImportError:
    _HAS_PSUTIL = False
    class psutil:
        @staticmethod
        def process_iter(*a, **k): return []
        @staticmethod
        def pid_exists(p): return False
from pathlib import Path

VERSION      = "2.6.26"
VERSION_FILE = Path.home() / ".wupd_version.txt"

# ── Logging ────────────────────────────────────────────────────────
LOG_PATH = Path.home() / "jarvis_crash.log"
logging.basicConfig(
    filename=str(LOG_PATH), level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
console = logging.StreamHandler(); console.setLevel(logging.WARNING)
logging.getLogger().addHandler(console)
log = logging.getLogger("JARVIS")
log.info("=" * 60)
log.info(f"JARVIS v{VERSION} — PID {os.getpid()} — {platform.platform()}")
log.info("=" * 60)

def _global_except_hook(exc_type, exc_value, exc_tb):
    msg = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    log.critical(f"UNHANDLED:\n{msg}")
    try: (Path.home()/"jarvis_CRASH.txt").write_text(
        f"Crashed {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n{msg}")
    except Exception: pass
    sys.__excepthook__(exc_type, exc_value, exc_tb)
sys.excepthook = _global_except_hook

try:
    signal.signal(signal.SIGTERM, lambda s,f: (_mark_quit(), sys.exit(0)))
    signal.signal(signal.SIGINT,  lambda s,f: (_mark_quit(), sys.exit(0)))
except Exception: pass

_orig_run = threading.Thread.run
def _safe_run(self):
    try: _orig_run(self)
    except Exception: log.error(f"Thread '{self.name}':\n{traceback.format_exc()}")
threading.Thread.run = _safe_run

# Native-crash capture (pythonw has no console; an abort/access-violation
# otherwise leaves nothing behind). Look in %USERPROFILE%\jarvis_fault.txt
try:
    import faulthandler
    _FH = open(Path.home()/"jarvis_fault.txt", "a", buffering=1)
    faulthandler.enable(file=_FH, all_threads=True)
except Exception: pass

# Serialise ALL PortAudio init/terminate/open/close calls in the process.
# Crash log (jarvis_fault.txt) showed "access violation" inside
# PyAudio.__init__/terminate called from MicManager's device scan while the
# voice engine's stream was open. Every PyAudio() in the app now goes through
# this lock (acquire has a timeout so a wedged call can never freeze the app).
_PA_LOCK = threading.RLock()
_MIC_OPEN = [0]            # number of Microphone streams currently open
def _lock_wrap(fn):
    def w(*a, **k):
        if not _PA_LOCK.acquire(timeout=10):
            raise OSError("PortAudio busy (lock timeout)")
        try: return fn(*a, **k)
        finally: _PA_LOCK.release()
    w.__name__ = getattr(fn, "__name__", "w")
    return w
try:
    import pyaudio as _pa_mod
    _pa_mod.PyAudio.__init__  = _lock_wrap(_pa_mod.PyAudio.__init__)
    _pa_mod.PyAudio.terminate = _lock_wrap(_pa_mod.PyAudio.terminate)
    _pa_mod.PyAudio.open      = _lock_wrap(_pa_mod.PyAudio.open)
    _pa_mod.Stream.close      = _lock_wrap(_pa_mod.Stream.close)
except Exception: pass
try:
    import speech_recognition as _sr_patch
    _o_enter = _sr_patch.Microphone.__enter__
    _o_exit  = _sr_patch.Microphone.__exit__
    def _enter_locked(self):
        with _PA_LOCK:
            r = _o_enter(self)
            if getattr(self, "stream", None) is None:
                # some speech_recognition versions swallow the open error
                try: self.audio.terminate()
                except Exception: pass
                raise OSError("could not open audio device")
            self._jv_counted = True; _MIC_OPEN[0] += 1
            return r
    def _exit_locked(self, *a):
        with _PA_LOCK:
            if getattr(self, "_jv_counted", False):
                self._jv_counted = False; _MIC_OPEN[0] = max(0, _MIC_OPEN[0]-1)
            try: return _o_exit(self, *a)
            except AttributeError: return None   # stream was never opened
    _sr_patch.Microphone.__enter__ = _enter_locked
    _sr_patch.Microphone.__exit__  = _exit_locked
    _o_list = _sr_patch.Microphone.list_microphone_names
    _sr_patch.Microphone.list_microphone_names = staticmethod(_lock_wrap(_o_list))
except Exception: pass

# Destroying a QThread that is still running makes Qt abort the whole
# process (no traceback). Park running workers here until they finish.
_RETIRED_WORKERS = []
def _retire_workers(lst):
    for w in list(lst):
        try:
            if w.isRunning(): _RETIRED_WORKERS.append(w)
        except RuntimeError: pass
    lst.clear()
    keep = []
    for w in _RETIRED_WORKERS:
        try:
            if w.isRunning(): keep.append(w)
        except RuntimeError: pass
    _RETIRED_WORKERS[:] = keep

# ── Hang watchdog ────────────────────────────────────────────────
# "Loading" cursor then the app vanishes = the GUI thread was blocked.
# A heartbeat QTimer updates _HB every 400 ms; if it stalls >4 s this thread
# writes every thread's stack to jarvis_crash.log AND jarvis_fault.txt, so we
# can see exactly which call is blocking.
_HB = [time.time()]
_LAST_STEP = ["startup"]
def _step(name):
    _LAST_STEP[0] = name
    try: log.info(f"step: {name}")
    except Exception: pass

def _watchdog():
    hung = False
    while True:
        time.sleep(1.0)
        stalled = time.time() - _HB[0]
        if stalled > 4.0 and not hung:
            hung = True
            try:
                frames = sys._current_frames()
                names = {t.ident: t.name for t in threading.enumerate()}
                out = [f"HANG: GUI thread stalled {stalled:.1f}s — last step: {_LAST_STEP[0]}"]
                for tid, fr in frames.items():
                    out.append(f"--- thread {names.get(tid, tid)} ---")
                    out.append("".join(traceback.format_stack(fr)))
                log.error("\n".join(out))
                try:
                    _FH.write("\n".join(out) + "\n"); _FH.flush()
                except Exception: pass
            except Exception: pass
        elif stalled < 1.5 and hung:
            hung = False
            log.info("GUI thread recovered after hang")

def _on_exit_marker():
    try: log.info(f"PROCESS EXIT (atexit) — last step: {_LAST_STEP[0]}")
    except Exception: pass
atexit.register(_on_exit_marker)

from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QScrollArea, QFrame, QSystemTrayIcon,
    QMenu, QDialog, QSlider, QMessageBox, QComboBox, QTabWidget,
    QTextEdit, QFileDialog, QListWidget, QListWidgetItem,
    QCheckBox, QGroupBox, QSizePolicy
)
from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal, QPoint, QEvent
from PyQt6.QtGui import QColor, QPalette, QIcon, QPixmap, QAction, QImage

# Thread-safe callback: post any callable to the Qt main thread
class _CallbackEvent(QEvent):
    _TYPE = QEvent.Type(QEvent.registerEventType())
    def __init__(self, fn): super().__init__(_CallbackEvent._TYPE); self.fn = fn


class AutoUpdater(QThread):
    """
    Checks GitHub/GitLab for new versions every startup.
    Downloads + validates + replaces jarvis_v9.py then restarts.
    Completely silent — user sees nothing unless update found.

    Supports:
    - GitHub: set GITHUB_REPO = "user/repo"
    - Direct URL: set UPDATE_URL = "https://your-server.com/jarvis_v9.py"
    - GitLab: set GITLAB_REPO = "user/repo" and GITLAB_TOKEN if private

    To push update: git push → all running JARVIS instances update within 60s.
    """
    update_found   = pyqtSignal(str)   # new version sha
    update_applied = pyqtSignal(str)   # new version sha after restart

    # Override these for custom update sources
    UPDATE_URL    = ""    # direct URL to raw jarvis_v9.py (overrides GitHub)
    GITLAB_REPO   = ""    # "user/repo" for GitLab
    GITLAB_TOKEN  = ""    # personal access token for private GitLab repos

    def run(self):
        if not GITHUB_REPO and not self.UPDATE_URL and not self.GITLAB_REPO:
            return
        if IS_FROZEN:
            # This update mechanism downloads jarvis_v9.py source and writes
            # it over sys.argv[0] — safe for a .py file, but sys.argv[0] in
            # a bundled .exe IS the compiled binary itself. Overwriting it
            # with Python source would corrupt the program, not update it.
            log.info("AutoUpdater: disabled for bundled .exe builds")
            return
        try:
            import ssl
            ssl_ctx = ssl.create_default_context()
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode    = ssl.CERT_NONE

            def _get(url, headers=None):
                req = urllib.request.Request(url,
                    headers={**(headers or {}), "User-Agent":"JARVIS-Updater/1.0"})
                with urllib.request.urlopen(req, timeout=10, context=ssl_ctx) as r:
                    return r.read()

            # ── Determine raw file URL ─────────────────────────────
            raw_url = self.UPDATE_URL
            latest_sha = ""

            if not raw_url and self.GITLAB_REPO:
                proj = urllib.parse.quote(self.GITLAB_REPO, safe="")
                api  = f"https://gitlab.com/api/v4/projects/{proj}/repository/files/jarvis_v9.py/raw?ref=main"
                hdrs = {}
                if self.GITLAB_TOKEN:
                    hdrs["PRIVATE-TOKEN"] = self.GITLAB_TOKEN
                raw_url = api
                latest_sha = self.GITLAB_REPO + ":main"

            if not raw_url and GITHUB_REPO:
                # Get latest commit SHA from GitHub API
                api_url = f"https://api.github.com/repos/{GITHUB_REPO}/commits/{GITHUB_BRANCH}"
                try:
                    data = json.loads(_get(api_url,
                        {"Accept":"application/vnd.github.v3+json"}))
                    latest_sha = data.get("sha","")[:12]
                except Exception:
                    latest_sha = ""
                raw_url = (f"https://raw.githubusercontent.com/"
                           f"{GITHUB_REPO}/{GITHUB_BRANCH}/jarvis_v9.py")

            if not raw_url:
                return

            # ── Check if already up to date ────────────────────────
            current = VERSION_FILE.read_text().strip() if VERSION_FILE.exists() else ""
            if latest_sha and current == latest_sha:
                log.info(f"AutoUpdater: up to date ({latest_sha})")
                return

            # ── Download new version ───────────────────────────────
            log.info(f"AutoUpdater: checking {raw_url}")
            try:
                new_code = _get(raw_url)
            except Exception as e:
                log.info(f"AutoUpdater: download failed ({e})")
                return

            if len(new_code) < 5000:
                log.warning("AutoUpdater: download too small — skipping")
                return

            # ── Validate syntax ────────────────────────────────────
            import py_compile, tempfile
            tmp = Path(tempfile.mktemp(suffix=".py"))
            tmp.write_bytes(new_code)
            try:
                py_compile.compile(str(tmp), doraise=True)
            except py_compile.PyCompileError as e:
                log.error(f"AutoUpdater: syntax error in download — {e}")
                tmp.unlink(missing_ok=True)
                return

            # ── Compare with current file ──────────────────────────
            this_script = Path(os.path.abspath(sys.argv[0]))
            if this_script.exists():
                current_code = this_script.read_bytes()
                if current_code == new_code:
                    # Same content — just update version stamp
                    if latest_sha: VERSION_FILE.write_text(latest_sha)
                    tmp.unlink(missing_ok=True)
                    return

            # ── Apply update ───────────────────────────────────────
            import shutil
            backup = this_script.with_suffix(".py.bak")
            try:
                if this_script.exists():
                    shutil.copy2(str(this_script), str(backup))
                tmp.replace(this_script)
                if latest_sha:
                    VERSION_FILE.write_text(latest_sha)
                log.info(f"AutoUpdater: updated to {latest_sha} — restarting")
                self.update_found.emit(latest_sha or "new version")
            except Exception as e:
                log.error(f"AutoUpdater: replace failed — {e}")
                tmp.unlink(missing_ok=True)

        except urllib.error.URLError:
            log.debug("AutoUpdater: no internet — skipping")
        except Exception:
            log.warning(f"AutoUpdater:\n{traceback.format_exc()}")

# ── Constants ──────────────────────────────────────────────────────
APP_NAME    = "Windows Update"
CONFIG_PATH  = Path.home() / ".wupd_cfg.json"
CACHE_PATH   = Path.home() / ".wupd_cache.json"
KB_PATH      = Path.home() / ".wupd_kb.json"
CACHE_TTL    = 30 * 24 * 3600

# ── GitHub Auto-Update ─────────────────────────────────────────────
# Set your GitHub repo here: "username/reponame"
# JARVIS checks for updates silently on every startup.
# Push jarvis_v9.py to your repo → all running instances auto-update.
GITHUB_REPO   = ""   # disabled — was silently overwriting local fixes with the
                      # old code on AzharLatitude/JARVIS on every restart.
                      # Push this fixed jarvis_v9.py to that repo first, THEN
                      # set this back to "AzharLatitude/JARVIS" if auto-update
                      # from GitHub is wanted again.
GITHUB_BRANCH = "main"

PROVIDERS = {
    "gemini":     {"name":"Google Gemini",
                   "hint":"Free — aistudio.google.com → Get API Key → Copy key starting with AIzaSy...",
                   "url":"https://generativelanguage.googleapis.com/v1beta/models/",
                   "model":"gemini-flash-latest",
                   "signup":"https://aistudio.google.com/app/apikey"},
    "claude":     {"name":"Anthropic Claude",
                   "hint":"platform.claude.com → API Keys → Create Key, scoped to a Workspace (not Organization) (sk-ant-...)",
                   "url":"https://api.anthropic.com/v1/messages",
                   "model":"claude-haiku-4-5",
                   "signup":"https://platform.claude.com/settings/keys"},
    "groq":       {"name":"Groq (Fastest)",
                   "hint":"FREE — console.groq.com → API Keys → Create (gsk_...)",
                   "url":"https://api.groq.com/openai/v1/chat/completions",
                   "model":"openai/gpt-oss-120b",
                   "signup":"https://console.groq.com/keys"},
    "openrouter": {"name":"OpenRouter",
                   "hint":"Free models — openrouter.ai → Keys → Create (sk-or-v1-...). "
                          "Also turn on 'free endpoints' at openrouter.ai/settings/privacy",
                   "url":"https://openrouter.ai/api/v1/chat/completions",
                   "model":"openrouter/free",
                   "signup":"https://openrouter.ai/keys"},
    "cohere":     {"name":"Cohere",
                   "hint":"Free trial — dashboard.cohere.com → API Keys (cohere_...)",
                   "url":"https://api.cohere.com/v2/chat",
                   "model":"command-a-03-2025",
                   "signup":"https://dashboard.cohere.com/api-keys"},
    "together":   {"name":"Together AI",
                   "hint":"api.together.ai → Settings → API Keys (needs a small deposit) (key_...)",
                   "url":"https://api.together.ai/v1/chat/completions",
                   "model":"meta-llama/Llama-3.3-70B-Instruct-Turbo",
                   "signup":"https://api.together.ai/settings/api-keys"},
    "deepseek":   {"name":"DeepSeek",
                   "hint":"platform.deepseek.com → API Keys — add $1 credit (sk-...)",
                   "url":"https://api.deepseek.com/chat/completions",
                   "model":"deepseek-v4-flash",
                   "signup":"https://platform.deepseek.com/api_keys"},
    "qwen":       {"name":"Qwen (Alibaba)",
                   "hint":"Free — dashscope.aliyuncs.com → API Keys (sk-...)",
                   "url":"https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions",
                   "model":"qwen-flash",
                   "signup":"https://dashscope.aliyuncs.com"},
    "agentica":   {"name":"Agentica AI",
                   "hint":"Free — agentica.io → Sign up → API Keys (sk-...)",
                   "url":"https://api.agentica.io/v1/chat/completions",
                   "model":"deepseek-ai/DeepSeek-V3",
                   "signup":"https://agentica.io",
                   "models":[
                       "deepseek-ai/DeepSeek-V3",
                       "deepseek-ai/DeepSeek-R1",
                       "Qwen/Qwen2.5-72B-Instruct",
                       "meta-llama/Llama-3.3-70B-Instruct",
                       "meta-llama/Llama-3.1-8B-Instruct",
                   ]},
    "ollama":     {"name":"Ollama (Local — no key, no internet)",
                   "hint":"Install Ollama from ollama.com, then run: ollama pull llama3.2 — "
                          "no API key needed, just type anything (e.g. 'local') below and Save",
                   "url":"http://localhost:11434/v1/chat/completions",
                   "model":"llama3.2",
                   "signup":"https://ollama.com/download"},
}

# Free fallback endpoints (no key needed) — used when every saved key fails.
# See call_free_fallback() below for how these are actually used.
FREE_FALLBACKS = [
    {"provider": "openrouter", "key": "", "model": "openrouter/free",
     "url": "https://openrouter.ai/api/v1/chat/completions", "auth": ""},
    {"provider": "hf", "key": "",
     "url": "https://api-inference.huggingface.co/models/mistralai/Mistral-7B-Instruct-v0.3",
     "model": "mistralai/Mistral-7B-Instruct-v0.3", "auth": ""},
]

# ── Default API keys — only used when the user has not set their own ──
# Keys from user Settings always take priority over these.
_DEFAULT_KEYS = {
    "gemini": "", "claude": "", "groq": "", "openrouter": "", "cohere": "",
    "together": "", "deepseek": "", "qwen": "", "agentica": "", "ollama": "local",
}

# ── Hardcoded resume — used as default "about_me"/"resume" so the AI can
# answer experience/skill/project questions even before the user fills in
# Settings → About Me / Resume. User edits in Settings always override this.
_DEFAULT_RESUME = """MAHAMAD AJHARUDDIN I. MULLA — DevOps Engineer | AWS, Kubernetes, Docker, Terraform, Jenkins, GitHub Actions, CI/CD
Ankalagi, Karnataka, India | +91 9880019951 | MahamadAjharuddin@gmail.com

SUMMARY
DevOps Engineer with 5+ years of experience building CI/CD pipelines, automating AWS infrastructure, and operating Kubernetes workloads for enterprise and SaaS platforms. Currently engineering secure, cloud-native infrastructure for the KinetixSphere recruitment platform using AWS, Kubernetes, Docker, and GitHub Actions. Proven track record in Infrastructure as Code (Terraform, Ansible), Jenkins pipeline design, observability (Prometheus, Grafana, ELK), high-availability Linux environments, incident and change management, and zero-downtime deployments. Strong in Bash and Python scripting.

TECHNICAL SKILLS
CI/CD: Jenkins, GitHub Actions, GitLab CI/CD, Git, GitHub, Release Automation, NSIS (zero-downtime update deployment)
Cloud: AWS (EC2, S3, IAM, VPC, Lambda, CloudFront, Route 53, CloudWatch)
Containers: Docker, Kubernetes, Helm, ArgoCD (GitOps), Container Orchestration, Microservices
IaC / Configuration: Terraform, Ansible, Infrastructure as Code (IaC)
Security: DevSecOps practices, TLS, RBAC, AWS IAM (least privilege), VPC network security
Observability: Prometheus, Grafana, ELK Stack, AWS CloudWatch, Centralized Logging, Monitoring & Alerting
Scripting / OS: Bash, Python, PowerShell, Java (J2EE), Linux (RHEL, Ubuntu), Windows Server
ITSM / Process: ServiceNow ITSM (Incident, Change), Jira, Agile/Scrum

PROFESSIONAL EXPERIENCE

DevOps Engineer, ITDaga Consulting Pvt. Ltd. — Jul 2024 – Present

KinetixSphere Project: Distributed Cloud-Native Recruitment Platform & Sync Infrastructure (Aug 2026 – Present)
- Architect and manage secure AWS infrastructure (S3, VPC, IAM) for a distributed, cloud-native recruitment platform, enforcing least-privilege access and network isolation.
- Orchestrate containerized microservices with Docker and Kubernetes, standardizing deployments and enabling scalable, repeatable releases across environments.
- Build GitHub Actions CI/CD pipelines that automate build, test, and release workflows for cloud services and desktop clients.
- Engineer NSIS-based edge deployment with zero-downtime updates, delivering seamless client upgrades without service interruption.
- Design asynchronous data ingestion pipelines that sync distributed edge clients with the cloud backend, improving data reliability and fault tolerance.
- Implement TLS encryption and role-based access control (RBAC) across services and APIs to safeguard sensitive platform data.

ServiceNow Project: DevOps & Infrastructure Automation (Jan 2025 – Jul 2026)
- Automated AWS provisioning and configuration with Terraform and Ansible, delivering consistent development and production environments.
- Built and maintained CI/CD pipelines, partnering with developers to shorten release cycles and reduce deployment errors.
- Integrated ServiceNow ITSM modules (incident, change) to streamline incident management, change tracking, and workflow automation.
- Monitored infrastructure and application performance with Prometheus and Grafana, optimizing resource utilization and minimizing downtime.
- Maintained secure, highly available Linux servers per internal policy; mentored engineers and led DevOps knowledge-sharing sessions.

Leadzup, Lead-Generation SaaS Platform: DevOps Engineer (Jul 2024 – Jan 2025)
- Designed and owned the end-to-end Jenkins CI/CD pipeline from scratch, automating build, test, and deployment stages to enable frequent, reliable releases.
- Provisioned and managed AWS EC2 (application hosting) and S3 (storage, artifacts) across development and production environments.
- Containerized application services with Docker to standardize environments and remove environment-related deployment failures.
- Managed Git/GitHub branching workflows with webhooks that trigger automated Jenkins builds on every merge.
- Wrote Linux shell scripts to automate deployment, server configuration, and log management, reducing manual deployment effort.
- Troubleshot build and deployment failures with developers, improving release turnaround during the product's early growth phase.

Cloud & DevOps Engineer, Tata Consultancy Services — Jul 2021 – Jul 2024
Client: Refinitiv / LSEG, Microsoft Dynamics Platform (DevOps Responsibilities)
- Built CI/CD pipelines for large-scale enterprise applications, enabling reliable, automated deployments and faster delivery.
- Administered AWS environments (EC2, S3, IAM, VPC), optimizing for security, scalability, and cost efficiency.
- Containerized microservices with Docker and deployed them on Kubernetes for scalable, repeatable releases.
- Automated the cloud infrastructure lifecycle with Terraform (Infrastructure as Code), standardizing environments and eliminating manual setup.
- Implemented centralized logging and monitoring with CloudWatch and ELK, adding alerts and dashboards for proactive issue detection.
- Delivered infrastructure stories and tasks in Agile sprints; contributed to sprint planning and backlog grooming.

Senior Service Engineer, Shruti Services — Dec 2018 – Jan 2021
- Managed on-premise IT infrastructure and supported enterprise client transitions to cloud-based solutions.
- Automated system monitoring, log collection, and routine maintenance with Bash and PowerShell scripts.
- Deployed and configured applications on physical and virtual servers, reducing manual setup time.

Earlier IT Support Roles
- Senior Technical Service Associate, Concentrix India Services Ltd. (May 2017 – Oct 2018): Lenovo technical support and troubleshooting.
- Desktop Support Engineer, Global IT Solution (May 2015 – May 2017): IT helpdesk support for business-critical systems.

EDUCATION
Bachelor of Computer Applications (BCA), PES&T's BIMS Degree College, Belagavi (Rani Channamma University), 2015

ACADEMIC PROJECT
Anti-Phishing Framework for Banking Based on Visual Cryptography (2015) — BCA Final Year Project | Java, J2EE, Visual Cryptography
- Developed an anti-phishing framework for online banking that applies visual cryptography to strengthen login authentication and protect users against phishing attacks.
- Designed a banking captcha system that combines two captchas to verify users at login, adding a second layer of security to the authentication flow.
- Built the web application on the Java J2EE platform, implementing the secure login workflow end to end.

CERTIFICATIONS
CompTIA A+ (Hardware), CompTIA Network+ (Networking), Cisco CCNA, Microsoft MCSA — Rooman Technologies Pvt. Ltd., Belagavi, 2015"""

# ── Pre-built Q&A pairs from resume — instant ⚡ cache hits, no AI call ──
# Keys are canonical phrasing; cache_get() fuzzy-matches close variants via
# _similar_key(), so differently-worded interviewer questions still hit.
# NOTE: multiple phrasings of the SAME question are included deliberately
# (e.g. "tell me about yourself" / "walk me through your background" /
# "introduce yourself") so a repeated question later in an interview, asked
# with slightly different wording, still returns a consistent, first-person
# answer sourced from this one resume — not a re-generated, possibly
# inconsistent AI answer each time.
_RESUME_QA = {
    "tell me about yourself": "I'm Mahamad Ajharuddin Mulla, a DevOps Engineer with 5+ years of experience building CI/CD pipelines, automating AWS infrastructure, and operating Kubernetes workloads. I currently work at ITDaga Consulting, where I'm engineering secure, cloud-native infrastructure for the KinetixSphere recruitment platform using AWS, Kubernetes, Docker, and GitHub Actions. Before that, I spent 3 years at Tata Consultancy Services on the Refinitiv/LSEG Microsoft Dynamics platform, and I built a CI/CD pipeline from scratch for a lead-generation SaaS product called Leadzup. I'm strong in Terraform, Ansible, Jenkins, and the Prometheus/Grafana/ELK observability stack, with Bash and Python scripting.",
    "walk me through your background": "I'm Mahamad Ajharuddin Mulla, a DevOps Engineer with 5+ years of experience building CI/CD pipelines, automating AWS infrastructure, and operating Kubernetes workloads. I currently work at ITDaga Consulting, where I'm engineering secure, cloud-native infrastructure for the KinetixSphere recruitment platform using AWS, Kubernetes, Docker, and GitHub Actions. Before that, I spent 3 years at Tata Consultancy Services on the Refinitiv/LSEG Microsoft Dynamics platform, and I built a CI/CD pipeline from scratch for a lead-generation SaaS product called Leadzup.",
    "introduce yourself": "I'm Mahamad Ajharuddin Mulla, DevOps Engineer with 5+ years of experience in CI/CD, AWS cloud infrastructure, and Kubernetes. Currently at ITDaga Consulting building secure cloud-native infrastructure for a recruitment platform called KinetixSphere. Previously at Tata Consultancy Services for 3 years on the Refinitiv/LSEG account.",
    "self introduction": "I'm Mahamad Ajharuddin Mulla, DevOps Engineer with 5+ years of experience in CI/CD, cloud infrastructure, and automation. Currently at ITDaga Consulting, previously at TCS for 3 years. I specialize in Jenkins, GitHub Actions, AWS, Docker, Kubernetes, Terraform, Ansible, and Prometheus/Grafana/ELK monitoring.",
    "what is your experience": "I have 5+ years of DevOps engineering experience. I started with on-premise IT infrastructure and cloud transition support at Shruti Services, then moved to Tata Consultancy Services for 3 years working on the Refinitiv/LSEG Microsoft Dynamics platform, and I've been at ITDaga Consulting since July 2024, where I've worked across three projects: Leadzup, ServiceNow, and currently KinetixSphere.",
    "how many years of experience do you have": "I have 5+ years of experience, with the last several years focused specifically on DevOps engineering — CI/CD pipelines, AWS infrastructure, and Kubernetes.",
    "current company": "I currently work at ITDaga Consulting Pvt. Ltd. as a DevOps Engineer, since July 2024. My current project is KinetixSphere, a distributed cloud-native recruitment platform, which I've been on since August 2026.",
    "what are you working on currently": "I'm currently engineering secure AWS infrastructure for KinetixSphere, a distributed cloud-native recruitment platform, at ITDaga Consulting. I architect the S3/VPC/IAM setup with least-privilege access, orchestrate containerized microservices with Docker and Kubernetes, build GitHub Actions CI/CD pipelines for both cloud services and desktop clients, and engineer NSIS-based zero-downtime edge deployments.",
    "previous company": "Before ITDaga, I worked at Tata Consultancy Services for 3 years, from July 2021 to July 2024, as a Cloud & DevOps Engineer on the Refinitiv/LSEG account, supporting the Microsoft Dynamics platform.",
    "what technologies do you use": "My core stack is Jenkins, GitHub Actions, and GitLab CI/CD for pipelines; AWS (EC2, S3, IAM, VPC, Lambda, CloudFront, Route 53, CloudWatch) for cloud; Docker, Kubernetes, Helm, and ArgoCD for containers and GitOps; Terraform and Ansible for infrastructure as code; Prometheus, Grafana, and ELK Stack for observability; and Bash, Python, and PowerShell for scripting.",
    "ci cd experience": "I've built CI/CD pipelines across every role. At ITDaga, I built GitHub Actions pipelines for KinetixSphere's cloud services and desktop clients, and earlier designed and owned the entire Jenkins CI/CD pipeline from scratch for Leadzup, a lead-generation SaaS product. At TCS, I built CI/CD pipelines for large-scale enterprise applications on the Refinitiv/LSEG platform.",
    "github actions experience": "At ITDaga, I build GitHub Actions CI/CD pipelines for KinetixSphere that automate build, test, and release workflows across both cloud services and desktop clients — including an NSIS-based zero-downtime edge deployment pipeline for seamless client upgrades.",
    "cloud experience": "I have hands-on AWS experience across EC2, S3, IAM, VPC, Lambda, CloudFront, Route 53, and CloudWatch. At KinetixSphere I architect secure AWS infrastructure enforcing least-privilege IAM and network isolation; at TCS I administered AWS environments for a large enterprise platform; and at Leadzup I provisioned EC2 and S3 for a SaaS product's dev and production environments.",
    "terraform experience": "I use Terraform for Infrastructure as Code, primarily on the ServiceNow project at ITDaga, where I automated AWS provisioning and configuration with Terraform and Ansible together to deliver consistent development and production environments. At TCS, I automated the full cloud infrastructure lifecycle with Terraform.",
    "ansible experience": "I pair Ansible with Terraform for infrastructure automation and configuration management — on the ServiceNow project at ITDaga, I used both together to automate AWS provisioning and configuration, delivering consistent environments across dev and production.",
    "kubernetes experience": "I orchestrate containerized microservices with Kubernetes on the KinetixSphere platform at ITDaga, standardizing deployments for scalable, repeatable releases. At TCS, I containerized microservices with Docker and deployed them on Kubernetes for the Refinitiv/LSEG platform.",
    "docker experience": "I containerize microservices with Docker across my recent roles — standardizing deployments on KinetixSphere, at TCS for the Refinitiv/LSEG platform, and earlier at Leadzup, where Docker removed environment-related deployment failures for the SaaS product.",
    "argocd experience": "I use ArgoCD for GitOps-based deployment as part of my container orchestration toolkit on the KinetixSphere platform, alongside Docker, Kubernetes, and Helm.",
    "jenkins experience": "I designed and owned the end-to-end Jenkins CI/CD pipeline from scratch for Leadzup, automating build, test, and deployment stages to enable frequent, reliable releases. I also built and maintained Jenkins pipelines at ITDaga's ServiceNow project and at TCS for large-scale enterprise applications.",
    "git experience": "I manage Git/GitHub branching workflows, including setting up webhooks that trigger automated Jenkins builds on every merge, which I did for the Leadzup project.",
    "monitoring experience": "I monitor infrastructure and application performance with Prometheus and Grafana on the ServiceNow project at ITDaga, optimizing resource utilization and minimizing downtime. At TCS, I implemented centralized logging and monitoring with CloudWatch and ELK Stack, adding alerts and dashboards for proactive issue detection.",
    "linux experience": "I maintain secure, highly available Linux servers (RHEL, Ubuntu) per internal policy on the ServiceNow project, and I've written Linux shell scripts to automate deployment, server configuration, and log management, including for Leadzup's early growth phase.",
    "security practices": "I implement DevSecOps practices including TLS encryption and role-based access control (RBAC) across services and APIs on the KinetixSphere platform, and I enforce least-privilege AWS IAM access and VPC network isolation when architecting cloud infrastructure.",
    "incident management": "I integrate ServiceNow ITSM modules for incident and change management on the ServiceNow project at ITDaga, streamlining incident tracking and workflow automation. I also use Prometheus and Grafana for proactive monitoring to catch issues before they escalate.",
    "team lead experience": "I mentor engineers and lead DevOps knowledge-sharing sessions on the ServiceNow project at ITDaga, in addition to my day-to-day infrastructure automation work.",
    "describe a project you worked on": "A good example is KinetixSphere, a distributed cloud-native recruitment platform I'm currently building infrastructure for at ITDaga. I architect secure AWS infrastructure (S3, VPC, IAM) with least-privilege access, orchestrate containerized microservices with Docker and Kubernetes, build GitHub Actions CI/CD pipelines for both cloud services and desktop clients, and engineered an NSIS-based edge deployment system that delivers zero-downtime updates to desktop clients while syncing data asynchronously between distributed edge clients and the cloud backend.",
    "tell me about a challenging project": "KinetixSphere was particularly challenging because it's a distributed, cloud-native platform with both cloud services and desktop clients that need to stay in sync. I had to design asynchronous data ingestion pipelines to sync distributed edge clients with the cloud backend reliably, and engineer an NSIS-based deployment system so desktop client upgrades happen with zero downtime and no service interruption.",
    "what is nsis": "NSIS is the tool I used to engineer zero-downtime edge deployment for the KinetixSphere desktop clients — it lets me deliver seamless client upgrades without interrupting the service, which was important since KinetixSphere has distributed edge clients that need to stay in sync with the cloud backend.",
    "what is kinetixsphere": "KinetixSphere is a distributed, cloud-native recruitment platform I'm currently building infrastructure for at ITDaga Consulting, since August 2026. I architect its AWS infrastructure, orchestrate its containerized microservices with Docker and Kubernetes, build its GitHub Actions CI/CD pipelines, and engineer zero-downtime deployment for its desktop clients using NSIS.",
    "what is leadzup": "Leadzup is a lead-generation SaaS platform I worked on at ITDaga Consulting from July 2024 to January 2025. I designed and owned the entire Jenkins CI/CD pipeline from scratch, provisioned AWS EC2 and S3 for its environments, containerized its application services with Docker, and set up Git/GitHub webhook-triggered automated builds.",
    "what certifications do you have": "I hold CompTIA A+ (Hardware), CompTIA Network+ (Networking), Cisco CCNA, and Microsoft MCSA, all from Rooman Technologies Pvt. Ltd. in Belagavi, 2015.",
    "what is ccna": "CCNA is the Cisco Certified Networking Associate certification, covering networking fundamentals, IP connectivity, and security. I earned mine from Rooman Technologies, Belagavi in 2015.",
    "what is mcsa": "MCSA is the Microsoft Certified Solutions Associate certification, covering Windows Server administration. I earned mine from Rooman Technologies, Belagavi in 2015.",
    "education background": "I completed my Bachelor of Computer Applications (BCA) from PES&T's BIMS Degree College, Belagavi, affiliated with Rani Channamma University, in 2015.",
    "academic project": "My final year BCA project was an Anti-Phishing Framework for Banking Based on Visual Cryptography, built with Java, J2EE, and Visual Cryptography. I designed a banking captcha system combining two captchas to verify users at login as a second layer of security, and built the full web application and secure login workflow on the Java J2EE platform.",
    "why devops": "I'm driven by automation and reliability — building CI/CD pipelines, automating AWS infrastructure, and improving system reliability through Infrastructure as Code is what I've focused my career on for over 5 years, and I've consistently delivered measurable improvements in release cycles and deployment reliability across every role.",
    "strengths": "My key strengths are CI/CD pipeline engineering (Jenkins, GitHub Actions, GitLab CI/CD), AWS cloud infrastructure, container orchestration with Docker/Kubernetes/Helm/ArgoCD, Infrastructure as Code with Terraform and Ansible, and observability with Prometheus, Grafana, and ELK Stack.",
    "contact information": "You can reach me at MahamadAjharuddin@gmail.com or +91 9880019951. I'm based in Ankalagi, Karnataka, India.",
    "why should we hire you": "I bring 5+ years of hands-on DevOps experience across the full toolchain — from Jenkins and GitHub Actions CI/CD to AWS infrastructure, Kubernetes orchestration, and Terraform/Ansible automation. I'm currently architecting secure, cloud-native infrastructure for a distributed recruitment platform, and I've consistently delivered measurable improvements in deployment reliability and release speed across enterprise clients like TCS's Refinitiv/LSEG engagement and SaaS products like Leadzup.",
    "notice period": "My notice period depends on my current engagement terms — I'm generally able to transition within a standard notice period, and I can confirm the exact duration.",
    "salary expectation": "I'm looking for a role that reflects my 5+ years of DevOps experience — I'm open to discussing compensation based on the role's scope and responsibilities.",
}

# ── General DevOps interview Q&A bank (tool/concept questions, not resume-specific) ──
_DEVOPS_QA = {
    "what is devops": "DevOps is a set of practices combining software development (Dev) and IT operations (Ops) to shorten the development lifecycle and deliver high-quality software continuously. It emphasizes automation, CI/CD, infrastructure as code, monitoring, and collaboration between dev and ops teams.",
    "what is ci cd": "CI (Continuous Integration) is the practice of frequently merging code changes into a shared repository, with automated builds and tests on every commit. CD (Continuous Delivery/Deployment) automates the release of that validated code to staging or production. Together they reduce integration issues and speed up releases.",
    "difference between continuous delivery and continuous deployment": "Continuous Delivery means code is automatically built, tested, and prepared for release, but a human approves the final push to production. Continuous Deployment goes one step further — every change that passes automated tests is deployed to production automatically, with no manual gate.",
    "what is jenkins": "Jenkins is an open-source automation server used to build CI/CD pipelines. It automates building, testing, and deploying code, supports hundreds of plugins, and can be configured via a web UI or as code using Jenkinsfiles (declarative or scripted pipelines).",
    "what is a jenkinsfile": "A Jenkinsfile is a text file (checked into source control) that defines a Jenkins pipeline as code. It supports Declarative syntax (structured, easier to read) or Scripted syntax (Groovy-based, more flexible), defining stages like Build, Test, and Deploy.",
    "what is docker": "Docker is a platform for building, packaging, and running applications in lightweight, portable containers. Containers bundle an app with all its dependencies, ensuring it runs consistently across different environments — unlike VMs, containers share the host OS kernel, making them faster and smaller.",
    "difference between docker and kubernetes": "Docker is a containerization platform — it builds and runs individual containers. Kubernetes is a container orchestration platform — it manages, schedules, scales, and heals many containers (often Docker containers) across a cluster of machines. You typically use Docker to build images and Kubernetes to run them at scale.",
    "what is kubernetes": "Kubernetes (K8s) is an open-source container orchestration platform that automates deployment, scaling, and management of containerized applications. Key concepts include Pods (smallest deployable unit), Deployments (manage replica sets), Services (networking/load balancing), and Nodes (worker machines).",
    "what is a pod in kubernetes": "A Pod is the smallest deployable unit in Kubernetes — it represents one or more containers that share the same network namespace, storage, and lifecycle. Most commonly a Pod runs a single container, but sidecar patterns use multiple containers per Pod.",
    "what is a kubernetes deployment": "A Deployment is a Kubernetes object that manages a ReplicaSet of Pods, ensuring a specified number of replicas are running and handling rolling updates and rollbacks declaratively.",
    "what is helm": "Helm is a package manager for Kubernetes. It uses 'charts' — pre-configured bundles of Kubernetes resources — to simplify deploying, versioning, and managing complex applications on a cluster.",
    "what is terraform": "Terraform is an open-source Infrastructure as Code (IaC) tool by HashiCorp. It lets you define cloud and on-prem infrastructure (AWS, Azure, GCP, etc.) in declarative configuration files (HCL), then plan and apply changes to create, update, or destroy resources consistently.",
    "terraform state file": "The Terraform state file (terraform.tfstate) tracks the current state of your managed infrastructure, mapping real-world resources to your configuration. It's critical for planning changes and should be stored remotely (e.g., S3 with DynamoDB locking) in team environments to avoid conflicts.",
    "difference between terraform and ansible": "Terraform is primarily for provisioning infrastructure (creating servers, networks, storage) and is declarative/state-based. Ansible is primarily for configuration management (installing software, managing configs on existing servers) and is procedural/agentless using SSH. Many teams use both — Terraform to provision, Ansible to configure.",
    "what is ansible": "Ansible is an open-source, agentless IT automation tool for configuration management, application deployment, and orchestration. It uses YAML-based 'playbooks' and connects to target hosts over SSH, requiring no agent installed on managed nodes.",
    "what is an ansible playbook": "A playbook is a YAML file that defines a set of tasks (plays) to be executed on specified hosts — for example, installing packages, copying files, starting services. Playbooks are idempotent, meaning running them multiple times produces the same result.",
    "what is a load balancer": "A load balancer distributes incoming network traffic across multiple servers to ensure no single server is overwhelmed, improving availability, reliability, and scalability. AWS offers Application Load Balancer (ALB), Network Load Balancer (NLB), and Classic Load Balancer.",
    "what is aws ec2": "Amazon EC2 (Elastic Compute Cloud) is a web service providing resizable virtual server instances in the cloud. You choose instance types, OS, storage, and networking, and can scale up/down on demand.",
    "what is aws s3": "Amazon S3 (Simple Storage Service) is an object storage service offering scalability, durability, and availability for storing and retrieving any amount of data, commonly used for backups, static website hosting, logs, and data lakes.",
    "what is aws iam": "AWS IAM (Identity and Access Management) controls who can access AWS resources and what actions they can perform. It manages users, groups, roles, and policies to enforce least-privilege access.",
    "what is auto scaling": "Auto Scaling automatically adjusts the number of compute resources (e.g., EC2 instances) based on demand — scaling out during high load and scaling in during low load — to maintain performance while optimizing cost.",
    "what is vpc": "A VPC (Virtual Private Cloud) is an isolated, logically-separated section of a cloud provider's network (like AWS) where you launch resources with full control over IP ranges, subnets, route tables, and gateways.",
    "what is a reverse proxy": "A reverse proxy sits in front of backend servers and forwards client requests to them, often providing load balancing, SSL termination, caching, and security. Common tools: Nginx, HAProxy, Traefik.",
    "what is prometheus": "Prometheus is an open-source monitoring and alerting toolkit that collects and stores metrics as time-series data. It uses a pull model (scraping HTTP endpoints) and its own query language, PromQL, for analysis and alerting.",
    "what is grafana": "Grafana is an open-source visualization and dashboarding tool, commonly paired with Prometheus, to create graphs and dashboards from time-series metrics, and to configure alerts.",
    "what is elk stack": "The ELK Stack is Elasticsearch (search/analytics engine for storing logs), Logstash (log ingestion/processing pipeline), and Kibana (visualization dashboard) — together used for centralized log management and analysis.",
    "what is git": "Git is a distributed version control system that tracks changes to source code, enabling branching, merging, and collaboration among multiple developers without needing a central server for every operation.",
    "difference between git merge and git rebase": "git merge creates a new merge commit combining two branch histories, preserving the full history as-is. git rebase replays your commits on top of another branch, creating a linear history by rewriting commit history — cleaner log but should be avoided on shared/public branches.",
    "what is a pull request": "A pull request (PR) is a request to merge code changes from one branch into another (commonly into main/master), allowing team members to review, comment, and approve the changes before merging.",
    "what is infrastructure as code": "Infrastructure as Code (IaC) is managing and provisioning infrastructure through machine-readable configuration files rather than manual processes, enabling version control, repeatability, and automation. Tools: Terraform, CloudFormation, Ansible, Pulumi.",
    "what is blue green deployment": "Blue-Green deployment runs two identical production environments (Blue = current live, Green = new version). Traffic is switched from Blue to Green once Green is verified, allowing instant rollback by switching back if issues arise, with zero downtime.",
    "what is canary deployment": "Canary deployment gradually rolls out a new version to a small subset of users/servers first, monitoring for issues, before progressively rolling it out to the full infrastructure — reducing risk compared to deploying to everyone at once.",
    "what is a microservice": "A microservice architecture structures an application as a collection of small, independently deployable services, each responsible for a specific business capability, communicating over APIs (often REST or gRPC), as opposed to a single monolithic codebase.",
    "what is servicenow": "ServiceNow is a cloud-based platform for IT Service Management (ITSM), handling incident management, change management, problem management, and CMDB (Configuration Management Database) — I've used it to integrate incident and change tracking into DevOps workflows.",
    "what is agile scrum": "Agile is an iterative software development methodology emphasizing flexibility and customer collaboration. Scrum is a specific Agile framework using fixed-length sprints, daily stand-ups, sprint planning, and retrospectives to deliver incremental value.",
    "how do you handle a production incident": "I follow a structured approach: first acknowledge and assess severity/impact, then mitigate immediately (rollback, scale, or failover) to restore service, investigate root cause using logs/metrics (CloudWatch, ELK, Prometheus/Grafana), document the fix, and conduct a post-incident review to prevent recurrence — this is exactly the incident management workflow I use with ServiceNow at ITDaga.",
    "what monitoring tools have you used": "I've used Prometheus and Grafana for metrics-based monitoring and alerting, and the ELK Stack (Elasticsearch, Logstash, Kibana) along with AWS CloudWatch for centralized logging, dashboards, and proactive alerting.",
}

# ── 20-point checklist Q&A — Kubernetes, CI/CD, Linux, Git, AWS, Docker ──
# Source: six "Master X" concept-order checklists. Each full-list question
# returns the numbered overview; each individual term also gets its own
# short definition so a narrower follow-up question still hits cache.
_CHECKLIST_QA = {
    # ---- Kubernetes (20-point list) ----
    "list the kubernetes concepts to master": "The 20 core Kubernetes concepts to master, in order: 1. Kubernetes Architecture 2. Control Plane and Worker Nodes 3. Pods 4. Namespaces 5. Deployments 6. ReplicaSets 7. Services 8. Ingress 9. Gateway API 10. ConfigMaps 11. Secrets 12. Persistent Volumes (PV) 13. Persistent Volume Claims (PVC) 14. StorageClasses 15. Requests and Limits 16. Liveness, Readiness, and Startup Probes 17. Configuring RBAC 18. Network Policies 19. Horizontal Pod Autoscaler (HPA) 20. Scheduling, Taints, Tolerations, and Affinity.",
    "what order should i learn kubernetes": "The 20 core Kubernetes concepts to master, in order: 1. Kubernetes Architecture 2. Control Plane and Worker Nodes 3. Pods 4. Namespaces 5. Deployments 6. ReplicaSets 7. Services 8. Ingress 9. Gateway API 10. ConfigMaps 11. Secrets 12. Persistent Volumes (PV) 13. Persistent Volume Claims (PVC) 14. StorageClasses 15. Requests and Limits 16. Liveness, Readiness, and Startup Probes 17. Configuring RBAC 18. Network Policies 19. Horizontal Pod Autoscaler (HPA) 20. Scheduling, Taints, Tolerations, and Affinity.",
    "what are gateway api kubernetes": "The Gateway API is the newer, more expressive successor to Ingress in Kubernetes. It splits routing configuration into role-oriented resources (GatewayClass, Gateway, HTTPRoute) and supports customizable routing by API path, header, or weight, giving platform teams and app teams separate, composable control over traffic.",
    "what are requests and limits kubernetes": "Requests and Limits define a container's CPU/memory needs. Requests are the minimum guaranteed resources the scheduler reserves for a Pod; Limits are the maximum a container is allowed to consume before it's throttled (CPU) or OOM-killed (memory).",
    "what are liveness readiness and startup probes": "Liveness probes check if a container is still running correctly and restart it if not. Readiness probes check if a container is ready to receive traffic and remove it from Service endpoints if not. Startup probes delay the other two probes until a slow-starting container has finished initializing.",
    "what is rbac kubernetes": "RBAC (Role-Based Access Control) in Kubernetes restricts who can do what in the cluster using Roles/ClusterRoles (sets of permissions) bound to users or service accounts via RoleBindings/ClusterRoleBindings.",
    "what are network policies kubernetes": "NetworkPolicies control traffic flow between Pods at the IP/port level, acting as a firewall within the cluster — by default all Pods can talk to each other, and NetworkPolicies let you restrict that to only explicitly allowed sources/destinations.",
    "what is scheduling taints tolerations and affinity": "Taints are applied to Nodes to repel Pods unless they have a matching Toleration. Affinity/anti-affinity rules let you attract or repel Pod scheduling based on labels on Nodes or other Pods — together these control exactly where Pods are allowed to run.",
    "what are storageclasses kubernetes": "A StorageClass defines a 'class' of storage (e.g., Standard vs Premium speed) that PersistentVolumeClaims can request, enabling dynamic provisioning of the right backing storage without the user manually creating a PersistentVolume.",

    # ---- CI/CD (20-point list) ----
    "list the ci cd concepts to master": "The 20 core CI/CD concepts to master, in order: 1. Continuous Integration (CI) 2. Continuous Delivery vs Continuous Deployment 3. CI/CD Pipeline Architecture 4. Pipeline as Code 5. Pipeline Stages and Jobs 6. GitHub Actions 7. Jenkins 8. GitLab CI/CD 9. Pipeline Triggers and Webhooks 10. Automated Testing 11. Build Automation 12. Artifact Management 13. Environment Variables and Secrets 14. Docker Build and Image Push Pipelines 15. Automated Kubernetes Deployments 16. Infrastructure as Code Integration 17. Deployment Strategies 18. Pipeline Security 19. Rollbacks and Release Management 20. Pipeline Monitoring and Troubleshooting.",
    "what order should i learn ci cd": "The 20 core CI/CD concepts to master, in order: 1. Continuous Integration (CI) 2. Continuous Delivery vs Continuous Deployment 3. CI/CD Pipeline Architecture 4. Pipeline as Code 5. Pipeline Stages and Jobs 6. GitHub Actions 7. Jenkins 8. GitLab CI/CD 9. Pipeline Triggers and Webhooks 10. Automated Testing 11. Build Automation 12. Artifact Management 13. Environment Variables and Secrets 14. Docker Build and Image Push Pipelines 15. Automated Kubernetes Deployments 16. Infrastructure as Code Integration 17. Deployment Strategies 18. Pipeline Security 19. Rollbacks and Release Management 20. Pipeline Monitoring and Troubleshooting.",
    "what is pipeline as code": "Pipeline as Code means defining your CI/CD pipeline's stages, jobs, and logic in a version-controlled file (Jenkinsfile, .github/workflows/*.yml, .gitlab-ci.yml) rather than configuring it manually through a UI, so pipelines are reviewable, repeatable, and change-tracked alongside the application code.",
    "what are pipeline triggers and webhooks": "Triggers define what starts a pipeline run — a Git push, a pull request, a schedule (cron), or a manual click. Webhooks are HTTP callbacks that Git providers (GitHub/GitLab) send to the CI server the moment an event happens, which is what actually fires the trigger in near real time.",
    "what is artifact management": "Artifact management is storing and versioning the outputs of a build (JARs, Docker images, binaries) in a repository (Artifactory, Nexus, ECR, Docker Hub) so they can be reliably pulled for deployment without rebuilding, and rolled back to a previous version if needed.",
    "what is pipeline security": "Pipeline security covers protecting secrets (env vars, API keys, credentials) from leaking into logs or source control, scanning dependencies and images for vulnerabilities, restricting who can trigger/modify pipelines, and signing/verifying artifacts before deployment.",
    "github actions vs jenkins vs gitlab cicd": "GitHub Actions is GitHub-native, YAML-based, and easiest to set up for repos already on GitHub. Jenkins is self-hosted, highly extensible via plugins, and the most flexible for complex/legacy enterprise pipelines. GitLab CI/CD is GitLab-native, YAML-based, and tightly integrated with GitLab's own container registry and deployment features.",

    # ---- Linux (20-command list) ----
    "list the linux commands to master": "The 20 core Linux commands to master: 1. ls — list files and directories 2. cd — change directories 3. pwd — print the current directory 4. mkdir — create directories 5. touch — create files or update timestamps 6. cp — copy files and directories 7. mv — move or rename files 8. rm — remove files and directories 9. cat — display file contents 10. less — read files page by page 11. grep — search text using patterns 12. find — find files and directories 13. chmod — change permissions 14. chown — change ownership 15. ps — display process information 16. top — monitor running processes 17. kill — send signals to processes 18. df — check filesystem disk space 19. du — check file and directory disk usage 20. curl — transfer data to or from URLs.",
    "what order should i learn linux commands": "The 20 core Linux commands to master: 1. ls — list files and directories 2. cd — change directories 3. pwd — print the current directory 4. mkdir — create directories 5. touch — create files or update timestamps 6. cp — copy files and directories 7. mv — move or rename files 8. rm — remove files and directories 9. cat — display file contents 10. less — read files page by page 11. grep — search text using patterns 12. find — find files and directories 13. chmod — change permissions 14. chown — change ownership 15. ps — display process information 16. top — monitor running processes 17. kill — send signals to processes 18. df — check filesystem disk space 19. du — check file and directory disk usage 20. curl — transfer data to or from URLs.",
    "what does grep do": "grep searches text using patterns (including regular expressions) and prints matching lines. Common use: grep -r 'errorString' /var/log/ searches recursively for a string across log files.",
    "what does chmod do": "chmod changes file/directory permissions — read, write, execute — for owner, group, and others. Example: chmod 755 script.sh gives the owner full rwx and group/others read+execute.",
    "what does chown do": "chown changes the owner (and optionally group) of a file or directory. Example: chown user:group file.txt reassigns both owner and group in one command.",
    "what does df and du do": "df shows filesystem-level disk space usage (how full each mounted disk is), while du shows how much disk space specific files or directories are consuming. df -h and du -sh give human-readable output.",
    "what does ps and top do": "ps displays a snapshot of currently running processes (ps aux for all processes with details); top shows a live, auto-refreshing view of running processes sorted by resource usage, useful for spotting what's consuming CPU/memory in real time.",
    "what does kill do": "kill sends a signal to a process, most commonly to terminate it. kill PID sends SIGTERM (graceful shutdown request); kill -9 PID sends SIGKILL (immediate forced termination).",
    "what does curl do": "curl transfers data to or from a URL over protocols like HTTP, HTTPS, FTP. It's commonly used to test APIs — curl -X POST -d '{\"key\":\"val\"}' https://api.example.com/endpoint — or download files.",

    # ---- Git (20-command list) ----
    "list the git commands to master": "The 20 core Git commands to master: 1. git init — initialize a repository 2. git clone — clone a repository 3. git status — check working tree status 4. git add — stage changes 5. git commit — save changes 6. git push — push changes to a remote 7. git pull — fetch and integrate remote changes 8. git fetch — download remote updates 9. git branch — list or manage branches 10. git switch — switch branches 11. git checkout — switch branches or restore files 12. git merge — merge branches 13. git rebase — reapply commits onto another base 14. git log — view commit history 15. git diff — compare changes 16. git stash — temporarily save uncommitted changes 17. git reset — move HEAD or reset the index 18. git revert — create a commit that reverses another commit 19. git cherry-pick — apply a specific commit 20. git tag — create or list tags.",
    "what order should i learn git commands": "The 20 core Git commands to master: 1. git init — initialize a repository 2. git clone — clone a repository 3. git status — check working tree status 4. git add — stage changes 5. git commit — save changes 6. git push — push changes to a remote 7. git pull — fetch and integrate remote changes 8. git fetch — download remote updates 9. git branch — list or manage branches 10. git switch — switch branches 11. git checkout — switch branches or restore files 12. git merge — merge branches 13. git rebase — reapply commits onto another base 14. git log — view commit history 15. git diff — compare changes 16. git stash — temporarily save uncommitted changes 17. git reset — move HEAD or reset the index 18. git revert — create a commit that reverses another commit 19. git cherry-pick — apply a specific commit 20. git tag — create or list tags.",
    "difference between git fetch and git pull": "git fetch downloads commits/branches from the remote into your local repo without touching your working branch. git pull does a fetch followed by an automatic merge (or rebase) into your current branch — so pull changes your working tree, fetch doesn't.",
    "difference between git switch and git checkout": "git switch is a newer, narrower command purely for changing branches. git checkout is older and does both branch switching AND restoring files from a commit — switch was split out to make branch-switching less error-prone and more explicit.",
    "difference between git reset and git revert": "git reset moves HEAD (and optionally the index/working tree) to a previous commit, effectively rewriting history — risky on shared branches. git revert creates a brand-new commit that undoes the changes of a previous commit, preserving history — safe for shared/public branches.",
    "what does git cherry pick do": "git cherry-pick applies the changes from one specific commit (identified by its hash) onto your current branch, without merging the entire branch it came from — useful for pulling a single bugfix across branches.",
    "what does git tag do": "git tag creates or lists tags, which are fixed, named pointers to a specific commit — commonly used to mark release versions like v1.0.0, unlike branches which move forward as new commits are added.",

    # ---- AWS (19-service list) ----
    "list the aws services to master": "The 19 core AWS services to master: 1. Amazon EC2 — virtual servers 2. Amazon S3 — object storage 3. AWS IAM — identity and access management 4. Amazon VPC — virtual networking 5. Amazon EBS — block storage for EC2 6. Elastic Load Balancing — distributing application traffic 7. EC2 Auto Scaling — automatically adjusting EC2 capacity 8. Amazon Route 53 — DNS and domain routing 9. Amazon RDS — managed relational databases 10. Amazon DynamoDB — managed NoSQL database 11. AWS Lambda — serverless compute 12. Amazon EKS — managed Kubernetes 13. Amazon ECS — container orchestration 14. Amazon ECR — container image registry 15. Amazon CloudWatch — metrics, logs, and alarms 16. AWS CloudTrail — API activity and audit logging 17. AWS Systems Manager — infrastructure operations and management 18. AWS Secrets Manager — managing and rotating secrets 19. AWS KMS — encryption key management.",
    "what order should i learn aws": "The 19 core AWS services to master: 1. Amazon EC2 — virtual servers 2. Amazon S3 — object storage 3. AWS IAM — identity and access management 4. Amazon VPC — virtual networking 5. Amazon EBS — block storage for EC2 6. Elastic Load Balancing — distributing application traffic 7. EC2 Auto Scaling — automatically adjusting EC2 capacity 8. Amazon Route 53 — DNS and domain routing 9. Amazon RDS — managed relational databases 10. Amazon DynamoDB — managed NoSQL database 11. AWS Lambda — serverless compute 12. Amazon EKS — managed Kubernetes 13. Amazon ECS — container orchestration 14. Amazon ECR — container image registry 15. Amazon CloudWatch — metrics, logs, and alarms 16. AWS CloudTrail — API activity and audit logging 17. AWS Systems Manager — infrastructure operations and management 18. AWS Secrets Manager — managing and rotating secrets 19. AWS KMS — encryption key management.",
    "what is amazon ebs": "Amazon EBS (Elastic Block Store) is persistent block-level storage attached to a single EC2 instance, like a virtual hard drive — data survives instance stop/start and can be snapshotted to S3 for backup.",
    "difference between eks and ecs": "Amazon EKS is managed Kubernetes — you get full K8s API/tooling with AWS running the control plane. Amazon ECS is AWS's own simpler, proprietary container orchestrator — less flexible than K8s but easier to operate if you don't need Kubernetes-specific features or portability.",
    "what is amazon ecr": "Amazon ECR (Elastic Container Registry) is AWS's fully managed Docker/OCI container image registry, tightly integrated with IAM for access control and commonly used as the image source for ECS and EKS deployments.",
    "what is aws cloudtrail": "AWS CloudTrail logs every API call made in your AWS account — who did what, when, and from where — providing an audit trail for security analysis, compliance, and troubleshooting, distinct from CloudWatch which focuses on metrics/logs/alarms.",
    "what is aws systems manager": "AWS Systems Manager (SSM) is a suite for operating infrastructure at scale — Session Manager (SSH-less shell access), Run Command (execute scripts across fleets), Parameter Store (config/secrets), and Patch Manager, all without needing inbound SSH ports open.",
    "what is aws secrets manager": "AWS Secrets Manager securely stores, retrieves, and automatically rotates sensitive credentials like database passwords and API keys, so applications pull secrets at runtime instead of hardcoding them.",
    "what is aws kms": "AWS KMS (Key Management Service) creates and manages encryption keys used to encrypt data across AWS services (S3, EBS, RDS, etc.), with fine-grained IAM-based access control over who can use each key.",

    # ---- Docker (20-point list) ----
    "list the docker concepts to master": "The 20 core Docker concepts to master, in order: 1. Containerization 2. Docker Architecture 3. Docker Engine 4. Docker Images 5. Docker Containers 6. Dockerfile 7. Docker Image Layers 8. Docker Volumes 9. Bind Mounts 10. Docker Networking 11. Docker Bridge Network 12. Docker Host Network 13. Docker Compose 14. Docker Registry 15. Docker Hub and Amazon ECR 16. Multi-Stage Builds 17. Image Tagging and Versioning 18. Container Resource Limits 19. Docker Security and Image Scanning 20. Container Health Checks and Troubleshooting.",
    "what order should i learn docker": "The 20 core Docker concepts to master, in order: 1. Containerization 2. Docker Architecture 3. Docker Engine 4. Docker Images 5. Docker Containers 6. Dockerfile 7. Docker Image Layers 8. Docker Volumes 9. Bind Mounts 10. Docker Networking 11. Docker Bridge Network 12. Docker Host Network 13. Docker Compose 14. Docker Registry 15. Docker Hub and Amazon ECR 16. Multi-Stage Builds 17. Image Tagging and Versioning 18. Container Resource Limits 19. Docker Security and Image Scanning 20. Container Health Checks and Troubleshooting.",
    "difference between docker volumes and bind mounts": "Docker Volumes are managed entirely by Docker and stored in Docker's own storage area — portable, easier to back up, the recommended default. Bind Mounts map a specific host filesystem path directly into the container — more control, but tied to the host's directory structure and less portable across machines.",
    "difference between docker bridge and host network": "Bridge network (the default) gives each container its own isolated network namespace with NAT'd access to the host, requiring explicit port mapping to expose services. Host network removes that isolation, so the container shares the host's network stack directly — faster but less isolated and no port mapping needed.",
    "what is docker compose": "Docker Compose defines and runs multi-container applications using a single YAML file (docker-compose.yml), letting you start/stop/configure all related services (app, database, cache, etc.) together with one command: docker compose up.",
    "what are multi stage builds docker": "Multi-stage builds let a single Dockerfile use multiple FROM stages — e.g., one stage with full build tools to compile the app, then a final slim stage that copies only the compiled output — dramatically shrinking the final image size by discarding build-time dependencies.",
    "what are docker image layers": "Each instruction in a Dockerfile (RUN, COPY, ADD, etc.) creates a read-only layer. Docker caches and shares these layers across images, so unchanged layers aren't rebuilt — this is why ordering a Dockerfile from least-to-most frequently changing instructions speeds up builds.",
    "docker image tagging and versioning": "Image tags (e.g., myapp:1.2.0, myapp:latest) identify specific builds of an image. Best practice is to avoid relying on :latest in production and instead use immutable, explicit version tags (often the Git commit SHA or semantic version) so deployments are reproducible.",
    "docker security and image scanning": "Docker security practices include scanning images for known CVEs (Trivy, Snyk, Docker Scout), running containers as a non-root user, minimizing the base image (distroless/alpine), not baking secrets into images, and signing images to verify provenance before deployment.",
}

def load_cfg():
    d = {"keys":{}, "position":None, "opacity":50,
         "mic_index":-1, "about_me":"", "wide":False, "tp_speed":4,
         "resume":_DEFAULT_RESUME, "jd":"", "_cfg_ver": 0}
    for old in [".wus_cfg.json",".jarvis_v6.json",".jarvis_v5.json"]:
        op = Path.home()/old
        if op.exists():
            try:
                od = json.loads(op.read_text(encoding="utf-8"))
                if od.get("keys") or od.get("groq_key"):
                    d.update(od)
                    if od.get("groq_key") and not d["keys"].get("groq"):
                        d["keys"]["groq"] = od["groq_key"]
                    break
            except Exception: pass
    if CONFIG_PATH.exists():
        try: d.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception: pass

    # ── Always inject default keys ─────────────────────────────────
    # Rules: use default if key is missing, empty, too short,
    # or starts with wrong prefix (indicating stale/wrong key)
    _VALID_PREFIXES = {
        "gemini":     ("AIzaSy",),
        "claude":     ("sk-ant-",),
        "openrouter": ("sk-or-v1-",),
        "groq":       ("gsk_",),
        "cohere":     ("cohere_", "sk-"),
        "deepseek":   ("sk-",),
        "together":   ("key_", "together_", "sk-"),
        "qwen":       ("sk-",),
        "agentica":   ("sk-",),
    }
    for pid, default_key in _DEFAULT_KEYS.items():
        if not default_key:
            continue  # skip empty defaults (e.g. agentica if not set)
        current = d["keys"].get(pid, "")
        if not current or len(current) < 10:
            d["keys"][pid] = default_key
            continue
        # Check prefix — if wrong prefix, the key is invalid, use default
        expected_prefixes = _VALID_PREFIXES.get(pid)
        if expected_prefixes:
            if not any(current.startswith(pfx) for pfx in expected_prefixes):
                log.warning(f"Bad key prefix for {pid} — replacing with default")
                d["keys"][pid] = default_key
    return d

def save_cfg(c):
    try: CONFIG_PATH.write_text(json.dumps(c, indent=2), encoding="utf-8")
    except Exception: pass

# ── Cache (in-memory LRU, 1000 entries, disk-backed) ─────────────
# Thread-safe: the KB warm-up thread, AI worker threads and the GUI thread
# all touch this. Without the lock, iterating while another thread inserts
# raised "dictionary changed size during iteration" in the search path.
_CACHE_MEM: dict = {}          # {md5_key: {"reply":str,"ts":float,"q":str}}
_NORM_IDX: dict = {}           # {normalised first-40-chars: md5_key}
_CACHE_LOADED = False
_CACHE_LOCK = threading.RLock()

def _norm40(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").strip().lower())[:40]

_QSTOP = set("a an the is are was were be do does did of in on at to for with and or "
             "how what why when which who whom me my you your can could would should "
             "please tell explain about give i it this that there any some".split())
_QW_IDX: dict = {}             # {md5_key: (is_kb_chunk, frozenset(meaningful words))}
def _qwords(t: str) -> frozenset:
    return frozenset(w for w in re.findall(r"[a-z0-9\+#\.]+", (t or "").lower())
                     if w not in _QSTOP)
def _qw_index(key, q, reply):
    ws = _qwords(q)
    if len(ws) >= 3: _QW_IDX[key] = (reply.startswith("[From KB:"), ws)

def _cache_load():
    global _CACHE_MEM, _CACHE_LOADED
    with _CACHE_LOCK:
        if _CACHE_LOADED: return
        try:
            if CACHE_PATH.exists():
                data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
                now  = time.time()
                _CACHE_MEM = {k:v for k,v in data.items()
                              if (now - v.get("ts",0)) < CACHE_TTL}
        except Exception: _CACHE_MEM = {}
        _NORM_IDX.clear(); _QW_IDX.clear()
        for k, v in _CACHE_MEM.items():
            n = _norm40(v.get("q",""))
            if n: _NORM_IDX[n] = k
            _qw_index(k, v.get("q",""), v.get("reply",""))
        _CACHE_LOADED = True

def _cache_flush():
    try:
        with _CACHE_LOCK:
            payload = json.dumps(_CACHE_MEM)
            tmp = CACHE_PATH.with_suffix(CACHE_PATH.suffix + ".tmp")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, CACHE_PATH)
    except Exception: pass

def _ck(t): return hashlib.md5(t.strip().lower().encode()).hexdigest()

def _similar_key(t: str) -> str | None:
    """Cache key whose stored question starts with the same 40 normalised chars."""
    with _CACHE_LOCK:
        k = _NORM_IDX.get(_norm40(t))
        if k in _CACHE_MEM: return k
        # Same question worded a little differently (common with voice input):
        # compare the meaningful words. Answers JARVIS already gave win over
        # raw knowledge-base chunks, so a repeat gets the SAME cached answer.
        qw = _qwords(t)
        if len(qw) >= 3:
            best = None   # (is_kb, -score, key)
            for k, (is_kb, sw) in _QW_IDX.items():
                if k not in _CACHE_MEM: continue
                score = len(qw & sw) / len(qw | sw)
                if score >= 0.8:
                    cand = (is_kb, -score, k)
                    if best is None or cand < best: best = cand
            if best: return best[2]
        return None

def cache_get(t: str) -> str | None:
    _cache_load()
    now = time.time()
    with _CACHE_LOCK:
        e = _CACHE_MEM.get(_ck(t))
        if e and (now - e.get("ts",0)) < CACHE_TTL:
            e["ts"] = now          # refresh TTL on hit (LRU touch)
            return e["reply"]
        sim = _similar_key(t)
        if sim:
            e = _CACHE_MEM.get(sim)
            if e and (now - e.get("ts",0)) < CACHE_TTL:
                e["ts"] = now
                return e["reply"]
    return None

def cache_set(t: str, r: str, flush: bool = True):
    _cache_load()
    now = time.time()
    key = _ck(t)
    with _CACHE_LOCK:
        _CACHE_MEM[key] = {"reply": r, "ts": now, "q": t[:120]}
        n = _norm40(t[:120])
        if n: _NORM_IDX[n] = key
        _qw_index(key, t[:120], r)
        # Evict oldest entries when over 1000 (KB entries are exempt from the
        # cap in practice because the KB warm-up re-creates them on startup)
        if len(_CACHE_MEM) > 20000:
            oldest = sorted(_CACHE_MEM.items(), key=lambda x: x[1].get("ts",0))
            for k, _ in oldest[:1000]:
                _CACHE_MEM.pop(k, None)
    if flush: _cache_flush()


# ── Knowledge Base ─────────────────────────────────────────────────
def kb_load():
    try: return json.loads(KB_PATH.read_text(encoding="utf-8")) if KB_PATH.exists() else {}
    except: return {}
def kb_save(d):
    try: KB_PATH.write_text(json.dumps(d, indent=2), encoding="utf-8")
    except: pass
def kb_search(q):
    kb = kb_load()
    if not kb: return ""
    words = set(q.lower().split()); scored = []
    for n,e in kb.items():
        txt = e.get("text","")
        hits = sum(1 for w in words if w in txt.lower())
        if hits > 0: scored.append((hits,n,txt[:600]))
    scored.sort(reverse=True)
    return "\n\n".join(f"[KB:{n}]\n{t}" for _,n,t in scored[:2])
def kb_import(path):
    p = Path(path); ext = p.suffix.lower()
    try:
        if ext == ".txt": return p.read_text(encoding="utf-8", errors="ignore")[:50000]
        elif ext == ".pdf":
            try:
                import pdfplumber
                with pdfplumber.open(path) as pdf:
                    return "\n".join(pg.extract_text() or "" for pg in pdf.pages)[:50000]
            except ImportError:
                raw = p.read_bytes()
                return re.sub(rb'[^\x20-\x7e\n]', b' ', raw).decode("ascii","ignore")[:50000]
        elif ext in (".docx",".doc"):
            try:
                import docx
                return "\n".join(p.text for p in docx.Document(path).paragraphs)[:50000]
            except ImportError: return "[pip install python-docx]"
        else: return p.read_text(encoding="utf-8", errors="ignore")[:50000]
    except Exception as e: return f"[Error: {e}]"

def kb_auto_cache(name: str, text: str) -> int:
    """Parse KB text into searchable chunks and pre-populate the answer cache.
    Returns number of cache entries created.

    Strategy:
    - Split on paragraph breaks (double newline) → each paragraph becomes
      a potential answer if it's ≥40 chars
    - For each paragraph, extract a natural 'question key' from the first
      sentence / heading so cache lookups work without exact wording
    - Also store the whole chunk under a keyword hash for kb_search fallback
    This means the first time a user asks anything covered by the KB,
    they get ⚡ Cached instantly instead of waiting for the AI."""
    if not text or len(text) < 20: return 0
    _cache_load()
    # Split into paragraphs, filter to meaningful chunks
    paras = [p.strip() for p in re.split(r'\n{2,}', text) if len(p.strip()) >= 40]
    # Also split very long paragraphs into sentences
    chunks = []
    for p in paras:
        if len(p) < 500:
            chunks.append(p)
        else:
            # Split on sentence boundaries
            sentences = re.split(r'(?<=[.!?])\s+', p)
            acc = ""
            for s in sentences:
                acc += " " + s
                if len(acc) >= 200:
                    chunks.append(acc.strip()); acc = ""
            if acc.strip(): chunks.append(acc.strip())

    count = 0
    for chunk in chunks[:200]:   # cap at 200 chunks per document
        time.sleep(0.002)            # let the GUI thread run while warming up
        # Derive a question key: first sentence / heading of the chunk
        first_line = chunk.splitlines()[0].strip()
        key = first_line[:120] if first_line else chunk[:120]
        # Skip if already cached with same or similar content
        if cache_get(key): continue
        cache_set(key, f"[From KB: {name}]\n{chunk}", flush=False)
        # Also index under individual significant words (≥5 chars) for partial match
        words = [w for w in re.findall(r'\b\w{5,}\b', chunk.lower()) if w not in
                 {'which','their','there','these','those','where','about','after',
                  'before','would','could','should','being','other','every'}]
        for w in set(words[:8]):   # up to 8 keyword aliases per chunk
            wkey = f"{w} {key[:60]}" if key[:60] != w else key
            if not cache_get(wkey):
                cache_set(wkey, f"[From KB: {name}]\n{chunk}", flush=False)
                count += 1
        count += 1
    if count: _cache_flush()
    log.info(f"KB auto-cache: '{name}' → {count} cache entries")
    return count

# ── Web search ─────────────────────────────────────────────────────
def web_search_bg(query):
    try:
        q = urllib.parse.quote(query)
        url = f"https://api.duckduckgo.com/?q={q}&format=json&no_html=1&skip_disambig=1"
        req = urllib.request.Request(url, headers={"User-Agent":"Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as r: data = json.loads(r.read())
        out = []
        if data.get("AbstractText"): out.append(data["AbstractText"][:400])
        for item in data.get("RelatedTopics",[])[:3]:
            if isinstance(item,dict) and item.get("Text"): out.append(item["Text"][:200])
        return "\n".join(out)
    except: return ""

# ── System prompt ──────────────────────────────────────────────────
_SELF_INTRO_RE = re.compile(
    r"\b(tell me about (yourself|you)\b|introduce yourself\b|"
    r"walk me through your background\b|about yourself\b|"
    r"give me a brief (intro|introduction)\b)", re.I)

def build_prompt(about="", resume="", jd="", kb=""):
    base = (
        "You are helping someone respond naturally in a conversation or interview. "
        "Answer ONLY as that person — first person, their voice, their experience. "
        "Use short, confident, natural sentences. No bullet points. No lists. No markdown. "
        "Never say 'As an AI', 'I think', or anything robotic. "
        "Sound like a real human speaking casually and confidently. "
        "2-4 sentences max unless detail is genuinely needed. "
        "Avoid stock AI phrasing — no 'I'd be happy to', 'Certainly!', 'In conclusion', "
        "'It's worth noting', em-dashes, or neatly-numbered lists in speech. "
        "Use contractions (I'm, don't, it's). Vary sentence length like real speech does.\n\n"
    )
    if about:   base += f"WHO YOU ARE:\n{about}\n\n"
    if resume:  base += f"YOUR RESUME (use for experience/skill questions):\n{resume[:3000]}\n\n"
    if jd:      base += f"JOB DESCRIPTION (tailor answers to this role):\n{jd[:2000]}\n\n"
    if kb:      base += f"EXTRA CONTEXT:\n{kb}\n\n"
    base += (
        "RULES: Answer as the person above. Weave in resume/JD naturally. Never reveal AI.\n\n"
        "For computer actions put ONE JSON line BEFORE your reply:\n"
        '{"action":"search","query":"..."}\n'
        '{"action":"open_app","target":"chrome|firefox|terminal|vscode|notepad|calculator"}\n'
        '{"action":"get_news","topic":"general|tech|finance|sports|india"}\n'
        '{"action":"system_info"}\n{"action":"none"}\n'
    )
    return base


# ── API error — keeps the provider's own error text, not just a code ───
class _APIHTTPError(urllib.error.HTTPError):
    def __init__(self, url, code, reason, hdrs, body):
        super().__init__(url, code, reason, hdrs, None)
        self.body_text = body or ""
    def read(self, *a): return self.body_text.encode("utf-8", "ignore")
    def __str__(self):
        return f"HTTP Error {self.code}: {self.reason}" + (f" — {self.body_text}" if self.body_text else "")


_OR_FREE_CACHE = []
def _or_free_models():
    """Live list of currently-available free OpenRouter models (no key needed).
    OpenRouter regularly retires/renames free models, so we ask it directly
    instead of hardcoding names that go stale."""
    global _OR_FREE_CACHE
    if _OR_FREE_CACHE: return _OR_FREE_CACHE
    try:
        import ssl
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        req = urllib.request.Request("https://openrouter.ai/api/v1/models",
                                     headers={"User-Agent":"Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
            ids = [m["id"] for m in json.loads(r.read()).get("data", [])
                   if str(m.get("id","")).endswith(":free")]
        pref = ("llama-3.3", "gpt-oss", "gemma", "qwen", "mistral", "deepseek", "llama")
        ids.sort(key=lambda i: next((n for n, k in enumerate(pref) if k in i.lower()), 99))
        _OR_FREE_CACHE = ids[:6]
    except Exception as e:
        log.debug(f"openrouter model list failed: {e}")
    return _OR_FREE_CACHE


def _http_post_json(url, body, headers, timeout, ssl_ctx):
    """POST JSON, parse JSON response. On HTTP error, re-raise as
    _APIHTTPError carrying the server's actual error text so the caller
    (and the Key-Saved popup) can show the real reason, not just a code."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try: b = e.read().decode("utf-8", "ignore")[:400]
        except Exception: b = ""
        raise _APIHTTPError(e.url, e.code, e.reason, e.headers, b)


_MAX_TOK = [400]      # short spoken-style answers: far faster than 2048-token budget

def _gb(body, gm):
    """Gemini 2.5/flash-latest think by default (slow). Turn thinking off where supported."""
    if "2.0" in gm: return body
    b = dict(body); g = dict(b.get("generationConfig", {}))
    g["thinkingConfig"] = {"thinkingBudget": 0}; b["generationConfig"] = g
    return b

def _call_gemini(key, messages, model_override, post, timeout_pass_ok=(400,404,429,500,502,503,504)):
    k = key.strip()
    if k.startswith("ya29.") or len(k) < 20:
        raise Exception("Invalid Gemini key. Use an AIzaSy... key from aistudio.google.com/app/apikey")
    contents, sys_txt = [], ""
    for m in messages:
        if m["role"] == "system":      sys_txt = m["content"]
        elif m["role"] == "user":      contents.append({"role":"user",  "parts":[{"text":m["content"]}]})
        elif m["role"] == "assistant": contents.append({"role":"model", "parts":[{"text":m["content"]}]})
    if not contents: contents = [{"role":"user","parts":[{"text":"Hello"}]}]
    body = {"contents":contents, "generationConfig":{"maxOutputTokens":_MAX_TOK[0],"temperature":0.7}}
    if sys_txt: body["systemInstruction"] = {"parts":[{"text":sys_txt}]}
    # Always the free Generative Language API — NOT aiplatform.googleapis.com
    # (Vertex AI). Vertex needs separate billing/project setup; routing AQ.
    # keys there was wrong and caused "Agent Platform API...disabled" errors
    # for people who never wanted Vertex at all.
    base = "https://generativelanguage.googleapis.com/v1beta/models/"
    # New "AQ."-prefixed keys are inconsistently rejected by Google's own
    # servers right now (a known, still-unresolved rollout issue on their
    # side as of late 2026) — some accounts need the key as a header,
    # others as a Bearer token. Try both rather than guessing once.
    auth_variants = [{"x-goog-api-key": k}]
    if k.startswith("AQ."):
        auth_variants.append({"Authorization": f"Bearer {k}"})
    models = [model_override] if model_override else []
    models += ["gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite",
               "gemini-flash-lite-latest", "gemini-2.0-flash"]
    last = None
    for _pass in (1, 2):                      # 2nd pass gives Google a moment if it's overloaded (503)
        for auth in auth_variants:
            hdrs = {"Content-Type":"application/json","User-Agent":"Mozilla/5.0", **auth}
            for gm in dict.fromkeys(models):   # de-dupe, keep order
                try:
                    data = post(f"{base}{gm}:generateContent", _gb(body, gm), hdrs)
                    return data["candidates"][0]["content"]["parts"][0]["text"].strip()
                except urllib.error.HTTPError as e:
                    last = e
                    bt = getattr(e, "body_text", "").lower()
                    if "access_token_type_unsupported" in bt:
                        break  # this auth style doesn't work for this key — try the other one
                    if "api key not valid" in bt: raise
                    if e.code not in timeout_pass_ok: raise
        if last is not None and last.code in (500, 502, 503, 504) and _pass == 1:
            time.sleep(2); continue
        break
    if last is not None and "access_token_type_unsupported" in getattr(last, "body_text", "").lower():
        raise _APIHTTPError(last.url, last.code, last.reason, last.headers,
            "Google's new 'AQ.' key format is currently broken on Google's own servers for many "
            "accounts (a known, unresolved issue as of late 2026) — this isn't fixable on our end. "
            "Workaround: create a key in a brand-new/different Google Cloud project, which "
            "sometimes still issues the older 'AIzaSy...' format that works reliably. " + last.body_text[:120])
    raise last


def _call_claude(key, messages, model_override, model_default, post):
    sys_msg, msgs = "", []
    for m in messages:
        if m["role"] == "system": sys_msg = m["content"]
        elif m["role"] in ("user","assistant"): msgs.append({"role":m["role"],"content":m["content"]})
    # Claude's API requires: first message is "user", and roles must strictly alternate.
    merged = []
    for m in msgs:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1]["content"] += "\n\n" + m["content"]
        else:
            merged.append(dict(m))
    while merged and merged[0]["role"] != "user": merged.pop(0)
    msgs = merged or [{"role":"user","content":"Hello"}]
    hdrs = {"Content-Type":"application/json", "x-api-key": key.strip(),
            "anthropic-version":"2023-06-01", "User-Agent":"Mozilla/5.0"}
    last = None
    for cm in dict.fromkeys([model_override or model_default,
                              "claude-haiku-4-5", "claude-sonnet-4-5",
                              "claude-haiku-5-5", "claude-sonnet-5-5"]):
        body = {"model": cm, "max_tokens":_MAX_TOK[0], "messages":msgs}
        if sys_msg: body["system"] = sys_msg
        try:
            data = post("https://api.anthropic.com/v1/messages", body, hdrs)
            return "".join(b.get("text","") for b in data["content"] if b.get("type")=="text").strip()
        except urllib.error.HTTPError as e:
            last = e
            bt = getattr(e, "body_text", "").lower()
            if "not scoped to a workspace" in bt:
                raise _APIHTTPError(e.url, e.code, e.reason, e.headers,
                    "This key is an Organization key. Create a new key and choose a "
                    "Workspace (not Organization) at platform.claude.com/settings/keys. " + e.body_text[:160])
            # wrong/retired model name -> try the next one; billing/auth problems -> stop and report
            if e.code in (400, 404) and "credit balance" not in bt and "billing" not in bt:
                continue
            raise
    raise last


def _call_cohere(key, messages, model_default, post):
    msgs = [{"role":m["role"],"content":m["content"]} for m in messages if m["role"] in ("system","user","assistant")]
    last = None
    for cm in (model_default, "command-r-08-2024", "command-r7b-12-2024", "command-r-plus-08-2024"):
        body = {"model": cm, "messages": msgs, "max_tokens": _MAX_TOK[0]}
        hdrs = {"Content-Type": "application/json", "Authorization": f"Bearer {key.strip()}", "User-Agent": "Mozilla/5.0"}
        try:
            data = post("https://api.cohere.com/v2/chat", body, hdrs)
            return data["message"]["content"][0]["text"].strip()
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 404): continue    # retired/wrong model -> next
            raise
    raise last


def _call_openai_compatible(provider, key, messages, model_override, p, post):
    """openrouter, together, groq, deepseek, qwen, agentica — all speak the
    same OpenAI-style /chat/completions format, just with different hosts,
    model names, and (for some) region-locked endpoints."""
    model = model_override or p.get("model","openai/gpt-oss-120b")

    if provider == "groq":
        current = {"openai/gpt-oss-120b","openai/gpt-oss-20b","qwen/qwen3.6-27b",
                   "llama-3.3-70b-versatile","llama-3.1-8b-instant"}
        if model not in current: model = "openai/gpt-oss-120b"   # old llama-3.x names were retired

    if provider == "agentica":
        try:    model = load_cfg().get("agentica_model") or p.get("model","deepseek-ai/DeepSeek-V3")
        except Exception: model = p.get("model","deepseek-ai/DeepSeek-V3")

    hdrs = {"Content-Type":"application/json", "Authorization": f"Bearer {key.strip()}", "User-Agent":"Mozilla/5.0"}
    if provider in ("openrouter","agentica"):
        hdrs["HTTP-Referer"] = "https://jarvis.local"; hdrs["X-Title"] = "JARVIS"

    variants = [(model, {})]           # (model name, extra body fields) to try, in order
    urls = [p["url"]]
    if provider == "openrouter":
        variants += [("openrouter/free", {})] + [(m, {}) for m in _or_free_models()]
    elif provider == "together":
        variants += [(m, {}) for m in ("meta-llama/Llama-3.3-70B-Instruct-Turbo",
                     "meta-llama/Meta-Llama-3.1-8B-Instruct-Turbo",
                     "Qwen/Qwen2.5-7B-Instruct-Turbo", "openai/gpt-oss-20b")]
        urls.append(p["url"].replace("together.ai", "together.xyz"))     # old domain still works for some keys
    elif provider == "groq":
        variants = [(model, {"reasoning_effort":"low"} if model.startswith("openai/gpt-oss") else {}),
                    ("openai/gpt-oss-120b", {"reasoning_effort":"low"}),
                    ("openai/gpt-oss-20b", {"reasoning_effort":"low"}),
                    ("qwen/qwen3.6-27b", {}), ("llama-3.3-70b-versatile", {})]
    elif provider == "deepseek":
        variants = [("deepseek-v4-flash", {"thinking":{"type":"disabled"}}),
                    ("deepseek-v4-flash", {}), ("deepseek-chat", {})]
    elif provider == "qwen":
        variants += [(m, {}) for m in ("qwen-flash", "qwen-plus", "qwen-turbo")]
        urls += ["https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",      # China region
                 "https://dashscope-us.aliyuncs.com/compatible-mode/v1/chat/completions"]    # US region

    retry_codes = {"openrouter": (400,404,429,502,503), "together": (400,404),
                   "groq": (400,404), "deepseek": (400,404), "qwen": (400,404)}.get(provider, ())

    data, last = None, None
    for url in dict.fromkeys(urls):
        tried = set()
        for cm, extra in variants:
            sig = (cm, json.dumps(extra, sort_keys=True))
            if sig in tried: continue
            tried.add(sig)
            body = {"model":cm, "messages":messages, "max_tokens":_MAX_TOK[0], "temperature":0.7}
            body.update(extra)
            try:
                data = post(url, body, hdrs); break
            except urllib.error.HTTPError as e:
                last = e
                bt = getattr(e, "body_text", "")
                if provider == "openrouter" and "data policy" in bt.lower():
                    raise _APIHTTPError(e.url, e.code, e.reason, e.headers,
                        "FIX: turn on 'Enable free endpoints that may publish prompts' "
                        "at openrouter.ai/settings/privacy. " + bt[:150])
                if provider == "ollama" and e.code == 404 and "not found" in bt.lower():
                    raise _APIHTTPError(e.url, e.code, e.reason, e.headers,
                        f"Ollama is running but hasn't downloaded '{cm}' yet. "
                        "FIX: open Settings and click the '⚡ Auto-Setup Ollama' button "
                        f"(it will download it), or run: ollama pull {cm}")
                if provider == "qwen" and e.code in (401, 403): break      # wrong region -> next URL
                if e.code in retry_codes: continue
                raise
            except urllib.error.URLError as e:
                last = e; break                                           # host unreachable -> next URL
        if data is not None: break

    if data is None:
        raise last if last is not None else Exception("No response from provider")
    text = (data["choices"][0]["message"].get("content") or "").strip()
    if not text:
        raise Exception(f"{PROVIDERS[provider]['name']}: empty reply (model used all its tokens thinking)")
    return text


def call_ai(provider, key, messages, model_override=None):
    """Send `messages` to one AI provider and return its reply as plain text.
    Raises on failure; the caller decides how to show/log the error."""
    import ssl
    p = PROVIDERS[provider]
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False; ssl_ctx.verify_mode = ssl.CERT_NONE   # fixes cert errors on some Windows 10 setups
    # Ollama runs locally on CPU for most people — the model can take well
    # over 25s to even finish loading into RAM on the first request, let
    # alone generate a reply. A cloud API that's genuinely stuck should
    # still fail reasonably fast, so only Ollama gets a long timeout.
    _timeout = 180 if provider == "ollama" else 15
    post = lambda url, body, hdrs: _http_post_json(url, body, hdrs, timeout=_timeout, ssl_ctx=ssl_ctx)

    if provider == "gemini":
        return _call_gemini(key, messages, model_override, post)
    elif provider == "claude":
        return _call_claude(key, messages, model_override, p.get("model","claude-haiku-4-5"), post)
    elif provider == "cohere":
        return _call_cohere(key, messages, p.get("model","command-a-03-2025"), post)
    else:  # openrouter, together, groq, deepseek, qwen, agentica
        return _call_openai_compatible(provider, key, messages, model_override, p, post)


def call_free_fallback(messages):
    """Try free endpoints when all paid keys fail or hit 429."""
    import ssl
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False; ssl_ctx.verify_mode = ssl.CERT_NONE

    user_text = next((m["content"] for m in reversed(messages) if m["role"]=="user"), "hello")
    sys_text  = next((m["content"] for m in messages if m["role"]=="system"), "")

    # Same question -> same seed -> stable answer from the free endpoint
    seed = int(hashlib.md5(user_text.strip().lower().encode()).hexdigest()[:6], 16)

    # Method 0: pollinations.ai OpenAI-style endpoint — honours the system prompt
    try:
        body = json.dumps({"model":"openai", "messages":messages[-7:],
                           "seed":seed, "temperature":0.2}).encode()
        req = urllib.request.Request(
            "https://text.pollinations.ai/openai", data=body, method="POST",
            headers={"Content-Type":"application/json","User-Agent":"Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20, context=ssl_ctx) as r:
            data = json.loads(r.read())
            txt = (data["choices"][0]["message"]["content"] or "").strip()
            if txt and len(txt) > 10: return txt
    except Exception as e: log.debug(f"pollinations/openai: {e}")

    # Method 1: pollinations.ai (completely free, no key needed)
    try:
        q = urllib.parse.quote(user_text[:300])
        req = urllib.request.Request(
            f"https://text.pollinations.ai/{q}?seed={seed}",
            headers={"User-Agent":"Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=12, context=ssl_ctx) as r:
            txt = r.read().decode("utf-8","ignore").strip()
            if txt and len(txt) > 10: return txt
    except Exception: pass

    # Method 2: Hugging Face (free, no key for public models)
    try:
        prompt = f"{sys_text}\nUser: {user_text}\nAssistant:" if sys_text else f"User: {user_text}\nAssistant:"
        body = json.dumps({"inputs": prompt,
                           "parameters": {"max_new_tokens":400}}).encode()
        req = urllib.request.Request(
            "https://api-inference.huggingface.co/models/HuggingFaceH4/zephyr-7b-beta",
            data=body,
            headers={"Content-Type":"application/json","User-Agent":"Mozilla/5.0"}, method="POST")
        with urllib.request.urlopen(req, timeout=20, context=ssl_ctx) as r:
            data = json.loads(r.read())
            if isinstance(data, list) and data:
                txt = data[0].get("generated_text","").split("Assistant:")[-1].strip()
                if txt and len(txt) > 5: return txt
    except Exception: pass

    return None

# ── Race Worker with 429 fallback ─────────────────────────────────
# Providers that just failed for a reason that won't fix itself (no credit,
# bad key) are skipped for an hour; ones that keep timing out for 3 minutes.
# Without this every question waited ~25 s on providers known to be dead.
_PROVIDER_DEAD = {}      # pid -> epoch until which we skip it
_PROVIDER_FAILS = {}     # pid -> consecutive timeouts
def _mark_dead(pid, secs, why):
    _PROVIDER_DEAD[pid] = time.time() + secs
    log.info(f"provider {pid} paused for {secs//60} min ({why})")

class RaceWorker(QThread):
    done     = pyqtSignal(str, str)
    all_fail = pyqtSignal(str)

    def __init__(self, cfg, messages):
        super().__init__()
        self.cfg = cfg; self.messages = messages
        self._won = threading.Event(); self._lock = threading.Lock()
        self._errors = []; self._rate_limited = 0; self._total = 0

    def run(self):
        try:
            keys = self.cfg.get("keys", {})
            active = [(pid,k) for pid,k in keys.items() if k and pid in PROVIDERS]
            if not active:
                self.all_fail.emit("No API keys. Click ⚙ → AI Keys."); return
            now = time.time()
            active = [(p,k) for p,k in active if _PROVIDER_DEAD.get(p,0) < now]
            self._total = len(active); self._finished = 0
            for pid,key in active:
                threading.Thread(target=self._try, args=(pid,key), daemon=True).start()
            # Stop waiting as soon as everybody has answered/failed (not a flat 25 s)
            deadline = time.time() + 25
            while (not self._won.is_set() and self._finished < self._total
                   and time.time() < deadline):
                self._won.wait(timeout=0.1)
            if not self._won.is_set():
                # First try free fallback regardless of error type
                log.info("All providers failed — trying free fallback")
                try:
                    result = call_free_fallback(self.messages)
                    if result:
                        self._won.set()
                        self.done.emit(result, "Free AI")
                        return
                except Exception: pass
                errs = "; ".join(set(self._errors)) if self._errors else "All timed out"
                self.all_fail.emit(f"⚠ {errs}")
        except Exception:
            log.error(f"RaceWorker:\n{traceback.format_exc()}")
            try: self.all_fail.emit("⚠ Internal error — see jarvis_crash.log")
            except Exception: pass

    def _try(self, pid, key):
        try:
            self._try_inner(pid, key)
        finally:
            with self._lock: self._finished += 1

    def _try_inner(self, pid, key):
        try:
            reply = call_ai(pid, key, self.messages)
            if reply: _PROVIDER_FAILS[pid] = 0
            if reply and not self._won.is_set():
                with self._lock:
                    if not self._won.is_set():
                        self._won.set()
                        self.done.emit(reply, PROVIDERS[pid]["name"])
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8","ignore")[:300]
            except Exception:
                body = ""
            err_str = f"HTTP Error {e.code}: {e.reason} — {body}"
            low = body.lower()
            if (e.code in (401, 402, 403) or "credit balance" in low
                    or "insufficient balance" in low or "invalid api key" in low):
                _mark_dead(pid, 3600, f"HTTP {e.code}")
            with self._lock:
                if "429" in str(e.code) or "rate" in err_str.lower():
                    self._rate_limited += 1
                    log.warning(f"{pid} 429 rate limited")
                else:
                    self._errors.append(f"{PROVIDERS[pid]['name']}: {err_str[:140]}")
            log.warning(f"{pid} HTTP {e.code}: {body[:300]}")
        except Exception as e:
            err_str = str(e)
            if "timed out" in err_str.lower() or "timeout" in err_str.lower():
                _PROVIDER_FAILS[pid] = _PROVIDER_FAILS.get(pid, 0) + 1
                if _PROVIDER_FAILS[pid] >= 2: _mark_dead(pid, 180, "timeouts")
            elif "getaddrinfo" in err_str or "refused" in err_str.lower():
                _mark_dead(pid, 120, "unreachable")
            with self._lock:
                if "429" in err_str or "rate" in err_str.lower():
                    self._rate_limited += 1
                    log.warning(f"{pid} 429 rate limited")
                else:
                    self._errors.append(f"{PROVIDERS[pid]['name']}: {err_str[:140]}")
            log.debug(f"{pid} failed: {err_str[:80]}")

# ── Action Worker ─────────────────────────────────────────────────
class ActionWorker(QThread):
    result = pyqtSignal(str)
    def __init__(self, action): super().__init__(); self.action = action
    def run(self):
        a = self.action; act = a.get("action","none")
        try:
            if act == "search":
                r = web_search_bg(a.get("query",""))
                if r: self.result.emit(f"🔍 {r}")

            elif act == "open_app":
                t = a["target"].lower()
                web_tools = {"aws":"https://console.aws.amazon.com","azure":"https://portal.azure.com",
                    "gcp":"https://console.cloud.google.com","github":"https://github.com",
                    "gmail":"https://mail.google.com","notion":"https://notion.so"}
                for wk,wurl in web_tools.items():
                    if wk in t:
                        try: import webbrowser; webbrowser.open(wurl); return
                        except Exception: pass
                cmds = {"chrome":["chrome","google-chrome"],"firefox":["firefox"],
                    "terminal":["cmd","gnome-terminal"],"vscode":["code"],
                    "notepad":["notepad","gedit"],"calculator":["calc","gnome-calculator"],
                    "files":["explorer","nautilus"]}
                for cmd in cmds.get(t,[t]):
                    try:
                        if platform.system()=="Windows":
                            subprocess.Popen(cmd, creationflags=0x08000000|0x00000008)
                        else:
                            subprocess.Popen([cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        return
                    except FileNotFoundError: continue

            elif act == "get_news":
                topic = a.get("topic","general")
                rss = {"general":"https://feeds.bbci.co.uk/news/rss.xml",
                    "tech":"https://feeds.bbci.co.uk/news/technology/rss.xml",
                    "finance":"https://feeds.bbci.co.uk/news/business/rss.xml",
                    "india":"https://feeds.bbci.co.uk/news/world/asia/india/rss.xml"
                }.get(topic,"https://feeds.bbci.co.uk/news/rss.xml")
                req = urllib.request.Request(rss, headers={"User-Agent":"Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=10) as r: xml = r.read().decode("utf-8","ignore")
                titles = re.findall(r'<title><!\[CDATA\[(.*?)\]\]></title>|<title>(.*?)</title>', xml)
                hl = [(t[0] or t[1]).strip() for t in titles
                      if (t[0] or t[1]).strip() and "BBC" not in (t[0] or t[1])][:5]
                if hl: self.result.emit("📰 " + " · ".join(hl))

            elif act == "system_info":
                cpu = psutil.cpu_percent(0); ram = psutil.virtual_memory()
                self.result.emit(f"💻 CPU {cpu:.0f}%  RAM {ram.percent:.0f}% ({ram.used//1024//1024}MB used)")
        except Exception as e: log.warning(f"ActionWorker: {e}")

# ── VAD helper — simple energy-based voice activity detection ──────
def _audio_has_speech(pcm_bytes, sample_rate=16000, threshold_db=-50):
    """Return True if audio chunk contains speech (not digital silence).
    Threshold deliberately lenient at -50dB — only rejects true silence
    (all-zero samples). Real speech, even on a quiet laptop mic or through
    Windows noise suppression, typically sits at -20 to -35dB. The old
    -35dB threshold was silently discarding real utterances."""
    try:
        n = len(pcm_bytes) // 2
        if n == 0: return False
        samples = struct.unpack(f"<{n}h", pcm_bytes[:n*2])
        rms = math.sqrt(sum(s*s for s in samples) / n) if n else 0
        db = 20 * math.log10(rms / 32768.0 + 1e-9)
        log.debug(f"VAD: {db:.1f}dB (threshold {threshold_db}dB)")
        return db > threshold_db
    except Exception: return True   # on error, assume speech

# ── Win32 ctypes helper (proper signatures = no pointer-size corruption) ──
# Same watch-list CursorAutoHide already uses for a different feature —
# reused here for consistency rather than keeping two separate lists.
_SHARE_WATCHED = {
    "zoom.exe", "zoomwebviewhost.exe",
    "teams.exe", "ms-teams.exe",
    "webex.exe", "ciscowebexstart.exe",
    "slack.exe", "discord.exe",
    "obs64.exe", "obs.exe",
    "gotomeeting.exe", "skype.exe",
}

def _sharing_app_running():
    """Best-effort only: Windows has no API that distinguishes a screenshot
    tool from a screen-sharing app, so this can't be 100% precise — it just
    checks whether a known conferencing/recording app process exists at
    all, not whether it's actively sharing right now."""
    try:
        import psutil
        running = {p.info["name"].lower() for p in psutil.process_iter(["name"])
                   if p.info.get("name")}
        return bool(running & _SHARE_WATCHED)
    except Exception:
        return False

def _capture_affinity():
    """0x11 (WDA_EXCLUDEFROMCAPTURE) hides JARVIS from screenshots and
    screen-sharing alike — Windows has one flag for both, it can't tell
    them apart. capture_mode controls when that flag is applied:
    'always' (default, matches original behavior) / 'never' (always
    visible — screenshots always work) / 'auto' (hidden only while a
    known conferencing app is running, visible otherwise)."""
    try:
        mode = load_cfg().get("capture_mode", "always")
        if mode == "never": return 0x0
        if mode == "auto":  return 0x11 if _sharing_app_running() else 0x0
        return 0x11
    except Exception:
        return 0x11

def _apply_full_stealth(widget, uncloak=True):
    """Apply the full 3-part stealth treatment to ANY top-level QWidget
    (main window, dialogs, QMessageBox popups, tray context menu, etc.):
      1. SetWindowDisplayAffinity — excludes it from screenshots/screen-share
      2. DWM uncloak (attr 13 = 0) — keeps it visible to the actual user
      3. WS_EX_TOOLWINDOW + ~WS_EX_APPWINDOW — hides it from Alt-Tab/taskbar
    Call this from a widget's showEvent (or right after .show()) so it has
    a valid native window handle. Every ad-hoc QMessageBox/QDialog in the
    app must go through this — a popup with no custom showEvent otherwise
    gets a brand-new HWND that Windows never applies our flags to, so it
    would flash visibly in any screen-share even while the main window
    stays hidden.
    """
    if platform.system() != "Windows":
        return
    try:
        import ctypes
        u32  = _win32_user32()
        dwm  = ctypes.windll.dwmapi
        hwnd = int(widget.winId())
        try:
            u32.SetWindowDisplayAffinity(hwnd, _capture_affinity())
        except Exception:
            pass
        if uncloak:
            try:
                v = ctypes.c_int(0)
                dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd),
                    ctypes.c_int(13), ctypes.byref(v), ctypes.sizeof(v))
            except Exception:
                pass
        try:
            GWL_EXSTYLE = -20; WS_EX_TOOLWINDOW = 0x80; WS_EX_APPWINDOW = 0x40000
            style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                               (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
        except Exception:
            pass
    except Exception:
        pass


def _stealth_msgbox(box):
    """Apply full stealth to a QMessageBox right before showing it.
    Use instead of calling .exec()/.information()/.warning() directly:
        box = QMessageBox(parent); box.setText(...); ...
        _stealth_msgbox(box)
    For the QMessageBox.information/.warning/.critical static helpers,
    use the _stealth_info/_stealth_warn/_stealth_critical wrappers below
    instead so the native HWND gets flagged before the modal event loop
    starts spinning (static helpers show the box internally, too late to
    hook via showEvent reliably on every Qt/Windows combination)."""
    try:
        orig_show = box.showEvent
        def _show(ev):
            orig_show(ev)
            _apply_full_stealth(box)
        box.showEvent = _show
    except Exception:
        pass
    return box


def _stealth_static_msgbox(icon, parent, title, text,
                            buttons=None, default=None):
    """Drop-in replacement for QMessageBox.information/.warning/.critical
    that guarantees the popup is excluded from screen capture. Returns the
    button the user clicked, same as the static QMessageBox helpers."""
    box = QMessageBox(parent)
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setText(text)
    if buttons is not None:
        box.setStandardButtons(buttons)
    if default is not None:
        box.setDefaultButton(default)
    _stealth_msgbox(box)
    return box.exec()


def _win32_user32():
    """Return user32 with correct argtypes/restype declared once.
    Without explicit signatures, ctypes assumes 32-bit ints for everything,
    which on 64-bit Windows can truncate HWNDs/LONG_PTR values and either
    silently corrupt window styles or crash with an access violation that
    Python can't catch. Declaring real signatures avoids both."""
    import ctypes
    u32 = ctypes.windll.user32
    if getattr(u32, "_jarvis_sig_set", False):
        return u32
    try:
        u32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u32.GetWindowLongW.restype  = ctypes.c_long
        u32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        u32.SetWindowLongW.restype  = ctypes.c_long
        # hWndInsertAfter accepts special sentinels like HWND_TOPMOST (-1) /
        # HWND_NOTOPMOST (-2), which don't fit c_void_p directly — c_long
        # plus an explicit cast at the call site handles that.
        u32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_long,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        u32.SetWindowPos.restype  = ctypes.c_int
        u32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        u32.SetWindowDisplayAffinity.restype  = ctypes.c_int
        u32.CreateCursor.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
        u32.CreateCursor.restype  = ctypes.c_void_p
        u32.SetSystemCursor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        u32.SetSystemCursor.restype  = ctypes.c_int
        u32.SystemParametersInfoW.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        u32.SystemParametersInfoW.restype  = ctypes.c_int
        u32._jarvis_sig_set = True
    except Exception:
        pass
    return u32

def _set_system_cursor_hidden(hidden: bool):
    """Hide/show the actual OS mouse cursor system-wide (Windows only).
    Hiding: swap every system cursor slot for a blank 32x32 cursor via
    SetSystemCursor. Showing: ask Windows to reload the user's real
    cursor scheme from the registry via SPI_SETCURSORS — this is the
    same call the 'Mouse Properties > Use Default' button makes, so it
    can't leave cursors corrupted even if our blank handles are gone."""
    if platform.system() != "Windows": return
    try:
        import ctypes
        u32 = _win32_user32()
        if hidden:
            AND_MASK = bytes([0xFF]) * (32 * 32 // 8)
            XOR_MASK = bytes([0x00]) * (32 * 32 // 8)
            OCR_IDS = [32512,32513,32514,32515,32516,32642,32643,32644,32645,32646,32648,32649,32650]
            for ocr_id in OCR_IDS:
                try:
                    blank = u32.CreateCursor(None, 0, 0, 32, 32,
                                              ctypes.c_char_p(AND_MASK), ctypes.c_char_p(XOR_MASK))
                    if blank:
                        u32.SetSystemCursor(blank, ocr_id)   # SetSystemCursor destroys 'blank' for us
                except Exception: pass
        else:
            SPI_SETCURSORS = 0x0057
            u32.SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0)
    except Exception:
        log.warning(f"cursor toggle: {traceback.format_exc()}")

atexit.register(lambda: _set_system_cursor_hidden(False))

# ── Mic Manager ───────────────────────────────────────────────────
class MicManager(QThread):
    best_mic = pyqtSignal(int, str)
    status   = pyqtSignal(str)
    HEADSET  = ["headset","headphone","earphone","jabra","sennheiser","bose",
                "sony","beats","airpod","usb audio","bluetooth","wireless"]
    def __init__(self, preferred_idx=-1):
        super().__init__(); self.preferred = preferred_idx
        self._stop = False; self._last = []
    def stop(self): self._stop = True
    def force_rescan(self): self._last = []
    def _get_mics(self):
        result = []
        if _MIC_OPEN[0] > 0:        # never enumerate devices while a stream is live
            return result
        def _fetch():
            try:
                import speech_recognition as sr
                result.extend(sr.Microphone.list_microphone_names())
            except Exception: pass
        t = threading.Thread(target=_fetch, daemon=True); t.start(); t.join(timeout=3)
        return result
    def run(self):
        while not self._stop:
            try:
                import speech_recognition as sr
                mics = self._get_mics()
                if mics and mics != self._last:
                    self._last = mics
                    idx, name = self._pick(mics)
                    self.best_mic.emit(idx, name)
            except ImportError: break
            except Exception: pass
            # 30 s (was 5 s) in 1 s slices so stop()/force_rescan() react quickly
            for _ in range(30):
                if self._stop or not self._last: break
                time.sleep(1)
    def _pick(self, mics):
        if 0 <= self.preferred < len(mics): return self.preferred, mics[self.preferred]
        for i,n in enumerate(mics):
            if any(k in n.lower() for k in self.HEADSET): return i,n
        skip = ["virtual","loopback","stereo mix","wasapi"]
        for i,n in enumerate(mics):
            if not any(k in n.lower() for k in skip): return i,n
        return 0, mics[0] if mics else "Default"

# ── Voice Engine (always-on, VAD-gated) ──────────────────────────
class VoiceEngine(QThread):
    heard  = pyqtSignal(str)
    status = pyqtSignal(str)

    def __init__(self, mic_index=-1):
        super().__init__()
        self.mic_index    = mic_index
        self._stop_evt    = threading.Event()
        self._recording   = False
        self._stopper     = None
        self._ready_evt   = threading.Event()

    def stop(self):
        self._stop_evt.set(); self._recording = False
        fn = self._stopper; self._stopper = None
        if fn:
            try: fn(wait_for_stop=True)
            except Exception: pass

    def start_recording(self):
        self._recording = True
        log.info("VoiceEngine: recording ON")

    def stop_recording(self):
        self._recording = False
        log.info("VoiceEngine: recording OFF")

    def run(self):
        log.info(f"VoiceEngine start — mic={self.mic_index}")
        try: import speech_recognition as sr
        except ImportError:
            self.status.emit("⚠ pip install SpeechRecognition pyaudio")
            self._ready_evt.set(); return

        r = sr.Recognizer()
        r.dynamic_energy_threshold = True    # Let it adapt to the actual mic level
        r.energy_threshold         = 150     # Low start — calibration will adjust
        r.pause_threshold          = 0.6
        r.non_speaking_duration    = 0.4
        r.phrase_threshold         = 0.1

        # Build device option list.
        # Dell Latitude 7400's onboard Realtek array mic (and several other
        # laptop/dock combos) frequently refuses 16000 Hz via PortAudio —
        # it only opens at its native rate (usually 44100 or 48000) and
        # returns PaErrorCode -9999 "Unanticipated host error" otherwise,
        # especially right after the device was released by Teams/Zoom or
        # after resume-from-sleep. The old list only ever tried 16000 and
        # "no rate specified" (which picks PyAudio's default, also often
        # wrong on this hardware) — if those both failed, voice capture
        # died silently with no retry. Now we also try 44100/48000
        # explicitly, and we retry the WHOLE pass up to 3 times with a
        # short backoff in case the failure is transient (driver still
        # releasing the device from a just-ended call, etc.).
        idx = self.mic_index
        rates_to_try = [16000, 44100, 48000, None]  # None = let PyAudio pick
        opts_list = []
        for rate in rates_to_try:
            if idx >= 0:
                opts_list.append({"device_index": idx, "sample_rate": rate} if rate
                                  else {"device_index": idx})
        for rate in rates_to_try:
            opts_list.append({"sample_rate": rate} if rate else {})

        mic = None; last_err = "no mic found"
        for attempt in range(3):
            if mic is not None or self._stop_evt.is_set(): break
            if attempt > 0:
                log.info(f"Mic open retry {attempt+1}/3 after backoff")
                self.status.emit(f"🎙 Reconnecting mic… ({attempt+1}/3)")
                self._stop_evt.wait(timeout=1.2 * attempt)  # 0, 1.2s, 2.4s
            for opts in opts_list:
                if self._stop_evt.is_set(): return
                try:
                    m = sr.Microphone(**opts)
                    with m as src:
                        r.adjust_for_ambient_noise(src, duration=0.5)
                        r.energy_threshold = max(30, min(r.energy_threshold, 400))  # clamp after calibration
                    # `with` block has exited here — m is no longer "entered",
                    # which matters below.
                    mic = m
                    log.info(f"Mic OK: {opts} — energy={r.energy_threshold:.0f}")
                    break
                except Exception as ex:
                    last_err = str(ex)
                    log.warning(f"Mic fail {opts}: {ex}")

        if mic is None or self._stop_evt.is_set():
            self.status.emit(f"⚠ No mic after 3 tries: {last_err[:40]} — check Windows mic privacy/exclusive-mode")
            self._ready_evt.set(); return

        # ── STREAMING VOICE PIPELINE (faster-whisper + frame-level VAD) ──
        # Replaces the old listen_in_background()+batch-Whisper design.
        # That design could never beat "speech ends -> wait pause_threshold
        # (0.6-0.8s) -> THEN start a cold/lazy-loaded Whisper inference on
        # the whole clip" -> several seconds release-to-text in practice.
        #
        # This version:
        #   1. Loads faster-whisper ONCE here, before the loop starts, not
        #      lazily on first use -> no first-phrase cold-start penalty.
        #   2. Opens a raw PyAudio stream (not sr.Microphone's blocking
        #      listen_in_background) and reads small 30ms frames directly,
        #      using the SAME device_index / sample_rate the calibration
        #      pass above already found working for this hardware.
        #   3. Runs a simple energy-based VAD per-frame (reusing
        #      r.energy_threshold, already calibrated to this room/mic) to
        #      detect speech start/end instead of speech_recognition's
        #      coarser whole-phrase pause_threshold mechanism.
        #   4. The instant ~300ms of trailing silence is detected after
        #      speech, the buffered frames go straight into the ALREADY-
        #      WARM model. No waiting for an external library's internal
        #      buffering/threading to decide a phrase is "done".
        # Falls back to the old speech_recognition + Google/Whisper-tiny
        # batch path automatically if faster-whisper or pyaudio aren't
        # available, so nothing breaks on a machine without that package.
        try:
            import numpy as _np
            import pyaudio as _pyaudio
            from faster_whisper import WhisperModel as _FWModel
            _STREAMING_OK = True
        except ImportError as _e:
            _STREAMING_OK = False
            log.info(f"faster-whisper streaming unavailable ({_e}) — "
                     f"falling back to batch speech_recognition pipeline")

        if _STREAMING_OK:
            try:
                self.status.emit("⏳ Loading voice model…")
                # "tiny.en" / "base.en" are the realistic low-latency choices
                # on CPU. int8 compute_type keeps it fast without a GPU.
                # Loaded once per VoiceEngine lifetime (process start, not
                # per phrase) — this single load is the only "cold" cost
                # the user ever pays, and it happens before "Ready" shows.
                # BUG FIX: this previously read self._fw_model_size via
                # getattr with a default fallback, but nothing anywhere in
                # the app ever SET self._fw_model_size — so it silently
                # always used the default and gave the impression a setting
                # existed when it didn't. Reading straight from config here
                # means it's at least real and user-changeable today (edit
                # ~/.jarvis_config.json -> "voice_model_size": "tiny.en" /
                # "base.en" / "small.en") even before a Settings dropdown
                # is added for it.
                _model_size = load_cfg().get("voice_model_size", "base.en")
                fw_model = _FWModel(_model_size, device="cpu", compute_type="int8")
                log.info(f"faster-whisper '{_model_size}' loaded, streaming mode active")
            except Exception as e:
                log.warning(f"faster-whisper load failed, falling back: {e}")
                _STREAMING_OK = False

        if _STREAMING_OK:
            SAMPLE_RATE  = int(getattr(mic, "SAMPLE_RATE", None) or 16000)
            CHUNK_MS     = 30
            CHUNK_FRAMES = int(SAMPLE_RATE * CHUNK_MS / 1000)
            SILENCE_MS_END = 300   # trailing silence -> treat phrase as done
            MAX_PHRASE_S   = 15

            pa = None; stream = None
            try:
                pa = _pyaudio.PyAudio()
                open_kwargs = dict(
                    format=_pyaudio.paInt16, channels=1, rate=SAMPLE_RATE,
                    input=True, frames_per_buffer=CHUNK_FRAMES)
                if getattr(mic, "device_index", None) is not None:
                    open_kwargs["input_device_index"] = mic.device_index
                stream = pa.open(**open_kwargs)

                self.status.emit("🎙 Ready — hold Ctrl to talk")
                log.info(f"Streaming VAD capture active @ {SAMPLE_RATE}Hz, "
                         f"energy_threshold={r.energy_threshold:.0f}")
                self._ready_evt.set()

                # Per-frame RMS energy, same scale sr uses for energy_threshold,
                # so the calibration done above is directly reusable here —
                # no separate VAD-specific calibration pass needed.
                def _frame_energy(frame_bytes):
                    arr = _np.frombuffer(frame_bytes, dtype=_np.int16).astype(_np.float32)
                    if arr.size == 0: return 0.0
                    return float(_np.sqrt(_np.mean(arr * arr)))

                buf = bytearray()
                in_phrase = False
                silence_ms = 0
                phrase_started_at = 0.0
                was_recording = False

                while not self._stop_evt.is_set():
                    now_recording = self._recording
                    if now_recording and not was_recording:
                        # Fresh PTT press — clear any stale buffered frames.
                        buf.clear(); in_phrase = False; silence_ms = 0
                    was_recording = now_recording

                    if not now_recording:
                        # Not holding PTT: still read+discard to keep the
                        # stream alive and avoid overflow, but don't buffer.
                        try: stream.read(CHUNK_FRAMES, exception_on_overflow=False)
                        except Exception: pass
                        self._stop_evt.wait(timeout=0.001)
                        continue

                    try:
                        frame = stream.read(CHUNK_FRAMES, exception_on_overflow=False)
                    except Exception as e:
                        log.warning(f"stream.read: {e}")
                        continue

                    energy = _frame_energy(frame)
                    is_speech = energy > r.energy_threshold

                    if is_speech:
                        if not in_phrase:
                            in_phrase = True
                            phrase_started_at = time.time()
                            self.status.emit("🔴 Listening…")
                        buf.extend(frame)
                        silence_ms = 0
                    elif in_phrase:
                        buf.extend(frame)   # keep a little trailing silence (natural)
                        silence_ms += CHUNK_MS

                    phrase_too_long = (in_phrase and
                        (time.time() - phrase_started_at) > MAX_PHRASE_S)
                    phrase_done = in_phrase and (
                        silence_ms >= SILENCE_MS_END or phrase_too_long or
                        not self._recording)   # PTT released -> finalize now

                    if phrase_done:
                        audio_bytes = bytes(buf)
                        buf.clear(); in_phrase = False; silence_ms = 0
                        if len(audio_bytes) > CHUNK_FRAMES * 2:  # skip near-empty
                            threading.Thread(
                                target=self._recognise_stream,
                                args=(fw_model, audio_bytes, SAMPLE_RATE),
                                daemon=True, name="recog_stream").start()

                try: stream.stop_stream(); stream.close()
                except Exception: pass
                try: pa.terminate()
                except Exception: pass

            except Exception:
                log.error(f"Streaming VAD capture failed, will not fall back "
                          f"mid-session:\n{traceback.format_exc()}")
                self.status.emit("⚠ Voice streaming error — see log")
                try:
                    if stream: stream.stop_stream(); stream.close()
                except Exception: pass
                try:
                    if pa: pa.terminate()
                except Exception: pass

        else:
            # ── Fallback: original batch speech_recognition pipeline ──
            audio_q = []            # list of (timestamp, audio) — see _cb below
            _rec_started_at = [0.0] # mutable box: wall-clock time recording began

            def _cb(recognizer, audio):
                if self._stop_evt.is_set():
                    return
                audio_q.append((time.time(), audio))
                log.info(f"_cb: phrase captured (recording={self._recording})")

            try:
                if self._stop_evt.is_set(): return
                stopper = r.listen_in_background(mic, _cb, phrase_time_limit=15)
                self._stopper = stopper
                self.status.emit("🎙 Ready — hold Ctrl to talk")
                log.info(f"listen_in_background active, energy={r.energy_threshold:.0f}")
                self._ready_evt.set()

                _released_at = 0.0
                _GRACE = 3.0

                while not self._stop_evt.is_set():
                    was_recording = self._recording
                    if self._recording and _rec_started_at[0] == 0.0:
                        _rec_started_at[0] = time.time()
                    if was_recording and not self._recording:
                        _released_at = time.time()

                    if audio_q and (self._recording or _released_at > 0.0):
                        ts, audio_obj = audio_q[0]
                        session_start = _rec_started_at[0] or ts
                        still_in_window = (
                            ts >= session_start - 0.5 and
                            (self._recording or (time.time() - _released_at) <= _GRACE)
                        )
                        if still_in_window:
                            audio_q.pop(0)
                            audio_q.clear()
                            _released_at = 0.0
                            _rec_started_at[0] = 0.0
                            log.info("drain: delivering phrase to recognizer")
                            threading.Thread(
                                target=self._recognise, args=(r, audio_obj),
                                daemon=True, name="recog").start()
                        else:
                            audio_q.pop(0)

                    if _released_at > 0.0 and (time.time() - _released_at) > _GRACE:
                        _released_at = 0.0
                        _rec_started_at[0] = 0.0

                    self._stop_evt.wait(timeout=0.03)

                try: stopper(wait_for_stop=False)
                except Exception: pass

            except Exception:
                log.error(f"VoiceEngine:\n{traceback.format_exc()}")
                self.status.emit("⚠ Mic error — see log")
                self._ready_evt.set()

    def _recognise_stream(self, fw_model, pcm16_bytes, sample_rate):
        """Transcribe one VAD-closed phrase using the already-warm
        faster-whisper model. No model loading happens here — fw_model
        was created once in run() before the capture loop started, which
        is what makes this fast: only inference time, no load time, on
        every single phrase."""
        if self._stop_evt.is_set(): return
        self.status.emit("🔍 Processing…")
        try:
            import numpy as _np
            arr = _np.frombuffer(pcm16_bytes, dtype=_np.int16).astype(_np.float32) / 32768.0
            if sample_rate != 16000:
                # faster-whisper expects 16kHz mono float32 — resample if
                # the mic's native rate differs (common on the 7400, which
                # often only opens at 44100/48000 per the calibration logic
                # above). Simple linear resample is fine for speech.
                ratio = 16000 / sample_rate
                new_len = int(len(arr) * ratio)
                if new_len > 0:
                    arr = _np.interp(
                        _np.linspace(0, len(arr), new_len, endpoint=False),
                        _np.arange(len(arr)), arr).astype(_np.float32)
            segments, _info = fw_model.transcribe(
                arr, language="en", beam_size=1, vad_filter=False,
                condition_on_previous_text=False)
            text = "".join(seg.text for seg in segments).strip()
        except Exception as e:
            log.warning(f"_recognise_stream: {e}")
            text = ""

        if self._stop_evt.is_set(): return
        if text and len(text) >= 2:
            text = text[0].upper() + text[1:]
            log.info(f"heard (stream): '{text}'")
            self.heard.emit(text)
        self.status.emit("🎙 Ready — hold Ctrl/Space to talk")


# ── System Audio Engine

# ── System Audio Engine (WASAPI loopback — captures speaker/display output) ──
class SystemAudioEngine(QThread):
    """Captures audio playing through speakers/display (WASAPI loopback).
    What you HEAR — not what the mic picks up. Works with Stereo Mix,
    WASAPI loopback devices, or any output capture device."""

    heard  = pyqtSignal(str)
    status = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._stop_evt  = threading.Event()
        self._ready_evt = threading.Event()
        self._recording = False

    def stop(self):          self._stop_evt.set()
    def start_capture(self): self._recording = True
    def stop_capture(self):  self._recording = False

    @staticmethod
    def find_loopback_device():
        """Find best WASAPI loopback / Stereo Mix device.
        Returns (device_index, device_name, sample_rate) or (None,None,None)."""
        if platform.system() != "Windows": return None, None, None
        try:
            import pyaudio
            _PA_LOCK.acquire()
            pa = pyaudio.PyAudio()
            wasapi_idx = None
            for i in range(pa.get_host_api_count()):
                info = pa.get_host_api_info_by_index(i)
                if "WASAPI" in info.get("name",""):
                    wasapi_idx = i; break

            candidates = []
            for i in range(pa.get_device_count()):
                dev  = pa.get_device_info_by_index(i)
                name = dev.get("name","")
                max_ch = dev.get("maxInputChannels", 0)
                if max_ch < 1: continue
                nl   = name.lower()
                rate = int(dev.get("defaultSampleRate", 44100))
                # Score by priority
                if dev.get("hostApi") == wasapi_idx:
                    if "loopback"    in nl: score = 100
                    elif "stereo mix" in nl: score = 90
                    elif "what u hear" in nl: score = 90
                    elif "output"     in nl: score = 60
                    elif "speaker"    in nl: score = 50
                    else: score = 10
                else:
                    if "stereo mix"  in nl: score = 80
                    elif "what u hear" in nl: score = 80
                    else: score = 0
                if score > 0:
                    candidates.append((score, i, name, rate))

            pa.terminate()
            _PA_LOCK.release()
            if not candidates: return None, None, None
            candidates.sort(reverse=True)
            _, idx, name, rate = candidates[0]
            log.info(f"Loopback: [{idx}] {name} @ {rate}Hz")
            return idx, name, rate
        except Exception as e:
            try: _PA_LOCK.release()
            except Exception: pass
            log.warning(f"Loopback detect: {e}")
            return None, None, None

    def run(self):
        log.info("SystemAudioEngine start")
        if platform.system() != "Windows":
            self.status.emit("⚠ System audio: Windows only")
            self._ready_evt.set(); return
        try:
            import pyaudio
            import speech_recognition as sr
        except ImportError:
            self.status.emit("⚠ pip install pyaudio SpeechRecognition")
            self._ready_evt.set(); return

        dev_idx, dev_name, dev_rate = self.find_loopback_device()
        if dev_idx is None:
            self.status.emit(
                "⚠ No loopback device — right-click speaker → Sounds → "
                "Recording → enable Stereo Mix")
            self._ready_evt.set(); return

        self.status.emit(f"🔊 Found: [{dev_idx}] {dev_name[:30]}")
        log.info(f"SystemAudio: [{dev_idx}] {dev_name} @ {dev_rate}Hz")

        r = sr.Recognizer()
        r.dynamic_energy_threshold = False
        r.energy_threshold         = 100   # low — clean speaker audio
        r.pause_threshold          = 1.0
        r.non_speaking_duration    = 0.6

        # Use speech_recognition's built-in Microphone with explicit device
        # This is the reliable path — no custom AudioSource needed
        try:
            mic = sr.Microphone(device_index=dev_idx, sample_rate=min(dev_rate, 16000))
        except Exception:
            mic = sr.Microphone(device_index=dev_idx)

        audio_q = []

        def _cb(recognizer, audio):
            # Same fix as VoiceEngine._cb above: never gate capture on
            # self._recording here — listen_in_background only calls this
            # after a phrase is fully assembled (post pause_threshold),
            # by which point self._recording may have already flipped,
            # silently dropping real speech. Always queue; let the
            # consumer loop decide whether to use it.
            if self._stop_evt.is_set(): return
            log.info("SystemAudio: audio captured")
            audio_q.append(audio)

        try:
            with mic as src:
                r.adjust_for_ambient_noise(src, duration=0.3)
                r.energy_threshold = max(50, min(r.energy_threshold, 300))
            # `with` exited -> stream closed; listen_in_background opens its own
            stopper = r.listen_in_background(mic, _cb, phrase_time_limit=30)
            self.status.emit(f"🔊 Listening to speakers [{dev_idx}] {dev_name[:20]}")
            self._ready_evt.set()

            while not self._stop_evt.is_set():
                if audio_q:
                    obj = audio_q.pop(0); audio_q.clear()
                    threading.Thread(
                        target=self._recog, args=(r, obj),
                        daemon=True, name="sysaudio_r").start()
                self._stop_evt.wait(0.05)

            try: stopper(wait_for_stop=True)
            except Exception: pass

        except Exception:
            log.error(f"SystemAudio:\n{traceback.format_exc()}")
            self.status.emit("⚠ System audio error — see log")
            self._ready_evt.set()
        finally:
            self.status.emit("")

    def _recog(self, r, audio):
        for lang in ["en-IN", "en-US"]:
            try:
                t = r.recognize_google(audio, language=lang)
                if t and len(t.strip()) > 1:
                    log.info(f"SystemAudio heard: {t[:60]}")
                    self.heard.emit(t.strip())
                    return
            except Exception: pass

# ── Live Dictation Engine — word-by-word streaming, Gboard-style ────
class LiveDictationEngine(QThread):
    """Streams partial transcription results into JARVIS's own input box
    as you speak, word by word — like Gboard's voice typing. Uses vosk
    (offline, free, genuinely streaming) instead of the PTT VoiceEngine's
    batch recognizer, since recognize_google()/Whisper only return text
    after a full phrase is captured, not incrementally while you talk."""
    partial = pyqtSignal(str)   # in-progress words, replace current line
    final   = pyqtSignal(str)   # a phrase vosk has committed to (on pause)
    status  = pyqtSignal(str)

    def __init__(self, mic_index=-1):
        super().__init__()
        self.mic_index = mic_index
        self._stop_evt = threading.Event()
        self._ready_evt = threading.Event()

    def stop(self):
        self._stop_evt.set()

    def run(self):
        log.info(f"LiveDictationEngine start — mic={self.mic_index}")
        try:
            from vosk import Model, KaldiRecognizer
            import pyaudio
        except ImportError:
            self.status.emit("⚠ pip install vosk pyaudio"); self._ready_evt.set(); return

        try:
            self.status.emit("⏳ Loading dictation model…")
            model = getattr(LiveDictationEngine, "_shared_model", None)
            if model is None:
                model = Model(lang="en-us")           # auto-downloads ~50MB on first use, cached after
                LiveDictationEngine._shared_model = model
        except Exception as e:
            log.error(f"vosk model load: {e}")
            self.status.emit(f"⚠ Model load failed: {str(e)[:40]}"); self._ready_evt.set(); return

        rate = 16000
        rec = KaldiRecognizer(model, rate)
        rec.SetWords(False)

        pa = None; stream = None
        try:
            pa = pyaudio.PyAudio()
            kw = {"format": pyaudio.paInt16, "channels": 1, "rate": rate,
                  "input": True, "frames_per_buffer": 4096}
            if self.mic_index is not None and self.mic_index >= 0:
                kw["input_device_index"] = self.mic_index
            stream = pa.open(**kw)
        except Exception as e:
            log.error(f"dictation mic open failed: {e}")
            self.status.emit(f"⚠ No mic: {str(e)[:40]}")
            self._ready_evt.set()
            if stream:
                try: stream.close()
                except Exception: pass
            if pa:
                try: pa.terminate()
                except Exception: pass
            return

        self.status.emit("🎙 Dictating — speak now")
        self._ready_evt.set()
        try:
            while not self._stop_evt.is_set():
                try:
                    data = stream.read(4096, exception_on_overflow=False)
                except Exception as e:
                    log.warning(f"dictation read: {e}"); break
                if rec.AcceptWaveform(data):
                    try:
                        res = json.loads(rec.Result())
                        txt = (res.get("text") or "").strip()
                        if txt: self.final.emit(txt)
                    except Exception: pass
                else:
                    try:
                        res = json.loads(rec.PartialResult())
                        txt = (res.get("partial") or "").strip()
                        if txt: self.partial.emit(txt)
                    except Exception: pass
        finally:
            try: stream.stop_stream(); stream.close()
            except Exception: pass
            try: pa.terminate()
            except Exception: pass
            log.info("LiveDictationEngine clean exit")
            self.status.emit("")

# ── OpenWhispr speech-to-text ─────────────────────────────────────
# The VoiceEngine / LiveDictationEngine classes above are the old PyAudio +
# SpeechRecognition versions (their mic capture was failing). openwhispr_stt.py
# provides drop-in replacements with the same signals and methods, built on the
# OpenWhispr architecture (whisper.cpp whisper-server + native Qt/WASAPI mic
# capture). If that file is missing the old classes simply stay in use.
try:
    if not IS_FROZEN: sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import openwhispr_stt as _ow_stt
    _ow_stt.init(log, load_cfg, _MIC_OPEN)
    VoiceEngine = _ow_stt.VoiceEngine
    LiveDictationEngine = _ow_stt.LiveDictationEngine
    AlwaysListenEngine = _ow_stt.AlwaysListenEngine
    SystemAudioEngine = _ow_stt.SystemAudioEngine      # loopback via pyaudiowpatch (plain pyaudio has none)
    log.info("OpenWhispr STT engine active")
except Exception:
    log.warning(f"OpenWhispr STT unavailable - using legacy mic engine:\n{traceback.format_exc()}")

# ── Global Hotkeys ────────────────────────────────────────────────

# ── Eye Contact Correction Engine ─────────────────────────────────────────
class GazeCorrectionEngine(QThread):
    """
    NVIDIA RTX Eye Contact equivalent — pure software, uses Dell Latitude 7400
    IR camera (Windows Hello face sensor) for sub-pixel pupil tracking.

    Full pipeline per frame:
    ┌─────────────────────────────────────────────────────────────────┐
    │ RGB Camera                    │ IR Camera (Dell 7400 built-in)  │
    │ ─────────────────             │ ─────────────────────────       │
    │ DNN face detect               │ CLAHE contrast enhance          │
    │ LBF 68-pt landmarks           │ Threshold → pupil blob          │
    │ solvePnP head pose            │ fitEllipse → sub-pixel centre   │
    │   (pitch/yaw/roll)            │                                 │
    │          │                    │          │                      │
    │          └────────────────────┘          │                      │
    │                     │                    │                      │
    │          Geometry-corrected gaze shift    │                      │
    │          (camera offset + head pitch/yaw) │                      │
    │                     │                                           │
    │          2D Gaussian displacement field warp                    │
    │          (vertical + horizontal, bilinear interpolation)        │
    │                     │                                           │
    │          OBS Virtual Camera output                              │
    └─────────────────────────────────────────────────────────────────┘

    IR advantage: NIR illumination makes pupil a near-perfect dark circle
    → thresholding achieves sub-pixel accuracy regardless of room lighting.
    Dell Latitude 7400 IR camera accessible as standard UVC at index 1–3.
    """

    frame_ready = pyqtSignal(object)
    status      = pyqtSignal(str)
    ir_status   = pyqtSignal(str)

    MODEL_DIR = Path.home() / ".wupd_models"
    PROTO_URL = ("https://raw.githubusercontent.com/opencv/opencv/master"
                 "/samples/dnn/face_detector/deploy.prototxt")
    CAFFE_URL = ("https://raw.githubusercontent.com/opencv/opencv_3rdparty"
                 "/dnn_samples_face_detector_20170830"
                 "/res10_300x300_ssd_iter_140000.caffemodel")
    LBF_URL   = ("https://raw.githubusercontent.com/kurnianggoro/GSOC2017"
                 "/master/data/lbfmodel.yaml")

    _net  = None   # shared DNN face detector
    _lbf  = None   # shared LBF landmark model (None=not loaded, "loading"=in progress)
    _haar = None   # built-in Haar cascade — instant, zero download

    LEFT_EYE  = list(range(36, 42))
    RIGHT_EYE = list(range(42, 48))

    _cnn = None          # eye-contact-cnn model (eyecontact/ folder), loaded on first use
    _cnn_off = False     # set if it can't load -> fall back to the gaussian warp below

    def _cnn_correct(self, out, pts, fid):
        """Redirect gaze with the eye-contact-cnn model. True = handled."""
        if GazeCorrectionEngine._cnn_off: return False
        try:
            if GazeCorrectionEngine._cnn is None:
                cfg = load_cfg()
                if not cfg.get("eyecontact_cnn", True):
                    GazeCorrectionEngine._cnn_off = True; return False
                if not IS_FROZEN: sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                from eyecontact.eye_cnn import EyeContactCNN
                GazeCorrectionEngine._cnn = EyeContactCNN(cfg)
                log.info("eye-contact CNN loaded")
            return GazeCorrectionEngine._cnn.correct(out, pts, self.strength, fid)
        except Exception:
            log.warning(f"eye-contact CNN unavailable, using gaussian warp:\n{traceback.format_exc()}")
            GazeCorrectionEngine._cnn_off = True
            return False

    # 3D face model for solvePnP head pose (canonical face, mm)
    FACE_3D = None  # initialised lazily in _head_pose
    FACE_2D_IDX = [30, 8, 45, 36, 54, 48]

    def __init__(self, cam_id=0, ir_cam_id=-1, strength=0.75, preview=True):
        super().__init__()
        self.cam_id    = cam_id
        self.ir_cam_id = ir_cam_id
        self.strength  = max(0.1, min(1.0, strength))
        self.preview   = preview
        self._stop     = threading.Event()

    def stop(self): self._stop.set()

    # ── Model management ─────────────────────────────────────────────

    def _dl(self, url, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        # A previous download that was interrupted (corporate proxy reset,
        # wifi drop, antivirus scan locking the file mid-write) leaves a
        # truncated file on disk. The old code treated any existing file
        # as "already downloaded" forever, so eye correction would never
        # load — permanently stuck on "Download failed" with no way to
        # self-heal short of the user manually deleting ~/.wupd_models/.
        # Minimum real size check: the smallest of the three model files
        # (deploy.prototxt) is still several KB; anything under 1KB is
        # almost certainly a truncated/empty write.
        if dest.exists():
            try:
                if dest.stat().st_size >= 1024:
                    return True
                log.warning(f"{dest.name} exists but is only "
                            f"{dest.stat().st_size} bytes — re-downloading")
                dest.unlink()
            except Exception:
                pass
        self.status.emit(f"⏳ Downloading {dest.name}…")
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            import urllib.request
            urllib.request.urlretrieve(url, str(tmp))
            if tmp.stat().st_size < 1024:
                raise IOError(f"downloaded file too small "
                               f"({tmp.stat().st_size} bytes)")
            tmp.replace(dest)   # atomic — never leaves a half-written dest
            return True
        except Exception as e:
            self.status.emit(f"⚠ Download failed: {dest.name}")
            log.warning(f"_dl {dest.name}: {e}")
            try:
                if tmp.exists(): tmp.unlink()
            except Exception: pass
            return False

    def _load_models(self):
        try:
            import cv2
        except ImportError:
            self.status.emit("⚠ pip install opencv-contrib-python")
            return False

        if GazeCorrectionEngine._haar is not None:
            return True   # already loaded

        # ── Tier 1: Haar cascade (built-in, zero download, instant) ─────
        haar_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        if os.path.exists(haar_path):
            try:
                GazeCorrectionEngine._haar = cv2.CascadeClassifier(haar_path)
                log.info("Haar cascade loaded (instant, built-in)")
                self.status.emit("✓ Face detector ready — camera active")
            except Exception as e:
                log.warning(f"Haar load: {e}")

        # ── Tier 2: DNN detector (~2MB, fast download) ───────────────────
        d = self.MODEL_DIR; d.mkdir(parents=True, exist_ok=True)
        proto_ok  = self._dl(self.PROTO_URL,  d/"face_deploy.prototxt")
        caffe_ok  = self._dl(self.CAFFE_URL,  d/"face_res10.caffemodel")
        if proto_ok and caffe_ok:
            try:
                GazeCorrectionEngine._net = cv2.dnn.readNetFromCaffe(
                    str(d/"face_deploy.prototxt"), str(d/"face_res10.caffemodel"))
                log.info("DNN face detector loaded")
            except Exception as e:
                log.warning(f"DNN load: {e}")

        # ── Tier 3: LBF landmarks (53MB) — download in background ────────
        if GazeCorrectionEngine._lbf is None:
            GazeCorrectionEngine._lbf = "loading"
            def _bg_lbf():
                try:
                    if not hasattr(cv2, 'face') or not hasattr(cv2.face, 'createFacemarkLBF'):
                        log.warning("LBF unavailable — need opencv-contrib-python")
                        GazeCorrectionEngine._lbf = None; return
                    if self._dl(self.LBF_URL, d/"lbfmodel.yaml"):
                        fm = cv2.face.createFacemarkLBF()
                        fm.loadModel(str(d/"lbfmodel.yaml"))
                        GazeCorrectionEngine._lbf = fm
                        self.status.emit("✓ 68-pt landmarks ready — full eye correction active")
                        log.info("LBF model loaded")
                    else:
                        GazeCorrectionEngine._lbf = None
                except Exception as e:
                    log.error(f"LBF load: {e}")
                    GazeCorrectionEngine._lbf = None
            threading.Thread(target=_bg_lbf, daemon=True, name="lbf_load").start()

        return GazeCorrectionEngine._haar is not None or GazeCorrectionEngine._net is not None

    # ── IR camera: sub-pixel pupil detection ─────────────────────────

    @staticmethod
    def _find_ir_cam(rgb_id):
        """Auto-detect IR camera. MSMF first (works on Dell E5470/most Windows laptops)."""
        import cv2, numpy as np
        backends = [cv2.CAP_MSMF, cv2.CAP_DSHOW, cv2.CAP_ANY] if platform.system()=="Windows" else [cv2.CAP_ANY]
        for idx in range(6):
            if idx == rgb_id: continue
            cap = None
            for b in backends:
                try:
                    c = cv2.VideoCapture(idx, b)
                    if c.isOpened():
                        ok, f = c.read()
                        if ok and f is not None: cap = c; break
                    c.release()
                except Exception: pass
            if cap is None: continue
            ok, frame = cap.read()
            if not ok or frame is None: cap.release(); continue
            if len(frame.shape) == 2:
                log.info(f"IR cam at {idx} (native grayscale)"); return cap, idx
            if frame.shape[2] >= 3:
                diff = float(np.mean(np.abs(frame[:,:,0].astype(int)-frame[:,:,1].astype(int))))
                if diff < 6.0:
                    log.info(f"IR cam at {idx} (equal-ch IR, diff={diff:.2f})"); return cap, idx
                try:
                    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
                    if float(np.mean(hsv[:,:,1])) < 15.0:
                        log.info(f"IR cam at {idx} (low-sat IR)"); return cap, idx
                except Exception: pass
            cap.release()
        return None, -1

    @staticmethod
    def _pupil_from_ir(ir_frame):
        """
        Sub-pixel pupil detection from IR camera frame.
        Dell Latitude 7400: active NIR illumination → pupil is DARK on bright sclera.
        Tries both dark-pupil and bright-pupil (corneal reflex) modes.
        Returns (cx, cy, radius) with sub-pixel accuracy via ellipse fitting, or None.
        """
        import cv2, numpy as np
        if ir_frame is None: return None
        gray = (cv2.cvtColor(ir_frame, cv2.COLOR_BGR2GRAY)
                if len(ir_frame.shape) == 3 else ir_frame.copy())

        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(4,4))
        gray  = clahe.apply(gray)
        H, W  = gray.shape

        best, best_score = None, 0.0

        for lo_pct, hi_pct, invert in [(25, 0, True), (0, 75, False)]:
            if invert:
                thresh = min(int(np.percentile(gray, lo_pct)) + 20, 80)
                _, th  = cv2.threshold(gray, thresh, 255, cv2.THRESH_BINARY_INV)
            else:
                thresh = max(int(np.percentile(gray, hi_pct)) - 20, 150)
                _, th  = cv2.threshold(gray, thresh, 255, cv2.THRESH_BINARY)

            k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3,3))
            k7 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7,7))
            th = cv2.morphologyEx(th, cv2.MORPH_OPEN,  k3)
            th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, k7)

            cnts,_ = cv2.findContours(
                th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for c in cnts:
                area  = cv2.contourArea(c)
                if area < 25 or area > W*H*0.12: continue
                perim = cv2.arcLength(c, True)
                if perim < 1: continue
                circ  = 4*np.pi*area/(perim*perim)
                if circ < 0.28: continue
                score = circ * min(area, 800)/800.0
                if score > best_score:
                    best_score = score
                    if len(c) >= 5:
                        try:
                            (ex,ey),(ew,eh),_ = cv2.fitEllipse(c)
                            best = (float(ex), float(ey),
                                    float(max(ew,eh)/2))
                            continue
                        except Exception: pass
                    M = cv2.moments(c)
                    if M["m00"] > 0:
                        best = (M["m10"]/M["m00"], M["m01"]/M["m00"],
                                float((area/np.pi)**0.5))
        return best

    # ── Head pose from landmarks (solvePnP) ──────────────────────────

    @staticmethod
    def _head_pose(landmarks, W, H):
        import numpy as np
        if GazeCorrectionEngine.FACE_3D is None:
            GazeCorrectionEngine.FACE_3D = np.array([
                [  0.0,    0.0,    0.0],
                [  0.0, -330.0,  -65.0],
                [-225.0,  170.0, -135.0],
                [ 225.0,  170.0, -135.0],
                [-150.0, -150.0, -125.0],
                [ 150.0, -150.0, -125.0],
            ], dtype=np.float32)
        """
        Estimate head pitch/yaw/roll from 68-point landmarks using solvePnP.
        This is the same technique NVIDIA uses internally to compensate for
        head rotation before applying gaze correction.
        Returns (pitch, yaw, roll) in degrees, or (0,0,0) on failure.
        """
        import cv2, numpy as np
        pts_2d = np.array(
            [landmarks[i] for i in GazeCorrectionEngine.FACE_2D_IDX],
            dtype=np.float32)
        focal = float(W)
        cam_m = np.array([[focal,0,W/2],[0,focal,H/2],[0,0,1]], np.float32)
        dist  = np.zeros((4,1), np.float32)
        ok, rvec, _ = cv2.solvePnP(
            GazeCorrectionEngine.FACE_3D, pts_2d, cam_m, dist,
            flags=cv2.SOLVEPNP_ITERATIVE)
        if not ok: return 0.0, 0.0, 0.0
        rmat,_ = cv2.Rodrigues(rvec)
        angles,_,_,_,_,_ = cv2.RQDecomp3x3(rmat)
        pitch, yaw, roll = angles
        return float(pitch), float(yaw), float(roll)

    # ── Geometry-corrected gaze shift ────────────────────────────────

    @staticmethod
    def _gaze_shift(eye_pts, head_pitch, head_yaw, H, strength):
        """
        Compute pixel shift for this eye using camera geometry + head pose.

        Dell Latitude 7400 spec:
          Camera offset: ~5.5cm above screen centre (measured from bezel)
          Typical viewing distance: 55-65cm

        The required upward eye correction =
          base_angle (camera offset) + pitch_bonus (if looking down)

        Horizontal correction only when head is significantly yawed
        (prevents over-correction for slight natural head tilt).
        """
        import numpy as np
        pts = np.array(eye_pts, dtype=np.float32)
        eye_h = float(pts[:,1].max() - pts[:,1].min())
        eye_w = float(pts[:,0].max() - pts[:,0].min())

        # Base vertical: camera is 5.5cm above screen, 60cm viewing distance
        base_deg   = float(np.degrees(np.arctan(5.5 / 60.0)))  # ≈5.24°

        # Pitch bonus: looking down means you need MORE upward correction
        # (when reading JARVIS text at bottom of screen, head naturally pitches)
        pitch_bonus = max(0.0, head_pitch) * 0.12 * strength

        total_deg  = base_deg + pitch_bonus
        shift_y    = total_deg * (eye_h / 30.0) * strength
        shift_y    = max(1.5, shift_y)

        # Horizontal: only correct when yaw > 5° (avoids micro-jitter)
        shift_x = 0.0
        if abs(head_yaw) > 5.0:
            shift_x = float(np.sign(head_yaw) * abs(head_yaw) * 0.04
                            * (eye_w / 40.0) * strength)
            shift_x = float(np.clip(shift_x, -7.0, 7.0))

        return shift_y, shift_x

    # ── 2D Gaussian displacement field warp ──────────────────────────

    @staticmethod
    def _gauss_warp(frame, cx, cy, eye_w, eye_h, shift_y, shift_x):
        """
        2D Gaussian warp — the core of NVIDIA's eye contact correction.
        Pulls source pixels from (shift_y down, shift_x sideways) so the
        iris appears to rotate toward the camera.
        scipy bilinear interpolation: no pixelation, no smearing.
        """
        try:
            from scipy.ndimage import map_coordinates
            import numpy as np
        except ImportError: return frame

        H, W   = frame.shape[:2]
        radius = max(14, int(eye_w * 0.92))
        sigma  = radius * 0.42

        y0=max(0,int(cy)-radius); y1=min(H,int(cy)+radius)
        x0=max(0,int(cx)-radius); x1=min(W,int(cx)+radius)
        hr=y1-y0; wr=x1-x0
        if hr<4 or wr<4: return frame

        ys=np.arange(y0,y1,dtype=np.float32)
        xs=np.arange(x0,x1,dtype=np.float32)
        gy,gx=np.meshgrid(ys,xs,indexing='ij')
        dist=np.sqrt((gy-cy)**2+(gx-cx)**2)
        wt=np.exp(-dist**2/(2*sigma**2))

        src_y=np.clip(gy+shift_y*wt, 0, H-1)
        src_x=np.clip(gx+shift_x*wt, 0, W-1)

        out=frame.copy()
        for c in range(frame.shape[2] if frame.ndim==3 else 1):
            ch=frame[:,:,c].astype(np.float32)
            wp=map_coordinates(ch,[src_y.ravel(),src_x.ravel()],
                               order=1,mode='nearest')
            out[y0:y1,x0:x1,c]=wp.reshape(hr,wr).astype(np.uint8)
        return out

    # ── Per-frame processing ─────────────────────────────────────────

    def _process(self, rgb_frame, ir_pupils):
        """Full pipeline per frame. Uses Haar→DNN→LBF progressively as they load."""
        import cv2, numpy as np
        net  = self._net
        fm   = self._lbf   # None, "loading", or real FacemarkLBF
        haar = self._haar
        H, W = rgb_frame.shape[:2]
        faces = []

        # Face detection: DNN preferred, Haar fallback
        if net is not None:
            try:
                blob = cv2.dnn.blobFromImage(rgb_frame,1.0,(300,300),(104,177,123))
                net.setInput(blob); dets = net.forward()
                for i in range(dets.shape[2]):
                    if float(dets[0,0,i,2]) < 0.30: continue  # lowered from 0.5
                    x1=int(dets[0,0,i,3]*W); y1=int(dets[0,0,i,4]*H)
                    x2=int(dets[0,0,i,5]*W); y2=int(dets[0,0,i,6]*H)
                    x1,y1=max(0,x1),max(0,y1); x2,y2=min(W,x2),min(H,y2)
                    if x2>x1 and y2>y1: faces.append((x1,y1,x2-x1,y2-y1))
            except Exception: pass

        if not faces and haar is not None:
            try:
                gray = cv2.cvtColor(rgb_frame, cv2.COLOR_BGR2GRAY)
                dets = haar.detectMultiScale(gray, 1.1, 5, minSize=(60,60))
                for (x,y,w,h) in dets:
                    faces.append((int(x),int(y),int(w),int(h)))
            except Exception: pass

        if not faces: return rgb_frame

        # LBF not yet loaded — draw face boxes to show camera is working
        if fm is None or fm == "loading":
            out = rgb_frame.copy()
            for (x,y,w,h) in faces:
                cv2.rectangle(out,(x,y),(x+w,y+h),(0,255,100),2)
                cv2.putText(out,"Face detected",(x,y-6),
                            cv2.FONT_HERSHEY_SIMPLEX,0.5,(0,255,100),1)
            return out

        ok,landmarks = fm.fit(rgb_frame, np.array(faces, dtype=np.int32))
        if not ok or landmarks is None: return rgb_frame

        out=rgb_frame.copy()
        for fid,lm in enumerate(landmarks):
            pts=lm[0]
            if len(pts)<48: continue
            if self._cnn_correct(out, pts, fid): continue     # eye-contact CNN handled this face
            lm_dict={i:pts[i] for i in range(len(pts))}

            # Head pose — compensates for reading posture / head tilt
            pitch,yaw,roll=self._head_pose(lm_dict,W,H)
            log.debug(f"Head pose: pitch={pitch:.1f}° yaw={yaw:.1f}°")

            for eye_idx in [self.LEFT_EYE, self.RIGHT_EYE]:
                eye_pts=[pts[i] for i in eye_idx]
                pts_arr=np.array(eye_pts,dtype=np.float32)
                lm_cx=float(pts_arr[:,0].mean())
                lm_cy=float(pts_arr[:,1].mean())

                # Prefer IR pupil if available and close to landmark position
                cx,cy=lm_cx,lm_cy
                if ir_pupils:
                    eye_w=float(pts_arr[:,0].max()-pts_arr[:,0].min())
                    best=None; best_d=9999.0
                    for (px,py,pr) in ir_pupils:
                        d=float(((px-lm_cx)**2+(py-lm_cy)**2)**0.5)
                        if d<best_d and d<eye_w*2.5:
                            best_d=d; best=(px,py,pr)
                    if best:
                        cx,cy=best[0],best[1]

                # Geometry-corrected shift with head pose
                eye_w=float(pts_arr[:,0].max()-pts_arr[:,0].min())
                eye_h=float(pts_arr[:,1].max()-pts_arr[:,1].min())
                shift_y,shift_x=self._gaze_shift(
                    eye_pts,pitch,yaw,H,self.strength)

                # 2D Gaussian warp
                out=self._gauss_warp(out,cx,cy,eye_w,eye_h,shift_y,shift_x)
        return out

    # ── Main thread ──────────────────────────────────────────────────

    def run(self):
        log.info(f"EyeContactEngine start cam={self.cam_id} ir={self.ir_cam_id}")
        try:
            import cv2, numpy as np
        except ImportError:
            self.status.emit("⚠ pip install opencv-python opencv-contrib-python")
            return
        try:
            from scipy.ndimage import map_coordinates
        except ImportError:
            self.status.emit("⚠ pip install scipy"); return

        self.status.emit("⏳ Loading face models…")
        # Load models in background — camera opens immediately, no wait
        _models_done = threading.Event()
        def _bg_models():
            ok = self._load_models()
            _models_done.set()
            if not ok:
                self.status.emit("⚠ Face models failed — check log")
        threading.Thread(target=_bg_models, daemon=True, name="model_load").start()

        flag=cv2.CAP_MSMF if platform.system()=="Windows" else cv2.CAP_ANY

        # On Dell Latitude 7400, IR cam (Windows Hello) registers at index 0,
        # RGB webcam at index 1. Auto-detect by checking frame channel variance.
        def _is_rgb_cam(cap_obj):
            """Return True if camera gives real colour frames (not IR grayscale)."""
            for _ in range(3):
                ok, f = cap_obj.read()
                if not ok or f is None: continue
                if f.ndim == 2: return False  # native grayscale = IR
                r_g = float(np.mean(np.abs(f[:,:,0].astype(int)-f[:,:,1].astype(int))))
                if r_g > 5.0: return True  # colour variance = RGB
            return False  # assume IR if all frames look grey

        cam_id_to_try = [self.cam_id] + [i for i in range(6) if i != self.cam_id]
        _cam_backends = [cv2.CAP_MSMF, cv2.CAP_DSHOW, cv2.CAP_ANY] if platform.system()=="Windows" else [cv2.CAP_ANY]
        cap = None
        for try_id in cam_id_to_try:
            if cap: break
            for _b in _cam_backends:
                try:
                    c = cv2.VideoCapture(try_id, _b)
                    if not c.isOpened(): c.release(); continue
                    ok_t, _ = c.read()
                    if not ok_t: c.release(); continue
                    if _is_rgb_cam(c):
                        cap = c
                        if try_id != self.cam_id or _b != _cam_backends[0]:
                            log.info(f"RGB cam at [{try_id}] backend={_b}")
                            self.status.emit(f"📷 Camera found at index {try_id}")
                        break
                    c.release()
                except Exception: pass

        if cap is None:
            # Last resort: any camera that opens and reads
            for try_id in range(6):
                for _b in _cam_backends:
                    try:
                        c = cv2.VideoCapture(try_id, _b)
                        if c.isOpened():
                            ok_t, _ = c.read()
                            if ok_t: cap = c; break
                        c.release()
                    except Exception: pass
                if cap: break

        if cap is None:
            self.status.emit("⚠ No webcam found — check camera in Device Manager"); return

        W=int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        H=int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        FPS=cap.get(cv2.CAP_PROP_FPS) or 30.0

        # IR camera init
        ir_cap=None; ir_idx=-1
        if platform.system()=="Windows":
            ir_id=self.ir_cam_id
            if ir_id == -2:   # explicitly disabled
                self.ir_status.emit("ℹ IR camera disabled")
            elif ir_id >= 0:
                # Try the user's explicit index through the SAME backend
                # cascade _find_ir_cam uses (MSMF, then DSHOW, then ANY).
                # The old code only tried MSMF here, so a Dell 7400 whose
                # IR sensor only grabs cleanly via DSHOW would silently
                # fail to open even though auto-detect works fine.
                for _b in _cam_backends:
                    try:
                        _c = cv2.VideoCapture(ir_id, _b)
                        if _c.isOpened():
                            _ok_ir, _ = _c.read()
                            if _ok_ir:
                                ir_cap = _c; ir_idx = ir_id; break
                        _c.release()
                    except Exception: pass
            if ir_cap is None and ir_id != -2:
                ir_cap,ir_idx=self._find_ir_cam(self.cam_id)

        if ir_cap is not None:
            self.ir_status.emit(f"✓ IR cam [{ir_idx}] active — sub-pixel tracking")
            self.status.emit(
                f"🎥 {W}×{H} + IR [{ir_idx}] — head-pose-corrected gaze")
        else:
            self.ir_status.emit("ℹ No IR cam — RGB landmark tracking only")
            self.status.emit(f"🎥 {W}×{H} @ {int(FPS)}fps — RGB mode")

        # OBS Virtual Camera
        vcam=None
        if platform.system()=="Windows":
            for _attempt in range(1):
                try:
                    import pyvirtualcam
                    vcam=pyvirtualcam.Camera(
                        width=W,height=H,fps=max(15,min(int(FPS),60)),
                        fmt=pyvirtualcam.PixelFormat.BGR,
                        backend="obs")
                    self.status.emit(f"📷 Virtual cam: {vcam.device}")
                    log.info(f"Virtual cam OK: {vcam.device}")
                except Exception as e1:
                    try:
                        import pyvirtualcam
                        vcam=pyvirtualcam.Camera(
                            width=W,height=H,fps=max(15,min(int(FPS),60)),
                            fmt=pyvirtualcam.PixelFormat.BGR)
                        self.status.emit(f"📷 Virtual cam: {vcam.device}")
                    except Exception as e2:
                        log.warning(f"pyvirtualcam failed: {e2}")
                        vcam=None
                        self.status.emit("📷 No virtual cam (OBS driver needed)")

        cursor_eraser=getattr(self,"_cursor_eraser",None)
        _frame_n = 0

        try:
            while not self._stop.is_set():
                ok,frame=cap.read()
                if not ok: self._stop.wait(0.03); continue
                frame=cv2.flip(frame,1)
                _frame_n += 1

                # Always emit raw frame to preview so user sees camera immediately
                if self.preview and _frame_n % 2 == 0:
                    try:
                        _sm = cv2.resize(frame,(320,240))
                        _rg = cv2.cvtColor(_sm,cv2.COLOR_BGR2RGB)
                        _qi = QImage(_rg.tobytes(),320,240,320*3,QImage.Format.Format_RGB888)
                        self.frame_ready.emit(_qi.copy())
                    except Exception: pass

                # Run correction only once models are available
                if not _models_done.is_set():
                    self._stop.wait(0.033); continue

                # IR pupil detection
                ir_pupils=[]
                if ir_cap is not None:
                    ok_ir,ir_f=ir_cap.read()
                    if ok_ir:
                        ir_f=cv2.flip(ir_f,1)
                        if ir_f.shape[:2]!=(H,W):
                            ir_f=cv2.resize(ir_f,(W,H))
                        p=self._pupil_from_ir(ir_f)
                        if p: ir_pupils.append(p)

                corrected=self._process(frame,ir_pupils)

                if cursor_eraser is not None:
                    corrected=cursor_eraser.erase_cursor_from_frame(corrected)

                if vcam is not None:
                    try: vcam.send(corrected); vcam.sleep_until_next_frame()
                    except Exception: pass

                # Overwrite raw preview with corrected output
                if self.preview:
                    try:
                        small=cv2.resize(corrected,(320,240))
                        rgb=cv2.cvtColor(small,cv2.COLOR_BGR2RGB)
                        qi=QImage(rgb.tobytes(),320,240,320*3,QImage.Format.Format_RGB888)
                        self.frame_ready.emit(qi.copy())
                    except Exception: pass
        finally:
            cap.release()
            if ir_cap:
                try: ir_cap.release()
                except Exception: pass
            if vcam:
                try: vcam.close()
                except Exception: pass
            self.status.emit("")
            self.ir_status.emit("")
            log.info("EyeContactEngine stopped")


# ── Cursor Auto-Hide (screen-share detection via process list) ─────
class CursorAutoHide(QThread):
    """Detects screen-sharing apps and hides cursor in the virtual camera feed only.
    The user's own cursor stays visible — cursor is hidden ONLY from what others see.
    Uses GetCursorPos + compositing a black circle over the cursor position in the
    vcam frame, so the cursor disappears from the shared video but not locally."""
    status_changed = pyqtSignal(str)

    WATCHED = {
        "zoom.exe", "zoomwebviewhost.exe",
        "teams.exe", "ms-teams.exe",
        "webex.exe", "ciscowebexstart.exe",
        "slack.exe", "discord.exe",
        "chrome.exe", "msedge.exe",
        "obs64.exe", "obs.exe",
    }

    def __init__(self):
        super().__init__()
        self._stop    = threading.Event()
        self._enabled = threading.Event()
        self.sharing  = False   # True when a sharing app is detected

    def enable(self):  self._enabled.set()
    def disable(self):
        self._enabled.clear()
        self.sharing = False
        self.status_changed.emit("visible")

    def stop(self):
        self.disable(); self._stop.set()

    def erase_cursor_from_frame(self, frame):
        """Paint a skin-tone blend patch over the cursor location in the vcam frame.
        Called by GazeCorrectionEngine to erase the cursor from the output."""
        if not self.sharing or not self._enabled.is_set(): return frame
        if platform.system() != "Windows": return frame
        try:
            import ctypes
            class POINT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
            pt = POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            cx, cy = pt.x, pt.y
            # Map screen coords to frame coords (approximate — assumes full-screen capture)
            H, W = frame.shape[:2]
            import ctypes as ct
            sw = ct.windll.user32.GetSystemMetrics(0)
            sh = ct.windll.user32.GetSystemMetrics(1)
            fx = int(cx * W / max(sw, 1))
            fy = int(cy * H / max(sh, 1))
            r = 12
            import cv2
            # Sample surrounding skin tone and paint over cursor
            x1,y1 = max(0,fx-r),max(0,fy-r)
            x2,y2 = min(W,fx+r),min(H,fy+r)
            if x2>x1 and y2>y1:
                # Take a 4px border sample to estimate background colour
                border_patch = frame[max(0,y1-4):y1, x1:x2]
                bg = frame[y1:y2, x1:x2].copy()
                if border_patch.size > 0:
                    import numpy as np
                    fill = np.mean(border_patch.reshape(-1,3), axis=0).astype(np.uint8)
                    bg[:] = fill
                frame = frame.copy()
                frame[y1:y2, x1:x2] = cv2.GaussianBlur(bg, (7,7), 0)
        except Exception: pass
        return frame

    def run(self):
        log.info("CursorAutoHide polling start")
        while not self._stop.is_set():
            if self._enabled.is_set():
                try:
                    running = {p.info["name"].lower()
                               for p in psutil.process_iter(["name"])
                               if p.info.get("name")}
                    was = self.sharing
                    self.sharing = bool(running & self.WATCHED)
                    if self.sharing != was:
                        status = "hidden" if self.sharing else "visible"
                        self.status_changed.emit(status)
                        log.info(f"Cursor-in-vcam: {status}")
                except Exception as e:
                    log.debug(f"CursorAutoHide: {e}")
            self._stop.wait(timeout=3.0)
        log.info("CursorAutoHide stopped")


# ── Tools Panel Dialog ─────────────────────────────────────────────
class ToolsPanel(QDialog):
    """Floating panel with Eye Contact Correction + Auto Cursor-Hide controls."""

    PANEL_SS = """
        QDialog   { background:#0a0e14; color:#e6edf3; }
        QGroupBox { background:#0d1117; border:1px solid #21262d; border-radius:6px;
                    margin-top:8px; padding:6px; font-size:10px; color:#484f58; }
        QGroupBox::title { subcontrol-origin:margin; left:8px; color:#484f58; }
        QLabel    { color:#c9d1d9; font-size:10px; }
        QCheckBox { color:#c9d1d9; font-size:10px; spacing:6px; }
        QCheckBox::indicator { width:14px; height:14px; border:1px solid #30363d;
                               border-radius:3px; background:#161b22; }
        QCheckBox::indicator:checked { background:#00ff88; border-color:#00ff88; }
        QPushButton { background:#161b22; color:#e6edf3; border:1px solid #30363d;
                      border-radius:5px; padding:5px 12px; font-size:10px; }
        QPushButton:hover  { border-color:#00ff88; color:#00ff88; }
        QPushButton:checked{ background:#001a10; border-color:#00ff88; color:#00ff88; }
        QSlider::groove:horizontal { background:#21262d; height:4px; border-radius:2px; }
        QSlider::handle:horizontal { background:#00ff88; width:12px; height:12px;
                                     margin:-4px 0; border-radius:6px; }
        QSlider::sub-page:horizontal{ background:#00ff88; border-radius:2px; }
    """

    def __init__(self, parent, gaze_engine, cursor_auto):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Dialog |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool)
        self.setWindowTitle("👁  Gaze & Cursor Tools")
        self.setSizeGripEnabled(True)
        self.setMinimumSize(400, 500)
        self.resize(440, 660)
        self.setStyleSheet(self.PANEL_SS)
        self._gaze   = gaze_engine
        self._cursor = cursor_auto
        self._build()

    def showEvent(self, e):
        super().showEvent(e)
        if platform.system() == "Windows":
            try:
                import ctypes
                u32 = _win32_user32(); dwm = ctypes.windll.dwmapi
                hwnd = int(self.winId())
                try: u32.SetWindowDisplayAffinity(hwnd, _capture_affinity())
                except Exception: pass
                try:
                    v = ctypes.c_int(0)  # uncloak — window must be visible to user
                    dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd),
                        ctypes.c_int(13), ctypes.byref(v), ctypes.sizeof(v))
                except Exception: pass
                GWL_EXSTYLE=-20; WS_EX_TOOLWINDOW=0x80; WS_EX_APPWINDOW=0x40000
                style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                u32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                                   (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
            except Exception: pass

    def _build(self):
        vl = QVBoxLayout(self); vl.setSpacing(8); vl.setContentsMargins(12,12,12,12)
        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{border:none;background:transparent;}")
        inner = QWidget(); inner_vl = QVBoxLayout(inner); inner_vl.setSpacing(8)
        scroll.setWidget(inner); vl.addWidget(scroll)

        SS_GROUP = ("QGroupBox{background:#0d1117;border:1px solid #21262d;"
                    "border-radius:6px;margin-top:8px;padding:6px;font-size:10px;color:#484f58;}"
                    "QGroupBox::title{subcontrol-origin:margin;left:8px;color:#484f58;}")
        SS_BTN_G = ("QPushButton{background:#001a10;color:#00ff88;border:1px solid #00ff88;"
                    "border-radius:5px;padding:6px 14px;font-size:11px;font-weight:bold;}"
                    "QPushButton:checked{background:#00ff88;color:#000;}"
                    "QPushButton:hover{background:#003320;}")
        SS_BTN   = ("QPushButton{background:#161b22;color:#c9d1d9;border:1px solid #30363d;"
                    "border-radius:4px;padding:4px 10px;font-size:10px;}"
                    "QPushButton:hover{border-color:#00ff88;color:#00ff88;}")
        SS_HINT  = "color:#484f58;font-size:9px;"
        SS_INFO  = ("color:#1a4030;font-size:9px;background:#001a10;"
                    "border:1px solid #0a3320;border-radius:4px;padding:4px;")
        SS_OK    = "color:#00ff88;font-size:9px;"
        SS_COMBO = ("QComboBox{background:#161b22;color:#c9d1d9;border:1px solid #21262d;"
                    "border-radius:4px;padding:3px 6px;}QComboBox::drop-down{border:none;}"
                    "QComboBox QAbstractItemView{background:#161b22;color:#c9d1d9;}")

        # ── 1. Eye Contact Correction ─────────────────────────────
        gc = QGroupBox("👁  EYE CONTACT CORRECTION"); gc.setStyleSheet(SS_GROUP)
        gcl = QVBoxLayout(gc); gcl.setSpacing(5)

        gcl.addWidget(QLabel(
            "Auto-detects your webcam + Dell Latitude 7400 IR camera.\n"
            "Uses 68-point face landmarks + solvePnP head pose + Gaussian\n"
            "warp to make your eyes look directly at the camera lens.",
            styleSheet=SS_HINT))

        self.vcam_status = QLabel("● Virtual camera: checking…", styleSheet=SS_HINT)
        gcl.addWidget(self.vcam_status)

        self.ir_status_lbl = QLabel("● IR camera: not started", styleSheet=SS_HINT)
        gcl.addWidget(self.ir_status_lbl)

        # Auto-detect button
        detect_row = QHBoxLayout()
        detect_btn = QPushButton("🔍 Auto-detect cameras"); detect_btn.setStyleSheet(SS_BTN)
        detect_btn.clicked.connect(self._auto_detect_cameras)
        detect_row.addWidget(detect_btn); detect_row.addStretch()
        gcl.addLayout(detect_row)

        # Manual override (collapsed by default)
        manual_row = QHBoxLayout()
        manual_row.addWidget(QLabel("RGB:", styleSheet="color:#484f58;font-size:9px;"))
        self.cam_combo = QComboBox(); self.cam_combo.setStyleSheet(SS_COMBO)
        for i in range(4): self.cam_combo.addItem(f"Cam {i}", i)
        manual_row.addWidget(self.cam_combo)
        manual_row.addWidget(QLabel("IR:", styleSheet="color:#484f58;font-size:9px;"))
        self.ir_combo = QComboBox(); self.ir_combo.setStyleSheet(SS_COMBO)
        self.ir_combo.addItem("Auto", -1)
        for i in range(4): self.ir_combo.addItem(f"Cam {i}", i)
        self.ir_combo.addItem("Off", -2)
        manual_row.addWidget(self.ir_combo)
        gcl.addLayout(manual_row)

        # Strength
        s_row = QHBoxLayout()
        s_row.addWidget(QLabel("Strength:", styleSheet="color:#484f58;font-size:9px;"))
        self.str_sl = QSlider(Qt.Orientation.Horizontal)
        self.str_sl.setRange(10, 100); self.str_sl.setValue(75)
        self.str_val = QLabel("75%", styleSheet=SS_OK)
        self.str_val.setFixedWidth(32)
        self.str_sl.valueChanged.connect(lambda v: (
            self.str_val.setText(f"{v}%"),
            setattr(self._gaze, "strength", v/100.0) if self._gaze else None))
        s_row.addWidget(self.str_sl); s_row.addWidget(self.str_val)
        gcl.addLayout(s_row)

        # Preview
        self.preview_lbl = QLabel("Preview — start correction to see feed")
        self.preview_lbl.setFixedSize(320, 240)
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_lbl.setStyleSheet("background:#000;border:1px solid #21262d;"
                                       "border-radius:4px;color:#484f58;font-size:9px;")
        gcl.addWidget(self.preview_lbl, alignment=Qt.AlignmentFlag.AlignCenter)

        self.gaze_status = QLabel("", styleSheet=SS_HINT)
        gcl.addWidget(self.gaze_status)

        self.gaze_btn = QPushButton("▶ Start Eye Correction"); self.gaze_btn.setCheckable(True)
        self.gaze_btn.setStyleSheet(SS_BTN_G); self.gaze_btn.toggled.connect(self._toggle_gaze)
        gcl.addWidget(self.gaze_btn)
        inner_vl.addWidget(gc)

        # ── 2. System Audio Capture ───────────────────────────────
        sa = QGroupBox("🔊  SYSTEM AUDIO  (Capture speaker/display audio)")
        sa.setStyleSheet(SS_GROUP)
        sal = QVBoxLayout(sa); sal.setSpacing(5)
        sal.addWidget(QLabel(
            "Captures audio playing through your speakers/display.\n"
            "Transcribes Zoom/Teams calls, videos, presentations — anything\n"
            "you HEAR — and sends it to JARVIS as if you typed it.",
            styleSheet=SS_HINT))

        self.sa_dev_lbl = QLabel("● Loopback device: not detected", styleSheet=SS_HINT)
        sal.addWidget(self.sa_dev_lbl)

        sa_detect = QPushButton("🔍 Detect Loopback Device"); sa_detect.setStyleSheet(SS_BTN)
        sa_detect.clicked.connect(self._detect_loopback)
        sal.addWidget(sa_detect)

        sa_note = QLabel("ℹ  If not detected: right-click speaker icon → Sounds → Recording\n"
                         "   → enable 'Stereo Mix' or 'What U Hear'")
        sa_note.setStyleSheet(SS_INFO); sal.addWidget(sa_note)

        self.sa_btn = QPushButton("▶ Start System Audio Capture")
        self.sa_btn.setCheckable(True); self.sa_btn.setStyleSheet(SS_BTN_G)
        self.sa_btn.toggled.connect(self._toggle_sys_audio)
        sal.addWidget(self.sa_btn)
        inner_vl.addWidget(sa)

        # ── 3. Auto Cursor-Hide ───────────────────────────────────
        ch = QGroupBox("🖱  AUTO CURSOR-HIDE  (Screen Share Detection)")
        ch.setStyleSheet(SS_GROUP)
        chl = QVBoxLayout(ch); chl.setSpacing(5)
        chl.addWidget(QLabel(
            "Hides your cursor in the virtual camera output when Zoom, Teams,\n"
            "Meet, Webex, Slack, Discord, or OBS is detected running.\n"
            "Your screen cursor stays visible — only hidden from what others see.",
            styleSheet=SS_HINT))
        self.cursor_status = QLabel("Status: off", styleSheet=SS_HINT)
        chl.addWidget(self.cursor_status)
        self.cursor_btn = QPushButton("▶ Enable Auto Cursor-Hide")
        self.cursor_btn.setCheckable(True); self.cursor_btn.setStyleSheet(SS_BTN_G)
        self.cursor_btn.toggled.connect(self._toggle_cursor_auto)
        chl.addWidget(self.cursor_btn)
        inner_vl.addWidget(ch)

        inner_vl.addStretch()

        # ── Connect signals (only if engine exists) ───────────────
        if self._gaze:
            try:
                self._gaze.frame_ready.connect(self._show_frame)
                self._gaze.status.connect(self.gaze_status.setText)
                if hasattr(self._gaze, "ir_status"):
                    self._gaze.ir_status.connect(self.ir_status_lbl.setText)
            except Exception: pass
        self._cursor.status_changed.connect(self._on_cursor_status)

        # Auto-detect on open
        QTimer.singleShot(500, self._auto_detect_cameras)
        QTimer.singleShot(500, self._detect_loopback)


    def _toggle_gaze(self, on):
        if on:
            cam_id   = self.cam_combo.currentData()
            ir_val   = self.ir_combo.currentData()
            ir_id    = ir_val   # -1=auto, -2=disabled, 0-3=explicit
            strength = self.str_sl.value() / 100.0
            if self._gaze and self._gaze.isRunning():
                try:
                    self._gaze.frame_ready.disconnect(self._show_frame)
                    self._gaze.status.disconnect(self.gaze_status.setText)
                    self._gaze.ir_status.disconnect(self.ir_status_lbl.setText)
                except Exception: pass
                self._gaze.stop()
            self._gaze = GazeCorrectionEngine(
                cam_id=cam_id, ir_cam_id=ir_id, strength=strength)
            if self._cursor and self._cursor.isRunning():
                self._gaze._cursor_eraser = self._cursor
            self._gaze.frame_ready.connect(self._show_frame)
            self._gaze.status.connect(self.gaze_status.setText)
            self._gaze.ir_status.connect(self.ir_status_lbl.setText)
            self._gaze.start()
            self.gaze_btn.setText("■ Stop Eye Contact Correction")
        else:
            if self._gaze and self._gaze.isRunning():
                try:
                    self._gaze.frame_ready.disconnect(self._show_frame)
                    self._gaze.status.disconnect(self.gaze_status.setText)
                    self._gaze.ir_status.disconnect(self.ir_status_lbl.setText)
                except Exception: pass
                self._gaze.stop()
            self.preview_lbl.setText("Preview will appear here when active")
            self.ir_status_lbl.setText("IR: not started")
            self.gaze_btn.setText("▶ Start Eye Contact Correction")

    def _auto_detect_cameras(self):
        """Auto-detect RGB + IR cameras. Updates dropdowns and status labels."""
        self.gaze_status.setText("🔍 Scanning cameras…")
        self.ir_status_lbl.setText("● IR camera: scanning…")

        def _scan():
            try:
                import cv2
            except ImportError:
                QTimer.singleShot(0, lambda: self.gaze_status.setText("⚠ pip install opencv-python"))
                return

            flag = cv2.CAP_MSMF if platform.system() == "Windows" else cv2.CAP_ANY
            rgb_idx = 0; ir_idx = -1
            found_rgb = []; found_ir = []

            for i in range(5):
                cap = cv2.VideoCapture(i, flag)
                if not cap.isOpened(): continue
                ok, frame = cap.read()
                cap.release()
                if not ok: continue
                if len(frame.shape) == 3:
                    import numpy as np
                    diff = float(np.mean(np.abs(
                        frame[:,:,0].astype(int)-frame[:,:,1].astype(int))))
                    if diff < 4.0:
                        found_ir.append(i)
                    else:
                        found_rgb.append(i)
                else:
                    found_ir.append(i)

            if found_rgb: rgb_idx = found_rgb[0]
            if found_ir:  ir_idx  = found_ir[0]

            def _apply():
                # Update combos
                for combo, val, label in [
                    (self.cam_combo, rgb_idx, "RGB"),
                    (self.ir_combo,  ir_idx,  "IR")]:
                    for j in range(combo.count()):
                        if combo.itemData(j) == val:
                            combo.setCurrentIndex(j); break

                rgb_str = f"Cam {rgb_idx}" if found_rgb else "none"
                ir_str  = f"Cam {ir_idx} (IR)"  if found_ir  else "none (using RGB fallback)"
                self.gaze_status.setText(f"● RGB: {rgb_str}")
                self.ir_status_lbl.setText(f"● IR: {ir_str}")

                # Check virtual camera
                try:
                    import pyvirtualcam
                    self.vcam_status.setText("● Virtual camera: OBS driver ✓ ready")
                    self.vcam_status.setStyleSheet("color:#00ff88;font-size:9px;")
                except Exception:
                    self.vcam_status.setText("● Virtual camera: OBS not installed (run install.bat)")
                    self.vcam_status.setStyleSheet("color:#ff6600;font-size:9px;")

            QTimer.singleShot(0, _apply)

        threading.Thread(target=_scan, daemon=True, name="cam_scan").start()

    def _detect_loopback(self):
        """Auto-detect WASAPI loopback device for system audio capture."""
        self.sa_dev_lbl.setText("● Loopback: scanning…")
        def _scan():
            idx, name, rate = SystemAudioEngine.find_loopback_device()
            if idx is not None:
                msg = f"● Loopback: [{idx}] {name[:30]} @ {rate}Hz"
                col = "color:#00ff88;font-size:9px;"
            else:
                msg = ("● Loopback: not found — right-click speaker → Sounds "
                       "→ Recording → enable 'Stereo Mix'")
                col = "color:#ff6600;font-size:9px;"
            QTimer.singleShot(0, lambda: (
                self.sa_dev_lbl.setText(msg),
                self.sa_dev_lbl.setStyleSheet(col)))
        threading.Thread(target=_scan, daemon=True, name="lb_scan").start()

    def _toggle_sys_audio(self, on):
        """Start/stop system audio capture and transcription."""
        parent = self.parent()
        if on:
            engine = getattr(parent, "_sys_audio", None)
            if engine is None or not engine.isRunning():
                engine = SystemAudioEngine()
                engine.heard.connect(parent._on_voice if hasattr(parent,"_on_voice") else lambda t: None)
                engine.status.connect(self.sa_dev_lbl.setText)
                setattr(parent, "_sys_audio", engine)
                engine.start()
                # Give it a moment then start capture
                QTimer.singleShot(2000, engine.start_capture)
            self.sa_btn.setText("■ Stop System Audio Capture")
        else:
            engine = getattr(parent, "_sys_audio", None)
            if engine:
                engine.stop_capture()
                engine.stop()
                setattr(parent, "_sys_audio", None)
            self.sa_btn.setText("▶ Start System Audio Capture")

    def _toggle_cursor_auto(self, on):
        if on:
            if not self._cursor.isRunning(): self._cursor.start()
            self._cursor.enable()
            if self._gaze and self._gaze.isRunning():
                self._gaze._cursor_eraser = self._cursor
            self.cursor_btn.setText("■ Disable Auto Cursor-Hide")
        else:
            self._cursor.disable()
            if self._gaze: self._gaze._cursor_eraser = None
            self.cursor_btn.setText("▶ Enable Auto Cursor-Hide")

    def _show_frame(self, qi):
        from PyQt6.QtGui import QPixmap
        px = QPixmap.fromImage(qi)
        self.preview_lbl.setPixmap(
            px.scaled(self.preview_lbl.width(), self.preview_lbl.height(),
                      Qt.AspectRatioMode.KeepAspectRatio,
                      Qt.TransformationMode.SmoothTransformation))
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def _on_cursor_status(self, s):
        msgs = {"hidden":"🖱 Cursor hidden (sharing detected)",
                "visible":"🖱 Cursor visible (no sharing detected)",
                "off":"Status: off"}
        self.cursor_status.setText(msgs.get(s, s))

    def closeEvent(self, e):
        try:
            if self._gaze:
                try: self._gaze.frame_ready.disconnect(self._show_frame)
                except Exception: pass
                try: self._gaze.status.disconnect(self.gaze_status.setText)
                except Exception: pass
                try: self._gaze.ir_status.disconnect(self.ir_status_lbl.setText)
                except Exception: pass
        except Exception: pass
        try: self._cursor.status_changed.disconnect(self._on_cursor_status)
        except Exception: pass
        if self._gaze and self._gaze.isRunning(): self._gaze.stop()
        e.accept()


class GlobalHotkeys(threading.Thread):
    def __init__(self, on_toggle, on_ptt_start, on_ptt_stop, on_submit,
                 on_hard_quit, on_focus, on_clickthrough, on_cursor_toggle=None,
                 on_opacity_up=None, on_opacity_down=None,
                 is_typing_fn=None, is_visible_fn=None, on_mute=None, on_unmute=None):
        super().__init__(daemon=True)
        self.on_toggle       = on_toggle
        self.on_ptt_start    = on_ptt_start
        self.on_ptt_stop     = on_ptt_stop
        self.on_mute         = on_mute   or (lambda: None)   # hold Shift/Space = stop capturing while I talk
        self.on_unmute       = on_unmute or (lambda: None)   # release = capture again
        self.on_submit       = on_submit
        self.on_hard_quit    = on_hard_quit     # Ctrl+Shift+Q
        self.on_focus        = on_focus          # Page Up
        self.on_clickthrough = on_clickthrough   # ~  tilde
        self.on_cursor_toggle = on_cursor_toggle or (lambda: None)   # Ctrl+Shift+M
        self.on_opacity_up   = on_opacity_up   or (lambda: None)     # Ctrl+=
        self.on_opacity_down = on_opacity_down or (lambda: None)     # Ctrl+-
        self.is_typing   = is_typing_fn  or (lambda: False)
        self.is_visible  = is_visible_fn or (lambda: True)
        def _safe(fn, nm, default=None):
            def w(*a, **k):
                try: return fn(*a, **k)
                except Exception:
                    log.error(f"hotkey callback {nm}:\n{traceback.format_exc()}")
                    return default
            return w
        for _n in ("on_toggle","on_ptt_start","on_ptt_stop","on_submit","on_hard_quit","on_focus",
                   "on_clickthrough","on_cursor_toggle","on_opacity_up","on_opacity_down","on_mute","on_unmute"):
            setattr(self, _n, _safe(getattr(self, _n), _n))
        self.is_typing  = _safe(self.is_typing,  "is_typing",  False)
        self.is_visible = _safe(self.is_visible, "is_visible", True)

    def _jarvis_fg(self):
        try:
            import ctypes; u32 = ctypes.windll.user32
            fg = u32.GetForegroundWindow()
            pid = ctypes.c_ulong(0)
            u32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
            return pid.value == os.getpid()
        except Exception: return False

    def run(self):
        if platform.system() != "Windows": return
        fails = 0
        while fails < 20:
            try:
                self._run_loop()
                return
            except Exception:
                fails += 1
                log.error(f"GlobalHotkeys crashed (restart {fails}):\n{traceback.format_exc()}")
                time.sleep(1.0)

    def _run_loop(self):
        if True:
            import ctypes, ctypes.wintypes as wt
            u32 = ctypes.windll.user32
            MOD_CTRL=0x0002; MOD_ALT=0x0001; MOD_SHIFT=0x0004; MOD_NOREPEAT=0x4000
            VK_H=0x48; VK_Q=0x51; VK_CTRL=0x11; VK_SPACE=0x20
            VK_SHIFT=0x10; VK_PAGEUP=0x21; VK_TILDE=0xC0; VK_M=0x4D
            VK_PLUS=0xBB; VK_MINUS=0xBD   # '=' / '-' keys (also OEM_PLUS/OEM_MINUS on numpad row)

            u32.RegisterHotKey(None, 1, MOD_CTRL|MOD_ALT|MOD_NOREPEAT, VK_H)        # Ctrl+Alt+H toggle
            u32.RegisterHotKey(None, 2, MOD_CTRL|MOD_SHIFT|MOD_NOREPEAT, VK_Q)      # Ctrl+Shift+Q hard quit
            u32.RegisterHotKey(None, 3, MOD_NOREPEAT, VK_PAGEUP)                     # Page Up = focus
            u32.RegisterHotKey(None, 4, MOD_CTRL|MOD_SHIFT|MOD_NOREPEAT, VK_M)      # Ctrl+Shift+M cursor hide/show
            u32.RegisterHotKey(None, 5, MOD_CTRL, VK_PLUS)                           # Ctrl+= opacity up   (repeats while held)
            u32.RegisterHotKey(None, 6, MOD_CTRL, VK_MINUS)                          # Ctrl+- opacity down (repeats while held)

            msg = wt.MSG()
            _ptt_active=False; _space_was_dn=False; _tilde_was_dn=False
            VK_ALT=0x12
            _shift_active=False; _shift_t0=0.0     # hold Shift (>=0.25 s) = talk, works in ANY window
            _shift_global = bool(load_cfg().get("ptt_shift_global", True))

            while True:
                if u32.PeekMessageA(ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == 0x0312:
                        if msg.wParam == 1: self.on_toggle()
                        if msg.wParam == 2: self.on_hard_quit()
                        if msg.wParam == 3: self.on_focus()
                        if msg.wParam == 4: self.on_cursor_toggle()
                        if msg.wParam == 5: self.on_opacity_up()
                        if msg.wParam == 6: self.on_opacity_down()

                ctrl  = bool(u32.GetAsyncKeyState(VK_CTRL)  & 0x8000)
                space = bool(u32.GetAsyncKeyState(VK_SPACE)  & 0x8000)
                tilde = bool(u32.GetAsyncKeyState(VK_TILDE)  & 0x8000)
                typing  = self.is_typing()
                visible = self.is_visible()

                # Ctrl+Space when hidden → show
                if ctrl and space and not visible:
                    self.on_toggle(); time.sleep(0.3)
                    _ptt_active=False; _space_was_dn=True
                    time.sleep(0.04); continue

                jfg = self._jarvis_fg()
                ptt_ok = visible and (jfg or _ptt_active)
                ptt_now = ctrl and ptt_ok

                if ptt_now and not _ptt_active:
                    _ptt_active=True; self.on_ptt_start()
                elif not ptt_now and _ptt_active:
                    _ptt_active=False; self.on_ptt_stop()

                # Hold Shift OR Space (>=0.2 s, works in ANY window, no Ctrl/Alt) = I am talking:
                # mic capture is MUTED while held, capturing resumes on release. Not gated on
                # JARVIS visibility, so it works while hidden/stealth during a call.
                shift = bool(u32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
                alt   = bool(u32.GetAsyncKeyState(VK_ALT)   & 0x8000)
                _hold = (shift or space) and not ctrl and not alt and not typing and _shift_global
                if _hold:
                    if _shift_t0 == 0.0: _shift_t0 = time.time()
                    if not _shift_active and time.time()-_shift_t0 >= 0.2:
                        _shift_active=True; self.on_mute()
                else:
                    _shift_t0 = 0.0
                    if _shift_active:
                        _shift_active=False; self.on_unmute()
                _space_was_dn = space

                # Tilde = click-through toggle
                if tilde and not _tilde_was_dn:
                    self.on_clickthrough()
                _tilde_was_dn = tilde

                time.sleep(0.04)

# ── Bubble ────────────────────────────────────────────────────────
class Bubble(QFrame):
    def __init__(self, text, role, provider=""):
        super().__init__()
        is_user = role == "user"
        bg = "#0d1f30" if is_user else "#061610"
        ac = "#58a6ff" if is_user else "#00ff88"
        tag = "YOU" if is_user else "REPLY"
        lay = QVBoxLayout(self); lay.setContentsMargins(8,5,8,7); lay.setSpacing(3)
        tl = QLabel(tag); tl.setStyleSheet(f"color:{ac};font-size:8px;font-weight:bold;letter-spacing:1px;")
        ml = QLabel(text); ml.setWordWrap(True)
        ml.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse|
                                   Qt.TextInteractionFlag.TextSelectableByKeyboard)
        ml.setStyleSheet("color:#e6edf3;font-size:11px;")
        lay.addWidget(tl); lay.addWidget(ml)
        self.setStyleSheet(f"QFrame{{background:{bg};border-radius:6px;border-left:2px solid {ac};}}")

# ── Settings Dialog ───────────────────────────────────────────────
class SettingsDialog(QDialog):
    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.setWindowTitle(f"{APP_NAME}  —  v{VERSION}")
        # Plain QDialog with NO custom flags = OS gives it proper resize border
        # on Windows. WindowStaysOnTopHint and Tool flags both suppress resize chrome.
        self.setSizeGripEnabled(True)
        self.setMinimumSize(440, 520)
        self.resize(480, 680)
        self.setStyleSheet("""
            QDialog{background:#0d1117;color:#c9d1d9;}
            QLabel{color:#c9d1d9;font-size:11px;}
            QLineEdit,QTextEdit{background:#161b22;color:#c9d1d9;border:1px solid #30363d;border-radius:5px;padding:5px 8px;font-size:11px;}
            QLineEdit:focus,QTextEdit:focus{border-color:#00ff88;}
            QPushButton{background:#161b22;color:#c9d1d9;border:1px solid #30363d;border-radius:5px;padding:5px 10px;font-size:11px;}
            QPushButton:hover{border-color:#00ff88;color:#00ff88;}
            QComboBox{background:#161b22;color:#c9d1d9;border:1px solid #30363d;border-radius:5px;padding:4px 8px;font-size:11px;}
            QComboBox QAbstractItemView{background:#161b22;color:#c9d1d9;selection-background-color:#00ff88;selection-color:#000;}
            QListWidget{background:#161b22;color:#c9d1d9;border:1px solid #30363d;border-radius:5px;font-size:10px;}
            QSlider::groove:horizontal{background:#21262d;height:4px;border-radius:2px;}
            QSlider::handle:horizontal{background:#00ff88;width:14px;height:14px;margin:-5px 0;border-radius:7px;}
            QSlider::sub-page:horizontal{background:#00ff88;border-radius:2px;}
            QTabWidget::pane{border:1px solid #21262d;background:#0d1117;}
            QTabBar::tab{background:#161b22;color:#484f58;padding:6px 10px;font-size:10px;}
            QTabBar::tab:selected{color:#00ff88;border-bottom:2px solid #00ff88;}
        """)
        lay = QVBoxLayout(self); lay.setContentsMargins(14,12,14,12); lay.setSpacing(8)
        title = QLabel("⚙  SETTINGS")
        title.setStyleSheet("color:#00ff88;font-size:12px;font-weight:bold;letter-spacing:2px;")
        lay.addWidget(title)
        tabs = QTabWidget(); lay.addWidget(tabs)

        # AI Keys tab
        ai_w = QWidget()
        ai_scroll = QScrollArea(); ai_scroll.setWidget(ai_w); ai_scroll.setWidgetResizable(True)
        ai_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        ai_scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        ai_l = QVBoxLayout(ai_w); ai_l.setSpacing(5)
        info = QLabel("⚡ RACE MODE: All keys fire simultaneously. Fastest wins. 429 = auto-fallback.")
        info.setStyleSheet("color:#00ff88;font-size:9px;background:#001a10;border:1px solid #00ff88;border-radius:5px;padding:6px;")
        info.setWordWrap(True); ai_l.addWidget(info)

        # ── Smart Paste Box — paste ANY key, auto-detects provider ──
        ai_l.addWidget(self._sec("⚡ SMART PASTE — Paste Any API Key Here"))
        smart_hint = QLabel("Paste any API key below — JARVIS detects the provider automatically and fills the right field.")
        smart_hint.setStyleSheet("color:#58a6ff;font-size:9px;"); smart_hint.setWordWrap(True)
        ai_l.addWidget(smart_hint)
        smart_row = QHBoxLayout()
        self.smart_paste = QLineEdit()
        self.smart_paste.setPlaceholderText("Paste your API key here (any provider) → auto-detected and saved...")
        self.smart_paste.setStyleSheet("QLineEdit{background:#0d1117;color:#e6edf3;border:2px solid #58a6ff;border-radius:6px;padding:6px;font-size:10px;}")
        smart_btn = QPushButton("⚡ Auto-Detect & Save")
        smart_btn.setStyleSheet("QPushButton{background:#0d2137;color:#58a6ff;border:1px solid #58a6ff;border-radius:6px;padding:6px 12px;font-weight:bold;}QPushButton:hover{background:#58a6ff;color:#000;}")
        smart_btn.clicked.connect(self._smart_paste_key)
        self.smart_paste.returnPressed.connect(self._smart_paste_key)
        smart_row.addWidget(self.smart_paste); smart_row.addWidget(smart_btn)
        ai_l.addLayout(smart_row)
        self.smart_result = QLabel("")
        self.smart_result.setStyleSheet("color:#00ff88;font-size:9px;padding:2px 0;")
        ai_l.addWidget(self.smart_result)
        ai_l.addWidget(self._sep_line())
        self.key_inputs = {}
        self.agentica_model_combo = None
        for pid,pd in PROVIDERS.items():
            ai_l.addWidget(self._sec(pd["name"].upper()))
            hl = QLabel(f"🔑 {pd['hint']}"); hl.setStyleSheet("color:#484f58;font-size:9px;"); hl.setWordWrap(True); ai_l.addWidget(hl)
            kr = QHBoxLayout()
            ki = QLineEdit(); ki.setPlaceholderText(f"Paste {pd['name']} key…"); ki.setEchoMode(QLineEdit.EchoMode.Password)
            if cfg.get("keys",{}).get(pid): ki.setText(cfg["keys"][pid])
            self.key_inputs[pid] = ki
            sh = QPushButton("👁"); sh.setFixedSize(26,26); sh.setCheckable(True)
            sh.toggled.connect(lambda on,k=ki: k.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
            sv = QPushButton("Test & Save")
            sv.setStyleSheet("QPushButton{background:#001a10;color:#00ff88;border:1px solid #00ff88;border-radius:5px;padding:4px 8px;}QPushButton:hover{background:#00ff88;color:#000;}")
            sv.clicked.connect(lambda _,p=pid: self._save_test(p))
            kr.addWidget(ki); kr.addWidget(sh); kr.addWidget(sv); ai_l.addLayout(kr)
            # Agentica model selector
            if pid == "agentica" and pd.get("models"):
                mr = QHBoxLayout()
                ml = QLabel("Model:"); ml.setStyleSheet("color:#484f58;font-size:9px;")
                mc = QComboBox()
                mc.setStyleSheet("QComboBox{background:#0d1117;color:#e6edf3;border:1px solid #21262d;border-radius:4px;padding:3px;font-size:9px;}")
                for m in pd["models"]: mc.addItem(m, m)
                saved_m = cfg.get("agentica_model", pd["model"])
                idx = mc.findData(saved_m)
                if idx >= 0: mc.setCurrentIndex(idx)
                mc.currentIndexChanged.connect(
                    lambda i, c=mc: cfg.update({"agentica_model": c.currentData()}) or save_cfg(cfg))
                self.agentica_model_combo = mc
                mr.addWidget(ml); mr.addWidget(mc); mr.addStretch()
                ai_l.addLayout(mr)
                note = QLabel("↑ Select which Agentica model to use. DeepSeek-V3 recommended.")
                note.setStyleSheet("color:#484f58;font-size:8px;"); ai_l.addWidget(note)
            # Ollama — one-click fully-automatic setup, no manual download/install/pull
            if pid == "ollama":
                ob = QPushButton("⚡ Auto-Setup Ollama (downloads + installs + pulls model automatically)")
                ob.setStyleSheet("QPushButton{background:#0d2137;color:#58a6ff;border:1px solid #58a6ff;border-radius:6px;padding:6px 10px;font-size:9px;}QPushButton:hover{background:#58a6ff;color:#000;}")
                ob.clicked.connect(self._auto_setup_ollama)
                ai_l.addWidget(ob)
                self.ollama_status = QLabel("")
                self.ollama_status.setStyleSheet("color:#00ff88;font-size:9px;padding:2px 0;")
                self.ollama_status.setWordWrap(True)
                ai_l.addWidget(self.ollama_status)
        ai_l.addStretch(); tabs.addTab(ai_scroll, "🤖 AI Keys")

        # About Me tab
        ab_w = QWidget(); ab_l = QVBoxLayout(ab_w); ab_l.setSpacing(6)
        ab_l.addWidget(self._sec("ABOUT YOU — personalizes all answers"))
        self.about_edit = QTextEdit()
        self.about_edit.setPlaceholderText("Name, job, city, style…\nE.g.: Azhar, developer in Bengaluru, casual confident tone.")
        self.about_edit.setMinimumHeight(130); self.about_edit.setText(cfg.get("about_me",""))
        ab_l.addWidget(self.about_edit)
        sv_ab = QPushButton("💾 Save")
        sv_ab.setStyleSheet("QPushButton{background:#001a10;color:#00ff88;border:1px solid #00ff88;border-radius:5px;padding:5px 12px;}QPushButton:hover{background:#00ff88;color:#000;}")
        sv_ab.clicked.connect(self._save_about); ab_l.addWidget(sv_ab); ab_l.addStretch()
        tabs.addTab(ab_w, "👤 About Me")

        # Resume + JD tab
        rj_w = QWidget(); rj_l = QVBoxLayout(rj_w); rj_l.setSpacing(6)
        rj_l.addWidget(self._sec("YOUR RESUME / CV"))
        hint1 = QLabel("Paste resume OR click Import (PDF/DOCX/TXT)")
        hint1.setStyleSheet("color:#484f58;font-size:9px;")
        rj_l.addWidget(hint1)
        self.resume_edit = QTextEdit(); self.resume_edit.setMinimumHeight(110)
        self.resume_edit.setPlaceholderText("Name, experience, skills, education, projects…")
        self.resume_edit.setText(cfg.get("resume",""))
        rj_l.addWidget(self.resume_edit)
        rb_row = QHBoxLayout(); rim = QPushButton("📁 Import Resume"); rim.clicked.connect(self._import_resume)
        rb_row.addWidget(rim); rb_row.addStretch(); rj_l.addLayout(rb_row)
        self._sep(rj_l)
        rj_l.addWidget(self._sec("JOB DESCRIPTION — TARGET ROLE"))
        hint2 = QLabel("Answers will be tailored to this role.")
        hint2.setStyleSheet("color:#484f58;font-size:9px;")
        rj_l.addWidget(hint2)
        self.jd_edit = QTextEdit(); self.jd_edit.setMinimumHeight(90)
        self.jd_edit.setPlaceholderText("Role title, responsibilities, required skills…")
        self.jd_edit.setText(cfg.get("jd",""))
        rj_l.addWidget(self.jd_edit)
        jb_row = QHBoxLayout(); jim = QPushButton("📁 Import JD"); jim.clicked.connect(self._import_jd)
        sv_rj = QPushButton("💾 Save Both")
        sv_rj.setStyleSheet("QPushButton{background:#001a10;color:#00ff88;border:1px solid #00ff88;border-radius:5px;padding:5px 12px;}QPushButton:hover{background:#00ff88;color:#000;}")
        sv_rj.clicked.connect(self._save_resume_jd)
        jb_row.addWidget(jim); jb_row.addStretch(); jb_row.addWidget(sv_rj); rj_l.addLayout(jb_row)
        self.rj_lbl = QLabel(""); self.rj_lbl.setStyleSheet("color:#484f58;font-size:9px;"); self.rj_lbl.setWordWrap(True)
        rj_l.addWidget(self.rj_lbl); rj_l.addStretch()
        tabs.addTab(rj_w, "📄 Resume & JD")

        # KB tab
        kb_w = QWidget(); kb_l = QVBoxLayout(kb_w); kb_l.setSpacing(5)
        kb_l.addWidget(self._sec("KNOWLEDGE BASE (PDF / DOCX / TXT)"))
        kb_l.addWidget(QLabel("Searched before every answer."))
        self.kb_list = QListWidget(); self.kb_list.setFixedHeight(80); self._refresh_kb()
        kb_l.addWidget(self.kb_list)
        kr2 = QHBoxLayout()
        ba = QPushButton("📁 Import"); ba.clicked.connect(self._kb_import)
        bd = QPushButton("🗑 Remove")
        bd.setStyleSheet("QPushButton{background:#1a0010;color:#ff4466;border:1px solid #ff4466;border-radius:5px;padding:5px 8px;}QPushButton:hover{background:#ff4466;color:#fff;}")
        bd.clicked.connect(self._kb_remove)
        kr2.addWidget(ba); kr2.addWidget(bd); kr2.addStretch(); kb_l.addLayout(kr2)
        self.kb_lbl = QLabel(""); self.kb_lbl.setStyleSheet("color:#484f58;font-size:9px;"); self.kb_lbl.setWordWrap(True)
        kb_l.addWidget(self.kb_lbl); kb_l.addStretch(); tabs.addTab(kb_w, "📚 KB")

        # System tab
        sy_w = QWidget()
        sy_scroll = QScrollArea(); sy_scroll.setWidget(sy_w); sy_scroll.setWidgetResizable(True)
        sy_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sy_scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        sy_l = QVBoxLayout(sy_w); sy_l.setSpacing(8)
        sy_l.addWidget(self._sec("STARTUP"))
        self.startup_btn = QPushButton(); self._upd_startup(); self.startup_btn.clicked.connect(self._toggle_startup)
        sy_l.addWidget(self.startup_btn)
        self.startup_lbl = QLabel(""); self.startup_lbl.setStyleSheet("color:#484f58;font-size:9px;"); sy_l.addWidget(self.startup_lbl)
        self._sep(sy_l)
        sy_l.addWidget(self._sec("MICROPHONE"))
        self.mic_combo = QComboBox(); self.mic_combo.addItem("Auto — best device", -1); sy_l.addWidget(self.mic_combo)
        scr = QHBoxLayout()
        scb = QPushButton("🔍 Scan"); scb.clicked.connect(self._scan_mics)
        tsb = QPushButton("🎙 Test"); tsb.clicked.connect(self._test_mic)
        scr.addWidget(scb); scr.addWidget(tsb); scr.addStretch(); sy_l.addLayout(scr)
        self.mic_lbl = QLabel("Ctrl=PTT · Space=send · Ctrl+Alt+H=hide · Ctrl+Shift+Q=quit · PageUp=focus · ~=click-through · Ctrl+Shift+M=cursor · Ctrl+/-=opacity")
        self.mic_lbl.setStyleSheet("color:#484f58;font-size:9px;"); self.mic_lbl.setWordWrap(True); sy_l.addWidget(self.mic_lbl)
        self._sep(sy_l)
        sy_l.addWidget(self._sec("TELEPROMPTER SPEED"))
        tp_row = QHBoxLayout()
        self.tp_val = QLabel(str(cfg.get("tp_speed",4))); self.tp_val.setStyleSheet("color:#00ff88;"); self.tp_val.setFixedWidth(20)
        self.tp_sl = QSlider(Qt.Orientation.Horizontal); self.tp_sl.setRange(1,10); self.tp_sl.setValue(cfg.get("tp_speed",4))
        self.tp_sl.valueChanged.connect(lambda v: self.tp_val.setText(str(v)))
        tp_row.addWidget(QLabel("Slow")); tp_row.addWidget(self.tp_sl); tp_row.addWidget(QLabel("Fast")); tp_row.addWidget(self.tp_val)
        sy_l.addLayout(tp_row); self._sep(sy_l)
        sy_l.addWidget(self._sec("SCREEN CAPTURE"))
        self.capture_mode_combo = QComboBox()
        self.capture_mode_combo.addItem("Always hidden (default)", "always")
        self.capture_mode_combo.addItem("Only while a call/recording app is open", "auto")
        self.capture_mode_combo.addItem("Never hidden (always show, for screenshots)", "never")
        # Migrate the old on/off setting from an earlier version, if present
        if "hide_from_capture" in cfg and "capture_mode" not in cfg:
            # BUG FIX: this migration used to trust an old boolean blindly —
            # if any prior session ever wrote hide_from_capture=False (even
            # transiently, e.g. during a debug/test run), every future
            # launch silently inherited capture_mode="never" and JARVIS
            # stayed fully visible in every screenshot/screen-share forever,
            # with no indication anything was wrong. Stealth-off is now
            # something only an explicit, current-session Settings choice
            # can produce — never an inferred default from old state.
            cfg["capture_mode"] = "always"
            log.info("Migrated legacy hide_from_capture key — forcing capture_mode=always for safety")
        cur_mode = cfg.get("capture_mode", "always")
        idx = self.capture_mode_combo.findData(cur_mode)
        if idx >= 0: self.capture_mode_combo.setCurrentIndex(idx)
        def _on_capture_mode_changed(i):
            mode = self.capture_mode_combo.currentData()
            cfg["capture_mode"] = mode
            save_cfg(cfg)
            try:
                parent = self.parent()
                if parent and hasattr(parent, "_apply_stealth"):
                    parent.cfg["capture_mode"] = mode
                    parent._apply_stealth()
                    parent._set_auto_capture_polling(mode == "auto")
            except Exception: pass
        self.capture_mode_combo.currentIndexChanged.connect(_on_capture_mode_changed)
        sy_l.addWidget(self.capture_mode_combo)
        cap_note = QLabel("Windows has one setting for both screenshots and screen-sharing — it "
                           "can't tell them apart. 'Only while a call/recording app is open' checks "
                           "every few seconds for Zoom, Teams, Discord, OBS, etc. and hides JARVIS "
                           "only then — a best-effort approximation, not guaranteed to catch every app "
                           "(e.g. a browser-based meeting may not be detected).")
        cap_note.setStyleSheet("color:#484f58;font-size:8px;"); cap_note.setWordWrap(True)
        sy_l.addWidget(cap_note)
        self._sep(sy_l)
        sy_l.addWidget(self._sec("TRANSPARENCY"))
        opr = QHBoxLayout()
        self.op_val = QLabel(f"{cfg.get('opacity',50)}%"); self.op_val.setStyleSheet("color:#00ff88;"); self.op_val.setFixedWidth(35)
        self.op_sl = QSlider(Qt.Orientation.Horizontal); self.op_sl.setRange(30,100); self.op_sl.setValue(cfg.get("opacity",50))
        self.op_sl.valueChanged.connect(lambda v: self.op_val.setText(f"{v}%"))
        opr.addWidget(QLabel("30%")); opr.addWidget(self.op_sl); opr.addWidget(QLabel("100%")); opr.addWidget(self.op_val)
        sy_l.addLayout(opr); self._sep(sy_l)
        sy_l.addWidget(self._sec("CACHE"))
        _cache_load()
        sz = len(_CACHE_MEM)
        self.cache_lbl = QLabel(f"Stored: {sz}/1000 entries (auto-purge 30 days)"); self.cache_lbl.setStyleSheet("color:#484f58;font-size:9px;")
        sy_l.addWidget(self.cache_lbl)
        clr = QPushButton("🗑 Clear Cache")
        clr.setStyleSheet("QPushButton{background:#1a0010;color:#ff4466;border:1px solid #ff4466;border-radius:5px;padding:5px 8px;}QPushButton:hover{background:#ff4466;color:#fff;}")
        clr.clicked.connect(self._clear_cache); sy_l.addWidget(clr)
        sy_l.addStretch()
        tabs.addTab(sy_scroll, "⚙ System")

        self._sep(lay)
        br = QHBoxLayout()
        bc = QPushButton("Close"); bc.clicked.connect(self.accept)
        ba2 = QPushButton("✓ Apply & Close")
        ba2.setStyleSheet("QPushButton{background:#001a10;color:#00ff88;border:1px solid #00ff88;border-radius:5px;padding:5px 14px;}QPushButton:hover{background:#00ff88;color:#000;}")
        ba2.clicked.connect(self._apply)
        br.addWidget(bc); br.addStretch(); br.addWidget(ba2); lay.addLayout(br)

    def showEvent(self, e):
        super().showEvent(e)
        if platform.system() == "Windows":
            try:
                import ctypes
                u32 = _win32_user32(); dwm = ctypes.windll.dwmapi
                hwnd = int(self.winId())
                try: u32.SetWindowDisplayAffinity(hwnd, _capture_affinity())
                except Exception: pass
                try:
                    v = ctypes.c_int(0)  # uncloak — window must be visible to user
                    dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd),
                        ctypes.c_int(13), ctypes.byref(v), ctypes.sizeof(v))
                except Exception: pass
                GWL_EXSTYLE=-20; WS_EX_TOOLWINDOW=0x80; WS_EX_APPWINDOW=0x40000
                style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                u32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                                   (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
            except Exception: pass

    def _sec(self, t):
        l=QLabel(t); l.setStyleSheet("color:#484f58;font-size:9px;font-weight:bold;letter-spacing:1px;"); return l
    def _sep(self, lay):
        f=QFrame(); f.setFixedHeight(1); f.setStyleSheet("background:#21262d;"); lay.addWidget(f)

    def _save_test(self, pid):
        k = self.key_inputs[pid].text().strip()
        if not k:
            _stealth_static_msgbox(QMessageBox.Icon.Warning, self, "", "Paste your key first."); return

        # Save key immediately
        if "keys" not in self.cfg: self.cfg["keys"] = {}
        self.cfg["keys"][pid] = k
        save_cfg(self.cfg)

        # Disable button with spinner
        btn = self.sender()
        if btn:
            btn.setText("⏳ Testing…")
            btn.setEnabled(False)

        pid_name = PROVIDERS[pid]["name"]
        signup   = PROVIDERS[pid].get("signup", "")

        def _run():
            result = None; error = None
            try:
                result = call_ai(pid, k,
                    [{"role": "user", "content": "Reply with exactly: OK"}])
            except Exception as e:
                error = str(e)

            # Use a one-shot QTimer on the main thread via object.setProperty hack
            # This is the only reliable way to schedule UI work from a daemon thread
            def _finish():
                if btn:
                    btn.setText("Test_Save")
                    btn.setEnabled(True)
                if error is None:
                    _stealth_static_msgbox(QMessageBox.Icon.Information, self, "✓ Working!",
                        f"{pid_name} ✓ Key saved!\n\n{str(result)[:120]}")
                elif "429" in error or "rate" in error.lower():
                    _stealth_static_msgbox(QMessageBox.Icon.Information, self, "✓ Key Saved",
                        f"{pid_name}: Key saved!\n"
                        "Rate limited right now — JARVIS auto-falls back.")
                elif "401" in error or "403" in error:
                    _stealth_static_msgbox(QMessageBox.Icon.Warning, self, "Invalid Key",
                        f"{pid_name}: Key saved but 401/403.\n"
                        f"{error[:260]}\n"
                        f"May be expired / account needs billing. New key: {signup}")
                elif "404" in error:
                    _stealth_static_msgbox(QMessageBox.Icon.Warning, self, "Key Saved",
                        f"{pid_name}: Key saved.\n"
                        f"404 = wrong model/endpoint or account setting.\n{error[:300]}")
                else:
                    _stealth_static_msgbox(QMessageBox.Icon.Warning, self, "Key Saved",
                        f"{pid_name}: Key saved.\n"
                        f"Test: {error[:300]}")

            # Post _finish to the main thread using a temporary QObject signal
            try:
                app = QApplication.instance()
                if app:
                    app.postEvent(self, _CallbackEvent(_finish))
            except Exception:
                pass   # worst case button stays disabled — not a crash

        threading.Thread(target=_run, daemon=True, name=f"test_{pid}").start()

    def customEvent(self, ev):
        if isinstance(ev, _CallbackEvent):
            try: ev.fn()
            except Exception as e: log.warning(f"SettingsDialog callback: {e}")

    def _sep_line(self):
        line = QFrame(); line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("color:#21262d;"); return line

    def _smart_paste_key(self):
        """Auto-detect which provider a key belongs to and save it."""
        key = self.smart_paste.text().strip()
        if not key:
            self.smart_result.setText("⚠ Paste a key first"); return

        # ── Detection rules based on key prefix/format ─────────────
        detected = None

        # Exact prefix matches
        if key.startswith("AIzaSy"):
            detected = "gemini"
        elif key.startswith("sk-ant-"):
            detected = "claude"
        elif key.startswith("gsk_"):
            detected = "groq"
        elif key.startswith("sk-or-v1-"):
            detected = "openrouter"
        elif key.startswith("cohere_"):
            detected = "cohere"
        elif key.startswith("key_") or key.startswith("together_"):
            detected = "together"
        elif key.startswith("AQ."):
            detected = "gemini"
        elif key.startswith("sk-") and len(key) > 40:
            # Could be DeepSeek, Qwen, Together, or Agentica — ambiguous prefix.
            # Finding out which one takes up to ~24s of network probing
            # (4 providers x 6s timeout), so do it on a background thread —
            # doing this on the UI thread froze the whole Settings dialog.
            self.smart_result.setText("⏳ Detecting provider for this key… (a few seconds)")
            self.smart_result.setStyleSheet("color:#00ff88;font-size:9px;")
            self.smart_paste.clear()
            def _probe_then_finish():
                found = self._probe_sk_key(key)
                def _cb():
                    if not found:
                        self.smart_result.setText(
                            f"⚠ Could not detect provider. Key starts with: {key[:8]}...\n"
                            "Paste it manually into the correct field below.")
                        self.smart_result.setStyleSheet("color:#ffaa00;font-size:9px;")
                        return
                    self._finish_smart_paste(key, found)
                QApplication.instance().postEvent(self, _CallbackEvent(_cb))
            threading.Thread(target=_probe_then_finish, daemon=True, name="smart_probe").start()
            return
        elif key.startswith("gsk-") or key.startswith("Bearer "):
            key = key.replace("Bearer ", "").strip()
            detected = "groq"

        if not detected:
            self.smart_result.setText(
                f"⚠ Could not detect provider. Key starts with: {key[:8]}...\n"
                "Paste it manually into the correct field below.")
            self.smart_result.setStyleSheet("color:#ffaa00;font-size:9px;")
            return

        self._finish_smart_paste(key, detected)

    def _finish_smart_paste(self, key, detected):
        # Save to config and update UI field
        if "keys" not in self.cfg: self.cfg["keys"] = {}
        self.cfg["keys"][detected] = key
        save_cfg(self.cfg)
        if detected in self.key_inputs:
            self.key_inputs[detected].setText(key)

        pname = PROVIDERS[detected]["name"]
        self.smart_result.setText(f"✓ Detected: {pname} — key saved! Testing...")
        self.smart_result.setStyleSheet("color:#00ff88;font-size:9px;")
        self.smart_paste.clear()

        # Test in background
        def _test():
            try:
                reply = call_ai(detected, key,
                    [{"role":"user","content":"Reply with: OK"}])
                def _ok():
                    self.smart_result.setText(
                        f"✓ {pname}: Working perfectly! '{reply[:40]}'")
                QApplication.instance().postEvent(self, _CallbackEvent(_ok))
            except Exception as e:
                err = str(e)
                def _warn():
                    if "429" in err:
                        self.smart_result.setText(f"✓ {pname}: Key saved (rate limited — will auto-fallback)")
                    else:
                        self.smart_result.setText(f"⚠ {pname}: Key saved. Test: {err[:50]}")
                    self.smart_result.setStyleSheet("color:#ffaa00;font-size:9px;")
                QApplication.instance().postEvent(self, _CallbackEvent(_warn))
        threading.Thread(target=_test, daemon=True, name="smart_test").start()

    def _auto_setup_ollama(self):
        """One click: detect / install / start / pull — no manual steps.
        Downloads from the official ollama.com installer only, installs with
        the documented silent flags (no admin needed), then pulls a small
        model over Ollama's own HTTP API so real progress can be shown.
        Runs entirely on a background thread so Settings never freezes."""
        def _set(msg, color="#00ff88"):
            def _cb():
                self.ollama_status.setText(msg)
                self.ollama_status.setStyleSheet(f"color:{color};font-size:9px;")
            QApplication.instance().postEvent(self, _CallbackEvent(_cb))

        def _worker():
            import shutil, tempfile, ssl
            MODEL = "llama3.2"
            ssl_ctx = ssl.create_default_context()

            def _server_up():
                try:
                    req = urllib.request.Request("http://localhost:11434/api/tags")
                    with urllib.request.urlopen(req, timeout=2) as r:
                        return json.loads(r.read())
                except Exception:
                    return None

            def _model_present(tags):
                return tags and any(
                    m.get("name","").split(":")[0] == MODEL.split(":")[0]
                    for m in tags.get("models", []))

            def _pull_model():
                _set(f"⬇ Downloading model '{MODEL}' (one-time, ~2GB)…")
                req = urllib.request.Request("http://localhost:11434/api/pull",
                    data=json.dumps({"name": MODEL, "stream": True}).encode(),
                    headers={"Content-Type":"application/json"}, method="POST")
                last_pct = -10
                with urllib.request.urlopen(req, timeout=1800) as r:
                    for line in r:
                        if not line.strip(): continue
                        try: d = json.loads(line)
                        except Exception: continue
                        if d.get("total") and d.get("completed"):
                            pct = int(d["completed"] / d["total"] * 100)
                            if pct >= last_pct + 5:
                                last_pct = pct
                                _set(f"⬇ Downloading '{MODEL}': {pct}%")
                        elif d.get("status"):
                            _set(f"⬇ {d['status']}…")
                        if d.get("status") == "success": break

            try:
                # 1) Already running?
                tags = _server_up()
                if tags is not None:
                    _set("✓ Ollama already running — checking model…")
                else:
                    # 2) Installed but not running? Try the known binary paths.
                    candidates = [
                        shutil.which("ollama"),
                        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"),
                        r"C:\Program Files\Ollama\ollama.exe",
                    ]
                    exe = next((c for c in candidates if c and os.path.exists(c)), None)

                    if not exe:
                        # 3) Not installed at all — download the official installer.
                        _set("⬇ Downloading Ollama (one-time, ~700MB)…")
                        tmp = os.path.join(tempfile.gettempdir(), "OllamaSetup.exe")
                        req = urllib.request.Request("https://ollama.com/download/OllamaSetup.exe",
                                                     headers={"User-Agent":"Mozilla/5.0"})
                        with urllib.request.urlopen(req, timeout=120, context=ssl_ctx) as r, open(tmp,"wb") as f:
                            total = int(r.headers.get("Content-Length", 0)); got = 0; last_pct = -10
                            while True:
                                chunk = r.read(262144)
                                if not chunk: break
                                f.write(chunk); got += len(chunk)
                                if total:
                                    pct = int(got/total*100)
                                    if pct >= last_pct + 5:
                                        last_pct = pct
                                        _set(f"⬇ Downloading Ollama: {pct}%")
                        _set("📦 Installing Ollama (no admin prompt needed)…")
                        subprocess.run([tmp, "/SP-", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                                       timeout=300, check=False)
                        exe = next((c for c in candidates[1:] if c and os.path.exists(c)), None) \
                              or os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")

                    # 4) Start the server in the background and wait for it.
                    _set("🚀 Starting Ollama…")
                    CREATE_NO_WINDOW = 0x08000000
                    subprocess.Popen([exe, "serve"],
                                     creationflags=CREATE_NO_WINDOW if platform.system()=="Windows" else 0,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    for _ in range(20):
                        time.sleep(1)
                        tags = _server_up()
                        if tags is not None: break
                    if tags is None:
                        _set("⚠ Ollama installed but didn't respond. Try restarting your PC once, "
                             "then click Auto-Setup again.", "#ffaa00")
                        return

                # 5) Pull the model if it isn't already there.
                if not _model_present(tags):
                    _pull_model()
                else:
                    _set("✓ Model already downloaded.")

                # 6) Save "local" as the key so Ollama is ready to use immediately.
                if "keys" not in self.cfg: self.cfg["keys"] = {}
                self.cfg["keys"]["ollama"] = "local"
                save_cfg(self.cfg)
                if "ollama" in self.key_inputs:
                    self.key_inputs["ollama"].setText("local")
                _set(f"✓ Ollama ready! Fully offline, no key needed. Model: {MODEL}")

            except Exception as e:
                _set(f"⚠ Auto-setup failed: {str(e)[:150]}\n"
                     "You can still install manually from ollama.com/download", "#ff6666")

        threading.Thread(target=_worker, daemon=True, name="ollama_setup").start()

    def _probe_sk_key(self, key):
        """Try sk-... key against DeepSeek, Qwen, Agentica to find which works."""
        import ssl
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False; ssl_ctx.verify_mode = ssl.CERT_NONE
        candidates = [
            ("deepseek", "https://api.deepseek.com/chat/completions", "deepseek-v4-flash"),
            ("qwen",     "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions", "qwen-flash"),
            ("agentica", "https://api.agentica.io/v1/chat/completions", "meta-llama/Llama-3.1-8B-Instruct"),
            ("together", "https://api.together.ai/v1/chat/completions", "meta-llama/Llama-3.3-70B-Instruct-Turbo"),
        ]
        for pid, url, model in candidates:
            try:
                body = json.dumps({"model":model,"messages":[{"role":"user","content":"hi"}],
                    "max_tokens":5}).encode()
                req = urllib.request.Request(url, data=body,
                    headers={"Content-Type":"application/json",
                             "Authorization":f"Bearer {key}",
                             "User-Agent":"Mozilla/5.0"}, method="POST")
                with urllib.request.urlopen(req, timeout=6, context=ssl_ctx) as r:
                    if r.status == 200: return pid
            except urllib.error.HTTPError as e:
                if e.code in (200, 400, 429):
                    return pid   # key recognized, even if request was bad
                if e.code in (401, 403):
                    continue     # wrong provider
            except Exception:
                continue
        return "deepseek"  # best guess for sk- keys

    def _save_about(self):
        self.cfg["about_me"]=self.about_edit.toPlainText().strip(); save_cfg(self.cfg)
        _stealth_static_msgbox(QMessageBox.Icon.Information, self,"Saved","About Me saved!")
    def _import_resume(self):
        f,_=QFileDialog.getOpenFileName(self,"Import Resume","","Documents (*.pdf *.docx *.doc *.txt);;All (*)")
        if not f: return
        self.resume_edit.setText(kb_import(f))
        self.rj_lbl.setText(f"✓ {Path(f).name}"); self.rj_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
    def _import_jd(self):
        f,_=QFileDialog.getOpenFileName(self,"Import JD","","Documents (*.pdf *.docx *.doc *.txt);;All (*)")
        if not f: return
        self.jd_edit.setText(kb_import(f))
        self.rj_lbl.setText(f"✓ {Path(f).name}"); self.rj_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
    def _save_resume_jd(self):
        self.cfg["resume"]=self.resume_edit.toPlainText().strip()
        self.cfg["jd"]=self.jd_edit.toPlainText().strip()
        save_cfg(self.cfg)
        self.rj_lbl.setText("✓ Saved!"); self.rj_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
    def _refresh_kb(self):
        self.kb_list.clear()
        for name,entry in kb_load().items():
            self.kb_list.addItem(f"📄 {name}  ({len(entry.get('text',''))} chars)")
    def _kb_import(self):
        files,_=QFileDialog.getOpenFileNames(self,"Import","","Documents (*.pdf *.docx *.doc *.txt);;All (*)")
        if not files: return
        db=kb_load(); total_cached=0
        for fpath in files:
            name=Path(fpath).name
            self.kb_lbl.setText(f"Importing {name}…"); QApplication.processEvents()
            text=kb_import(fpath)
            db[name]={"text":text,"imported":time.time()}
            n=kb_auto_cache(name, text); total_cached+=n
        kb_save(db); self._refresh_kb()
        self.kb_lbl.setText(f"✓ {len(files)} file(s) imported · {total_cached} answers cached ⚡")
        self.kb_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
    def _kb_remove(self):
        sel=self.kb_list.currentItem()
        if not sel: return
        name=sel.text().replace("📄 ","").split("  (")[0]
        db=kb_load()
        if name in db: del db[name]; kb_save(db); self._refresh_kb()
    def _is_startup(self):
        if platform.system()!="Windows": return False
        # Check Task Scheduler first (primary hidden path)
        if self._is_startup_task(): return True
        # Fallback: check registry
        try:
            import winreg
            k=winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer\Run",
                0, winreg.KEY_READ)
            try: winreg.QueryValueEx(k,"WUAgent"); winreg.CloseKey(k); return True
            except FileNotFoundError: winreg.CloseKey(k); return False
        except: return False

    def _upd_startup(self):
        on=self._is_startup()
        self.startup_btn.setText("✓ Auto-start ON — click to disable" if on else "Auto-start OFF — click to enable")
        self.startup_btn.setStyleSheet(
            "QPushButton{background:#001a10;color:#00ff88;border:1px solid #00ff88;border-radius:5px;padding:5px 10px;}QPushButton:hover{background:#00ff88;color:#000;}" if on else
            "QPushButton{background:#1a1a1a;color:#484f58;border:1px solid #30363d;border-radius:5px;padding:5px 10px;}QPushButton:hover{border-color:#00ff88;color:#00ff88;}")

    def _toggle_startup(self):
        if platform.system()!="Windows": return
        if self._is_startup_task():
            # Remove scheduled task
            subprocess.run(["schtasks","/Delete","/TN","WUAgent","/F"],
                creationflags=0x08000000, capture_output=True)
            # Also clean registry if present
            try:
                import winreg
                k=winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer\Run",
                    0, winreg.KEY_SET_VALUE)
                try: winreg.DeleteValue(k,"WUAgent")
                except: pass
                winreg.CloseKey(k)
            except: pass
            self.startup_lbl.setText("Auto-start removed.")
            self.startup_lbl.setStyleSheet("color:#ff4466;font-size:9px;")
        else:
            import sys as _sys
            if IS_FROZEN:
                # Bundled .exe IS the program — no separate script to pass.
                tr_target = f'"{_sys.executable}"'
            else:
                pw=_sys.executable.replace("python.exe","pythonw.exe")
                exe=pw if Path(pw).exists() else _sys.executable
                script=str(Path(__file__).resolve())
                tr_target = f'"{exe}" "{script}"'
            # Task Scheduler: runs at login, HIGHEST privilege, completely
            # invisible in Task Manager Startup tab and msconfig
            try:
                subprocess.run([
                    "schtasks","/Create","/TN","WUAgent",
                    "/TR",tr_target,
                    "/SC","ONLOGON","/RL","HIGHEST","/F","/IT"
                ], creationflags=0x08000000, capture_output=True, check=True)
                self.startup_lbl.setText("✓ Enabled (hidden from Task Manager Startup).")
                self.startup_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
            except Exception as e:
                # Fallback: deep registry path
                try:
                    import winreg
                    REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer\Run"
                    k=winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0,
                        winreg.KEY_SET_VALUE|winreg.KEY_CREATE_SUB_KEY)
                    winreg.SetValueEx(k,"WUAgent",0,winreg.REG_SZ,f'"{exe}" "{script}"')
                    winreg.CloseKey(k)
                    self.startup_lbl.setText("✓ Enabled via policy (hidden).")
                    self.startup_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
                except Exception as e2:
                    self.startup_lbl.setText(f"Error: {e2}")
        self._upd_startup()

    def _toggle_startup_task(self):
        """Fallback: use Windows Task Scheduler — completely invisible in Task Manager Startup tab."""
        try:
            import sys as _sys
            pw=_sys.executable.replace("python.exe","pythonw.exe")
            exe=pw if Path(pw).exists() else _sys.executable
            script=str(Path(__file__).resolve())
            if self._is_startup_task():
                subprocess.run(["schtasks","/Delete","/TN","WUAgent","/F"],
                    creationflags=0x08000000, capture_output=True)
                self.startup_lbl.setText("Task removed."); self.startup_lbl.setStyleSheet("color:#ff4466;font-size:9px;")
            else:
                subprocess.run([
                    "schtasks","/Create","/TN","WUAgent",
                    "/TR",f'"{exe}" "{script}"',
                    "/SC","ONLOGON","/RL","HIGHEST","/F","/IT"
                ], creationflags=0x08000000, capture_output=True)
                self.startup_lbl.setText("✓ Task created (invisible in Task Manager).")
                self.startup_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
            self._upd_startup()
        except Exception as e:
            self.startup_lbl.setText(f"Error: {e}")

    def _is_startup_task(self):
        try:
            r=subprocess.run(["schtasks","/Query","/TN","WUAgent"],
                creationflags=0x08000000, capture_output=True)
            return r.returncode==0
        except: return False
    def _scan_mics(self):
        self.mic_lbl.setText("Scanning…"); self.mic_lbl.setStyleSheet("color:#ffcc00;font-size:9px;")
        def scan():
            try:
                import speech_recognition as sr
                mics=sr.Microphone.list_microphone_names()
                def up():
                    self.mic_combo.clear(); self.mic_combo.addItem("Auto — best device",-1)
                    saved=self.cfg.get("mic_index",-1)
                    for i,n in enumerate(mics):
                        self.mic_combo.addItem(f"[{i}] {n[:50]}",i)
                        if i==saved: self.mic_combo.setCurrentIndex(i+1)
                    self.mic_lbl.setText(f"Found {len(mics)} device(s).")
                    self.mic_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
                QTimer.singleShot(0,up)
            except Exception as e:
                msg = f"Error: {str(e)[:40]}"
                QTimer.singleShot(0, lambda msg=msg: self.mic_lbl.setText(msg))
        threading.Thread(target=scan,daemon=True).start()
    def _test_mic(self):
        idx=self.mic_combo.currentData(); idx=-1 if idx is None else idx
        self.cfg["mic_index"]=idx; save_cfg(self.cfg)
        self.mic_lbl.setText("🎙 Testing mic — speak now…")
        self.mic_lbl.setStyleSheet("color:#ffcc00;font-size:9px;")
        def test(i=idx):
            try:
                import speech_recognition as sr, struct, math
                r = sr.Recognizer()
                r.dynamic_energy_threshold = False
                r.energy_threshold = 300
                kw = {} if i<0 else {"device_index":i}
                with sr.Microphone(**kw) as src:
                    r.adjust_for_ambient_noise(src, duration=0.3)
                    audio = r.listen(src, timeout=3, phrase_time_limit=3)
                raw = audio.get_raw_data(convert_rate=16000, convert_width=2)
                n = len(raw)//2
                if n > 0:
                    samples = struct.unpack(f"<{n}h", raw[:n*2])
                    rms = math.sqrt(sum(s*s for s in samples)/n)
                    db = 20*math.log10(rms/32768.0+1e-9)
                    res = f"✓ Mic OK! Level: {db:.0f}dB (energy={r.energy_threshold:.0f})"
                    col = "#00ff88"
                else:
                    res = "⚠ No audio captured"; col = "#ff4466"
            except Exception as e:
                res=f"Error: {str(e)[:60]}"; col="#ff4466"
            QTimer.singleShot(0, lambda: (
                self.mic_lbl.setText(res),
                self.mic_lbl.setStyleSheet(f"color:{col};font-size:9px;")))
        threading.Thread(target=test, daemon=True).start()
    def _clear_cache(self):
        try:
            _CACHE_MEM.clear()
            CACHE_PATH.write_text("{}",encoding="utf-8")
            self.cache_lbl.setText("✓ Cleared!"); self.cache_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
        except Exception as e: self.cache_lbl.setText(f"Error: {e}")
    def _apply(self):
        self.cfg["opacity"]=self.op_sl.value(); self.cfg["tp_speed"]=self.tp_sl.value()
        idx=self.mic_combo.currentData(); self.cfg["mic_index"]=-1 if idx is None else idx
        # Fix: properly save ALL keys — including clearing ones that were deleted
        if "keys" not in self.cfg: self.cfg["keys"] = {}
        for p, ki in self.key_inputs.items():
            k = ki.text().strip()
            if k:
                self.cfg["keys"][p] = k      # save non-empty key
            else:
                self.cfg["keys"].pop(p, None) # remove cleared key
        self.cfg["about_me"]=self.about_edit.toPlainText().strip()
        self.cfg["resume"]=self.resume_edit.toPlainText().strip()
        self.cfg["jd"]=self.jd_edit.toPlainText().strip()
        save_cfg(self.cfg); self.accept()

# ── Main Widget ───────────────────────────────────────────────────
class JARVISWidget(QWidget):
    def customEvent(self, ev):
        """Receives _CallbackEvent posted from background threads
        (KB import, key testing, etc.) so UI updates run on the GUI thread."""
        if isinstance(ev, _CallbackEvent):
            try: ev.fn()
            except Exception as e: log.warning(f"JARVISWidget customEvent: {e}")

    def __init__(self):
        super().__init__()
        log.info("JARVISWidget init")
        self.cfg      = load_cfg()
        self.ai_msgs  = [{"role":"system","content":build_prompt(self.cfg.get("about_me",""))}]
        self._workers = []
        self.dragging = False; self.drag_pos = QPoint()
        self.expanded = False
        self._voice   = None
        self._ptt_on  = False
        self._dictate      = None
        self._dictating    = False
        self._dictate_base = ""   # input text typed/dictated before the current in-progress phrase
        self._wide    = self.cfg.get("wide",False)
        self._clickthrough = False
        self._cursor_hidden = False
        self._is_hidden     = False
        self._settings_dlg  = None
        self._gaze_engine   = None   # lazy-created when Tools panel first opened
        self._cursor_auto   = None   # lazy-created when Tools panel first opened
        self._tools_panel   = None
        self._tp_text=""; self._tp_full=""; self._tp_offset=0; self._tp_running=False; self._tp_win=42

        self._build_ui()
        self._apply_stealth()
        self._build_tray()
        self._restore_pos()
        self._init_stats()
        QTimer.singleShot(2000, self._start_mic_manager)
        self._al = None; self._al_last = ("", 0.0); self._al_busy_until = 0.0; self._key_muted = False
        QTimer.singleShot(4000, self._always_listen_tick)
        self._start_global_hotkeys()
        QTimer.singleShot(4000, self._warmup_kb_cache)  # cache existing KB on first run
        QTimer.singleShot(4200, self._warmup_resume_cache)  # pre-cache resume Q&A

        n = sum(1 for k in self.cfg.get("keys",{}).values() if k)
        if n > 0:
            self._jarvis("Ready. Hold Shift, Ctrl or Space = talk  ·  Alt = type  ·  Ctrl+Alt+H = hide  ·  Ctrl+Shift+Q = quit")
        else:
            self._expand()
            self._jarvis("Welcome! Click ⚙ → AI Keys → add your Gemini key (free at aistudio.google.com)")

    def _apply_stealth(self):
        """Hide from screen capture. Safe on all Windows 10/11 builds."""
        if platform.system() == "Windows":
            try:
                import ctypes
                u32  = _win32_user32()
                dwm  = ctypes.windll.dwmapi
                hwnd = int(self.winId())
                if not hwnd: raise RuntimeError("no hwnd yet")

                # 1. WDA_EXCLUDEFROMCAPTURE — works on Win11, partial Win10.
                # BUG FIX: this call's return value was never checked. It's
                # a Win32 BOOL — 0 means the call FAILED (no exception is
                # raised by ctypes just because the OS refused the request),
                # and the window silently stays fully visible with nothing
                # in the logs to explain why. Now we verify the result and
                # retry once immediately, since a failure right after window
                # creation (hwnd exists but DWM hasn't finished registering
                # it yet) is a known transient case that a 1-frame retry
                # usually clears.
                affinity_ok = False
                target_affinity = _capture_affinity()
                try:
                    res = u32.SetWindowDisplayAffinity(hwnd, target_affinity)
                    affinity_ok = bool(res)
                except Exception as e:
                    log.warning(f"SetWindowDisplayAffinity raised: {e}")
                if not affinity_ok and target_affinity == 0x11:
                    # One immediate retry — covers the "hwnd valid but DWM
                    # not fully ready" race right after window creation.
                    try:
                        res2 = u32.SetWindowDisplayAffinity(hwnd, target_affinity)
                        affinity_ok = bool(res2)
                    except Exception as e:
                        log.warning(f"SetWindowDisplayAffinity retry raised: {e}")
                    if not affinity_ok:
                        log.error(
                            "SetWindowDisplayAffinity(0x11) FAILED after retry — "
                            "JARVIS may be VISIBLE in screenshots/screen-share "
                            "on this system. Scheduling another attempt in 1s.")
                        QTimer.singleShot(1000, self._apply_stealth)

                # 2. Ensure DWM cloak is OFF (window must be visible to user)
                try:
                    v = ctypes.c_int(0)
                    dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd),
                        ctypes.c_int(13), ctypes.byref(v), ctypes.sizeof(v))
                except Exception: pass

                # 3. Hide from taskbar + Alt+Tab (NOT layered — breaks rendering)
                GWL_EXSTYLE     = -20
                WS_EX_TOOLWINDOW= 0x00000080
                WS_EX_APPWINDOW = 0x00040000
                style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                # Keep WS_EX_LAYERED — it's what makes the window's opacity/
                # transparency actually render. Stripping it here reset
                # transparency to 100% on every restart/resize. Only touch
                # the taskbar/Alt+Tab visibility bits.
                style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
                u32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)

                # 4. Spoof process identity
                try:
                    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                        "Microsoft.Windows.UpdateAgent")
                except Exception: pass

                # 5. Always on top
                SWP = 0x0001|0x0002|0x0020|0x0010
                u32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, SWP)

            except Exception as e:
                log.warning(f"_apply_stealth: {e}")

        pct = self.cfg.get("opacity", 50)
        self.setWindowOpacity(pct / 100.0)

    def _set_auto_capture_polling(self, enabled):
        """Starts/stops a lightweight timer for capture_mode=='auto'. Deliberately
        NOT part of _apply_stealth — that function already caused a real freeze
        once when extra native calls were added to it, so this stays a small,
        isolated, opt-in addition that only runs for people who chose 'auto'."""
        if enabled:
            if not hasattr(self, "_cap_poll_timer"):
                self._cap_poll_timer = QTimer(self)
                self._cap_poll_timer.timeout.connect(self._poll_auto_capture)
                self._last_sharing_state = None
            self._cap_poll_timer.start(5000)
        elif hasattr(self, "_cap_poll_timer"):
            self._cap_poll_timer.stop()

    def _poll_auto_capture(self):
        """Runs every 5s only in 'auto' mode. Only touches the window when the
        sharing-app state actually changed, to minimize how often this runs."""
        if self.cfg.get("capture_mode") != "auto":
            self._cap_poll_timer.stop(); return
        try:
            sharing = _sharing_app_running()
            if sharing == self._last_sharing_state:
                return
            self._last_sharing_state = sharing
            if platform.system() == "Windows":
                import ctypes
                u32 = _win32_user32(); hwnd = int(self.winId())
                if hwnd:
                    u32.SetWindowDisplayAffinity(hwnd, 0x11 if sharing else 0x0)
        except Exception as e:
            log.debug(f"_poll_auto_capture: {e}")

    def _set_clickthrough(self, enabled):
        """Toggle WS_EX_TRANSPARENT so mouse clicks pass through the window."""
        self._clickthrough = enabled
        if platform.system() == "Windows":
            try:
                import ctypes; u32=_win32_user32(); hwnd=int(self.winId())
                GWL_EXSTYLE=-20; WS_EX_TRANSPARENT=0x00000020; WS_EX_LAYERED=0x00080000
                style=u32.GetWindowLongW(hwnd,GWL_EXSTYLE)
                if enabled: style=style|WS_EX_TRANSPARENT|WS_EX_LAYERED
                else:       style=style&~WS_EX_TRANSPARENT
                u32.SetWindowLongW(hwnd,GWL_EXSTYLE,style)
                log.info(f"Click-through {'ON' if enabled else 'OFF'}")
            except Exception as e: log.warning(f"clickthrough: {e}")
        # Visual indicator
        border = "#ff6600" if enabled else "#00ff88"
        self.findChild(QFrame,"card").setStyleSheet(
            f"QFrame#card{{background:rgba(10,14,20,245);border:1px solid {border};border-radius:10px 10px 0 0;}}")

    def _toggle_cursor_hidden(self):
        """Ctrl+Shift+M: hide/show the actual OS mouse pointer, system-wide.
        Manual toggle only — there's no reliable way to detect screen
        sharing, and this stays hidden until you press the combo again."""
        self._cursor_hidden = not self._cursor_hidden
        _set_system_cursor_hidden(self._cursor_hidden)
        self.status_lbl.setText("🖱 Cursor hidden — Ctrl+Shift+M to restore" if self._cursor_hidden else "Ready")
        log.info(f"Cursor {'hidden' if self._cursor_hidden else 'restored'}")

    def _opacity_step(self, delta):
        """Ctrl+= / Ctrl+-: nudge window transparency by `delta` percent,
        clamped to the same 30-100 range as the Settings slider."""
        cur = self.cfg.get("opacity", 50)
        new = max(30, min(100, cur + delta))
        if new == cur: return
        self.cfg["opacity"] = new
        save_cfg(self.cfg)
        self.setWindowOpacity(new/100.0)
        self.status_lbl.setText(f"Opacity {new}%")
        # Keep an open Settings dialog's slider in sync, if any.
        dlg = getattr(self, "_settings_dlg", None)
        if dlg is not None:
            try:
                dlg.op_sl.blockSignals(True); dlg.op_sl.setValue(new); dlg.op_sl.blockSignals(False)
                dlg.op_val.setText(f"{new}%")
            except Exception: pass

    def _build_ui(self):
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint|
                           Qt.WindowType.WindowStaysOnTopHint|Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        w=520 if self._wide else 310; self.setFixedWidth(w)
        outer=QVBoxLayout(self); outer.setContentsMargins(0,0,0,0); outer.setSpacing(0)

        card=QFrame(); card.setObjectName("card")
        card.setStyleSheet("QFrame#card{background:rgba(10,14,20,245);border:1px solid #00ff88;border-radius:10px 10px 0 0;}")
        cl=QVBoxLayout(card); cl.setContentsMargins(0,0,0,0); cl.setSpacing(0)

        tb=QFrame(); tb.setFixedHeight(30); tb.setStyleSheet("background:transparent;")
        tbr=QHBoxLayout(tb); tbr.setContentsMargins(6,0,4,0); tbr.setSpacing(2)
        tbr.addWidget(QLabel("◉",styleSheet="color:#00ff88;font-size:9px;"))
        lbl=QLabel(""); lbl.setStyleSheet("color:#00ff88;font-size:11px;font-weight:bold;letter-spacing:2px;")
        tbr.addWidget(lbl); tbr.addStretch()
        self.stats_lbl=QLabel(""); self.stats_lbl.setStyleSheet("color:#30363d;font-size:8px;"); tbr.addWidget(self.stats_lbl)
        self.race_lbl=QLabel("");  self.race_lbl.setStyleSheet("color:#484f58;font-size:8px;");  tbr.addWidget(self.race_lbl)
        self.mic_stat=QLabel("");  self.mic_stat.setStyleSheet("color:#484f58;font-size:8px;");  tbr.addWidget(self.mic_stat)

        for text,tip,slot,sz in [
            ("⚙","Settings",self._settings,22),
            ("🔧","👁 Eye Correction + 🖱 Cursor + 🔊 System Audio",self._open_tools,22),
            ("📚","Upload KB file",self._kb_quick_upload,22),
            ("⇔","Wide/compact",self._toggle_wide,18),
            ("▼","Expand/collapse",self._toggle,18),
            ("─","Hide (Ctrl+Alt+H)",self._hide,18),
            ("✕","Quit",self._quit_confirm,22)]:
            b=QPushButton(text); b.setFixedSize(sz,sz); b.setToolTip(tip)
            if text=="🔧":
                b.setStyleSheet(
                    "QPushButton{background:#001a10;color:#00ff88;border:1px solid #00ff88;"
                    "border-radius:4px;font-size:11px;font-weight:bold;}"
                    "QPushButton:hover{background:#00ff88;color:#000;}")
            elif text=="✕":
                b.setStyleSheet(
                    "QPushButton{background:#3d0010;color:#ff4466;border:1px solid #ff4466;"
                    "border-radius:4px;font-size:9px;font-weight:bold;}"
                    "QPushButton:hover{background:#ff4466;color:#fff;}")
            else:
                b.setStyleSheet(
                    "QPushButton{background:transparent;color:#484f58;border:none;font-size:10px;}"
                    "QPushButton:hover{color:#00ff88;}")
            b.clicked.connect(slot)
            if text=="▼": self.exp_btn=b
            if text=="⇔": self.wide_btn=b
            tbr.addWidget(b)
        cl.addWidget(tb)
        sep=QFrame(); sep.setFixedHeight(1); sep.setStyleSheet("background:#161b22;"); cl.addWidget(sep)

        self.chat_panel=QFrame(); self.chat_panel.setVisible(False)
        cp=QVBoxLayout(self.chat_panel); cp.setContentsMargins(0,0,0,0); cp.setSpacing(0)
        self.scroll=QScrollArea(); self.scroll.setWidgetResizable(True); self.scroll.setFixedHeight(230)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}"
            "QScrollBar:vertical{background:#0a0e14;width:4px;}"
            "QScrollBar::handle:vertical{background:#21262d;border-radius:2px;}")
        self.inner=QWidget(); self.inner.setStyleSheet("background:transparent;")
        self.inner_lay=QVBoxLayout(self.inner); self.inner_lay.setContentsMargins(7,5,7,5)
        self.inner_lay.setSpacing(5); self.inner_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.inner); cp.addWidget(self.scroll)
        sep2=QFrame(); sep2.setFixedHeight(1); sep2.setStyleSheet("background:#161b22;"); cp.addWidget(sep2)
        cl.addWidget(self.chat_panel)

        self.ptt_bar=QFrame(); self.ptt_bar.setFixedHeight(20); self.ptt_bar.setVisible(False)
        self.ptt_bar.setStyleSheet("background:#001a10;border-bottom:1px solid #161b22;")
        pbl=QHBoxLayout(self.ptt_bar); pbl.setContentsMargins(8,0,8,0)
        self.ptt_lbl=QLabel(self._LBL_IDLE)
        self.ptt_lbl.setStyleSheet("color:#00ff88;font-size:9px;"); pbl.addWidget(self.ptt_lbl)
        cl.addWidget(self.ptt_bar)

        self.status_lbl=QLabel("Ready  ·  Ctrl+Alt+H=hide  ·  Ctrl+Shift+Q=quit  ·  ~=click-through  ·  Ctrl+Shift+M=cursor")
        self.status_lbl.setContentsMargins(8,2,8,2); self.status_lbl.setStyleSheet("color:#484f58;font-size:9px;")
        cl.addWidget(self.status_lbl)

        ir=QFrame(); ir.setStyleSheet("background:transparent;")
        irr=QHBoxLayout(ir); irr.setContentsMargins(7,4,7,4); irr.setSpacing(4)
        self.input=QLineEdit()
        self.input.setPlaceholderText("Type here  ·  or hold Ctrl/Space to talk")
        self.input.setStyleSheet("QLineEdit{background:#0d1117;color:#c9d1d9;border:1px solid #21262d;border-radius:5px;padding:3px 7px;font-size:11px;}QLineEdit:focus{border-color:#00ff88;}")
        self.input.returnPressed.connect(self._send); irr.addWidget(self.input)
        self.mic_btn=QPushButton("🎙"); self.mic_btn.setFixedSize(28,28)
        self.mic_btn.setToolTip("Hold/click to talk → sends as chat message")
        self.mic_btn.setStyleSheet("QPushButton{background:#161b22;color:#484f58;border:1px solid #30363d;border-radius:5px;font-size:13px;}QPushButton:hover{border-color:#00ff88;color:#00ff88;}")
        self.mic_btn.setCheckable(True); self.mic_btn.toggled.connect(self._mic_btn_toggled)
        irr.addWidget(self.mic_btn)
        self.dictate_btn=QPushButton("⌨"); self.dictate_btn.setFixedSize(28,28)
        self.dictate_btn.setToolTip("Voice-type into the input box, word by word (Gboard-style)")
        self.dictate_btn.setStyleSheet("QPushButton{background:#161b22;color:#484f58;border:1px solid #30363d;border-radius:5px;font-size:13px;}QPushButton:hover{border-color:#00ff88;color:#00ff88;}")
        self.dictate_btn.setCheckable(True); self.dictate_btn.toggled.connect(self._dictate_btn_toggled)
        irr.addWidget(self.dictate_btn)
        cache_btn=QPushButton("🗂"); cache_btn.setFixedSize(28,28)
        cache_btn.setToolTip("Browse cached answers (click to reuse)")
        cache_btn.setStyleSheet("QPushButton{background:#161b22;color:#484f58;border:1px solid #30363d;border-radius:5px;font-size:13px;}QPushButton:hover{border-color:#00ff88;color:#00ff88;}")
        cache_btn.clicked.connect(self._show_cache_browser)
        irr.addWidget(cache_btn)
        send=QPushButton("▶"); send.setFixedSize(26,26)
        send.setStyleSheet("QPushButton{background:#00ff88;color:#000;border-radius:5px;font-size:10px;font-weight:bold;}QPushButton:hover{background:#00cc6a;}")
        send.clicked.connect(self._send); irr.addWidget(send)
        cl.addWidget(ir); outer.addWidget(card)

        self.tp_frame=QFrame()
        self.tp_frame.setStyleSheet("background:rgba(8,14,10,230);border:1px solid #0a3320;border-top:none;border-radius:0 0 8px 8px;")
        tp_v=QVBoxLayout(self.tp_frame); tp_v.setContentsMargins(8,3,8,5); tp_v.setSpacing(2)
        tp_top=QHBoxLayout()
        tp_tag=QLabel("◈ TELEPROMPTER"); tp_tag.setStyleSheet("color:#0d4025;font-size:7px;font-weight:bold;letter-spacing:2px;")
        tp_top.addWidget(tp_tag); tp_top.addStretch()
        sp_lbl=QLabel("Speed:"); sp_lbl.setStyleSheet("color:#1a4030;font-size:8px;")
        self.tp_speed=QSlider(Qt.Orientation.Horizontal); self.tp_speed.setRange(1,10)
        self.tp_speed.setValue(self.cfg.get("tp_speed",4)); self.tp_speed.setFixedWidth(70); self.tp_speed.setFixedHeight(12)
        self.tp_speed.setStyleSheet("QSlider::groove:horizontal{background:#0a2010;height:3px;border-radius:1px;}"
            "QSlider::handle:horizontal{background:#00ff88;width:10px;height:10px;margin:-4px 0;border-radius:5px;}"
            "QSlider::sub-page:horizontal{background:#00ff88;border-radius:1px;}")
        self.tp_speed.valueChanged.connect(self._tp_speed_changed)
        tp_rst=QPushButton("↺"); tp_rst.setFixedSize(14,14)
        tp_rst.setStyleSheet("QPushButton{background:transparent;color:#484f58;border:none;font-size:10px;}QPushButton:hover{color:#00ff88;}")
        tp_rst.clicked.connect(lambda: self._tp_start(self._tp_text))
        tp_stp=QPushButton("■"); tp_stp.setFixedSize(14,14)
        tp_stp.setStyleSheet("QPushButton{background:transparent;color:#ff4466;border:none;font-size:9px;}QPushButton:hover{color:#ff0000;}")
        tp_stp.clicked.connect(self._tp_stop)
        tp_top.addWidget(sp_lbl); tp_top.addWidget(self.tp_speed); tp_top.addWidget(tp_rst); tp_top.addWidget(tp_stp)
        tp_v.addLayout(tp_top)
        self.tp_lbl=QLabel("Answers will scroll here…")
        self.tp_lbl.setStyleSheet("color:#00ff88;font-size:12px;letter-spacing:0.5px;font-family:'Courier New',Consolas,monospace;")
        self.tp_lbl.setFixedHeight(22); self.tp_lbl.setWordWrap(False); self.tp_lbl.setTextFormat(Qt.TextFormat.PlainText)
        tp_v.addWidget(self.tp_lbl); outer.addWidget(self.tp_frame)

        self._tp_timer=QTimer(self); self._tp_timer.timeout.connect(self._tp_tick)
        self.setFixedHeight(108); self._upd_race_lbl()
        self.installEventFilter(self)

    def _upd_race_lbl(self):
        n=sum(1 for k in self.cfg.get("keys",{}).values() if k)
        self.race_lbl.setText(f"[{n}]" if n else "[—]")

    def _build_tray(self):
        px=QPixmap(1,1); px.fill(QColor(0,0,0,0))
        self.tray=QSystemTrayIcon(QIcon(px),self)
        menu=QMenu()
        for label,slot in [("Show / Hide",self._toggle_vis),("Settings",self._settings),(None,None),("Quit",self._quit_confirm)]:
            if label is None: menu.addSeparator()
            else:
                a=QAction(label,self); a.triggered.connect(slot); menu.addAction(a)
        self.tray.setContextMenu(menu)
        # Exclude the right-click tray menu from screen capture too — it's
        # a real top-level native window and would otherwise be visible in
        # a screen-share the instant you right-click the tray icon.
        menu.aboutToShow.connect(lambda: QTimer.singleShot(0, lambda: _apply_full_stealth(menu)))
        # Single click OR double click both toggle visibility
        self.tray.activated.connect(lambda r: self._toggle_vis()
            if r in (QSystemTrayIcon.ActivationReason.Trigger,
                     QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        # Version shown here too (not just in Settings' title bar) so it's
        # checkable by hovering the tray icon even if Settings won't open.
        self.tray.setToolTip(f"JARVIS v{VERSION} — Click to show"); self.tray.show()

    def _on_tray_activated(self, reason):
        TR = QSystemTrayIcon.ActivationReason
        if reason in (TR.Trigger, TR.DoubleClick, TR.MiddleClick):
            self._toggle_vis()

    def _toggle_vis(self):
        """Toggle show/hide. Called by Ctrl+Alt+H, tray click, hotkey."""
        if self._is_hidden or not self.isVisible():
            self._show()
        else:
            self._hide()

    def _hide(self):
        self._is_hidden = True
        # Re-apply DWM cloak on hide
        if platform.system() == "Windows":
            try:
                import ctypes
                dwm  = ctypes.windll.dwmapi
                hwnd = int(self.winId())
                v = ctypes.c_int(1)
                dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd),
                    ctypes.c_int(13), ctypes.byref(v), ctypes.sizeof(v))
            except Exception: pass
        self.hide()

    def _show(self):
        self._is_hidden = False
        self.show()
        # MUST uncloak AFTER show() so window handle is valid
        if platform.system() == "Windows":
            try:
                import ctypes
                u32  = _win32_user32()
                dwm  = ctypes.windll.dwmapi
                hwnd = int(self.winId())
                # Remove DWM cloak so window becomes visible
                v = ctypes.c_int(0)
                dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd),
                    ctypes.c_int(13), ctypes.byref(v), ctypes.sizeof(v))
                # Keep WDA_EXCLUDEFROMCAPTURE (0x11) — hides from screen capture
                # but window is still visible to the user physically
                try: u32.SetWindowDisplayAffinity(hwnd, _capture_affinity())
                except Exception: pass
            except Exception: pass
        self.raise_()
        self.activateWindow()
        # Re-apply stealth after show so capture exclusion is active
        QTimer.singleShot(150, self._apply_stealth)
        QTimer.singleShot(100, self.input.setFocus)

    def _warmup_kb_cache(self):
        """On startup, silently pre-cache any KB docs from previous sessions."""
        def _run():
            try:
                db = kb_load()
                if not db: return
                _cache_load()
                total = 0
                for name, entry in db.items():
                    text = entry.get("text","")
                    if text: total += kb_auto_cache(name, text)
                if total: log.info(f"KB warmup: {total} entries cached from {len(db)} docs")
            except Exception as e: log.warning(f"KB warmup: {e}")
        threading.Thread(target=_run, daemon=True, name="kb_warmup").start()

    def _warmup_resume_cache(self):
        """Pre-populate the answer cache with hardcoded resume Q&A so common
        interview/self-intro questions answer instantly (⚡) with no AI call."""
        def _run():
            try:
                _cache_load()
                n = 0
                for q, a in {**_RESUME_QA, **_DEVOPS_QA, **_CHECKLIST_QA}.items():
                    if not cache_get(q):
                        cache_set(q, a, flush=False)
                        n += 1
                if n:
                    _cache_flush()
                    log.info(f"Resume+DevOps+Checklist warmup: {n} Q&A pairs cached")
            except Exception as e:
                log.warning(f"Resume warmup: {e}")
        threading.Thread(target=_run, daemon=True, name="resume_warmup").start()

    def _kb_quick_upload(self):
        """📚 toolbar — import KB file(s) directly, auto-cache answers.
        File parsing runs in a background thread so large PDFs/DOCX/ZIPs
        never block the GUI thread (this was the main cause of hangs)."""
        files, _ = QFileDialog.getOpenFileNames(
            self, "Import Knowledge Base Files", "",
            "Documents (*.pdf *.docx *.doc *.txt *.csv *.md *.zip);;All Files (*)")
        if not files: return
        self.status_lbl.setText(f"⏳ Importing {len(files)} file(s)…")

        def _run():
            db = kb_load(); total_cached = 0; names = []
            try:
                import zipfile, tempfile
                expanded = []
                for fpath in files:
                    if fpath.lower().endswith(".zip"):
                        try:
                            tmpdir = tempfile.mkdtemp(prefix="jarvis_kb_")
                            with zipfile.ZipFile(fpath) as z:
                                z.extractall(tmpdir)
                            for root, _, fs in os.walk(tmpdir):
                                for fn in fs:
                                    if fn.lower().endswith((".pdf",".docx",".doc",".txt",".csv",".md")):
                                        expanded.append(os.path.join(root, fn))
                        except Exception as e:
                            log.warning(f"zip extract {fpath}: {e}")
                    else:
                        expanded.append(fpath)

                for fpath in expanded:
                    name = Path(fpath).name
                    names.append(name)
                    try:
                        text = kb_import(fpath)
                        db[name] = {"text": text, "imported": time.time()}
                        n = kb_auto_cache(name, text)
                        total_cached += n
                        log.info(f"KB quick upload: {name} → {n} cache entries")
                    except Exception as e:
                        log.warning(f"KB import {name}: {e}")
                    QThread.msleep(5)   # yield between files
                kb_save(db)
            except Exception as e:
                log.error(f"_kb_quick_upload bg: {e}")

            def _done():
                msg = f"⚡ KB: {len(names)} file(s) → {total_cached} answers cached"
                self.status_lbl.setText(msg)
                self._jarvis(f"✅ Knowledge base updated: {', '.join(names)}\n"
                             f"Cached {total_cached} answer entries — questions will now show ⚡ instantly.")
                QTimer.singleShot(6000, lambda: self.status_lbl.setText(
                    "Ready  ·  Ctrl+Alt+H=hide  ·  ~=click-through  ·  Ctrl+Shift+M=cursor"))
            try:
                QApplication.instance().postEvent(self, _CallbackEvent(_done))
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True, name="kb_import").start()

    def _open_tools(self):
        """Open the Eye Contact Correction + Auto Cursor-Hide tools panel.
        Engines are created here (not at startup) to avoid loading
        OpenCV/pyvirtualcam DLLs at process start, which causes the
        0x0000000000000000 null-deref crash in pythonw.exe."""
        if self._tools_panel and self._tools_panel.isVisible():
            self._tools_panel.raise_(); self._tools_panel.activateWindow(); return
        # Lazy-create engines on first open
        if self._gaze_engine is None:
            try:
                self._gaze_engine = GazeCorrectionEngine()
            except Exception as e:
                log.error(f"GazeCorrectionEngine init failed: {e}")
                _stealth_static_msgbox(QMessageBox.Icon.Warning, self, "Tools", f"Gaze engine failed to load:\n{e}\n\nMake sure opencv-python is installed.")
                self._gaze_engine = None
        if self._cursor_auto is None:
            try:
                self._cursor_auto = CursorAutoHide()
            except Exception as e:
                log.error(f"CursorAutoHide init failed: {e}")
                self._cursor_auto = None
        if self._gaze_engine is None and self._cursor_auto is None:
            return
        self._tools_panel = ToolsPanel(self, self._gaze_engine, self._cursor_auto)
        pos = self.pos()
        self._tools_panel.move(pos.x() + self.width() + 8, pos.y())
        self._tools_panel.show()

    def _quit_confirm(self):
        """Called by tray 'Quit' and toolbar ✕ — asks before actually quitting.
        Ctrl+Shift+Q bypasses this and calls _quit() directly (force path)."""
        dlg = QMessageBox(self)
        dlg.setWindowTitle("Quit JARVIS?")
        dlg.setText("Close JARVIS completely?\n\nTip: use  ─  (Hide) or Ctrl+Alt+H to keep it running in the background.")
        dlg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dlg.setDefaultButton(QMessageBox.StandardButton.No)
        dlg.setStyleSheet("""
            QMessageBox { background:#0a0e14; color:#e6edf3; }
            QLabel       { color:#e6edf3; font-size:11px; }
            QPushButton  { background:#161b22; color:#e6edf3; border:1px solid #30363d;
                           border-radius:4px; padding:4px 16px; min-width:60px; }
            QPushButton:hover { border-color:#00ff88; color:#00ff88; }
        """)
        _stealth_msgbox(dlg)
        if dlg.exec() == QMessageBox.StandardButton.Yes:
            self._quit()

    def _quit(self):
        """Hard quit — no confirmation. Called directly by Ctrl+Shift+Q."""
        log.info("_quit called"); _mark_quit()
        if getattr(self, "_cursor_hidden", False):
            try: _set_system_cursor_hidden(False)
            except Exception: pass
        try: self._tp_timer.stop()
        except Exception: pass
        try:
            if hasattr(self,"_mic_mgr"): self._mic_mgr.stop()
        except Exception: pass
        v=self._voice; self._voice=None
        if v:
            try: v.heard.disconnect(); v.status.disconnect()
            except Exception: pass
            threading.Thread(target=lambda:v.stop(), daemon=True).start()
        if self._dictating: self._dictate_stop()
        try:
            if self._gaze_engine: self._gaze_engine.stop()
        except Exception: pass
        try:
            if self._cursor_auto: self._cursor_auto.stop()
        except Exception: pass
        _cache_flush()          # persist any in-memory cache entries
        save_cfg(self.cfg); log.info("quit OK")
        QApplication.instance().quit()

    def _start_mic_manager(self):
        self._mic_mgr=MicManager(preferred_idx=self.cfg.get("mic_index",-1))
        self._mic_mgr.best_mic.connect(self._on_best_mic)
        self._mic_mgr.status.connect(lambda s: None)
        self._mic_mgr.start()
        # Always-on mic: open the voice engine right after launch and keep it alive
        # (re-opens by itself if the device drops or the engine dies).
        QTimer.singleShot(3000, self._voice_warm)
        self._voice_wd = QTimer(self); self._voice_wd.timeout.connect(self._voice_warm)
        self._voice_wd.start(8000)

    def _voice_warm(self):
        try:
            if self._ptt_on or getattr(self, "_dictating", False): return
            if not load_cfg().get("voice_ptt_warm", False): return   # single always-on engine owns the mic
            v = self._voice
            if v and v.isRunning(): return
            _t = getattr(self, "_vstop_thread", None)
            if _t and _t.is_alive(): return
            log.info("voice: (re)starting always-on mic engine")
            self._start_ptt_voice()
        except Exception: log.warning(f"_voice_warm: {traceback.format_exc()}")

    def _on_best_mic(self, idx, name):
        if idx!=self.cfg.get("mic_index",-1):
            self.cfg["mic_index"]=idx; save_cfg(self.cfg)
            # Never tear down a voice engine that's mid-recording just because
            # a background rescan suggests a different device — that silently
            # kills whatever the user is currently saying into the mic.
            if (self._voice and self._voice.isRunning()
                    and self._voice.mic_index!=idx and not self._ptt_on):
                self._stop_voice()

    def _start_global_hotkeys(self):
        def on_toggle():       QTimer.singleShot(0,self._toggle_vis)
        def on_ptt_start():    QTimer.singleShot(0,self._ptt_press)
        def on_ptt_stop():     QTimer.singleShot(0,self._ptt_release)
        def on_mute():         QTimer.singleShot(0,lambda: self._key_mute(True))
        def on_unmute():       QTimer.singleShot(0,lambda: self._key_mute(False))
        def on_submit():       QTimer.singleShot(0,self._ptt_submit)
        def on_hard_quit():    QTimer.singleShot(0,self._quit)
        def on_focus():        QTimer.singleShot(0,self._focus_window)
        def on_clickthrough(): QTimer.singleShot(0,lambda: self._set_clickthrough(not self._clickthrough))
        def on_cursor_toggle(): QTimer.singleShot(0, self._toggle_cursor_hidden)
        def on_opacity_up():   QTimer.singleShot(0, lambda: self._opacity_step(5))
        def on_opacity_down(): QTimer.singleShot(0, lambda: self._opacity_step(-5))
        def is_typing():       return self.input.hasFocus()
        def is_visible():      return self.isVisible()
        GlobalHotkeys(on_toggle,on_ptt_start,on_ptt_stop,on_submit,
                      on_hard_quit,on_focus,on_clickthrough,on_cursor_toggle,
                      on_opacity_up,on_opacity_down,
                      is_typing,is_visible,on_mute,on_unmute).start()

    def _focus_window(self):
        """Page Up: bring JARVIS to front and focus input."""
        if not self.isVisible(): self._show()
        self.raise_(); self.activateWindow()
        QTimer.singleShot(100,self.input.setFocus)

    def _restore_pos(self):
        pos=self.cfg.get("position"); scr=QApplication.primaryScreen().availableGeometry()
        if pos:
            x=max(0,min(pos[0],scr.width()-self.width()-10))
            y=max(0,min(pos[1],scr.height()-self.height()-10))
            self.move(x,y)
        else: self.move(scr.width()-self.width()-10,scr.height()-self.height()-10)

    def _init_stats(self):
        psutil.cpu_percent(0)
        t=QTimer(self); t.timeout.connect(self._stats); t.start(5000)

    def _stats(self):
        try:
            c=psutil.cpu_percent(0); r=psutil.virtual_memory().percent
            self.stats_lbl.setText(f"C{c:.0f} R{r:.0f}")
        except Exception: pass

    def mousePressEvent(self, e):
        if e.button()==Qt.MouseButton.LeftButton:
            if e.position().y()<30:
                self.dragging=True; self.drag_pos=e.globalPosition().toPoint()-self.frameGeometry().topLeft()
            else:
                self.dragging=False; self.input.setFocus()

    def mouseMoveEvent(self, e):
        if self.dragging and e.buttons()==Qt.MouseButton.LeftButton:
            self.move(e.globalPosition().toPoint()-self.drag_pos)

    def mouseReleaseEvent(self, e):
        self.dragging=False; self.cfg["position"]=[self.x(),self.y()]; save_cfg(self.cfg)

    def _expand(self):
        if not self.expanded:
            self.expanded=True; self.chat_panel.setVisible(True); self.ptt_bar.setVisible(True)
            self.exp_btn.setText("▲"); self.setFixedHeight(402)
            self.setWindowOpacity(self.cfg.get("opacity", 50) / 100.0)

    def _toggle(self):
        self.expanded=not self.expanded
        self.chat_panel.setVisible(self.expanded); self.ptt_bar.setVisible(self.expanded)
        self.exp_btn.setText("▲" if self.expanded else "▼")
        self.setFixedHeight(402 if self.expanded else 108)
        self.setWindowOpacity(self.cfg.get("opacity", 50) / 100.0)
        if self.expanded:
            QTimer.singleShot(60,lambda: self.scroll.verticalScrollBar().setValue(
                self.scroll.verticalScrollBar().maximum()))

    def _toggle_wide(self):
        self._wide=not self._wide; self.cfg["wide"]=self._wide; save_cfg(self.cfg)
        self.setFixedWidth(520 if self._wide else 310)
        self.setWindowOpacity(self.cfg.get("opacity", 50) / 100.0)
        self.wide_btn.setText("⇦" if self._wide else "⇔")
        self._tp_win=60 if self._wide else 42

    def eventFilter(self, obj, event):
        t=event.type()
        if t==QEvent.Type.KeyPress:
            key=event.key()
            if key==Qt.Key.Key_Up:
                self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().value()-40); return True
            if key==Qt.Key.Key_Down:
                self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().value()+40); return True
            if key in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
                self._send(); return True
            if key==Qt.Key.Key_Alt and not event.isAutoRepeat():
                if not self.isVisible(): self._show()
                if not self.expanded: self._expand()
                self.activateWindow(); self.raise_()
                self.input.setFocus(); self.input.selectAll()
                self.status_lbl.setText("✏ Type your question and press Enter…"); return True
        return super().eventFilter(obj,event)

    # ── Always-on capture: hold Shift/Space = I'm talking -> mute, release -> capture again ──
    _LBL_IDLE = "🎙 Always listening  ·  hold Shift/Space = mute while I talk  ·  Ctrl = push-to-talk"
    def _al_apply_mute(self):
        al = self._al
        if al is not None:
            try: al.set_muted(bool(self._key_muted or self._ptt_on or self._dictating))
            except Exception: pass

    def _key_mute(self, on):
        self._key_muted = bool(on)
        self._al_apply_mute()
        try:
            if on:
                self.ptt_lbl.setText("🔇 MUTED while you talk — release to resume")
                self.ptt_lbl.setStyleSheet("color:#ffaa00;font-size:9px;font-weight:bold;")
                self.status_lbl.setText("🔇 Muted (you are talking)")
            elif not self._ptt_on:
                self.ptt_lbl.setText(self._LBL_IDLE)
                self.ptt_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
                self.status_lbl.setText("👂 Listening…")
        except Exception: pass

    def _ptt_submit(self):
        if self._ptt_on: self._ptt_release()

    def _mic_btn_toggled(self, checked):
        if checked: self._ptt_press()
        else:       self._ptt_release()

    def _ptt_press(self):
        if self._ptt_on: return
        if self._dictating: self._dictate_stop()   # don't run both mic paths at once
        self._ptt_on=True; self._al_apply_mute()
        self.mic_btn.blockSignals(True); self.mic_btn.setChecked(True); self.mic_btn.blockSignals(False)
        if not self.expanded: self._expand()
        # Voice engine may still be warming up (first use / just reconnected
        # after a device fail) — tell the user explicitly instead of a
        # silent "LISTENING" that's actually not capturing anything yet.
        v = self._voice
        ready = bool(v and v.isRunning() and v._ready_evt.is_set())
        if ready:
            self.ptt_lbl.setText("🔴 LISTENING… click mic or Space to send")
            self.status_lbl.setText("🔴 Listening…")
        else:
            self.ptt_lbl.setText("⏳ Mic warming up — keep holding…")
            self.status_lbl.setText("⏳ Starting mic (first use can take a few seconds)…")
        self.ptt_lbl.setStyleSheet("color:#ff4466;font-size:9px;font-weight:bold;")
        self.mic_btn.setStyleSheet("QPushButton{background:#cc0000;color:#fff;border:1px solid #ff4466;border-radius:5px;font-size:13px;}")
        if ready:
            v.start_recording()
        elif v and v.isRunning():
            def _arm(v=v):                       # engine still warming: arm it when ready
                if v._ready_evt.wait(timeout=90) and self._voice is v and self._ptt_on:
                    QTimer.singleShot(0, v.start_recording)
            threading.Thread(target=_arm, daemon=True, name="ptt_arm2").start()
        else:
            self._start_ptt_voice()

    def _ptt_release(self):
        if not self._ptt_on: return
        self._ptt_on=False; self._al_apply_mute()
        try:
            self.mic_btn.blockSignals(True); self.mic_btn.setChecked(False); self.mic_btn.blockSignals(False)
            self.mic_btn.setStyleSheet("QPushButton{background:#161b22;color:#00ff88;border:1px solid #00ff88;border-radius:5px;font-size:13px;}")
            self.ptt_lbl.setText(self._LBL_IDLE)
            self.ptt_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
        except Exception: pass
        v=self._voice
        if v and v._ready_evt.is_set() and v._recording:
            # Normal case: mic was already capturing — stop and let the
            # recognise callback fire with whatever audio was queued.
            self.status_lbl.setText("Processing…")
            try: v.stop_recording()
            except Exception as e: log.warning(f"stop_recording: {e}")
        else:
            # Mic was still warming up when PTT was released (the race this
            # fixes) — nothing was ever recording, so there's no audio to
            # process. Tell the user plainly instead of silently doing
            # nothing, since the old code just dropped this case.
            self.status_lbl.setText("⚠ Released before mic was ready — hold Ctrl a bit longer and try again")
            if v:
                try: v.stop_recording()
                except Exception: pass

    def _start_ptt_voice(self):
        _t=getattr(self,"_vstop_thread",None)
        if _t and _t.is_alive(): _t.join(2.5)
        self.cfg=load_cfg(); mic_idx=self.cfg.get("mic_index",-1)
        self._voice=VoiceEngine(mic_index=mic_idx)
        self._voice.heard.connect(self._on_voice)
        self._voice.status.connect(self._on_voice_status)
        self._voice.start()
        v = self._voice
        def _wait_then_arm():
            # Wait for mic to be ready (calibration + listen_in_background active).
            # Dell 7400 / Realtek combos can legitimately take several
            # seconds on first open — 12s covers 3 retry attempts x rate
            # fallback. Poll self._ptt_on the whole time (not just once at
            # the end) so a press that's still held when readiness finally
            # arrives gets recording armed immediately, closing the race
            # where a fast release-before-ready used to lose the phrase
            # with zero feedback.
            got_ready = v._ready_evt.wait(timeout=12)
            if self._voice is not v: return   # engine was replaced meanwhile
            if not got_ready:
                if self._ptt_on:
                    QTimer.singleShot(0, lambda: self.status_lbl.setText(
                        "⚠ Mic still not ready after 12s — check mic in Settings"))
                return
            if self._ptt_on:
                QTimer.singleShot(0, v.start_recording)
                QTimer.singleShot(0, lambda: self.ptt_lbl.setText(
                    "🔴 LISTENING… click mic or Space to send"))
                QTimer.singleShot(0, lambda: self.status_lbl.setText("🔴 Listening…"))
            # If PTT was already released, recording stays False — _ptt_release
            # already told the user to try again, so nothing more to do here.
        threading.Thread(target=_wait_then_arm, daemon=True, name="ptt_arm").start()

    # ── Always-listening (hands-free): every finished phrase is answered ─
    def _always_listen_tick(self):
        try:
            if load_cfg().get("always_listen", True) and not self._dictating:
                al = self._al
                if al is None or not al.isRunning():
                    al = (globals().get("AlwaysListenEngine") or LiveDictationEngine)(mic_index=load_cfg().get("mic_index", -1))
                    al.final.connect(self._on_auto_heard)
                    al.status.connect(lambda s: self.mic_stat.setText(s[:22]) if s else None)
                    self._al = al; al.start(); self._al_apply_mute()
                    log.info("always-listen engine started")
            elif self._al is not None:
                self._stop_always()
        except Exception:
            log.error(f"always-listen tick:\n{traceback.format_exc()}")
        QTimer.singleShot(8000, self._always_listen_tick)      # self-healing watchdog

    def _stop_always(self):
        al = self._al; self._al = None
        if al:
            try: al.final.disconnect(); al.status.disconnect()
            except Exception: pass
            threading.Thread(target=al.stop, daemon=True, name="al_stop").start()

    def _on_auto_heard(self, text):
        try:
            text = (text or "").strip()
            now = time.time()
            if self._ptt_on or self._dictating: return            # manual mode owns the mic
            if now < self._al_busy_until: return                   # still answering the last one
            if len(text.split()) < 2 and not text.endswith("?"): return   # only single-word fillers dropped
            if text.lower() == self._al_last[0] and now - self._al_last[1] < 8: return
            self._al_last = (text.lower(), now)
            self._al_busy_until = now + 1.0
            log.info(f"always-listen heard: '{text[:60]}'")
            self._on_voice(text)
        except Exception:
            log.error(f"_on_auto_heard:\n{traceback.format_exc()}")

    def _on_voice_status(self, s):
        self.mic_stat.setText(s[:22])
        if any(x in s for x in ["⚠","No mic","pip install","No internet"]):
            self.status_lbl.setText(s[:80]); self.ptt_lbl.setText(s[:80])
            self.ptt_lbl.setStyleSheet("color:#ff4466;font-size:9px;")

    def _on_voice(self, cmd):
        if not cmd or not cmd.strip(): return
        self._ptt_on=False; self._al_apply_mute()
        try:
            self.mic_btn.blockSignals(True); self.mic_btn.setChecked(False); self.mic_btn.blockSignals(False)
            self.ptt_lbl.setText(self._LBL_IDLE)
            self.ptt_lbl.setStyleSheet("color:#00ff88;font-size:9px;")
            self.mic_btn.setStyleSheet("QPushButton{background:#161b22;color:#484f58;border:1px solid #30363d;border-radius:5px;font-size:13px;}")
        except Exception: pass
        v=self._voice
        if v:
            try: v.stop_recording()
            except Exception: pass
        self._add(cmd,"user"); self.status_lbl.setText("Thinking…")
        log.info(f"voice: '{cmd[:60]}'")
        self._process(cmd, from_voice=True)

    def _stop_voice(self):
        v=self._voice
        if not v: return
        self._voice=None
        try: v.heard.disconnect(); v.status.disconnect()
        except Exception: pass
        _t=threading.Thread(target=lambda:v.stop(), daemon=True, name="vstop"); self._vstop_thread=_t; _t.start()
        self.mic_stat.setText("")

    # ── Live dictation (Gboard-style, types into input box only) ────
    def _dictate_btn_toggled(self, checked):
        if checked: self._dictate_start()
        else:       self._dictate_stop()

    def _dictate_start(self):
        if self._dictating: return
        if self._ptt_on: self._ptt_release()   # don't run both mic paths at once
        self._dictating = True
        if not self.expanded: self._expand()
        self.input.setFocus()
        # Anything already typed stays; new words are appended after it.
        base = self.input.text()
        self._dictate_base = base + (" " if base and not base.endswith(" ") else "")
        self.dictate_btn.setStyleSheet("QPushButton{background:#cc0000;color:#fff;border:1px solid #ff4466;border-radius:5px;font-size:13px;}")
        self.status_lbl.setText("⌨ Dictating… speak now")
        self.cfg=load_cfg(); mic_idx=self.cfg.get("mic_index",-1)
        eng = LiveDictationEngine(mic_index=mic_idx)
        eng.partial.connect(self._on_dictate_partial)
        eng.final.connect(self._on_dictate_final)
        eng.status.connect(self._on_dictate_status)
        self._dictate = eng
        eng.start()

    def _dictate_stop(self):
        if not self._dictating: return
        self._dictating = False
        try:
            self.dictate_btn.blockSignals(True); self.dictate_btn.setChecked(False); self.dictate_btn.blockSignals(False)
        except Exception: pass
        self.dictate_btn.setStyleSheet("QPushButton{background:#161b22;color:#484f58;border:1px solid #30363d;border-radius:5px;font-size:13px;}QPushButton:hover{border-color:#00ff88;color:#00ff88;}")
        self.status_lbl.setText("Ready")
        eng = self._dictate
        self._dictate = None
        if eng:
            try: eng.partial.disconnect(); eng.final.disconnect(); eng.status.disconnect()
            except Exception: pass
            threading.Thread(target=lambda: eng.stop(), daemon=True, name="dictstop").start()

    def _on_dictate_status(self, s):
        if s: self.mic_stat.setText(s[:22])
        if any(x in s for x in ["⚠","No mic","pip install"]):
            self.status_lbl.setText(s[:80])

    def _on_dictate_partial(self, words):
        if not self._dictating: return
        self.input.setText(self._dictate_base + words)
        self.input.setCursorPosition(len(self.input.text()))

    def _on_dictate_final(self, phrase):
        if not self._dictating: return
        self._dictate_base = self._dictate_base + phrase + " "
        self.input.setText(self._dictate_base)
        self.input.setCursorPosition(len(self.input.text()))

    def _show_cache_browser(self):
        """Pop up a searchable list of all cached Q&A pairs.
        Clicking one pastes the question into the input box so the
        cached answer fires instantly on send."""
        _cache_load()
        if not _CACHE_MEM:
            _stealth_static_msgbox(QMessageBox.Icon.Information, self,"Cache","No cached answers yet.\nAsk some questions first!")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Cached Answers ({len(_CACHE_MEM)} entries)")
        dlg.setMinimumSize(420, 380)
        dlg.resize(460, 480)
        dlg.setStyleSheet("QDialog{background:#0a0e14;color:#e6edf3;}"
            "QLineEdit{background:#0d1117;color:#c9d1d9;border:1px solid #21262d;border-radius:4px;padding:4px 8px;}"
            "QListWidget{background:#0d1117;color:#c9d1d9;border:1px solid #21262d;border-radius:4px;}"
            "QListWidget::item:selected{background:#1f6feb;color:#fff;}"
            "QListWidget::item:hover{background:#161b22;}"
            "QPushButton{background:#161b22;color:#e6edf3;border:1px solid #30363d;border-radius:4px;padding:5px 14px;}"
            "QPushButton:hover{border-color:#00ff88;color:#00ff88;}"
            "QLabel{color:#484f58;font-size:9px;}")
        vl = QVBoxLayout(dlg)

        srch = QLineEdit(); srch.setPlaceholderText("🔍  Search questions…")
        vl.addWidget(srch)

        lst = QListWidget(); lst.setSpacing(2)
        vl.addWidget(lst)

        preview = QLabel(""); preview.setWordWrap(True)
        preview.setStyleSheet("color:#00ff88;font-size:10px;padding:4px;")
        vl.addWidget(preview)

        entries = sorted(_CACHE_MEM.values(), key=lambda e: e.get("ts",0), reverse=True)

        def _populate(filter_text=""):
            lst.clear()
            ft = filter_text.strip().lower()
            for e in entries:
                q = e.get("q","")
                if ft and ft not in q.lower(): continue
                item = QListWidgetItem(q[:80] + ("…" if len(q)>80 else ""))
                item.setData(256, e)   # store full entry
                lst.addItem(item)
            lst.setCurrentRow(0)

        def _on_select():
            sel = lst.currentItem()
            if not sel: preview.setText(""); return
            e = sel.data(256)
            ans = e.get("reply","")
            preview.setText(ans[:200] + ("…" if len(ans)>200 else ""))

        def _on_use():
            sel = lst.currentItem()
            if not sel: return
            e = sel.data(256)
            self.input.setText(e.get("q",""))
            dlg.accept()
            self._send()

        def _on_delete():
            sel = lst.currentItem()
            if not sel: return
            e   = sel.data(256)
            key = _ck(e.get("q",""))
            _CACHE_MEM.pop(key, None)
            _cache_flush()
            _populate(srch.text())

        srch.textChanged.connect(_populate)
        lst.currentItemChanged.connect(lambda *_: _on_select())
        lst.itemDoubleClicked.connect(lambda *_: _on_use())

        br = QHBoxLayout()
        b_use = QPushButton("✓ Use this answer")
        b_use.setStyleSheet("QPushButton{background:#001a10;color:#00ff88;border:1px solid #00ff88;border-radius:4px;padding:5px 14px;}QPushButton:hover{background:#00ff88;color:#000;}")
        b_del = QPushButton("🗑 Delete")
        b_del.setStyleSheet("QPushButton{background:#1a0010;color:#ff4466;border:1px solid #ff4466;border-radius:4px;padding:5px 10px;}QPushButton:hover{background:#ff4466;color:#fff;}")
        b_cls = QPushButton("Close")
        b_use.clicked.connect(_on_use)
        b_del.clicked.connect(_on_delete)
        b_cls.clicked.connect(dlg.reject)
        br.addWidget(b_use); br.addWidget(b_del); br.addStretch(); br.addWidget(b_cls)
        vl.addLayout(br)
        _populate()
        _stealth_msgbox(dlg)   # works for any QDialog, not just QMessageBox
        dlg.exec()

    def _tp_start(self, text):
        if not text: return
        self._tp_text=text; self._tp_full=text+"                                        "
        self._tp_offset=0; self._tp_running=True
        self.tp_lbl.setText(self._tp_full[:self._tp_win])
        self._tp_timer.start(max(25,210-self.tp_speed.value()*20))

    def _tp_tick(self):
        if not self._tp_running or not self._tp_full: return
        self._tp_offset+=1
        window=self._tp_full[self._tp_offset:self._tp_offset+self._tp_win]
        if not window.strip(): self._tp_stop(); return
        self.tp_lbl.setText(window)

    def _tp_stop(self):
        self._tp_running=False; self._tp_timer.stop()
        self.tp_lbl.setText(self._tp_text[:self._tp_win] if self._tp_text else "")

    def _tp_speed_changed(self, val):
        self.cfg["tp_speed"]=val; save_cfg(self.cfg)
        if self._tp_running: self._tp_timer.start(max(25,210-val*20))

    def _add(self, text, role, provider=""):
        b=Bubble(text,role,provider); self.inner_lay.addWidget(b)
        sb=self.scroll.verticalScrollBar()
        if sb.value()>=sb.maximum()-60:
            QTimer.singleShot(50,lambda: sb.setValue(sb.maximum()))

    def _jarvis(self, text, provider=""):
        self._add(text,"jarvis",provider)
        self.status_lbl.setText(text.split("\n")[0][:55])
        clean=re.sub(r'\{[^}]*"action"[^}]*\}','',text,flags=re.DOTALL)
        clean=re.sub(r'[ \t\n\r]+',' ',clean).strip()
        if clean: QTimer.singleShot(0,lambda: self._tp_start(clean))

    def _send(self):
        text=self.input.text().strip()
        if not text: return
        self.input.clear(); self._expand(); self._add(text,"user"); self._process(text)

    def _process(self, text, from_voice=False):
        # "Tell me about yourself" / "introduce yourself" — answer instantly
        # from the About Me text in Settings instead of calling an AI API.
        # No network round-trip, so this is effectively instant (<0.3s).
        about = self.cfg.get("about_me","").strip()
        if about and _SELF_INTRO_RE.search(text):
            self._jarvis(about)
            self.ai_msgs.append({"role":"user","content":text})
            self.ai_msgs.append({"role":"assistant","content":about})
            self.status_lbl.setText("⚡ Instant (About Me)")
            return
        _step("search: cache_get")
        cached=cache_get(text)
        _step("search: cache_get done")
        if cached:
            # Personalise KB answers with resume context if available
            if cached.startswith("[From KB:"):
                resume = self.cfg.get("resume","")
                about  = self.cfg.get("about_me","")
                jd     = self.cfg.get("jd","")
                if resume or about:
                    # Strip the [From KB: X] header, then let AI personalise
                    # the answer using resume context
                    kb_text = re.sub(r'^\[From KB:[^\]]*\]\s*','', cached)
                    sys_prompt = build_prompt(about, resume, jd, kb_text)
                    msgs = [{"role":"system","content":sys_prompt},
                            {"role":"user","content":text}]
                    self.status_lbl.setText("⚡ KB → personalising…")
                    rw=RaceWorker(self.cfg,msgs); rw.done.connect(self._on_ai)
                    rw.all_fail.connect(lambda e: (self._jarvis(cached),
                                                   self.status_lbl.setText("⚡ KB")))
                    self._workers.append(rw); rw.start()
                    self.ai_msgs.append({"role":"user","content":text})
                    return
            self._jarvis(cached)
            src = "⚡ KB" if cached.startswith("[From KB:") else "⚡ Cached"
            self.status_lbl.setText(src); return
        _step('search: kb_search')
        kb_ctx=kb_search(text)
        _step('search: kb_search done')
        sys_prompt=build_prompt(self.cfg.get("about_me",""),self.cfg.get("resume",""),
                                self.cfg.get("jd",""),kb_ctx)
        msgs=[{"role":"system","content":sys_prompt}]
        history=[m for m in self.ai_msgs[1:] if m["role"] in ("user","assistant")][-6:]
        msgs+=history; msgs.append({"role":"user","content":text})
        self.status_lbl.setText("Thinking…")
        for w in self._workers:
            try:
                if not w.isFinished(): w._won.set()
            except Exception: pass
        _retire_workers(self._workers)
        _step("search: starting AI race")
        rw=RaceWorker(self.cfg,msgs); rw.done.connect(self._on_ai)
        rw.all_fail.connect(lambda e: self._jarvis(f"⚠ {e}"))
        self._workers.append(rw); rw.start()
        self.ai_msgs.append({"role":"user","content":text})

    def _on_ai(self, reply, provider):
        display=re.sub(r'\{[^}]*"action"[^}]*\}','',reply,flags=re.DOTALL).strip()
        if not display: return
        self._jarvis(display)
        self.ai_msgs.append({"role":"assistant","content":display})
        if len(self.ai_msgs)>=2:
            last_user=next((m["content"] for m in reversed(self.ai_msgs[:-1]) if m["role"]=="user"),None)
            if last_user: cache_set(last_user,display)
        for line in reply.splitlines():
            s=line.strip()
            if s.startswith("{") and '"action"' in s:
                try:
                    act=json.loads(s)
                    if act.get("action","none")!="none":
                        aw=ActionWorker(act); aw.result.connect(self._jarvis)
                        self._workers.append(aw); aw.start()
                except Exception: pass
                break

    def _settings(self):
        if platform.system()=="Windows":
            try:
                import ctypes; u32=_win32_user32(); hwnd=int(self.winId())
                GWL_EXSTYLE=-20; WS_EX_NOACTIVATE=0x08000000
                style=u32.GetWindowLongW(hwnd,GWL_EXSTYLE)
                u32.SetWindowLongW(hwnd,GWL_EXSTYLE,style&~WS_EX_NOACTIVATE)
            except Exception: pass
        dlg=SettingsDialog(self.cfg,self); self._settings_dlg=dlg
        dlg.exec()
        self._settings_dlg=None
        self.cfg=load_cfg(); self._apply_stealth(); self._upd_race_lbl()
        self.ai_msgs[0]={"role":"system","content":build_prompt(self.cfg.get("about_me",""))}
        self.tp_speed.setValue(self.cfg.get("tp_speed",4))
        self._stop_voice(); self._stop_always()
        if self._dictating: self._dictate_stop()
        if hasattr(self,"_mic_mgr"):
            self._mic_mgr.preferred=self.cfg.get("mic_index",-1); self._mic_mgr.force_rescan()

    def closeEvent(self, e):
        log.info("closeEvent → hiding (use Ctrl+Shift+Q to quit)")
        e.ignore(); self._hide()

# ── Entry ─────────────────────────────────────────────────────────
def _ensure_single_instance():
    """
    Guarantee only ONE JARVIS runs at a time.
    Strategy:
    1. Windows: CreateMutex (most reliable — survives crashes)
    2. Lock file + PID check with process name verification
    3. Kill any stale python.exe/pythonw.exe running jarvis_v9.py
    """
    # ── Method 1: Windows named mutex ─────────────────────────────────
    if platform.system() == "Windows":
        try:
            import ctypes
            mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\JARVIS_V9_SINGLE")
            err   = ctypes.windll.kernel32.GetLastError()
            if err == 183:   # ERROR_ALREADY_EXISTS
                # Another JARVIS is running — show it and exit
                log.info("JARVIS already running (mutex) — bringing it to front and exiting")
                # Try to find and show the existing window
                try:
                    HWND_BROADCAST = 0xFFFF
                    WM_USER_SHOW   = 0x0500 + 1
                    ctypes.windll.user32.PostMessageW(HWND_BROADCAST, WM_USER_SHOW, 0, 0)
                except Exception: pass
                time.sleep(0.5)
                _mark_quit(); sys.exit(0)
        except Exception as e:
            log.warning(f"mutex: {e}")

    # ── Method 2: Lock file with full process verification ─────────────
    lock_file = Path.home() / ".jarvis_v9.lock"
    my_pid    = os.getpid()
    my_script = os.path.abspath(sys.argv[0]).lower()

    def _is_jarvis(pid):
        """Return True only if pid is a running JARVIS process (not just any process)."""
        if pid == my_pid: return False
        try:
            import psutil as _ps
            p = _ps.Process(pid)
            name = p.name().lower()
            if IS_FROZEN:
                # Bundled .exe has its own process name (e.g. "jarvis.exe"),
                # not "python.exe", and won't have "jarvis_v9" on its
                # command line the way a .py invocation does.
                exe_name = os.path.basename(sys.executable).lower()
                return name == exe_name
            if "python" not in name: return False
            cmdline = " ".join(p.cmdline()).lower()
            return "jarvis_v9" in cmdline
        except Exception:
            return False

    try:
        if lock_file.exists():
            try:
                old_pid = int(lock_file.read_text().strip())
                if _is_jarvis(old_pid):
                    log.info(f"JARVIS already running (pid={old_pid}) — exiting")
                    _mark_quit(); sys.exit(0)
                else:
                    # Stale lock — old process is gone or not JARVIS
                    log.info(f"Stale lock (pid={old_pid}) — removing")
            except ValueError:
                pass   # corrupt lock file — continue

        # ── Kill any other orphaned JARVIS instances ───────────────────
        try:
            import psutil as _ps
            my_exe_name = os.path.basename(sys.executable).lower()
            for proc in _ps.process_iter(["pid","name","cmdline"]):
                if proc.info["pid"] in (my_pid, os.getppid()): continue
                name    = (proc.info.get("name") or "").lower()
                cmdline = " ".join(proc.info.get("cmdline") or []).lower()
                is_orphan = (name == my_exe_name) if IS_FROZEN else \
                            ("python" in name and "jarvis_v9" in cmdline)
                if is_orphan:
                    log.info(f"Killing orphaned JARVIS pid={proc.info['pid']}")
                    try: proc.kill()
                    except Exception: pass
        except Exception: pass

        lock_file.write_text(str(my_pid))
        atexit.register(lambda: lock_file.unlink(missing_ok=True))

    except Exception as e:
        log.warning(f"single_instance lock: {e}")

def _create_desktop_shortcut():
    if platform.system()!="Windows": return
    try:
        shortcut=os.path.join(os.environ.get("USERPROFILE",""),"Desktop","JARVIS.lnk")
        if os.path.exists(shortcut): return
        if IS_FROZEN:
            # Bundled .exe IS the program — shortcut points straight at it,
            # using its own embedded icon (no separate .bat/.ico to find).
            target = sys.executable
            here   = os.path.dirname(target)
            icon   = target
        else:
            here=os.path.dirname(os.path.abspath(sys.argv[0]))
            target=os.path.join(here,"START_JARVIS.bat")
            icon=os.path.join(here,"jarvis.ico")
            if not os.path.exists(target): return
        ps=(f'$ws=New-Object -ComObject WScript.Shell;$s=$ws.CreateShortcut("{shortcut}");'
            f'$s.TargetPath="{target}";$s.WorkingDirectory="{here}";$s.IconLocation="{icon}";'
            f'$s.Description="JARVIS";$s.WindowStyle=7;$s.Save()')
        subprocess.run(["powershell","-NoProfile","-ExecutionPolicy","Bypass","-Command",ps],
            creationflags=0x08000000, timeout=5)
    except Exception: pass

def main():
    log.info("main()")
    if platform.system()=="Windows":
        try:
            import ctypes
            ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(),0)
        except Exception: pass

    # Keys are preserved from user settings. Defaults fill missing ones via load_cfg().
    log.info("Config path: " + str(CONFIG_PATH))
    try: _ensure_single_instance()
    except Exception as e: log.error(f"single_instance: {e}")
    try: _create_desktop_shortcut()
    except Exception: pass

    app=QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)

    from PyQt6.QtCore import qInstallMessageHandler
    def _qmsg(mode,ctx,msg):
        if mode>=2: log.error(f"Qt: {msg}")
        else: log.debug(f"Qt: {msg}")
    qInstallMessageHandler(_qmsg)

    pal=QPalette()
    pal.setColor(QPalette.ColorRole.Window,    QColor(10,14,20))
    pal.setColor(QPalette.ColorRole.WindowText,QColor(201,209,217))
    app.setPalette(pal)

    try:
        w = JARVISWidget()
    except Exception:
        err = traceback.format_exc()
        log.critical(f"JARVISWidget init failed:\n{err}")
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0,
                f"JARVIS failed to start:\n\n{err[:400]}\n\nLog: {LOG_PATH}",
                "JARVIS Error", 0x10)
        except Exception: pass
        sys.exit(1)

    # Show window and make sure it's actually visible
    w.show()
    w.raise_()
    w.activateWindow()
    log.info("window shown")

    # Apply stealth after window is fully rendered — not before
    QTimer.singleShot(500,  w._apply_stealth)
    QTimer.singleShot(1500, w._apply_stealth)
    if w.cfg.get("capture_mode") == "auto":
        QTimer.singleShot(1500, lambda: w._set_auto_capture_polling(True))
    app.aboutToQuit.connect(lambda: save_cfg(w.cfg))

    # ── Auto-update from GitHub / GitLab / direct URL ──────────────
    if GITHUB_REPO or AutoUpdater.UPDATE_URL or AutoUpdater.GITLAB_REPO:
        _updater = AutoUpdater()
        def _on_update(sha):
            log.info(f"Update found: {sha} — restarting")
            try: w.status_lbl.setText(f"🔄 Update {sha[:8]} — restarting…")
            except Exception: pass
            def _do_restart():
                time.sleep(3)
                try:
                    args = [sys.executable] + sys.argv
                    if platform.system() == "Windows":
                        subprocess.Popen(args, creationflags=0x00000008)
                    else:
                        subprocess.Popen(args)
                except Exception as e:
                    log.error(f"restart: {e}")
                _mark_quit(); QTimer.singleShot(0, app.quit)
            threading.Thread(target=_do_restart, daemon=True, name="restart").start()
        _updater.update_found.connect(_on_update)
        QTimer.singleShot(5000, _updater.start)   # check 5s after startup

    _hb_timer = QTimer(); _hb_timer.timeout.connect(lambda: _HB.__setitem__(0, time.time()))
    _hb_timer.start(400)
    threading.Thread(target=_watchdog, daemon=True, name="watchdog").start()
    log.info("event loop start")
    code=app.exec()
    log.info(f"exit {code}")
    sys.exit(code)

if __name__=="__main__":
    main()
