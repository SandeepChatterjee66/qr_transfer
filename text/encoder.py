"""
Encoder v4: File → self-describing text chunks.

New features:
- Chunk count preview before encoding
- Checksum embedded in chunk filenames
- QR code image per chunk (optional)
- Pre-compression deduplication
- Streaming compression for large files
- Base85 encoding (25% less text)
- Reed-Solomon per-chunk error correction
- Auto-clipboard for single chunk
"""

import os
import sys
import time
from pathlib import Path
from typing import Optional, List

from utils import (
    compress, compress_streaming, deduplicate,
    encrypt, md5, sha256, short_hash,
    build_chunk_header, format_chunk_text,
    copy_to_clipboard, generate_chunk_qr,
    estimate_chunks, new_session_id,
    RSCodec, RS_AVAILABLE,
    load_config, fmt_bytes, fmt_time,
    Color, ProgressBar,
    DEFAULT_CHUNK_MAX_CHARS, DEDUP_BLOCK_SIZE,
)


LARGE_FILE_THRESHOLD = 50 * 1024 * 1024  # 50MB → streaming mode


def preview(filepath: str, chunk_max_chars: int = None, encoding: str = None,
            quiet: bool = False) -> dict:
    """
    Show estimated chunk count and sizes WITHOUT encoding.
    Lets user plan how many cloud docs they need.
    """
    filepath = str(filepath).strip().strip("'\"")
    if not os.path.exists(filepath):
        print(f"  {Color.red('Error:')} File not found: {filepath}")
        return {}

    file_size = os.path.getsize(filepath)
    cfg = load_config()
    if chunk_max_chars is None:
        chunk_max_chars = cfg.get("chunk_max_chars", DEFAULT_CHUNK_MAX_CHARS)
    if encoding is None:
        encoding = cfg.get("format", "base85")

    est = estimate_chunks(file_size, chunk_max_chars, encoding)

    if not quiet:
        print()
        print(f"  {Color.bold('── PREVIEW ──')}")
        print()
        print(f"    File:             {os.path.basename(filepath)}")
        print(f"    Size:             {fmt_bytes(file_size)}")
        print(f"    Encoding:         {encoding}")
        print(f"    Chunk limit:      {chunk_max_chars:,} chars")
        print()
        print(f"    {Color.cyan('Estimates (assuming ~60% compression):')}")
        print(f"    Compressed size:  ~{fmt_bytes(est['estimated_compressed_size'])}")
        print(f"    Chunks needed:    ~{Color.bold(str(est['estimated_chunks']))}")
        print(f"    Total text:       ~{est['estimated_text_chars']:,} chars")
        print()
        if est['estimated_chunks'] == 1:
            print(f"    {Color.green('→ Single chunk — will auto-copy to clipboard')}")
        else:
            num = est['estimated_chunks']
            print(f"    {Color.yellow(f'→ Will produce {num} files in a folder')}")
            print(f"    {Color.dim('  Each chunk can go in a separate cloud doc')}")
        print()

    return est


def encode(filepath: str, output_dir: str = None, password: str = None,
           algorithm: str = None, level: int = None,
           chunk_max_chars: int = None, encoding: str = None,
           use_rs: bool = None, use_dedup: bool = None,
           use_qr: bool = None, auto_clipboard: bool = None,
           verbose: bool = None, quiet: bool = None,
           preview_only: bool = False) -> List[str]:
    """Encode a file into text chunk(s) with all v4 features."""
    total_start = time.time()

    # Load config and apply overrides
    cfg = load_config()
    if algorithm is None: algorithm = cfg.get("algorithm", "auto")
    if level is None: level = cfg.get("level", None)
    if chunk_max_chars is None: chunk_max_chars = cfg.get("chunk_max_chars", DEFAULT_CHUNK_MAX_CHARS)
    if encoding is None: encoding = cfg.get("format", "base85")
    if use_rs is None: use_rs = cfg.get("enabled", True) if "enabled" in cfg else True
    if use_dedup is None: use_dedup = cfg.get("deduplication", {}).get("enabled", True) if isinstance(cfg.get("deduplication"), dict) else True
    if use_qr is None: use_qr = cfg.get("qr_codes", {}).get("enabled", False) if isinstance(cfg.get("qr_codes"), dict) else False
    if auto_clipboard is None: auto_clipboard = cfg.get("auto_clipboard", True)
    if verbose is None: verbose = cfg.get("verbose", True)
    if quiet is None: quiet = cfg.get("quiet", False)
    if quiet: verbose = False

    filepath = str(filepath).strip().strip("'\"")
    if not os.path.exists(filepath):
        print(f"  {Color.red('Error:')} File not found: {filepath}")
        sys.exit(1)

    filename = os.path.basename(filepath)
    file_size = os.path.getsize(filepath)

    if file_size == 0:
        print(f"  {Color.red('Error:')} File is empty (0 bytes)")
        sys.exit(1)

    # Preview only?
    if preview_only:
        preview(filepath, chunk_max_chars, encoding, quiet)
        return []

    # --- Banner ---
    if not quiet:
        print()
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print(f"  {Color.bold('  ENCODE v4: File → Text Chunks')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print()
        print(f"  {Color.cyan('Input:')}")
        print(f"    File:       {Color.bold(filename)}")
        print(f"    Size:       {fmt_bytes(file_size)} ({file_size:,} bytes)")
        print(f"    Encoding:   {encoding} {'(25% more efficient)' if encoding == 'base85' else ''}")
        print(f"    RS protect: {'Yes' if use_rs and RS_AVAILABLE else 'No' + (' (reedsolo not installed)' if use_rs and not RS_AVAILABLE else '')}")
        print(f"    Dedup:      {'Yes' if use_dedup else 'No'}")
        print()

    # --- Read file ---
    with open(filepath, 'rb') as f:
        original_data = f.read()

    md5_orig = md5(original_data)
    sha256_orig = sha256(original_data)

    # --- Encrypt ---
    data_to_process = original_data
    encrypted = False
    if password:
        if not quiet:
            print(f"  {Color.cyan('Encryption:')} AES-256-GCM")
        enc_start = time.time()
        data_to_process = encrypt(original_data, password)
        encrypted = True
        if not quiet:
            print(f"    Encrypted: {fmt_bytes(len(data_to_process))} [{fmt_time((time.time()-enc_start)*1000)}]")
            print()

    # --- Deduplication ---
    dedup_applied = False
    if use_dedup and file_size > DEDUP_BLOCK_SIZE * 4:
        if not quiet:
            print(f"  {Color.cyan('Deduplication:')}")
        dedup_data, dedup_meta = deduplicate(data_to_process)
        if dedup_meta.get("deduplicated"):
            dedup_applied = True
            savings = len(data_to_process) - len(dedup_data)
            if not quiet:
                print(f"    Blocks: {dedup_meta['original_blocks']} total, "
                      f"{dedup_meta['unique_blocks']} unique ({dedup_meta['ratio']})")
                print(f"    Saved:  {fmt_bytes(savings)} before compression")
            data_to_process = dedup_data
        else:
            if not quiet:
                print(f"    {Color.dim('No significant repetition detected. Skipping.')}")
        if not quiet:
            print()

    # --- Compress ---
    if not quiet:
        print(f"  {Color.cyan('Compression:')} algorithm={algorithm}")

    if file_size > LARGE_FILE_THRESHOLD and algorithm != "auto":
        if not quiet:
            print(f"    {Color.dim('(streaming mode for large file)')}")
        compressed_data = compress_streaming(filepath, algorithm=algorithm, level=level)
        comp_result_algo = algorithm
        comp_result_level = level or 19
        comp_ratio = len(compressed_data) / len(data_to_process)
        comp_time = 0
    else:
        comp_result = compress(data_to_process, algorithm=algorithm, level=level, quiet=quiet)
        compressed_data = comp_result.data
        comp_result_algo = comp_result.algorithm
        comp_result_level = comp_result.level
        comp_ratio = comp_result.ratio
        comp_time = comp_result.time_ms

    if not quiet:
        print()
        print(f"  {Color.cyan('Result:')}")
        print(f"    Algorithm:  {Color.bold(comp_result_algo)} (level {comp_result_level})")
        print(f"    Ratio:      {fmt_bytes(file_size)} → {fmt_bytes(len(compressed_data))} ({comp_ratio*100:.1f}%)")
        if comp_time > 0:
            print(f"    Time:       {fmt_time(comp_time)}")
        print()

    # --- Reed-Solomon encode per chunk ---
    rs = RSCodec() if use_rs and RS_AVAILABLE else None

    # --- Calculate chunking ---
    header_overhead = 600
    usable_chars = chunk_max_chars - header_overhead
    if encoding == "base85":
        bytes_per_chunk = int(usable_chars * 4 / 5 / 1.02)
    else:
        bytes_per_chunk = int(usable_chars * 3 / 4 / 1.02)

    # If RS is enabled, each chunk has extra RS parity bytes
    if rs:
        # RS adds nsym bytes per ~255 byte block
        rs_overhead_ratio = rs.nsym / 255
        bytes_per_chunk = int(bytes_per_chunk / (1 + rs_overhead_ratio))

    total_chunks = max(1, -(-len(compressed_data) // bytes_per_chunk))
    session_id = new_session_id()

    if not quiet:
        print(f"  {Color.cyan('Chunking:')}")
        print(f"    Chunks:     {total_chunks}")
        print(f"    Max chars:  {chunk_max_chars:,} per chunk")
        print(f"    Encoding:   {encoding}")
        if rs:
            print(f"    RS parity:  {rs.nsym} symbols/block (corrects {rs.nsym//2} errors)")
        if total_chunks == 1:
            print(f"    Mode:       {Color.green('Single chunk (clipboard-ready)')}")
        else:
            print(f"    Mode:       {Color.yellow(f'Multi-chunk ({total_chunks} files)')}")
        print()

    # --- Generate chunks ---
    if not quiet and total_chunks > 1:
        progress = ProgressBar(total_chunks, prefix="Encoding")

    chunks_text = []
    chunk_raw_list = []

    for i in range(total_chunks):
        offset = i * bytes_per_chunk
        chunk_raw = compressed_data[offset:offset + bytes_per_chunk]

        # Apply Reed-Solomon
        if rs:
            chunk_raw = rs.encode(chunk_raw)

        chunk_raw_list.append(chunk_raw)

        header = build_chunk_header(
            session_id=session_id,
            filename=filename,
            chunk_index=i + 1,
            total_chunks=total_chunks,
            algorithm=comp_result_algo,
            level=comp_result_level,
            original_size=file_size,
            compressed_size=len(compressed_data),
            chunk_offset=offset,
            chunk_raw=chunk_raw,
            md5_original=md5_orig,
            sha256_original=sha256_orig,
            encrypted=encrypted,
            deduplicated=dedup_applied,
            encoding=encoding,
            rs_protected=(rs is not None),
        )

        chunk_text = format_chunk_text(header, chunk_raw)
        chunks_text.append(chunk_text)

        if not quiet and total_chunks > 1:
            progress.update(i + 1)

    if not quiet and total_chunks > 1:
        progress.finish()

    # --- Write output ---
    written_files = []

    if total_chunks == 1:
        # Single chunk
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)
            out_path = os.path.join(output_dir, f"{Path(filename).stem}.encoded.txt")
        else:
            out_path = os.path.join(os.path.dirname(filepath) or '.', f"{Path(filename).stem}.encoded.txt")

        with open(out_path, 'w', encoding='utf-8') as f:
            f.write(chunks_text[0])
        written_files.append(out_path)

        if not quiet:
            print(f"  {Color.cyan('Output:')}")
            print(f"    File: {Color.green(out_path)} ({len(chunks_text[0]):,} chars)")

        if auto_clipboard:
            if copy_to_clipboard(chunks_text[0]):
                if not quiet:
                    print(f"    {Color.green('✓ Copied to clipboard!')} Ready to paste.")
            else:
                if not quiet:
                    print(f"    {Color.dim('(clipboard unavailable)')}")

    else:
        # Multi-chunk with checksum in filenames
        if output_dir:
            folder = Path(output_dir)
        else:
            folder = Path(os.path.dirname(filepath) or '.') / f"{Path(filename).stem}_chunks"
        folder.mkdir(parents=True, exist_ok=True)

        if not quiet:
            print(f"  {Color.cyan('Output folder:')} {Color.green(str(folder))}")

        for i, (chunk_text, chunk_raw) in enumerate(zip(chunks_text, chunk_raw_list), 1):
            # Checksum in filename for visual verification
            chk = short_hash(chunk_raw, 6)
            chunk_filename = f"chunk_{i:03d}_of_{total_chunks:03d}_{chk}.txt"
            chunk_path = folder / chunk_filename
            with open(chunk_path, 'w', encoding='utf-8') as f:
                f.write(chunk_text)
            written_files.append(str(chunk_path))

            # QR code per chunk (optional)
            if use_qr:
                qr_path = folder / f"chunk_{i:03d}_qr.png"
                generate_chunk_qr(chunk_text, str(qr_path))

        if not quiet:
            for wf in written_files[:3]:
                print(f"    {os.path.basename(wf)}")
            if len(written_files) > 3:
                print(f"    ... ({len(written_files) - 3} more)")
            if use_qr:
                print(f"    + {total_chunks} QR code images")

    # --- Summary ---
    total_time = time.time() - total_start

    if not quiet:
        print()
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print(f"  {Color.bold('  ENCODE COMPLETE')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print()
        print(f"    Session:      {session_id}")
        print(f"    Compressed:   {fmt_bytes(file_size)} → {fmt_bytes(len(compressed_data))} ({comp_ratio*100:.1f}%)")
        print(f"    Chunks:       {total_chunks}")
        print(f"    Encoding:     {encoding} {'(25% savings vs base64)' if encoding == 'base85' else ''}")
        if rs:
            print(f"    RS protect:   {Color.green('Yes')} (self-healing if text corrupted)")
        if dedup_applied:
            print(f"    Dedup:        {Color.green('Applied')}")
        print(f"    Time:         {fmt_time(total_time*1000)}")
        if encrypted:
            print(f"    Encrypted:    {Color.green('AES-256-GCM')}")
        print()
        print(f"  {Color.cyan('Next Steps:')}")
        if total_chunks == 1:
            print(f"    1. Paste into cloud doc (already on clipboard)")
            print(f"    2. On target: copy from doc → save as .txt")
            print(f"    3. Run: python text_transfer.py D <file.txt>")
        else:
            print(f"    1. Each chunk → paste into a cloud doc")
            print(f"    2. On target: download/copy all → put in one folder")
            print(f"    3. Run: python text_transfer.py D <folder_path>")
            print(f"       {Color.dim('(order does not matter — chunks are self-describing)')}")
        print()

    return written_files


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python encoder.py <file> [options]")
        print("  --preview     Show chunk estimate only")
        print("  --output/-o   Output directory")
        print("  --password/-p Encryption password")
        print("  --algorithm/-a  auto|zstd|zlib|lzma|bz2")
        print("  --no-rs       Disable Reed-Solomon")
        print("  --no-dedup    Disable deduplication")
        print("  --qr          Generate QR images per chunk")
        print("  --base64      Use base64 instead of base85")
        sys.exit(1)

    fp = sys.argv[1]
    kwargs = {}
    i = 2
    while i < len(sys.argv):
        a = sys.argv[i]
        if a == '--preview': kwargs['preview_only'] = True
        elif a in ('-o', '--output'): i += 1; kwargs['output_dir'] = sys.argv[i]
        elif a in ('-p', '--password'): i += 1; kwargs['password'] = sys.argv[i]
        elif a in ('-a', '--algorithm'): i += 1; kwargs['algorithm'] = sys.argv[i]
        elif a in ('-c', '--chunk-size'): i += 1; kwargs['chunk_max_chars'] = int(sys.argv[i])
        elif a == '--no-rs': kwargs['use_rs'] = False
        elif a == '--no-dedup': kwargs['use_dedup'] = False
        elif a == '--qr': kwargs['use_qr'] = True
        elif a == '--base64': kwargs['encoding'] = 'base64'
        elif a in ('-q', '--quiet'): kwargs['quiet'] = True
        i += 1

    encode(fp, **kwargs)
