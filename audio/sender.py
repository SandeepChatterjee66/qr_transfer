"""
Audio Sender: File → compressed → framed → modulated → WAV.

Modes:
  --fast (default): OFDM, ~3.8 KB/s, 1MB in ~5 min
  --reliable: MFSK, ~100 B/s, best for noisy/far environments
"""

import os
import sys
import time
import wave
import numpy as np
from typing import Optional

from utils import (
    compress_data, frame_data,
    bytes_to_bits, ofdm_bits_to_symbols, ofdm_modulate,
    mfsk_modulate,
    generate_start_chirp, generate_end_chirp,
    SAMPLE_RATE, GUARD_SAMPLES,
    OFDM_BYTES_PER_SEC, OFDM_SYMBOL_SAMPLES, OFDM_BYTES_PER_SYMBOL,
    MFSK_BYTES_PER_SEC,
    MODE_FAST, MODE_RELIABLE,
    Color, fmt_bytes, fmt_time,
)


def write_wav(filepath: str, audio: np.ndarray):
    peak = np.max(np.abs(audio))
    if peak > 0:
        audio = audio / peak * 0.9
    samples = (audio * 32767).astype(np.int16)
    with wave.open(filepath, 'w') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(samples.tobytes())


def play_audio(filepath: str, loop: bool = True, quiet: bool = False):
    import platform, subprocess
    system = platform.system()
    if not quiet:
        print(f"  {Color.cyan('Playing...')} {'(loop, Ctrl+C to stop)' if loop else ''}")
    try:
        while True:
            if system == "Darwin":
                subprocess.run(['afplay', filepath], check=True)
            elif system == "Linux":
                subprocess.run(['aplay', filepath], check=True)
            else:
                print(f"  Play manually: {filepath}")
                break
            if not loop: break
    except KeyboardInterrupt:
        if not quiet: print(f"\n  {Color.dim('Stopped.')}")
    except FileNotFoundError:
        print(f"  {Color.yellow('Player not found.')} Play manually: {filepath}")


def send(filepath: str, output_path: str = None, mode: str = MODE_FAST,
         loops: int = 1, play: bool = False, quiet: bool = False):
    """Encode file as audio."""
    total_start = time.time()

    if not os.path.exists(filepath):
        print(f"  {Color.red('Error:')} File not found: {filepath}")
        sys.exit(1)

    if os.path.getsize(filepath) == 0:
        print(f"  {Color.red('Error:')} File is empty (0 bytes)")
        sys.exit(1)

    filename = os.path.basename(filepath)
    file_size = os.path.getsize(filepath)

    if output_path is None:
        stem = os.path.splitext(filename)[0]
        output_path = os.path.join(os.path.dirname(filepath) or '.', f"{stem}_audio.wav")

    # Adjust defaults per mode
    if mode == MODE_RELIABLE and loops == 1:
        loops = 3  # Reliable mode benefits from multiple loops

    if not quiet:
        print()
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        mode_label = "FAST (OFDM)" if mode == MODE_FAST else "RELIABLE (MFSK)"
        print(f"  {Color.bold(f'  AUDIO SENDER [{mode_label}]')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print()
        print(f"  {Color.cyan('Input:')}")
        print(f"    File:  {Color.bold(filename)} ({fmt_bytes(file_size)})")
        print(f"    Mode:  {Color.green(mode_label)}")
        rate = OFDM_BYTES_PER_SEC if mode == MODE_FAST else MFSK_BYTES_PER_SEC
        print(f"    Rate:  ~{fmt_bytes(int(rate))}/sec")
        print(f"    Loops: {loops}")
        print()

    # --- Compress ---
    if not quiet:
        print(f"  {Color.cyan('Step 1: Compress')}")
    with open(filepath, 'rb') as f:
        raw = f.read()
    t0 = time.time()
    compressed = compress_data(raw)
    ct = (time.time() - t0) * 1000
    ratio = len(compressed) / max(len(raw), 1) * 100
    if not quiet:
        print(f"    {fmt_bytes(len(raw))} → {fmt_bytes(len(compressed))} ({ratio:.1f}%)")
        print(f"    Time: {fmt_time(ct)}")
        print()

    # --- Frame ---
    if not quiet:
        print(f"  {Color.cyan('Step 2: Frame (RS + CRC)')}")
    t0 = time.time()
    from utils import ZSTD_AVAILABLE
    framed = frame_data(compressed, filename=filename, use_zstd=ZSTD_AVAILABLE)
    ft = (time.time() - t0) * 1000
    if not quiet:
        print(f"    Framed: {fmt_bytes(len(framed))} ({len(framed)/len(compressed):.2f}x overhead)")
        print(f"    Time:   {fmt_time(ft)}")
        print()

    # --- Modulate ---
    if not quiet:
        print(f"  {Color.cyan('Step 3: Modulate')}")
    t0 = time.time()

    if mode == MODE_FAST:
        bits = bytes_to_bits(framed)
        freq_symbols = ofdm_bits_to_symbols(bits)
        one_pass = ofdm_modulate(freq_symbols)
        num_syms = len(freq_symbols)
        if not quiet:
            print(f"    OFDM symbols: {num_syms}")
    else:
        one_pass = mfsk_modulate(framed)
        if not quiet:
            num_syms = len(framed) // 4
            print(f"    MFSK symbols: {num_syms}")

    mt = (time.time() - t0) * 1000
    pass_dur = len(one_pass) / SAMPLE_RATE
    if not quiet:
        actual_rate = len(framed) / pass_dur
        print(f"    Duration/pass: {pass_dur:.1f}s")
        print(f"    Actual rate:   {fmt_bytes(int(actual_rate))}/sec")
        print(f"    Time:          {fmt_time(mt)}")
        print()

    # --- Assemble with chirps & loops ---
    if not quiet:
        print(f"  {Color.cyan('Step 4: Assemble')}")

    start_chirp = generate_start_chirp()
    end_chirp = generate_end_chirp()
    guard = np.zeros(GUARD_SAMPLES)
    one_loop = np.concatenate([start_chirp, guard, one_pass, guard, end_chirp])

    loop_gap = np.zeros(int(SAMPLE_RATE * 0.3))
    parts = []
    for i in range(loops):
        parts.append(one_loop)
        if i < loops - 1:
            parts.append(loop_gap)
    full_audio = np.concatenate(parts)
    total_dur = len(full_audio) / SAMPLE_RATE

    if not quiet:
        print(f"    Loops:    {loops}")
        print(f"    Total:    {total_dur:.1f}s")
        print()

    # --- Write WAV ---
    if not quiet:
        print(f"  {Color.cyan('Step 5: Write WAV')}")
    write_wav(output_path, full_audio)
    wav_size = os.path.getsize(output_path)
    if not quiet:
        print(f"    Output: {Color.green(output_path)}")
        print(f"    Size:   {fmt_bytes(wav_size)}")
        print()

    # --- Summary ---
    total_time = time.time() - total_start
    if not quiet:
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print(f"  {Color.bold('  DONE')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print()
        print(f"    File:     {filename} ({fmt_bytes(file_size)})")
        print(f"    Audio:    {total_dur:.1f}s ({fmt_bytes(wav_size)})")
        print(f"    Mode:     {mode_label}")
        print(f"    Rate:     {fmt_bytes(int(len(framed)/pass_dur))}/sec")
        print(f"    Encode:   {fmt_time(total_time*1000)}")
        print()
        print(f"  {Color.cyan('Next:')}")
        print(f"    1. Play audio: python audio_transfer.py S {filepath} --play")
        print(f"    2. On receiver: python audio_transfer.py R --live")
        print()

    if play:
        play_audio(output_path, loop=True, quiet=quiet)

    return output_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python sender.py <file> [--fast|--reliable] [--loops N] [--play] [-q]")
        sys.exit(1)
    fp = sys.argv[1]
    mode = MODE_FAST; out = None; lps = 1; do_play = False; q = False
    i = 2
    while i < len(sys.argv):
        a = sys.argv[i]
        if a == '--fast': mode = MODE_FAST
        elif a == '--reliable': mode = MODE_RELIABLE
        elif a in ('-l','--loops'): i+=1; lps = int(sys.argv[i])
        elif a in ('-o','--output'): i+=1; out = sys.argv[i]
        elif a == '--play': do_play = True
        elif a in ('-q','--quiet'): q = True
        i += 1
    send(fp, output_path=out, mode=mode, loops=lps, play=do_play, quiet=q)
