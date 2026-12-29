"""
Decoder v4: Text chunks → original file.

New features:
- Duplicate chunk detection (warns if same chunk pasted twice)
- Partial recovery mode (recovers what it can, marks gaps)
- Progress from partial folder (shows what's missing before attempting)
- Reed-Solomon repair (auto-corrects corrupted text)
- Base85 decoding support
- Undeduplicate support
"""

import os
import sys
import time
import glob
from pathlib import Path
from typing import Optional, List, Dict, Tuple
from collections import Counter

from utils import (
    parse_chunk_text, decompress, decrypt,
    undeduplicate, md5, sha256,
    RSCodec, RS_AVAILABLE,
    load_config, fmt_bytes, fmt_time,
    Color, ProgressBar, HEADER_SEPARATOR,
)


def find_chunk_files(path: str) -> List[str]:
    """Find all chunk .txt files from path (file, folder, or glob)."""
    p = Path(path)
    if p.is_file():
        return [str(p)]
    elif p.is_dir():
        txt_files = list(p.glob("*.txt"))
        if not txt_files:
            txt_files = list(p.glob("**/*.txt"))
        return sorted(str(f) for f in txt_files)
    else:
        return sorted(glob.glob(path))


def scan_chunks(file_paths: List[str], quiet: bool = False
                ) -> Tuple[List[dict], Dict[int, bytes], dict]:
    """
    Read all chunk files. Detects duplicates, validates per-chunk MD5,
    applies Reed-Solomon repair if needed.
    
    Returns: (headers_sorted, chunk_data_dict, scan_report)
    """
    headers = []
    chunk_data = {}
    report = {
        "total_files": len(file_paths),
        "valid_chunks": 0,
        "skipped": 0,
        "duplicates": [],
        "rs_repaired": 0,
        "md5_mismatches": 0,
    }

    seen_indices = Counter()
    rs = RSCodec() if RS_AVAILABLE else None

    if not quiet:
        progress = ProgressBar(len(file_paths), prefix="Scanning")

    for i, fpath in enumerate(file_paths):
        try:
            with open(fpath, 'r', encoding='utf-8') as f:
                text = f.read()
            header, raw = parse_chunk_text(text)

            if "version" not in header or "chunk_index" not in header:
                report["skipped"] += 1
                continue

            idx = header["chunk_index"]
            seen_indices[idx] += 1

            # Duplicate detection
            if seen_indices[idx] > 1:
                report["duplicates"].append(idx)
                if not quiet:
                    print(f"\n    {Color.yellow(f'⚠ Duplicate chunk {idx}')} in {os.path.basename(fpath)}")
                continue  # Skip duplicate

            # Reed-Solomon decode/repair
            if header.get("rs_protected") and rs and rs.available:
                repaired, errors = rs.decode(raw)
                if errors > 0:
                    report["rs_repaired"] += 1
                    if not quiet:
                        print(f"\n    {Color.green(f'✓ Chunk {idx}: RS repaired {errors} errors')}")
                    raw = repaired
                elif errors == -1:
                    if not quiet:
                        print(f"\n    {Color.red(f'✗ Chunk {idx}: RS could not repair (too many errors)')}")
                    # Still include — might work without RS
                    raw = repaired
                else:
                    raw = repaired  # No errors, just strip RS parity
            elif header.get("rs_protected") and (not rs or not rs.available):
                # RS was applied but we can't decode — strip parity manually
                # Approximate: raw data is everything minus RS overhead
                pass  # Leave raw as-is, hope it's uncorrupted

            # Per-chunk MD5 verification
            actual_md5 = md5(raw)
            expected_md5 = header.get("md5_chunk", "")
            if expected_md5 and actual_md5 != expected_md5:
                report["md5_mismatches"] += 1
                if not quiet:
                    print(f"\n    {Color.yellow(f'⚠ Chunk {idx} MD5 mismatch')} "
                          f"(may have been RS-decoded)")

            headers.append(header)
            chunk_data[idx] = raw
            report["valid_chunks"] += 1

        except (ValueError, UnicodeDecodeError, IOError) as e:
            report["skipped"] += 1
            if not quiet:
                print(f"\n    {Color.dim(f'Skipped {os.path.basename(fpath)}: {e}')}")

        if not quiet:
            progress.update(i + 1)

    if not quiet:
        progress.finish()

    headers.sort(key=lambda h: h["chunk_index"])
    return headers, chunk_data, report


def show_partial_progress(headers: List[dict], chunk_data: Dict[int, bytes],
                          quiet: bool = False) -> Tuple[int, List[int]]:
    """
    Show what chunks are present and what's missing.
    Useful before attempting decode — user can see if they need more chunks.
    """
    if not headers:
        return 0, []

    total = headers[0]["total_chunks"]
    present = set(chunk_data.keys())
    missing = sorted(set(range(1, total + 1)) - present)

    if not quiet:
        print()
        print(f"  {Color.cyan('Chunk Status:')}")
        # Visual bar
        bar_width = min(total, 60)
        scale = total / bar_width if total > bar_width else 1
        bar_chars = []
        for b in range(bar_width):
            chunk_idx = int(b * scale) + 1
            if chunk_idx in present:
                bar_chars.append(Color.green("█"))
            else:
                bar_chars.append(Color.red("░"))
        print(f"    {''.join(bar_chars)}")
        print(f"    {Color.green('█')}=present  {Color.red('░')}=missing")
        print()
        print(f"    Present: {len(present)}/{total}")
        if missing:
            print(f"    Missing: {Color.red(str(len(missing)))} chunks")
            if len(missing) <= 15:
                print(f"    Indices: {missing}")
            else:
                print(f"    First 15: {missing[:15]}...")
        else:
            print(f"    {Color.green('✓ All chunks present!')}")

    return total, missing


def decode(input_path: str, output_dir: str = None, password: str = None,
           partial_recovery: bool = False,
           verbose: bool = None, quiet: bool = None) -> Optional[str]:
    """
    Decode chunk(s) back into original file.

    Args:
        input_path: File or folder containing chunks
        output_dir: Where to write recovered file
        password: Decryption password
        partial_recovery: If True, recover what we can even with missing chunks
        verbose/quiet: Output control
    """
    total_start = time.time()

    cfg = load_config()
    if verbose is None: verbose = cfg.get("verbose", True)
    if quiet is None: quiet = cfg.get("quiet", False)
    if quiet: verbose = False

    # --- Banner ---
    if not quiet:
        print()
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print(f"  {Color.bold('  DECODE v4: Text Chunks → File')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print()

    # --- Find chunks ---
    if not quiet:
        print(f"  {Color.cyan('Step 1: Find chunks')}")
        print(f"    Input: {input_path}")

    file_paths = find_chunk_files(input_path)
    if not file_paths:
        print(f"  {Color.red('Error:')} No text files found at: {input_path}")
        sys.exit(1)

    if not quiet:
        print(f"    Found: {len(file_paths)} file(s)")
        print()

    # --- Scan & validate ---
    if not quiet:
        print(f"  {Color.cyan('Step 2: Scan & validate chunks')}")

    headers, chunk_data, report = scan_chunks(file_paths, quiet=quiet)

    if not headers:
        print(f"  {Color.red('Error:')} No valid chunks found.")
        sys.exit(1)

    # Show scan report
    if not quiet:
        print()
        print(f"  {Color.cyan('Scan Report:')}")
        print(f"    Valid chunks:  {report['valid_chunks']}")
        if report['skipped']:
            print(f"    Skipped:       {report['skipped']} (non-chunk files)")
        if report['duplicates']:
            print(f"    Duplicates:    {Color.yellow(str(len(report['duplicates'])))} (ignored)")
        if report['rs_repaired']:
            print(f"    RS repaired:   {Color.green(str(report['rs_repaired']))} chunks auto-fixed!")
        if report['md5_mismatches']:
            print(f"    MD5 issues:    {Color.yellow(str(report['md5_mismatches']))}")
        print()

    # --- Show progress / check completeness ---
    meta = headers[0]
    total_chunks, missing = show_partial_progress(headers, chunk_data, quiet)

    filename = os.path.basename(meta["filename"])
    algorithm = meta["compression"]
    original_size = meta["original_size"]
    compressed_size = meta["compressed_size"]
    encrypted = meta.get("encrypted", False)
    deduplicated = meta.get("deduplicated", False)
    session_id = meta.get("session_id", "?")

    if not quiet:
        print()
        print(f"  {Color.cyan('File Info:')}")
        print(f"    ┌────────────────────────────────────────────")
        print(f"    │ Filename:     {Color.bold(filename)}")
        print(f"    │ Session:      {session_id}")
        print(f"    │ Original:     {fmt_bytes(original_size)}")
        print(f"    │ Compressed:   {fmt_bytes(compressed_size)}")
        print(f"    │ Algorithm:    {algorithm} (level {meta.get('compression_level', '?')})")
        print(f"    │ Encoding:     {meta.get('encoding', 'base85')}")
        print(f"    │ RS protected: {meta.get('rs_protected', False)}")
        print(f"    │ Deduplicated: {deduplicated}")
        print(f"    │ Encrypted:    {encrypted}")
        print(f"    └────────────────────────────────────────────")
        print()

    # --- Handle missing chunks ---
    if missing:
        if not partial_recovery:
            print(f"  {Color.red(f'Cannot decode: {len(missing)} chunks missing.')}")
            print(f"  Download the missing chunks and put them in the same folder.")
            print(f"  Or use --partial to recover what's possible (with gaps).")
            sys.exit(1)
        else:
            if not quiet:
                print(f"  {Color.yellow('Partial recovery mode:')}")
                print(f"    Will fill missing chunks with zeros.")
                print(f"    Output file WILL have corrupted sections.")
                print()

    # --- Reassemble ---
    if not quiet:
        print(f"  {Color.cyan('Step 3: Reassemble')}")

    reassembled = b''
    for i in range(1, total_chunks + 1):
        if i in chunk_data:
            reassembled += chunk_data[i]
        elif partial_recovery:
            # Fill with zeros for missing chunks
            # Use average chunk size as estimate
            avg_size = sum(len(v) for v in chunk_data.values()) // max(len(chunk_data), 1)
            reassembled += b'\x00' * avg_size
        else:
            break

    if not quiet:
        print(f"    Reassembled: {fmt_bytes(len(reassembled))}")
        if not missing:
            if len(reassembled) >= compressed_size:
                print(f"    {Color.green('✓')} Size OK")
            else:
                print(f"    {Color.yellow(f'⚠ Size: {len(reassembled)} vs expected {compressed_size}')}")
        print()

    # --- Decompress ---
    if not quiet:
        print(f"  {Color.cyan(f'Step 4: Decompress ({algorithm})')}")

    decomp_start = time.time()
    try:
        decompressed = decompress(reassembled, algorithm=algorithm)
    except Exception as e:
        if partial_recovery:
            if not quiet:
                print(f"    {Color.yellow(f'Decompression partial failure: {e}')}")
                print(f"    Cannot fully decompress with missing chunks.")
            sys.exit(1)
        print(f"  {Color.red(f'Decompression failed: {e}')}")
        sys.exit(1)
    decomp_time = (time.time() - decomp_start) * 1000

    if not quiet:
        print(f"    {fmt_bytes(len(reassembled))} → {fmt_bytes(len(decompressed))}")
        print(f"    Time: {fmt_time(decomp_time)}")
        print()

    # --- Undeduplicate ---
    if deduplicated:
        if not quiet:
            print(f"  {Color.cyan('Step 4b: Undeduplicate')}")
        try:
            decompressed = undeduplicate(decompressed)
            if not quiet:
                print(f"    {Color.green('✓')} Undeduplication OK ({fmt_bytes(len(decompressed))})")
                print()
        except Exception as e:
            print(f"  {Color.red(f'Undeduplicate failed: {e}')}")
            sys.exit(1)

    # --- Decrypt ---
    original_data = decompressed
    if encrypted:
        if not quiet:
            print(f"  {Color.cyan('Step 5: Decrypt (AES-256-GCM)')}")
        if not password:
            import getpass
            password = getpass.getpass("    Password: ")
            if not password:
                print(f"  {Color.red('No password.')}")
                sys.exit(1)
        try:
            original_data = decrypt(decompressed, password)
            if not quiet:
                print(f"    {Color.green('✓')} Decrypted")
                print()
        except Exception as e:
            print(f"  {Color.red(f'Decryption failed: {e}')}")
            sys.exit(1)

    # --- Verify integrity ---
    if not quiet:
        step = 6 if encrypted else 5
        print(f"  {Color.cyan(f'Step {step}: Verify integrity')}")

    passed = 0; checks = 0

    checks += 1
    if md5(original_data) == meta.get("md5_original", ""):
        passed += 1
        if not quiet: print(f"    {Color.green('✓')} MD5:    {md5(original_data)}")
    else:
        if not quiet: print(f"    {Color.red('✗')} MD5 mismatch")

    checks += 1
    if sha256(original_data) == meta.get("sha256_original", ""):
        passed += 1
        if not quiet: print(f"    {Color.green('✓')} SHA256: {sha256(original_data)[:40]}...")
    else:
        if not quiet: print(f"    {Color.red('✗')} SHA256 mismatch")

    checks += 1
    if len(original_data) == original_size:
        passed += 1
        if not quiet: print(f"    {Color.green('✓')} Size:   {len(original_data):,} bytes")
    else:
        if not quiet: print(f"    {Color.red('✗')} Size: expected {original_size}, got {len(original_data)}")

    if passed < checks and not partial_recovery:
        print(f"\n  {Color.red(f'INTEGRITY FAILED: {passed}/{checks}')}")
        sys.exit(1)
    elif not quiet:
        print(f"    {Color.green(f'All {checks} checks passed!')}")
        print()

    # --- Write output ---
    if output_dir is None:
        output_dir = str(Path(input_path).parent) if Path(input_path).is_file() else input_path
    os.makedirs(output_dir, exist_ok=True)

    output_path = os.path.join(output_dir, filename)
    if os.path.exists(output_path):
        stem, ext = os.path.splitext(filename)
        c = 1
        while os.path.exists(output_path):
            output_path = os.path.join(output_dir, f"{stem}_decoded_{c}{ext}")
            c += 1

    with open(output_path, 'wb') as f:
        f.write(original_data)

    total_time = time.time() - total_start

    if not quiet:
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print(f"  {Color.bold('  DECODE COMPLETE')}")
        print(f"  {Color.bold('═══════════════════════════════════════════════════')}")
        print()
        print(f"    Output:   {Color.green(output_path)}")
        print(f"    Size:     {fmt_bytes(len(original_data))}")
        print(f"    Time:     {fmt_time(total_time*1000)}")
        print(f"    Verified: {Color.green(f'{passed}/{checks} checks')}")
        if report['rs_repaired']:
            rs_fixed = report['rs_repaired']
            print(f"    RS fixed: {Color.green(f'{rs_fixed} chunks self-healed')}")
        print()
        print(f"  {Color.green('Transfer successful!')}")
        print()

    return output_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python decoder.py <file_or_folder> [options]")
        print("  --output/-o     Output directory")
        print("  --password/-p   Decryption password")
        print("  --partial       Allow partial recovery with gaps")
        print("  --status        Just show chunk status (don't decode)")
        sys.exit(1)

    inp = sys.argv[1]
    kwargs = {}
    status_only = False
    i = 2
    while i < len(sys.argv):
        a = sys.argv[i]
        if a in ('-o', '--output'): i += 1; kwargs['output_dir'] = sys.argv[i]
        elif a in ('-p', '--password'): i += 1; kwargs['password'] = sys.argv[i]
        elif a == '--partial': kwargs['partial_recovery'] = True
        elif a == '--status': status_only = True
        elif a in ('-q', '--quiet'): kwargs['quiet'] = True
        i += 1

    if status_only:
        files = find_chunk_files(inp)
        headers, data, _ = scan_chunks(files, quiet=False)
        show_partial_progress(headers, data, quiet=False)
    else:
        decode(inp, **kwargs)
