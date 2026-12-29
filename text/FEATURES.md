# Text Transfer v4 — Feature Documentation

## Overview

Transfer files between computers by encoding them as plain text that can be copy-pasted through cloud documents (Google Docs, MS Word Online, etc.). The computers need no network connection between them, only a shared cloud document.

---

## Implemented Features (29 total)

### Performance & Efficiency

#### 1. Base85 Encoding
File: `utils.py`  
Base85 adds 25% overhead against 33% for base64, so its output is about 6% shorter. Encodes 4 bytes into 5 characters (vs base64's 3→4). The same file gives fewer characters and fewer chunks, so the transfer is faster. Uses Python's standard `base64.b85encode`.

#### 2. Pre-Compression Deduplication
File: `utils.py`  
Detects repeated 4KB blocks in the input file using MD5 hashing. If >10% repetition is found, deduplicates before compression. This helps most on files with repeated sections (logs, databases, disk images). The dedup format stores unique blocks + an index map.

#### 3. Streaming Compression for Large Files
File: `utils.py`  
For files >50MB, uses zstd's streaming API (`stream_reader`) to compress without loading the entire file into memory. Prevents OOM on constrained systems.

#### 4. Compression Benchmark Cache
File: `utils.py`  
After the first auto-compression, caches the winning algorithm by file-size bucket in `.compression_cache.json`. Subsequent encodes of similar-sized files skip the full benchmark and use the cached winner directly. The cache is per-directory and manages itself.

#### 5. Smart Algorithm Auto-Selection
File: `utils.py`  
Tries all available compressors (zstd, zlib, lzma, bz2) on the actual data and picks the one producing the smallest output. Shows per-algorithm results when verbose:
```
    zstd   (lvl 19):     524.3 KB (52.4%) [45ms]
    zlib   (lvl  9):     612.1 KB (61.2%) [12ms]
    lzma   (lvl  9):     498.7 KB (49.9%) [890ms]
    bz2    (lvl  9):     551.2 KB (55.1%) [220ms]
    → Best: lzma (49.9%)
```

#### 6. Zstandard (zstd) Compression
File: `utils.py`  
Facebook/Meta's compressor, run at level 19. It has a good speed/ratio tradeoff. Falls back to stdlib compressors if not installed.

### Reliability & Robustness

#### 7. Reed-Solomon Per-Chunk Error Correction
File: `utils.py`, `encoder.py`, `decoder.py`  
Adds 32 Reed-Solomon parity symbols per data block. It corrects up to 16 byte errors per chunk. If copy-paste corrupts a few characters, the chunk repairs itself without user action. Decoder reports how many errors were repaired.

#### 8. Checksum in Chunk Filenames
File: `encoder.py`  
Each chunk file includes a 6-character MD5 checksum in its filename:
```
chunk_001_of_016_298cce.txt
chunk_002_of_016_d0dac2.txt
```
Users can visually verify that chunks match their expected checksums.

#### 9. Duplicate Chunk Detection
File: `decoder.py`  
If a user accidentally pastes the same chunk content into two files, the decoder detects duplicates (by chunk_index), warns about them, and skips the duplicate. It never writes a corrupt file without warning.

#### 10. Partial Recovery Mode
File: `decoder.py`  
Flag: `--partial`  
If 1-2 chunks are missing or corrupted beyond repair, recovers what it can. Missing sections are filled with zeros. The output file will have corrupted sections, but recoverable content is preserved. Useful when re-getting the missing chunks is difficult.

#### 11. Self-Describing Chunk Format
File: `utils.py`, `encoder.py`, `decoder.py`  
Every chunk contains a JSON header with:
- `compression`: exact algorithm used
- `compression_level`: exact level
- `encoding`: base85 or base64
- `chunk_index` / `total_chunks`: ordering info
- `md5_original` / `sha256_original`: file hashes
- `md5_chunk`: per-chunk integrity hash
- `rs_protected`: whether RS parity is present
- `deduplicated`: whether dedup was applied
- `encrypted`: whether encryption was used
- `session_id`: links chunks from the same encode session

The decoder never guesses. It reads everything it needs from the chunk metadata.

#### 12. Four-Check Integrity Verification
File: `decoder.py`  
1. Per-chunk MD5, checked on read. A mismatch prints a warning and the chunk is still used.
2. Full-file MD5, after reassembly
3. Full-file SHA-256, cryptographic verification
4. Size check: byte count must match

If any of checks 2 to 4 fails, the decoder exits without writing the file, unless `--partial` is set.

#### 13. AES-256-GCM Encryption
File: `utils.py`  
PBKDF2 (480K iterations) + AES-256-GCM authenticated encryption. Random salt + nonce per session. Intercepted chunks cannot be read without the password.

#### 14. Character-Safe Encoding
File: `utils.py`  
Output uses only ASCII-safe characters (base85 or base64), line-wrapped at 76 characters. No unicode, no control characters, nothing that cloud docs might silently modify.

### User Experience

#### 15. Chunk Count Preview
File: `encoder.py`, `text_transfer.py`  
Command: `python text_transfer.py preview <file>`  
Shows estimated chunk count, compressed size, and total text characters before encoding. Lets user plan how many cloud docs they need without committing to the full encode.

#### 16. Chunk Size Auto-Tuning
File: `utils.py`  
`detect_clipboard_limit()` tries to copy 100K, then 50K, then 25K characters and returns the first size that works (40K if none do). No encode path calls it yet, so the chunk size is not adjusted automatically.

#### 17. Decode Progress from Partial Folder
File: `decoder.py`, `text_transfer.py`  
Command: `python text_transfer.py status <folder>`  
Shows a visual progress bar of which chunks are present and which are missing:
```
    ████████████████░░░░████████████████████████
    █=present  ░=missing
    Present: 14/16
    Missing: 2 chunks
    Indices: [7, 8]
```
The user sees which chunks they still need to download.

#### 18. QR Code Per Chunk
File: `utils.py`, `encoder.py`  
Flag: `--qr`  
Generates a QR code PNG image for each chunk. For small chunks (<3KB), the QR contains the actual data. For larger chunks, it contains the metadata header. Useful for transfers where scanning is easier than typing.

#### 19. Auto-Clipboard for Single Chunk
File: `encoder.py`  
When the result fits in one chunk, automatically copies to clipboard (pbcopy/xclip/clip) and tells the user. Small files need no extra steps.

#### 20. Multi-Chunk to Folder
File: `encoder.py`  
When multiple chunks are needed, creates a numbered folder:
```
report_chunks/
├── chunk_001_of_005_a3f2c1.txt
├── chunk_002_of_005_7b9e44.txt
└── ...
```

#### 21. Folder-Based Reassembly (Any Order)
File: `decoder.py`  
Point decoder at a folder. It reads all .txt files, extracts chunk_index from each header, and reassembles in correct order. Filenames don't matter. Users can rename or reorder the files, or mix them with other files.

#### 22. Interactive CLI Menu
File: `text_transfer.py`  
Running without args shows a numbered menu with all options. Each mode guides the user through prompts.

#### 23. Interactive Settings Editor
File: `text_transfer.py`  
View and edit all configuration values interactively from the command line.

#### 24. YAML Configuration File
File: `config.yaml`, `utils.py`  
Editable config with all options documented. Auto-generated with defaults if missing. Supports: algorithm, level, chunk size, encoding format, RS toggle, dedup toggle, QR toggle, clipboard, verbosity.

#### 25. Modern Web UI
File: `web_ui.py`  
Flask-based dark-theme interface. It has tabbed panels (Encode/Decode/Settings), per-chunk copy buttons, download links, and responsive layout.

#### 26. Color Terminal Output
File: `utils.py`  
ANSI colors: green=success, red=error, yellow=warning, cyan=headers, bold=important.

#### 27. Progress Bars with ETA
File: `utils.py`  
Custom ASCII progress bars with estimated time remaining for all long operations.

#### 28. Verbose/Quiet Modes
File: `text_transfer.py`  
`--verbose` for maximum detail, `--quiet` for errors only.

#### 29. Capabilities Display
File: `text_transfer.py`  
Shows what optional packages are available (zstd, reedsolo, qrcode) so the user knows which features are active.

---

## Not Implemented (with rationale)

### A. Steganography Mode
Why not: Cloud document editors strip invisible characters (zero-width joiners, non-breaking spaces). Google Docs normalizes whitespace aggressively. Any steganographic encoding would be silently destroyed during paste.

### B. Delta Transfer
Why not: Requires a shared baseline file on both computers. The primary use case is transferring files between machines with no shared state. Also requires binary diff libraries (bsdiff4) as additional dependencies.

### C. Log File Output
Why not: Verbose terminal output captures all information. Auto-creating log files would accumulate clutter. The tool's pattern is one-shot operations where terminal output suffices.

### D. Folder Watch Mode
Why not: Requires `watchdog` library and makes assumptions about download locations (varies by browser/OS). Explicit "point at folder" is more reliable.

### E. Full Reed-Solomon Without reedsolo Library
Why not: Pure-Python RS implementations exist, but they are 100-1000x slower than the C-extension in reedsolo. For per-chunk encoding/decoding to be practical, the compiled library is necessary. When reedsolo isn't installed, RS is skipped and the rest still works.

---

## Dependencies

### Required
- `zstandard`: Zstandard compression
- `pyyaml`: YAML config support

### Optional (enhance capabilities)
- `reedsolo`: Reed-Solomon error correction per chunk
- `cryptography`: AES-256-GCM encryption
- `qrcode[pil]`: QR code images per chunk
- `flask`: Web UI

### Install all
```bash
pip install zstandard pyyaml reedsolo cryptography "qrcode[pil]" flask
```

---

## Configuration Reference

| Setting | Default | Options | Description |
|---------|---------|---------|-------------|
| `compression.algorithm` | `auto` | auto, zstd, zlib, lzma, bz2 | Compression algorithm |
| `compression.level` | `null` | varies by algo | Compression effort |
| `output.chunk_max_chars` | `40000` | 5000-500000 (web UI limit) | Max text chars per chunk |
| `output.auto_clipboard` | `true` | true, false | Clipboard for single chunks |
| `encoding.format` | `base85` | base85, base64 | Text encoding format |
| `reed_solomon.enabled` | `true` | true, false | Per-chunk error correction |
| `deduplication.enabled` | `true` | true, false | Block deduplication |
| `encryption.enabled` | `false` | true, false | Always encrypt |
| `qr_codes.enabled` | `false` | true, false | QR images per chunk |
| `ui.verbose` | `true` | true, false | Detailed output |
| `ui.quiet` | `false` | true, false | Suppress output |
