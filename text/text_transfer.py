#!/usr/bin/env python3
"""
Text Transfer v4 — File transfer via copy-paste through cloud documents.

Usage:
    python text_transfer.py E <file> [options]       Encode
    python text_transfer.py D <file_or_folder>       Decode
    python text_transfer.py preview <file>           Estimate chunks
    python text_transfer.py status <folder>          Show chunk completeness
    python text_transfer.py settings                 View/edit config
    python text_transfer.py web                      Web UI
    python text_transfer.py                          Interactive menu

Encode options:
    -a, --algorithm <alg>   auto|zstd|zlib|lzma|bz2
    -p, --password <pw>     Encrypt with password
    -o, --output <path>     Output directory
    -c, --chunk-size <n>    Max chars per chunk
    --no-rs                 Disable Reed-Solomon
    --no-dedup              Disable deduplication
    --qr                    Generate QR images per chunk
    --base64                Use base64 instead of base85
    --no-clipboard          Skip clipboard copy
    --preview               Show estimate only

Decode options:
    -p, --password <pw>     Decrypt with password
    -o, --output <path>     Output directory
    --partial               Allow partial recovery
    --status                Show chunk status only

General:
    -v, --verbose           Maximum detail
    -q, --quiet             Errors only
    -h, --help              Help
"""

import sys
import os
import getpass
from pathlib import Path

try:
    from utils import (
        Color, load_config, save_config, ensure_config_exists,
        get_config_path, DEFAULT_CONFIG, fmt_bytes, estimate_chunks,
        ZSTD_AVAILABLE, RS_AVAILABLE, QR_AVAILABLE,
        DEFAULT_CHUNK_MAX_CHARS,
    )
    from encoder import encode, preview
    from decoder import decode, find_chunk_files, scan_chunks, show_partial_progress
except ImportError as _imp_err:
    class Color:
        @staticmethod
        def red(t): return t
        @staticmethod
        def green(t): return t
        @staticmethod
        def yellow(t): return t
        @staticmethod
        def cyan(t): return t
        @staticmethod
        def bold(t): return t
        @staticmethod
        def dim(t): return t

    def _missing(*a, **kw):
        print(f"Error: {_imp_err}")
        print("Install: pip install zstandard pyyaml")
        import sys; sys.exit(1)

    encode = preview = decode = find_chunk_files = scan_chunks = show_partial_progress = _missing
    load_config = lambda: {}
    save_config = ensure_config_exists = lambda *a: None
    get_config_path = lambda: "config.yaml"
    DEFAULT_CONFIG = {}
    fmt_bytes = lambda x: f"{x}B"
    estimate_chunks = _missing
    ZSTD_AVAILABLE = RS_AVAILABLE = QR_AVAILABLE = False
    DEFAULT_CHUNK_MAX_CHARS = 40000


def print_banner():
    print()
    print(f"  {Color.bold(Color.cyan('╔═════════════════════════════════════════════════╗'))}")
    print(f"  {Color.bold(Color.cyan('║        TEXT TRANSFER v4                         ║'))}")
    print(f"  {Color.bold(Color.cyan('║   File Transfer via Copy-Paste                  ║'))}")
    print(f"  {Color.bold(Color.cyan('╚═════════════════════════════════════════════════╝'))}")
    print()


def print_help():
    print_banner()
    print(f"  {Color.bold('COMMANDS:')}")
    print(f"    python text_transfer.py E <file> [opts]     Encode file → text")
    print(f"    python text_transfer.py D <path> [opts]     Decode text → file")
    print(f"    python text_transfer.py preview <file>      Estimate chunks needed")
    print(f"    python text_transfer.py status <folder>     Check chunk completeness")
    print(f"    python text_transfer.py settings            View/edit config")
    print(f"    python text_transfer.py web                 Launch web UI")
    print()
    print(f"  {Color.bold('ENCODE OPTIONS:')}")
    print(f"    {Color.cyan('-a, --algorithm')}  auto|zstd|zlib|lzma|bz2")
    print(f"    {Color.cyan('-p, --password')}   Encrypt with AES-256-GCM")
    print(f"    {Color.cyan('-o, --output')}     Output directory")
    print(f"    {Color.cyan('-c, --chunk-size')} Max chars per chunk (default {DEFAULT_CHUNK_MAX_CHARS:,})")
    print(f"    {Color.cyan('--no-rs')}          Disable Reed-Solomon error correction")
    print(f"    {Color.cyan('--no-dedup')}       Disable block deduplication")
    print(f"    {Color.cyan('--qr')}             Generate QR code image per chunk")
    print(f"    {Color.cyan('--base64')}         Use base64 (wider compat) instead of base85")
    print(f"    {Color.cyan('--no-clipboard')}   Don't auto-copy single chunk")
    print(f"    {Color.cyan('--preview')}        Just show estimate, don't encode")
    print()
    print(f"  {Color.bold('DECODE OPTIONS:')}")
    print(f"    {Color.cyan('-p, --password')}   Decrypt")
    print(f"    {Color.cyan('-o, --output')}     Output directory")
    print(f"    {Color.cyan('--partial')}        Recover what's possible (with gaps)")
    print(f"    {Color.cyan('--status')}         Just show what chunks are present/missing")
    print()
    print(f"  {Color.bold('CAPABILITIES:')}")
    print(f"    zstd:           {'✓ available' if ZSTD_AVAILABLE else '✗ pip install zstandard'}")
    print(f"    Reed-Solomon:   {'✓ available' if RS_AVAILABLE else '✗ pip install reedsolo'}")
    print(f"    QR codes:       {'✓ available' if QR_AVAILABLE else '✗ pip install qrcode[pil]'}")
    print()
    print(f"  {Color.bold('EXAMPLES:')}")
    print(f"    {Color.dim('# Preview how many chunks a file will need:')}")
    print(f"    python text_transfer.py preview ./big_report.pdf")
    print()
    print(f"    {Color.dim('# Encode with all protections:')}")
    print(f"    python text_transfer.py E ./data.zip")
    print()
    print(f"    {Color.dim('# Check what chunks you have so far:')}")
    print(f"    python text_transfer.py status ./downloaded_chunks/")
    print()
    print(f"    {Color.dim('# Decode from folder (any chunk order):')}")
    print(f"    python text_transfer.py D ./downloaded_chunks/")
    print()


def interactive_menu():
    print_banner()
    caps = []
    if ZSTD_AVAILABLE: caps.append("zstd")
    if RS_AVAILABLE: caps.append("RS")
    if QR_AVAILABLE: caps.append("QR")
    print(f"  {Color.dim(f'Capabilities: {', '.join(caps) if caps else 'basic only'}')}")
    print()
    print(f"  {Color.bold('What would you like to do?')}")
    print()
    print(f"    {Color.green('[1]')} Encode a file")
    print(f"    {Color.green('[2]')} Decode (file or folder)")
    print(f"    {Color.green('[3]')} Preview (estimate chunks)")
    print(f"    {Color.green('[4]')} Check status (partial folder)")
    print(f"    {Color.green('[5]')} Settings")
    print(f"    {Color.green('[6]')} Web UI")
    print(f"    {Color.green('[7]')} Help")
    print(f"    {Color.green('[8]')} Exit")
    print()

    choice = input(f"  {Color.cyan('Choose [1-8]:')} ").strip()

    if choice == '1': interactive_encode()
    elif choice == '2': interactive_decode()
    elif choice == '3': interactive_preview()
    elif choice == '4': interactive_status()
    elif choice == '5': interactive_settings()
    elif choice == '6': launch_web()
    elif choice == '7': print_help()
    elif choice == '8': print(f"  {Color.dim('Bye!')}")
    else: print(f"  {Color.red('Invalid.')}")


def interactive_encode():
    print()
    print(f"  {Color.bold('── ENCODE ──')}")
    print()
    print(f"  File path:")
    fp = input("  > ").strip().strip("'\"")
    if not fp or not os.path.exists(fp):
        print(f"  {Color.red('Not found.')}"); return

    size = os.path.getsize(fp)
    print(f"  {Color.green('✓')} {os.path.basename(fp)} ({fmt_bytes(size)})")

    # Show preview first
    est = estimate_chunks(size)
    num_est = est['estimated_chunks']
    print(f"  {Color.dim(f'Estimated: ~{num_est} chunk(s)')}")
    print()

    # Algorithm
    algos = ["auto"] + (["zstd"] if ZSTD_AVAILABLE else []) + ["zlib", "lzma", "bz2"]
    print(f"  Algorithm? [{'/'.join(algos)}] {Color.dim('(Enter=auto)')}")
    alg = input("  > ").strip().lower() or "auto"

    # Password
    print(f"  Encrypt? {Color.dim('[y/N]')}")
    pw = None
    if input("  > ").strip().lower() in ('y', 'yes'):
        pw = getpass.getpass("  Password: ")
        if pw != getpass.getpass("  Confirm:  "):
            print(f"  {Color.red('Mismatch.')}"); return

    # Output
    print(f"  Output dir? {Color.dim('[Enter=default]')}")
    out = input("  > ").strip().strip("'\"") or None
    print()

    encode(fp, output_dir=out, password=pw, algorithm=alg)


def interactive_decode():
    print()
    print(f"  {Color.bold('── DECODE ──')}")
    print()
    print(f"  Path to chunk file or folder:")
    path = input("  > ").strip().strip("'\"")
    if not path or not os.path.exists(path):
        print(f"  {Color.red('Not found.')}"); return

    # Check encryption
    pw = None
    try:
        p = Path(path)
        peek = p if p.is_file() else next(p.glob("*.txt"), None)
        if peek:
            with open(peek) as f:
                if '"encrypted": true' in f.read(2000):
                    pw = getpass.getpass("  Password (encrypted): ")
    except Exception:
        pass

    print(f"  Output dir? {Color.dim('[Enter=same]')}")
    out = input("  > ").strip().strip("'\"") or None
    print()
    decode(path, output_dir=out, password=pw)


def interactive_preview():
    print()
    print(f"  File path:")
    fp = input("  > ").strip().strip("'\"")
    if fp and os.path.exists(fp):
        preview(fp)
    else:
        print(f"  {Color.red('Not found.')}")


def interactive_status():
    print()
    print(f"  Folder path:")
    path = input("  > ").strip().strip("'\"")
    if not path or not os.path.exists(path):
        print(f"  {Color.red('Not found.')}"); return
    files = find_chunk_files(path)
    headers, data, report = scan_chunks(files, quiet=False)
    show_partial_progress(headers, data, quiet=False)


def interactive_settings():
    ensure_config_exists()
    cfg = load_config()
    print()
    print(f"  {Color.bold('── SETTINGS ──')}")
    print(f"  Config: {Color.cyan(str(get_config_path()))}")
    print()
    print(f"    algorithm:       {cfg.get('algorithm', 'auto')}")
    print(f"    chunk_max_chars: {cfg.get('chunk_max_chars', 40000):,}")
    print(f"    encoding:        {cfg.get('format', 'base85')}")
    print(f"    reed_solomon:    {cfg.get('enabled', True)}")
    print(f"    deduplication:   {cfg.get('deduplication', True)}")
    print(f"    auto_clipboard:  {cfg.get('auto_clipboard', True)}")
    print(f"    qr_codes:        {cfg.get('qr_codes', False)}")
    print(f"    verbose:         {cfg.get('verbose', True)}")
    print()
    print(f"  {Color.green('[1]')} Edit  {Color.green('[2]')} Reset  {Color.green('[3]')} Back")
    c = input(f"  > ").strip()
    if c == '1':
        _edit_settings(cfg)
    elif c == '2':
        save_config(DEFAULT_CONFIG)
        print(f"  {Color.green('✓')} Reset to defaults.")


def _edit_settings(cfg):
    print(f"  {Color.dim('Enter to keep current:')}")
    alg = input(f"  algorithm ({cfg.get('algorithm','auto')}): ").strip() or cfg.get('algorithm','auto')
    chunk = input(f"  chunk_max_chars ({cfg.get('chunk_max_chars',40000)}): ").strip()
    chunk = int(chunk) if chunk.isdigit() else cfg.get('chunk_max_chars', 40000)
    enc = input(f"  encoding [base85/base64] ({cfg.get('format','base85')}): ").strip() or cfg.get('format','base85')

    new_cfg = {
        "compression": {"algorithm": alg, "level": None},
        "output": {"chunk_max_chars": chunk, "auto_clipboard": True, "output_directory": ""},
        "encoding": {"format": enc},
        "reed_solomon": {"enabled": True},
        "deduplication": {"enabled": True},
        "encryption": {"enabled": False},
        "qr_codes": {"enabled": False},
        "ui": {"color": True, "verbose": True, "quiet": False},
    }
    save_config(new_cfg)
    print(f"  {Color.green('✓')} Saved.")


def launch_web():
    try:
        from web_ui import create_app
        app = create_app()
        print(f"\n  {Color.bold('Web UI:')} {Color.green('http://localhost:8765')}")
        print(f"  Ctrl+C to stop.\n")
        app.run(host='127.0.0.1', port=8765, debug=False)
    except ImportError:
        print(f"  {Color.yellow('Requires Flask:')} pip install flask")


# --- CLI Parser ---

def parse_args():
    a = {'mode': None, 'path': None, 'output': None, 'password': None,
         'algorithm': None, 'chunk_size': None, 'encoding': None,
         'no_rs': False, 'no_dedup': False, 'qr': False,
         'no_clipboard': False, 'preview_only': False,
         'partial': False, 'status_only': False,
         'verbose': None, 'quiet': None, 'help': False}
    i = 1
    while i < len(sys.argv):
        arg = sys.argv[i]
        if arg in ('-h', '--help'): a['help'] = True
        elif arg in ('-v', '--verbose'): a['verbose'] = True
        elif arg in ('-q', '--quiet'): a['quiet'] = True
        elif arg == '--no-rs': a['no_rs'] = True
        elif arg == '--no-dedup': a['no_dedup'] = True
        elif arg == '--qr': a['qr'] = True
        elif arg == '--no-clipboard': a['no_clipboard'] = True
        elif arg == '--preview': a['preview_only'] = True
        elif arg == '--partial': a['partial'] = True
        elif arg == '--status': a['status_only'] = True
        elif arg == '--base64': a['encoding'] = 'base64'
        elif arg in ('-a', '--algorithm'): i+=1; a['algorithm'] = sys.argv[i]
        elif arg in ('-p', '--password'): i+=1; a['password'] = sys.argv[i] if i < len(sys.argv) else getpass.getpass()
        elif arg in ('-o', '--output'): i+=1; a['output'] = sys.argv[i]
        elif arg in ('-c', '--chunk-size'): i+=1; a['chunk_size'] = int(sys.argv[i])
        elif arg.upper() in ('E','D','ENCODE','DECODE') and not a['mode']:
            a['mode'] = arg.upper()[0]
        elif arg.lower() in ('preview',) and not a['mode']:
            a['mode'] = 'P'
        elif arg.lower() in ('status',) and not a['mode']:
            a['mode'] = 'ST'
        elif arg.lower() in ('settings', 'config') and not a['mode']:
            a['mode'] = 'CFG'
        elif arg.lower() in ('web', 'webui') and not a['mode']:
            a['mode'] = 'W'
        elif not a['path']:
            a['path'] = arg
        i += 1
    return a


def main():
    if len(sys.argv) == 1:
        interactive_menu(); return

    a = parse_args()
    if a['help']: print_help(); return

    if a['mode'] == 'CFG': interactive_settings(); return
    if a['mode'] == 'W': launch_web(); return

    if a['mode'] == 'P' or a['preview_only']:
        if a['path']:
            preview(a['path'], a['chunk_size'], a['encoding'])
        else:
            print(f"  {Color.red('No file specified.')}")
        return

    if a['mode'] == 'ST' or a['status_only']:
        if a['path']:
            files = find_chunk_files(a['path'])
            headers, data, _ = scan_chunks(files)
            show_partial_progress(headers, data)
        else:
            print(f"  {Color.red('No path specified.')}")
        return

    if a['mode'] == 'E':
        if not a['path']:
            print(f"  {Color.red('No file.')}"); sys.exit(1)
        encode(a['path'], output_dir=a['output'], password=a['password'],
               algorithm=a['algorithm'], chunk_max_chars=a['chunk_size'],
               encoding=a['encoding'],
               use_rs=not a['no_rs'], use_dedup=not a['no_dedup'],
               use_qr=a['qr'],
               auto_clipboard=not a['no_clipboard'],
               verbose=a['verbose'], quiet=a['quiet'],
               preview_only=a['preview_only'])

    elif a['mode'] == 'D':
        if not a['path']:
            print(f"  {Color.red('No path.')}"); sys.exit(1)
        decode(a['path'], output_dir=a['output'], password=a['password'],
               partial_recovery=a['partial'],
               verbose=a['verbose'], quiet=a['quiet'])

    else:
        # Auto-detect
        if a['path'] and os.path.exists(a['path']):
            p = Path(a['path'])
            if p.is_dir() or (p.suffix == '.txt' and 'encoded' in p.name.lower()):
                decode(a['path'], output_dir=a['output'], password=a['password'])
            else:
                encode(a['path'], output_dir=a['output'], password=a['password'],
                       algorithm=a['algorithm'])
        else:
            interactive_menu()


if __name__ == "__main__":
    main()
