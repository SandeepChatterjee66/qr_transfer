"""
Shared utilities for QR video file transfer.

Features:
- Fountain codes (LT codes) for loss-tolerant encoding
- CRC32 per-chunk integrity verification
- Reed-Solomon error correction layer
- AES-256-GCM encryption
- Per-round compression with adaptive algorithm selection
- Color terminal output and progress bars
- Configuration management
- Frame format with robust parsing
"""

import zlib
import hashlib
import base64
import os
import time
import struct
import uuid
import json
import random
from typing import List, Tuple, Dict, Optional, Set
from dataclasses import dataclass, field
from multiprocessing import cpu_count


# --- Constants ---

# Chunk size in bytes (raw binary before base64)
CHUNK_SIZE = 1500

# QR error correction level (M = ~15% recovery)
ERROR_CORRECTION = 'M'

# Frame timing
FRAME_DURATION_MS = 20  # 50 FPS

# Video resolution
VIDEO_WIDTH = 1920
VIDEO_HEIGHT = 1080

# QR code display size
QR_DISPLAY_SIZE = 600

# Background color (bright green BGR for OpenCV)
BG_COLOR = (34, 139, 34)

# Quiet zone around QR in pixels
QUIET_ZONE = 40

# Frame format markers
START_MARKER = "###START###"
END_MARKER = "###END###"

# Positions per frame (glare avoidance)
POSITIONS_PER_FRAME = 3

# Position anchors (fraction of available space)
POSITION_ANCHORS = [
    (0.05, 0.05),   # Top-left
    (0.5, 0.5),     # Center
    (0.95, 0.95),   # Bottom-right
]

# Fountain code settings
FOUNTAIN_OVERHEAD = 1.5  # Generate 50% more coded blocks than source blocks
FOUNTAIN_SEED_BASE = 42

# Reed-Solomon settings
RS_NSYM = 16  # Number of error correction symbols (can correct up to 8 byte errors)

# Audio sync marker frequency (Hz)
AUDIO_SYNC_FREQ_START = 1000  # 1kHz for start
AUDIO_SYNC_FREQ_END = 2000   # 2kHz for end
AUDIO_SYNC_FREQ_FRAME = 500  # 500Hz tick per frame
AUDIO_SAMPLE_RATE = 44100


# --- Colors (ANSI) ---

class Color:
    """ANSI color codes for terminal output."""
    RESET = "\033[0m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    MAGENTA = "\033[95m"
    CYAN = "\033[96m"
    BOLD = "\033[1m"
    DIM = "\033[2m"

    @staticmethod
    def red(text): return f"{Color.RED}{text}{Color.RESET}"
    @staticmethod
    def green(text): return f"{Color.GREEN}{text}{Color.RESET}"
    @staticmethod
    def yellow(text): return f"{Color.YELLOW}{text}{Color.RESET}"
    @staticmethod
    def blue(text): return f"{Color.BLUE}{text}{Color.RESET}"
    @staticmethod
    def cyan(text): return f"{Color.CYAN}{text}{Color.RESET}"
    @staticmethod
    def magenta(text): return f"{Color.MAGENTA}{text}{Color.RESET}"
    @staticmethod
    def bold(text): return f"{Color.BOLD}{text}{Color.RESET}"
    @staticmethod
    def dim(text): return f"{Color.DIM}{text}{Color.RESET}"


# --- Progress Bar ---

class ProgressBar:
    """ASCII progress bar with ETA."""

    def __init__(self, total: int, prefix: str = "", width: int = 40):
        self.total = max(total, 1)
        self.prefix = prefix
        self.width = width
        self.current = 0
        self.start_time = time.time()

    def update(self, current: int = None, increment: int = 1):
        if current is not None:
            self.current = current
        else:
            self.current += increment

        pct = min(self.current / self.total, 1.0)
        filled = int(self.width * pct)
        bar = "█" * filled + "░" * (self.width - filled)

        elapsed = time.time() - self.start_time
        if 0 < pct < 1.0:
            eta = elapsed / pct * (1 - pct)
            eta_str = f"ETA: {eta:.1f}s"
        elif pct >= 1.0:
            eta_str = f"Done in {elapsed:.1f}s"
        else:
            eta_str = "ETA: --"

        print(f"\r  {self.prefix} [{bar}] {pct*100:.1f}% {eta_str}  ", end="", flush=True)

    def finish(self):
        self.update(self.total)
        print()


# --- Utility Formatters ---

def format_bytes(size: int) -> str:
    """Human-readable byte size."""
    for unit in ['B', 'KB', 'MB', 'GB']:
        if abs(size) < 1024:
            return f"{size:.1f} {unit}" if unit != 'B' else f"{size} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def format_time(ms: float) -> str:
    """Human-readable time from milliseconds."""
    if ms < 1000:
        return f"{ms:.0f}ms"
    elif ms < 60000:
        return f"{ms/1000:.1f}s"
    else:
        return f"{ms/60000:.1f}min"


# --- Compression ---

def compress_file(filepath: str) -> bytes:
    """Read and zlib-compress a file."""
    with open(filepath, 'rb') as f:
        raw = f.read()
    return zlib.compress(raw, level=9)


def decompress_data(data: bytes) -> bytes:
    """Decompress zlib-compressed bytes."""
    return zlib.decompress(data)


# --- Hashing ---

def compute_hash(data: bytes) -> str:
    """Compute SHA-256 hash, return hex."""
    return hashlib.sha256(data).hexdigest()


def compute_md5(data: bytes) -> str:
    """Compute MD5 hash, return hex."""
    return hashlib.md5(data).hexdigest()


def compute_crc32(data: bytes) -> int:
    """Compute CRC32 checksum."""
    return zlib.crc32(data) & 0xFFFFFFFF


def compute_crc32_hex(data: bytes) -> str:
    """Compute CRC32 as hex string."""
    return format(compute_crc32(data), '08x')


# --- Chunking ---

def chunk_data(data: bytes, chunk_size: int = CHUNK_SIZE) -> List[bytes]:
    """Split data into chunks."""
    return [data[i:i + chunk_size] for i in range(0, len(data), chunk_size)]


def reassemble_chunks(chunks_dict: Dict[int, str], total_frames: int) -> bytes:
    """Reassemble chunks from {frame_index: base64_data} dict."""
    data = b''
    for i in range(1, total_frames + 1):
        chunk_b64 = chunks_dict[i]
        data += base64.b64decode(chunk_b64)
    return data


# --- CRC32 Per-Chunk ---

def encode_chunk_with_crc(chunk: bytes) -> bytes:
    """Append CRC32 checksum to chunk for per-chunk verification."""
    crc = compute_crc32(chunk)
    return chunk + struct.pack('<I', crc)


def decode_chunk_with_crc(data: bytes) -> Tuple[bytes, bool]:
    """
    Verify and strip CRC32 from chunk.
    Returns (chunk_data, is_valid).
    """
    if len(data) < 4:
        return data, False
    chunk = data[:-4]
    stored_crc = struct.unpack('<I', data[-4:])[0]
    actual_crc = compute_crc32(chunk)
    return chunk, (stored_crc == actual_crc)


# --- Reed-Solomon Error Correction ---

class ReedSolomon:
    """
    Simple Reed-Solomon encoder/decoder for byte-level error correction.
    Uses the reedsolo library if available, otherwise provides a fallback.
    """

    def __init__(self, nsym: int = RS_NSYM):
        self.nsym = nsym
        self._rs = None
        try:
            import reedsolo
            self._rs = reedsolo.RSCodec(nsym)
        except ImportError:
            pass

    @property
    def available(self) -> bool:
        return self._rs is not None

    def encode(self, data: bytes) -> bytes:
        """Add Reed-Solomon error correction symbols."""
        if self._rs:
            return bytes(self._rs.encode(data))
        # Fallback: no RS, just return data with a marker
        return b'\x00' + data

    def decode(self, data: bytes) -> Tuple[bytes, int]:
        """
        Decode and correct errors.
        Returns (corrected_data, num_errors_corrected).
        """
        if self._rs:
            try:
                decoded = self._rs.decode(data)
                # reedsolo returns (data, rsyn, errata_pos)
                corrected = bytes(decoded[0])
                errors = len(decoded[2]) if len(decoded) > 2 else 0
                return corrected, errors
            except Exception:
                # Uncorrectable
                return data, -1
        # Fallback: strip marker
        if data and data[0:1] == b'\x00':
            return data[1:], 0
        return data, 0


# --- Fountain Codes (LT Codes) ---

@dataclass
class FountainBlock:
    """A single fountain-coded block."""
    block_id: int
    seed: int
    degree: int
    source_indices: List[int]
    data: bytes


class FountainEncoder:
    """
    LT (Luby Transform) fountain code encoder.
    
    Generates an unlimited stream of coded blocks from source data.
    Any sufficient subset of blocks can reconstruct the original.
    """

    def __init__(self, source_blocks: List[bytes], block_size: int):
        self.source_blocks = source_blocks
        self.num_blocks = len(source_blocks)
        self.block_size = block_size
        self.blocks_generated = 0

    def _ideal_soliton(self, k: int) -> List[float]:
        """Ideal soliton distribution for degree selection."""
        probs = [0.0] * k
        probs[0] = 1.0 / k
        for i in range(1, k):
            probs[i] = 1.0 / (i * (i + 1))
        return probs

    def _robust_soliton(self, k: int, c: float = 0.1, delta: float = 0.5) -> List[float]:
        """Robust soliton distribution (better in practice)."""
        import math
        R = c * math.log(k / delta) * math.sqrt(k)
        tau = [0.0] * k
        threshold = int(k / R)
        for i in range(1, k):
            if i < threshold:
                tau[i - 1] = R / (i * k)
            elif i == threshold:
                tau[i - 1] = R * math.log(R / delta) / k

        # Combine with ideal soliton
        ideal = self._ideal_soliton(k)
        combined = [ideal[i] + tau[i] for i in range(k)]
        total = sum(combined)
        return [p / total for p in combined]

    def _select_degree(self, rng: random.Random) -> int:
        """Select degree using robust soliton distribution."""
        if self.num_blocks == 1:
            return 1
        probs = self._robust_soliton(self.num_blocks)
        r = rng.random()
        cumulative = 0.0
        for i, p in enumerate(probs):
            cumulative += p
            if r <= cumulative:
                return i + 1
        return self.num_blocks

    def generate_block(self, block_id: int = None) -> FountainBlock:
        """Generate a single fountain-coded block."""
        if block_id is None:
            block_id = self.blocks_generated

        seed = FOUNTAIN_SEED_BASE + block_id
        rng = random.Random(seed)

        degree = self._select_degree(rng)
        degree = min(degree, self.num_blocks)

        # Select source block indices
        indices = sorted(rng.sample(range(self.num_blocks), degree))

        # XOR the selected source blocks
        result = bytearray(self.block_size)
        for idx in indices:
            block = self.source_blocks[idx]
            # Pad block to block_size if needed
            padded = block + b'\x00' * (self.block_size - len(block))
            for j in range(self.block_size):
                result[j] ^= padded[j]

        self.blocks_generated += 1
        return FountainBlock(
            block_id=block_id,
            seed=seed,
            degree=degree,
            source_indices=indices,
            data=bytes(result),
        )

    def generate_blocks(self, count: int = None) -> List[FountainBlock]:
        """Generate multiple fountain blocks."""
        if count is None:
            count = int(self.num_blocks * FOUNTAIN_OVERHEAD)
        return [self.generate_block(i) for i in range(count)]


class FountainDecoder:
    """
    LT fountain code decoder using belief propagation (peeling).
    
    Can reconstruct original data from any sufficient subset of coded blocks.
    """

    def __init__(self, num_source_blocks: int, block_size: int):
        self.num_source_blocks = num_source_blocks
        self.block_size = block_size
        self.decoded_blocks: Dict[int, bytes] = {}
        self.pending_blocks: List[FountainBlock] = []

    @property
    def complete(self) -> bool:
        return len(self.decoded_blocks) >= self.num_source_blocks

    @property
    def progress(self) -> float:
        return len(self.decoded_blocks) / self.num_source_blocks

    def add_block(self, block: FountainBlock) -> bool:
        """
        Add a received fountain block and attempt decoding.
        Returns True if a new source block was decoded.
        """
        # Remove already-decoded indices from this block
        remaining_indices = [i for i in block.source_indices if i not in self.decoded_blocks]

        if not remaining_indices:
            return False  # Block is redundant

        # XOR out known blocks
        data = bytearray(block.data)
        for idx in block.source_indices:
            if idx in self.decoded_blocks:
                known = self.decoded_blocks[idx]
                padded = known + b'\x00' * (self.block_size - len(known))
                for j in range(self.block_size):
                    data[j] ^= padded[j]

        if len(remaining_indices) == 1:
            # Solved! This gives us a source block directly
            self.decoded_blocks[remaining_indices[0]] = bytes(data)
            # Try to resolve pending blocks
            self._propagate()
            return True
        else:
            # Store for later resolution
            self.pending_blocks.append(FountainBlock(
                block_id=block.block_id,
                seed=block.seed,
                degree=len(remaining_indices),
                source_indices=remaining_indices,
                data=bytes(data),
            ))
            return False

    def _propagate(self):
        """Belief propagation: resolve pending blocks using newly decoded blocks."""
        changed = True
        while changed:
            changed = False
            new_pending = []
            for block in self.pending_blocks:
                remaining = [i for i in block.source_indices if i not in self.decoded_blocks]
                if not remaining:
                    continue
                if len(remaining) == 1:
                    # Can solve
                    data = bytearray(block.data)
                    for idx in block.source_indices:
                        if idx in self.decoded_blocks and idx != remaining[0]:
                            known = self.decoded_blocks[idx]
                            padded = known + b'\x00' * (self.block_size - len(known))
                            for j in range(self.block_size):
                                data[j] ^= padded[j]
                    self.decoded_blocks[remaining[0]] = bytes(data)
                    changed = True
                else:
                    # Update block's remaining indices and data
                    data = bytearray(block.data)
                    for idx in block.source_indices:
                        if idx not in remaining and idx in self.decoded_blocks:
                            known = self.decoded_blocks[idx]
                            padded = known + b'\x00' * (self.block_size - len(known))
                            for j in range(self.block_size):
                                data[j] ^= padded[j]
                    new_pending.append(FountainBlock(
                        block_id=block.block_id,
                        seed=block.seed,
                        degree=len(remaining),
                        source_indices=remaining,
                        data=bytes(data),
                    ))
            self.pending_blocks = new_pending

    def get_result(self) -> bytes:
        """Get the decoded data (concatenated source blocks in order)."""
        result = b''
        for i in range(self.num_source_blocks):
            result += self.decoded_blocks.get(i, b'\x00' * self.block_size)
        return result


# --- Encryption (AES-256-GCM) ---

def encrypt_data(data: bytes, password: str) -> bytes:
    """Encrypt with AES-256-GCM. Returns salt(16) + nonce(12) + ciphertext+tag."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        from cryptography.hazmat.primitives import hashes
    except ImportError:
        raise ImportError("Encryption requires 'cryptography' package: pip install cryptography")

    salt = os.urandom(16)
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=480000)
    key = kdf.derive(password.encode('utf-8'))
    nonce = os.urandom(12)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, data, None)
    return salt + nonce + ciphertext


def decrypt_data(data: bytes, password: str) -> bytes:
    """Decrypt AES-256-GCM. Input: salt(16) + nonce(12) + ciphertext+tag."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        from cryptography.hazmat.primitives import hashes
    except ImportError:
        raise ImportError("Decryption requires 'cryptography' package: pip install cryptography")

    salt = data[:16]
    nonce = data[16:28]
    ciphertext = data[28:]
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=480000)
    key = kdf.derive(password.encode('utf-8'))
    aesgcm = AESGCM(key)
    return aesgcm.decrypt(nonce, ciphertext, None)


# --- Frame Format ---

def encode_start_frame(session_id: str, total_frames: int, file_hash: str,
                       filename: str, use_fountain: bool = False,
                       num_source_blocks: int = 0,
                       use_rs: bool = False) -> str:
    """Create START marker payload."""
    parts = [START_MARKER, session_id, str(total_frames), file_hash, filename]
    if use_fountain:
        parts.append(f"FTN:{num_source_blocks}")
    if use_rs:
        parts.append("RS:1")
    return "|".join(parts)


def encode_end_frame(session_id: str) -> str:
    """Create END marker payload."""
    return f"{END_MARKER}|{session_id}"


def encode_data_frame(frame_idx: int, total_frames: int, chunk: bytes,
                      include_crc: bool = True) -> str:
    """
    Encode a data chunk into frame payload.
    Optionally includes CRC32 for per-frame verification.
    """
    if include_crc:
        crc = compute_crc32_hex(chunk)
        b64 = base64.b64encode(chunk).decode('ascii')
        return f"D|{frame_idx}|{total_frames}|{crc}|{b64}"
    else:
        b64 = base64.b64encode(chunk).decode('ascii')
        return f"D|{frame_idx}|{total_frames}|{b64}"


def encode_fountain_frame(block_id: int, total_source: int, block: FountainBlock) -> str:
    """Encode a fountain-coded block into frame payload."""
    crc = compute_crc32_hex(block.data)
    b64 = base64.b64encode(block.data).decode('ascii')
    indices_str = ",".join(str(i) for i in block.source_indices)
    return f"F|{block_id}|{total_source}|{block.degree}|{indices_str}|{crc}|{b64}"


def parse_frame_payload(payload: str) -> dict:
    """
    Parse a decoded QR payload into structured dict.
    
    Returns one of:
        {"type": "start", ...}
        {"type": "end", ...}
        {"type": "data", "frame_idx":..., "total_frames":..., "crc":..., "chunk_b64":...}
        {"type": "fountain", "block_id":..., "total_source":..., "degree":..., "indices":..., "crc":..., "data_b64":...}
        {"type": "unknown"}
    """
    if payload.startswith(START_MARKER):
        parts = payload.split("|")
        if len(parts) >= 5:
            result = {
                "type": "start",
                "session_id": parts[1],
                "total_frames": int(parts[2]),
                "hash": parts[3],
                "filename": parts[4],
                "use_fountain": False,
                "num_source_blocks": 0,
                "use_rs": False,
            }
            for extra in parts[5:]:
                if extra.startswith("FTN:"):
                    result["use_fountain"] = True
                    result["num_source_blocks"] = int(extra[4:])
                elif extra == "RS:1":
                    result["use_rs"] = True
            return result

    elif payload.startswith(END_MARKER):
        parts = payload.split("|")
        if len(parts) >= 2:
            return {"type": "end", "session_id": parts[1]}

    elif payload.startswith("D|"):
        parts = payload.split("|", 4)
        if len(parts) == 5:
            # New format with CRC: D|idx|total|crc|b64
            return {
                "type": "data",
                "frame_idx": int(parts[1]),
                "total_frames": int(parts[2]),
                "crc": parts[3],
                "chunk_b64": parts[4],
            }
        elif len(parts) == 4:
            # Legacy format without CRC: D|idx|total|b64
            return {
                "type": "data",
                "frame_idx": int(parts[1]),
                "total_frames": int(parts[2]),
                "crc": None,
                "chunk_b64": parts[3],
            }

    elif payload.startswith("F|"):
        parts = payload.split("|", 6)
        if len(parts) == 7:
            return {
                "type": "fountain",
                "block_id": int(parts[1]),
                "total_source": int(parts[2]),
                "degree": int(parts[3]),
                "indices": [int(x) for x in parts[4].split(",")],
                "crc": parts[5],
                "data_b64": parts[6],
            }

    return {"type": "unknown"}


# --- Session & Position ---

def generate_session_id() -> str:
    """Generate short unique session ID."""
    return uuid.uuid4().hex[:12]


def get_qr_position(position_index: int, video_width: int, video_height: int, qr_size: int) -> Tuple[int, int]:
    """Calculate top-left (x, y) for QR placement."""
    anchor_x, anchor_y = POSITION_ANCHORS[position_index]
    center_x = int(anchor_x * video_width)
    center_y = int(anchor_y * video_height)
    x = center_x - qr_size // 2
    y = center_y - qr_size // 2
    x = max(0, min(x, video_width - qr_size))
    y = max(0, min(y, video_height - qr_size))
    return (x, y)


# --- Audio Sync Markers ---

def generate_tone(frequency: float, duration_ms: float, sample_rate: int = AUDIO_SAMPLE_RATE) -> bytes:
    """Generate a sine wave tone as raw PCM bytes (16-bit signed, mono)."""
    import math
    num_samples = int(sample_rate * duration_ms / 1000)
    samples = []
    for i in range(num_samples):
        t = i / sample_rate
        value = int(32767 * 0.8 * math.sin(2 * math.pi * frequency * t))
        samples.append(struct.pack('<h', value))
    return b''.join(samples)


def generate_sync_audio(total_frames: int, frame_duration_ms: float = FRAME_DURATION_MS) -> bytes:
    """
    Generate complete audio track with sync markers.
    - Start: 1kHz tone for 200ms
    - Per frame: 500Hz click (5ms)
    - End: 2kHz tone for 200ms
    """
    audio = b''

    # Start tone
    audio += generate_tone(AUDIO_SYNC_FREQ_START, 200)

    # Per-frame ticks
    silence_per_frame = int(AUDIO_SAMPLE_RATE * frame_duration_ms / 1000) * 2  # 16-bit = 2 bytes per sample
    tick = generate_tone(AUDIO_SYNC_FREQ_FRAME, 5)
    silence_duration = (frame_duration_ms - 5)  # ms of silence after tick
    silence = b'\x00' * int(AUDIO_SAMPLE_RATE * silence_duration / 1000 * 2)

    for _ in range(total_frames):
        audio += tick + silence

    # End tone
    audio += generate_tone(AUDIO_SYNC_FREQ_END, 200)

    return audio


# --- Config ---

DEFAULT_VIDEO_CONFIG = {
    "chunk_size": CHUNK_SIZE,
    "frame_duration_ms": FRAME_DURATION_MS,
    "video_width": VIDEO_WIDTH,
    "video_height": VIDEO_HEIGHT,
    "qr_display_size": QR_DISPLAY_SIZE,
    "error_correction": ERROR_CORRECTION,
    "positions_per_frame": POSITIONS_PER_FRAME,
    "use_fountain": False,
    "fountain_overhead": FOUNTAIN_OVERHEAD,
    "use_reed_solomon": False,
    "use_encryption": False,
    "use_audio_sync": False,
    "verbose": True,
    "color": True,
    "fullscreen_player": False,
    "parallel_workers": min(cpu_count(), 8),
}

VIDEO_CONFIG_PATH = os.path.expanduser("~/.qr_transfer_video.json")


def load_video_config() -> dict:
    """Load video config or return defaults."""
    config = DEFAULT_VIDEO_CONFIG.copy()
    if os.path.exists(VIDEO_CONFIG_PATH):
        try:
            with open(VIDEO_CONFIG_PATH, 'r') as f:
                config.update(json.load(f))
        except Exception:
            pass
    return config


def save_video_config(config: dict):
    """Save video config."""
    with open(VIDEO_CONFIG_PATH, 'w') as f:
        json.dump(config, f, indent=2)
