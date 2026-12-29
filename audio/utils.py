"""
Audio Transfer — Core utilities with dual-mode support.

MODES:
  FAST (default): OFDM, ~3.8 KB/s raw (~2.9 KB/s after CRC and Reed-Solomon)
    - 112 data subcarriers + 16 pilots, 16-QAM modulation
    - 512-sample FFT + 128-sample cyclic prefix = 640 samples per symbol (~14.5ms)
    - 112 × 4 bits / 14.5ms ≈ 31 kbps ≈ 3.8 KB/s raw
    - With compression: higher effective rate for compressible files
    - Single pass + heavy RS

  RELIABLE: MFSK — ~100 B/s, good for very noisy/far environments
    - 8 channels × 16-FSK, 40ms symbols
    - Multiple loops + majority voting
    - Works at 3-5 meters, tolerates significant noise

Both share: compression, RS coding, CRC, chirp sync.
"""

import math
import struct
import hashlib
import zlib
import numpy as np
from typing import List, Tuple, Optional
from dataclasses import dataclass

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


# ═══════════════════════════════════════════
# SHARED CONSTANTS
# ═══════════════════════════════════════════

SAMPLE_RATE = 44100
RS_NSYM = 32
RS_DATA_SIZE = 223
PACKET_SIZE = 32
CRC_SIZE = 4

# Chirp sync
CHIRP_DURATION_MS = 150
CHIRP_SAMPLES = int(SAMPLE_RATE * CHIRP_DURATION_MS / 1000)
CHIRP_START_FREQ = 500
CHIRP_END_FREQ = 8000
GUARD_MS = 30
GUARD_SAMPLES = int(SAMPLE_RATE * GUARD_MS / 1000)

# Mode identifiers
MODE_FAST = "fast"
MODE_RELIABLE = "reliable"

# ═══════════════════════════════════════════
# OFDM (FAST MODE) CONSTANTS
# ═══════════════════════════════════════════

OFDM_NFFT = 512               # FFT size
OFDM_NUM_CARRIERS = 128       # Data-carrying subcarriers
OFDM_BITS_PER_CARRIER = 4    # 16-QAM (4 bits per symbol per carrier)
OFDM_CP_RATIO = 0.25          # Cyclic prefix = 25% of symbol
OFDM_CP_SAMPLES = OFDM_NFFT // 4   # 128 samples
OFDM_SYMBOL_SAMPLES = OFDM_NFFT + OFDM_CP_SAMPLES  # 640 samples total
OFDM_SYMBOL_MS = OFDM_SYMBOL_SAMPLES / SAMPLE_RATE * 1000  # ~14.5ms

# Subcarrier indices (skip DC and high frequencies)
# Use bins 8–135 (128 carriers), maps to ~690Hz – 11.6kHz at 44.1kHz/512
OFDM_CARRIER_START = 8
OFDM_CARRIER_END = OFDM_CARRIER_START + OFDM_NUM_CARRIERS  # 136

# Pilot carriers (for channel estimation) — every 8th carrier
OFDM_PILOT_SPACING = 8
OFDM_PILOT_INDICES = list(range(OFDM_CARRIER_START, OFDM_CARRIER_END, OFDM_PILOT_SPACING))
OFDM_DATA_INDICES = [i for i in range(OFDM_CARRIER_START, OFDM_CARRIER_END)
                     if i not in OFDM_PILOT_INDICES]
OFDM_NUM_DATA_CARRIERS = len(OFDM_DATA_INDICES)  # ~112 data carriers
OFDM_PILOT_VALUE = 1.0 + 0j  # Known pilot symbol for channel estimation

# Bits per OFDM symbol
OFDM_BITS_PER_SYMBOL = OFDM_NUM_DATA_CARRIERS * OFDM_BITS_PER_CARRIER
OFDM_BYTES_PER_SYMBOL = OFDM_BITS_PER_SYMBOL // 8

# Data rate
OFDM_SYMBOLS_PER_SEC = SAMPLE_RATE / OFDM_SYMBOL_SAMPLES
OFDM_BYTES_PER_SEC = OFDM_BYTES_PER_SYMBOL * OFDM_SYMBOLS_PER_SEC


# ═══════════════════════════════════════════
# MFSK (RELIABLE MODE) CONSTANTS
# ═══════════════════════════════════════════

MFSK_SYMBOL_MS = 40
MFSK_SYMBOL_SAMPLES = int(SAMPLE_RATE * MFSK_SYMBOL_MS / 1000)
MFSK_NUM_CHANNELS = 8
MFSK_BITS_PER_CHANNEL = 4
MFSK_TONES_PER_CHANNEL = 16
MFSK_BYTES_PER_SYMBOL = MFSK_NUM_CHANNELS * MFSK_BITS_PER_CHANNEL // 8

MFSK_BASE_FREQ = 1200
MFSK_CHANNEL_WIDTH = 400
MFSK_CHANNEL_GAP = 100
MFSK_TONE_SPACING = MFSK_CHANNEL_WIDTH / MFSK_TONES_PER_CHANNEL
MFSK_TONE_AMPLITUDE = 0.15

MFSK_BYTES_PER_SEC = MFSK_BYTES_PER_SYMBOL * (1000 / MFSK_SYMBOL_MS)


# ═══════════════════════════════════════════
# COLORS & HELPERS
# ═══════════════════════════════════════════

class Color:
    @staticmethod
    def red(t): return f"\033[91m{t}\033[0m"
    @staticmethod
    def green(t): return f"\033[92m{t}\033[0m"
    @staticmethod
    def yellow(t): return f"\033[93m{t}\033[0m"
    @staticmethod
    def cyan(t): return f"\033[96m{t}\033[0m"
    @staticmethod
    def bold(t): return f"\033[1m{t}\033[0m"
    @staticmethod
    def dim(t): return f"\033[2m{t}\033[0m"

def fmt_bytes(size):
    for u in ['B','KB','MB','GB']:
        if abs(size) < 1024: return f"{size:.1f} {u}" if u != 'B' else f"{size} {u}"
        size /= 1024
    return f"{size:.1f} TB"

def fmt_time(ms):
    if ms < 1000: return f"{ms:.0f}ms"
    if ms < 60000: return f"{ms/1000:.1f}s"
    return f"{ms/60000:.1f}min"


# ═══════════════════════════════════════════
# COMPRESSION & FRAMING (shared)
# ═══════════════════════════════════════════

def compress_data(data: bytes) -> bytes:
    if ZSTD_AVAILABLE:
        return zstd.ZstdCompressor(level=19).compress(data)
    return zlib.compress(data, 9)

def decompress_data(data: bytes) -> bytes:
    if ZSTD_AVAILABLE:
        try:
            return zstd.ZstdDecompressor().decompress(data)
        except Exception:
            pass
    return zlib.decompress(data)


class RSCodec:
    def __init__(self, nsym=RS_NSYM):
        self.nsym = nsym
        self._codec = reedsolo.RSCodec(nsym) if RS_AVAILABLE else None

    @property
    def available(self): return self._codec is not None

    def encode(self, data: bytes) -> bytes:
        if self._codec:
            return bytes(self._codec.encode(data))
        return data

    def decode(self, data: bytes) -> Tuple[bytes, int]:
        if self._codec:
            try:
                decoded = self._codec.decode(data)
                return bytes(decoded[0]), len(decoded[2]) if len(decoded) > 2 else 0
            except reedsolo.ReedSolomonError:
                return data[:len(data)-self.nsym], -1
        return data, 0


def crc32(data: bytes) -> bytes:
    return struct.pack('<I', zlib.crc32(data) & 0xFFFFFFFF)

def verify_crc32(data: bytes) -> Tuple[bytes, bool]:
    payload, stored = data[:-4], data[-4:]
    return payload, (stored == crc32(payload))


def frame_data(compressed: bytes, filename: str = "", use_zstd: bool = False) -> bytes:
    """Add filename header + packets with CRC + RS encoding."""
    # Header: 4-byte data length + 1-byte flags + 1-byte fname_len + fname + data
    flags = 0
    if use_zstd: flags |= 0x01
    fname_bytes = filename.encode('utf-8')[:200]
    framed = struct.pack('<IBB', len(compressed), flags, len(fname_bytes)) + fname_bytes + compressed
    packets = []
    for i in range(0, len(framed), PACKET_SIZE):
        pkt = framed[i:i+PACKET_SIZE].ljust(PACKET_SIZE, b'\x00')
        packets.append(pkt + crc32(pkt))
    all_pkts = b''.join(packets)
    rs = RSCodec()
    if rs.available:
        blocks = []
        for i in range(0, len(all_pkts), RS_DATA_SIZE):
            block = all_pkts[i:i+RS_DATA_SIZE].ljust(RS_DATA_SIZE, b'\x00')
            blocks.append(rs.encode(block))
        return b''.join(blocks)
    return all_pkts


def unframe_data(raw: bytes):
    """RS decode → CRC verify → extract. Returns (data, rs_errors, good, bad)."""
    rs = RSCodec()
    block_size = (RS_DATA_SIZE + RS_NSYM) if rs.available else RS_DATA_SIZE
    decoded = bytearray()
    rs_errors = 0
    for i in range(0, len(raw), block_size):
        block = raw[i:i+block_size].ljust(block_size, b'\x00')
        if rs.available:
            data, errs = rs.decode(block)
            if errs > 0: rs_errors += errs
            decoded.extend(data)
        else:
            decoded.extend(block)
    pkt_size = PACKET_SIZE + CRC_SIZE
    payload = bytearray()
    good = bad = 0
    for i in range(0, len(decoded), pkt_size):
        pkt = bytes(decoded[i:i+pkt_size])
        if len(pkt) < pkt_size: break
        pkt_data, valid = verify_crc32(pkt)
        payload.extend(pkt_data)
        if valid: good += 1
        else: bad += 1
    # Extract header: length(4) + flags(1) + fname_len(1) + fname + data
    if len(payload) < 6:
        raise ValueError("Not enough data to extract header")
    
    data_len, flags, fname_len = struct.unpack('<IBB', payload[:6])
    fname = payload[6:6+fname_len].decode('utf-8', errors='replace')
    data_start = 6 + fname_len
    result = bytes(payload[data_start:data_start+data_len])
    
    return result, rs_errors, good, bad, fname, flags


# ═══════════════════════════════════════════
# CHIRP SYNC (shared)
# ═══════════════════════════════════════════

def generate_chirp(start_f, end_f, n_samples, amplitude=0.5):
    t = np.arange(n_samples) / SAMPLE_RATE
    dur = n_samples / SAMPLE_RATE
    phase = 2 * np.pi * (start_f * t + (end_f - start_f) * t**2 / (2 * dur))
    return amplitude * np.sin(phase)

def generate_start_chirp():
    return generate_chirp(CHIRP_START_FREQ, CHIRP_END_FREQ, CHIRP_SAMPLES)

def generate_end_chirp():
    return generate_chirp(CHIRP_END_FREQ, CHIRP_START_FREQ, CHIRP_SAMPLES)

def detect_chirp(signal, chirp_type="start", threshold=0.3):
    template = generate_start_chirp() if chirp_type == "start" else generate_end_chirp()
    template /= (np.max(np.abs(template)) + 1e-10)
    step = CHIRP_SAMPLES // 4
    positions = []
    for i in range(0, len(signal) - len(template), step):
        seg = signal[i:i+len(template)]
        seg_n = seg / (np.max(np.abs(seg)) + 1e-10)
        corr = abs(np.dot(template, seg_n)) / len(template)
        if corr > threshold:
            positions.append(i)
    if not positions: return []
    filtered = [positions[0]]
    for p in positions[1:]:
        if p - filtered[-1] > CHIRP_SAMPLES:
            filtered.append(p)
    return filtered


# ═══════════════════════════════════════════
# OFDM MODULATION (FAST MODE)
# ═══════════════════════════════════════════

# 16-QAM constellation
_QAM16_MAP = None

def _get_qam16_constellation():
    """Build 16-QAM mapping: 4 bits → complex symbol."""
    global _QAM16_MAP
    if _QAM16_MAP is not None:
        return _QAM16_MAP
    # Gray-coded 16-QAM
    levels = [-3, -1, 1, 3]
    _QAM16_MAP = {}
    idx = 0
    for i in levels:
        for q in levels:
            _QAM16_MAP[idx] = complex(i, q) / 3.0  # Normalize
            idx += 1
    return _QAM16_MAP

def _get_qam16_demapper():
    """Build reverse: complex → 4 bits (nearest neighbor)."""
    const = _get_qam16_constellation()
    points = np.array([const[i] for i in range(16)])
    return points


def ofdm_bits_to_symbols(bits: np.ndarray) -> List[np.ndarray]:
    """
    Convert bit array into list of OFDM frequency-domain symbols.
    Each symbol is OFDM_NFFT complex values (most zero, data on subcarriers).
    """
    const = _get_qam16_constellation()
    symbols = []
    bits_per_sym = OFDM_NUM_DATA_CARRIERS * OFDM_BITS_PER_CARRIER
    
    # Pad bits to multiple of bits_per_sym
    pad_len = (-len(bits)) % bits_per_sym
    if pad_len:
        bits = np.concatenate([bits, np.zeros(pad_len, dtype=np.int8)])
    
    for i in range(0, len(bits), bits_per_sym):
        freq_domain = np.zeros(OFDM_NFFT, dtype=complex)
        
        # Place pilot symbols
        for pi in OFDM_PILOT_INDICES:
            freq_domain[pi] = OFDM_PILOT_VALUE
        
        # Place data symbols (16-QAM)
        bit_idx = i
        for di in OFDM_DATA_INDICES:
            nibble = 0
            for b in range(OFDM_BITS_PER_CARRIER):
                if bit_idx + b < len(bits):
                    nibble |= (int(bits[bit_idx + b]) << (3 - b))
            freq_domain[di] = const[nibble]
            bit_idx += OFDM_BITS_PER_CARRIER
        
        symbols.append(freq_domain)
    
    return symbols


def ofdm_modulate(freq_symbols: List[np.ndarray]) -> np.ndarray:
    """Convert frequency-domain OFDM symbols to time-domain audio signal."""
    signal = np.array([], dtype=np.float64)
    
    for freq_sym in freq_symbols:
        # IFFT to get time domain
        time_sym = np.fft.ifft(freq_sym, OFDM_NFFT).real
        
        # Add cyclic prefix
        cp = time_sym[-OFDM_CP_SAMPLES:]
        ofdm_sym = np.concatenate([cp, time_sym])
        
        signal = np.concatenate([signal, ofdm_sym])
    
    # Normalize
    peak = np.max(np.abs(signal))
    if peak > 0:
        signal = signal / peak * 0.8
    
    return signal


def ofdm_demodulate(signal: np.ndarray) -> np.ndarray:
    """
    Demodulate OFDM signal back to bits.
    Performs: strip CP → FFT → channel estimation → equalize → demap.
    """
    const_points = _get_qam16_demapper()
    all_bits = []
    
    num_symbols = len(signal) // OFDM_SYMBOL_SAMPLES
    
    for i in range(num_symbols):
        start = i * OFDM_SYMBOL_SAMPLES
        ofdm_sym = signal[start:start + OFDM_SYMBOL_SAMPLES]
        
        if len(ofdm_sym) < OFDM_SYMBOL_SAMPLES:
            break
        
        # Strip cyclic prefix
        time_sym = ofdm_sym[OFDM_CP_SAMPLES:]
        
        # FFT
        freq_sym = np.fft.fft(time_sym, OFDM_NFFT)
        
        # Channel estimation from pilots
        channel_est = np.ones(OFDM_NFFT, dtype=complex)
        pilot_responses = []
        for pi in OFDM_PILOT_INDICES:
            if abs(OFDM_PILOT_VALUE) > 0:
                h = freq_sym[pi] / OFDM_PILOT_VALUE
                pilot_responses.append((pi, h))
        
        # Interpolate channel across data carriers
        if pilot_responses:
            pilot_freqs = [p[0] for p in pilot_responses]
            pilot_h_real = [p[1].real for p in pilot_responses]
            pilot_h_imag = [p[1].imag for p in pilot_responses]
            
            for di in OFDM_DATA_INDICES:
                # Linear interpolation between nearest pilots
                h_real = np.interp(di, pilot_freqs, pilot_h_real)
                h_imag = np.interp(di, pilot_freqs, pilot_h_imag)
                channel_est[di] = complex(h_real, h_imag)
        
        # Equalize and demap data carriers
        for di in OFDM_DATA_INDICES:
            h = channel_est[di]
            if abs(h) > 0.01:
                equalized = freq_sym[di] / h
            else:
                equalized = freq_sym[di]
            
            # Nearest-neighbor 16-QAM demapping
            distances = np.abs(const_points - equalized)
            nibble = np.argmin(distances)
            
            # Convert nibble to 4 bits
            for b in range(OFDM_BITS_PER_CARRIER):
                all_bits.append((nibble >> (3 - b)) & 1)
    
    return np.array(all_bits, dtype=np.int8)


def bytes_to_bits(data: bytes) -> np.ndarray:
    """Convert bytes to bit array."""
    bits = []
    for byte in data:
        for b in range(8):
            bits.append((byte >> (7 - b)) & 1)
    return np.array(bits, dtype=np.int8)


def bits_to_bytes(bits: np.ndarray, length: int = None) -> bytes:
    """Convert bit array back to bytes."""
    # Pad to multiple of 8
    pad = (-len(bits)) % 8
    if pad:
        bits = np.concatenate([bits, np.zeros(pad, dtype=np.int8)])
    result = bytearray()
    for i in range(0, len(bits), 8):
        byte = 0
        for b in range(8):
            byte |= (int(bits[i+b]) << (7 - b))
        result.append(byte)
    if length is not None:
        return bytes(result[:length])
    return bytes(result)


# ═══════════════════════════════════════════
# MFSK MODULATION (RELIABLE MODE)
# ═══════════════════════════════════════════

def mfsk_get_channel_freqs(channel):
    base = MFSK_BASE_FREQ + channel * (MFSK_CHANNEL_WIDTH + MFSK_CHANNEL_GAP)
    return [base + i * MFSK_TONE_SPACING for i in range(MFSK_TONES_PER_CHANNEL)]

def mfsk_nibble_to_freq(channel, nibble):
    return mfsk_get_channel_freqs(channel)[nibble & 0x0F]

def mfsk_freq_to_nibble(channel, freq):
    freqs = mfsk_get_channel_freqs(channel)
    diffs = [abs(f - freq) for f in freqs]
    return diffs.index(min(diffs))

def mfsk_bytes_to_symbols(data: bytes) -> List[List[int]]:
    padded = data + b'\x00' * ((-len(data)) % MFSK_BYTES_PER_SYMBOL)
    symbols = []
    for i in range(0, len(padded), MFSK_BYTES_PER_SYMBOL):
        chunk = padded[i:i+MFSK_BYTES_PER_SYMBOL]
        nibbles = []
        for byte in chunk:
            nibbles.append((byte >> 4) & 0x0F)
            nibbles.append(byte & 0x0F)
        symbols.append(nibbles)
    return symbols

def mfsk_symbols_to_bytes(symbols, length=None):
    result = bytearray()
    for nibbles in symbols:
        for i in range(0, len(nibbles), 2):
            high = nibbles[i] & 0x0F
            low = nibbles[i+1] & 0x0F if i+1 < len(nibbles) else 0
            result.append((high << 4) | low)
    return bytes(result[:length]) if length else bytes(result)

def mfsk_modulate_symbol(nibbles):
    t = np.arange(MFSK_SYMBOL_SAMPLES) / SAMPLE_RATE
    window = np.hanning(MFSK_SYMBOL_SAMPLES)
    signal = np.zeros(MFSK_SYMBOL_SAMPLES)
    for ch, nib in enumerate(nibbles):
        freq = mfsk_nibble_to_freq(ch, nib)
        signal += MFSK_TONE_AMPLITUDE * np.sin(2*np.pi*freq*t) * window
    return signal

def mfsk_demodulate_symbol(signal):
    windowed = signal * np.hanning(len(signal))
    spectrum = np.abs(np.fft.rfft(windowed))
    freqs = np.fft.rfftfreq(len(signal), 1.0/SAMPLE_RATE)
    nibbles = []
    for ch in range(MFSK_NUM_CHANNELS):
        ch_freqs = mfsk_get_channel_freqs(ch)
        f_low = ch_freqs[0] - MFSK_TONE_SPACING/2
        f_high = ch_freqs[-1] + MFSK_TONE_SPACING/2
        mask = (freqs >= f_low) & (freqs <= f_high)
        if not np.any(mask):
            nibbles.append(0); continue
        cs = spectrum.copy(); cs[~mask] = 0
        peak_freq = freqs[np.argmax(cs)]
        nibbles.append(mfsk_freq_to_nibble(ch, peak_freq))
    return nibbles

def mfsk_modulate(data: bytes) -> np.ndarray:
    """Full MFSK modulation: bytes → audio signal."""
    symbols = mfsk_bytes_to_symbols(data)
    signal = np.concatenate([mfsk_modulate_symbol(s) for s in symbols])
    peak = np.max(np.abs(signal))
    if peak > 0: signal = signal / peak * 0.8
    return signal

def mfsk_demodulate(signal: np.ndarray) -> bytes:
    """Full MFSK demodulation: audio → bytes."""
    num_sym = len(signal) // MFSK_SYMBOL_SAMPLES
    symbols = []
    for i in range(num_sym):
        seg = signal[i*MFSK_SYMBOL_SAMPLES:(i+1)*MFSK_SYMBOL_SAMPLES]
        if len(seg) < MFSK_SYMBOL_SAMPLES: break
        symbols.append(mfsk_demodulate_symbol(seg))
    return mfsk_symbols_to_bytes(symbols)


def majority_vote_symbols(all_passes):
    """Majority vote across multiple MFSK decode passes."""
    if not all_passes: return []
    if len(all_passes) == 1: return all_passes[0]
    from collections import Counter
    max_len = max(len(p) for p in all_passes)
    voted = []
    for idx in range(max_len):
        nibble_votes = [[] for _ in range(MFSK_NUM_CHANNELS)]
        for pdata in all_passes:
            if idx < len(pdata):
                for ch, nib in enumerate(pdata[idx]):
                    nibble_votes[ch].append(nib)
        best = []
        for ch in range(MFSK_NUM_CHANNELS):
            v = nibble_votes[ch]
            best.append(Counter(v).most_common(1)[0][0] if v else 0)
        voted.append(best)
    return voted
