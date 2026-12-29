"""
Screen Flash Transfer v2 — Core utilities.

Design:
- 5 colors: Black, Red, Green, Blue, White (base-5 = 2.32 bits/cell)
- Thick black grid lines between all cells (prevents adjacent color merge)
- 4 corner markers for perspective correction
- Calibration frame: shows all 5 colors in known bands for auto-adaptation
- Grid: 20×15 default = 300 cells @ 10 FPS ≈ 870 bytes/sec

Frame structure:
  ┌─────────────────────────────────────────────┐
  │ ● (magenta)                    ● (cyan)     │ corner markers
  │  ┌───┬───┬───┬───┬───┐                     │
  │  │ R │ G │ B │ K │ W │ ← cells with        │
  │  ├───┼───┼───┼───┼───┤   BLACK grid lines  │
  │  │ W │ K │ R │ G │ B │   between them       │
  │  └───┴───┴───┴───┴───┘                     │
  │ ● (yellow)                    ● (magenta)   │
  └─────────────────────────────────────────────┘
"""

import struct
import zlib
import hashlib
import math
import numpy as np
from typing import List, Tuple, Optional

try:
    import zstandard as zstd
    ZSTD_AVAILABLE = True
except ImportError:
    ZSTD_AVAILABLE = False

try:
    import cv2
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False


# ═══════════════════════════════════════
# CONSTANTS
# ═══════════════════════════════════════

# 8 colors: 6 hues (60° apart in HSV) + Black + White = 3 bits/cell
# Index → BGR (OpenCV format)
COLOR_BLACK   = (0, 0, 0)        # 0: V < 50
COLOR_RED     = (0, 0, 255)      # 1: H ≈ 0°
COLOR_YELLOW  = (0, 255, 255)    # 2: H ≈ 30° (60° in full, 30° in OpenCV 0-180)
COLOR_GREEN   = (0, 255, 0)      # 3: H ≈ 60°
COLOR_CYAN    = (255, 255, 0)    # 4: H ≈ 90°
COLOR_BLUE    = (255, 0, 0)      # 5: H ≈ 120°
COLOR_MAGENTA = (255, 0, 255)    # 6: H ≈ 150°
COLOR_WHITE   = (255, 255, 255)  # 7: S < 40, V > 180

PALETTE = [COLOR_BLACK, COLOR_RED, COLOR_YELLOW, COLOR_GREEN,
           COLOR_CYAN, COLOR_BLUE, COLOR_MAGENTA, COLOR_WHITE]
NUM_COLORS = 8  # 3 bits per cell

# Grid line color and width
GRID_LINE_COLOR = (0, 0, 0)  # Black
GRID_LINE_WIDTH = 4           # Pixels — thick enough to see from webcam

# Corner marker config
CORNER_COLORS_BGR = [
    (255, 0, 255),   # TL: Magenta
    (255, 255, 0),   # TR: Cyan
    (0, 255, 255),   # BL: Yellow
    (255, 0, 255),   # BR: Magenta
]
CORNER_RADIUS = 25
CORNER_MARGIN = 50

# Grid presets: (cols, rows)
GRID_PRESETS = {
    "small": (12, 8),
    "medium": (20, 15),
    "large": (30, 20),
}
DEFAULT_GRID = "medium"
DEFAULT_FPS = 10

# Background (dark gray, makes grid lines visible even against black cells)
BG_COLOR = (40, 40, 40)


# ═══════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════

class C:
    """Terminal colors."""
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


# ═══════════════════════════════════════
# COMPRESSION & FRAMING
# ═══════════════════════════════════════

def compress_data(data: bytes) -> bytes:
    if ZSTD_AVAILABLE:
        return zstd.ZstdCompressor(level=19).compress(data)
    return zlib.compress(data, 9)

def decompress_data(data: bytes) -> bytes:
    if ZSTD_AVAILABLE:
        try: return zstd.ZstdDecompressor().decompress(data)
        except: pass
    return zlib.decompress(data)

def frame_data(data: bytes, filename: str = "") -> bytes:
    """Prepend: 4-byte length + 16-byte MD5 + filename (null-terminated) + RS protection."""
    h = hashlib.md5(data).digest()
    fname_bytes = filename.encode('utf-8')[:255] + b'\x00'  # Null-terminated, max 255 chars
    payload = struct.pack('<I', len(data)) + h + struct.pack('<B', len(fname_bytes)) + fname_bytes + data
    # Strong RS: 64 parity symbols per 191 data bytes (corrects up to 32 errors/block)
    try:
        import reedsolo
        rs = reedsolo.RSCodec(64)
        blocks = []
        for i in range(0, len(payload), 191):
            block = payload[i:i+191].ljust(191, b'\x00')
            blocks.append(bytes(rs.encode(block)))
        return b''.join(blocks)
    except ImportError:
        return payload

def unframe_data(raw: bytes):
    """RS decode + extract data, verify MD5, extract filename.
    Returns (data, valid, filename)."""
    try:
        import reedsolo
        rs = reedsolo.RSCodec(64)
        block_size = 255  # 191 data + 64 parity
        decoded = bytearray()
        for i in range(0, len(raw), block_size):
            block = raw[i:i+block_size]
            if len(block) < block_size:
                block = block.ljust(block_size, b'\x00')
            try:
                d = rs.decode(block)
                decoded.extend(bytes(d[0]))
            except reedsolo.ReedSolomonError:
                decoded.extend(block[:191])
        raw = bytes(decoded)
    except ImportError:
        pass

    if len(raw) < 21: return raw, False, ""
    length = struct.unpack('<I', raw[:4])[0]
    stored_md5 = raw[4:20]
    fname_len = raw[20]
    fname = raw[21:21+fname_len].rstrip(b'\x00').decode('utf-8', errors='replace')
    data_start = 21 + fname_len
    data = raw[data_start:data_start+length]
    valid = hashlib.md5(data).digest() == stored_md5
    return data, valid, fname


# ═══════════════════════════════════════
# BASE-8 ENCODING (3 bits per cell)
# ═══════════════════════════════════════

def bytes_to_cells(data: bytes) -> List[int]:
    """
    Convert bytes to color indices (0-7), 3 bits per cell.
    Pack bits into groups of 3 → each group is one cell (0-7).
    8 cells = 24 bits = 3 bytes exactly.
    """
    # Convert to bit stream
    bits = []
    for byte in data:
        for b in range(7, -1, -1):
            bits.append((byte >> b) & 1)

    # Pad to multiple of 3
    while len(bits) % 3 != 0:
        bits.append(0)

    # Group into 3-bit values (0-7)
    cells = []
    for i in range(0, len(bits), 3):
        val = (bits[i] << 2) | (bits[i+1] << 1) | bits[i+2]
        cells.append(val)
    return cells


def cells_to_bytes(cells: List[int], length: int = None) -> bytes:
    """
    Convert color indices (0-7) back to bytes.
    Each cell = 3 bits. 8 cells = 3 bytes.
    """
    bits = []
    for cell in cells:
        bits.append((cell >> 2) & 1)
        bits.append((cell >> 1) & 1)
        bits.append(cell & 1)

    # Group into 8-bit bytes
    result = bytearray()
    for i in range(0, len(bits) - 7, 8):
        byte = 0
        for b in range(8):
            byte = (byte << 1) | bits[i + b]
        result.append(byte)

    return bytes(result[:length]) if length else bytes(result)


# ═══════════════════════════════════════
# FRAME GENERATION
# ═══════════════════════════════════════

def _grid_geometry(cols, rows, width, height):
    """Calculate grid placement inside frame (leaves room for corners)."""
    margin = CORNER_MARGIN + CORNER_RADIUS + 15
    gx, gy = margin, margin
    gw = width - 2 * margin
    gh = height - 2 * margin
    cell_w = (gw - GRID_LINE_WIDTH * (cols + 1)) // cols
    cell_h = (gh - GRID_LINE_WIDTH * (rows + 1)) // rows
    return gx, gy, gw, gh, cell_w, cell_h


def create_data_frame(color_indices: List[int], cols: int, rows: int,
                      width: int = 1920, height: int = 1080) -> np.ndarray:
    """Generate one data frame with colored cells and black grid lines."""
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[:] = BG_COLOR

    gx, gy, gw, gh, cell_w, cell_h = _grid_geometry(cols, rows, width, height)

    # Draw cells with grid lines
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            color = PALETTE[color_indices[idx] % NUM_COLORS] if idx < len(color_indices) else COLOR_BLACK

            x1 = gx + GRID_LINE_WIDTH + c * (cell_w + GRID_LINE_WIDTH)
            y1 = gy + GRID_LINE_WIDTH + r * (cell_h + GRID_LINE_WIDTH)
            x2 = x1 + cell_w
            y2 = y1 + cell_h
            cv2.rectangle(frame, (x1, y1), (x2, y2), color, -1)

    # Draw grid lines (overdraw for clarity)
    for c in range(cols + 1):
        x = gx + c * (cell_w + GRID_LINE_WIDTH)
        cv2.line(frame, (x, gy), (x, gy + rows*(cell_h+GRID_LINE_WIDTH)), GRID_LINE_COLOR, GRID_LINE_WIDTH)
    for r in range(rows + 1):
        y = gy + r * (cell_h + GRID_LINE_WIDTH)
        cv2.line(frame, (gx, y), (gx + cols*(cell_w+GRID_LINE_WIDTH), y), GRID_LINE_COLOR, GRID_LINE_WIDTH)

    # Corner markers
    corners_xy = [
        (CORNER_MARGIN, CORNER_MARGIN),
        (width - CORNER_MARGIN, CORNER_MARGIN),
        (CORNER_MARGIN, height - CORNER_MARGIN),
        (width - CORNER_MARGIN, height - CORNER_MARGIN),
    ]
    for (cx, cy), color in zip(corners_xy, CORNER_COLORS_BGR):
        cv2.circle(frame, (cx, cy), CORNER_RADIUS, color, -1)

    return frame


def create_calibration_frame(cols: int, rows: int,
                             width: int = 1920, height: int = 1080) -> np.ndarray:
    """
    Calibration frame: shows all 8 colors in known horizontal bands.
    Each color gets rows//8 rows. Decoder uses this to learn current lighting.
    """
    band_height = max(1, rows // NUM_COLORS)
    indices = []
    for color_idx in range(NUM_COLORS):
        band_rows = band_height if color_idx < NUM_COLORS - 1 else (rows - band_height * (NUM_COLORS - 1))
        for _ in range(band_rows):
            indices.extend([color_idx] * cols)
    # Pad if needed
    while len(indices) < cols * rows:
        indices.append(0)
    return create_data_frame(indices[:cols*rows], cols, rows, width, height)


def create_end_frame(cols: int, rows: int,
                     width: int = 1920, height: int = 1080) -> np.ndarray:
    """End marker: all white cells (unmistakable)."""
    indices = [7] * (cols * rows)  # All white
    return create_data_frame(indices, cols, rows, width, height)


# ═══════════════════════════════════════
# RECEIVER: DETECTION & CLASSIFICATION
# ═══════════════════════════════════════

def detect_corners(frame: np.ndarray) -> Optional[np.ndarray]:
    """Find 4 corner marker circles. Returns 4 points [TL,TR,BL,BR] or None."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    # Saturated bright blobs
    mask = cv2.inRange(hsv, (0, 80, 80), (180, 255, 255))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    candidates = []
    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area < 300 or area > 80000: continue
        peri = cv2.arcLength(cnt, True)
        if peri == 0: continue
        circ = 4 * math.pi * area / (peri * peri)
        if circ > 0.5:
            M = cv2.moments(cnt)
            if M["m00"] > 0:
                candidates.append((int(M["m10"]/M["m00"]), int(M["m01"]/M["m00"]), area))

    if len(candidates) < 4: return None
    candidates.sort(key=lambda p: p[2], reverse=True)
    pts = np.array([(c[0], c[1]) for c in candidates[:min(8, len(candidates))]], dtype=np.float32)

    s = pts[:, 0] + pts[:, 1]
    d = pts[:, 0] - pts[:, 1]
    return np.array([pts[np.argmin(s)], pts[np.argmax(d)],
                     pts[np.argmin(d)], pts[np.argmax(s)]], dtype=np.float32)


def warp_perspective(frame: np.ndarray, corners: np.ndarray,
                     tw: int = 800, th: int = 600) -> np.ndarray:
    """Warp camera frame to rectangle using detected corners."""
    dst = np.array([[0,0],[tw,0],[0,th],[tw,th]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(corners.reshape(4,2), dst)
    return cv2.warpPerspective(frame, M, (tw, th))


class ColorCalibrator:
    """
    Learns color thresholds from calibration frame.
    Stores mean HSV for each of the 5 colors under current lighting.
    """
    def __init__(self):
        self.calibrated = False
        self.color_means = {}  # {color_idx: (H, S, V)}

    def calibrate(self, warped: np.ndarray, cols: int, rows: int):
        """Read calibration frame (horizontal bands) to learn colors."""
        hsv = cv2.cvtColor(warped, cv2.COLOR_BGR2HSV)
        h, w = hsv.shape[:2]
        band_h = h // NUM_COLORS

        for ci in range(NUM_COLORS):
            y1 = ci * band_h + band_h // 4
            y2 = (ci + 1) * band_h - band_h // 4 if ci < NUM_COLORS-1 else h - band_h//4
            x1, x2 = w // 4, w * 3 // 4  # Center region
            region = hsv[y1:y2, x1:x2]
            mean_hsv = np.mean(region, axis=(0, 1))
            self.color_means[ci] = tuple(mean_hsv)

        self.calibrated = True

    def classify(self, cell_hsv_mean: Tuple[float, float, float]) -> int:
        """Classify a cell using calibrated colors (nearest neighbor in HSV)."""
        if not self.calibrated:
            return self._classify_default(cell_hsv_mean)

        h, s, v = cell_hsv_mean
        best_idx = 0
        best_dist = float('inf')

        for ci, (ch, cs, cv_) in self.color_means.items():
            # Hue is circular (0-180 in OpenCV)
            dh = min(abs(h - ch), 180 - abs(h - ch))
            ds = abs(s - cs)
            dv = abs(v - cv_)
            dist = dh * 2 + ds + dv  # Weight hue more
            if dist < best_dist:
                best_dist = dist
                best_idx = ci

        return best_idx

    def _classify_default(self, hsv_mean: Tuple[float, float, float]) -> int:
        """Fallback classification without calibration for 8 colors.
        Uses wide hue bins with generous boundaries."""
        h, s, v = hsv_mean
        # Black: very low brightness
        if v < 60: return 0
        # White: low saturation, high brightness
        if s < 50 and v > 140: return 7
        # Chromatic: wide hue bins (OpenCV hue 0-180)
        if s > 30 and v > 50:
            # 6 hue sectors of 30° each, centered at 0,30,60,90,120,150
            if h > 165 or h < 15:   return 1    # Red (wraps)
            if 15 <= h < 45:        return 2    # Yellow
            if 45 <= h < 75:        return 3    # Green
            if 75 <= h < 105:       return 4    # Cyan
            if 105 <= h < 135:      return 5    # Blue
            if 135 <= h <= 165:     return 6    # Magenta
        # Fallback
        if v > 120: return 7
        return 0


def read_grid(warped: np.ndarray, cols: int, rows: int,
              calibrator: ColorCalibrator = None) -> List[int]:
    """Read cell colors from warped frame. Samples center of each cell."""
    hsv = cv2.cvtColor(warped, cv2.COLOR_BGR2HSV)
    h, w = hsv.shape[:2]

    # Grid geometry — match sender's _grid_geometry margins
    margin_x = int(w * (CORNER_MARGIN + CORNER_RADIUS + 15) / 1920)
    margin_y = int(h * (CORNER_MARGIN + CORNER_RADIUS + 15) / 1080)
    gw = w - 2 * margin_x
    gh = h - 2 * margin_y
    cell_w = gw / cols
    cell_h = gh / rows

    cal = calibrator or ColorCalibrator()
    colors = []

    for r in range(rows):
        for c_col in range(cols):
            # Sample center 50% of each cell (avoid grid lines)
            cx = margin_x + (c_col + 0.5) * cell_w
            cy = margin_y + (r + 0.5) * cell_h
            rx = int(cell_w * 0.25)
            ry = int(cell_h * 0.25)
            x1 = max(0, int(cx - rx))
            x2 = min(w, int(cx + rx))
            y1 = max(0, int(cy - ry))
            y2 = min(h, int(cy + ry))

            region = hsv[y1:y2, x1:x2]
            if region.size == 0:
                colors.append(0)
                continue
            mean_hsv = tuple(np.mean(region, axis=(0, 1)))
            colors.append(cal.classify(mean_hsv))

    return colors


def is_calibration_frame(colors: List[int], cols: int, rows: int) -> bool:
    """Detect calibration frame (horizontal bands of uniform color, 8 bands)."""
    band_h = max(1, rows // NUM_COLORS)
    matches = 0
    total_checked = 0
    for ci in range(NUM_COLORS):
        start_row = ci * band_h
        if start_row >= rows: break
        band_colors = colors[start_row*cols:(start_row+1)*cols]
        if not band_colors: continue
        total_checked += len(band_colors)
        matches += sum(1 for x in band_colors if x == ci)
    return total_checked > 0 and matches > total_checked * 0.6


def is_end_frame(colors: List[int], cols: int, rows: int) -> bool:
    """Detect end frame (all white)."""
    white_count = sum(1 for c in colors if c == 7)
    return white_count > len(colors) * 0.8
