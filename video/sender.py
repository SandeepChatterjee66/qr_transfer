"""
Sender module: Converts a file into a QR code video.

Features:
- Parallel QR code generation (multiprocessing)
- FFmpeg GPU-accelerated encoding (VideoToolbox on macOS, NVENC on Linux/Windows)
- Adaptive resolution (detects screen size)
- Fullscreen player mode (plays QR video in loop on screen)
- Progress bars with ETA
- Audio sync markers (optional)
- Fountain codes for loss tolerance
- Reed-Solomon error correction
- CRC32 per-frame verification
- AES-256-GCM encryption
- Detailed statistics and timing
"""

import os
import sys
import time
import shutil
import subprocess
import platform
import tempfile
from multiprocessing import Pool, cpu_count
from concurrent.futures import ProcessPoolExecutor
from typing import Optional, List, Tuple

import numpy as np
import qrcode
import cv2
from PIL import Image

from utils import (
    compress_file,
    compute_hash,
    compute_md5,
    compute_crc32_hex,
    chunk_data,
    encrypt_data,
    encode_start_frame,
    encode_end_frame,
    encode_data_frame,
    encode_fountain_frame,
    generate_session_id,
    get_qr_position,
    generate_sync_audio,
    FountainEncoder,
    ReedSolomon,
    Color,
    ProgressBar,
    format_bytes,
    format_time,
    load_video_config,
    CHUNK_SIZE,
    FRAME_DURATION_MS,
    VIDEO_WIDTH,
    VIDEO_HEIGHT,
    QR_DISPLAY_SIZE,
    BG_COLOR,
    QUIET_ZONE,
    POSITIONS_PER_FRAME,
    ERROR_CORRECTION,
    FOUNTAIN_OVERHEAD,
)


# Map string error correction to qrcode constants
EC_LEVELS = {
    'L': qrcode.constants.ERROR_CORRECT_L,
    'M': qrcode.constants.ERROR_CORRECT_M,
    'Q': qrcode.constants.ERROR_CORRECT_Q,
    'H': qrcode.constants.ERROR_CORRECT_H,
}


def detect_screen_resolution() -> Tuple[int, int]:
    """Detect screen resolution for adaptive video sizing."""
    system = platform.system()
    try:
        if system == "Darwin":
            result = subprocess.run(
                ['system_profiler', 'SPDisplaysDataType'],
                capture_output=True, text=True, timeout=5
            )
            for line in result.stdout.split('\n'):
                if 'Resolution' in line:
                    parts = line.split(':')[1].strip().split(' x ')
                    if len(parts) >= 2:
                        w = int(parts[0].strip())
                        h = int(parts[1].split()[0].strip())
                        return (w, h)
        elif system == "Linux":
            result = subprocess.run(
                ['xrandr', '--current'],
                capture_output=True, text=True, timeout=5
            )
            for line in result.stdout.split('\n'):
                if '*' in line:
                    parts = line.split()[0].split('x')
                    return (int(parts[0]), int(parts[1]))
    except Exception:
        pass
    return (VIDEO_WIDTH, VIDEO_HEIGHT)


def detect_gpu_encoder() -> Optional[str]:
    """Detect available GPU encoder for FFmpeg."""
    system = platform.system()

    # Check if ffmpeg is available
    if not shutil.which('ffmpeg'):
        return None

    try:
        result = subprocess.run(
            ['ffmpeg', '-hide_banner', '-encoders'],
            capture_output=True, text=True, timeout=10
        )
        encoders = result.stdout

        if system == "Darwin" and 'h264_videotoolbox' in encoders:
            return 'h264_videotoolbox'
        if 'h264_nvenc' in encoders:
            return 'h264_nvenc'
        if 'h264_amf' in encoders:  # AMD
            return 'h264_amf'
        if 'h264_qsv' in encoders:  # Intel QuickSync
            return 'h264_qsv'
    except Exception:
        pass
    return None


def generate_qr_image(data: str, size: int = QR_DISPLAY_SIZE,
                      ec_level: str = ERROR_CORRECTION) -> np.ndarray:
    """Generate QR code image as numpy BGR array."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=EC_LEVELS[ec_level],
        box_size=10,
        border=4,
    )
    qr.add_data(data)
    qr.make(fit=True)

    img = qr.make_image(fill_color="black", back_color="white")
    img = img.convert("RGB")

    inner_size = size - 2 * QUIET_ZONE
    img = img.resize((inner_size, inner_size), Image.NEAREST)

    full_img = Image.new("RGB", (size, size), "white")
    full_img.paste(img, (QUIET_ZONE, QUIET_ZONE))

    arr = np.array(full_img)
    arr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    return arr


def _generate_qr_worker(args) -> Tuple[int, np.ndarray]:
    """Worker for parallel QR generation. Returns (index, qr_image)."""
    idx, payload, size, ec_level = args
    qr_img = generate_qr_image(payload, size, ec_level)
    return (idx, qr_img)


def generate_qr_parallel(payloads: List[str], size: int = QR_DISPLAY_SIZE,
                         ec_level: str = ERROR_CORRECTION,
                         num_workers: int = None,
                         quiet: bool = False) -> List[np.ndarray]:
    """Generate QR codes in parallel using multiprocessing."""
    if num_workers is None:
        num_workers = min(cpu_count(), 8)

    total = len(payloads)
    if not quiet:
        progress = ProgressBar(total, prefix="QR Gen")

    args = [(i, p, size, ec_level) for i, p in enumerate(payloads)]

    # For small batches, sequential is faster (no process spawn overhead)
    if total < 10:
        results = [None] * total
        for i, payload in enumerate(payloads):
            results[i] = generate_qr_image(payload, size, ec_level)
            if not quiet:
                progress.update(i + 1)
        if not quiet:
            progress.finish()
        return results

    results = [None] * total
    with ProcessPoolExecutor(max_workers=num_workers) as executor:
        futures = {executor.submit(_generate_qr_worker, a): a[0] for a in args}
        done_count = 0
        from concurrent.futures import as_completed
        for future in as_completed(futures):
            idx, qr_img = future.result()
            results[idx] = qr_img
            done_count += 1
            if not quiet and done_count % 10 == 0:
                progress.update(done_count)

    if not quiet:
        progress.finish()
    return results


def create_video_frame(qr_img: np.ndarray, position_index: int,
                       video_width: int = VIDEO_WIDTH,
                       video_height: int = VIDEO_HEIGHT) -> np.ndarray:
    """Create full video frame with QR at given position."""
    frame = np.zeros((video_height, video_width, 3), dtype=np.uint8)
    frame[:] = BG_COLOR

    qr_h, qr_w = qr_img.shape[:2]
    x, y = get_qr_position(position_index, video_width, video_height, max(qr_w, qr_h))
    frame[y:y + qr_h, x:x + qr_w] = qr_img
    return frame


def create_marker_frames(payload: str, video_width: int = VIDEO_WIDTH,
                         video_height: int = VIDEO_HEIGHT) -> List[np.ndarray]:
    """Create marker frames (START/END) shown 3x at center."""
    qr_img = generate_qr_image(payload)
    frames = []
    for _ in range(3):
        frame = create_video_frame(qr_img, 1, video_width, video_height)
        frames.append(frame)
    return frames


def encode_with_ffmpeg(frames_dir: str, output_path: str, fps: float,
                       gpu_encoder: Optional[str], video_width: int,
                       video_height: int, quiet: bool = False) -> bool:
    """
    Encode frames to video using FFmpeg with GPU acceleration.
    Returns True on success.
    """
    if not shutil.which('ffmpeg'):
        return False

    cmd = [
        'ffmpeg', '-y', '-hide_banner',
        '-framerate', str(fps),
        '-i', os.path.join(frames_dir, 'frame_%06d.png'),
        '-s', f'{video_width}x{video_height}',
    ]

    if gpu_encoder:
        cmd.extend(['-c:v', gpu_encoder, '-b:v', '5M'])
        if not quiet:
            print(f"    Using GPU encoder: {Color.green(gpu_encoder)}")
    else:
        cmd.extend(['-c:v', 'libx264', '-preset', 'fast', '-crf', '18'])

    cmd.extend(['-pix_fmt', 'yuv420p', output_path])

    if quiet:
        cmd.insert(2, '-loglevel')
        cmd.insert(3, 'error')

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        return result.returncode == 0
    except Exception:
        return False


def encode_with_opencv(frames: List[np.ndarray], output_path: str,
                       fps: float, video_width: int, video_height: int,
                       quiet: bool = False) -> bool:
    """Encode frames using OpenCV (fallback when FFmpeg unavailable)."""
    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
    writer = cv2.VideoWriter(output_path, fourcc, fps, (video_width, video_height))

    if not writer.isOpened():
        return False

    if not quiet:
        progress = ProgressBar(len(frames), prefix="Encode")

    for i, frame in enumerate(frames):
        writer.write(frame)
        if not quiet and i % 50 == 0:
            progress.update(i)

    writer.release()
    if not quiet:
        progress.finish()
    return True


def play_fullscreen(video_path: str, loop: bool = True, quiet: bool = False):
    """
    Play the QR video fullscreen in a loop using OpenCV.
    Press 'q' or ESC to stop.
    """
    if not quiet:
        print()
        print(f"  {Color.bold('FULLSCREEN PLAYER')}")
        print(f"  Playing: {video_path}")
        print(f"  Press {Color.yellow('Q')} or {Color.yellow('ESC')} to stop")
        print()

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        print(f"  {Color.red('Error:')} Could not open video")
        return

    fps = cap.get(cv2.CAP_PROP_FPS)
    delay = max(1, int(1000 / fps))

    cv2.namedWindow('QR Transfer', cv2.WINDOW_NORMAL)
    cv2.setWindowProperty('QR Transfer', cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)

    while True:
        ret, frame = cap.read()
        if not ret:
            if loop:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                continue
            else:
                break

        cv2.imshow('QR Transfer', frame)
        key = cv2.waitKey(delay) & 0xFF
        if key == ord('q') or key == 27:  # q or ESC
            break

    cap.release()
    cv2.destroyAllWindows()
    if not quiet:
        print(f"  {Color.dim('Player closed.')}")


def send(filepath: str, output_path: str = None, password: str = None,
         use_fountain: bool = False, use_rs: bool = False,
         fullscreen: bool = False, use_ffmpeg: bool = True,
         adaptive_res: bool = True, audio_sync: bool = False,
         verbose: bool = True, quiet: bool = False):
    """
    Convert a file to a QR code video.

    Args:
        filepath: Path to file to transfer
        output_path: Output video path
        password: Encryption password (optional)
        use_fountain: Use fountain codes for loss tolerance
        use_rs: Apply Reed-Solomon per chunk
        fullscreen: Play video fullscreen after generation
        use_ffmpeg: Try FFmpeg for GPU encoding
        adaptive_res: Auto-detect screen resolution
        audio_sync: Generate audio sync track
        verbose: Show details
        quiet: Minimal output
    """
    total_start = time.time()
    config = load_video_config()

    if not os.path.exists(filepath):
        print(f"{Color.red('Error:')} File not found: {filepath}")
        sys.exit(1)

    filename = os.path.basename(filepath)
    file_size = os.path.getsize(filepath)

    # Adaptive resolution
    video_width, video_height = VIDEO_WIDTH, VIDEO_HEIGHT
    if adaptive_res:
        detected_w, detected_h = detect_screen_resolution()
        if detected_w > 0 and detected_h > 0:
            video_width, video_height = detected_w, detected_h

    if output_path is None:
        name_without_ext = os.path.splitext(filename)[0]
        output_path = os.path.join(os.path.dirname(filepath) or '.', f"{name_without_ext}_qr.mp4")

    # --- Header ---
    if not quiet:
        print()
        print(f"  {Color.bold('═══════════════════════════════════════════════')}")
        print(f"  {Color.bold('  QR VIDEO SENDER')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════')}")
        print()
        print(f"  {Color.cyan('Input:')}")
        print(f"    File:       {Color.bold(filename)}")
        print(f"    Size:       {format_bytes(file_size)} ({file_size:,} bytes)")
        print(f"    Resolution: {video_width}x{video_height}")
        print()
        print(f"  {Color.cyan('Settings:')}")
        print(f"    Fountain codes:   {'Yes' if use_fountain else 'No'}")
        print(f"    Reed-Solomon:     {'Yes' if use_rs else 'No'}")
        print(f"    Encryption:       {'Yes (AES-256-GCM)' if password else 'No'}")
        print(f"    Audio sync:       {'Yes' if audio_sync else 'No'}")
        print(f"    GPU encoding:     {'Detect' if use_ffmpeg else 'Disabled'}")
        print()

    # --- Compress ---
    if not quiet:
        print(f"  {Color.cyan('Step 1: Compress')}")
    step_start = time.time()
    compressed = compress_file(filepath)
    compress_time = (time.time() - step_start) * 1000
    ratio = len(compressed) / max(file_size, 1) * 100

    if not quiet:
        print(f"    {format_bytes(file_size)} → {format_bytes(len(compressed))} ({ratio:.1f}%)")
        print(f"    Time: {format_time(compress_time)}")
        print()

    # --- Encrypt (optional) ---
    data_to_encode = compressed
    if password:
        if not quiet:
            print(f"  {Color.cyan('Step 1b: Encrypt')}")
        step_start = time.time()
        data_to_encode = encrypt_data(compressed, password)
        enc_time = (time.time() - step_start) * 1000
        if not quiet:
            print(f"    Encrypted: {format_bytes(len(data_to_encode))}")
            print(f"    Time: {format_time(enc_time)}")
            print()

    file_hash = compute_hash(data_to_encode)
    session_id = generate_session_id()

    # --- Chunk ---
    if not quiet:
        print(f"  {Color.cyan('Step 2: Chunk & Encode')}")

    chunks = chunk_data(data_to_encode, CHUNK_SIZE)
    total_data_frames = len(chunks)

    # Reed-Solomon
    rs = ReedSolomon() if use_rs else None
    if use_rs and rs and rs.available:
        if not quiet:
            print(f"    Reed-Solomon: {Color.green('enabled')} (corrects up to 8 byte errors/chunk)")
        rs_chunks = []
        for chunk in chunks:
            rs_chunks.append(rs.encode(chunk))
        chunks = rs_chunks
    elif use_rs:
        if not quiet:
            print(f"    Reed-Solomon: {Color.yellow('unavailable')} (install reedsolo package)")

    if not quiet:
        print(f"    Data chunks: {total_data_frames}")
        print(f"    Chunk size:  {CHUNK_SIZE} bytes")
        print()

    # --- Generate Payloads ---
    if not quiet:
        print(f"  {Color.cyan('Step 3: Generate QR Payloads')}")

    step_start = time.time()
    payloads = []

    if use_fountain:
        # Fountain mode: generate extra coded blocks
        fountain_count = int(total_data_frames * FOUNTAIN_OVERHEAD)
        encoder = FountainEncoder(chunks, CHUNK_SIZE)
        blocks = encoder.generate_blocks(fountain_count)

        for block in blocks:
            payload = encode_fountain_frame(block.block_id, total_data_frames, block)
            payloads.append(payload)

        if not quiet:
            print(f"    Mode: {Color.green('Fountain codes')}")
            print(f"    Source blocks: {total_data_frames}")
            print(f"    Coded blocks:  {fountain_count} ({FOUNTAIN_OVERHEAD:.1f}x overhead)")
    else:
        # Standard mode: one payload per chunk
        for i, chunk in enumerate(chunks, start=1):
            payload = encode_data_frame(i, total_data_frames, chunk, include_crc=True)
            payloads.append(payload)

        if not quiet:
            print(f"    Mode: Standard (sequential)")
            print(f"    Frames: {total_data_frames}")

    payload_time = (time.time() - step_start) * 1000
    if not quiet:
        print(f"    Time: {format_time(payload_time)}")
        print()

    # --- Generate QR Images (Parallel) ---
    if not quiet:
        print(f"  {Color.cyan('Step 4: Generate QR Images (parallel)')}")
        print(f"    Workers: {min(cpu_count(), 8)}")

    step_start = time.time()
    qr_images = generate_qr_parallel(payloads, QR_DISPLAY_SIZE, ERROR_CORRECTION, quiet=quiet)
    qr_time = (time.time() - step_start) * 1000

    if not quiet:
        print(f"    Generated: {len(qr_images)} QR codes")
        print(f"    Time: {format_time(qr_time)}")
        if qr_time > 0:
            rate = len(qr_images) / (qr_time / 1000)
            print(f"    Rate: {rate:.0f} QR/second")
        print()

    # --- Assemble Video Frames ---
    if not quiet:
        print(f"  {Color.cyan('Step 5: Assemble video frames')}")

    step_start = time.time()
    start_payload = encode_start_frame(session_id, total_data_frames, file_hash, filename,
                                       use_fountain=use_fountain, num_source_blocks=total_data_frames,
                                       use_rs=(use_rs and rs and rs.available))
    end_payload = encode_end_frame(session_id)

    all_frames = []

    # START marker
    all_frames.extend(create_marker_frames(start_payload, video_width, video_height))

    # Data frames at 3 positions each
    if not quiet:
        progress = ProgressBar(len(qr_images), prefix="Frames")

    for i, qr_img in enumerate(qr_images):
        for pos_idx in range(POSITIONS_PER_FRAME):
            frame = create_video_frame(qr_img, pos_idx, video_width, video_height)
            all_frames.append(frame)
        if not quiet and i % 20 == 0:
            progress.update(i)

    if not quiet:
        progress.finish()

    # END marker
    all_frames.extend(create_marker_frames(end_payload, video_width, video_height))

    assemble_time = (time.time() - step_start) * 1000
    fps = 1000.0 / FRAME_DURATION_MS
    duration = len(all_frames) / fps

    if not quiet:
        print(f"    Total frames: {len(all_frames)}")
        print(f"    FPS: {fps:.0f}")
        print(f"    Duration: {duration:.1f}s")
        print(f"    Time: {format_time(assemble_time)}")
        print()

    # --- Encode Video ---
    if not quiet:
        print(f"  {Color.cyan('Step 6: Encode video')}")

    step_start = time.time()
    gpu_encoder = detect_gpu_encoder() if use_ffmpeg else None
    used_ffmpeg = False

    if gpu_encoder and use_ffmpeg:
        # Write frames to temp dir for FFmpeg
        if not quiet:
            print(f"    Encoder: {Color.green(gpu_encoder)} (GPU)")
            print(f"    Writing frames to temp directory...")

        tmpdir = tempfile.mkdtemp(prefix='qr_transfer_')
        try:
            frame_progress = ProgressBar(len(all_frames), prefix="Write") if not quiet else None
            for i, frame in enumerate(all_frames):
                cv2.imwrite(os.path.join(tmpdir, f'frame_{i:06d}.png'), frame)
                if frame_progress and i % 50 == 0:
                    frame_progress.update(i)
            if frame_progress:
                frame_progress.finish()

            used_ffmpeg = encode_with_ffmpeg(tmpdir, output_path, fps, gpu_encoder,
                                            video_width, video_height, quiet)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    if not used_ffmpeg:
        if not quiet and gpu_encoder:
            print(f"    {Color.yellow('FFmpeg failed, falling back to OpenCV')}")
        elif not quiet:
            print(f"    Encoder: OpenCV (mp4v)")

        success = encode_with_opencv(all_frames, output_path, fps, video_width, video_height, quiet)
        if not success:
            print(f"  {Color.red('Error:')} Could not write video file")
            sys.exit(1)

    encode_time = (time.time() - step_start) * 1000
    output_size = os.path.getsize(output_path)

    if not quiet:
        print(f"    Output: {Color.green(output_path)}")
        print(f"    Size: {format_bytes(output_size)}")
        print(f"    Time: {format_time(encode_time)}")
        print()

    # --- Summary ---
    total_time = time.time() - total_start

    if not quiet:
        print(f"  {Color.bold('═══════════════════════════════════════════════')}")
        print(f"  {Color.bold('  ENCODING COMPLETE')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════')}")
        print()
        print(f"    Session:     {session_id}")
        print(f"    File:        {filename} ({format_bytes(file_size)})")
        print(f"    Video:       {os.path.basename(output_path)} ({format_bytes(output_size)})")
        print(f"    Duration:    {duration:.1f}s at {fps:.0f} FPS")
        print(f"    Total time:  {format_time(total_time * 1000)}")
        print()
        print(f"    {Color.cyan('Timing Breakdown:')}")
        print(f"      Compress:    {format_time(compress_time)}")
        print(f"      QR Generate: {format_time(qr_time)}")
        print(f"      Assemble:    {format_time(assemble_time)}")
        print(f"      Encode:      {format_time(encode_time)}")
        print()
        print(f"    {Color.cyan('QR Stats:')}")
        print(f"      Chunks:     {total_data_frames}")
        print(f"      Positions:  {POSITIONS_PER_FRAME} per frame (glare avoidance)")
        if use_fountain:
            print(f"      Fountain:   {int(total_data_frames * FOUNTAIN_OVERHEAD)} coded blocks")
        print()
        print(f"  {Color.cyan('Next Steps:')}")
        print(f"    1. Play this video on your screen (fullscreen recommended)")
        print(f"    2. Record the screen with your phone camera")
        print(f"    3. Transfer the recording to the target computer")
        print(f"    4. Run: python qr_transfer.py R <recording.mp4>")
        print()

    # --- Fullscreen Player ---
    if fullscreen:
        play_fullscreen(output_path, loop=True, quiet=quiet)

    return output_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python sender.py <filepath> [output] [options]")
        print("Options: --fountain --rs --fullscreen --encrypt <pw> --no-ffmpeg --quiet")
        sys.exit(1)

    filepath = sys.argv[1]
    output_path = None
    password = None
    use_fountain = False
    use_rs = False
    fullscreen = False
    use_ffmpeg_flag = True
    quiet_flag = False

    i = 2
    while i < len(sys.argv):
        arg = sys.argv[i]
        if arg == '--fountain':
            use_fountain = True
        elif arg == '--rs':
            use_rs = True
        elif arg == '--fullscreen':
            fullscreen = True
        elif arg in ('--encrypt', '-p'):
            i += 1
            password = sys.argv[i] if i < len(sys.argv) else None
        elif arg == '--no-ffmpeg':
            use_ffmpeg_flag = False
        elif arg in ('--quiet', '-q'):
            quiet_flag = True
        elif not output_path:
            output_path = arg
        i += 1

    send(filepath, output_path, password=password, use_fountain=use_fountain,
         use_rs=use_rs, fullscreen=fullscreen, use_ffmpeg=use_ffmpeg_flag,
         quiet=quiet_flag)
