"""Normalize only the HFS+ and UDIF images we generate for ad-hoc builds."""
import hashlib
import mmap
import struct
import sys
import uuid


def normalize_hfs(image):
    # DiscRecording's HFS-only hybrid has an Apple Partition Map, then
    # one HFS+ partition. APM addresses are in 512-byte sectors.
    def u32(offset):
        return struct.unpack_from(">I", image, offset)[0]

    def u16(offset):
        return struct.unpack_from(">H", image, offset)[0]

    partition = 1024
    if image[partition:partition + 2] != b"PM" or image[partition + 48:partition + 58] != b"Apple_HFS\0":
        raise ValueError("expected a single Apple_HFS partition")
    start = u32(partition + 8) * 512
    end = start + u32(partition + 12) * 512
    headers = (start + 1024, end - 1024)
    # HFS+ times count seconds from 1904. Use 2000-01-01 UTC.
    date = struct.pack(">I", 3029529600)
    for h in headers:
        if image[h:h + 4] != b"H+\0\4":
            raise ValueError("unexpected HFS+ volume header")
        image[h + 16:h + 32] = date * 4
        image[h + 104:h + 112] = bytes(8)  # random volume ID

    # Walk the leaf chain of the contiguous catalog B-tree produced by
    # makehybrid. Folder and file records share the same metadata prefix.
    header = headers[0]
    block = u32(header + 40)
    catalog = header + 272
    base = start + u32(catalog + 16) * block
    size = u32(catalog + 20) * block
    if size != u32(catalog + 12) * block or base + size > end:
        raise ValueError("expected a contiguous HFS+ catalog")
    node_size = u16(base + 32)
    leaf = u32(base + 24)
    seen = set()
    while leaf:
        node = base + leaf * node_size
        if leaf in seen or node + node_size > base + size or image[node + 8] != 0xff:
            raise ValueError("invalid catalog leaf")
        seen.add(leaf)
        count = u16(node + 10)
        # A split leaves stale, timestamped records in the unused gap
        # between the live records and the reverse offset table.
        table = node + node_size - 2 * (count + 1)
        free = node + u16(table)
        if not node + 14 <= free <= table:
            raise ValueError("invalid catalog offset table")
        image[free:table] = bytes(table - free)
        for i in range(count):
            key = node + u16(node + node_size - 2 * (i + 1))
            record = key + 2 + u16(key)
            if u16(record) not in (1, 2):  # skip thread records
                continue
            if record + 80 > free:
                raise ValueError("invalid catalog record")
            image[record + 12:record + 32] = date * 5
            image[record + 32:record + 40] = bytes(8)  # uid, gid
            # Keep the file type and executable bit under different umasks.
            mode = u16(record + 42)
            permissions = 0o755 if mode & 0o111 else 0o644
            struct.pack_into(">H", image, record + 42, (mode & 0o170000) | permissions)
            # DiscRecording synthesizes Finder positions (-1,-1), which
            # invalidate strict code verification. Keep symlink type/creator.
            image[record + 58:record + 62] = bytes(4)
        leaf = u32(node)

    volume_id = hashlib.sha256(image).digest()[:8]
    for h in headers:
        image[h + 104:h + 112] = volume_id


def normalize_udif(image):
    # hdiutil convert generates a random segment UUID, outside both CRCs.
    trailer = len(image) - 512
    if image[trailer:trailer + 4] != b"koly" or struct.unpack_from(">II", image, trailer + 56) != (1, 1):
        raise ValueError("expected a single UDIF segment")
    image[trailer + 64:trailer + 80] = bytes(16)
    digest = hashlib.sha256(image).digest()
    image[trailer + 64:trailer + 80] = uuid.UUID(bytes=digest[:16], version=4).bytes


if __name__ == "__main__":
    with open(sys.argv[2], "r+b") as f, mmap.mmap(f.fileno(), 0) as data:
        {"hfs": normalize_hfs, "udif": normalize_udif}[sys.argv[1]](data)
