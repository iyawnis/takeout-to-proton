#!/usr/bin/env python3
"""
plan.py - READ-ONLY planner for the Google Photos Takeout -> one-folder-per-year reorganisation.

Scans <root>/Takeout*/Google Photos/<album>/..., matches each photo/video with its
JSON sidecar, works out duplicates / edited-vs-original, decides the year folder and
the metadata to write, and writes a manifest (JSON) + a human-readable report.
It NEVER modifies, moves or deletes anything under <root>.

Usage:  python3 -I plan.py --root ~/Downloads --out-dir ~/takeout-work
"""
import argparse, collections, datetime, hashlib, json, os, re, shutil, subprocess, sys

SM = "supplemental-metadata"
DROP_EXT = {".mp"}                       # Pixel motion-photo video halves: dropped
JUNK_NAMES = {".ds_store"}               # removed in cleanup
NON_ALBUMS = {"Untitled", "Archive", "Failed videos", "Large videos"}   # not written to description
YEAR_ALBUM = re.compile(r"^Photos from \d{4}$")         # Google's auto year groups
EDITED = re.compile(r"^(?P<stem>.*)-edited(?P<n>\(\d+\))?(?P<ext>\.[^./]*)?$")


def sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def parse_sidecar_name(fn):
    """'IMG.jpg.supplemental-metadata(1).json' -> media name 'IMG(1).jpg' (+ base 'IMG.jpg').
    Google truncates 'supplemental-metadata' on long names, so accept any prefix of it."""
    name = fn[:-5]                                   # strip .json
    n = ""
    m = re.search(r"(\(\d+\))$", name)
    if m:
        n, name = m.group(1), name[: m.start()]
    for k in range(len(SM), -1, -1):
        sfx = "." + SM[:k] if k else ""
        if k == 0:
            base = name
        elif name.endswith(sfx):
            base = name[: -len(sfx)]
        else:
            continue
        if not base:
            continue
        root, ext = os.path.splitext(base)
        return base, (root + n + ext if n else base)
    return None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="folder containing the 'Takeout*' folders")
    ap.add_argument("--out-dir", required=True, help="where manifest.json/report.txt are written")
    a = ap.parse_args()
    root = os.path.abspath(os.path.expanduser(a.root))
    os.makedirs(a.out_dir, exist_ok=True)
    today = datetime.date.today()

    # ---------- scan ----------
    media, mp_files, junk, sidecars = [], [], [], []
    stray = []
    takeouts = sorted(d for d in os.listdir(root)
                      if re.match(r"^Takeout( \d+| \(\d+\))?$", d) and os.path.isdir(os.path.join(root, d)))
    for t in takeouts:
        gp = os.path.join(root, t, "Google Photos")
        if not os.path.isdir(gp):
            stray.append(t)
            continue
        for dp, _, fns in os.walk(gp):
            rel_dir = os.path.relpath(dp, gp)
            album = rel_dir.split(os.sep)[0] if rel_dir != "." else ""
            for fn in fns:
                p = os.path.join(dp, fn)
                rel = os.path.relpath(p, root)
                low = fn.lower()
                ext = os.path.splitext(fn)[1].lower()
                if low in JUNK_NAMES:
                    junk.append(rel)
                elif low == "metadata.json":
                    junk.append(rel)
                elif low.endswith(".json"):
                    sidecars.append((album, fn, rel))
                    junk.append(rel)
                elif ext in DROP_EXT:
                    mp_files.append(rel)
                else:
                    media.append({"rel": rel, "album": album, "name": fn, "ext": ext,
                                  "size": os.path.getsize(p)})

    # ---------- sidecar index ----------
    sc_exact = {}                                   # (album, media name) -> rel json
    sc_by_album = collections.defaultdict(list)     # album -> [(base_n, rel)]
    sc_by_name = collections.defaultdict(list)      # media name -> [rel json]  (any album)
    for album, fn, rel in sidecars:
        base, mname = parse_sidecar_name(fn)
        if not mname:
            continue
        sc_exact.setdefault((album, mname), rel)
        sc_by_album[album].append((mname, rel))
        sc_by_name[mname].append(rel)

    ambiguous = []

    def find_sidecar(album, name):
        m = EDITED.match(name)
        cands = [name]
        if m:
            cands.append(m.group("stem") + (m.group("n") or "") + (m.group("ext") or ""))
        for c in cands:
            if (album, c) in sc_exact:
                return sc_exact[(album, c)]
        for c in cands:                              # truncated-title fallback
            hits = [r for b, r in sc_by_album[album] if len(b) >= 40 and c.startswith(b)]
            if len(hits) == 1:
                return hits[0]
        # Google often stores the sidecar next to only ONE copy of a photo (e.g. in the
        # album or the year folder). Fall back to the same file name in any album, but
        # only if every candidate agrees on the taken-time (otherwise it's ambiguous).
        for c in cands:
            rels = sc_by_name.get(c, [])
            if rels:
                stamps = set()
                for r in rels:
                    try:
                        stamps.add(json.load(open(os.path.join(root, r), encoding="utf-8"))
                                   .get("photoTakenTime", {}).get("timestamp"))
                    except Exception:
                        stamps.add(r)
                if len(stamps) == 1:
                    return rels[0]
                ambiguous.append(c)
        return None

    # ---------- hashing (only where a duplicate is possible) ----------
    by_size = collections.defaultdict(list)
    for m in media:
        by_size[m["size"]].append(m)
    for m in media:
        m["orig_of_edit"] = None
        e = EDITED.match(m["name"])
        m["edited"] = bool(e)
        m["orig_name"] = (e.group("stem") + (e.group("n") or "") + (e.group("ext") or "")) if e else m["name"]
    index = {(m["album"], m["name"]): m for m in media}
    need = set()
    for m in media:
        if len(by_size[m["size"]]) > 1:
            need.add(m["rel"])
        if m["edited"]:
            o = index.get((m["album"], m["orig_name"]))
            if o:
                need.add(o["rel"])
    print(f"hashing {len(need)} of {len(media)} files ...", file=sys.stderr)
    for i, m in enumerate(media):
        m["hash"] = sha1(os.path.join(root, m["rel"])) if m["rel"] in need else "u:" + m["rel"]

    # ---------- edited vs original ----------
    drop_orig_hashes = {}                            # hash of an original that has an edit -> edit hash
    for m in media:
        if m["edited"]:
            o = index.get((m["album"], m["orig_name"]))
            if o:
                drop_orig_hashes[o["hash"]] = m["hash"]
                m["orig_hash"] = o["hash"]
    kept, dropped_originals = [], []
    for m in media:
        if not m["edited"] and m["hash"] in drop_orig_hashes:
            dropped_originals.append(m["rel"])
        else:
            kept.append(m)

    # ---------- group identical files ----------
    groups = collections.OrderedDict()
    for m in sorted(kept, key=lambda x: x["rel"]):
        groups.setdefault(m["hash"], []).append(m)
    hash_albums = collections.defaultdict(set)       # includes albums of dropped originals
    for m in media:
        hash_albums[m["hash"]].add(m["album"])

    # ---------- exiftool fallback for undated ----------
    have_exiftool = shutil.which("exiftool") is not None

    items = []
    for h, grp in groups.items():
        primary = grp[0]
        albums = set()
        for g in grp:
            albums |= hash_albums[g["hash"]]
            if g.get("orig_hash"):
                albums |= hash_albums[g["orig_hash"]]
        sidecar_rel = None
        for g in grp:
            sidecar_rel = find_sidecar(g["album"], g["name"])
            if sidecar_rel:
                break
        meta = {}
        if sidecar_rel:
            try:
                meta = json.load(open(os.path.join(root, sidecar_rel), encoding="utf-8"))
            except Exception:
                meta = {}
        taken = None
        try:
            ts = int(meta.get("photoTakenTime", {}).get("timestamp", 0))
            if ts > 631152000:                       # before 1990 = bogus (Google's 'Photos from 1970')
                taken = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
        except Exception:
            pass
        geo = meta.get("geoData") or {}
        if not (geo.get("latitude") or geo.get("longitude")):
            geo = meta.get("geoDataExif") or {}
        lat, lon = geo.get("latitude") or 0.0, geo.get("longitude") or 0.0
        has_geo = bool(lat or lon)
        people = [p["name"] for p in meta.get("people", []) if p.get("name")]
        album_names = sorted(x for x in albums if x and not YEAR_ALBUM.match(x) and x not in NON_ALBUMS)
        items.append({
            "keep": primary["rel"],
            "identical_dupes": [g["rel"] for g in grp[1:]],
            "orig_dropped": [],
            "name": primary["orig_name"],        # '-edited' suffix stripped
            "ext": primary["ext"],
            "edited": primary["edited"],
            "albums": album_names,
            "sidecar": sidecar_rel,
            "taken_utc": taken.strftime("%Y:%m:%d %H:%M:%S") if taken else None,
            "lat": lat if has_geo else None, "lon": lon if has_geo else None,
            "alt": geo.get("altitude") if has_geo else None,
            "description": (meta.get("description") or "").strip(),
            "people": people,
            "year": taken.year if taken else None,
            "taken_local": None,
            "year_folders": sorted(int(x[-4:]) for x in albums if YEAR_ALBUM.match(x)),
        })

    # Read every file's own metadata: real file type (Google sometimes exports JPEGs named
    # .HEIC) and embedded dates.  The camera's local DateTimeOriginal decides the year folder
    # when it is within a year of Google's UTC date (New-Year's-Eve photos); with no sidecar
    # date, any embedded date is used.
    n_ext_fixed = 0
    if have_exiftool:
        for i in range(0, len(items), 300):
            chunk = items[i:i + 300]
            cmd = ["exiftool", "-json", "-DateTimeOriginal", "-CreateDate", "-MediaCreateDate",
                   "-FileTypeExtension", "-charset", "filename=utf8"] + [os.path.join(root, c["keep"]) for c in chunk]
            r = subprocess.run(cmd, capture_output=True, text=True)
            try:
                data = {os.path.realpath(d["SourceFile"]): d for d in json.loads(r.stdout or "[]")}
            except Exception:
                data = {}
            for it in chunk:
                d = data.get(os.path.realpath(os.path.join(root, it["keep"])), {})
                real = (d.get("FileTypeExtension") or "").lower()
                same = {it["ext"].lstrip("."), {"jpeg": "jpg"}.get(it["ext"].lstrip("."), "")}
                if real and real not in same:
                    it["ext"] = "." + real
                    it["name"] = os.path.splitext(it["name"])[0] + "." + real
                    it["ext_fixed"] = True
                    n_ext_fixed += 1
                for k in ("DateTimeOriginal", "CreateDate", "MediaCreateDate"):
                    mm = re.match(r"^(\d{4}):(\d\d):(\d\d)", str(d.get(k) or ""))
                    if not mm or int(mm.group(1)) < 1990:
                        continue
                    y = int(mm.group(1))
                    if it["year"] is None:
                        it["year"], it["year_from"] = y, "exif"
                    elif k == "DateTimeOriginal" and abs(y - it["year"]) == 1:
                        it["year"], it["year_from"] = y, "exif-local"
                    break
    # file-name date fallback (CameraZOOM-20130512121800542, IMG_20130428_120459, PXL_..., IMG-20170907-WA0031)
    FN_DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:[_-]?([01]\d|2[0-3])([0-5]\d)([0-5]\d))?")
    for it in items:
        if it["year"] is None:
            mm = FN_DATE.search(it["name"])
            if mm and int(mm.group(1)) <= today.year:
                y, mo, d = mm.group(1), mm.group(2), mm.group(3)
                hh, mi, ss = mm.group(4) or "12", mm.group(5) or "00", mm.group(6) or "00"
                it["year"] = int(y)
                it["year_from"] = "filename"
                it["taken_local"] = f"{y}:{mo}:{d} {hh}:{mi}:{ss}"   # camera local time, no zone
                continue
            # epoch milliseconds in the name, e.g. 1000013406_1694237016794.mp4, FB_IMG_1451067454221.jpg
            em = re.search(r"(?<!\d)(1[3-7]\d{11})(?!\d)", it["name"])
            if em:
                t = datetime.datetime.fromtimestamp(int(em.group(1)) / 1000, datetime.timezone.utc)
                if t.date() <= today:
                    it["year"], it["year_from"] = t.year, "filename-epoch"
                    it["taken_utc"] = t.strftime("%Y:%m:%d %H:%M:%S")
    for it in items:                 # Google's own "Photos from YYYY" grouping: year only, nothing written
        if it["year"] is None and it["year_folders"]:
            it["year"] = it["year_folders"][0]
            it["year_from"] = "google-year-folder"
    n_exif_missing_tool = len([it for it in items if it["year"] is None]) if not have_exiftool else 0
    n_today = 0
    for it in items:
        if it["year"] is None:
            it["year"] = today.year
            it["year_from"] = "today"
            n_today += 1
        else:
            it.setdefault("year_from", "sidecar")

    # ---------- dedupe edit-vs-original bookkeeping ----------
    orig_by_hash = collections.defaultdict(list)
    for m in media:
        if m["rel"] in dropped_originals:
            orig_by_hash[m["hash"]].append(m["rel"])
    for it, grp in zip(items, groups.values()):
        for g in grp:
            if g.get("orig_hash"):
                it["orig_dropped"] += orig_by_hash.get(g["orig_hash"], [])

    # ---------- destination names ----------
    used = {}
    for it in sorted(items, key=lambda x: (x["year"], x["name"].lower(), x["keep"])):
        stem, ext = os.path.splitext(it["name"])
        cand, i = it["name"], 0
        while (it["year"], cand.lower()) in used:
            i += 1
            cand = f"{stem}_{i}{ext}"
        used[(it["year"], cand.lower())] = True
        it["dest"] = f"{it['year']}/{cand}"
        it["renamed"] = i > 0

    manifest = {
        "root": root, "generated": datetime.datetime.now().isoformat(timespec="seconds"),
        "items": items,
        "drop_files": sorted(set(mp_files + dropped_originals
                                 + [d for it in items for d in it["identical_dupes"]])),
        "junk_files": sorted(junk),
    }
    mp = os.path.join(a.out_dir, "manifest.json")
    json.dump(manifest, open(mp, "w", encoding="utf-8"), indent=1, ensure_ascii=False)

    # ---------- report ----------
    yrs = collections.Counter(it["year"] for it in items)
    no_sc = [it for it in items if not it["sidecar"]]
    lines = [
        f"root: {root}", f"Takeout folders scanned: {len(takeouts)}  (without 'Google Photos': {stray})",
        f"media files found: {len(media)}  (+ {len(mp_files)} .MP clips to drop, {len(junk)} json/.DS_Store to remove)",
        f"final files: {len(items)}",
        f"  originals dropped because an edited version exists: {len(dropped_originals)}",
        f"  identical duplicates dropped: {sum(len(i['identical_dupes']) for i in items)}",
        f"  files without a sidecar: {len(no_sc)}  (ambiguous same-name sidecars skipped: {len(set(ambiguous))})",
        f"  dated from file name (written as local time): {sum(1 for i in items if i['year_from'] == 'filename')}",
        f"  dated from epoch-ms in file name (UTC): {sum(1 for i in items if i['year_from'] == 'filename-epoch')}",
        f"  year taken from Google 'Photos from YYYY' folder only: {sum(1 for i in items if i['year_from'] == 'google-year-folder')}",
        f"  year moved to camera local date (New Year edge): {sum(1 for i in items if i['year_from'] == 'exif-local')}",
        f"  wrong extension corrected (e.g. JPEG named .HEIC): {n_ext_fixed}",
        f"  files with no date at all -> placed in {today.year} (year_from=today): {n_today}",
        f"  files carrying GPS: {sum(1 for i in items if i['lat'] is not None)}",
        f"  files given an album in description: {sum(1 for i in items if i['albums'])}",
        f"  renamed due to name clash: {sum(1 for i in items if i['renamed'])}",
        f"exiftool installed (needed for EXIF-date fallback and apply): {have_exiftool}",
        "", "files per year:", *[f"  {y}: {c}" for y, c in sorted(yrs.items())],
        "", "extensions:", *[f"  {e or '(none)'}: {c}" for e, c in collections.Counter(i['ext'] for i in items).most_common()],
        "", "sample files without sidecar:", *[f"  {i['keep']}" for i in no_sc[:25]],
    ]
    open(os.path.join(a.out_dir, "report.txt"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nmanifest: {mp}", file=sys.stderr)


if __name__ == "__main__":
    main()
