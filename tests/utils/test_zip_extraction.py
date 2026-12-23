# Copyright 2025 Amazon.com, Inc. or its affiliates.
# SPDX-License-Identifier: Apache-2.0

"""Uploaded ZIP archives are untrusted: extraction must stay inside the target and be size-capped."""

import importlib.util
import os
import shutil
import stat
import zipfile
from pathlib import Path

import pytest

from content_accessibility_utility_on_aws.agent import pipeline
from content_accessibility_utility_on_aws.agent.pipeline import _safe_extract_zip
from content_accessibility_utility_on_aws.utils.zip_utils import (
    UnsafeZipError,
    safe_extract_zip,
)

_FILE_UTILS = Path(__file__).resolve().parents[2] / "webapp" / "utils" / "file_utils.py"


def _webapp_extract():
    spec = importlib.util.spec_from_file_location("webapp_file_utils", _FILE_UTILS)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.extract_zip_file


def _zip(path, members):
    """members: list of (name, bytes) or (ZipInfo, bytes)."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members:
            zf.writestr(name, data)
    return str(path)


def _symlink_member(name, target):
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    return info, target


def _extract(zip_path, dest, **kw):
    with zipfile.ZipFile(zip_path) as zf:
        return safe_extract_zip(zf, str(dest), **kw)


def _tree(root):
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*"))


def test_normal_archive_is_extracted(tmp_path):
    z = _zip(
        tmp_path / "ok.zip",
        [("index.html", b"<html></html>"), ("images/a.png", b"png"), ("css/", b"")],
    )
    dest = tmp_path / "out"
    written = _extract(z, dest)
    assert (dest / "index.html").read_bytes() == b"<html></html>"
    assert (dest / "images" / "a.png").read_bytes() == b"png"
    assert (dest / "css").is_dir()
    assert len(written) == 2


@pytest.mark.parametrize(
    "name",
    [
        "../evil.txt",
        "a/../../evil.txt",
        "a/../../../etc/passwd",
        "..\\evil.txt",
        "/etc/cron.d/evil",
        "\\evil.txt",
        "C:/evil.txt",
        "C:\\Windows\\evil.txt",
        "c:evil.txt",
    ],
)
def test_path_escapes_are_rejected_and_nothing_is_written(tmp_path, name):
    z = _zip(tmp_path / "bad.zip", [("index.html", b"x"), (name, b"pwn")])
    dest = tmp_path / "out"
    with pytest.raises(UnsafeZipError):
        _extract(z, dest)
    assert _tree(dest) == []  # validation happens before any write
    assert not (tmp_path / "evil.txt").exists()


def test_prefix_sibling_directory_is_rejected(tmp_path):
    # The old check was a bare startswith(): a sibling that shares the prefix passed it.
    dest = tmp_path / "extracted_zip"
    z = _zip(tmp_path / "bad.zip", [("../extracted_zip_evil/x.txt", b"pwn")])
    with pytest.raises(UnsafeZipError):
        _extract(z, dest)
    assert not (tmp_path / "extracted_zip_evil").exists()


def test_symlink_member_is_rejected(tmp_path):
    z = _zip(
        tmp_path / "link.zip",
        [("index.html", b"x"), _symlink_member("link", "/etc")],
    )
    dest = tmp_path / "out"
    with pytest.raises(UnsafeZipError, match="symlink"):
        _extract(z, dest)
    assert _tree(dest) == []


def test_write_through_preexisting_symlink_is_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    dest = tmp_path / "out"
    dest.mkdir()
    os.symlink(outside, dest / "sub")
    z = _zip(tmp_path / "via.zip", [("sub/x.txt", b"pwn")])
    with pytest.raises(UnsafeZipError):
        _extract(z, dest)
    assert not (outside / "x.txt").exists()


def test_zip_bomb_high_ratio_is_rejected(tmp_path):
    z = _zip(tmp_path / "bomb.zip", [("zeros.html", b"\0" * (20 * 1024 * 1024))])
    assert os.path.getsize(z) < 100 * 1024  # ~20 MiB of zeros compresses to ~20 KiB
    dest = tmp_path / "out"
    with pytest.raises(UnsafeZipError, match="ratio"):
        _extract(z, dest)
    assert _tree(dest) == []


def test_total_size_cap_is_enforced(tmp_path):
    z = _zip(tmp_path / "t.zip", [(f"{i}.html", os.urandom(600)) for i in range(4)])
    with pytest.raises(UnsafeZipError, match="too large"):
        _extract(z, tmp_path / "out", max_total_bytes=2000)


def test_per_file_cap_is_enforced(tmp_path):
    z = _zip(tmp_path / "f.zip", [("big.html", os.urandom(5000))])
    with pytest.raises(UnsafeZipError, match="too large"):
        _extract(z, tmp_path / "out", max_file_bytes=1000)


def test_member_count_cap_is_enforced(tmp_path):
    z = _zip(tmp_path / "m.zip", [(f"{i}.html", b"x") for i in range(11)])
    with pytest.raises(UnsafeZipError, match="too many"):
        _extract(z, tmp_path / "out", max_members=10)


def test_pipeline_wrapper_rejects_zip_slip(tmp_path):
    z = _zip(tmp_path / "bad.zip", [("../evil.txt", b"pwn")])
    with zipfile.ZipFile(z) as zf, pytest.raises(ValueError):
        _safe_extract_zip(zf, str(tmp_path / "out"))
    assert not (tmp_path / "evil.txt").exists()


def test_webapp_extract_returns_html_files_and_rejects_bad_members(tmp_path):
    extract_zip_file = _webapp_extract()
    good = _zip(
        tmp_path / "g.zip", [("b/two.html", b"2"), ("one.html", b"1"), ("a.png", b"p")]
    )
    files = extract_zip_file(good, str(tmp_path / "g_out"))
    assert [os.path.basename(f) for f in files] == ["two.html", "one.html"] or len(
        files
    ) == 2

    bad = _zip(tmp_path / "b.zip", [("../../evil.html", b"pwn")])
    with pytest.raises(UnsafeZipError):
        extract_zip_file(bad, str(tmp_path / "b_out"))
    assert not (tmp_path.parent / "evil.html").exists()


# --- hardening of the write itself --------------------------------------------


def test_preexisting_hardlink_is_not_written_through(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("ORIGINAL")
    dest = tmp_path / "out"
    dest.mkdir()
    os.link(outside, dest / "index.html")
    z = _zip(tmp_path / "h.zip", [("index.html", b"NEW")])
    _extract(z, dest)
    assert outside.read_text() == "ORIGINAL"
    assert (dest / "index.html").read_bytes() == b"NEW"


def test_preexisting_symlink_file_pointing_outside_is_rejected(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("ORIGINAL")
    dest = tmp_path / "out"
    dest.mkdir()
    os.symlink(outside, dest / "index.html")
    z = _zip(tmp_path / "s.zip", [("index.html", b"NEW")])
    with pytest.raises(UnsafeZipError):
        _extract(z, dest)
    assert outside.read_text() == "ORIGINAL"


def test_no_temporary_files_are_left_behind(tmp_path):
    dest = tmp_path / "out"
    z = _zip(tmp_path / "a.zip", [("a.html", b"1"), ("d/b.html", b"2")])
    _extract(z, dest)
    assert not [n for n in _tree(dest) if ".zip-" in n]
    bad = _zip(tmp_path / "b.zip", [("a.html", os.urandom(5000))])
    with pytest.raises(UnsafeZipError):
        _extract(bad, tmp_path / "out2", max_file_bytes=1000)
    assert _tree(tmp_path / "out2") == []


def test_file_and_directory_name_collision_is_an_unsafe_zip_error(tmp_path):
    z = _zip(tmp_path / "c.zip", [("a", b"file"), ("a/b.html", b"x")])
    with pytest.raises(UnsafeZipError) as err:
        _extract(z, tmp_path / "out")
    assert str(tmp_path) not in str(err.value)  # no local paths in the message


def test_corrupt_member_is_an_unsafe_zip_error(tmp_path):
    z = tmp_path / "bad.zip"
    _zip(z, [("a.html", os.urandom(2000))])
    raw = bytearray(z.read_bytes())
    raw[60] ^= 0xFF  # flip a byte inside the stored data
    z.write_bytes(bytes(raw))
    with pytest.raises(UnsafeZipError):
        _extract(str(z), tmp_path / "out")


# --- callers --------------------------------------------------------------------


class _FakeS3:
    def __init__(self, source):
        self.source = source

    def download_file(self, bucket, key, dest):
        shutil.copy(self.source, dest)


def _materialize(monkeypatch, tmp_path, members):
    src = _zip(tmp_path / "upload.zip", members)
    monkeypatch.setattr(pipeline, "s3_client", _FakeS3(src))
    work = tmp_path / "work"
    work.mkdir()
    return pipeline._materialize_html_input(
        "bucket", "html/upload.zip", str(work)
    ), work


def test_pipeline_entry_point_extracts_a_normal_bundle(monkeypatch, tmp_path):
    (target, multi, name), work = _materialize(
        monkeypatch, tmp_path, [("index.html", b"<html></html>"), ("img/a.png", b"p")]
    )
    assert target.endswith("index.html") and multi is False and name == "upload"
    assert (work / "img" / "a.png").exists()


def test_pipeline_entry_point_rejects_symlink_member(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="symlink"):
        _materialize(
            monkeypatch,
            tmp_path,
            [("index.html", b"x"), _symlink_member("link", "/etc")],
        )
    assert not (tmp_path / "work" / "link").exists()


def test_pipeline_entry_point_rejects_zip_bomb(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="ratio"):
        _materialize(monkeypatch, tmp_path, [("z.html", b"\0" * (20 * 1024 * 1024))])
    assert not list((tmp_path / "work").glob("*.html"))


def test_pipeline_entry_point_rejects_zip_slip(monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        _materialize(monkeypatch, tmp_path, [("../evil.html", b"x")])
    assert not (tmp_path / "evil.html").exists()


def test_webapp_path_rejects_symlink_and_bomb(tmp_path):
    extract_zip_file = _webapp_extract()
    link = _zip(
        tmp_path / "l.zip", [("index.html", b"x"), _symlink_member("l", "/etc")]
    )
    with pytest.raises(UnsafeZipError, match="symlink"):
        extract_zip_file(link, str(tmp_path / "l_out"))
    bomb = _zip(tmp_path / "b.zip", [("z.html", b"\0" * (20 * 1024 * 1024))])
    with pytest.raises(UnsafeZipError, match="ratio"):
        extract_zip_file(bomb, str(tmp_path / "b_out"))
    assert _tree(tmp_path / "b_out") == []
