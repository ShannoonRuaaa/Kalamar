"""Read, extract ExeFS, and build romfs.bin + index.json from an unencrypted Switch .nup package.

Usage:
  s3_nup.py info  <game.nup>
  s3_nup.py exefs <game.nup> <exefs_outdir>
  s3_nup.py romfs <game.nup> <romfs_outdir> <vendor_dir>

Layout (little-endian, matching RecompLauncher's nup.rs):
  0x00: magic "NUP\\x01", declared file size at 0x40 (u64)
  0x80: magic "TOC\\x01", ntitles (u32), ndirs (u64), nfiles (u64), strings_off (u64 rel 0x80), strings_sz (u64)
  0xb0: titles[ntitles], 0x40 bytes each: id (u64), root (u32), exefs_dir (u32), romfs_dir (u32), version (u32)
  dirs[ndirs]:   24 bytes each: name_off (u32), name_len (u32), first_child (u32), nchildren (u32), reserved (u64)
  files[nfiles]: 80 bytes each: name_off (u32), name_len (u32), size (u64), data_off (u64), stored_size (u64),
                 sha256 (32B), codec (u8 at +64: 0 raw, 1 zstd)
  children[]:    u32 node indices (< ndirs is dir, >= ndirs is file index node - ndirs)
  strings:       raw UTF-8 bytes at 0x80 + strings_off
"""
import hashlib
import json
import struct
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.stderr.reconfigure(encoding='utf-8', errors='replace')

NONE = 0xFFFFFFFF
CHUNK = 1 << 20
HEADER_SIZE = 80
ZSTD_MAGIC = b'\x28\xb5\x2f\xfd'


def _zstd_mod():
    try:
        from compression import zstd  # Python 3.14+
        return zstd
    except ImportError:
        import zstandard  # optional fallback if installed
        return zstandard


def _read_at(f, off, n):
    f.seek(off)
    data = f.read(n)
    if len(data) != n:
        raise ValueError(f'Truncated .nup read at {off:#x} ({len(data)} of {n} bytes)')
    return data


def _align4(n):
    return (n + 3) & ~3


def _romfs_hash(parent, name_bytes):
    h = parent ^ 123456789
    for b in name_bytes:
        h = (((h >> 5) | (h << 27)) ^ b) & 0xFFFFFFFF
    return h


def _hash_bucket_count(n):
    if n < 3:
        return 3
    if n < 19:
        return n | 1
    c = n
    while (c % 2 == 0 or c % 3 == 0 or c % 5 == 0 or c % 7 == 0 or
           c % 11 == 0 or c % 13 == 0 or c % 17 == 0):
        c += 1
    return c


class Nup:
    def __init__(self, f, file_len):
        self.f = f
        self.file_len = file_len
        head = _read_at(f, 0, 0x80)
        if head[:4] != b'NUP\x01':
            raise ValueError('Not a Switch .nup package (bad magic)')
        declared = struct.unpack_from('<Q', head, 0x40)[0]
        if declared != 0 and file_len < declared:
            raise ValueError(f'Incomplete .nup: {file_len >> 20} MiB of {declared >> 20} MiB')
        toc = _read_at(f, 0x80, 0x30)
        if toc[:4] != b'TOC\x01':
            raise ValueError('Invalid .nup TOC header')
        nt = struct.unpack_from('<I', toc, 4)[0]
        nd, nf, soff, ssz = struct.unpack_from('<QQQQ', toc, 8)
        if nt == 0 or nt > 64 or nd == 0 or nd > (1 << 24) or nf > (1 << 24):
            raise ValueError('Implausible .nup TOC counts')
        self.nt, self.nd, self.nf = nt, nd, nf
        self.dirs_at = 0xB0 + 0x40 * nt
        self.files_at = self.dirs_at + 24 * nd
        self.kids_at = self.files_at + 80 * nf
        self.strings_at = 0x80 + soff
        self.strings_sz = ssz
        if self.strings_at + ssz > file_len:
            raise ValueError('Truncated .nup string table')
        raw_titles = _read_at(f, 0xB0, nt * 0x40)
        self.titles = []
        for i in range(nt):
            tid, root, exefs, romfs, version = struct.unpack_from('<QIIII', raw_titles, i * 0x40)
            self.titles.append(dict(id=tid, root=root, exefs=exefs, romfs=romfs, version=version))
        self.strings = _read_at(f, self.strings_at, ssz)

    def _name(self, noff, nlen):
        if noff + nlen > self.strings_sz:
            raise ValueError('Out-of-bounds .nup name')
        s = self.strings[noff:noff + nlen].decode('utf-8')
        if s in ('.', '..') or '/' in s or '\\' in s or '\0' in s:
            raise ValueError(f'Unsafe .nup entry name: {s!r}')
        return s

    def _dir(self, idx):
        rec = _read_at(self.f, self.dirs_at + 24 * idx, 24)
        noff, nlen, first, count = struct.unpack_from('<IIII', rec, 0)
        return self._name(noff, nlen), first, count

    def _file(self, idx):
        rec = _read_at(self.f, self.files_at + 80 * idx, 80)
        noff, nlen, size, off, stored = struct.unpack_from('<IIQQQ', rec, 0)
        codec = rec[64]
        return dict(name=self._name(noff, nlen), size=size, off=off, stored=stored, codec=codec)

    def _children(self, first, count):
        if count == 0:
            return []
        raw = _read_at(self.f, self.kids_at + 4 * first, 4 * count)
        return list(struct.unpack(f'<{count}I', raw))

    def newest_title(self):
        return max(self.titles, key=lambda t: t['version'])

    def summary(self):
        base = min((t for t in self.titles if (t['id'] & 0xFFF) == 0), key=lambda t: t['version'], default=None)
        if base is None:
            return dict(base_id=None, has_update=False, update_version=None, dlc_count=0)
        upd = [t['version'] for t in self.titles if (t['id'] == base['id'] and t['version'] > base['version']) or t['id'] == (base['id'] | 0x800)]
        dlc = [t for t in self.titles if (t['id'] & ~0xFFF) == (base['id'] | 0x1000) and (t['id'] & 0xFFF) != 0]
        return dict(base_id=f'{base["id"]:016X}', has_update=bool(upd), update_version=max(upd) if upd else None, dlc_count=len(dlc))

    def read_file_bytes(self, rec):
        chunks = []
        self.stream_file(rec, chunks.append)
        return b''.join(chunks)

    def stream_file(self, rec, write):
        size, off, stored, codec = rec['size'], rec['off'], rec['stored'], rec['codec']
        if size == 0:
            return
        if off >= self.file_len:
            raise ValueError(f'Out-of-bounds data offset for {rec["name"]}')
        if codec == 0:
            if off + size > self.file_len:
                raise ValueError(f'Truncated raw file {rec["name"]}')
            self.f.seek(off)
            left = size
            while left:
                data = self.f.read(min(left, CHUNK))
                if not data:
                    raise ValueError(f'Unexpected EOF in {rec["name"]}')
                write(data)
                left -= len(data)
            return
        if codec != 1:
            raise ValueError(f'Unsupported .nup codec {codec} for {rec["name"]}')
        zstd = _zstd_mod()
        limit = stored if stored else min(size + (1 << 16), self.file_len - off)
        self.f.seek(off)
        raw = self.f.read(limit)
        if hasattr(zstd, 'decompress'):
            out = zstd.decompress(raw)
        else:
            out = zstd.ZstdDecompressor().decompress(raw, max_output_size=size)
        if len(out) != size:
            raise ValueError(f'Decompressed size mismatch for {rec["name"]}: {len(out)} != {size}')
        write(out)

    def walk_tree(self, dir_idx):
        """Returns a tree dict: {'name': str, 'dirs': [dict], 'files': [rec]}."""
        name, first, count = self._dir(dir_idx)
        node = dict(name=name, dirs=[], files=[])
        for child in self._children(first, count):
            if child < self.nd:
                node['dirs'].append(self.walk_tree(child))
            elif child < self.nd + self.nf:
                node['files'].append(self._file(child - self.nd))
        node['dirs'].sort(key=lambda d: d['name'])
        node['files'].sort(key=lambda f: f['name'])
        return node


def extract_exefs(nup_path, out_dir):
    with nup_path.open('rb') as f:
        nup = Nup(f, nup_path.stat().st_size)
        title = nup.newest_title()
        if title['exefs'] == NONE or title['exefs'] >= nup.nd:
            raise ValueError('This .nup package has no exefs directory')
        tree = nup.walk_tree(title['exefs'])
        out_dir.mkdir(parents=True, exist_ok=True)
        man = []
        for rec in tree['files']:
            data = nup.read_file_bytes(rec)
            (out_dir / rec['name']).write_bytes(data)
            man.append(dict(name=rec['name'], size=len(data), sha256=hashlib.sha256(data).hexdigest()))
            print('wrote', rec['name'], len(data), flush=True)
        (out_dir.parent / 'extraction-manifest.json').write_text(
            json.dumps(dict(source=str(nup_path), title_version=title['version'], files=man), indent=2),
            encoding='utf-8',
        )


def build_romfs(nup_path, out_dir, vendor_dir):
    sys.path.insert(0, str(vendor_dir))
    from extract_romfs import index_romfs

    with nup_path.open('rb') as f:
        nup = Nup(f, nup_path.stat().st_size)
        title = nup.newest_title()
        if title['romfs'] == NONE or title['romfs'] >= nup.nd:
            raise ValueError('This .nup package has no romfs directory')
        root = nup.walk_tree(title['romfs'])
        root['name'] = ''

        dir_nodes = []
        file_nodes = []

        def collect(node, parent_idx):
            idx = len(dir_nodes)
            dir_nodes.append(dict(name=node['name'].encode('utf-8'), parent=parent_idx, sibling=NONE, child=NONE, file=NONE, offset=0))
            prev_file = NONE
            for frec in node['files']:
                fidx = len(file_nodes)
                file_nodes.append(dict(name=frec['name'].encode('utf-8'), parent=idx, next=NONE, data_off=0, size=frec['size'], rec=frec))
                if prev_file == NONE:
                    dir_nodes[idx]['file'] = fidx
                else:
                    file_nodes[prev_file]['next'] = fidx
                prev_file = fidx
            prev_dir = NONE
            for dnode in node['dirs']:
                cidx = collect(dnode, idx)
                if prev_dir == NONE:
                    dir_nodes[idx]['child'] = cidx
                else:
                    dir_nodes[prev_dir]['sibling'] = cidx
                prev_dir = cidx
            return idx

        collect(root, 0)

        # Assign metadata table offsets (root starts at 0).
        dir_off = 0
        for d in dir_nodes:
            d['offset'] = dir_off
            dir_off += _align4(24 + len(d['name']))
        file_off = 0
        data_pos = 0
        for fi in file_nodes:
            fi['offset'] = file_off
            fi['data_off'] = data_pos
            file_off += _align4(32 + len(fi['name']))
            data_pos = (data_pos + fi['size'] + 15) & ~15

        dir_buckets = _hash_bucket_count(len(dir_nodes))
        file_buckets = _hash_bucket_count(len(file_nodes))
        dir_hash = [NONE] * dir_buckets
        file_hash = [NONE] * file_buckets

        dir_meta = bytearray(dir_off)
        for idx, d in enumerate(dir_nodes):
            parent_off = dir_nodes[d['parent']]['offset']
            bucket = _romfs_hash(parent_off, d['name']) % dir_buckets
            hash_next = dir_hash[bucket]
            dir_hash[bucket] = d['offset']
            sib_off = NONE if d['sibling'] == NONE else dir_nodes[d['sibling']]['offset']
            child_off = NONE if d['child'] == NONE else dir_nodes[d['child']]['offset']
            first_file_off = NONE if d['file'] == NONE else file_nodes[d['file']]['offset']
            struct.pack_into('<6I', dir_meta, d['offset'], parent_off, sib_off, child_off, first_file_off, hash_next, len(d['name']))
            dir_meta[d['offset'] + 24:d['offset'] + 24 + len(d['name'])] = d['name']

        file_meta = bytearray(file_off)
        for fi in file_nodes:
            parent_off = dir_nodes[fi['parent']]['offset']
            bucket = _romfs_hash(parent_off, fi['name']) % file_buckets
            hash_next = file_hash[bucket]
            file_hash[bucket] = fi['offset']
            next_off = NONE if fi['next'] == NONE else file_nodes[fi['next']]['offset']
            struct.pack_into('<IIQQII', file_meta, fi['offset'], parent_off, next_off, fi['data_off'], fi['size'], hash_next, len(fi['name']))
            file_meta[fi['offset'] + 32:fi['offset'] + 32 + len(fi['name'])] = fi['name']

        dir_hash_bytes = struct.pack(f'<{dir_buckets}I', *dir_hash)
        file_hash_bytes = struct.pack(f'<{file_buckets}I', *file_hash)

        dh_off = HEADER_SIZE
        dm_off = dh_off + len(dir_hash_bytes)
        fh_off = dm_off + len(dir_meta)
        fm_off = fh_off + len(file_hash_bytes)
        data_start = (fm_off + len(file_meta) + 15) & ~15

        out_dir.mkdir(parents=True, exist_ok=True)
        image_path = out_dir / 'romfs.bin'
        part_path = out_dir / 'romfs.bin.part'
        digest = hashlib.sha256()

        def write_all(out, data):
            out.write(data)
            digest.update(data)

        with part_path.open('wb') as out:
            header = struct.pack(
                '<10Q',
                HEADER_SIZE,
                dh_off, len(dir_hash_bytes),
                dm_off, len(dir_meta),
                fh_off, len(file_hash_bytes),
                fm_off, len(file_meta),
                data_start,
            )
            write_all(out, header)
            write_all(out, dir_hash_bytes)
            write_all(out, dir_meta)
            write_all(out, file_hash_bytes)
            write_all(out, file_meta)
            pad = data_start - (fm_off + len(file_meta))
            if pad:
                write_all(out, bytes(pad))
            for i, fi in enumerate(file_nodes):
                nup.stream_file(fi['rec'], lambda chunk: write_all(out, chunk))
                rem = (16 - (fi['size'] % 16)) % 16
                if rem:
                    write_all(out, bytes(rem))
                if (i + 1) % 256 == 0 or i + 1 == len(file_nodes):
                    print(f'romfs: {i + 1}/{len(file_nodes)}', flush=True)
        part_path.replace(image_path)

    files = index_romfs(image_path)
    report = dict(
        status='pass',
        romfs_size=image_path.stat().st_size,
        romfs_sha256=digest.hexdigest(),
        files=files,
        integrity='Built from unencrypted .nup package',
    )
    (out_dir / 'index.json').write_text(json.dumps(report, indent=1), encoding='utf-8')
    print(f'done files {len(files)} size {image_path.stat().st_size} sha256 {digest.hexdigest()}', flush=True)


def main():
    if len(sys.argv) < 3:
        sys.exit('usage: s3_nup.py <info|exefs|romfs> <game.nup> [args...]')
    mode = sys.argv[1]
    nup_path = Path(sys.argv[2])
    if mode == 'info':
        with nup_path.open('rb') as f:
            print(json.dumps(Nup(f, nup_path.stat().st_size).summary()))
    elif mode == 'exefs':
        extract_exefs(nup_path, Path(sys.argv[3]))
    elif mode == 'romfs':
        build_romfs(nup_path, Path(sys.argv[3]), Path(sys.argv[4]))
    else:
        sys.exit(f'unknown mode: {mode}')


if __name__ == '__main__':
    main()
