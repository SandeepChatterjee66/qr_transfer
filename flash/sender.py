"""
Screen Flash Sender v2: File → color grid with calibration frame.
"""
import os, sys, time
import numpy as np
try:
    import cv2
except ImportError:
    print("pip install opencv-python"); sys.exit(1)

from utils import (
    compress_data, frame_data, bytes_to_cells,
    create_data_frame, create_calibration_frame, create_end_frame,
    GRID_PRESETS, DEFAULT_GRID, DEFAULT_FPS, NUM_COLORS,
    C, fmt_bytes, fmt_time, GRID_LINE_WIDTH,
)

SAMPLE_RATE = 44100

def write_video(path, frames, fps, w, h):
    # Use FFV1 (lossless) to avoid color compression artifacts
    # Falls back to mp4v if FFV1 not available
    for codec_str in ['FFV1', 'HFYU', 'mp4v']:
        fourcc = cv2.VideoWriter_fourcc(*codec_str)
        ext = '.avi' if codec_str in ('FFV1', 'HFYU') else '.mp4'
        actual_path = path.rsplit('.', 1)[0] + ext if codec_str != 'mp4v' else path
        wr = cv2.VideoWriter(actual_path, fourcc, fps, (w, h))
        if wr.isOpened():
            for f in frames: wr.write(f)
            wr.release()
            # Update path to actual extension used
            if actual_path != path:
                import shutil
                shutil.move(actual_path, path)
            return
        wr.release()
    # Last resort: raw frames as PNG sequence would go here
    raise RuntimeError("No working video codec found")

def play_fullscreen(path, loop=True):
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 10
    delay = max(1, int(1000/fps))
    cv2.namedWindow('Flash', cv2.WINDOW_NORMAL)
    cv2.setWindowProperty('Flash', cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
    while True:
        ret, f = cap.read()
        if not ret:
            if loop: cap.set(cv2.CAP_PROP_POS_FRAMES, 0); continue
            else: break
        cv2.imshow('Flash', f)
        if cv2.waitKey(delay) & 0xFF in (ord('q'), 27): break
    cap.release(); cv2.destroyAllWindows()

def send(filepath, output_path=None, grid=DEFAULT_GRID, fps=DEFAULT_FPS,
         loops=2, play=False, width=1920, height=1080, quiet=False):
    if not os.path.exists(filepath):
        print(f"  {C.red('Error:')} Not found: {filepath}"); sys.exit(1)

    if os.path.getsize(filepath) == 0:
        print(f"  {C.red('Error:')} File is empty (0 bytes)"); sys.exit(1)

    filename = os.path.basename(filepath)
    file_size = os.path.getsize(filepath)
    cols, rows = GRID_PRESETS.get(grid, GRID_PRESETS[DEFAULT_GRID])
    cells = cols * rows
    # 3 bits per cell, 8 cells = 3 bytes
    bytes_per_frame = cells * 3 // 8
    data_rate = bytes_per_frame * fps

    if output_path is None:
        output_path = os.path.join(os.path.dirname(filepath) or '.',
                                   f"{os.path.splitext(filename)[0]}_flash.mp4")

    if not quiet:
        print()
        print(f"  {C.bold('═══════════════════════════════════════════')}")
        print(f"  {C.bold('  SCREEN FLASH SENDER v2')}")
        print(f"  {C.bold('═══════════════════════════════════════════')}")
        print()
        print(f"  {C.cyan('Input:')}")
        print(f"    File:  {C.bold(filename)} ({fmt_bytes(file_size)})")
        print(f"    Grid:  {cols}×{rows} = {cells} cells")
        print(f"    FPS:   {fps}, Loops: {loops}")
        print(f"    Rate:  ~{fmt_bytes(data_rate)}/sec")
        print()

    # Compress
    if not quiet: print(f"  {C.cyan('Compress:')}")
    with open(filepath, 'rb') as f: raw = f.read()
    compressed = compress_data(raw)
    if not quiet:
        print(f"    {fmt_bytes(len(raw))} → {fmt_bytes(len(compressed))} ({len(compressed)/max(len(raw),1)*100:.0f}%)")
        print()

    # Frame
    framed = frame_data(compressed, filename=filename)

    # Base-8 (3 bits per cell)
    digits = bytes_to_cells(framed)
    pad = (-len(digits)) % cells
    digits.extend([0] * pad)
    num_data_frames = len(digits) // cells

    total_video_frames = 3 + num_data_frames * loops + 1  # 3 calib + data*loops + 1 end
    duration = total_video_frames / fps

    if not quiet:
        print(f"  {C.cyan('Encoding:')}")
        print(f"    Data frames: {num_data_frames} × {loops} loops")
        print(f"    Total:       {total_video_frames} frames, {duration:.1f}s")
        print()

    # Generate frames
    frames = []
    # 3 calibration frames (held for receiver to detect and adapt)
    cal = create_calibration_frame(cols, rows, width, height)
    for _ in range(3): frames.append(cal)

    # Data frames × loops
    for _ in range(loops):
        for fi in range(num_data_frames):
            chunk = digits[fi*cells:(fi+1)*cells]
            frames.append(create_data_frame(chunk, cols, rows, width, height))

    # End frame
    frames.append(create_end_frame(cols, rows, width, height))

    # Write video
    if not quiet: print(f"  {C.cyan('Write:')}")
    write_video(output_path, frames, fps, width, height)
    if not quiet:
        print(f"    {C.green(output_path)} ({fmt_bytes(os.path.getsize(output_path))})")
        print()
        print(f"  {C.bold('DONE')} — play fullscreen, point receiver webcam at screen.")
        print()

    if play: play_fullscreen(output_path)
    return output_path

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python sender.py <file> [--grid medium] [--fps 10] [--loops 2] [--play] [-q]")
        sys.exit(1)
    fp = sys.argv[1]; g=DEFAULT_GRID; f=DEFAULT_FPS; lp=2; out=None; pl=False; q=False
    i=2
    while i < len(sys.argv):
        a=sys.argv[i]
        if a=='--grid': i+=1; g=sys.argv[i]
        elif a=='--fps': i+=1; f=int(sys.argv[i])
        elif a in('-l','--loops'): i+=1; lp=int(sys.argv[i])
        elif a in('-o','--output'): i+=1; out=sys.argv[i]
        elif a=='--play': pl=True
        elif a in('-q','--quiet'): q=True
        i+=1
    send(fp, output_path=out, grid=g, fps=f, loops=lp, play=pl, quiet=q)
