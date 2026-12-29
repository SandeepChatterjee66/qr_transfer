# Video Transfer — Feature Documentation

## Overview

Transfer files between computers by encoding them as a QR code video. The sender plays the video on screen, the user records it with a phone camera, transfers the recording to the target computer, and the receiver decodes the recording back into the original file.

---

## Implemented Features

### 1. Parallel QR Code Generation

Status: Implemented  
File: `sender.py`

Uses `ProcessPoolExecutor` to generate QR code images across all CPU cores simultaneously. For large files with hundreds of QR frames, this is 4-8x faster than sequential generation.

- Auto-detects CPU core count (caps at 8 workers)
- Falls back to sequential for < 10 frames (avoids process spawn overhead)
- Progress bar tracks generation rate (QR/second)

### 2. GPU-Accelerated Video Encoding

Status: Implemented  
File: `sender.py`

Detects and uses FFmpeg with hardware encoders:
- VideoToolbox (macOS): Apple Silicon/Intel GPU
- NVENC (NVIDIA GPUs)
- AMF (AMD GPUs)
- QuickSync (Intel iGPU)

Falls back to OpenCV's `mp4v` codec if FFmpeg is unavailable or GPU encoding fails. Reports which encoder is used.

### 3. GPU-Accelerated Frame Preprocessing

Status: Implemented  
File: `receiver.py`

If OpenCV was built with CUDA support:
- Uploads frames to GPU memory
- Runs grayscale conversion on GPU
- Applies CLAHE contrast equalization on GPU
- Downloads result for QR decode

Falls back to CPU processing automatically if CUDA is unavailable.

### 4. Batch QR Decode (Thread Pool)

Status: Implemented  
File: `receiver.py`

Processes multiple video frames simultaneously using `ThreadPoolExecutor`. Since QR decoding (pyzbar) releases the GIL, threads run the decode step in parallel.

### 5. Smart Frame Skipping

Status: Implemented  
File: `receiver.py`

Skips video frames that are visually identical to the last decoded frame. Two frames count as identical when their mean absolute pixel difference is below 1.0 (out of 255). The sender writes a new image on every video frame at 50 fps (`FRAME_DURATION_MS = 20`). The exceptions are the START and END markers, which repeat on 3 identical frames each. A recording gets duplicate frames when the camera records faster than the screen changes, or when the fullscreen player runs slower than 50 fps. The receiver decodes only the first frame of each run of duplicates. A camera slower than the screen, such as a 30 fps phone, does not produce duplicates. It misses frames instead. Each data frame stays on screen for 60 ms across its 3 positions, so a 30 fps camera still sees it at least once.

It compares pixels instead of histograms, so it detects changes even when the overall color distribution is similar (all frames have the same green background).

### 6. Adaptive Screen Resolution

Status: Implemented  
File: `sender.py`

Auto-detects the screen resolution of the sending computer:
- macOS: `system_profiler SPDisplaysDataType`
- Linux: `xrandr --current`

Generates QR video at native resolution so the QR codes are sharp and decode reliably. Falls back to 1920x1080 if detection fails.

### 7. Three-Position Glare Avoidance

Status: Implemented  
Files: `sender.py`, `utils.py`

Each data frame is displayed at 3 different positions on screen:
1. Top-left corner
2. Center
3. Bottom-right corner

This gives 3 chances to decode each frame. If glare, fingerprints, or reflections obscure one position, another position is likely clear. The receiver tries all occurrences and only needs one successful decode per logical frame.

### 8. START/END Loop Markers

Status: Implemented  
Files: `sender.py`, `receiver.py`, `utils.py`

Special QR frames mark the beginning and end of the data sequence:
- `###START###|session_id|total_frames|hash|filename`
- `###END###|session_id`

When the receiver sees a second START after an END, it knows the video has looped. If all frames are already collected, it stops. Otherwise, it continues through another loop to collect missing frames.

### 9. Fountain Codes (LT Codes)

Status: Implemented  
Files: `utils.py`, `sender.py`, `receiver.py`  
Flag: `--fountain`

Luby Transform fountain codes generate an endless stream of coded blocks from the source data. The receiver can reconstruct the original from any large enough subset (typically ~1.5x the source block count).

This removes the "missing frame" problem. No single frame is required. If you miss 10% of frames, the remaining 90% + some redundancy is enough to recover everything.

Implementation details:
- Robust soliton distribution for degree selection
- Belief propagation (peeling) decoder
- 50% overhead by default (configurable)
- XOR-based block coding

### 10. Reed-Solomon Error Correction

Status: Implemented  
Files: `utils.py`, `sender.py`  
Flag: `--rs`

Adds byte-level error correction to each chunk using Reed-Solomon codes (16 error correction symbols). Can correct up to 8 byte errors per chunk even if the QR decode produces slightly corrupted data.

Uses the `reedsolo` library if installed. Without it, RS is skipped and the rest still works.

### 11. CRC32 Per-Frame Verification

Status: Implemented  
Files: `utils.py`, `sender.py`, `receiver.py`

Every data frame payload includes a CRC32 checksum of the chunk data:
```
D|frame_idx|total|crc32_hex|base64_data
```

The receiver verifies CRC32 before accepting each frame. Frames that fail CRC are rejected (they might decode from another position or loop iteration).

### 12. AES-256-GCM Encryption

Status: Implemented  
Files: `utils.py`, `sender.py`, `receiver.py`  
Flag: `--password <pw>` or `-p <pw>`

Encrypts the compressed file data before encoding into QR frames:
- PBKDF2 key derivation (480,000 iterations)
- AES-256-GCM authenticated encryption
- Random salt + nonce per session

Someone who captures the QR video cannot reconstruct the file without the password.

### 13. Fullscreen QR Player

Status: Implemented  
File: `sender.py`  
Flag: `--fullscreen`

After generating the QR video, opens it in a fullscreen OpenCV window that loops continuously. The user can record the screen with their phone, then press Q or ESC to exit.

The user does not need to open and loop the video in a media player.

### 14. Live Camera Decode

Status: Implemented  
File: `receiver.py`  
Flag: `--live`

Opens the webcam and decodes QR codes in real-time. Shows a live video feed with overlay:
- Current collection count (e.g., "Collected: 47/100")
- Decode status ("DECODED [clahe]" or "Scanning...")

This skips recording and transferring a video. The target computer reads QR codes from the sender's screen via webcam.

### 15. Multiple Preprocessing Passes

Status: Implemented  
File: `receiver.py`

Each video frame is processed through 6 different image preprocessing methods:
1. Raw grayscale: direct conversion
2. Sharpened: kernel-based edge sharpening
3. CLAHE: adaptive histogram equalization (handles uneven lighting)
4. Adaptive threshold: Gaussian binary (handles gradients)
5. Otsu threshold: automatic threshold selection
6. Gaussian blur + threshold: noise reduction for camera recordings

Stops at the first method that produces a successful decode. The method used is tracked for the summary report.

### 16. Resume Support

Status: Implemented  
File: `receiver.py`

If decoding is interrupted or frames are missing:
- Saves current state to `.qr_video_decode_state.json`
- On next run, loads the saved state and continues collecting
- Cleans up state file after successful decode

### 17. Comprehensive Summary Report

Status: Implemented  
File: `receiver.py`

After decoding, prints a detailed report:
```
Video Stats:      Frames processed, skipped, decoded, failed
Data Collection:  X/Y frames, completion %, duplicates
Decode by Position: top-left: N, center: N, bottom-right: N
Decode by Method:   raw: N, sharpened: N, clahe: N, ...
Performance:      Total time, decode rate, skip rate
```

### 18. Per-Frame Decode Confidence

Status: Implemented  
File: `receiver.py`

Tracks which preprocessing method and which position successfully decoded each frame. This data feeds into the summary report and helps diagnose recording quality issues.

### 19. Progress Bars with ETA

Status: Implemented  
Files: `sender.py`, `receiver.py`, `utils.py`

Custom ASCII progress bars for:
- QR generation progress
- Frame assembly progress
- Video encoding progress
- Decode scanning progress

Each shows percentage and estimated time remaining.

### 20. Color Terminal Output

Status: Implemented  
File: `utils.py`

ANSI color coding:
- Green: success, verified
- Red: errors, hash mismatches
- Yellow: warnings, partial completion
- Cyan: section headers
- Bold: important values

### 21. Verbose/Quiet Modes

Status: Implemented  
File: `qr_transfer.py`

- `--verbose` (`-v`): Maximum detail
- `--quiet` (`-q`): Errors only, suitable for scripting

### 22. Interactive Menu

Status: Implemented  
File: `qr_transfer.py`

Running without arguments shows:
```
[1] Send file     (generate QR video)
[2] Receive file  (decode video recording)
[3] Live decode   (use webcam directly)
[4] Web UI        (browser interface)
[5] Config
[6] Help
[7] Exit
```

### 23. Web UI

Status: Implemented  
File: `qr_transfer.py`  
Flag: `--web`

Flask-based local web interface:
- File upload for encoding
- Video upload for decoding
- Checkboxes for fountain codes and Reed-Solomon
- File download for results
- Dark theme matching the text subproject's UI

### 24. Auto-Mode Detection

Status: Implemented  
File: `qr_transfer.py`

If a file is provided without S/R mode:
- Video extensions (.mp4, .mov, .avi, .mkv, .webm) → Receive mode
- Other files → Send mode

### 25. Configuration Management

Status: Implemented  
Files: `utils.py`, `qr_transfer.py`

JSON config at `~/.qr_transfer_video.json` with all settings:
- chunk_size, frame_duration, resolution, QR size
- error_correction level, positions per frame
- fountain/RS/encryption/audio sync toggles
- parallel worker count, verbose/color flags

### 26. Detailed Timing Breakdown

Status: Implemented  
File: `sender.py`

Final summary shows time spent on each phase:
```
Timing Breakdown:
  Compress:    150ms
  QR Generate: 3.2s
  Assemble:    1.1s
  Encode:      2.4s
```

### 27. Drag-and-Drop Path Support

Status: Implemented  
Files: `qr_transfer.py`, interactive workflows

Strips surrounding quotes from dragged file paths automatically.

### 28. SHA-256 Integrity Verification

Status: Implemented  
Files: `utils.py`, `receiver.py`

The START marker frame includes the SHA-256 hash of the compressed data. After reassembly, the receiver verifies the hash matches. Any data corruption is detected.

---

## Partially Implemented Features

### P1. Audio Sync Markers

Status: Code exists but not integrated into final video output  
File: `utils.py` (`generate_tone()`, `generate_sync_audio()`)

The functions to generate audio sync tones are implemented:
- 1kHz start tone (200ms)
- 500Hz per-frame tick (5ms each)
- 2kHz end tone (200ms)

Why not fully integrated: Adding an audio track to the MP4 requires either FFmpeg muxing or a separate audio file. The receiver would need audio processing (FFT peak detection) to use the sync data. The visual START/END markers already synchronize reliably, so audio sync is low priority.

Would complete if: Users report sync issues with very high-speed playback or screen recordings that drop frames.

### P2. File Browser Dialog (tkinter)

Status: Was in v2 sender, removed in v3 refactor  
Reason: Most terminal users prefer typing/dragging paths. The tkinter dependency is heavy and doesn't work in headless/SSH environments. The interactive prompts with drag-and-drop support cover the same UX need more reliably.

---

## Not Implemented (with rationale)

### A. QR Density Report

Status: Not implemented  
Why: Would require inspecting the QR version after generation (qrcode library exposes this but it varies per-frame since version is auto-fit). Reporting "Version 22, 68% capacity" per frame would flood the output for large transfers. The current approach (fixed chunk size of 1500 bytes, conservative for reliable camera decode) implicitly manages density without user intervention.

Would add if: Users want to tune chunk size for specific camera/distance setups and need feedback on how close they are to capacity limits.

### B. Steganography Mode

Status: Not implemented  
Why: Hiding data in zero-width unicode characters or document formatting is very fragile. Cloud document editors strip invisible characters, normalize whitespace, and modify formatting unpredictably. Google Docs specifically collapses multiple spaces and removes zero-width joiners. Any implementation would be unreliable across platforms.

Would add if: A specific platform guaranteed character-level fidelity for copy-paste operations.

### C. Delta Transfer

Status: Not implemented  
Why: Requires both sender and receiver to have a previous version of the file. The primary use case (air-gapped transfer between computers with no shared state) means there's no baseline on the receiver side. Also requires binary diff libraries (bsdiff4, xdelta3) as additional dependencies.

Would add if: Users frequently transfer updated versions of the same large file and want incremental transfers.

### D. Log File Output

Status: Not implemented  
Why: The verbose terminal output already shows all relevant data. Automatic log file creation would accumulate files (one per transfer) requiring cleanup. The tool's typical use pattern is one-shot operations where terminal output is sufficient.

Would add if: Users report needing to review past transfer sessions for debugging or auditing.

### E. Folder Watch Mode

Status: Not implemented  
Why: Requires the `watchdog` library for filesystem monitoring and makes assumptions about download locations (varies by browser, OS, and user settings). The explicit "point at a video file" workflow is more reliable.

Would add if: Users transfer many files frequently and want the receiver to automatically detect when a new recording appears.

---

## Feature Matrix

| Category | Feature | Sender | Receiver | Both |
|----------|---------|--------|----------|------|
| Performance | Parallel QR generation | ✅ | — | — |
| Performance | GPU video encoding (FFmpeg) | ✅ | — | — |
| Performance | GPU frame preprocessing (CUDA) | — | ✅ | — |
| Performance | Batch QR decode (threads) | — | ✅ | — |
| Performance | Frame skipping | — | ✅ | — |
| Performance | Adaptive resolution | ✅ | — | — |
| Robustness | 3-position glare avoidance | ✅ | ✅ | — |
| Robustness | START/END loop markers | ✅ | ✅ | — |
| Robustness | Fountain codes (LT) | ✅ | ✅ | — |
| Robustness | Reed-Solomon | ✅ | ✅ | — |
| Robustness | CRC32 per frame | ✅ | ✅ | — |
| Robustness | SHA-256 verification | ✅ | ✅ | — |
| Robustness | Resume support | — | ✅ | — |
| Security | AES-256-GCM encryption | ✅ | ✅ | — |
| UX | Fullscreen player | ✅ | — | — |
| UX | Live camera decode | — | ✅ | — |
| UX | Progress bars | ✅ | ✅ | — |
| UX | Color output | — | — | ✅ |
| UX | Interactive menu | — | — | ✅ |
| UX | Web UI | — | — | ✅ |
| UX | Auto-mode detection | — | — | ✅ |
| UX | Config management | — | — | ✅ |
| Diagnostics | 6 preprocessing methods | — | ✅ | — |
| Diagnostics | Per-frame confidence | — | ✅ | — |
| Diagnostics | Summary report | — | ✅ | — |
| Diagnostics | Timing breakdown | ✅ | ✅ | — |

---

## Dependencies

### Required
- `qrcode[pil]`: QR code generation
- `opencv-python`: Video I/O, image processing, fullscreen player
- `pyzbar`: QR code decoding from images
- `numpy`: Array operations for frame manipulation
- `Pillow`: Image format conversion for QR generation

### System
- `zbar` library: Required by pyzbar (`brew install zbar` / `apt install libzbar0`)
- `FFmpeg`: Optional, for GPU-accelerated encoding (`brew install ffmpeg`)

### Optional
- `cryptography`: AES-256-GCM encryption
- `reedsolo`: Reed-Solomon error correction
- `flask`: Web UI
