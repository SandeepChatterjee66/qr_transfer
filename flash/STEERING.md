# Flash Module — Steering Guide

## Purpose
Encode file as a grid of colored cells displayed fullscreen. Receiver decodes via webcam with perspective correction and color classification.

## Architecture

```
flash_transfer.py  ←  CLI entry (routes to send/receive, interactive menu)
     │
     ├── sender.py    ←  file → compress → frame → base8 cells → color grid video/display
     ├── receiver.py  ←  webcam/video → calibrate → read colors → decode → decompress → file
     └── utils.py     ←  Shared: colors, encoding, grid gen, detection, classification, config
```

## File Map

### utils.py (~400 lines)
| Section | Lines | Purpose | Key items |
|---------|-------|---------|-----------|
| Constants | 1-60 | 8 colors (BGR), grid line width, corner markers | `PALETTE`, `NUM_COLORS=8`, `GRID_PRESETS` |
| Color + helpers | 60-100 | Terminal formatting | `C`, `fmt_bytes()`, `fmt_time()` |
| Compression | 100-115 | zstd/zlib | `compress_data()`, `decompress_data()` |
| frame_data | 115-145 | Length + MD5 + filename + optional RS | Input: data + filename. RS applied if reedsolo installed |
| unframe_data | 145-175 | RS decode + extract + verify MD5 | Returns: `(data, valid, filename)` |
| Base-8 encoding | 175-215 | Bytes ↔ 3-bit color indices | `bytes_to_cells()`, `cells_to_bytes()` |
| Grid geometry | 215-225 | Calculate cell positions | `_grid_geometry()`, used by BOTH sender and receiver |
| Frame generation | 225-290 | Create data/calibration/end frames | `create_data_frame()`, `create_calibration_frame()`, `create_end_frame()` |
| Corner detection | 290-320 | Find 4 marker circles via HSV+contours | `detect_corners()` |
| Perspective warp | 320-330 | Homography transform | `warp_perspective()` |
| ColorCalibrator | 330-380 | Learn + classify colors from calibration frame | `.calibrate()`, `.classify()`, `._classify_default()` |
| read_grid | 380-415 | Extract cell colors from warped frame | `read_grid()`, uses proportional margins matching `_grid_geometry()` |
| Frame detection | 415-end | Identify calibration/end frames | `is_calibration_frame()`, `is_end_frame()` |

### sender.py (~120 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| `write_video()` | Tries FFV1/HFYU/mp4v codecs | Add new codecs |
| `play_fullscreen()` | cv2 window + key handler | Change playback UX |
| `send()` main body | compress → frame(filename) → base8 → grid frames → video | Add pipeline stages |
| Frame assembly | cal frames + data×loops + end frame | Change frame sequence |

### receiver.py (~170 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| Video source setup | webcam vs file, resolution | Add camera options |
| State machine | CALIBRATE → SKIP_CAL → COLLECT → (end) | Add new states |
| Corner detection | Only in live mode, first 10 frames | Change detection frequency |
| Calibration | Reads color bands, adapts classifier | Change calibration strategy |
| Data collection | Extends `all_data` per frame | Add deduplication/voting |
| Decode pipeline | cells_to_bytes → unframe → decompress → write | Add processing stages |
| Integrity abort | `sys.exit(1)` on MD5 fail | Change threshold |
| Output filename | From unframe_data + basename security | Change naming |

### flash_transfer.py (~120 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| `interactive_menu()` | 5 options | Add items |
| `_interactive_send()` | Grid selection + fullscreen | Add options |
| `parse_args()` | CLI flags | Add flags |
| `main()` | Route + auto-detect | Add modes |

## Color Encoding

```
Index  Color     BGR            HSV range (OpenCV 0-180 hue)
0      Black     (0,0,0)       V < 60
1      Red       (0,0,255)     H > 165 or H < 15, S > 30
2      Yellow    (0,255,255)   H 15-45
3      Green     (0,255,0)     H 45-75
4      Cyan      (255,255,0)   H 75-105
5      Blue      (255,0,0)     H 105-135
6      Magenta   (255,0,255)   H 135-165
7      White     (255,255,255) S < 50, V > 140
```

## Geometry (Critical — must match sender↔receiver)

Sender `_grid_geometry()`:
```python
margin = CORNER_MARGIN + CORNER_RADIUS + 15  # = 50 + 25 + 15 = 90px at 1920×1080
```

Receiver `read_grid()`:
```python
margin_x = int(w * 90 / 1920)  # Proportional to match sender
margin_y = int(h * 90 / 1080)
```

If you change CORNER_MARGIN or CORNER_RADIUS, update BOTH.

## State Machine (receiver)

```
CALIBRATE ─── (sees cal frame) ───→ SKIP_CAL (skip 2 more cal frames)
                                         │
                                    (skip done)
                                         │
                                         ▼
                                      COLLECT ──── (sees end frame) ───→ DONE
                                         │
                                    (extend all_data)
```

## Frame Sequence in Video

```
[Cal][Cal][Cal] [Data1][Data2]...[DataN] [Data1]...[DataN] [EndFrame]
 └── 3 copies    └── loop 1              └── loop 2         └── all white
```

## How to Add a New Feature

### More colors (e.g., 16)
1. Add to `PALETTE` in utils.py (keep maximally-separated in HSV)
2. Change `NUM_COLORS = 16`
3. Update `_classify_default()` hue ranges (narrower bins)
4. Update `bytes_to_cells()` / `cells_to_bytes()` to use 4-bit packing instead of 3-bit
5. Update calibration frame (needs more bands)
6. Update `is_calibration_frame()` band detection

### Different grid layout
1. Add new preset to `GRID_PRESETS` dict
2. Both sender and receiver will auto-use it via `--grid` flag
3. No other changes needed (geometry is computed from cols×rows)

### New end-frame pattern
1. Change `create_end_frame()` in utils.py
2. Change `is_end_frame()` detection logic to match
3. Ensure pattern never appears in normal data (all-white is safe because data cells rarely all=7)

## Invariants
- Grid geometry uses `_grid_geometry()` constants. The receiver computes proportionally
- Calibration frame is 3 identical copies (receiver skips 2 after detecting first)
- End frame is all-white (index 7), detected by >80% white cells
- `unframe_data()` returns 3-tuple: `(data, valid, filename)`
- Receiver calls `sys.exit(1)` on MD5 failure and never writes corrupt output
- `os.path.basename()` on filename from header (security)
- Corner detection ONLY runs in live mode (skipped for video files to avoid speed issues)
- Through lossy video codecs, adjacent hues (Red↔Yellow, Blue↔Cyan) can be confused. Use the `small` grid for reliability
