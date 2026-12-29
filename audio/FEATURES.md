# Audio Transfer — Features

## Modes

| Mode | Flag | Rate | Use case |
|------|------|------|----------|
| OFDM (fast) | `--fast` (default) | ~3.8 KB/s raw, ~2.9 KB/s after CRC and RS | Close range, quiet room |
| MFSK (reliable) | `--reliable` | 100 B/s raw, ~78 B/s after CRC and RS | Noisy, 2-5m distance |

## Technical Specs

OFDM mode:
- 112 data subcarriers + 16 pilots, 16-QAM
- 512-sample FFT + 128-sample cyclic prefix = 640 samples/symbol (~14.5ms)
- ~3.8 KB/s raw throughput

MFSK mode:
- 8 channels × 16-FSK, 40ms symbols
- 8 × 4 bits every 40ms = 100 B/s raw throughput
- Multiple loops (3 by default) + majority voting

## Features

1. Dual mode: OFDM (speed) or MFSK (reliability)
2. Wait-for-sender: Receiver starts first, listens for start chirp
3. Chirp sync: Linear frequency sweep (500→8000 Hz) for pass detection
4. Reed-Solomon: Per-block error correction (32 parity symbols)
5. CRC32 per packet: Integrity verification
6. zstd compression: Minimizes audio duration
7. Filename preservation: Original filename embedded in frame header
8. Compression flags: Header indicates whether zstd was used
9. Integrity abort: Refuses to write corrupt file (exits on 0 valid packets)
10. Multiple loops: Sender repeats data; receiver majority-votes (MFSK)
11. Live microphone: `--live` flag, sounddevice or pyaudio
12. WAV file input: Decode pre-recorded audio
13. Interactive menu: Guided prompts when no args
14. Auto playback: `--play` loops audio through speakers

## Limitations (documented, not bugs)

- OFDM through real speaker→mic requires close range and low noise
- MFSK is very slow (~100 B/s) but tolerates noise well
- Int16 WAV quantization introduces minor OFDM errors on some payloads
- Best for small files (< 50KB). Use text or video for larger transfers
