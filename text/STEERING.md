# Text Module — Steering Guide

## Purpose
Encode any file into copy-pasteable text chunks that can be transferred via cloud documents (Google Docs, Word Online). Decode on target computer from folder of chunk files.

## Architecture

```
text_transfer.py  ←  CLI entry point (parses args, routes to encode/decode/settings/web)
     │
     ├── encoder.py   ←  file → compress → frame → base5-cells → chunk text files
     ├── decoder.py   ←  chunk files → parse headers → reassemble → decompress → file
     ├── web_ui.py    ←  Flask web interface (encode/decode/settings)
     └── utils.py     ←  ALL shared logic: compression, encoding, framing, config, crypto
```

## File Map

### utils.py (~400 lines)
Core library. Every other file imports from here.

| Section | Lines | Purpose | Key functions |
|---------|-------|---------|---------------|
| Imports + optional deps | 1-50 | zstd, reedsolo, qrcode detection | `ZSTD_AVAILABLE`, `RS_AVAILABLE`, `QR_AVAILABLE` |
| Constants | 50-70 | Format version, chunk size, RS params | `FORMAT_VERSION`, `DEFAULT_CHUNK_MAX_CHARS` |
| Color + ProgressBar | 70-130 | Terminal UI helpers | `Color.red()`, `ProgressBar.update()` |
| Formatters | 130-145 | Human-readable size/time | `fmt_bytes()`, `fmt_time()` |
| Hashing | 145-155 | MD5, SHA256, short_hash for filenames | `md5()`, `sha256()`, `short_hash()` |
| Base85 encoding | 155-170 | 25% more efficient than base64 | `encode_b85()`, `decode_b85()` |
| Reed-Solomon | 170-210 | Per-chunk error correction | `RSCodec.encode()`, `.decode()` |
| Deduplication | 210-280 | Block-level dedup before compression | `deduplicate()`, `undeduplicate()` |
| Compression | 280-370 | Auto-select best algorithm | `compress()`, `_auto_compress()`, `compress_streaming()`, `decompress()` |
| Benchmark cache | 370-400 | Cache winning algorithm per size bucket | `_load_benchmark_cache()`, `_save_benchmark_cache()` |
| Encryption | 400-430 | AES-256-GCM | `encrypt()`, `decrypt()` |
| Chunk format | 430-500 | Self-describing JSON header + data | `build_chunk_header()`, `format_chunk_text()`, `parse_chunk_text()` |
| Clipboard | 500-530 | OS-specific clipboard copy | `copy_to_clipboard()`, `detect_clipboard_limit()` |
| QR generation | 530-555 | Optional QR image per chunk | `generate_chunk_qr()` |
| Session/preview | 555-590 | UUID generation, chunk count estimate | `new_session_id()`, `estimate_chunks()` |
| YAML config | 590-end | Load/save/flatten config | `load_config()`, `save_config()`, `ensure_config_exists()` |

### encoder.py (~200 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| `preview()` | Estimate chunks without encoding | Change `estimate_chunks()` in utils |
| `encode()` main body | Full pipeline: read→encrypt→dedup→compress→chunk→write | Add steps between existing pipeline stages |
| Chunking math | Calculate bytes_per_chunk from char limit | Adjust for new encoding formats |
| Output: single chunk | Write file + clipboard | Change clipboard behavior |
| Output: multi-chunk | Write to numbered folder with checksums | Change naming/folder structure |

### decoder.py (~200 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| `find_chunk_files()` | Locate .txt files from path/folder/glob | Add new file discovery patterns |
| `scan_chunks()` | Parse all chunks, detect duplicates, RS repair | Add new validation steps |
| `show_partial_progress()` | Visual bar of present/missing chunks | Change display format |
| `decode()` main body | Parse→verify→reassemble→decompress→decrypt→verify→write | Add new processing stages |

### text_transfer.py (~300 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| Import guard | try/except for missing deps | Add new deps |
| `parse_args()` | CLI flag parsing | Add new flags |
| `interactive_menu()` | Numbered menu | Add menu items |
| `interactive_settings()` | Config viewer/editor | Add new settings |
| `main()` | Route to encode/decode/preview/status/web | Add new commands |

### web_ui.py (~570 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| HTML_TEMPLATE | Inline HTML/CSS/JS | Change UI appearance/behavior |
| `/api/encode` | Upload → encode → return chunks JSON | Change encode parameters |
| `/api/decode` | Upload chunks → decode → return file | Change decode flow |
| `/api/settings` | Save config from form | Add new settings fields |

## How to Add a New Feature

### New compression algorithm
1. Add to `COMPRESSORS` dict in utils.py (compress + decompress functions)
2. Add to `_auto_compress()` candidates list
3. Update config.yaml comments

### New encoding format (e.g., base91)
1. Add `encode_xxx()` / `decode_xxx()` in utils.py
2. Update `format_chunk_text()` and `parse_chunk_text()` to handle new encoding
3. Update `build_chunk_header()` to include in metadata
4. Update encoder.py chunking math (bytes_per_char ratio changes)

### New CLI flag
1. Add to `parse_args()` in text_transfer.py
2. Pass through to `encode()` or `decode()` as parameter
3. Update `print_help()` text

## Invariants (don't break these)
- Every chunk is SELF-DESCRIBING: header has all info needed to decode
- Decoder NEVER guesses the algorithm. It reads it from metadata
- `unframe_data` / `parse_chunk_text` always validate before returning
- `os.path.basename()` on ALL user-supplied filenames (security)
- Config auto-generates if missing
