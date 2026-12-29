# Audio Module — Steering Guide

## Purpose
Encode file as audio tones (OFDM or MFSK) played through speakers. Receiver decodes via microphone.

## Architecture

```
audio_transfer.py  ←  CLI entry (routes to send/receive, interactive menu)
     │
     ├── sender.py    ←  file → compress → frame → modulate → WAV / speaker
     ├── receiver.py  ←  mic/WAV → chirp detect → demodulate → unframe → decompress → file
     └── utils.py     ←  Shared: OFDM, MFSK, framing, RS, compression, chirp
```

## File Map

### utils.py (~480 lines)
| Section | Lines | Purpose | Key items |
|---------|-------|---------|-----------|
| Constants - shared | 1-50 | Sample rate, RS, packet, chirp params | `SAMPLE_RATE=44100`, `CHIRP_SAMPLES` |
| Constants - OFDM | 50-90 | FFT size, carriers, pilots, QAM | `OFDM_NFFT=512`, `OFDM_NUM_DATA_CARRIERS=112` |
| Constants - MFSK | 90-115 | Channels, tones, frequencies | `MFSK_NUM_CHANNELS=8`, `MFSK_TONE_SPACING=25Hz` |
| Color + helpers | 115-145 | Terminal formatting | `Color`, `fmt_bytes()`, `fmt_time()` |
| Compression | 145-165 | zstd/zlib | `compress_data()`, `decompress_data()` |
| Reed-Solomon | 165-190 | Codec wrapper | `RSCodec.encode()`, `.decode()` |
| CRC | 190-200 | Packet integrity | `crc32()`, `verify_crc32()` |
| frame_data | 200-230 | Header + CRC packets + RS blocks | Input: compressed bytes + filename + flags |
| unframe_data | 230-265 | Reverse: RS → CRC verify → extract | Returns: `(data, rs_errors, good, bad, fname, flags)` |
| Chirp sync | 265-300 | Generate/detect start/end chirps | `generate_start_chirp()`, `detect_chirp()` |
| OFDM modulation | 300-400 | 16-QAM, IFFT, cyclic prefix | `ofdm_bits_to_symbols()`, `ofdm_modulate()`, `ofdm_demodulate()` |
| Bit conversion | 400-420 | bytes ↔ bit arrays | `bytes_to_bits()`, `bits_to_bytes()` |
| MFSK modulation | 420-end | Frequency mapping, FFT decode, voting | `mfsk_modulate()`, `mfsk_demodulate()`, `majority_vote_symbols()` |

### sender.py (~160 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| `write_wav()` | Normalize + int16 WAV output | Change audio format |
| `play_audio()` | OS-specific audio playback (afplay/aplay) | Add platforms |
| `send()` main body | compress → frame → modulate → chirp → loops → WAV | Add pipeline stages |
| Mode dispatch | OFDM vs MFSK path selection | Add new modes |

### receiver.py (~400 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| `read_wav()` | WAV → float64 array | Support new formats |
| `record_microphone()` | Fixed-duration mic recording | Change recording params |
| `record_wait_for_sender()` | Listen for chirp, then record | Change wait logic/timeout |
| `_wait_for_sender_pyaudio()` | Fallback for pyaudio | Match sounddevice behavior |
| `extract_passes()` | Chirp detect → segment data passes | Change pass segmentation |
| `decode_ofdm_pass()` | Signal → bits → bytes | Change OFDM demod |
| `decode_mfsk_pass()` | Signal → symbols (for voting) | Change MFSK demod |
| `receive()` main body | Get signal → extract → demod → unframe → decompress → write | Add processing stages |
| Integrity abort | Exit if 0 valid packets | Adjust threshold |

### audio_transfer.py (~150 lines)
| Section | Purpose | To modify |
|---------|---------|-----------|
| `interactive_menu()` | 6 options (fast/reliable/wav/live/help/exit) | Add items |
| `_interactive_send()` | Guided send with mode/loops selection | Add options |
| `_interactive_receive_live()` | Explains wait-for-sender workflow | Change guidance |
| `parse_args()` | All CLI flags | Add flags |
| `main()` | Route + auto-detect (.wav→receive, else→send) | Add modes |

## Data Flow

```
SENDER:
file.txt → read bytes → zstd compress → frame_data(compressed, filename, use_zstd)
  → split into 32-byte packets + CRC32 each → RS encode in 223-byte blocks
  → bytes_to_bits → ofdm_bits_to_symbols (16-QAM on 112 carriers)
  → ofdm_modulate (IFFT + cyclic prefix) → [start_chirp + guard + data + guard + end_chirp] × N loops
  → write_wav (normalize to int16)

RECEIVER:
WAV/mic → detect_chirp (find start positions) → extract_passes (segment by chirp pairs)
  → ofdm_demodulate (strip CP, FFT, channel estimation from pilots, equalize, demap)
  → bits_to_bytes → unframe_data (RS decode, CRC verify, extract header)
  → decompress_data → write file with original filename
```

## Frame Header Format
```
Byte 0-3:  data_length (uint32 LE)
Byte 4:    flags (bit 0 = zstd used)
Byte 5:    filename_length
Byte 6+:   filename (UTF-8, max 200 chars)
Then:      compressed data
```

## How to Add a New Feature

### New modulation mode (e.g., QPSK)
1. Add constants section in utils.py
2. Implement `qpsk_modulate()` / `qpsk_demodulate()`
3. Add mode constant: `MODE_QPSK = "qpsk"`
4. Update sender.py mode dispatch (if/elif for new mode)
5. Update receiver.py mode dispatch
6. Add to audio_transfer.py arg parsing + menu

### New audio format (e.g., FLAC output)
1. Change `write_wav()` in sender.py to support format selection
2. Change `read_wav()` in receiver.py (or add `read_flac()`)
3. Add CLI flag `--format wav|flac`

### Adjusting data rate
- OFDM: change `OFDM_NFFT` (larger = more carriers but longer symbol)
- OFDM: change `OFDM_BITS_PER_CARRIER` (higher = faster but less noise-tolerant)
- MFSK: change `MFSK_SYMBOL_MS` (shorter = faster but less noise-tolerant)
- MFSK: change `MFSK_NUM_CHANNELS` (more = faster, needs wider bandwidth)

## Invariants
- `frame_data` / `unframe_data` are symmetric. Changing one requires changing both
- Chirp detection uses cross-correlation at CHIRP_SAMPLES//4 step (don't make it finer, it causes a timeout)
- WAV normalization to 0.9 peak is required. Int16 quantization corrupts OFDM if the peak is clipped
- Receiver aborts with `sys.exit(1)` if 0 valid packets (never writes corrupt file)
- `os.path.basename()` on decoded filename (security)
- `ZSTD_AVAILABLE` flag in frame header tells receiver which decompressor to use
