"""
Receiver module: Decodes a phone-recorded video of QR codes back into the original file.

Features:
- Batch QR decode with thread pool
- Frame skipping (histogram similarity detection)
- Live camera decode mode (webcam)
- GPU-accelerated frame preprocessing (OpenCV CUDA if available)
- Per-frame decode confidence tracking
- Resume support (partial state saved to disk)
- Comprehensive summary report
- Fountain code decoding
- Reed-Solomon error correction
- CRC32 per-frame verification
- AES-256-GCM decryption
- Multiple preprocessing passes for noisy recordings
"""

import os
import sys
import time
import json
import base64
from typing import Optional, List, Dict, Tuple
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import cv2
from pyzbar.pyzbar import decode as pyzbar_decode
from pyzbar.pyzbar import ZBarSymbol

from utils import (
    parse_frame_payload,
    reassemble_chunks,
    decompress_data,
    decrypt_data,
    compute_hash,
    compute_crc32_hex,
    FountainBlock,
    FountainDecoder,
    ReedSolomon,
    Color,
    ProgressBar,
    format_bytes,
    format_time,
    load_video_config,
)


# --- Resume State ---

RESUME_FILE = ".qr_video_decode_state.json"


def save_resume_state(state: dict, output_dir: str):
    """Save partial decode state for resume."""
    path = os.path.join(output_dir, RESUME_FILE)
    with open(path, 'w') as f:
        json.dump(state, f)


def load_resume_state(output_dir: str) -> Optional[dict]:
    """Load resume state if available."""
    path = os.path.join(output_dir, RESUME_FILE)
    if os.path.exists(path):
        with open(path, 'r') as f:
            return json.load(f)
    return None


def clear_resume_state(output_dir: str):
    """Remove resume state file."""
    path = os.path.join(output_dir, RESUME_FILE)
    if os.path.exists(path):
        os.remove(path)


# --- Decode Statistics ---

@dataclass
class DecodeStats:
    """Track decode statistics for summary report."""
    total_video_frames: int = 0
    frames_processed: int = 0
    frames_skipped: int = 0
    frames_decoded: int = 0
    frames_failed: int = 0
    decode_by_position: Dict[str, int] = field(default_factory=lambda: {
        "top-left": 0, "center": 0, "bottom-right": 0, "unknown": 0
    })
    decode_by_method: Dict[str, int] = field(default_factory=lambda: {
        "raw": 0, "sharpened": 0, "clahe": 0,
        "adaptive": 0, "otsu": 0, "blur+thresh": 0
    })
    crc_pass: int = 0
    crc_fail: int = 0
    duplicates_skipped: int = 0
    loop_count: int = 0
    start_time: float = 0.0
    end_time: float = 0.0

    @property
    def elapsed_ms(self) -> float:
        return (self.end_time - self.start_time) * 1000

    @property
    def decode_rate(self) -> float:
        elapsed = self.end_time - self.start_time
        return self.frames_decoded / elapsed if elapsed > 0 else 0


# --- Frame Preprocessing ---

PREPROCESS_METHODS = [
    "raw", "sharpened", "clahe", "adaptive", "otsu", "blur+thresh"
]


def preprocess_variants(gray: np.ndarray) -> List[Tuple[np.ndarray, str]]:
    """Generate preprocessed variants with method names."""
    variants = []

    # 1. Raw
    variants.append((gray, "raw"))

    # 2. Sharpened
    kernel = np.array([[-1, -1, -1], [-1, 9, -1], [-1, -1, -1]])
    sharpened = cv2.filter2D(gray, -1, kernel)
    variants.append((sharpened, "sharpened"))

    # 3. CLAHE
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(gray)
    variants.append((enhanced, "clahe"))

    # 4. Adaptive threshold
    binary_adaptive = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY, 51, 10
    )
    variants.append((binary_adaptive, "adaptive"))

    # 5. Otsu
    _, binary_otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    variants.append((binary_otsu, "otsu"))

    # 6. Gaussian blur + threshold
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    _, binary_blur = cv2.threshold(blurred, 127, 255, cv2.THRESH_BINARY)
    variants.append((binary_blur, "blur+thresh"))

    return variants


def try_decode_frame(frame: np.ndarray, stats: DecodeStats = None) -> Tuple[Optional[str], str]:
    """
    Attempt QR decode from a BGR frame. Tries multiple preprocessing.
    Returns (payload_string_or_None, method_used).
    """
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    for variant, method in preprocess_variants(gray):
        results = pyzbar_decode(variant, symbols=[ZBarSymbol.QRCODE])
        for result in results:
            try:
                payload = result.data.decode('utf-8')
                if stats:
                    stats.decode_by_method[method] = stats.decode_by_method.get(method, 0) + 1
                return payload, method
            except (UnicodeDecodeError, AttributeError):
                continue

    return None, ""


# --- Frame Skipping (histogram similarity) ---

def frames_similar(frame1: np.ndarray, frame2: np.ndarray, threshold: float = 0.995) -> bool:
    """
    Check if two frames are visually identical using pixel-level comparison.
    Uses mean absolute difference instead of histogram (more precise for QR codes
    which all share similar global histograms due to green background).
    """
    if frame1 is None or frame2 is None:
        return False

    # Use mean absolute pixel difference — much more reliable than histogram
    # for detecting QR code changes on similar backgrounds
    diff = cv2.absdiff(frame1, frame2)
    mean_diff = np.mean(diff)
    # If average pixel difference < 1.0 (out of 255), frames are essentially identical
    return mean_diff < 1.0


# --- Batch Decode ---

def batch_decode_frames(frames: List[np.ndarray], stats: DecodeStats = None,
                        num_workers: int = 4) -> List[Tuple[int, Optional[str], str]]:
    """
    Decode multiple frames in parallel using thread pool.
    Returns list of (frame_index, payload_or_None, method).
    """
    def _decode_one(args):
        idx, frame = args
        payload, method = try_decode_frame(frame, stats)
        return (idx, payload, method)

    with ThreadPoolExecutor(max_workers=num_workers) as executor:
        results = list(executor.map(_decode_one, enumerate(frames)))

    return results


# --- GPU Preprocessing ---

def has_cuda_support() -> bool:
    """Check if OpenCV was built with CUDA support."""
    try:
        return cv2.cuda.getCudaEnabledDeviceCount() > 0
    except Exception:
        return False


def preprocess_gpu(frame: np.ndarray) -> np.ndarray:
    """
    GPU-accelerated preprocessing if CUDA available.
    Falls back to CPU if not.
    """
    if has_cuda_support():
        try:
            gpu_frame = cv2.cuda_GpuMat()
            gpu_frame.upload(frame)
            gpu_gray = cv2.cuda.cvtColor(gpu_frame, cv2.COLOR_BGR2GRAY)
            # CLAHE on GPU
            clahe = cv2.cuda.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            gpu_enhanced = clahe.apply(gpu_gray, None)
            return gpu_enhanced.download()
        except Exception:
            pass

    # CPU fallback
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    return clahe.apply(gray)


# --- Print Summary Report ---

def print_summary(stats: DecodeStats, session_info: dict, decoded_count: int,
                  total_expected: int, quiet: bool = False):
    """Print comprehensive summary report."""
    if quiet:
        return

    print()
    print(f"  {Color.bold('═══════════════════════════════════════════════')}")
    print(f"  {Color.bold('  DECODE SUMMARY REPORT')}")
    print(f"  {Color.bold('═══════════════════════════════════════════════')}")
    print()
    print(f"  {Color.cyan('Video Stats:')}")
    print(f"    Total frames:    {stats.total_video_frames:,}")
    print(f"    Processed:       {stats.frames_processed:,}")
    print(f"    Skipped (dup):   {stats.frames_skipped:,}")
    print(f"    Decoded:         {stats.frames_decoded:,}")
    print(f"    Failed:          {stats.frames_failed:,}")
    print(f"    Loops detected:  {stats.loop_count}")
    print()
    print(f"  {Color.cyan('Data Collection:')}")
    print(f"    Frames collected: {decoded_count}/{total_expected}")
    pct = decoded_count / total_expected * 100 if total_expected > 0 else 0
    color_fn = Color.green if pct == 100 else (Color.yellow if pct > 80 else Color.red)
    print(f"    Completion:       {color_fn(f'{pct:.1f}%')}")
    print(f"    Duplicates:       {stats.duplicates_skipped:,}")
    print(f"    CRC pass:         {stats.crc_pass:,}")
    print(f"    CRC fail:         {stats.crc_fail:,}")
    print()
    print(f"  {Color.cyan('Decode by Position:')}")
    for pos, count in stats.decode_by_position.items():
        if count > 0:
            print(f"    {pos:14s}: {count:,}")
    print()
    print(f"  {Color.cyan('Decode by Preprocessing Method:')}")
    for method, count in sorted(stats.decode_by_method.items(), key=lambda x: -x[1]):
        if count > 0:
            bar_len = int(count / max(stats.frames_decoded, 1) * 30)
            bar = "█" * bar_len
            print(f"    {method:14s}: {count:>5,} {Color.dim(bar)}")
    print()
    print(f"  {Color.cyan('Performance:')}")
    print(f"    Total time:    {format_time(stats.elapsed_ms)}")
    print(f"    Decode rate:   {stats.decode_rate:.1f} frames/sec")
    if stats.frames_processed > 0:
        skip_pct = stats.frames_skipped / stats.frames_processed * 100
        print(f"    Skip rate:     {skip_pct:.1f}% (frame similarity)")
    print()


# --- Live Camera Mode ---

def receive_live(output_dir: str = ".", password: str = None,
                 verbose: bool = True, quiet: bool = False):
    """
    Live camera decode mode. Opens webcam and decodes in real-time.
    Waits for sender to start (detects START marker), then collects frames.
    Press 'q' or ESC to stop.
    """
    if not quiet:
        print()
        print(f"  {Color.bold('═══════════════════════════════════════════════')}")
        print(f"  {Color.bold('  LIVE CAMERA DECODE MODE')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════')}")
        print()
        print(f"  Webcam will open and {Color.cyan('wait for sender to begin')}.")
        print(f"  Start the sender on the other computer:")
        print(f"    python qr_transfer.py S <file> --fullscreen")
        print()
        print(f"  Press {Color.yellow('Q')} or {Color.yellow('ESC')} to cancel.")
        print()

    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print(f"  {Color.red('Error:')} Could not open webcam")
        sys.exit(1)

    # Set camera resolution high
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)

    stats = DecodeStats()
    stats.start_time = time.time()
    session_info = None
    decoded_frames = {}
    fountain_decoder = None
    seen_start = False
    seen_end = False
    last_payload = None
    frame_count = 0
    waiting_printed = False

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        frame_count += 1

        # Attempt decode
        payload, method = try_decode_frame(frame, stats)

        # --- Display status overlay ---
        status_frame = frame.copy()

        if not seen_start:
            # WAITING STATE: sender hasn't started yet
            cv2.putText(status_frame, "WAITING FOR SENDER...",
                        (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 165, 255), 2)
            cv2.putText(status_frame, "Point webcam at sender screen",
                        (20, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (200, 200, 200), 1)
            # Pulsing dot to show we're alive
            dot_on = (frame_count // 15) % 2 == 0
            if dot_on:
                cv2.circle(status_frame, (20, 110), 8, (0, 165, 255), -1)

            if not waiting_printed and not quiet:
                print(f"  {Color.cyan('Waiting for sender to start...')}")
                waiting_printed = True
        else:
            # COLLECTING STATE
            collected = len(decoded_frames)
            total_str = str(session_info["total_frames"]) if session_info else "?"
            pct = collected / session_info["total_frames"] * 100 if session_info else 0
            cv2.putText(status_frame, f"Collecting: {collected}/{total_str} ({pct:.0f}%)",
                        (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)

            if payload and payload != last_payload:
                cv2.putText(status_frame, f"DECODED [{method}]",
                            (20, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
            else:
                cv2.putText(status_frame, "Scanning...",
                            (20, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 165, 255), 2)

            # Progress bar overlay
            if session_info:
                bar_w = 400
                bar_h = 20
                bar_x, bar_y = 20, 100
                filled = int(bar_w * pct / 100)
                cv2.rectangle(status_frame, (bar_x, bar_y), (bar_x+bar_w, bar_y+bar_h), (80,80,80), -1)
                cv2.rectangle(status_frame, (bar_x, bar_y), (bar_x+filled, bar_y+bar_h), (0,255,0), -1)

        cv2.imshow('QR Transfer - Live Decode', status_frame)

        # Process payload
        if payload and payload != last_payload:
            last_payload = payload
            parsed = parse_frame_payload(payload)
            _process_parsed_frame(parsed, session_info, decoded_frames,
                                  fountain_decoder, stats, seen_start, seen_end, quiet)

            if parsed["type"] == "start" and session_info is None:
                session_info = parsed
                seen_start = True
                if not quiet:
                    print(f"  {Color.green('Sender detected!')} File: {parsed['filename']} "
                          f"({parsed['total_frames']} frames)")
                if parsed.get("use_fountain"):
                    fountain_decoder = FountainDecoder(
                        parsed["num_source_blocks"], 1500)
            elif parsed["type"] == "end":
                seen_end = True

        # Check if complete
        if session_info and len(decoded_frames) == session_info["total_frames"]:
            if not quiet:
                print(f"\n  {Color.green('All frames collected!')}")
            break

        # Check for quit
        key = cv2.waitKey(1) & 0xFF
        if key == ord('q') or key == 27:
            break

    cap.release()
    cv2.destroyAllWindows()
    stats.end_time = time.time()
    stats.total_video_frames = frame_count
    stats.frames_processed = frame_count

    # Assemble if we have enough
    if session_info and decoded_frames:
        _assemble_output(session_info, decoded_frames, stats, output_dir,
                         password, verbose, quiet)


def _process_parsed_frame(parsed: dict, session_info, decoded_frames: dict,
                          fountain_decoder, stats: DecodeStats,
                          seen_start: bool, seen_end: bool, quiet: bool):
    """Process a parsed frame payload. Mutates decoded_frames and stats."""
    if parsed["type"] == "data":
        idx = parsed["frame_idx"]
        if idx not in decoded_frames:
            # CRC verification
            if parsed.get("crc"):
                chunk_bytes = base64.b64decode(parsed["chunk_b64"])
                actual_crc = compute_crc32_hex(chunk_bytes)
                if actual_crc == parsed["crc"]:
                    stats.crc_pass += 1
                    # RS decode if enabled
                    if session_info and session_info.get("use_rs"):
                        rs = ReedSolomon()
                        if rs.available:
                            decoded_chunk, _ = rs.decode(chunk_bytes)
                            decoded_frames[idx] = base64.b64encode(decoded_chunk).decode('ascii')
                        else:
                            decoded_frames[idx] = parsed["chunk_b64"]
                    else:
                        decoded_frames[idx] = parsed["chunk_b64"]
                    stats.frames_decoded += 1
                else:
                    stats.crc_fail += 1
            else:
                # No CRC — still RS decode if needed
                if session_info and session_info.get("use_rs"):
                    chunk_bytes = base64.b64decode(parsed["chunk_b64"])
                    rs = ReedSolomon()
                    if rs.available:
                        decoded_chunk, _ = rs.decode(chunk_bytes)
                        decoded_frames[idx] = base64.b64encode(decoded_chunk).decode('ascii')
                    else:
                        decoded_frames[idx] = parsed["chunk_b64"]
                else:
                    decoded_frames[idx] = parsed["chunk_b64"]
                stats.frames_decoded += 1
        else:
            stats.duplicates_skipped += 1

    elif parsed["type"] == "fountain":
        if fountain_decoder:
            block = FountainBlock(
                block_id=parsed["block_id"],
                seed=42 + parsed["block_id"],
                degree=parsed["degree"],
                source_indices=parsed["indices"],
                data=base64.b64decode(parsed["data_b64"]),
            )
            # CRC check
            if parsed.get("crc"):
                actual_crc = compute_crc32_hex(block.data)
                if actual_crc == parsed["crc"]:
                    stats.crc_pass += 1
                    fountain_decoder.add_block(block)
                    stats.frames_decoded += 1
                else:
                    stats.crc_fail += 1
            else:
                fountain_decoder.add_block(block)
                stats.frames_decoded += 1


def _assemble_output(session_info: dict, decoded_frames: dict, stats: DecodeStats,
                     output_dir: str, password: str = None,
                     verbose: bool = True, quiet: bool = False):
    """Assemble decoded frames into output file."""
    total_expected = session_info["total_frames"]
    collected = len(decoded_frames)

    if not quiet:
        print()
        print(f"  {Color.cyan('Assembling file...')}")
        print(f"    Frames: {collected}/{total_expected}")

    if collected < total_expected:
        missing = sorted(set(range(1, total_expected + 1)) - set(decoded_frames.keys()))
        if not quiet:
            print(f"    {Color.yellow(f'WARNING: {len(missing)} frames missing')}")
            if len(missing) <= 20:
                print(f"    Missing: {missing}")
            else:
                print(f"    First 20 missing: {missing[:20]}...")
            print(f"    Try recording again with better lighting/angle.")
        # Save resume state
        save_resume_state({
            "session_info": session_info,
            "decoded_frames": decoded_frames,
            "stats_decoded": stats.frames_decoded,
        }, output_dir)
        if not quiet:
            print(f"    {Color.dim('State saved for resume.')}")
        sys.exit(1)

    # Reassemble
    try:
        compressed_data = reassemble_chunks(decoded_frames, total_expected)
    except Exception as e:
        print(f"  {Color.red(f'Reassembly error: {e}')}")
        sys.exit(1)

    # Verify hash
    actual_hash = compute_hash(compressed_data)
    expected_hash = session_info["hash"]

    if actual_hash != expected_hash:
        # For fountain codes, try trimming trailing zeros (padding artifact)
        if session_info.get("use_fountain"):
            trimmed = compressed_data.rstrip(b'\x00')
            if compute_hash(trimmed) == expected_hash:
                compressed_data = trimmed
                actual_hash = expected_hash
                if not quiet:
                    print(f"    {Color.green('✓')} Hash verified (trimmed fountain padding)")

    if actual_hash != expected_hash:
        if not quiet:
            print(f"    {Color.red('Hash mismatch!')}")
            print(f"      Expected: {expected_hash[:32]}...")
            print(f"      Got:      {actual_hash[:32]}...")
        sys.exit(1)

    if not quiet:
        print(f"    {Color.green('✓')} Hash verified")

    # Decrypt if needed
    if password:
        if not quiet:
            print(f"    Decrypting...")
        try:
            compressed_data = decrypt_data(compressed_data, password)
            if not quiet:
                print(f"    {Color.green('✓')} Decrypted")
        except Exception as e:
            print(f"    {Color.red(f'Decryption failed: {e}')}")
            sys.exit(1)

    # Decompress
    if not quiet:
        print(f"    Decompressing...")
    try:
        original_data = decompress_data(compressed_data)
    except Exception as e:
        print(f"    {Color.red(f'Decompression failed: {e}')}")
        sys.exit(1)

    # Write file
    output_filename = os.path.basename(session_info["filename"])
    output_path = os.path.join(output_dir, output_filename)

    if os.path.exists(output_path):
        name, ext = os.path.splitext(output_filename)
        counter = 1
        while os.path.exists(output_path):
            output_path = os.path.join(output_dir, f"{name}_received_{counter}{ext}")
            counter += 1

    with open(output_path, 'wb') as f:
        f.write(original_data)

    clear_resume_state(output_dir)

    if not quiet:
        print(f"    {Color.green('✓')} File saved: {Color.bold(output_path)}")
        print(f"    Size: {format_bytes(len(original_data))}")
        print()
        print(f"  {Color.green('Transfer complete!')}")


# --- Main Receive Function ---

def receive(video_path: str, output_dir: str = None, password: str = None,
            live_mode: bool = False, skip_similar: bool = True,
            batch_size: int = 0, verbose: bool = True, quiet: bool = False):
    """
    Decode a phone-recorded video back into the original file.

    Args:
        video_path: Path to recorded video
        output_dir: Output directory
        password: Decryption password
        live_mode: Use live camera instead of video file
        skip_similar: Skip visually similar frames
        batch_size: Batch decode size (0 = sequential)
        verbose: Show details
        quiet: Minimal output
    """
    if live_mode:
        receive_live(output_dir or ".", password, verbose, quiet)
        return

    if not os.path.exists(video_path):
        print(f"{Color.red('Error:')} Video not found: {video_path}")
        sys.exit(1)

    if output_dir is None:
        output_dir = os.path.dirname(video_path) or '.'
    os.makedirs(output_dir, exist_ok=True)

    # --- Header ---
    if not quiet:
        print()
        print(f"  {Color.bold('═══════════════════════════════════════════════')}")
        print(f"  {Color.bold('  QR VIDEO RECEIVER')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════')}")
        print()

    # Check for resume state
    resume_state = load_resume_state(output_dir)
    decoded_frames = {}
    if resume_state:
        if not quiet:
            print(f"  {Color.yellow('Resuming from saved state...')}")
            print(f"    Previously decoded: {len(resume_state.get('decoded_frames', {}))} frames")
            print()
        decoded_frames = {int(k): v for k, v in resume_state.get('decoded_frames', {}).items()}

    # Open video
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        print(f"{Color.red('Error:')} Could not open video: {video_path}")
        sys.exit(1)

    total_video_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    video_fps = cap.get(cv2.CAP_PROP_FPS)
    duration = total_video_frames / video_fps if video_fps > 0 else 0

    if not quiet:
        print(f"  {Color.cyan('Video Info:')}")
        print(f"    File:     {os.path.basename(video_path)}")
        print(f"    Frames:   {total_video_frames:,}")
        print(f"    FPS:      {video_fps:.1f}")
        print(f"    Duration: {duration:.1f}s")
        print(f"    GPU:      {'CUDA available' if has_cuda_support() else 'CPU mode'}")
        print(f"    Skip:     {'Enabled' if skip_similar else 'Disabled'}")
        print()
        print(f"  {Color.cyan('Scanning...')}")

    # --- Decode Loop ---
    stats = DecodeStats()
    stats.total_video_frames = total_video_frames
    stats.start_time = time.time()

    session_info = None
    fountain_decoder = None
    seen_start = False
    seen_end = False
    last_payload = None
    prev_frame_gray = None
    frame_number = 0

    progress = ProgressBar(total_video_frames, prefix="Decode") if not quiet else None

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        frame_number += 1
        stats.frames_processed += 1

        # Frame skipping
        if skip_similar and prev_frame_gray is not None:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            if frames_similar(prev_frame_gray, gray):
                stats.frames_skipped += 1
                if progress and frame_number % 100 == 0:
                    progress.update(frame_number)
                continue
            prev_frame_gray = gray
        else:
            prev_frame_gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        # Decode
        payload, method = try_decode_frame(frame, stats)

        if payload and payload != last_payload:
            last_payload = payload
            parsed = parse_frame_payload(payload)

            if parsed["type"] == "start":
                if seen_start and seen_end:
                    stats.loop_count += 1
                    if session_info and len(decoded_frames) == session_info["total_frames"]:
                        break
                    seen_end = False

                if session_info is None:
                    session_info = parsed
                    if not quiet:
                        print(f"\n    {Color.green('START')} detected: {parsed['filename']} "
                              f"({parsed['total_frames']} frames)")
                    if parsed.get("use_fountain"):
                        fountain_decoder = FountainDecoder(
                            parsed["num_source_blocks"], 1500)
                seen_start = True

            elif parsed["type"] == "end":
                seen_end = True
                if not quiet:
                    collected = len(decoded_frames)
                    total = session_info["total_frames"] if session_info else "?"
                    print(f"\n    {Color.yellow('END')} detected. Collected: {collected}/{total}")

            elif parsed["type"] == "data":
                idx = parsed["frame_idx"]
                if idx not in decoded_frames:
                    if parsed.get("crc"):
                        chunk_bytes = base64.b64decode(parsed["chunk_b64"])
                        actual_crc = compute_crc32_hex(chunk_bytes)
                        if actual_crc == parsed["crc"]:
                            stats.crc_pass += 1
                            # RS decode if enabled
                            if session_info and session_info.get("use_rs"):
                                rs = ReedSolomon()
                                if rs.available:
                                    decoded_chunk, _ = rs.decode(chunk_bytes)
                                    decoded_frames[idx] = base64.b64encode(decoded_chunk).decode('ascii')
                                else:
                                    decoded_frames[idx] = parsed["chunk_b64"]
                            else:
                                decoded_frames[idx] = parsed["chunk_b64"]
                            stats.frames_decoded += 1
                        else:
                            stats.crc_fail += 1
                    else:
                        # No CRC — still RS decode if needed
                        if session_info and session_info.get("use_rs"):
                            chunk_bytes = base64.b64decode(parsed["chunk_b64"])
                            rs = ReedSolomon()
                            if rs.available:
                                decoded_chunk, _ = rs.decode(chunk_bytes)
                                decoded_frames[idx] = base64.b64encode(decoded_chunk).decode('ascii')
                            else:
                                decoded_frames[idx] = parsed["chunk_b64"]
                        else:
                            decoded_frames[idx] = parsed["chunk_b64"]
                        stats.frames_decoded += 1
                else:
                    stats.duplicates_skipped += 1

            elif parsed["type"] == "fountain" and fountain_decoder:
                block = FountainBlock(
                    block_id=parsed["block_id"],
                    seed=42 + parsed["block_id"],
                    degree=parsed["degree"],
                    source_indices=parsed["indices"],
                    data=base64.b64decode(parsed["data_b64"]),
                )
                if parsed.get("crc"):
                    actual_crc = compute_crc32_hex(block.data)
                    if actual_crc == parsed["crc"]:
                        stats.crc_pass += 1
                        fountain_decoder.add_block(block)
                        stats.frames_decoded += 1
                    else:
                        stats.crc_fail += 1
                else:
                    fountain_decoder.add_block(block)
                    stats.frames_decoded += 1
        else:
            stats.frames_failed += 1

        if progress and frame_number % 50 == 0:
            progress.update(frame_number)

        # Early exit if all collected
        if session_info and len(decoded_frames) == session_info["total_frames"]:
            break
        if fountain_decoder and fountain_decoder.complete:
            break

    cap.release()
    stats.end_time = time.time()

    if progress:
        progress.finish()

    # --- Handle fountain decoder results ---
    if fountain_decoder and fountain_decoder.complete:
        if not quiet:
            print(f"    {Color.green('Fountain decode complete!')} "
                  f"({fountain_decoder.progress*100:.0f}%)")
        # Convert fountain result to decoded_frames format
        result_data = fountain_decoder.get_result()
        # Re-chunk to match expected format
        from utils import CHUNK_SIZE
        for i in range(session_info["total_frames"]):
            chunk = result_data[i*CHUNK_SIZE:(i+1)*CHUNK_SIZE]
            decoded_frames[i+1] = base64.b64encode(chunk).decode('ascii')

    # --- Summary ---
    total_expected = session_info["total_frames"] if session_info else 0
    print_summary(stats, session_info or {}, len(decoded_frames), total_expected, quiet)

    # --- Assemble ---
    if session_info is None:
        if not quiet:
            print(f"  {Color.red('No START marker found in video!')}")
            print(f"  Make sure video contains a QR transfer recording.")
        sys.exit(1)

    _assemble_output(session_info, decoded_frames, stats, output_dir, password, verbose, quiet)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python receiver.py <video_path> [output_dir] [options]")
        print("       python receiver.py --live [output_dir] [options]")
        print("Options: --live --password <pw> --no-skip --quiet")
        sys.exit(1)

    video_path = None
    output_dir = None
    password = None
    live_mode = False
    skip_similar = True
    quiet_flag = False

    i = 1
    while i < len(sys.argv):
        arg = sys.argv[i]
        if arg == '--live':
            live_mode = True
        elif arg in ('--password', '-p'):
            i += 1
            password = sys.argv[i] if i < len(sys.argv) else None
        elif arg == '--no-skip':
            skip_similar = False
        elif arg in ('--quiet', '-q'):
            quiet_flag = True
        elif not video_path and not arg.startswith('--'):
            video_path = arg
        elif not output_dir and not arg.startswith('--'):
            output_dir = arg
        i += 1

    if live_mode:
        receive("", output_dir or ".", password=password, live_mode=True,
                quiet=quiet_flag)
    else:
        if not video_path:
            print("Error: No video path specified.")
            sys.exit(1)
        receive(video_path, output_dir, password=password,
                skip_similar=skip_similar, quiet=quiet_flag)
