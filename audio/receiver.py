"""
Audio Receiver: Sound → file.

Modes:
  --fast (default): OFDM decode with channel estimation + equalization
  --reliable: MFSK decode with majority voting across loops

Input: WAV file or live microphone.
"""

import os
import sys
import time
import wave
import numpy as np
from typing import Optional, List

from utils import (
    decompress_data, unframe_data,
    ofdm_demodulate, bits_to_bytes,
    mfsk_demodulate, mfsk_demodulate_symbol, mfsk_symbols_to_bytes,
    majority_vote_symbols,
    detect_chirp,
    SAMPLE_RATE, CHIRP_SAMPLES, GUARD_SAMPLES,
    OFDM_SYMBOL_SAMPLES, OFDM_BYTES_PER_SYMBOL,
    MFSK_SYMBOL_SAMPLES, MFSK_NUM_CHANNELS,
    MODE_FAST, MODE_RELIABLE,
    Color, fmt_bytes, fmt_time,
)


def read_wav(filepath: str) -> np.ndarray:
    with wave.open(filepath, 'r') as wf:
        nc = wf.getnchannels()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if sw == 2:
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32767.0
    elif sw == 1:
        samples = np.frombuffer(raw, dtype=np.uint8).astype(np.float64) / 128.0 - 1.0
    else:
        samples = np.frombuffer(raw, dtype=np.int32).astype(np.float64) / 2147483647.0
    if nc == 2:
        samples = samples.reshape(-1, 2).mean(axis=1)
    return samples


def record_microphone(duration: float, quiet: bool = False) -> np.ndarray:
    try:
        import sounddevice as sd
        if not quiet:
            print(f"  {Color.cyan('Recording...')} ({duration:.0f}s, Ctrl+C to stop)")
        try:
            rec = sd.rec(int(duration * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                         channels=1, dtype='float64')
            sd.wait()
            return rec.flatten()
        except KeyboardInterrupt:
            sd.stop()
            if not quiet: print(f"\n  {Color.dim('Stopped early.')}")
            return rec.flatten()
    except ImportError:
        pass
    try:
        import pyaudio
        CHUNK = 1024
        p = pyaudio.PyAudio()
        stream = p.open(format=pyaudio.paInt16, channels=1,
                        rate=SAMPLE_RATE, input=True, frames_per_buffer=CHUNK)
        if not quiet: print(f"  {Color.cyan('Recording...')} ({duration:.0f}s)")
        frames = []
        try:
            for _ in range(int(SAMPLE_RATE / CHUNK * duration)):
                frames.append(stream.read(CHUNK, exception_on_overflow=False))
        except KeyboardInterrupt:
            pass
        stream.stop_stream(); stream.close(); p.terminate()
        return np.frombuffer(b''.join(frames), dtype=np.int16).astype(np.float64) / 32767.0
    except ImportError:
        print(f"  {Color.red('No audio library.')} pip install sounddevice")
        sys.exit(1)


def record_wait_for_sender(max_wait: float = 300.0, record_duration: float = 120.0,
                           quiet: bool = False) -> np.ndarray:
    """
    Wait for the sender's start chirp, then record until end chirp or timeout.
    
    Listens in short chunks, detects the start chirp, then continues recording
    the full transmission. This allows the receiver to be started BEFORE the sender.
    """
    try:
        import sounddevice as sd
    except ImportError:
        try:
            import pyaudio
        except ImportError:
            print(f"  {Color.red('No audio library.')} pip install sounddevice")
            sys.exit(1)
        # Fallback: just record with pyaudio
        return _wait_for_sender_pyaudio(max_wait, record_duration, quiet)

    CHUNK_SECONDS = 0.5  # Check every 500ms
    chunk_samples = int(SAMPLE_RATE * CHUNK_SECONDS)

    if not quiet:
        print()
        print(f"  {Color.bold('Waiting for sender to start...')}")
        print(f"  {Color.dim('Listening for start chirp. Start the sender whenever ready.')}")
        print(f"  {Color.dim(f'Will wait up to {max_wait:.0f}s. Press Ctrl+C to cancel.')}")
        print()

    all_audio = []
    chirp_detected = False
    waited = 0.0

    try:
        while waited < max_wait:
            # Record a short chunk
            chunk = sd.rec(chunk_samples, samplerate=SAMPLE_RATE,
                           channels=1, dtype='float64')
            sd.wait()
            chunk = chunk.flatten()
            waited += CHUNK_SECONDS

            # Check for start chirp in this chunk
            starts = detect_chirp(chunk, "start", threshold=0.2)
            if starts:
                chirp_detected = True
                all_audio.append(chunk)
                if not quiet:
                    print(f"  {Color.green('Sender detected!')} Start chirp found.")
                    print(f"  {Color.cyan('Recording transmission...')}")
                break

            # Show waiting indicator
            if not quiet and int(waited) % 5 == 0 and waited == int(waited):
                print(f"    Listening... ({int(waited)}s)", end='\r')

    except KeyboardInterrupt:
        if not quiet:
            print(f"\n  {Color.dim('Cancelled.')}")
        if all_audio:
            return np.concatenate(all_audio)
        return np.array([], dtype=np.float64)

    if not chirp_detected:
        if not quiet:
            print(f"  {Color.yellow('No sender detected within {max_wait:.0f}s.')}")
        return np.array([], dtype=np.float64)

    # Chirp found — now record the full transmission
    if not quiet:
        print(f"  Recording for up to {record_duration:.0f}s...")

    try:
        rec = sd.rec(int(record_duration * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                     channels=1, dtype='float64')
        sd.wait()
        all_audio.append(rec.flatten())
    except KeyboardInterrupt:
        sd.stop()
        if not quiet:
            print(f"\n  {Color.dim('Recording stopped.')}")
        all_audio.append(rec.flatten())

    return np.concatenate(all_audio)


def _wait_for_sender_pyaudio(max_wait, record_duration, quiet):
    """Fallback wait-for-sender using pyaudio."""
    import pyaudio
    CHUNK = 4096
    p = pyaudio.PyAudio()
    stream = p.open(format=pyaudio.paInt16, channels=1,
                    rate=SAMPLE_RATE, input=True, frames_per_buffer=CHUNK)

    if not quiet:
        print(f"  {Color.bold('Waiting for sender...')} (pyaudio)")

    all_frames = []
    chirp_found = False
    chunks_per_half_sec = int(SAMPLE_RATE / CHUNK * 0.5)
    max_chunks = int(SAMPLE_RATE / CHUNK * max_wait)

    try:
        for i in range(max_chunks):
            data = stream.read(CHUNK, exception_on_overflow=False)
            all_frames.append(data)

            # Check for chirp every 0.5s
            if (i + 1) % chunks_per_half_sec == 0:
                recent = b''.join(all_frames[-chunks_per_half_sec:])
                samples = np.frombuffer(recent, dtype=np.int16).astype(np.float64) / 32767.0
                starts = detect_chirp(samples, "start", threshold=0.2)
                if starts:
                    chirp_found = True
                    if not quiet:
                        print(f"  {Color.green('Sender detected!')}")
                    break

        if chirp_found:
            # Record the transmission
            rec_chunks = int(SAMPLE_RATE / CHUNK * record_duration)
            for _ in range(rec_chunks):
                all_frames.append(stream.read(CHUNK, exception_on_overflow=False))

    except KeyboardInterrupt:
        pass

    stream.stop_stream(); stream.close(); p.terminate()
    raw = b''.join(all_frames)
    return np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32767.0


def extract_passes(signal: np.ndarray, quiet: bool = False) -> List[np.ndarray]:
    """Find data segments between start/end chirps."""
    if not quiet: print(f"    Detecting chirps...")
    starts = detect_chirp(signal, "start", threshold=0.25)
    ends = detect_chirp(signal, "end", threshold=0.25)
    if not quiet:
        print(f"    Start chirps: {len(starts)}, End chirps: {len(ends)}")

    if not starts:
        if not quiet: print(f"    {Color.yellow('No chirps — using full signal')}")
        return [signal]

    passes = []
    for sp in starts:
        data_start = sp + CHIRP_SAMPLES + GUARD_SAMPLES
        match_end = None
        for ep in ends:
            if ep > data_start:
                match_end = ep - GUARD_SAMPLES
                break
        if match_end and match_end > data_start:
            passes.append(signal[data_start:match_end])
        else:
            nxt = None
            for ns in starts:
                if ns > sp + CHIRP_SAMPLES: nxt = ns; break
            end_idx = (nxt - GUARD_SAMPLES) if nxt else len(signal)
            if end_idx > data_start:
                passes.append(signal[data_start:end_idx])

    if not quiet:
        print(f"    Passes found: {len(passes)}")
        for i, p in enumerate(passes):
            print(f"      Pass {i+1}: {len(p)/SAMPLE_RATE:.1f}s")
    return passes


def decode_ofdm_pass(signal: np.ndarray) -> bytes:
    """Decode a single OFDM pass: signal → bits → bytes."""
    bits = ofdm_demodulate(signal)
    return bits_to_bytes(bits)


def decode_mfsk_pass(signal: np.ndarray) -> List[List[int]]:
    """Decode a single MFSK pass into symbols (for voting)."""
    num_sym = len(signal) // MFSK_SYMBOL_SAMPLES
    symbols = []
    for i in range(num_sym):
        seg = signal[i*MFSK_SYMBOL_SAMPLES:(i+1)*MFSK_SYMBOL_SAMPLES]
        if len(seg) < MFSK_SYMBOL_SAMPLES: break
        symbols.append(mfsk_demodulate_symbol(seg))
    return symbols


def receive(input_source: str = None, output_dir: str = None,
            mode: str = MODE_FAST, duration: float = 60.0,
            live: bool = False, quiet: bool = False) -> Optional[str]:
    """Receive and decode audio."""
    total_start = time.time()
    if output_dir is None: output_dir = '.'
    os.makedirs(output_dir, exist_ok=True)

    if not quiet:
        print()
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        mode_label = "FAST (OFDM)" if mode == MODE_FAST else "RELIABLE (MFSK)"
        print(f"  {Color.bold(f'  AUDIO RECEIVER [{mode_label}]')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print()

    # --- Get signal ---
    if live or input_source is None:
        if not quiet:
            print(f"  {Color.cyan('Mode: Live microphone (wait for sender)')}")
        signal = record_wait_for_sender(max_wait=300.0, record_duration=duration, quiet=quiet)
        if len(signal) == 0:
            print(f"  {Color.red('No audio captured.')}")
            sys.exit(1)
    else:
        if not os.path.exists(input_source):
            print(f"  {Color.red('Error:')} Not found: {input_source}")
            sys.exit(1)
        if not quiet:
            print(f"  {Color.cyan('Mode: WAV file')}")
            print(f"  Input: {input_source}")
        signal = read_wav(input_source)

    if not quiet:
        print(f"  Signal: {len(signal)/SAMPLE_RATE:.1f}s ({len(signal):,} samples)")
        print()

    # --- Extract passes ---
    if not quiet:
        print(f"  {Color.cyan('Step 1: Extract passes')}")
    passes = extract_passes(signal, quiet)
    if not passes:
        print(f"  {Color.red('No data found.')}")
        sys.exit(1)
    if not quiet: print()

    # --- Demodulate ---
    if not quiet:
        print(f"  {Color.cyan('Step 2: Demodulate')}")

    if mode == MODE_FAST:
        # OFDM: use first (or best) pass
        # If multiple passes, try each and pick the one that unframes successfully
        raw_bytes = None
        for i, p in enumerate(passes):
            candidate = decode_ofdm_pass(p)
            if not quiet:
                print(f"    Pass {i+1}: {fmt_bytes(len(candidate))} decoded")
            if raw_bytes is None or len(candidate) > len(raw_bytes):
                raw_bytes = candidate
    else:
        # MFSK: majority vote across passes
        all_pass_symbols = []
        for i, p in enumerate(passes):
            syms = decode_mfsk_pass(p)
            all_pass_symbols.append(syms)
            if not quiet:
                print(f"    Pass {i+1}: {len(syms)} symbols")

        if len(all_pass_symbols) > 1:
            voted = majority_vote_symbols(all_pass_symbols)
            if not quiet:
                print(f"    Voted across {len(all_pass_symbols)} passes → {len(voted)} symbols")
        else:
            voted = all_pass_symbols[0]

        raw_bytes = mfsk_symbols_to_bytes(voted)

    if not quiet:
        print(f"    Raw data: {fmt_bytes(len(raw_bytes))}")
        print()

    # --- Unframe ---
    if not quiet:
        print(f"  {Color.cyan('Step 3: Unframe (RS + CRC)')}")
    try:
        result = unframe_data(raw_bytes)
        compressed = result[0]
        rs_errors = result[1]
        good_pkts = result[2]
        bad_pkts = result[3]
        orig_filename = result[4] if len(result) > 4 else ""
        flags = result[5] if len(result) > 5 else 0
    except (ValueError, Exception) as e:
        print(f"  {Color.red(f'Unframe failed: {e}')}")
        print(f"  Tips: move closer, reduce noise, increase loops")
        sys.exit(1)

    if not quiet:
        total_pkts = good_pkts + bad_pkts
        print(f"    Packets: {good_pkts}/{total_pkts} valid")
        if bad_pkts: print(f"    CRC fail: {Color.yellow(str(bad_pkts))}")
        if rs_errors > 0: print(f"    RS fixed: {Color.green(f'{rs_errors} errors')}")
        print(f"    Data: {fmt_bytes(len(compressed))}")
        print()

    # Abort if overwhelming corruption (basically no usable data)
    if good_pkts == 0 and bad_pkts > 0:
        print(f"  {Color.red('Error: No valid packets recovered. File cannot be decoded.')}")
        print(f"  Try: closer range, less noise, more loops.")
        sys.exit(1)

    # --- Decompress ---
    if not quiet:
        print(f"  {Color.cyan('Step 4: Decompress')}")
    try:
        original = decompress_data(compressed)
    except Exception as e:
        print(f"  {Color.red(f'Decompress failed: {e}')}")
        print(f"  Audio too corrupted. Try closer range or more loops.")
        sys.exit(1)

    if not quiet:
        print(f"    Recovered: {fmt_bytes(len(original))}")
        print()

    # --- Write ---
    output_filename = os.path.basename(orig_filename) if orig_filename else "received_file.bin"
    out_name = output_filename
    out_path = os.path.join(output_dir, out_name)
    if os.path.exists(out_path):
        stem, ext = os.path.splitext(out_name)
        c = 1
        while os.path.exists(out_path):
            out_path = os.path.join(output_dir, f"{stem}_{c}{ext}")
            c += 1

    with open(out_path, 'wb') as f:
        f.write(original)

    total_time = time.time() - total_start
    if not quiet:
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print(f"  {Color.bold('  DECODE COMPLETE')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print()
        print(f"    Output: {Color.green(out_path)}")
        print(f"    Size:   {fmt_bytes(len(original))}")
        print(f"    Mode:   {mode_label}")
        if rs_errors: print(f"    RS:     {rs_errors} errors repaired")
        print(f"    Time:   {fmt_time(total_time*1000)}")
        print()
        print(f"  {Color.green('Transfer complete!')}")
        print()

    return out_path


if __name__ == "__main__":
    if len(sys.argv) < 2 and '--live' not in sys.argv:
        print("Usage: python receiver.py <wav> [--fast|--reliable] [-o dir] [-q]")
        print("       python receiver.py --live [--fast|--reliable] [-d secs]")
        sys.exit(1)
    inp = None; out = None; dur = 60.0; m = MODE_FAST; lv = False; q = False
    i = 1
    while i < len(sys.argv):
        a = sys.argv[i]
        if a == '--live': lv = True
        elif a == '--fast': m = MODE_FAST
        elif a == '--reliable': m = MODE_RELIABLE
        elif a in ('-d','--duration'): i+=1; dur = float(sys.argv[i])
        elif a in ('-o','--output'): i+=1; out = sys.argv[i]
        elif a in ('-q','--quiet'): q = True
        elif not inp and not a.startswith('-'): inp = a
        i += 1
    receive(input_source=inp, output_dir=out, mode=m, duration=dur, live=lv, quiet=q)
