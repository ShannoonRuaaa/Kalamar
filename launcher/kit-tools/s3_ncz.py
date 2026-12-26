"""Decompress an .nsz or .xcz container into a temporary .nsp using engine/tools/ncz.py.

Usage: s3_ncz.py <source.nsz|source.xcz> <out.nsp> <engine_tools_dir>
"""
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.stderr.reconfigure(encoding='utf-8', errors='replace')

src, dst, tools_dir = map(Path, sys.argv[1:4])
sys.path.insert(0, str(tools_dir))
import ncz  # noqa: E402

shown = [-1]


def progress(done, total):
    pct = done * 100 // max(total, 1)
    if pct != shown[0] and (pct % 5 == 0 or pct == 100):
        shown[0] = pct
        print(f'ncz: {pct}%', flush=True)


kind = ncz.unpack(src, dst, progress)
print(f'ncz: unpacked {kind} -> {dst}', flush=True)
