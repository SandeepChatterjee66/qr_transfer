"""
Core utilities for text-based file transfer v4.

New in v4:
- Base85 encoding (25% more efficient than base64)
- Reed-Solomon per-chunk (self-healing corrupted text)
- Pre-compression deduplication
- Streaming compression for large files
- Compression benchmark cache
- Chunk size auto-tuning (clipboard detection)
- QR code generation per chunk
"""

import zlib
import lzma
import bz2
import hashlib
import base64
import os
import sys
import time
import uuid
import json
import struct
import platform
import subprocess
import tempfile
from pathlib import Path
from typing import Tuple, List, Dict, Optional, Any
from dataclasses import dataclass, field

# Optional imports
try:
    import zstandard as zstd
    ZSTD_AVAILABLE = True
except ImportError:
    ZSTD_AVAILABLE = False

try:
    import reedsolo
    RS_AVAILABLE = True
except ImportError:
    RS_AVAILABLE = False

try:
    import qrcode
    QR_AVAILABLE = True
except ImportError:
    QR_AVAILABLE = False

# --- Constants ---

FORMAT_VERSION = "4.0"
HEADER_SEPARATOR = "\n───DATA───\n"
DEFAULT_CHUNK_MAX_CHARS = 40_000
ZSTD_DEFAULT_LEVEL = 19
ZLIB_DEFAULT_LEVEL = 9
LZMA_DEFAULT_PRESET = 9
BZ2_DEFAULT_LEVEL = 9
RS_NSYM = 32  # Reed-Solomon symbols (can correct up to 16 byte errors per chunk)
BENCHMARK_CACHE_FILE = ".compression_cache.json"
DEDUP_BLOCK_SIZE = 4096  # Block size for deduplication


# --- Colors ---

class Color:
    RESET = "\033[0m"; RED = "\033[91m"; GREEN = "\033[92m"
    YELLOW = "\033[93m"; BLUE = "\033[94m"; MAGENTA = "\033[95m"
    CYAN = "\033[96m"; BOLD = "\033[1m"; DIM = "\033[2m"

    @staticmethod
    def red(t): return f"\033[91m{t}\033[0m"
    @staticmethod
    def green(t): return f"\033[92m{t}\033[0m"
    @staticmethod
    def yellow(t): return f"\033[93m{t}\033[0m"
    @staticmethod
    def blue(t): return f"\033[94m{t}\033[0m"
    @staticmethod
    def cyan(t): return f"\033[96m{t}\033[0m"
    @staticmethod
    def magenta(t): return f"\033[95m{t}\033[0m"
    @staticmethod
    def bold(t): return f"\033[1m{t}\033[0m"
    @staticmethod
    def dim(t): return f"\033[2m{t}\033[0m"


# --- Progress ---

class ProgressBar:
    def __init__(self, total: int, prefix: str = "", width: int = 40):
        self.total = max(total, 1)
        self.prefix = prefix
        self.width = width
        self.current = 0
        self.start_time = time.time()

    def update(self, current: int = None):
        self.current = current if current is not None else self.current + 1
        pct = min(self.current / self.total, 1.0)
        filled = int(self.width * pct)
        bar = "█" * filled + "░" * (self.width - filled)
        elapsed = time.time() - self.start_time
        eta = (elapsed / pct * (1 - pct)) if 0 < pct < 1 else 0
        eta_s = f"ETA {eta:.1f}s" if pct < 1 else f"in {elapsed:.1f}s"
        print(f"\r  {self.prefix} [{bar}] {pct*100:.0f}% {eta_s}  ", end="", flush=True)

    def finish(self):
        self.update(self.total)
        print()


# --- Formatters ---

def fmt_bytes(size: int) -> str:
    for unit in ['B', 'KB', 'MB', 'GB']:
        if abs(size) < 1024:
            return f"{size:.1f} {unit}" if unit != 'B' else f"{size} {unit}"
        size /= 1024
    return f"{size:.1f} TB"

def fmt_time(ms: float) -> str:
    if ms < 1000: return f"{ms:.0f}ms"
    if ms < 60000: return f"{ms/1000:.1f}s"
    return f"{ms/60000:.1f}min"


# --- Hashing ---

def md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()

def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def short_hash(data: bytes, length: int = 8) -> str:
    """Short hash for filenames (first N chars of md5)."""
    return hashlib.md5(data).hexdigest()[:length]


# --- Base85 Encoding (25% more efficient than base64) ---

def encode_b85(data: bytes) -> str:
    """Encode binary data as ASCII85/base85 string. 25% more space-efficient than base64."""
    return base64.b85encode(data).decode('ascii')

def decode_b85(text: str) -> bytes:
    """Decode base85 string back to bytes."""
    return base64.b85decode(text.encode('ascii'))

def encode_b64(data: bytes) -> str:
    """Fallback base64 encoding."""
    return base64.b64encode(data).decode('ascii')

def decode_b64(text: str) -> bytes:
    """Fallback base64 decoding."""
    return base64.b64decode(text.encode('ascii'))


# --- Reed-Solomon Per-Chunk ---

class RSCodec:
    """Reed-Solomon encoder/decoder for per-chunk error correction."""

    def __init__(self, nsym: int = RS_NSYM):
        self.nsym = nsym
        self._codec = None
        if RS_AVAILABLE:
            self._codec = reedsolo.RSCodec(nsym)

    @property
    def available(self) -> bool:
        return self._codec is not None

    def encode(self, data: bytes) -> bytes:
        """Add RS parity bytes. Output is data + parity."""
        if self._codec:
            return bytes(self._codec.encode(data))
        return data  # No-op if unavailable

    def decode(self, data: bytes) -> Tuple[bytes, int]:
        """
        Decode and repair errors.
        Returns (original_data, errors_corrected). errors_corrected=-1 if uncorrectable.
        """
        if self._codec:
            try:
                decoded = self._codec.decode(data)
                original = bytes(decoded[0])
                errors = len(decoded[2]) if len(decoded) > 2 else 0
                return original, errors
            except reedsolo.ReedSolomonError:
                return data[:len(data) - self.nsym], -1
        return data, 0


# --- Pre-Compression Deduplication ---

def deduplicate(data: bytes, block_size: int = DEDUP_BLOCK_SIZE) -> Tuple[bytes, dict]:
    """
    Detect repeated blocks and deduplicate before compression.
    Returns (deduplicated_payload, dedup_metadata).
    
    Format: header(4 bytes num_unique) + unique_blocks + index_map
    """
    num_blocks = -(-len(data) // block_size)  # ceil div
    blocks = [data[i*block_size:(i+1)*block_size] for i in range(num_blocks)]
    
    # Find unique blocks
    unique_map = {}  # hash -> (index_in_unique_list, block_data)
    block_indices = []  # For each block in original, which unique index it maps to
    unique_blocks = []
    
    for block in blocks:
        h = hashlib.md5(block).digest()
        if h not in unique_map:
            unique_map[h] = len(unique_blocks)
            unique_blocks.append(block)
        block_indices.append(unique_map[h])
    
    dedup_ratio = len(unique_blocks) / num_blocks if num_blocks > 0 else 1.0
    
    # Only deduplicate if we save > 10%
    if dedup_ratio > 0.9:
        return data, {"deduplicated": False}
    
    # Pack: num_unique(4) + block_size(4) + original_len(4) + 
    #        [unique_block_len(4) + unique_block_data]... + 
    #        num_indices(4) + [index(2)]...
    packed = struct.pack('<III', len(unique_blocks), block_size, len(data))
    for ub in unique_blocks:
        packed += struct.pack('<I', len(ub)) + ub
    packed += struct.pack('<I', len(block_indices))
    for idx in block_indices:
        packed += struct.pack('<H', idx)
    
    meta = {
        "deduplicated": True,
        "original_blocks": num_blocks,
        "unique_blocks": len(unique_blocks),
        "ratio": f"{dedup_ratio*100:.1f}%",
    }
    return packed, meta


def undeduplicate(packed: bytes) -> bytes:
    """Reverse deduplication."""
    offset = 0
    num_unique, block_size, original_len = struct.unpack('<III', packed[offset:offset+12])
    offset += 12
    
    unique_blocks = []
    for _ in range(num_unique):
        blen = struct.unpack('<I', packed[offset:offset+4])[0]
        offset += 4
        unique_blocks.append(packed[offset:offset+blen])
        offset += blen
    
    num_indices = struct.unpack('<I', packed[offset:offset+4])[0]
    offset += 4
    
    blocks = []
    for _ in range(num_indices):
        idx = struct.unpack('<H', packed[offset:offset+2])[0]
        offset += 2
        blocks.append(unique_blocks[idx])
    
    result = b''.join(blocks)
    return result[:original_len]


# --- Compression Engine ---

@dataclass
class CompressionResult:
    data: bytes
    algorithm: str
    level: int
    original_size: int
    compressed_size: int
    ratio: float
    time_ms: float


def compress(data: bytes, algorithm: str = "auto", level: int = None,
             quiet: bool = False) -> CompressionResult:
    """Compress data with specified or best algorithm."""
    if algorithm == "auto":
        return _auto_compress(data, quiet=quiet)
    start = time.time()
    if algorithm == "zstd":
        if not ZSTD_AVAILABLE:
            raise RuntimeError("zstd unavailable. Install: pip install zstandard")
        lvl = level or ZSTD_DEFAULT_LEVEL
        compressed = zstd.ZstdCompressor(level=lvl).compress(data)
    elif algorithm == "zlib":
        lvl = level or ZLIB_DEFAULT_LEVEL
        compressed = zlib.compress(data, lvl)
    elif algorithm == "lzma":
        lvl = level or LZMA_DEFAULT_PRESET
        compressed = lzma.compress(data, preset=lvl)
    elif algorithm == "bz2":
        lvl = level or BZ2_DEFAULT_LEVEL
        compressed = bz2.compress(data, compresslevel=lvl)
    else:
        raise ValueError(f"Unknown algorithm: {algorithm}")
    elapsed = (time.time() - start) * 1000
    return CompressionResult(
        data=compressed, algorithm=algorithm, level=lvl,
        original_size=len(data), compressed_size=len(compressed),
        ratio=len(compressed)/len(data) if len(data) > 0 else 0, time_ms=elapsed,
    )


def _auto_compress(data: bytes, quiet: bool = False) -> CompressionResult:
    """Try all algorithms, pick smallest. Uses cache for repeated patterns."""
    cached = _load_benchmark_cache(len(data))
    if cached:
        try:
            result = compress(data, algorithm=cached, quiet=True)
            if not quiet:
                print(f"    {Color.dim(f'(cached winner: {cached})')}")
            return result
        except Exception:
            pass

    algorithms = []
    if ZSTD_AVAILABLE:
        algorithms.append(("zstd", ZSTD_DEFAULT_LEVEL))
    algorithms.extend([("zlib", ZLIB_DEFAULT_LEVEL), ("lzma", LZMA_DEFAULT_PRESET), ("bz2", BZ2_DEFAULT_LEVEL)])

    candidates = []
    for algo, lvl in algorithms:
        try:
            result = compress(data, algorithm=algo, level=lvl, quiet=True)
            candidates.append(result)
            if not quiet:
                print(f"    {algo:6s} (lvl {lvl:2d}): {fmt_bytes(result.compressed_size):>10s} "
                      f"({result.ratio*100:.1f}%) [{fmt_time(result.time_ms)}]")
        except Exception:
            continue

    if not candidates:
        raise RuntimeError("No compression algorithm available")
    best = min(candidates, key=lambda r: r.compressed_size)
    if not quiet:
        print(f"    {Color.green('→')} Best: {Color.bold(best.algorithm)} ({best.ratio*100:.1f}%)")
    _save_benchmark_cache(len(data), best.algorithm)
    return best


def compress_streaming(filepath: str, algorithm: str = "zstd",
                       level: int = None) -> bytes:
    """
    Streaming compression for large files (>50MB).
    Reads file in chunks to avoid loading entirely into memory.
    """
    if algorithm == "zstd" and ZSTD_AVAILABLE:
        lvl = level or ZSTD_DEFAULT_LEVEL
        cctx = zstd.ZstdCompressor(level=lvl)
        chunks = []
        with open(filepath, 'rb') as f:
            with cctx.stream_reader(f) as reader:
                while True:
                    chunk = reader.read(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
        return b''.join(chunks)
    else:
        # Fallback: read all and compress
        with open(filepath, 'rb') as f:
            data = f.read()
        result = compress(data, algorithm=algorithm, level=level, quiet=True)
        return result.data


def decompress(data: bytes, algorithm: str) -> bytes:
    """Decompress. Algorithm read from chunk metadata — never guesses."""
    if algorithm == "zstd":
        if not ZSTD_AVAILABLE:
            raise RuntimeError("zstd unavailable. Install: pip install zstandard")
        return zstd.ZstdDecompressor().decompress(data)
    elif algorithm == "zlib":
        return zlib.decompress(data)
    elif algorithm == "lzma":
        return lzma.decompress(data)
    elif algorithm == "bz2":
        return bz2.decompress(data)
    raise ValueError(f"Unknown algorithm: {algorithm}")


# --- Benchmark Cache ---

def _get_cache_path() -> Path:
    return Path(__file__).parent / BENCHMARK_CACHE_FILE

def _load_benchmark_cache(data_size: int) -> Optional[str]:
    """Load cached best algorithm for a given size range."""
    path = _get_cache_path()
    if not path.exists():
        return None
    try:
        with open(path) as f:
            cache = json.load(f)
        # Match by size bucket (nearest power of 2)
        bucket = str(1 << (data_size.bit_length()))
        return cache.get(bucket)
    except Exception:
        return None

def _save_benchmark_cache(data_size: int, algorithm: str):
    """Save winning algorithm for size bucket."""
    path = _get_cache_path()
    cache = {}
    if path.exists():
        try:
            with open(path) as f:
                cache = json.load(f)
        except Exception:
            pass
    bucket = str(1 << (data_size.bit_length()))
    cache[bucket] = algorithm
    try:
        with open(path, 'w') as f:
            json.dump(cache, f)
    except Exception:
        pass


# --- Encryption ---

def encrypt(data: bytes, password: str) -> bytes:
    """AES-256-GCM. Returns salt(16)+nonce(12)+ciphertext+tag."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        from cryptography.hazmat.primitives import hashes
    except ImportError:
        raise ImportError("Install cryptography: pip install cryptography")
    salt = os.urandom(16)
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=480000)
    key = kdf.derive(password.encode())
    nonce = os.urandom(12)
    return salt + nonce + AESGCM(key).encrypt(nonce, data, None)

def decrypt(data: bytes, password: str) -> bytes:
    """AES-256-GCM decryption."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        from cryptography.hazmat.primitives import hashes
    except ImportError:
        raise ImportError("Install cryptography: pip install cryptography")
    salt, nonce, ct = data[:16], data[16:28], data[28:]
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=480000)
    key = kdf.derive(password.encode())
    return AESGCM(key).decrypt(nonce, ct, None)


# --- Chunk Format ---

def build_chunk_header(session_id: str, filename: str, chunk_index: int,
                       total_chunks: int, algorithm: str, level: int,
                       original_size: int, compressed_size: int,
                       chunk_offset: int, chunk_raw: bytes,
                       md5_original: str, sha256_original: str,
                       encrypted: bool = False, deduplicated: bool = False,
                       encoding: str = "base85", rs_protected: bool = False) -> dict:
    """Build self-describing chunk header."""
    return {
        "version": FORMAT_VERSION,
        "session_id": session_id,
        "filename": filename,
        "chunk_index": chunk_index,
        "total_chunks": total_chunks,
        "compression": algorithm,
        "compression_level": level,
        "encoding": encoding,
        "rs_protected": rs_protected,
        "original_size": original_size,
        "compressed_size": compressed_size,
        "chunk_offset": chunk_offset,
        "chunk_size": len(chunk_raw),
        "md5_original": md5_original,
        "sha256_original": sha256_original,
        "md5_chunk": md5(chunk_raw),
        "encrypted": encrypted,
        "deduplicated": deduplicated,
    }


def format_chunk_text(header: dict, chunk_data: bytes) -> str:
    """Format chunk as text: JSON header + separator + encoded payload."""
    header_json = json.dumps(header, indent=2)
    encoding = header.get("encoding", "base85")
    if encoding == "base85":
        encoded = encode_b85(chunk_data)
        # Wrap at 76 chars for readability
        wrapped = "\n".join(encoded[i:i+76] for i in range(0, len(encoded), 76))
    else:
        encoded = encode_b64(chunk_data)
        wrapped = "\n".join(encoded[i:i+76] for i in range(0, len(encoded), 76))
    return header_json + HEADER_SEPARATOR + wrapped


def parse_chunk_text(text: str) -> Tuple[dict, bytes]:
    """Parse chunk text back into (header, raw_bytes)."""
    if HEADER_SEPARATOR not in text:
        raise ValueError("Invalid chunk: missing ───DATA─── separator")
    header_str, data_str = text.split(HEADER_SEPARATOR, 1)
    try:
        header = json.loads(header_str.strip())
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid chunk header: {e}")
    
    clean = "".join(data_str.split())
    encoding = header.get("encoding", "base85")
    try:
        if encoding == "base85":
            raw = decode_b85(clean)
        else:
            raw = decode_b64(clean)
    except Exception as e:
        raise ValueError(f"Invalid encoded data: {e}")
    return header, raw


# --- Clipboard ---

def copy_to_clipboard(text: str) -> bool:
    """Copy to system clipboard."""
    system = platform.system()
    try:
        if system == "Darwin":
            p = subprocess.Popen(['pbcopy'], stdin=subprocess.PIPE)
            p.communicate(text.encode('utf-8'))
            return p.returncode == 0
        elif system == "Linux":
            for cmd in [['xclip', '-selection', 'clipboard'], ['xsel', '--clipboard', '--input']]:
                try:
                    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
                    p.communicate(text.encode('utf-8'))
                    if p.returncode == 0: return True
                except FileNotFoundError:
                    continue
        elif system == "Windows":
            p = subprocess.Popen(['clip'], stdin=subprocess.PIPE)
            p.communicate(text.encode('utf-8'))
            return p.returncode == 0
    except Exception:
        pass
    return False


def detect_clipboard_limit() -> int:
    """
    Attempt to detect clipboard size limit by testing a copy.
    Returns max chars the clipboard can hold, or default.
    """
    system = platform.system()
    # Test with increasing sizes
    test_sizes = [100_000, 50_000, 25_000]
    for size in test_sizes:
        test_text = "A" * size
        if copy_to_clipboard(test_text):
            return size
    return DEFAULT_CHUNK_MAX_CHARS


# --- QR Code Generation ---

def generate_chunk_qr(chunk_text: str, output_path: str) -> bool:
    """Generate a QR code image for a chunk's text content."""
    if not QR_AVAILABLE:
        return False
    try:
        # QR can't hold the full chunk — generate a QR with the download info
        # For small chunks (<3KB), encode the actual data
        if len(chunk_text) <= 2953:
            qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L)
            qr.add_data(chunk_text)
        else:
            # For large chunks, encode just the header (metadata)
            header_part = chunk_text.split(HEADER_SEPARATOR)[0]
            qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M)
            qr.add_data(header_part)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        img.save(output_path)
        return True
    except Exception:
        return False


# --- Session & Misc ---

def new_session_id() -> str:
    return uuid.uuid4().hex[:12]


# --- Chunk Count Preview ---

def estimate_chunks(file_size: int, chunk_max_chars: int = DEFAULT_CHUNK_MAX_CHARS,
                    encoding: str = "base85") -> dict:
    """
    Estimate how many chunks a file will produce WITHOUT actually encoding.
    Useful for showing the user before they commit.
    """
    # Assume ~60% compression ratio (conservative)
    estimated_compressed = int(file_size * 0.6)
    
    # base85: 4 bytes → 5 chars; base64: 3 bytes → 4 chars
    if encoding == "base85":
        chars_per_byte = 5 / 4  # 1.25
    else:
        chars_per_byte = 4 / 3  # 1.333

    # Overhead: header ~500 chars, line wraps ~2%
    header_overhead = 500
    usable_chars = chunk_max_chars - header_overhead
    bytes_per_chunk = int(usable_chars / chars_per_byte / 1.02)
    
    total_chunks = max(1, -(-estimated_compressed // bytes_per_chunk))
    total_text_chars = int(estimated_compressed * chars_per_byte * 1.02) + header_overhead * total_chunks
    
    return {
        "estimated_chunks": total_chunks,
        "estimated_text_chars": total_text_chars,
        "estimated_compressed_size": estimated_compressed,
        "chars_per_chunk": chunk_max_chars,
        "encoding": encoding,
    }


# --- YAML Config ---

DEFAULT_CONFIG = {
    "compression": {"algorithm": "auto", "level": None},
    "output": {"chunk_max_chars": 40000, "auto_clipboard": True, "output_directory": ""},
    "encoding": {"format": "base85"},  # base85 or base64
    "reed_solomon": {"enabled": True},
    "deduplication": {"enabled": True},
    "encryption": {"enabled": False},
    "qr_codes": {"enabled": False},
    "ui": {"color": True, "verbose": True, "quiet": False},
}

CONFIG_FILENAME = "config.yaml"

def get_config_path() -> Path:
    return Path(__file__).parent / CONFIG_FILENAME

def load_config() -> dict:
    config_path = get_config_path()
    if not config_path.exists():
        save_config(DEFAULT_CONFIG)
        return _flatten(DEFAULT_CONFIG)
    try:
        import yaml
        with open(config_path) as f:
            raw = yaml.safe_load(f) or {}
        return _flatten(raw)
    except ImportError:
        return _flatten(DEFAULT_CONFIG)

def save_config(config: dict):
    config_path = get_config_path()
    try:
        import yaml
        # Ensure structure
        structured = {}
        for section, values in DEFAULT_CONFIG.items():
            structured[section] = {}
            for key, val in values.items():
                if section in config and isinstance(config[section], dict):
                    structured[section][key] = config[section].get(key, val)
                elif key in config:
                    structured[section][key] = config[key]
                else:
                    structured[section][key] = val

        header = """# ═══════════════════════════════════════════════
# Text Transfer v4 Configuration
# ═══════════════════════════════════════════════
# algorithm: auto | zstd | zlib | lzma | bz2
# encoding.format: base85 (25% more efficient) | base64 (wider compatibility)
# reed_solomon.enabled: true = add error correction bytes per chunk
# deduplication.enabled: true = detect repeated blocks before compressing
# qr_codes.enabled: true = generate QR image per chunk
# ═══════════════════════════════════════════════

"""
        with open(config_path, 'w') as f:
            f.write(header + yaml.dump(structured, default_flow_style=False, sort_keys=False))
    except ImportError:
        with open(config_path.with_suffix('.json'), 'w') as f:
            json.dump(config, f, indent=2)

def _flatten(raw: dict) -> dict:
    flat = {}
    for section, values in raw.items():
        if isinstance(values, dict):
            for k, v in values.items():
                flat[k] = v
        else:
            flat[section] = values
    return flat

def ensure_config_exists():
    if not get_config_path().exists():
        save_config(DEFAULT_CONFIG)
