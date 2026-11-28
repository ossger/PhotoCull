"""XMP export integration test. First run downloads exiftool (~5MB)."""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

import piexif
import pytest
from PIL import Image

from photocull import models, server
from photocull.server import ExportBody
from photocull.shoot import Shoot


def _make_jpeg(path: Path) -> None:
    exif = {
        "0th": {piexif.ImageIFD.DateTime: b"2026:05:27 10:00:00"},
        "Exif": {piexif.ExifIFD.DateTimeOriginal: b"2026:05:27 10:00:00"},
    }
    Image.new("RGB", (320, 240), (40, 80, 120)).save(
        path, "JPEG", quality=85, exif=piexif.dump(exif)
    )


def _xmp(path: Path) -> str:
    """The XMP packet embedded in a JPEG ("" when it has none)."""
    exiftool = models.ensure_exiftool()
    out = subprocess.run(
        [str(exiftool), "-b", "-XMP", str(path)], capture_output=True, check=False
    )
    return out.stdout.decode("utf-8", errors="replace")


def _has_xmp(path: Path) -> bool:
    return "xmpmeta" in _xmp(path)


def test_export_writes_picks_with_rating_and_label(tmp_path: Path) -> None:
    for n in ("pick.jpg", "reject.jpg", "ignored.jpg"):
        _make_jpeg(tmp_path / n)

    shoot = Shoot(tmp_path)
    try:
        shoot.ingest()
        rows = {r["filename"]: r for r in shoot.list_images()}
        shoot.set_pick(rows["pick.jpg"]["id"], 1)
        shoot.set_stars(rows["pick.jpg"]["id"], 4)
        shoot.set_pick(rows["reject.jpg"]["id"], -1)
        # ignored.jpg left alone

        result = shoot.export_xmp(only_picked=False)
        assert result["written"] == 3, result

        pick_xmp = _xmp(tmp_path / "pick.jpg")
        reject_xmp = _xmp(tmp_path / "reject.jpg")
        ignored_xmp = _xmp(tmp_path / "ignored.jpg")

        # Pick = green label + 4 stars
        assert re.search(r"xmp:Rating>4<", pick_xmp), pick_xmp
        assert "xmp:Label>Pick<" in pick_xmp, pick_xmp
        # Reject = -1 rating (Adobe convention)
        assert re.search(r"xmp:Rating>-1<", reject_xmp), reject_xmp
        # Ignored = no rating/label tags written (or empty)
        assert "xmp:Rating>" not in ignored_xmp or "xmp:Rating></xmp:Rating>" in ignored_xmp
    finally:
        shoot.close()


def test_export_only_picked_filters(tmp_path: Path) -> None:
    for n in ("a.jpg", "b.jpg"):
        _make_jpeg(tmp_path / n)
    shoot = Shoot(tmp_path)
    try:
        shoot.ingest()
        rows = {r["filename"]: r for r in shoot.list_images()}
        shoot.set_pick(rows["a.jpg"]["id"], 1)
        result = shoot.export_xmp(only_picked=True)
        assert result["written"] == 1
        assert _has_xmp(tmp_path / "a.jpg")
        assert not _has_xmp(tmp_path / "b.jpg")
    finally:
        shoot.close()


def test_crop_round_trip_into_xmp(tmp_path: Path) -> None:
    _make_jpeg(tmp_path / "cropped.jpg")
    shoot = Shoot(tmp_path)
    try:
        shoot.ingest()
        row = shoot.list_images()[0]
        shoot.set_pick(row["id"], 1)
        shoot.set_crop(row["id"], 0.1, 0.2, 0.8, 0.9)

        # Crop persists to the row
        refreshed = shoot.get_image(row["id"])
        assert refreshed is not None
        assert refreshed["crop_left"] == 0.1
        assert refreshed["crop_top"] == 0.2
        assert refreshed["crop_right"] == 0.8
        assert refreshed["crop_bottom"] == 0.9

        shoot.export_xmp(only_picked=True)
        xmp = _xmp(tmp_path / "cropped.jpg")
        assert "crs:HasCrop>True<" in xmp
        # exiftool may emit with full precision; check the leading digits
        assert "crs:CropLeft>0.1" in xmp
        assert "crs:CropTop>0.2" in xmp
        assert "crs:CropRight>0.8" in xmp
        assert "crs:CropBottom>0.9" in xmp

        # Clearing the crop removes it on next export
        shoot.set_crop(row["id"], None, None, None, None)
        shoot.export_xmp(only_picked=True)
        xmp2 = _xmp(tmp_path / "cropped.jpg")
        assert "crs:HasCrop>True<" not in xmp2
    finally:
        shoot.close()


def test_crop_rejects_invalid_bounds(tmp_path: Path) -> None:
    _make_jpeg(tmp_path / "x.jpg")
    shoot = Shoot(tmp_path)
    try:
        shoot.ingest()
        row = shoot.list_images()[0]
        with pytest.raises(ValueError):
            shoot.set_crop(row["id"], 0.5, 0.0, 0.4, 1.0)  # left >= right
        with pytest.raises(ValueError):
            shoot.set_crop(row["id"], 0.0, 0.0, 1.0, 1.5)  # bottom > 1
        with pytest.raises(ValueError):
            shoot.set_crop(row["id"], 0.0, None, 1.0, 1.0)  # partial
    finally:
        shoot.close()


# ----- image_ids export (advanced-filter "Export matches") -----


def test_export_by_image_ids_filters(tmp_path: Path) -> None:
    for n in ("a.jpg", "b.jpg", "c.jpg"):
        _make_jpeg(tmp_path / n)
    shoot = Shoot(tmp_path)
    try:
        shoot.ingest()
        rows = {r["filename"]: r for r in shoot.list_images()}
        ids = [rows["a.jpg"]["id"], rows["c.jpg"]["id"]]

        # None of these are picked — image_ids alone must still select them,
        # independent of only_picked (the "export matches" path).
        result = shoot.export_xmp(only_picked=False, image_ids=ids)
        assert result["written"] == 2, result
        assert _has_xmp(tmp_path / "a.jpg")
        assert _has_xmp(tmp_path / "c.jpg")
        assert not _has_xmp(tmp_path / "b.jpg")
    finally:
        shoot.close()


def test_export_by_image_ids_combines_with_only_picked(tmp_path: Path) -> None:
    for n in ("a.jpg", "b.jpg"):
        _make_jpeg(tmp_path / n)
    shoot = Shoot(tmp_path)
    try:
        shoot.ingest()
        rows = {r["filename"]: r for r in shoot.list_images()}
        # a.jpg is picked and in the id list; b.jpg is in the id list but not
        # picked — only_picked=True should still exclude it (AND, not OR).
        shoot.set_pick(rows["a.jpg"]["id"], 1)
        ids = [rows["a.jpg"]["id"], rows["b.jpg"]["id"]]

        result = shoot.export_xmp(only_picked=True, image_ids=ids)
        assert result["written"] == 1, result
        assert _has_xmp(tmp_path / "a.jpg")
        assert not _has_xmp(tmp_path / "b.jpg")
    finally:
        shoot.close()


def test_export_by_image_ids_empty_list_writes_nothing(tmp_path: Path) -> None:
    _make_jpeg(tmp_path / "a.jpg")
    shoot = Shoot(tmp_path)
    try:
        shoot.ingest()
        # An empty match set (e.g. an over-narrow filter) must short-circuit
        # rather than fall through to "no id filter at all".
        result = shoot.export_xmp(only_picked=False, image_ids=[])
        assert result == {"written": 0, "failed": 0, "sidecars": []}
        assert not _has_xmp(tmp_path / "a.jpg")
    finally:
        shoot.close()


def test_export_route_with_image_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for n in ("a.jpg", "b.jpg"):
        _make_jpeg(tmp_path / n)
    shoot = Shoot(tmp_path)
    try:
        shoot.ingest()
        monkeypatch.setattr(server, "_shoot", shoot)
        rows = {r["filename"]: r for r in shoot.list_images()}
        ids = [rows["b.jpg"]["id"]]

        result = server.export_xmp(ExportBody(only_picked=False, image_ids=ids))
        assert result["written"] == 1, result
        assert _has_xmp(tmp_path / "b.jpg")
        assert not _has_xmp(tmp_path / "a.jpg")
    finally:
        shoot.close()


# ----- Adobe compatibility: where XMP goes, merging, the crop frame -----

from PIL import ImageOps  # noqa: E402

from photocull.export import xmp as xmp_export  # noqa: E402


def _make_jpeg_oriented(path: Path, size: tuple[int, int], orientation: int) -> None:
    """A JPEG stored at `size` (W, H) carrying an EXIF Orientation tag, with
    some structure in it so a recompression would change the pixels."""
    exif = {
        "0th": {
            piexif.ImageIFD.DateTime: b"2026:05:27 10:00:00",
            piexif.ImageIFD.Orientation: orientation,
        },
        "Exif": {piexif.ExifIFD.DateTimeOriginal: b"2026:05:27 10:00:00"},
    }
    im = Image.new("RGB", size, (40, 80, 120))
    im.paste((220, 180, 30), (10, 10, size[0] // 3, size[1] // 2))
    im.save(path, "JPEG", quality=85, exif=piexif.dump(exif))


def _crop_values(text: str) -> dict[str, float]:
    # exiftool writes either elements (<crs:CropLeft>0.1<) or attributes
    # (crs:CropLeft="0.1"), depending on whether it built or edited the file.
    return {
        k: float(v)
        for k, v in re.findall(
            r"crs:(Crop(?:Left|Top|Right|Bottom))(?:>|=\")([0-9.]+)", text
        )
    }


def _scan_data(path: Path) -> bytes:
    """A JPEG's entropy-coded image data: everything from the first SOS
    marker on. Metadata segments (APP1 EXIF/XMP, …) all come before it."""
    data = path.read_bytes()
    return data[data.index(b"\xff\xda"):]


def _pixels_sha(path: Path) -> str:
    with Image.open(path) as im:
        return hashlib.sha256(im.tobytes()).hexdigest()


@pytest.mark.parametrize("orientation", range(1, 9))
def test_to_adobe_crop_inverts_exif_transpose(orientation: int) -> None:
    """Paint a block at a known stored-frame rect, orient the image the way
    the app does (exif_transpose), find the block on screen, and check the
    mapping lands back on the stored rect Adobe expects."""
    W, H = 300, 200
    stored = Image.new("L", (W, H), 0)
    sx0, sy0, sx1, sy1 = 30, 20, 120, 150   # asymmetric on purpose
    stored.paste(255, (sx0, sy0, sx1, sy1))
    ex = stored.getexif()
    ex[0x0112] = orientation
    stored.info["exif"] = ex.tobytes()
    shown = ImageOps.exif_transpose(stored)
    dw, dh = shown.size
    bx0, by0, bx1, by1 = shown.getbbox()
    displayed = xmp_export.CropRect(bx0 / dw, by0 / dh, bx1 / dw, by1 / dh)

    got = xmp_export.to_adobe_crop(displayed, orientation)
    assert got.left == pytest.approx(sx0 / W)
    assert got.top == pytest.approx(sy0 / H)
    assert got.right == pytest.approx(sx1 / W)
    assert got.bottom == pytest.approx(sy1 / H)


def _raw_fields(src: Path, **kw) -> xmp_export.XmpFields:
    # write_sidecars never reads a raw source, so an empty stand-in will do.
    src.write_bytes(b"")
    base = dict(pick=1, stars=0, color_label=None, score_overall=None,
                crop=None, orientation=None)
    base.update(kw)
    return xmp_export.XmpFields(source_path=src, **base)


def test_raw_sidecar_is_base_name_with_stored_frame_crop(tmp_path: Path) -> None:
    """A portrait raw (Orientation 8, 'Rotate 270 CW'): the sidecar is
    `<base>.xmp`, and a crop drawn on the displayed portrait frame is written
    in the stored landscape frame."""
    f = _raw_fields(
        tmp_path / "BR9A0001.CR3",
        crop=xmp_export.CropRect(0.0, 0.0, 0.5, 0.25),  # displayed frame
        orientation=8,
    )
    result = xmp_export.write_sidecars([f])
    assert result.written == 1, result
    assert not (tmp_path / "BR9A0001.CR3.xmp").exists()
    text = (tmp_path / "BR9A0001.xmp").read_text(encoding="utf-8")
    # displayed (u, v) -> stored (1 - v, u)
    assert _crop_values(text) == pytest.approx(
        {"CropLeft": 0.75, "CropTop": 0.0, "CropRight": 1.0, "CropBottom": 0.5}
    )
    assert "SidecarForExtension>CR3<" in text
    assert "xmp:Label>Pick<" in text


def test_new_raw_sidecar_holds_only_our_tags(tmp_path: Path) -> None:
    result = xmp_export.write_sidecars([_raw_fields(tmp_path / "a.CR3")])
    assert result.written == 1, result
    text = (tmp_path / "a.xmp").read_text(encoding="utf-8")
    assert "xmp:Label>Pick<" in text
    for leaked in ("exif:", "tiff:", "aux:", "Temperature", "ToneCurve"):
        assert leaked not in text, leaked


_ADOBE_SIDECAR = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
    xmlns:lr="http://ns.adobe.com/lightroom/1.0/"
   xmp:Rating="2"
   crs:Version="19.0"
   crs:ProcessVersion="15.4"
   crs:Exposure2012="+0.25"
   crs:HasCrop="True"
   crs:CropLeft="0.1"
   crs:CropTop="0.1"
   crs:CropRight="0.9"
   crs:CropBottom="0.9"
   crs:CropAngle="1.5">
   <lr:hierarchicalSubject>
    <rdf:Bag>
     <rdf:li>Places|Beach</rdf:li>
     <rdf:li>Scored|Overall|99</rdf:li>
    </rdf:Bag>
   </lr:hierarchicalSubject>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
"""


def test_merges_into_adobe_sidecar_without_clobbering(tmp_path: Path) -> None:
    (tmp_path / "a.xmp").write_text(_ADOBE_SIDECAR, encoding="utf-8")

    # No PhotoCull crop: Adobe's develop settings and its crop stay put.
    f = _raw_fields(tmp_path / "a.CR3", pick=0, stars=4, score_overall=7.2)
    result = xmp_export.write_sidecars([f])
    assert result.written == 1, result
    text = (tmp_path / "a.xmp").read_text(encoding="utf-8")
    assert re.search(r"xmp:Rating(?:>|=\")4", text), text
    assert "+0.25" in text                     # Exposure2012 kept
    assert _crop_values(text)["CropLeft"] == pytest.approx(0.1)
    assert "1.5" in text                       # Adobe's crop angle kept
    assert "Places|Beach" in text              # the user's keyword kept
    assert "Scored|Overall|99" not in text     # our old score keyword replaced
    assert "Scored|Overall|7" in text

    # A PhotoCull crop replaces Adobe's crop and still keeps the rest.
    f.crop = xmp_export.CropRect(0.2, 0.3, 0.6, 0.7)
    xmp_export.write_sidecars([f])
    text = (tmp_path / "a.xmp").read_text(encoding="utf-8")
    assert _crop_values(text) == pytest.approx(
        {"CropLeft": 0.2, "CropTop": 0.3, "CropRight": 0.6, "CropBottom": 0.7}
    )
    assert "+0.25" in text
    assert "Places|Beach" in text


def test_standalone_jpeg_gets_embedded_xmp_and_unchanged_pixels(tmp_path: Path) -> None:
    """Adobe ignores sidecars for JPEGs, so a standalone JPEG gets its XMP
    embedded. Only the metadata segment may change: the compressed image
    data must be byte-identical and the decoded pixels hash the same."""
    src = tmp_path / "portrait.jpg"
    _make_jpeg_oriented(src, (300, 200), 8)
    scan_before, pixels_before = _scan_data(src), _pixels_sha(src)
    mtime_before = src.stat().st_mtime_ns

    shoot = Shoot(tmp_path)
    try:
        shoot.ingest()
        row = shoot.list_images()[0]
        assert row["orientation"] == 8
        shoot.set_pick(row["id"], 1)
        shoot.set_crop(row["id"], 0.0, 0.0, 0.5, 0.25)  # displayed frame
        result = shoot.export_xmp()
        assert result["written"] == 1, result
    finally:
        shoot.close()

    assert not (tmp_path / "portrait.xmp").exists()
    assert not (tmp_path / "portrait.jpg.xmp").exists()
    text = _xmp(src)
    assert "xmp:Label>Pick<" in text or 'xmp:Label="Pick"' in text
    assert _crop_values(text) == pytest.approx(
        {"CropLeft": 0.75, "CropTop": 0.0, "CropRight": 1.0, "CropBottom": 0.5}
    )
    assert _scan_data(src) == scan_before
    assert _pixels_sha(src) == pixels_before
    assert src.stat().st_mtime_ns == mtime_before or abs(
        src.stat().st_mtime_ns - mtime_before
    ) < 1_000_000_000  # exiftool -P keeps the file date (to the second)
