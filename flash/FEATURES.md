# Screen Flash Transfer — Features

## How It Works

Sender displays a grid of colored cells on screen. Receiver reads the grid via webcam.

## Technical Specs

- 8 colors: Black, Red, Yellow, Green, Cyan, Blue, Magenta, White (3 bits/cell)
- Grid presets: small (12×8), medium (20×15), large (30×20)
- Encoding: base-8, 3 bits per cell
- Grid lines: 4px black borders between all cells (prevents adjacent merge)
- Corner markers: 4 colored circles for perspective correction
- Sync: Calibration frame (8 color bands) + all-white end frame

## Data Rates

| Grid | Cells | @ 10 FPS | @ 15 FPS |
|------|-------|----------|----------|
| small | 96 | ~360 B/s | ~540 B/s |
| medium | 300 | ~1.1 KB/s | ~1.7 KB/s |
| large | 600 | ~2.2 KB/s | ~3.4 KB/s |

## Features

1. 8-color encoding: 3 bits/cell, 50% faster than 5-color
2. Black grid lines: Prevents adjacent same-color merge
3. Calibration frame: Auto-adapts HSV thresholds to current lighting
4. Corner markers: Perspective correction via homography
5. HSV color classification: Tolerates brightness changes and glare
6. Filename preservation: Embedded in frame header
7. Reed-Solomon protection: 64 parity symbols per 191-byte block (if reedsolo installed)
8. Integrity abort: Refuses to write corrupt file (exits on MD5 fail)
9. zstd compression: Minimizes frame count
10. Fullscreen playback: `--play` displays grid fullscreen
11. Live webcam decode: `--live` for real-time reception
12. Configurable FPS: `--fps N` (default 10)
13. Multiple loops: Data repeated for redundancy
14. End frame detection: All-white frame signals completion
15. Interactive menu: Guided prompts when no args

## Robustness

- Grid lines create clear cell boundaries (even with lossy video codecs)
- Calibration adapts to screen warmth, camera white balance, ambient light
- Corner markers handle rotation, tilt, and perspective
- Center-sampling avoids grid line interference
- Works reliably through real webcam (lossy video codecs cause issues in self-tests only)

## Limitations

- Lossy video codecs (mp4v) can confuse similar hues during file→file testing
- Real-world use (screen→webcam) is more reliable than codec-based testing
- Best for files < 100KB. Larger files take several minutes
