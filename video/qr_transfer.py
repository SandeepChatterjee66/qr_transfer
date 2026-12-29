#!/usr/bin/env python3
"""
QR Video File Transfer - Transfer files between computers via QR code video.

Features:
- Interactive menu mode
- Fullscreen QR player
- Live camera decode
- Fountain codes for loss tolerance
- Reed-Solomon error correction
- AES-256-GCM encryption
- GPU-accelerated encoding/decoding
- Parallel QR generation
- Adaptive screen resolution
- Audio sync markers
- Comprehensive progress and statistics
- Configuration management
- Web UI option (local Flask server)

Usage:
    python qr_transfer.py S <filepath> [options]
    python qr_transfer.py R <video_path> [options]
    python qr_transfer.py                          (interactive menu)

Options:
    --verbose, -v         Maximum detail
    --quiet, -q           Minimal output
    --password, -p <pw>   Encrypt/decrypt
    --output, -o <path>   Output path
    --fountain            Use fountain codes (loss tolerant)
    --rs                  Enable Reed-Solomon per chunk
    --fullscreen          Play video fullscreen after generation
    --live                Live camera decode mode
    --no-skip             Disable frame skipping
    --no-ffmpeg           Disable GPU encoding
    --web                 Launch web UI
    --config              Show configuration
"""

import sys
import os
import getpass
import threading
from typing import Optional

try:
    from utils import Color, load_video_config, save_video_config, DEFAULT_VIDEO_CONFIG, format_bytes
    from sender import send
    from receiver import receive
except ImportError as _import_err:
    # Allow --help to work without full deps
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
    _import_err_msg = str(_import_err)

    def _deps_missing(*a, **kw):
        print(f"Error: Missing dependency — {_import_err_msg}")
        print("Install: pip install qrcode opencv-python pyzbar numpy Pillow")
        print("Also: brew install zbar (macOS) or apt install libzbar0 (Linux)")
        import sys; sys.exit(1)

    send = receive = _deps_missing
    load_video_config = lambda: {}
    format_bytes = lambda x: f"{x} bytes"


def print_banner():
    """Print application banner."""
    print()
    print(f"  {Color.bold(Color.cyan('╔═══════════════════════════════════════════════╗'))}")
    print(f"  {Color.bold(Color.cyan('║       QR TRANSFER • VIDEO MODE               ║'))}")
    print(f"  {Color.bold(Color.cyan('║   File Transfer via QR Code Video             ║'))}")
    print(f"  {Color.bold(Color.cyan('╚═══════════════════════════════════════════════╝'))}")
    print()


def print_usage():
    """Print detailed usage."""
    print_banner()
    print(f"  {Color.bold('USAGE:')}")
    print(f"    python qr_transfer.py S <filepath> [options]    Send (file → QR video)")
    print(f"    python qr_transfer.py R <video> [options]       Receive (video → file)")
    print(f"    python qr_transfer.py                           Interactive menu")
    print()
    print(f"  {Color.bold('MODES:')}")
    print(f"    {Color.green('S')}  Sender   - Generate QR video from file")
    print(f"    {Color.green('R')}  Receiver - Decode phone recording to file")
    print()
    print(f"  {Color.bold('SENDER OPTIONS:')}")
    print(f"    {Color.cyan('--fountain')}         Loss-tolerant fountain codes")
    print(f"    {Color.cyan('--rs')}               Reed-Solomon error correction per chunk")
    print(f"    {Color.cyan('--fullscreen')}       Play video fullscreen after generation")
    print(f"    {Color.cyan('--no-ffmpeg')}        Disable GPU encoding (use OpenCV)")
    print(f"    {Color.cyan('--password, -p')}     Encrypt with password")
    print(f"    {Color.cyan('--output, -o')}       Custom output path")
    print()
    print(f"  {Color.bold('RECEIVER OPTIONS:')}")
    print(f"    {Color.cyan('--live')}             Live camera decode (skip video file)")
    print(f"    {Color.cyan('--no-skip')}          Process every frame (no skip optimization)")
    print(f"    {Color.cyan('--password, -p')}     Decrypt with password")
    print(f"    {Color.cyan('--output, -o')}       Output directory")
    print()
    print(f"  {Color.bold('GENERAL:')}")
    print(f"    {Color.cyan('--verbose, -v')}      Maximum detail")
    print(f"    {Color.cyan('--quiet, -q')}        Minimal output")
    print(f"    {Color.cyan('--web')}              Launch web UI")
    print(f"    {Color.cyan('--config')}           Show configuration")
    print(f"    {Color.cyan('--help, -h')}         This help")
    print()
    print(f"  {Color.bold('EXAMPLES:')}")
    print(f"    {Color.dim('# Basic send:')}")
    print(f"    python qr_transfer.py S ./document.pdf")
    print()
    print(f"    {Color.dim('# Send with fountain codes + encryption + fullscreen:')}")
    print(f"    python qr_transfer.py S ./secret.zip --fountain --password mypass --fullscreen")
    print()
    print(f"    {Color.dim('# Receive from video recording:')}")
    print(f"    python qr_transfer.py R ./phone_recording.mp4")
    print()
    print(f"    {Color.dim('# Live camera decode:')}")
    print(f"    python qr_transfer.py R --live")
    print()
    print(f"  {Color.bold('WORKFLOW:')}")
    print(f"    1. {Color.green('Send')}    → generates QR video on Computer A")
    print(f"    2. {Color.green('Play')}    → fullscreen QR video loops on screen")
    print(f"    3. {Color.green('Record')}  → phone camera records the screen")
    print(f"    4. {Color.green('Transfer')}→ move recording to Computer B")
    print(f"    5. {Color.green('Receive')} → decode recording back to original file")
    print()


def interactive_menu():
    """Run interactive menu."""
    print_banner()
    print(f"  {Color.bold('What would you like to do?')}")
    print()
    print(f"    {Color.green('[1]')} Send file     (generate QR video)")
    print(f"    {Color.green('[2]')} Receive file  (decode video recording)")
    print(f"    {Color.green('[3]')} Live decode   (use webcam directly)")
    print(f"    {Color.green('[4]')} Web UI        (browser interface)")
    print(f"    {Color.green('[5]')} Config")
    print(f"    {Color.green('[6]')} Help")
    print(f"    {Color.green('[7]')} Exit")
    print()

    choice = input(f"  {Color.cyan('Choose [1-7]:')} ").strip()

    if choice == '1':
        interactive_send()
    elif choice == '2':
        interactive_receive()
    elif choice == '3':
        interactive_live_decode()
    elif choice == '4':
        launch_web_ui()
    elif choice == '5':
        show_config()
    elif choice == '6':
        print_usage()
    elif choice == '7':
        print(f"  {Color.dim('Goodbye!')}")
        sys.exit(0)
    else:
        print(f"  {Color.red('Invalid choice.')}")
        sys.exit(1)


def interactive_live_decode():
    """Interactive live webcam decode with guidance."""
    print()
    print(f"  {Color.bold('── LIVE WEBCAM DECODE ──')}")
    print()
    print(f"  {Color.cyan('How it works:')}")
    print(f"    1. Point this computer's webcam at the sender's screen")
    print(f"    2. Start the sender on the other computer:")
    print(f"       python qr_transfer.py S <file> --fullscreen")
    print(f"    3. This receiver will wait until it sees the QR stream start")
    print(f"    4. Once all frames are captured, file is recovered automatically")
    print()
    print(f"  {Color.cyan('The webcam will open and wait for the sender to begin.')}")
    print()

    print(f"  Output directory? {Color.dim('[Enter=current directory]')}")
    output_dir = input(f"  > ").strip().strip("'\"") or "."

    print(f"  Decrypt with password? {Color.dim('[y/N]')}")
    password = None
    if input(f"  > ").strip().lower() in ('y', 'yes'):
        password = getpass.getpass(f"  Password: ")

    print()
    print(f"  {Color.green('Starting webcam...')} Waiting for sender to begin.")
    print(f"  Press {Color.yellow('Q')} to cancel.")
    print()

    receive("", output_dir=output_dir, password=password, live_mode=True)


def interactive_send():
    """Interactive send workflow."""
    print()
    print(f"  {Color.bold('── SEND FILE ──')}")
    print()

    print(f"  Enter file path (or drag file here):")
    filepath = input(f"  > ").strip().strip("'\"")
    if not filepath or not os.path.exists(filepath):
        print(f"  {Color.red('File not found.')}")
        sys.exit(1)

    print(f"  {Color.green('✓')} {os.path.basename(filepath)} ({format_bytes(os.path.getsize(filepath))})")
    print()

    # Options
    print(f"  Use fountain codes (loss tolerant)? {Color.dim('[y/N]')}")
    use_fountain = input(f"  > ").strip().lower() in ('y', 'yes')

    print(f"  Use Reed-Solomon error correction? {Color.dim('[y/N]')}")
    use_rs = input(f"  > ").strip().lower() in ('y', 'yes')

    print(f"  Encrypt with password? {Color.dim('[y/N]')}")
    password = None
    if input(f"  > ").strip().lower() in ('y', 'yes'):
        password = getpass.getpass(f"  Password: ")
        confirm = getpass.getpass(f"  Confirm: ")
        if password != confirm:
            print(f"  {Color.red('Passwords do not match!')}")
            sys.exit(1)

    print(f"  Play fullscreen after generation? {Color.dim('[y/N]')}")
    fullscreen = input(f"  > ").strip().lower() in ('y', 'yes')
    print()

    send(filepath, password=password, use_fountain=use_fountain,
         use_rs=use_rs, fullscreen=fullscreen)


def interactive_receive():
    """Interactive receive workflow."""
    print()
    print(f"  {Color.bold('── RECEIVE FILE ──')}")
    print()

    print(f"  Enter video recording path (or drag file here):")
    video_path = input(f"  > ").strip().strip("'\"")
    if not video_path or not os.path.exists(video_path):
        print(f"  {Color.red('File not found.')}")
        sys.exit(1)

    print(f"  {Color.green('✓')} {os.path.basename(video_path)}")
    print()

    print(f"  Output directory? {Color.dim('[Enter for same as video]')}")
    output_dir = input(f"  > ").strip().strip("'\"") or None

    print(f"  Decrypt with password? {Color.dim('[y/N]')}")
    password = None
    if input(f"  > ").strip().lower() in ('y', 'yes'):
        password = getpass.getpass(f"  Password: ")
    print()

    receive(video_path, output_dir, password=password)


def show_config():
    """Display configuration."""
    config = load_video_config()
    print()
    print(f"  {Color.bold('Current Configuration:')}")
    print(f"  {Color.dim(f'(~/.qr_transfer_video.json)')}")
    print()
    for key, value in config.items():
        default = DEFAULT_VIDEO_CONFIG.get(key)
        marker = "" if value == default else Color.yellow(" (modified)")
        print(f"    {Color.cyan(key):40s} = {value}{marker}")
    print()


def launch_web_ui(port: int = 8765):
    """
    Launch a minimal local web UI for file transfer.
    Uses Flask if available, otherwise a basic HTTP server.
    """
    try:
        from flask import Flask, request, render_template_string, send_file, jsonify
    except ImportError:
        print(f"  {Color.yellow('Flask not installed.')} Install with: pip install flask")
        print(f"  Falling back to basic info...")
        print()
        print(f"  Web UI would run at: http://localhost:{port}")
        print(f"  Install flask for full web interface.")
        return

    app = Flask(__name__)

    HTML_TEMPLATE = """
    <!DOCTYPE html>
    <html>
    <head>
        <title>QR Transfer - Web UI</title>
        <style>
            body { font-family: -apple-system, system-ui, sans-serif; max-width: 800px; margin: 50px auto; padding: 20px; background: #1a1a2e; color: #eee; }
            h1 { color: #00d4aa; }
            .card { background: #16213e; border-radius: 12px; padding: 24px; margin: 20px 0; }
            .btn { background: #00d4aa; color: #1a1a2e; border: none; padding: 12px 24px; border-radius: 8px; cursor: pointer; font-size: 16px; font-weight: bold; }
            .btn:hover { background: #00f5c4; }
            input[type="file"] { margin: 10px 0; }
            .status { color: #00d4aa; font-style: italic; }
            a { color: #00d4aa; }
        </style>
    </head>
    <body>
        <h1>QR Transfer - Video Mode</h1>
        <div class="card">
            <h2>Send (Encode)</h2>
            <form action="/encode" method="post" enctype="multipart/form-data">
                <input type="file" name="file" required><br><br>
                <label><input type="checkbox" name="fountain"> Fountain codes</label><br>
                <label><input type="checkbox" name="rs"> Reed-Solomon</label><br><br>
                <button class="btn" type="submit">Generate QR Video</button>
            </form>
        </div>
        <div class="card">
            <h2>Receive (Decode)</h2>
            <form action="/decode" method="post" enctype="multipart/form-data">
                <input type="file" name="video" accept="video/*" required><br><br>
                <button class="btn" type="submit">Decode Video</button>
            </form>
        </div>
        <div class="card">
            <p class="status">Server running on port {{ port }}</p>
            <p>Or use CLI: <code>python qr_transfer.py S/R &lt;file&gt;</code></p>
        </div>
    </body>
    </html>
    """

    @app.route('/')
    def index():
        return render_template_string(HTML_TEMPLATE, port=port)

    @app.route('/encode', methods=['POST'])
    def web_encode():
        if 'file' not in request.files:
            return "No file uploaded", 400
        f = request.files['file']
        if f.filename == '':
            return "No file selected", 400

        # Save uploaded file
        tmpdir = '/tmp/qr_transfer_web'
        os.makedirs(tmpdir, exist_ok=True)
        filepath = os.path.join(tmpdir, os.path.basename(f.filename))
        f.save(filepath)

        use_fountain = 'fountain' in request.form
        use_rs = 'rs' in request.form

        output_path = send(filepath, use_fountain=use_fountain, use_rs=use_rs, quiet=True)
        if output_path and os.path.exists(output_path):
            return send_file(output_path, as_attachment=True)
        return "Encoding failed", 500

    @app.route('/decode', methods=['POST'])
    def web_decode():
        if 'video' not in request.files:
            return "No video uploaded", 400
        f = request.files['video']

        tmpdir = '/tmp/qr_transfer_web'
        os.makedirs(tmpdir, exist_ok=True)
        video_path = os.path.join(tmpdir, os.path.basename(f.filename))
        f.save(video_path)

        receive(video_path, output_dir=tmpdir, quiet=True)
        # Find the output file (newest file in tmpdir that isn't the video)
        files = sorted(
            [os.path.join(tmpdir, fn) for fn in os.listdir(tmpdir)
             if fn != f.filename and not fn.endswith('.mp4')],
            key=os.path.getmtime, reverse=True
        )
        if files:
            return send_file(files[0], as_attachment=True)
        return "Decoding failed", 500

    print()
    print(f"  {Color.bold('Web UI starting...')}")
    print(f"  Open: {Color.green(f'http://localhost:{port}')}")
    print(f"  Press Ctrl+C to stop.")
    print()

    app.run(host='127.0.0.1', port=port, debug=False)


def parse_args():
    """Parse command-line arguments."""
    args = {
        'mode': None,
        'file': None,
        'output': None,
        'password': None,
        'verbose': False,
        'quiet': False,
        'fountain': False,
        'rs': False,
        'fullscreen': False,
        'live': False,
        'no_skip': False,
        'no_ffmpeg': False,
        'web': False,
        'config': False,
        'help': False,
    }

    i = 1
    while i < len(sys.argv):
        arg = sys.argv[i]

        if arg in ('--help', '-h'):
            args['help'] = True
        elif arg in ('--verbose', '-v'):
            args['verbose'] = True
        elif arg in ('--quiet', '-q'):
            args['quiet'] = True
        elif arg == '--fountain':
            args['fountain'] = True
        elif arg == '--rs':
            args['rs'] = True
        elif arg == '--fullscreen':
            args['fullscreen'] = True
        elif arg == '--live':
            args['live'] = True
        elif arg == '--no-skip':
            args['no_skip'] = True
        elif arg == '--no-ffmpeg':
            args['no_ffmpeg'] = True
        elif arg == '--web':
            args['web'] = True
        elif arg == '--config':
            args['config'] = True
        elif arg in ('--password', '-p'):
            i += 1
            if i < len(sys.argv):
                args['password'] = sys.argv[i]
            else:
                args['password'] = getpass.getpass("Password: ")
        elif arg in ('--output', '-o'):
            i += 1
            if i < len(sys.argv):
                args['output'] = sys.argv[i]
        elif arg.upper() in ('S', 'R', 'SEND', 'RECEIVE') and args['mode'] is None:
            args['mode'] = arg.upper()[0]
        elif not args['file']:
            args['file'] = arg

        i += 1

    return args


def main():
    """Main entry point."""
    # No args → interactive
    if len(sys.argv) == 1:
        interactive_menu()
        return

    args = parse_args()

    if args['help']:
        print_usage()
        return

    if args['config']:
        show_config()
        return

    if args['web']:
        launch_web_ui()
        return

    verbose = args['verbose']
    quiet = args['quiet']
    if verbose and quiet:
        quiet = False

    # Mode dispatch
    if args['mode'] == 'S':
        if not args['file']:
            print(f"{Color.red('Error:')} No file specified.")
            sys.exit(1)
        send(
            args['file'],
            output_path=args['output'],
            password=args['password'],
            use_fountain=args['fountain'],
            use_rs=args['rs'],
            fullscreen=args['fullscreen'],
            use_ffmpeg=not args['no_ffmpeg'],
            verbose=verbose,
            quiet=quiet,
        )

    elif args['mode'] == 'R':
        if args['live']:
            receive("", output_dir=args['output'] or ".",
                    password=args['password'], live_mode=True,
                    verbose=verbose, quiet=quiet)
        elif args['file']:
            receive(
                args['file'],
                output_dir=args['output'],
                password=args['password'],
                skip_similar=not args['no_skip'],
                verbose=verbose,
                quiet=quiet,
            )
        else:
            print(f"{Color.red('Error:')} No video file specified. Use --live for camera mode.")
            sys.exit(1)

    else:
        # Try to guess mode
        if args['live']:
            receive("", output_dir=args['output'] or ".",
                    password=args['password'], live_mode=True,
                    verbose=verbose, quiet=quiet)
        elif args['file'] and os.path.exists(args['file']):
            # Check extension
            ext = os.path.splitext(args['file'])[1].lower()
            if ext in ('.mp4', '.mov', '.avi', '.mkv', '.webm'):
                print(f"  {Color.cyan('Auto-detected:')} Receive mode (video file)")
                receive(args['file'], output_dir=args['output'],
                        password=args['password'], verbose=verbose, quiet=quiet)
            else:
                print(f"  {Color.cyan('Auto-detected:')} Send mode")
                send(args['file'], output_path=args['output'],
                     password=args['password'], use_fountain=args['fountain'],
                     use_rs=args['rs'], verbose=verbose, quiet=quiet)
        else:
            print_usage()
            sys.exit(1)


if __name__ == "__main__":
    main()
