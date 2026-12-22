"""Archive a Farview distribution with stable order, modes and metadata."""
import gzip
from pathlib import Path
import shutil
import stat
import sys
import tarfile
import zipfile


def normalize(entry):
    entry.uid = entry.gid = entry.mtime = 0
    entry.uname = entry.gname = ""
    entry.mode = 0o755 if entry.isdir() or entry.mode & 0o111 else 0o644
    return entry


def archive(root, output, level=6):
    if output.suffix == ".zip":
        with zipfile.ZipFile(output, "w") as package:
            for path in sorted(root.rglob("*")):
                if path.is_symlink():
                    raise ValueError(f"unexpected symlink in app: {path}")
                if path.is_dir():
                    continue
                # ZipInfo defaults to the earliest representable date (1980).
                entry = zipfile.ZipInfo(path.relative_to(root.parent).as_posix())
                entry.compress_type = zipfile.ZIP_DEFLATED
                mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                entry.external_attr = (stat.S_IFREG | mode) << 16
                with path.open("rb") as src, package.open(entry, "w") as dest:
                    shutil.copyfileobj(src, dest)
    else:
        with output.open("wb") as raw, gzip.GzipFile(
            filename="", mode="wb", fileobj=raw, compresslevel=level, mtime=0
        ) as stream:
            with tarfile.open(fileobj=stream, mode="w", format=tarfile.GNU_FORMAT) as package:
                # TarFile.add recurses in sorted order and ignores extended attributes.
                package.add(root, arcname=root.name, filter=normalize)


if __name__ == "__main__":
    archive(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 6)
