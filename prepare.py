#!/usr/bin/env python3
"""
prepare.py - extract Google Takeout zip parts one at a time so they can be processed by plan.py.

For each  <root>/takeout-*-NNN.zip  (in order):
  1. CRC-test the whole zip and check every entry is a safe path under "Takeout/".
  2. Extract into a temporary folder  <root>/.extract-NNN/
  3. Check the extracted files match the zip (count + total size).
  4. Rename the extracted "Takeout" folder to  "<root>/Takeout NNN"  (e.g. "Takeout 11").
  5. With --delete-zips, delete the zip (only after steps 1-4 succeeded).
Only one zip is ever extracted at a time, so the extra disk space needed is about one zip.
Afterwards, large videos that Google delivers unzipped ('<name>-NNN.mp4') are moved into
'Takeout NNN/Google Photos/<album>/' next to where their metadata sidecar lives.

DRY RUN unless --run is given.
Usage: python3 -I prepare.py --root ~/Downloads [--run] [--delete-zips]
"""
import argparse, os, re, shutil, sys, zipfile

ZIP_RE = re.compile(r"^takeout-.*-(\d+)\.zip$", re.I)
STANDALONE_RE = re.compile(r"^(.+)-(\d{3})\.(mp4|mov|m4v|avi|mts|3gp)$", re.I)


def check_zip(zpath):
    with zipfile.ZipFile(zpath) as z:
        infos = z.infolist()
        for i in infos:
            n = i.filename
            parts = n.split("/")
            if n.startswith("/") or "\\" in n or ".." in parts or parts[0] != "Takeout":
                return None, f"unsafe or unexpected path in zip: {n!r}"
        bad = z.testzip()
        if bad:
            return None, f"CRC error in {bad!r}"
        files = [i for i in infos if not i.is_dir()]
        return (len(files), sum(i.file_size for i in files)), None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--delete-zips", action="store_true", help="delete each zip after it is extracted and checked")
    a = ap.parse_args()
    root = os.path.abspath(os.path.expanduser(a.root))
    zips = sorted((int(m.group(1)), f) for f in os.listdir(root) if (m := ZIP_RE.match(f)))
    if zips:
        extract_zips(a, root, zips)
    else:
        print("no takeout-*.zip files found")
    place_standalone(root, a.run)


def place_standalone(root, run):
    """Videos over ~2 GB are delivered unzipped as '<name>-NNN.<ext>' (NNN = export part).
    Put each into 'Takeout NNN/Google Photos/<album>/<name>.<ext>' using the album folder(s)
    where its JSON sidecar was found, so plan.py treats it like any other file.
    Run this after all zips are extracted (the sidecars live inside the zips)."""
    vids = sorted((m.group(1), int(m.group(2)), m.group(3), f) for f in os.listdir(root)
                  if (m := STANDALONE_RE.match(f)) and os.path.isfile(os.path.join(root, f)))
    if not vids:
        return
    sidecar_albums = {}
    for t in os.listdir(root):
        gp = os.path.join(root, t, "Google Photos")
        if t.startswith("Takeout") and os.path.isdir(gp):
            for album in os.listdir(gp):
                ad = os.path.join(gp, album)
                if os.path.isdir(ad):
                    for fn in os.listdir(ad):
                        if fn.lower().endswith(".json") and ".supplemental-meta" in fn.lower():
                            sidecar_albums.setdefault(fn.split(".supplemental-meta")[0].lower(), set()).add(album)
    used = {}
    for name, num, ext, f in vids:
        media = f"{name}.{ext}"
        albums = sorted(sidecar_albums.get(media.lower(), []))
        k = used.get(media.lower(), 0)
        used[media.lower()] = k + 1
        album = albums[k % len(albums)] if albums else "Large videos"   # 2nd copy -> 2nd album
        dest = os.path.join(root, f"Takeout {num}", "Google Photos", album, media)
        if os.path.exists(dest):
            print(f"SKIP large video {f}: {dest} exists")
            continue
        print(("" if run else "would ") + f"place large video {f} -> Takeout {num}/Google Photos/{album}/{media}"
              + ("" if albums else "  (no sidecar found)"))
        if run:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.rename(os.path.join(root, f), dest)


def extract_zips(a, root, zips):
    total = sum(os.path.getsize(os.path.join(root, f)) for _, f in zips)
    free = shutil.disk_usage(root).free
    print(f"{len(zips)} zips, {total / 1e9:.1f} GB; free space {free / 1e9:.1f} GB")
    for num, f in zips:
        zpath = os.path.join(root, f)
        target = os.path.join(root, f"Takeout {num}")
        tmp = os.path.join(root, f".extract-{num}")
        if os.path.exists(target):
            print(f"SKIP {f}: '{os.path.basename(target)}' already exists")
            continue
        if not a.run:
            print(f"would extract {f} -> '{os.path.basename(target)}'" + ("  and delete the zip" if a.delete_zips else ""))
            continue
        if shutil.disk_usage(root).free < os.path.getsize(zpath) * 1.1 + 2e9:
            sys.exit(f"STOP: not enough free space to extract {f}")
        print(f"{f}: testing ...", flush=True)
        expect, err = check_zip(zpath)
        if err or expect is None:
            print(f"  FAILED: {err}. Left untouched - re-download this part.")
            continue
        if os.path.exists(tmp):
            shutil.rmtree(tmp)
        print(f"  extracting {expect[0]} files ...", flush=True)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(tmp)
        got_n, got_s = 0, 0
        for dp, _, fns in os.walk(tmp):
            for fn in fns:
                got_n += 1
                got_s += os.path.getsize(os.path.join(dp, fn))
        if (got_n, got_s) != expect:
            print(f"  FAILED: extracted {got_n} files/{got_s} bytes, zip says {expect}. Zip kept, temp left at {tmp}")
            continue
        os.rename(os.path.join(tmp, "Takeout"), target)
        os.rmdir(tmp)
        msg = f"  ok -> '{os.path.basename(target)}'"
        if a.delete_zips:
            os.remove(zpath)
            msg += ", zip deleted"
        print(msg, flush=True)
    print(f"free space now {shutil.disk_usage(root).free / 1e9:.1f} GB")


if __name__ == "__main__":
    main()
