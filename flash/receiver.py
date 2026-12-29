"""
Screen Flash Receiver v2: Webcam/video → detect grid → classify → decode.
Uses calibration frame for auto color adaptation.
"""
import os, sys, time
import numpy as np
try:
    import cv2
except ImportError:
    print("pip install opencv-python"); sys.exit(1)

from utils import (
    decompress_data, unframe_data, cells_to_bytes,
    detect_corners, warp_perspective, read_grid,
    is_calibration_frame, is_end_frame,
    ColorCalibrator,
    GRID_PRESETS, DEFAULT_GRID, DEFAULT_FPS,
    C, fmt_bytes, fmt_time,
)


def receive(input_source=None, output_dir=None, grid=DEFAULT_GRID,
            live=False, duration=60.0, quiet=False):
    if output_dir is None: output_dir = '.'
    os.makedirs(output_dir, exist_ok=True)
    cols, rows = GRID_PRESETS.get(grid, GRID_PRESETS[DEFAULT_GRID])
    cells = cols * rows
    calibrator = ColorCalibrator()

    if not quiet:
        print()
        print(f"  {C.bold('═══════════════════════════════════════════')}")
        print(f"  {C.bold('  SCREEN FLASH RECEIVER v2')}")
        print(f"  {C.bold('═══════════════════════════════════════════')}")
        print()
        print(f"  Grid: {cols}×{rows}, Mode: {'Live' if live or not input_source else 'Video'}")
        print()

    # Open source
    if live or input_source is None:
        cap = cv2.VideoCapture(0)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        if not quiet: print(f"  {C.cyan('Webcam open.')} Point at sender screen. Q to stop.")
    else:
        if not os.path.exists(input_source):
            print(f"  {C.red('Not found:')} {input_source}"); sys.exit(1)
        cap = cv2.VideoCapture(input_source)
        if not quiet: print(f"  Input: {input_source}")

    if not cap.isOpened():
        print(f"  {C.red('Cannot open source.')}"); sys.exit(1)

    # State: CALIBRATE → SKIP_CAL → COLLECT → DONE
    state = "CALIBRATE"
    cal_skip_remaining = 0
    all_data = []
    frame_n = 0
    last_corners = None
    max_f = int(duration * 30) if live else int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 999999)

    if not quiet: print(f"  {C.cyan('Scanning...')}")

    while frame_n < max_f:
        ret, frame = cap.read()
        if not ret: break
        frame_n += 1

        # Detect corners (for webcam/angled recordings)
        if live and (frame_n <= 10 or frame_n % 30 == 0):
            corners = detect_corners(frame)
            if corners is not None:
                last_corners = corners

        # Warp or use raw
        if last_corners is not None:
            warped = warp_perspective(frame, last_corners, tw=cols*32, th=rows*32)
        else:
            warped = frame

        # Read colors
        colors = read_grid(warped, cols, rows, calibrator)

        # State machine
        if state == "CALIBRATE":
            if is_calibration_frame(colors, cols, rows):
                calibrator.calibrate(warped, cols, rows)
                state = "SKIP_CAL"
                cal_skip_remaining = 2  # Skip remaining calibration frames
                if not quiet: print(f"    {C.green('Calibrated')} at frame {frame_n}")
            elif frame_n > 30:
                state = "COLLECT"
                if not quiet: print(f"    {C.yellow('No cal frame, using defaults')}")

        elif state == "SKIP_CAL":
            cal_skip_remaining -= 1
            if cal_skip_remaining <= 0:
                state = "COLLECT"

        elif state == "COLLECT":
            if is_end_frame(colors, cols, rows):
                if not quiet: print(f"    {C.green('END')} at frame {frame_n}")
                break
            else:
                all_data.extend(colors)
        # Live preview
        if live:
            disp = frame.copy()
            txt = f"{state} | Data: {len(all_data)//cells} frames"
            cv2.putText(disp, txt, (10,30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0,255,0), 2)
            cv2.imshow('Flash Receiver', disp)
            if cv2.waitKey(1) & 0xFF in (ord('q'), 27): break

    cap.release()
    if live: cv2.destroyAllWindows()

    if not quiet:
        print(f"    Frames scanned: {frame_n}")
        print(f"    Data collected: {len(all_data)//cells} grid-frames ({len(all_data)} digits)")
        print()

    if not all_data:
        print(f"  {C.red('No data captured.')}"); sys.exit(1)

    # --- Use first pass only (discard duplicated loop data) ---
    # The framed data produces N cells. Sender pads to multiple of cells_per_frame.
    # With loops, we get N*loops cells. Just use the first (total/loops) cells.
    # Since we can't know exact pass length, rely on unframe_data which reads
    # the length header and ignores trailing data.
    
    # Decode
    if not quiet: print(f"  {C.cyan('Decode:')}")
    raw = cells_to_bytes(all_data)
    if not quiet: print(f"    Raw bytes: {fmt_bytes(len(raw))}")

    data, valid, orig_filename = unframe_data(raw)
    if not quiet:
        status = C.green('MD5 OK') if valid else C.red('MD5 FAILED')
        print(f"    Verify: {status}")

    if not valid:
        print(f"  {C.red('Error: Data integrity check failed. File is corrupt.')}")
        print(f"  Try: closer webcam, slower FPS, better lighting, or smaller grid.")
        sys.exit(1)

    try:
        original = decompress_data(data)
    except Exception as e:
        print(f"  {C.red(f'Decompress failed: {e}')}")
        print(f"  Try: closer webcam, slower FPS, better lighting.")
        sys.exit(1)

    if not quiet: print(f"    Recovered: {fmt_bytes(len(original))}")

    # Write
    out_name = orig_filename if orig_filename else "flash_received.bin"
    out_name = os.path.basename(out_name)  # Security: prevent path traversal
    out_path = os.path.join(output_dir, out_name)
    if os.path.exists(out_path):
        base, ext = os.path.splitext(out_name)
        c = 1
        while os.path.exists(out_path):
            out_path = os.path.join(output_dir, f"{base}_{c}{ext}"); c+=1

    with open(out_path, 'wb') as f: f.write(original)

    if not quiet:
        print()
        print(f"  {C.bold('DONE')}")
        print(f"    Output: {C.green(out_path)} ({fmt_bytes(len(original))})")
        print(f"    Valid:  {'Yes' if valid else 'No (check data)'}")
        print()

    return out_path


if __name__ == "__main__":
    if len(sys.argv) < 2 and '--live' not in sys.argv:
        print("Usage: python receiver.py <video> [--grid medium] [-o dir] [-q]")
        print("       python receiver.py --live [--grid medium] [-d 60]")
        sys.exit(1)
    inp=None; out=None; g=DEFAULT_GRID; lv=False; dur=60.0; q=False
    i=1
    while i < len(sys.argv):
        a=sys.argv[i]
        if a=='--live': lv=True
        elif a=='--grid': i+=1; g=sys.argv[i]
        elif a in('-o','--output'): i+=1; out=sys.argv[i]
        elif a in('-d','--duration'): i+=1; dur=float(sys.argv[i])
        elif a in('-q','--quiet'): q=True
        elif not inp and not a.startswith('-'): inp=a
        i+=1
    receive(input_source=inp, output_dir=out, grid=g, live=lv, duration=dur, quiet=q)
