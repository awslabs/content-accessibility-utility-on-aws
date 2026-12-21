# Copyright 2025 Amazon.com, Inc. or its affiliates.
# SPDX-License-Identifier: Apache-2.0

"""
Safe ZIP extraction for uploaded archives.

Uploaded archives are untrusted. ``safe_extract_zip`` confines every member to
the destination directory and caps the member count, the size of each file and
the total uncompressed size, so a crafted archive can neither write outside the
destination nor exhaust memory or disk.
"""

import os
import re
import stat
import tempfile
import zipfile
import zlib
from typing import List

# Defaults sized for a document bundle (HTML, CSS, images). Override per call.
DEFAULT_MAX_MEMBERS = 5_000
DEFAULT_MAX_FILE_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 500 * 1024 * 1024
# Highest allowed uncompressed/compressed ratio for a single file. Only checked
# above ``_RATIO_MIN_BYTES`` so small, very compressible files do not trip it.
DEFAULT_MAX_RATIO = 200
_RATIO_MIN_BYTES = 1024 * 1024
_CHUNK = 64 * 1024
_DRIVE = re.compile(r"^[A-Za-z]:")


class UnsafeZipError(ValueError):
    """Raised when an archive member is unsafe or a size limit is exceeded."""


def _check_member_name(name: str) -> str:
    """Return the member path with ``/`` separators, or raise ``UnsafeZipError``."""
    posix = name.replace("\\", "/")
    if not posix or "\x00" in posix:
        raise UnsafeZipError(f"Unsafe path in zip (empty or NUL): {name!r}")
    if posix.startswith("/") or _DRIVE.match(posix):
        raise UnsafeZipError(f"Unsafe path in zip (absolute path): {name}")
    if ".." in posix.split("/"):
        raise UnsafeZipError(f"Unsafe path in zip (path traversal): {name}")
    return posix


def safe_extract_zip(
    zf: zipfile.ZipFile,
    dest_dir: str,
    *,
    max_members: int = DEFAULT_MAX_MEMBERS,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_ratio: int = DEFAULT_MAX_RATIO,
) -> List[str]:
    """
    Extract ``zf`` into ``dest_dir`` after validating every member.

    All members are validated before anything is written. Files are then copied
    in chunks and the real number of bytes written is counted against the limits as well
    (the header sizes are checked first, but are not trusted).

    Args:
        zf: An open ZipFile.
        dest_dir: Directory to extract into (created if needed).
        max_members: Maximum number of entries in the archive.
        max_file_bytes: Maximum uncompressed size of one file.
        max_total_bytes: Maximum uncompressed size of all files together.
        max_ratio: Maximum uncompressed/compressed ratio of a file larger than 1 MiB.

    Returns:
        The paths of the files written.

    Raises:
        UnsafeZipError: A member path is absolute, has a drive letter or ``..``,
            resolves outside ``dest_dir``, is a symlink or other special file,
            a limit is exceeded, or an entry cannot be extracted (name collision,
            corrupt or encrypted data). Files already written are left in place;
            callers extract into a scratch directory and discard it on error.
    """
    infos = zf.infolist()
    if len(infos) > max_members:
        raise UnsafeZipError(f"Zip has too many entries ({len(infos)} > {max_members})")

    os.makedirs(dest_dir, exist_ok=True)
    root = os.path.realpath(dest_dir)

    declared_total = 0
    plan = []
    for info in infos:
        posix = _check_member_name(info.filename)
        kind = stat.S_IFMT(info.external_attr >> 16)  # 0 when the zip sets no type
        if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise UnsafeZipError(
                f"Unsafe entry in zip (symlink or special file): {info.filename}"
            )
        target = os.path.realpath(os.path.join(root, *posix.split("/")))
        if target != root and not target.startswith(root + os.sep):
            raise UnsafeZipError(
                f"Unsafe path in zip (path traversal): {info.filename}"
            )
        if info.is_dir():
            plan.append((info, target))
            continue
        if info.file_size > max_file_bytes:
            raise UnsafeZipError(
                f"Zip entry too large: {info.filename} ({info.file_size} bytes)"
            )
        if info.file_size > _RATIO_MIN_BYTES and info.file_size > max_ratio * max(
            info.compress_size, 1
        ):
            raise UnsafeZipError(
                f"Zip entry has a suspicious compression ratio: {info.filename}"
            )
        declared_total += info.file_size
        if declared_total > max_total_bytes:
            raise UnsafeZipError(
                f"Zip is too large when uncompressed (> {max_total_bytes} bytes)"
            )
        plan.append((info, target))

    written: List[str] = []
    total = 0
    try:
        for info, target in plan:
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            # Re-check after creating parents: links inside the archive are
            # rejected, but a link already present in dest_dir could redirect us.
            real_parent = os.path.realpath(os.path.dirname(target))
            if real_parent != root and not real_parent.startswith(root + os.sep):
                raise UnsafeZipError(
                    f"Unsafe path in zip (path traversal): {info.filename}"
                )
            total = _write_member(
                zf, info, target, total, max_file_bytes, max_total_bytes
            )
            written.append(target)
    except (
        OSError,
        zipfile.BadZipFile,
        zlib.error,
        RuntimeError,
        NotImplementedError,
    ) as exc:
        # Name collisions (file vs directory), corrupt data, encrypted or
        # unsupported entries. The OS error text is not passed on.
        raise UnsafeZipError(
            f"Could not extract zip entry ({type(exc).__name__})"
        ) from exc
    return written


def _write_member(zf, info, target, total, max_file_bytes, max_total_bytes):
    """
    Stream one member to a new temporary file next to ``target``, then move it into
    place with ``os.replace``. The temporary file is created exclusively, and the
    replace swaps the directory entry, so a symlink or hardlink already at ``target``
    is never written through. Returns the updated running total.
    """
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".zip-")
    size = 0
    try:
        with os.fdopen(fd, "wb") as out, zf.open(info) as src:
            while True:
                chunk = src.read(_CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                total += len(chunk)
                if size > max_file_bytes or total > max_total_bytes:
                    raise UnsafeZipError(
                        f"Zip is too large when uncompressed: {info.filename}"
                    )
                out.write(chunk)
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return total
