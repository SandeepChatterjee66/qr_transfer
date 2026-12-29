#!/usr/bin/env python3
"""
Audio Transfer — File transfer through sound.

Modes:
  --fast (default): OFDM ~3.8 KB/s, 1MB in ~5 min (close range, quiet room)
  --reliable: MFSK ~100 B/s, works at distance, very noisy environments

Usage:
    python audio_transfer.py S <file> [--fast|--reliable] [options]
    python audio_transfer.py R [wav] [--fast|--reliable] [options]
    python audio_transfer.py R --live [options]
    python audio_transfer.py                    Interactive menu
"""

import sys
import os

from utils import Color, fmt_bytes, MODE_FAST, MODE_RELIABLE, OFDM_BYTES_PER_SEC, MFSK_BYTES_PER_SEC
from sender import send
from receiver import receive


def print_banner():
    print()
    print(f"  {Color.bold(Color.cyan('╔═════════════════════════════════════════════════╗'))}")
    print(f"  {Color.bold(Color.cyan('║        AUDIO TRANSFER                           ║'))}")
    print(f"  {Color.bold(Color.cyan('║   File Transfer Through Sound                   ║'))}")
    print(f"  {Color.bold(Color.cyan('╚═════════════════════════════════════════════════╝'))}")
    print()


def print_help():
    print_banner()
    print(f"  {Color.bold('MODES:')}")
    print(f"    {Color.green('--fast')}     OFDM ~3.8 KB/s (default) — close range, quiet room")
    print(f"    {Color.green('--reliable')} MFSK ~100 B/s — noisy environments, long range")
    print()
    print(f"  {Color.bold('SEND:')}")
    print(f"    python audio_transfer.py S <file> [--fast|--reliable]")
    print(f"    {Color.cyan('--loops N')}    Repeat data N times (reliable: default 3)")
    print(f"    {Color.cyan('--play')}       Play through speakers after generating")
    print(f"    {Color.cyan('-o <path>')}    Output WAV path")
    print()
    print(f"  {Color.bold('RECEIVE:')}")
    print(f"    python audio_transfer.py R <recording.wav> [--fast|--reliable]")
    print(f"    python audio_transfer.py R --live [-d 60]")
    print(f"    {Color.cyan('--live')}       Record from microphone")
    print(f"    {Color.cyan('-d <secs>')}    Recording duration (default 60)")
    print(f"    {Color.cyan('-o <dir>')}     Output directory")
    print()
    print(f"  {Color.bold('SPEED COMPARISON:')}")
    print(f"    ┌──────────┬──────────┬───────────┬─────────────────────┐")
    print(f"    │ Mode     │ Rate     │ 10KB file │ 1MB file            │")
    print(f"    ├──────────┼──────────┼───────────┼─────────────────────┤")
    print(f"    │ fast     │ ~3.8 KB/s│ ~3 sec    │ ~5 min              │")
    print(f"    │ reliable │ ~100 B/s │ ~100 sec  │ ~3 h per loop       │")
    print(f"    └──────────┴──────────┴───────────┴─────────────────────┘")
    print()
    print(f"  {Color.bold('TIPS:')}")
    print(f"    • Fast mode: speaker 0.5-1m from mic, quiet room, 60-80% volume")
    print(f"    • Reliable mode: works at 2-5m, tolerates background noise")
    print(f"    • Use --loops 5+ in noisy environments")
    print()


def interactive_menu():
    print_banner()
    print(f"  {Color.dim(f'Fast: ~{int(OFDM_BYTES_PER_SEC)} B/s | Reliable: ~{int(MFSK_BYTES_PER_SEC)} B/s')}")
    print()
    print(f"  {Color.bold('What would you like to do?')}")
    print()
    print(f"    {Color.green('[1]')} Send (fast)       — encode file, OFDM")
    print(f"    {Color.green('[2]')} Send (reliable)   — encode file, MFSK")
    print(f"    {Color.green('[3]')} Receive from WAV  — decode recording")
    print(f"    {Color.green('[4]')} Receive live      — listen via microphone")
    print(f"    {Color.green('[5]')} Help")
    print(f"    {Color.green('[6]')} Exit")
    print()
    choice = input(f"  {Color.cyan('Choose [1-6]:')} ").strip()

    if choice == '1': _interactive_send(MODE_FAST)
    elif choice == '2': _interactive_send(MODE_RELIABLE)
    elif choice == '3': _interactive_receive_wav()
    elif choice == '4': _interactive_receive_live()
    elif choice == '5': print_help()
    elif choice == '6': print(f"  {Color.dim('Bye!')}")
    else: print(f"  {Color.red('Invalid.')}")


def _interactive_send(mode):
    print()
    print(f"  File to encode:")
    fp = input("  > ").strip().strip("'\"")
    if not fp or not os.path.exists(fp):
        print(f"  {Color.red('Not found.')}"); return
    size = os.path.getsize(fp)
    rate = OFDM_BYTES_PER_SEC if mode == MODE_FAST else MFSK_BYTES_PER_SEC
    est_sec = size * 0.6 / rate  # rough estimate with compression
    print(f"  {Color.green('✓')} {os.path.basename(fp)} ({fmt_bytes(size)})")
    print(f"  {Color.dim(f'Estimated audio: ~{est_sec:.0f}s')}")
    print()
    print(f"  Loops? {Color.dim('[Enter=1 for fast, 3 for reliable]')}")
    lps = input("  > ").strip()
    lps = int(lps) if lps.isdigit() else (1 if mode == MODE_FAST else 3)
    print(f"  Play after? {Color.dim('[y/N]')}")
    play = input("  > ").strip().lower() in ('y', 'yes')
    print()
    send(fp, mode=mode, loops=lps, play=play)


def _interactive_receive_wav():
    print()
    print(f"  WAV file path:")
    wav = input("  > ").strip().strip("'\"")
    if not wav or not os.path.exists(wav):
        print(f"  {Color.red('Not found.')}"); return
    print(f"  Mode? {Color.dim('[fast/reliable, Enter=fast]')}")
    m = input("  > ").strip().lower()
    mode = MODE_RELIABLE if m == 'reliable' else MODE_FAST
    print()
    receive(input_source=wav, mode=mode)


def _interactive_receive_live():
    print()
    print(f"  {Color.bold('── RECEIVE (live microphone) ──')}")
    print()
    print(f"  {Color.cyan('How it works:')}")
    print(f"    The microphone will open and {Color.bold('wait for the sender to start')}.")
    print(f"    Once it hears the start chirp, it begins recording automatically.")
    print(f"    Start the sender on the other computer whenever ready:")
    print(f"      python audio_transfer.py S <file> --play")
    print()
    print(f"  Max recording duration after chirp (seconds)? {Color.dim('[Enter=120]')}")
    d = input("  > ").strip()
    dur = float(d) if d else 120.0

    print(f"  Mode? {Color.dim('[fast/reliable, Enter=fast]')}")
    m = input("  > ").strip().lower()
    mode = MODE_RELIABLE if m == 'reliable' else MODE_FAST
    print()
    receive(mode=mode, duration=dur, live=True)


def parse_args():
    a = {'mode_cmd': None, 'file': None, 'output': None, 'audio_mode': MODE_FAST,
         'loops': 1, 'play': False, 'live': False, 'duration': 60.0,
         'quiet': False, 'help': False}
    i = 1
    while i < len(sys.argv):
        arg = sys.argv[i]
        if arg in ('-h', '--help'): a['help'] = True
        elif arg in ('-q', '--quiet'): a['quiet'] = True
        elif arg == '--fast': a['audio_mode'] = MODE_FAST
        elif arg == '--reliable': a['audio_mode'] = MODE_RELIABLE
        elif arg == '--play': a['play'] = True
        elif arg == '--live': a['live'] = True
        elif arg in ('-l', '--loops'): i+=1; a['loops'] = int(sys.argv[i])
        elif arg in ('-d', '--duration'): i+=1; a['duration'] = float(sys.argv[i])
        elif arg in ('-o', '--output'): i+=1; a['output'] = sys.argv[i]
        elif arg.upper() in ('S', 'R', 'SEND', 'RECEIVE') and not a['mode_cmd']:
            a['mode_cmd'] = arg.upper()[0]
        elif not a['file'] and not arg.startswith('-'):
            a['file'] = arg
        i += 1
    return a


def main():
    if len(sys.argv) == 1:
        interactive_menu(); return

    a = parse_args()
    if a['help']: print_help(); return

    if a['mode_cmd'] == 'S':
        if not a['file']:
            print(f"  {Color.red('No file.')}"); sys.exit(1)
        send(a['file'], output_path=a['output'], mode=a['audio_mode'],
             loops=a['loops'], play=a['play'], quiet=a['quiet'])

    elif a['mode_cmd'] == 'R':
        receive(input_source=a['file'], output_dir=a['output'],
                mode=a['audio_mode'], duration=a['duration'],
                live=a['live'], quiet=a['quiet'])

    else:
        # Auto-detect
        if a['live']:
            receive(mode=a['audio_mode'], duration=a['duration'],
                    live=True, output_dir=a['output'], quiet=a['quiet'])
        elif a['file'] and os.path.exists(a['file']):
            ext = os.path.splitext(a['file'])[1].lower()
            if ext == '.wav':
                receive(input_source=a['file'], mode=a['audio_mode'],
                        output_dir=a['output'], quiet=a['quiet'])
            else:
                send(a['file'], output_path=a['output'], mode=a['audio_mode'],
                     loops=a['loops'], play=a['play'], quiet=a['quiet'])
        else:
            interactive_menu()


if __name__ == "__main__":
    main()
