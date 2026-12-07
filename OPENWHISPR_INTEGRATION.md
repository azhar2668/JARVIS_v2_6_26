# JARVIS + OpenWhispr voice + eye-contact-cnn

## IMPORTANT - make sure this copy is the one that runs
`JARVIS_RUN.bat` and the desktop shortcut start `%USERPROFILE%\JARVIS\jarvis_v9.py` (the *installed* copy).
Unzipping alone does not replace it. Run **install.bat** from this folder (it re-copies everything,
including `openwhispr\` and `eyecontact\`), or double-click `START_JARVIS.bat` here to run this copy directly.
Proof it is active: `%USERPROFILE%\.jarvis_openwhispr\voice.log` gets a "openwhispr_stt loaded from ..." line at launch.

## Voice (mic always on, hold Shift/Space = mute while you talk)
* ONE always-on engine records everything the mic hears (starts ~4 s after launch, watchdog re-opens it).
* **Hold Shift or Space** (>=0.2 s, no Ctrl/Alt) = you are talking -> capture is MUTED; release -> capturing resumes.
  Works in ANY window (Zoom/Teams/etc.) and while JARVIS is hidden. Ignored while typing in JARVIS's own input box.
  Set `"ptt_shift_global": false` in the config to turn the hold-to-mute keys off.
* Ctrl (JARVIS focused) / mic button = classic push-to-talk, still available; the always-on engine pauses during it.
* Capture: Qt/WASAPI -> Windows waveIn -> sounddevice -> PyAudio; first one that delivers audio wins.
* Speech-to-text: OpenWhispr's whisper.cpp server (local, offline); online Google STT until the model is downloaded.
* Diagnose: `python openwhispr_stt.py --selftest`   and read `%USERPROFILE%\.jarvis_openwhispr\voice.log`.

Config (`~/.jarvis_config.json`): voice_model_size (tiny.en|base.en|small.en|...), voice_silence_ms (1500),
voice_capture_backend (auto|qt|winmm|sounddevice|pyaudio), voice_online_fallback (true), voice_prefetch (true).

## Eye contact in meetings
`eyecontact/` = the eye-contact-cnn "flx" model (weights from the repo, exported to .npz) running on NumPy -
no TensorFlow 1.x / dlib / sockets needed. JARVIS's existing Eye Contact feature (camera -> virtual camera)
now uses it automatically; if it can't load, the old gaussian warp is used.
Config: eyecontact_cnn (true), eyecontact_cam_offset_cm (10 = camera height above screen centre),
eyecontact_focal (650), eyecontact_ipd_cm (6.3). Use the strength slider as before.
The repo has no licence file; weights are used as published there.

OpenWhispr is MIT licensed - see openwhispr/LICENSE-OpenWhispr.txt.
