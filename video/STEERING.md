# Video Module — Steering Guide

## Purpose
Encode file as QR code video played on screen. Receiver decodes via phone recording or live webcam.

## Architecture

```
qr_transfer.py  ←  CLI entry + web UI (routes to send/receive, interactive menu)
     │
     ├── sender.py    ←  file → compress → chunk → QR frames → video/fullscreen
     ├── receiver.py  ←  video/webcam → QR decode → reassemble → decompress → file
     └── utils.py     ←  Shared: frame format, fountain codes, RS, encryption, chirp, config
```

## File Map

### utils.py (~600 lines)
| Section | Lines | Purpose | Key items |
|---------|-------|---------|-----------|
| Constants | 1-60 | Chunk size, FPS, resolution, colors | `CHUNK_SIZE=1500`, `VIDEO_WIDTH=1920` |
| Color + Progress | 60-120 | Terminal UI | `Color`, `ProgressBar` |
| Formatters | 120-140 | `format_bytes()`, `format_time()` |
| Compression | 140-160 | zlib compress/decompress | `compress_file()`, `decompress_data()` |
| Hashing | 160-185 | SHA-256, MD5, CRC32 | `compute_hash()`, `compute_crc32_hex()` |
| Chunking | 185-210 | Split/reassemble byte streams | `chunk_data()`, `reassemble_chunks()` |
| CRC per-chunk | 210-235 | Append/verify CRC32 | `encode_chunk_with_crc()`, `decode_chunk_with_crc()` |
| Reed-Solomon | 235-280 | RS encode/decode wrapper | `ReedSolomon.encode()`, `.decode()` |
| Fountain codes | 280-450 | LT encoder + belief-propagation decoder | `FountainEncoder`, `FountainDecoder` |
| Encryption | 450-480 | AES-256-GCM | `encrypt_data()`, `decrypt_data()` |
| Frame format | 480-580 | START/END/DATA/FOUNTAIN payloads | `encode_start_frame()`, `parse_frame_payload()` |
| Session + position | 580-610 | UUID, 3-position placement | `generate_session_id()`, `get_qr_position()` |
| Audio sync | 610-640 | Tone generation (unused) | `generate_sync_audio()` |
| Config | 640-end | JSON config management | `load_video_config()`, `save_video_config()` |

### sender.py (~630 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| `detect_screen_resolution()` | Auto-detect display size | Add new platforms |
| `detect_gpu_encoder()` | Find FFmpeg GPU codecs | Add new codecs |
| `generate_qr_image()` | Data → QR numpy array | Change QR appearance |
| `generate_qr_parallel()` | Multiprocessing QR gen | Change parallelism |
| `create_video_frame()` | Place QR on colored background | Change layout |
| `encode_with_ffmpeg()` | GPU video encoding | Change encoding params |
| `encode_with_opencv()` | Fallback video writer | Change codec/quality |
| `play_fullscreen()` | Loop video in cv2 window | Change playback behavior |
| `send()` | Main pipeline: compress→encrypt→chunk→RS→fountain→QR→video | Add pipeline stages |

### receiver.py (~770 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| `DecodeStats` | Tracks all decode metrics | Add new stats |
| `preprocess_variants()` | 6 image preprocessing methods | Add new methods |
| `try_decode_frame()` | Single frame → QR payload | Change decode strategy |
| `frames_similar()` | Skip duplicate frames | Adjust threshold |
| `receive_live()` | Webcam decode with wait-for-sender | Change live UX |
| `_process_parsed_frame()` | Handle START/END/DATA/FOUNTAIN | Add new frame types |
| `_assemble_output()` | Reassemble + verify + write | Change verification logic |
| `receive()` | Main decode loop (video file mode) | Add new processing |
| `print_summary()` | Final statistics report | Add new metrics |

### qr_transfer.py (~400 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| Import guard | try/except for missing deps | Handle new deps |
| `interactive_menu()` | 7 options | Add menu items |
| `interactive_send()` | Guided send with prompts | Add new options |
| `interactive_live_decode()` | Guided webcam setup | Change guidance text |
| `launch_web_ui()` | Flask app with encode/decode routes | Add web features |
| `parse_args()` | All CLI flags | Add new flags |
| `main()` | Route + auto-detect mode | Add new modes |

## Frame Protocol

```
START: ###START###|session_id|total_frames|sha256_hash|filename[|FTN:N][|RS:1]
DATA:  D|frame_idx|total_frames|crc32|base64_chunk
FOUNTAIN: F|block_id|total_source|degree|indices|crc32|base64_data
END:   ###END###|session_id
```

## How to Add a New Feature

### New error correction method
1. Add to utils.py (encode/decode functions)
2. Add flag to `encode_start_frame()` parts list
3. Update `parse_frame_payload()` to detect new flag
4. Update sender to apply before chunking
5. Update receiver `_process_parsed_frame()` to reverse

### New QR position pattern
1. Add to `POSITION_ANCHORS` in utils.py
2. Update `POSITIONS_PER_FRAME` constant
3. Sender auto-uses all positions
4. Receiver already tries all positions (no change needed)

### New preprocessing method for decode
1. Add to `preprocess_variants()` in receiver.py
2. Add to `PREPROCESS_METHODS` list
3. Stats tracking is automatic

## Invariants
- START frame always first, END frame always last
- Each data frame has CRC32. The receiver rejects it on mismatch
- `os.path.basename()` on decoded filename (security)
- RS decode happens BEFORE storing chunk (not during reassembly)
- Fountain padding trimmed via `rstrip(b'\x00')` + hash verify
- Live mode waits for START before collecting (never writes partial)
