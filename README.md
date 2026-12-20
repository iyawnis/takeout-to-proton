# Google Photos Takeout → one folder per year

Scripts that turn a Google Photos export from Google Takeout into a clean set of folders,
`2013/`, `2014/` and so on. Each photo and video carries its metadata inside the file,
with no JSON sidecars. The result is ready to upload to any service that reads embedded
metadata, such as Proton Drive, iCloud or Immich.

Files are **moved and rewritten in place**, so this works when there isn't room to keep
both the export and a copy.

## What it does

- **Extracts** the Takeout zips one at a time. Each zip is checked (CRC and safe paths)
  before extraction, and can be deleted afterwards, so the extra disk space needed is
  only about one zip (~2 GB).
- **Places large videos.** Google delivers videos over ~2 GB unzipped, as
  `<name>-NNN.mp4`. They are put back next to their metadata.
- **Matches each file to its JSON sidecar.** It handles Google's quirks:
  - truncated `supplemental-metadata` names
  - `(1)` suffixes
  - `-edited` copies
  - a sidecar stored in a different album or zip from the photo
- **Writes metadata into the files** with exiftool:
  - the capture date
  - GPS (only when the file has none)
  - the description
  - tagged people (as `PersonInImage` and keywords)
  - the names of the albums the photo was in (as `Album: <name>` in the description, and as keywords)
  - the file's modified date
- **Picks a year for every file**, using the first of these that's available:
  1. Google's sidecar date
  2. the date inside the file
  3. a date in the file name (`IMG_20130428_120459`, `PXL_…`, `…_1694237016794` epoch-ms)
  4. Google's own `Photos from YYYY` folder (year only)
  5. today
- **Fixes bad dates.** A date inside the file is kept unless it's junk (before 1990) or
  disagrees with the year above. Photos taken just after midnight on New Year's Day go
  in the camera's local year.
- **Fixes wrong extensions,** for example a JPEG that Google exported as `.HEIC`.
- **Removes:**
  - exact duplicates (by content hash)
  - `.MP` motion-photo clips
  - every JSON file
  - `.DS_Store` files
  - the emptied Takeout folders
- **Edited photos:** when an `-edited` version exists, **only the edit is kept**. It takes
  the original's file name.

To change those last two choices, edit the constants near the top of `plan.py`
(`DROP_EXT`, `NON_ALBUMS`) and the "edited vs original" section.

## Requirements

- macOS or Linux, with Python 3.8+ (standard library only)
- [exiftool](https://exiftool.org) (`brew install exiftool` or `apt install libimage-exiftool-perl`)
- The output folder must be on the **same disk** as the Takeout files, so moves are instant
  renames that use no space.

## Usage

Put all the Takeout downloads in **one folder of their own**, with nothing else in it:
the zips (`takeout-…-001.zip` …) and any unzipped `<name>-NNN.mp4` videos. Below, that
folder is `~/takeout`. Every command is a **dry run** unless you add `--run`.

```sh
TOOLS=~/takeout-to-proton      # where these scripts are
WORK=~/takeout-work            # manifest/logs (contains personal data - don't share)

# 1. Extract the zips (and delete each one once it's verified), then place large videos.
#    Safe to re-run: parts already extracted are skipped. Do this after ALL parts are
#    downloaded, because a photo's metadata can be in a different zip.
python3 -I $TOOLS/prepare.py --root ~/takeout                        # dry run
python3 -I $TOOLS/prepare.py --root ~/takeout --run --delete-zips

# 2. Plan (read-only). Writes $WORK/manifest.json and $WORK/report.txt.
python3 -I $TOOLS/plan.py --root ~/takeout --out-dir $WORK
#    Read report.txt: files per year, duplicates, files without a sidecar, etc.

# 3. Organise: move into <out>/<year>/ and write the metadata. Resumable.
python3 -I $TOOLS/apply.py organise --manifest $WORK/manifest.json --out ~/takeout/Photos-final --run --limit 50
#    (check those 50 files, then run again without --limit to do the rest)
python3 -I $TOOLS/apply.py organise --manifest $WORK/manifest.json --out ~/takeout/Photos-final --run
#    Any failures are listed in $WORK/errors.log

# 4. Verify: reads the metadata back and compares it with the plan.
python3 -I $TOOLS/verify.py $WORK/manifest.json ~/takeout/Photos-final

# 5. Clean up: deletes sidecars, dropped originals, duplicates, .MP clips and empty Takeout
#    folders. It refuses to run unless every planned file is in the output folder.
python3 -I $TOOLS/apply.py cleanup --manifest $WORK/manifest.json --out ~/takeout/Photos-final          # dry run
python3 -I $TOOLS/apply.py cleanup --manifest $WORK/manifest.json --out ~/takeout/Photos-final --run

# 6. Upload the year folders, then delete $WORK (it holds paths, GPS and names).
```

## Notes and limitations

- **Try it on a copy first.** On macOS (APFS), `cp -cR` makes an instant copy-on-write
  clone that uses no extra space: `cp -cR ~/takeout ~/takeout-trial`.
- **Deletions are permanent.** Steps 1 and 5 delete zips, unedited originals and
  duplicates. The originals are still in Google Photos until you delete them there.
- **Time zones:** sidecar dates are written in UTC (`+00:00`). Dates taken from a file
  name are written as local time with no offset.
- **Unwritable formats:** exiftool can't write to `.mts`, `.avi`, `.mpg` or `.wmv` files.
  They only get the correct file modified date.
- **Video GPS** is written to the QuickTime `Keys:GPSCoordinates` tag.
- **Keep the download folder separate:** `prepare.py` treats any `*-NNN.mp4` / `.mov`
  file in that folder as a large Takeout video. Check its dry-run output before using `--run`.
- **Run Python with `-I`:** the exported files are untrusted input, and `-I` stops
  Python loading modules from the current folder.

## License

Public domain ([The Unlicense](LICENSE)): use, copy, modify and redistribute freely, no credit needed.
