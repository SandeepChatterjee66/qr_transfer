#!/usr/bin/env python3
"""
Screen Flash Transfer v2 — File transfer via colored grid + webcam.

Usage:
    python flash_transfer.py S <file> [--grid medium] [--fps 10] [--loops 2] [--play]
    python flash_transfer.py R <video> [--grid medium]
    python flash_transfer.py R --live [--grid medium] [-d 60]
    python flash_transfer.py                          Interactive menu
"""
import sys, os
from utils import C, fmt_bytes, GRID_PRESETS, DEFAULT_GRID, DEFAULT_FPS
from sender import send, play_fullscreen
from receiver import receive

def print_help():
    print()
    print(f"  {C.bold('SCREEN FLASH TRANSFER v2')}")
    print()
    print(f"  {C.bold('SEND:')}")
    print(f"    python flash_transfer.py S <file> [--grid small|medium|large]")
    print(f"      --fps N    Frame rate (default 10)")
    print(f"      --loops N  Repeat data (default 2)")
    print(f"      --play     Play fullscreen after generating")
    print()
    print(f"  {C.bold('RECEIVE:')}")
    print(f"    python flash_transfer.py R <video.mp4> [--grid medium]")
    print(f"    python flash_transfer.py R --live [-d 60] [--grid medium]")
    print()
    print(f"  {C.bold('GRIDS:')}")
    for name, (c, r) in GRID_PRESETS.items():
        cells = c * r
        rate = cells * 3 // 8 * DEFAULT_FPS  # 3 bits per cell, as in sender.py
        print(f"    {name:8s}: {c}×{r} = {cells} cells → ~{fmt_bytes(rate)}/sec")
    print()
    print(f"  {C.bold('FEATURES:')}")
    print(f"    • Calibration frame for auto color adaptation")
    print(f"    • Black grid lines prevent adjacent-color merge")
    print(f"    • Corner markers for perspective correction")
    print(f"    • HSV color classification (robust to lighting)")
    print(f"    • zstd compression + MD5 verification")
    print()

def menu():
    print()
    print(f"  {C.bold(C.cyan('SCREEN FLASH TRANSFER v2'))}")
    print()
    print(f"    {C.green('[1]')} Send (file → screen flash)")
    print(f"    {C.green('[2]')} Receive from video")
    print(f"    {C.green('[3]')} Receive live (webcam)")
    print(f"    {C.green('[4]')} Help")
    print(f"    {C.green('[5]')} Exit")
    print()
    ch = input(f"  {C.cyan('Choose:')} ").strip()
    if ch == '1':
        fp = input("  File: ").strip().strip("'\"")
        if fp and os.path.exists(fp):
            g = input(f"  Grid [small/medium/large] ({DEFAULT_GRID}): ").strip() or DEFAULT_GRID
            send(fp, grid=g, play=True)
        else: print(f"  {C.red('Not found.')}")
    elif ch == '2':
        v = input("  Video path: ").strip().strip("'\"")
        if v and os.path.exists(v):
            g = input(f"  Grid ({DEFAULT_GRID}): ").strip() or DEFAULT_GRID
            receive(input_source=v, grid=g)
        else: print(f"  {C.red('Not found.')}")
    elif ch == '3':
        g = input(f"  Grid ({DEFAULT_GRID}): ").strip() or DEFAULT_GRID
        receive(live=True, grid=g)
    elif ch == '4': print_help()

def main():
    if len(sys.argv) == 1: menu(); return
    a = {'mode':None,'file':None,'output':None,'grid':DEFAULT_GRID,
         'fps':DEFAULT_FPS,'loops':2,'play':False,'live':False,'duration':60.0,'quiet':False,'help':False}
    i=1
    while i < len(sys.argv):
        arg=sys.argv[i]
        if arg in('-h','--help'): a['help']=True
        elif arg in('-q','--quiet'): a['quiet']=True
        elif arg=='--play': a['play']=True
        elif arg=='--live': a['live']=True
        elif arg=='--grid': i+=1; a['grid']=sys.argv[i]
        elif arg=='--fps': i+=1; a['fps']=int(sys.argv[i])
        elif arg in('-l','--loops'): i+=1; a['loops']=int(sys.argv[i])
        elif arg in('-d','--duration'): i+=1; a['duration']=float(sys.argv[i])
        elif arg in('-o','--output'): i+=1; a['output']=sys.argv[i]
        elif arg.upper() in('S','R') and not a['mode']: a['mode']=arg.upper()
        elif not a['file'] and not arg.startswith('-'): a['file']=arg
        i+=1

    if a['help']: print_help(); return
    if a['mode']=='S':
        if not a['file']: print(f"  {C.red('No file.')}"); sys.exit(1)
        send(a['file'], output_path=a['output'], grid=a['grid'], fps=a['fps'],
             loops=a['loops'], play=a['play'], quiet=a['quiet'])
    elif a['mode']=='R':
        receive(input_source=a['file'], output_dir=a['output'], grid=a['grid'],
                live=a['live'], duration=a['duration'], quiet=a['quiet'])
    else:
        if a['file']:
            ext = os.path.splitext(a['file'])[1].lower()
            if ext in('.mp4','.avi','.mov','.mkv'):
                receive(input_source=a['file'], grid=a['grid'], quiet=a['quiet'])
            else:
                send(a['file'], grid=a['grid'], fps=a['fps'], play=a['play'], quiet=a['quiet'])
        else: menu()

if __name__ == "__main__":
    main()
