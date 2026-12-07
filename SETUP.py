"""
JARVIS Bootstrap — run this if install.bat doesn't work.
Works with ANY Python 3.8+ on Windows/Mac/Linux.
No dependencies needed to run this file.

Usage: python SETUP.py
"""
import sys, os, subprocess, platform, urllib.request, time
from pathlib import Path

def msg(text):
    print(f"\n  {text}")

def run(cmd, **kw):
    return subprocess.run(cmd, **kw)

def pip(*args):
    return run([sys.executable, "-m", "pip"] + list(args),
               capture_output=True, text=True)

def main():
    print("\n" + "="*55)
    print("  JARVIS Setup Bootstrap")
    print(f"  Python {sys.version}")
    print(f"  Platform: {platform.platform()}")
    print("="*55)

    jdir = Path.home() / "JARVIS"
    script = jdir / "jarvis_v9.py"
    this_dir = Path(__file__).parent

    # Copy files if needed
    if not script.exists() and (this_dir / "jarvis_v9.py").exists():
        msg("Copying files to ~/JARVIS ...")
        import shutil
        jdir.mkdir(exist_ok=True)
        for f in this_dir.glob("*.*"):
            shutil.copy2(str(f), str(jdir / f.name))
        msg("Files copied.")

    script = jdir / "jarvis_v9.py" if (jdir/"jarvis_v9.py").exists() else this_dir / "jarvis_v9.py"

    # ── Step 1: VC++ Redistributable (Windows only) ──────────────
    if platform.system() == "Windows":
        msg("Step 1: Installing Visual C++ Runtime...")
        vc_url = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
        vc_tmp = Path(os.environ.get("TEMP","C:/Temp")) / "vc_redist.x64.exe"
        try:
            print("    Downloading VC++ redist (~25MB)...", end="", flush=True)
            urllib.request.urlretrieve(vc_url, str(vc_tmp))
            print(" done")
            run([str(vc_tmp), "/install", "/quiet", "/norestart"])
            vc_tmp.unlink(missing_ok=True)
            msg("VC++ Runtime installed OK.")
        except Exception as e:
            msg(f"VC++ download failed ({e}) - continuing anyway")

    # ── Step 2: Upgrade pip ───────────────────────────────────────
    msg("Step 2: Upgrading pip...")
    pip("install", "--upgrade", "pip", "--quiet")

    # ── Step 3: Install each package ─────────────────────────────
    packages = [
        ("PyQt6",                    "PyQt6"),
        ("psutil",                   "psutil"),
        ("SpeechRecognition",        "speech_recognition"),
        ("pyaudio",                  "pyaudio"),
        ("opencv-contrib-python",    "cv2"),
        ("scipy",                    "scipy"),
        ("noisereduce",              "noisereduce"),
        ("vosk",                     "vosk"),
        ("pyvirtualcam",             "pyvirtualcam"),
    ]

    msg("Step 3: Installing packages...")
    for pkg_name, import_name in packages:
        # Check if already importable
        r = run([sys.executable, "-c", f"import {import_name}"],
                capture_output=True)
        if r.returncode == 0:
            print(f"    {pkg_name}: already installed")
            continue

        print(f"    {pkg_name}: installing...", end="", flush=True)

        # Special: uninstall plain opencv before contrib
        if pkg_name == "opencv-contrib-python":
            pip("uninstall", "opencv-python", "opencv-python-headless",
                "-y", "--quiet")

        # Try normal install
        r = pip("install", pkg_name, "--quiet",
                "--disable-pip-version-check")
        if r.returncode == 0:
            print(" OK")
            continue

        # Try --user
        r = pip("install", pkg_name, "--user", "--quiet",
                "--disable-pip-version-check")
        if r.returncode == 0:
            print(" OK (user install)")
            continue

        # Special fallback for pyaudio
        if pkg_name == "pyaudio":
            pip("install", "pipwin", "--quiet")
            run([sys.executable, "-m", "pipwin", "install", "pyaudio"],
                capture_output=True)
            r2 = run([sys.executable, "-c", "import pyaudio"],
                     capture_output=True)
            if r2.returncode == 0:
                print(" OK (via pipwin)")
                continue

        print(f" SKIPPED (optional)")

    # ── Step 4: Verify critical imports ──────────────────────────
    msg("Step 4: Verifying...")
    critical = [
        ("PyQt6.QtWidgets", "PyQt6"),
        ("psutil",          "psutil"),
    ]
    ok = True
    for imp, pkg in critical:
        r = run([sys.executable, "-c", f"import {imp}"],
                capture_output=True)
        if r.returncode == 0:
            print(f"    {pkg}: OK")
        else:
            print(f"    {pkg}: FAILED — {r.stderr.strip()[:80]}")
            ok = False

    if not ok:
        print("\n  CRITICAL: PyQt6 or psutil could not be installed.")
        print("  Try restarting your PC and running SETUP.py again.")
        input("  Press Enter to exit...")
        sys.exit(1)

    # ── Step 5: Camera permission ─────────────────────────────────
    if platform.system() == "Windows":
        msg("Step 5: Granting camera permission...")
        import winreg
        try:
            key = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam"
            for hive in [winreg.HKEY_CURRENT_USER]:
                k = winreg.CreateKey(hive, key)
                winreg.SetValueEx(k, "Value", 0, winreg.REG_SZ, "Allow")
                winreg.CloseKey(k)
                k2 = winreg.CreateKey(hive, key + "\\NonPackaged")
                winreg.SetValueEx(k2, "Value", 0, winreg.REG_SZ, "Allow")
                winreg.CloseKey(k2)
            print("    Camera: Allowed")
        except Exception as e:
            print(f"    Camera permission: {e}")

    # ── Step 6: Register auto-start ───────────────────────────────
    if platform.system() == "Windows":
        msg("Step 6: Registering auto-start...")
        try:
            import winreg
            pwexe = sys.executable.replace("python.exe", "pythonw.exe")
            if not Path(pwexe).exists():
                pwexe = sys.executable
            val = f'"{pwexe}" "{script}"'
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0, winreg.KEY_SET_VALUE)
            winreg.SetValueEx(k, "JARVIS", 0, winreg.REG_SZ, val)
            winreg.CloseKey(k)
            print("    Auto-start registered.")
        except Exception as e:
            print(f"    Auto-start: {e}")

    # ── Step 7: Launch ────────────────────────────────────────────
    msg("Step 7: Launching JARVIS...")
    try:
        pwexe = sys.executable.replace("python.exe", "pythonw.exe")
        if not Path(pwexe).exists():
            pwexe = sys.executable
        subprocess.Popen([pwexe, str(script)],
                         cwd=str(jdir))
        print(f"    Launched: {pwexe} {script}")
        time.sleep(3)

        # Verify running
        import psutil as ps
        running = any("jarvis" in " ".join(p.cmdline()).lower()
                      for p in ps.process_iter(["cmdline"])
                      if p.info.get("cmdline"))
        if running:
            print("\n  ✓ JARVIS is running!")
        else:
            print("\n  Launching with visible console to show any errors...")
            subprocess.run([sys.executable, str(script)])
    except Exception as e:
        print(f"    Launch error: {e}")
        print(f"    Running directly so you can see errors...")
        subprocess.run([sys.executable, str(script)])

    print("\n" + "="*55)
    print("  Setup complete!")
    print(f"  Log: {Path.home()/'jarvis_crash.log'}")
    print("="*55 + "\n")

if __name__ == "__main__":
    main()
