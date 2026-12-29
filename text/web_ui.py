"""
Modern Web UI for Text Transfer.

Features:
- File upload for encoding
- Chunk file upload for decoding
- Settings panel (mirrors YAML config)
- Live compression stats
- Copy-to-clipboard buttons per chunk
- Dark theme with modern design
- Responsive layout
"""

import os
import sys
import json
import tempfile
import shutil
from pathlib import Path

try:
    from flask import (Flask, request, render_template_string, send_file,
                       jsonify, redirect, url_for)
except ImportError:
    print("Web UI requires Flask. Install: pip install flask")
    sys.exit(1)

from utils import load_config, save_config, DEFAULT_CONFIG, ZSTD_AVAILABLE
from encoder import encode
from decoder import decode


# --- HTML Template ---

HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Text Transfer v3</title>
    <style>
        :root {
            --bg: #0f1923;
            --surface: #1a2735;
            --surface2: #243447;
            --accent: #00d4aa;
            --accent-hover: #00f5c4;
            --text: #e8edf2;
            --text-dim: #8899aa;
            --danger: #ff4757;
            --warning: #ffa502;
            --radius: 12px;
            --shadow: 0 4px 24px rgba(0,0,0,0.3);
        }
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
            background: var(--bg);
            color: var(--text);
            min-height: 100vh;
            padding: 0;
        }
        .header {
            background: linear-gradient(135deg, var(--surface) 0%, var(--surface2) 100%);
            padding: 32px 0;
            text-align: center;
            border-bottom: 1px solid var(--surface2);
        }
        .header h1 {
            font-size: 28px;
            font-weight: 700;
            color: var(--accent);
            margin-bottom: 8px;
        }
        .header p { color: var(--text-dim); font-size: 14px; }
        .container {
            max-width: 900px;
            margin: 0 auto;
            padding: 32px 24px;
        }
        .tabs {
            display: flex;
            gap: 4px;
            margin-bottom: 24px;
            background: var(--surface);
            border-radius: var(--radius);
            padding: 4px;
        }
        .tab {
            flex: 1;
            padding: 12px 16px;
            text-align: center;
            border-radius: 8px;
            cursor: pointer;
            font-weight: 600;
            font-size: 14px;
            color: var(--text-dim);
            transition: all 0.2s;
            border: none;
            background: none;
        }
        .tab:hover { color: var(--text); background: var(--surface2); }
        .tab.active { background: var(--accent); color: var(--bg); }
        .panel { display: none; }
        .panel.active { display: block; }
        .card {
            background: var(--surface);
            border-radius: var(--radius);
            padding: 28px;
            margin-bottom: 20px;
            box-shadow: var(--shadow);
        }
        .card h2 {
            font-size: 18px;
            margin-bottom: 16px;
            color: var(--accent);
        }
        .form-group { margin-bottom: 16px; }
        .form-group label {
            display: block;
            font-size: 13px;
            color: var(--text-dim);
            margin-bottom: 6px;
            font-weight: 500;
        }
        input[type="file"] {
            width: 100%;
            padding: 12px;
            background: var(--surface2);
            border: 2px dashed var(--text-dim);
            border-radius: 8px;
            color: var(--text);
            cursor: pointer;
            transition: border-color 0.2s;
        }
        input[type="file"]:hover { border-color: var(--accent); }
        select, input[type="text"], input[type="number"], input[type="password"] {
            width: 100%;
            padding: 10px 14px;
            background: var(--surface2);
            border: 1px solid transparent;
            border-radius: 8px;
            color: var(--text);
            font-size: 14px;
            transition: border-color 0.2s;
        }
        select:focus, input:focus { outline: none; border-color: var(--accent); }
        .btn {
            display: inline-flex;
            align-items: center;
            gap: 8px;
            padding: 12px 24px;
            background: var(--accent);
            color: var(--bg);
            border: none;
            border-radius: 8px;
            font-size: 15px;
            font-weight: 700;
            cursor: pointer;
            transition: all 0.2s;
        }
        .btn:hover { background: var(--accent-hover); transform: translateY(-1px); }
        .btn:active { transform: translateY(0); }
        .btn-outline {
            background: transparent;
            border: 2px solid var(--accent);
            color: var(--accent);
        }
        .btn-outline:hover { background: var(--accent); color: var(--bg); }
        .btn-sm { padding: 8px 16px; font-size: 13px; }
        .result {
            margin-top: 20px;
            padding: 16px;
            background: var(--surface2);
            border-radius: 8px;
            border-left: 4px solid var(--accent);
        }
        .result.error { border-left-color: var(--danger); }
        .chunk-list { margin-top: 16px; }
        .chunk-item {
            display: flex;
            align-items: center;
            justify-content: space-between;
            padding: 12px 16px;
            background: var(--surface2);
            border-radius: 8px;
            margin-bottom: 8px;
        }
        .chunk-item .info { font-size: 13px; color: var(--text-dim); }
        .chunk-item .name { font-weight: 600; }
        .settings-grid {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 16px;
        }
        @media (max-width: 600px) { .settings-grid { grid-template-columns: 1fr; } }
        .status-bar {
            position: fixed;
            bottom: 0;
            left: 0;
            right: 0;
            padding: 10px 24px;
            background: var(--surface);
            border-top: 1px solid var(--surface2);
            font-size: 12px;
            color: var(--text-dim);
            display: flex;
            justify-content: space-between;
        }
        .toast {
            position: fixed;
            top: 20px;
            right: 20px;
            padding: 12px 20px;
            background: var(--accent);
            color: var(--bg);
            border-radius: 8px;
            font-weight: 600;
            opacity: 0;
            transform: translateY(-10px);
            transition: all 0.3s;
            z-index: 1000;
        }
        .toast.show { opacity: 1; transform: translateY(0); }
    </style>
</head>
<body>
    <div class="header">
        <h1>Text Transfer v3</h1>
        <p>File transfer via copy-paste through cloud documents</p>
    </div>

    <div class="container">
        <div class="tabs">
            <button class="tab active" onclick="showPanel('encode')">Encode</button>
            <button class="tab" onclick="showPanel('decode')">Decode</button>
            <button class="tab" onclick="showPanel('settings')">Settings</button>
        </div>

        <!-- ENCODE -->
        <div id="encode" class="panel active">
            <div class="card">
                <h2>Encode File</h2>
                <form id="encodeForm" action="/api/encode" method="post" enctype="multipart/form-data">
                    <div class="form-group">
                        <label>Select file to encode</label>
                        <input type="file" name="file" required>
                    </div>
                    <div class="settings-grid">
                        <div class="form-group">
                            <label>Algorithm</label>
                            <select name="algorithm">
                                <option value="auto">Auto (best compression)</option>
                                {% if zstd %}<option value="zstd">Zstandard (zstd)</option>{% endif %}
                                <option value="zlib">zlib (fast)</option>
                                <option value="lzma">LZMA (slow, best ratio)</option>
                                <option value="bz2">bzip2</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label>Max chars per chunk</label>
                            <input type="number" name="chunk_size" value="{{ config.get('chunk_max_chars', 40000) }}" min="5000" max="500000">
                        </div>
                    </div>
                    <div class="form-group">
                        <label>Password (optional — encrypts file)</label>
                        <input type="password" name="password" placeholder="Leave empty for no encryption">
                    </div>
                    <button type="submit" class="btn">Encode</button>
                </form>
                <div id="encodeResult"></div>
            </div>
        </div>

        <!-- DECODE -->
        <div id="decode" class="panel">
            <div class="card">
                <h2>Decode Chunks</h2>
                <form id="decodeForm" action="/api/decode" method="post" enctype="multipart/form-data">
                    <div class="form-group">
                        <label>Upload chunk file(s) — order doesn't matter</label>
                        <input type="file" name="chunks" multiple accept=".txt">
                    </div>
                    <div class="form-group">
                        <label>Password (if encrypted)</label>
                        <input type="password" name="password" placeholder="Leave empty if not encrypted">
                    </div>
                    <button type="submit" class="btn">Decode</button>
                </form>
                <div id="decodeResult"></div>
            </div>
        </div>

        <!-- SETTINGS -->
        <div id="settings" class="panel">
            <div class="card">
                <h2>Settings</h2>
                <form action="/api/settings" method="post">
                    <div class="settings-grid">
                        <div class="form-group">
                            <label>Default algorithm</label>
                            <select name="algorithm">
                                <option value="auto" {{ 'selected' if config.get('algorithm')=='auto' }}>auto</option>
                                {% if zstd %}<option value="zstd" {{ 'selected' if config.get('algorithm')=='zstd' }}>zstd</option>{% endif %}
                                <option value="zlib" {{ 'selected' if config.get('algorithm')=='zlib' }}>zlib</option>
                                <option value="lzma" {{ 'selected' if config.get('algorithm')=='lzma' }}>lzma</option>
                                <option value="bz2" {{ 'selected' if config.get('algorithm')=='bz2' }}>bz2</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label>Chunk max chars</label>
                            <input type="number" name="chunk_max_chars" value="{{ config.get('chunk_max_chars', 40000) }}">
                        </div>
                        <div class="form-group">
                            <label>Auto clipboard</label>
                            <select name="auto_clipboard">
                                <option value="true" {{ 'selected' if config.get('auto_clipboard', True) }}>Yes</option>
                                <option value="false" {{ 'selected' if not config.get('auto_clipboard', True) }}>No</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label>Verbose output</label>
                            <select name="verbose">
                                <option value="true" {{ 'selected' if config.get('verbose', True) }}>Yes</option>
                                <option value="false" {{ 'selected' if not config.get('verbose', True) }}>No</option>
                            </select>
                        </div>
                    </div>
                    <button type="submit" class="btn">Save Settings</button>
                </form>
            </div>
        </div>
    </div>

    <div class="status-bar">
        <span>Text Transfer v3 | zstd: {{ 'available' if zstd else 'not installed' }}</span>
        <span>Config: {{ config_path }}</span>
    </div>

    <div class="toast" id="toast"></div>

    <script>
        function showPanel(name) {
            document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
            document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
            document.getElementById(name).classList.add('active');
            event.target.classList.add('active');
        }

        function showToast(msg) {
            const t = document.getElementById('toast');
            t.textContent = msg;
            t.classList.add('show');
            setTimeout(() => t.classList.remove('show'), 3000);
        }

        function copyText(text) {
            navigator.clipboard.writeText(text).then(() => showToast('Copied to clipboard!'));
        }

        // Handle encode form
        document.getElementById('encodeForm').addEventListener('submit', async (e) => {
            e.preventDefault();
            const form = new FormData(e.target);
            const res = await fetch('/api/encode', { method: 'POST', body: form });
            const data = await res.json();
            const div = document.getElementById('encodeResult');

            if (data.error) {
                div.innerHTML = '<div class="result error"><strong>Error:</strong> ' + data.error + '</div>';
                return;
            }

            let html = '<div class="result">';
            html += '<strong>Encoded:</strong> ' + data.filename + '<br>';
            html += '<strong>Compression:</strong> ' + data.algorithm + ' (' + data.ratio + ')<br>';
            html += '<strong>Chunks:</strong> ' + data.total_chunks + '<br>';
            html += '</div>';
            html += '<div class="chunk-list">';
            data.chunks.forEach((chunk, i) => {
                html += '<div class="chunk-item">';
                html += '<div><span class="name">Chunk ' + (i+1) + '/' + data.total_chunks + '</span>';
                html += ' <span class="info">' + chunk.chars + ' chars</span></div>';
                html += '<div>';
                html += '<button class="btn btn-sm btn-outline" onclick="copyText(atob(\\''+btoa(chunk.text)+'\\'))">Copy</button> ';
                html += '<a class="btn btn-sm" href="/api/download-chunk?session=' + data.session_id + '&index=' + (i+1) + '">Download</a>';
                html += '</div></div>';
            });
            html += '</div>';
            div.innerHTML = html;
            if (data.total_chunks === 1) showToast('Single chunk — ready to paste!');
        });

        // Handle decode form
        document.getElementById('decodeForm').addEventListener('submit', async (e) => {
            e.preventDefault();
            const form = new FormData(e.target);
            const res = await fetch('/api/decode', { method: 'POST', body: form });
            const div = document.getElementById('decodeResult');

            if (res.headers.get('content-type')?.includes('application/json')) {
                const data = await res.json();
                div.innerHTML = '<div class="result error"><strong>Error:</strong> ' + data.error + '</div>';
            } else {
                const blob = await res.blob();
                const name = res.headers.get('x-filename') || 'decoded_file';
                const url = URL.createObjectURL(blob);
                div.innerHTML = '<div class="result"><strong>Decoded!</strong> <a class="btn btn-sm" href="'+url+'" download="'+name+'">Download: '+name+'</a></div>';
                showToast('File decoded successfully!');
            }
        });
    </script>
</body>
</html>
"""


def create_app() -> Flask:
    """Create and configure the Flask app."""
    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024  # 100MB max upload

    # Temp directory for web operations
    WORK_DIR = Path(tempfile.mkdtemp(prefix='qr_transfer_web_'))

    @app.route('/')
    def index():
        cfg = load_config()
        from utils import get_config_path
        return render_template_string(
            HTML_TEMPLATE,
            config=cfg,
            zstd=ZSTD_AVAILABLE,
            config_path=str(get_config_path()),
        )

    @app.route('/api/encode', methods=['POST'])
    def api_encode():
        if 'file' not in request.files:
            return jsonify({"error": "No file uploaded"}), 400

        f = request.files['file']
        if f.filename == '':
            return jsonify({"error": "No file selected"}), 400

        # Save uploaded file
        upload_path = WORK_DIR / os.path.basename(f.filename)
        f.save(str(upload_path))

        algorithm = request.form.get('algorithm', 'auto')
        chunk_size = int(request.form.get('chunk_size', 40000))
        password = request.form.get('password', '').strip() or None

        try:
            out_dir = WORK_DIR / 'encoded'
            out_dir.mkdir(exist_ok=True)

            files = encode(
                str(upload_path),
                output_dir=str(out_dir),
                password=password,
                algorithm=algorithm,
                chunk_max_chars=chunk_size,
                auto_clipboard=False,
                quiet=True,
            )

            # Read chunks for response
            chunks_data = []
            for fpath in files:
                with open(fpath, 'r') as cf:
                    text = cf.read()
                chunks_data.append({"text": text, "chars": len(text), "path": fpath})

            # Get metadata from first chunk
            from utils import parse_chunk_text
            header, _ = parse_chunk_text(chunks_data[0]["text"])

            return jsonify({
                "filename": f.filename,
                "session_id": header.get("session_id", ""),
                "algorithm": header.get("compression", ""),
                "ratio": f"{header.get('compressed_size', 0) / max(header.get('original_size', 1), 1) * 100:.1f}%",
                "total_chunks": len(chunks_data),
                "chunks": [{"chars": c["chars"], "text": c["text"]} for c in chunks_data],
            })

        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route('/api/download-chunk')
    def download_chunk():
        session = request.args.get('session', '')
        index = request.args.get('index', '1')
        # Find the chunk file
        out_dir = WORK_DIR / 'encoded'
        for f in out_dir.iterdir():
            if f.suffix == '.txt':
                with open(f, 'r') as cf:
                    text = cf.read(500)
                if session in text and f'"chunk_index": {index}' in text:
                    return send_file(str(f), as_attachment=True)
        return "Chunk not found", 404

    @app.route('/api/decode', methods=['POST'])
    def api_decode():
        if 'chunks' not in request.files:
            return jsonify({"error": "No files uploaded"}), 400

        files = request.files.getlist('chunks')
        if not files or files[0].filename == '':
            return jsonify({"error": "No files selected"}), 400

        password = request.form.get('password', '').strip() or None

        # Save chunks to temp folder
        chunks_dir = WORK_DIR / 'decode_chunks'
        chunks_dir.mkdir(exist_ok=True)
        for f in files:
            f.save(str(chunks_dir / os.path.basename(f.filename)))

        try:
            out_dir = WORK_DIR / 'decoded'
            out_dir.mkdir(exist_ok=True)

            result_path = decode(
                str(chunks_dir),
                output_dir=str(out_dir),
                password=password,
                quiet=True,
            )

            if result_path and os.path.exists(result_path):
                response = send_file(result_path, as_attachment=True)
                response.headers['x-filename'] = os.path.basename(result_path)
                return response
            return jsonify({"error": "Decode failed — no output file"}), 500

        except SystemExit:
            return jsonify({"error": "Decode failed — check chunks and password"}), 500
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route('/api/settings', methods=['POST'])
    def api_settings():
        new_config = {
            "compression": {
                "algorithm": request.form.get('algorithm', 'auto'),
                "level": None,
            },
            "output": {
                "chunk_max_chars": int(request.form.get('chunk_max_chars', 40000)),
                "auto_clipboard": request.form.get('auto_clipboard', 'true') == 'true',
                "output_directory": "",
            },
            "encryption": {"enabled": False},
            "ui": {
                "color": True,
                "verbose": request.form.get('verbose', 'true') == 'true',
                "quiet": False,
            },
        }
        save_config(new_config)
        return redirect(url_for('index'))

    return app


if __name__ == "__main__":
    app = create_app()
    print("Starting web UI at http://localhost:8765")
    app.run(host='127.0.0.1', port=8765, debug=False)
