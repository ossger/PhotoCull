# PhotoCull backlog

The running list of what's next for PhotoCull. New ideas go to the bottom of
**Next** or **Ideas**. Each open item has a matching GitHub issue. When an item
ships, move it to **Done** with the date and add a line to `CHANGELOG.md`.

## Now

- Hand-test the 0.4.x features that only have synthetic or unit coverage: star
  stacking on a real RAW sequence, compare zoom/sync, pop-out filmstrip, and
  Sort into events on a copy of a card dump.

## Next

- [#4](https://github.com/ossger/PhotoCull/issues/4) **Windows x64 build:** signed installer and release.
- [#5](https://github.com/ossger/PhotoCull/issues/5) **Cloud vision scoring (optional, opt-in):** decide where an API key lives
  (keychain / user settings), then wire up Claude / Google Vision scoring.
- [#6](https://github.com/ossger/PhotoCull/issues/6) **CLIP smart scenes:** pick a model file and group scenes semantically.
- [#7](https://github.com/ossger/PhotoCull/issues/7) **Pop-out filmstrip performance on very large shoots.** A rating change re-sends
  the whole image list to the pop-out, so measure it and send diffs if needed.

## Contributor starters

Good first issues for new contributors (also listed in `CONTRIBUTING.md`):
[#9](https://github.com/ossger/PhotoCull/issues/9) CI,
[#12](https://github.com/ossger/PhotoCull/issues/12) a first-cull walkthrough,
[#13](https://github.com/ossger/PhotoCull/issues/13) Linux from source, plus #7, #10, #11 above.

## Ideas

- **Star stacking, next:** try it on real RAW sequences and tune the thresholds;
  a brush to correct the foreground mask; local (grid) warp for very long
  sequences or wide lenses; dark-frame subtraction ([#11](https://github.com/ossger/PhotoCull/issues/11)); star-tracker (fixed-sky)
  sequences.
- [#8](https://github.com/ossger/PhotoCull/issues/8) **Post-cull pipeline:** hand picks to Lightroom / Photoshop, then share edited
  exports (Instagram, Immich, a shared album for TV screens).
- Google Photos / iCloud as Import sources.
- [#10](https://github.com/ossger/PhotoCull/issues/10) **Select and rate from the compare pane, not just the filmstrip.** With four frames
  up for comparison, click a frame in the large compare area to select it (multi-select
  too), then unpick, reject, star or color-label it there. Example: four picks in
  compare, unpick three of them without going back to the filmstrip.

- **Best face (group-shot face swap)** (from a beta tester, 2026-12): in a scene
  of near-identical frames, build one image where each person has their best
  expression, taking faces from other frames of the same scene. No issue yet.
  Feasibility note:
  - *Where it fits:* after scoring. Ingest already stores, for each frame, every
    face's box, eye centres and eyes-open score (`scoring/faces.py`,
    `faces_json`), and scenes already group the burst. The new parts are
    matching the same person across frames (box overlap after aligning the
    frames; a face embedding only if people move a lot), picking a best face per
    person (eyes open first, later a smile/expression score from the
    Landmarker's blendshapes), and compositing.
  - *Compositing:* align each donor frame to the base frame (feature match plus
    homography; the star stacker's `align_frames` chains homographies the same
    way, though it matches stars rather than image features), then warp the donor face onto
    the base face's landmarks and blend it in with a feathered mask (Poisson
    `cv2.seamlessClone`), on full-resolution decoded pixels, not previews.
  - *Output:* always a new file (a 16-bit TIFF or high-quality JPEG named like
    `<base>_bestface.tif`), with the base frame's EXIF copied over the way the
    star stacker does it. Originals and their XMP are never touched, which keeps
    the "image data is never re-encoded" promise for the source files.
  - *Effort:* roughly 2-3 weeks for a usable first version: a scene action
    ("Make best-face composite"), a review screen with per-person face choices,
    then the export. Automatic selection with no UI is about a week of it.
  - *Risks:* seams from hair, hands, or someone in front of the face crossing
    the mask; different lighting or focus between frames (a flash that missed
    one frame); a head that turned or moved so the warp distorts it; faces too
    small to warp cleanly; and an honesty concern (it makes a moment that never
    happened), so the output is clearly named and never replaces a pick
    silently. Local-first holds: everything above runs offline with models
    PhotoCull already ships.

## Done

- 2026-11-28: **Adobe-readable XMP.** `<name>.xmp` sidecars merged into
  Adobe's own, crops converted to Adobe's un-rotated frame, and XMP embedded in
  standalone JPEGs (found on a real portrait shoot).
- 2026-10-09: **0.4.1 public beta prepared**: Intel (x64) macOS build signed and
  notarized (closes #1), real app icon, Beta labelling, and the shell lint gate
  now runs (closes #3).
- 2026-10-08: **PhotoCull 0.4.0 shipped** (signed + notarized arm64). Rebuilt on
  python-build-standalone, so the macOS floor is now 13.0 (closes #2).
- 2026-10-07: **Star stacking** for untracked tripod sequences: detection,
  per-frame cull recommendations, and an in-app stacker (16-bit TIFF).
  Not yet run on real RAW sequences, only synthetic ones.
- 2026-10-07: **Top bar regrouped**, with a native File/View menu, a status bar,
  and a `?` shortcuts sheet.
- 2026-10-05: **Zoom and pan in compare.** Each frame zooms and pans on its own,
  with optional synced zoom.
- 2026-10-05: **Compare starts with four frames** automatically instead of
  requiring manual selection.
- 2026-10-05: **Resizable filmstrip** that can be popped out into its own window.
- 2026-10-05: **Crop aspect defaults to Original.**
- 2026-10-04: **Sort into events** for flat card-dump folders.
