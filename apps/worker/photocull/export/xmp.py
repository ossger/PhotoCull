"""Write XMP sidecar files alongside originals so Lightroom / Camera Raw /
Capture One pick up our picks, rejects, star ratings, colour labels and crops.

Raw files are never modified. A standalone JPEG (no raw beside it) gets the
XMP embedded in the JPEG itself, because Adobe reads only embedded XMP for a
JPEG and ignores any sidecar; exiftool rewrites just the metadata segment, so
the compressed image data is byte-for-byte unchanged. Tags written (all
recognised by LR, ACR and C1):

  - xmp:Rating       -1..5   ( -1 = rejected per Adobe convention )
  - xmp:Label        "Pick" / a colour name / ""
  - photoshop:Urgency 1..8   (Capture One Color Label) — set redundantly so
                              C1 doesn't ignore the Adobe label
  - lr:hierarchicalSubject   "Scored|Overall|7" so the AI overall score
                              survives as a keyword in LR's library
  - crs:HasCrop / crs:Crop*  the crop, in Adobe's frame (see below)

Sidecar name (raw, HEIC): Adobe reads `<base>.xmp` for a raw (`IMG_0001.CR3` ->
`IMG_0001.xmp`) and never looks at `IMG_0001.CR3.xmp`. If `<base>.xmp`
already exists (Lightroom / ACR / Bridge wrote it) we edit it in place and
touch only the tags above, so Adobe's develop settings survive. A new sidecar
holds only our tags; nothing is copied from the source file.

Crop frame: PhotoCull stores the crop normalised 0..1 of the image *as
displayed*, i.e. after the EXIF Orientation rotation. Adobe's crs:Crop* values
are normalised 0..1 of the *stored* (un-rotated) pixels — checked against
Camera Raw 19 on a portrait (Orientation 8) CR3. `to_adobe_crop` maps one to
the other for all eight orientations.

When a frame has no PhotoCull crop we clear the crop tags only in a sidecar
that carries no Adobe develop settings; an Adobe-owned sidecar keeps whatever
crop the user made there.

Batch writes via a single `exiftool -@ argfile` invocation — ~10× faster than
one process per file for big shoots, and exiftool supports it natively.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .. import models

log = logging.getLogger(__name__)

# Kept in step with ingest.RAW_EXTS (not imported: ingest pulls in the heavy
# image stack, and this module only needs the names).
_RAW_EXTS = {
    ".cr2", ".cr3", ".nef", ".nrw", ".arw", ".srf", ".sr2",
    ".dng", ".raf", ".orf", ".rw2", ".pef", ".rwl", ".x3f", ".3fr",
}

_JPEG_EXTS = {".jpg", ".jpeg"}

_SCORE_KEYWORD_PREFIX = "Scored|Overall|"


@dataclass(slots=True)
class CropRect:
    left: float
    top: float
    right: float
    bottom: float


@dataclass(slots=True)
class XmpFields:
    source_path: Path        # original image
    pick: int                # -1 reject, 0 unset, 1 pick
    stars: int               # 0..5
    color_label: str | None  # Lightroom colour: Red/Yellow/Green/Blue/Purple
    score_overall: float | None
    crop: CropRect | None    # normalised 0..1 of the *displayed* (oriented) image
    orientation: int | None = None  # EXIF Orientation 1..8 of the source


# Lightroom and Adobe Bridge map colour labels to photoshop:Urgency 1..8.
_URGENCY_FOR_COLOR: dict[str, int] = {
    "Red": 1,
    "Yellow": 2,
    "Green": 3,
    "Blue": 4,
    "Purple": 5,
}


def sidecar_path(source: Path) -> Path:
    """The sidecar name Adobe reads: the source's base name + `.xmp`."""
    return source.with_suffix(".xmp")


def xmp_target(source: Path) -> Path:
    """Where a source's XMP goes: inside a JPEG, else the `<base>.xmp` sidecar.

    A JPEG reaching export is standalone: a JPEG beside a raw of the same name
    is folded into the raw's row at ingest and never exported on its own
    (Lightroom treats it as the raw's sidecar too).
    """
    if source.suffix.lower() in _JPEG_EXTS:
        return source
    return sidecar_path(source)


def to_adobe_crop(crop: CropRect, orientation: int | None) -> CropRect:
    """Map a crop from the displayed (EXIF-oriented) frame to the stored frame.

    Each case inverts the transform PIL's `ImageOps.exif_transpose` applies
    for that orientation (the same one the preview cache and the browser use),
    expressed on normalised coordinates: (u, v) displayed -> (x, y) stored.
    A rect stays a rect under all eight, so mapping two opposite corners and
    re-sorting is exact.
    """
    o = orientation if orientation in range(1, 9) else 1

    def inv(u: float, v: float) -> tuple[float, float]:
        if o == 2:   # mirror horizontal
            return 1 - u, v
        if o == 3:   # rotate 180
            return 1 - u, 1 - v
        if o == 4:   # mirror vertical
            return u, 1 - v
        if o == 5:   # transpose
            return v, u
        if o == 6:   # rotate 90 CW to display
            return v, 1 - u
        if o == 7:   # transverse
            return 1 - v, 1 - u
        if o == 8:   # rotate 270 CW (90 CCW) to display
            return 1 - v, u
        return u, v

    x1, y1 = inv(crop.left, crop.top)
    x2, y2 = inv(crop.right, crop.bottom)

    def c(v: float) -> float:
        return min(1.0, max(0.0, v))

    return CropRect(
        left=c(min(x1, x2)),
        top=c(min(y1, y2)),
        right=c(max(x1, x2)),
        bottom=c(max(y1, y2)),
    )


def _label_value(field: XmpFields) -> str:
    # Picks win over a colour label so a "Pick + Red" frame shows up correctly.
    if field.pick == 1:
        return "Pick"
    if field.color_label:
        return field.color_label
    return ""


def _rating(field: XmpFields) -> int:
    if field.pick == -1:
        return -1  # Adobe convention: -1 means rejected
    return field.stars


@dataclass(slots=True)
class _Existing:
    adobe_owned: bool             # carries Adobe develop settings
    score_keywords: list[str]     # our old "Scored|Overall|N" keywords


def _read_existing(exiftool: Path, sidecars: list[Path]) -> dict[Path, _Existing]:
    """One exiftool read over the sidecars that already exist."""
    present = [p for p in sidecars if p.exists()]
    if not present:
        return {}
    proc = subprocess.run(
        [
            str(exiftool), "-j", "-charset", "filename=UTF8",
            "-XMP-crs:ProcessVersion", "-XMP-crs:Version",
            "-XMP-lr:HierarchicalSubject",
            *[str(p) for p in present],
        ],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    out: dict[Path, _Existing] = {}
    try:
        rows = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        rows = []
    by_name = {_key(r.get("SourceFile", "")): r for r in rows}
    for p in present:
        r = by_name.get(_key(p), {})
        subj = r.get("HierarchicalSubject") or []
        if isinstance(subj, str):
            subj = [subj]
        out[p] = _Existing(
            adobe_owned=bool(r.get("ProcessVersion") or r.get("Version")),
            score_keywords=[s for s in subj if str(s).startswith(_SCORE_KEYWORD_PREFIX)],
        )
    return out


_CROP_TAGS = (
    "HasCrop", "CropLeft", "CropTop", "CropRight", "CropBottom",
    "CropAngle", "CropConstrainToWarp",
)


def _args_for(f: XmpFields, sidecar: Path, existing: _Existing | None) -> list[str]:
    lines: list[str] = []
    if existing is not None:
        # Editing a file in place: clear our managed tags, then re-add.
        lines += ["-XMP-xmp:Rating=", "-XMP-xmp:Label=", "-XMP-photoshop:Urgency="]
        lines += [f"-XMP-lr:HierarchicalSubject-={k}" for k in existing.score_keywords]
        # Crop tags get cleared so toggling crop off in the app removes the
        # crop on the next export, unless Adobe owns the file (its crop).
        if f.crop is not None or not existing.adobe_owned:
            lines += [f"-XMP-crs:{t}=" for t in _CROP_TAGS]
    elif f.source_path.suffix.lower() in _RAW_EXTS:
        # Adobe stamps this on its own raw sidecars; it ties the .xmp to the
        # raw rather than to a same-named JPEG.
        lines.append(f"-XMP-photoshop:SidecarForExtension={f.source_path.suffix[1:].upper()}")

    rating = _rating(f)
    if rating != 0:
        lines.append(f"-XMP-xmp:Rating={rating}")
    label = _label_value(f)
    if label:
        lines.append(f"-XMP-xmp:Label={label}")
        urgency = _URGENCY_FOR_COLOR.get(label)
        if urgency is not None:
            lines.append(f"-XMP-photoshop:Urgency={urgency}")
    if f.score_overall is not None:
        tier = round(f.score_overall)
        lines.append(f"-XMP-lr:HierarchicalSubject+={_SCORE_KEYWORD_PREFIX}{tier}")
    if f.crop is not None:
        c = to_adobe_crop(f.crop, f.orientation)
        lines += [
            "-XMP-crs:HasCrop=True",
            f"-XMP-crs:CropLeft={c.left:.6f}",
            f"-XMP-crs:CropTop={c.top:.6f}",
            f"-XMP-crs:CropRight={c.right:.6f}",
            f"-XMP-crs:CropBottom={c.bottom:.6f}",
            "-XMP-crs:CropAngle=0",
            "-XMP-crs:CropConstrainToWarp=0",
        ]
    if existing is not None:
        lines.append(str(sidecar))            # edit in place
    else:
        # `-o new.xmp` with no source file builds a fresh XMP holding only
        # the tags above. (With a source it would copy the camera's whole
        # metadata block into the sidecar, which Adobe would then honour.)
        if not lines:
            lines.append("-XMP-xmp:Rating=0")  # exiftool won't create an empty file
        lines += ["-o", str(sidecar)]
    lines.append("-execute")
    return lines


def _key(p: Path | str) -> str:
    """Case-insensitive absolute key for matching exiftool's ``SourceFile`` back
    to our Path: on Windows exiftool emits forward slashes and paths are
    case-insensitive, so a plain ``str(path)`` never matches there (same helper
    as focus_meta and organize)."""
    return os.path.normcase(os.path.abspath(str(p)))


def _read_back(exiftool: Path, paths: list[Path]) -> dict[str, dict]:
    if not paths:
        return {}
    proc = subprocess.run(
        [
            str(exiftool), "-j", "-n", "-charset", "filename=UTF8",
            "-XMP-xmp:Rating", "-XMP-xmp:Label", "-XMP-crs:CropLeft",
            *[str(p) for p in paths],
        ],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    try:
        rows = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return {}
    return {_key(r.get("SourceFile", "")): r for r in rows}


def _matches(f: XmpFields, row: dict | None) -> bool:
    if row is None:
        return False
    if int(row.get("Rating") or 0) != _rating(f):
        return False
    if str(row.get("Label") or "") != _label_value(f):
        return False
    if f.crop is not None:
        want = to_adobe_crop(f.crop, f.orientation).left
        got = row.get("CropLeft")
        if got is None or abs(float(got) - want) > 1e-5:
            return False
    return True


@dataclass(slots=True)
class ExportResult:
    written: int
    failed: int
    sidecars: list[Path]


def write_sidecars(fields: list[XmpFields]) -> ExportResult:
    if not fields:
        return ExportResult(written=0, failed=0, sidecars=[])

    exiftool = models.ensure_exiftool()

    # Two sources sharing a base name (a.jpg + a.heic) would share a.xmp.
    # PhotoCull already folds a RAW+JPEG pair into the RAW's row, so this is
    # rare; the RAW (or the first file) keeps the name and nothing else is
    # written over it.
    targets: list[tuple[XmpFields, Path]] = []
    claimed: dict[Path, XmpFields] = {}
    ordered = sorted(fields, key=lambda f: f.source_path.suffix.lower() not in _RAW_EXTS)
    skipped: list[XmpFields] = []
    for f in ordered:
        sc = xmp_target(f.source_path)
        if sc in claimed:
            log.warning("xmp: %s shares %s with %s; skipped",
                        f.source_path.name, sc.name, claimed[sc].source_path.name)
            skipped.append(f)
            continue
        claimed[sc] = f
        targets.append((f, sc))

    existing = _read_existing(exiftool, [sc for _, sc in targets])

    with tempfile.TemporaryDirectory(prefix="photocull-xmp-") as td:
        argfile = Path(td) / "exiftool.args"
        lines: list[str] = []
        for f, sc in targets:
            lines += _args_for(f, sc, existing.get(sc))
        argfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
        # -overwrite_original: in-place edits keep no `_original` backup.
        # -P keeps a JPEG's file modification date, so date-sorted views
        # elsewhere don't reshuffle after an export.
        # -common_args is required when using -execute batches.
        cmd = [
            str(exiftool),
            "-charset", "filename=UTF8",
            "-@", str(argfile),
            "-common_args",
            "-overwrite_original",
            "-P",
            "-q", "-q",
        ]
        log.info("exiftool: writing XMP for %d images", len(targets))
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", check=False
        )

    # exiftool's per-file summary can't be tied back to a batch entry, so
    # read every target back and count it written only if it says what we
    # meant (an unchanged in-place file counts too).
    back = _read_back(exiftool, [sc for _, sc in targets if sc.exists()])
    sidecars: list[Path] = []
    written = 0
    failed = len(skipped)
    for f, sc in targets:
        if _matches(f, back.get(_key(sc))):
            sidecars.append(sc)
            written += 1
        else:
            failed += 1

    if proc.returncode != 0:
        log.warning("exiftool exit %d: %s", proc.returncode, proc.stderr.strip())
    return ExportResult(written=written, failed=failed, sidecars=sidecars)
