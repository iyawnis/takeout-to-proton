#!/usr/bin/env python3
"""
apply.py - executes the manifest written by plan.py.  DRY-RUN unless --run is given.

  python3 -I apply.py organise --manifest M --out ~/Downloads/Photos-final [--run] [--limit N]
      moves each kept file to <out>/<year>/<name> (same-volume rename, no extra space),
      then writes metadata in place with exiftool (dates, GPS, description incl. album
      names, people).  Resumable: progress is stored in <manifest dir>/state.jsonl.
  python3 -I apply.py cleanup --manifest M --out ... [--run]
      only after every item exists in <out>: deletes the dropped originals / duplicates /
      .MP clips / JSON sidecars / .DS_Store and removes now-empty Takeout folders.
"""
import argparse, datetime, json, os, re, shutil, subprocess, sys, tempfile

VIDEO = {".mp4", ".mov", ".m4v", ".3gp"}
GIF = {".gif"}
NOWRITE = {".mts", ".avi", ".mpg", ".wmv"}      # exiftool cannot write these -> only mtime set


def load(a):
    m = json.load(open(a.manifest, encoding="utf-8"))
    return m, os.path.abspath(os.path.expanduser(a.out)), os.path.dirname(os.path.abspath(a.manifest))


def tag_args(it, existing):
    """exiftool arguments for one item. Existing GPS is never overwritten; an existing capture
    date is kept unless it is junk (before 1990) or disagrees with the planned year."""
    ext = it["ext"]
    args = []
    if ext in NOWRITE:
        return None
    def blank(v):
        return v in (None, "", 0) or str(v).startswith("0000")
    def date_bad(v):          # missing, junk (<1990) or disagreeing with the planned year -> overwrite
        mm = re.match(r"^(\d{4})", str(v or ""))
        return not mm or int(mm.group(1)) < 1990 or int(mm.group(1)) != it["year"]
    t = it["taken_utc"]
    loc = it.get("taken_local")
    if not t and loc:                        # date guessed from the file name: local time, no offset
        if ext in VIDEO:
            if date_bad(existing.get("CreateDate")):
                args += [f"-QuickTime:CreateDate={loc}", f"-QuickTime:MediaCreateDate={loc}"]
        elif ext in GIF:
            args.append(f"-XMP-xmp:CreateDate={loc}")
        elif date_bad(existing.get("DateTimeOriginal")):
            args += [f"-DateTimeOriginal={loc}", f"-CreateDate={loc}"]
    if t and ext in VIDEO:
        if date_bad(existing.get("CreateDate")):
            for tag in ("CreateDate", "ModifyDate", "MediaCreateDate", "MediaModifyDate",
                        "TrackCreateDate", "TrackModifyDate"):
                args.append(f"-QuickTime:{tag}={t}")
    elif t and ext in GIF:
        args.append(f"-XMP-xmp:CreateDate={t}+00:00")
    elif t:
        if date_bad(existing.get("DateTimeOriginal")):
            args += [f"-DateTimeOriginal={t}", f"-CreateDate={t}", "-OffsetTimeOriginal=+00:00",
                     "-OffsetTimeDigitized=+00:00"]
    if it["lat"] is not None and blank(existing.get("GPSLatitude")) and blank(existing.get("GPSCoordinates")):
        lat, lon, alt = it["lat"], it["lon"], it["alt"] or 0
        if ext in VIDEO:
            args.append(f"-Keys:GPSCoordinates={lat}, {lon}" + (f", {alt}" if alt else ""))
        else:
            args += [f"-GPSLatitude={abs(lat)}", f"-GPSLatitudeRef={'N' if lat >= 0 else 'S'}",
                     f"-GPSLongitude={abs(lon)}", f"-GPSLongitudeRef={'E' if lon >= 0 else 'W'}"]
            if alt:
                args += [f"-GPSAltitude={abs(alt)}", f"-GPSAltitudeRef={0 if alt >= 0 else 1}"]
    desc = it["description"]
    if it["albums"]:
        desc = (desc + " - " if desc else "") + "Album: " + ", ".join(it["albums"])
    if desc:
        args.append(f"-XMP-dc:Description={desc}")
        if ext not in VIDEO and ext not in GIF and blank(existing.get("ImageDescription")):
            args.append(f"-ImageDescription={desc}")
    for al in it["albums"]:
        args.append(f"-XMP-dc:Subject+={al}")
    for p in it["people"]:
        args += [f"-XMP-iptcExt:PersonInImage+={p}", f"-XMP-dc:Subject+={p}"]
    return args


def run_exiftool(items_paths):
    """items_paths: list of (item, path). Returns {path: error-or-None}."""
    exist = {}
    r = subprocess.run(["exiftool", "-json", "-charset", "filename=utf8", "-DateTimeOriginal", "-CreateDate",
                        "-GPSLatitude", "-GPSCoordinates", "-ImageDescription", "-api", "QuickTimeUTC=1"]
                       + [p for _, p in items_paths], capture_output=True, text=True)
    try:
        for d in json.loads(r.stdout or "[]"):
            exist[os.path.realpath(d["SourceFile"])] = d
    except Exception:
        pass
    lines, order = [], []
    for it, p in items_paths:
        args = tag_args(it, exist.get(os.path.realpath(p), {}))
        if not args:
            continue
        idx = len(order)
        lines += ["-overwrite_original", "-m", "-api", "QuickTimeUTC=1", "-charset", "filename=utf8",
                  "-charset", "exif=utf8"] + args + [p, "-echo3", f"@@DONE {idx} ${{status}}", "-execute"]
        order.append(p)
    res: dict = {p: None for _, p in items_paths}
    if not order:
        return res
    fd, af = tempfile.mkstemp(prefix="exiftool-args-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        out = subprocess.run(["exiftool", "-charset", "exiftool=utf8", "-@", af], capture_output=True, text=True)
    finally:
        os.remove(af)                          # holds names/GPS of the batch - don't leave it around
    seen = set()
    for line in out.stdout.splitlines():
        mm = re.match(r"^@@DONE (\d+) (\d+)$", line.strip())
        if mm:
            seen.add(int(mm.group(1)))
            if mm.group(2) != "0":
                res[order[int(mm.group(1))]] = f"exiftool status {mm.group(2)}"
    for i, p in enumerate(order):
        if i not in seen:
            res[p] = "no result from exiftool"
    if any(res.values()):                      # attach exiftool's error text for the log
        errtxt = out.stderr.strip().splitlines()
        for p in res:
            if res[p]:
                hit = [e for e in errtxt if os.path.basename(p) in e]
                res[p] += " | " + (hit[0] if hit else "")
    return res


def cmd_organise(a):
    if not shutil.which("exiftool"):
        sys.exit("exiftool not found: brew install exiftool")
    m, out, wd = load(a)
    root = m["root"]
    if os.stat(root).st_dev != os.stat(os.path.dirname(out) if not os.path.exists(out) else out).st_dev:
        sys.exit("output folder is on a different volume than the Takeouts: moving would copy and need extra space")
    state_p = os.path.join(wd, "state.jsonl")
    done = set()
    if os.path.exists(state_p):
        done = {json.loads(l)["dest"] for l in open(state_p) if l.strip()}
    todo = [it for it in m["items"] if it["dest"] not in done]
    if a.limit:
        todo = todo[: a.limit]
    print(f"{len(m['items'])} items, {len(done)} already done, {len(todo)} to do -> {out}")
    if not a.run:
        for it in todo[:15]:
            print("  would move", it["keep"], "->", it["dest"], "| tags:", tag_args(it, {}))
        print("DRY RUN - nothing changed. Add --run to execute.")
        return
    errs = open(os.path.join(wd, "errors.log"), "a")
    state = open(state_p, "a")
    for i in range(0, len(todo), 200):
        chunk, pairs = todo[i:i + 200], []
        for it in chunk:
            src, dst = os.path.join(root, it["keep"]), os.path.join(out, it["dest"])
            if os.path.exists(dst):
                if os.path.exists(src):
                    errs.write(f"DEST EXISTS, skipped: {dst} (src {src})\n")
                    continue
            else:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.rename(src, dst)
            pairs.append((it, dst))
        res = run_exiftool(pairs)
        for it, dst in pairs:
            e = res.get(dst)
            if e and os.path.splitext(dst)[1].lower() not in NOWRITE:
                errs.write(f"METADATA FAILED {dst}: {e}\n")
            if it["taken_utc"]:
                ts = datetime.datetime.strptime(it["taken_utc"], "%Y:%m:%d %H:%M:%S").replace(
                    tzinfo=datetime.timezone.utc).timestamp()
                os.utime(dst, (ts, ts))
            state.write(json.dumps({"dest": it["dest"]}) + "\n")
        state.flush(); errs.flush()
        print(f"  {min(i + 200, len(todo))}/{len(todo)}")
    print("done. check errors.log in", wd)


def cmd_cleanup(a):
    m, out, wd = load(a)
    root = m["root"]
    missing = [it["dest"] for it in m["items"] if not os.path.exists(os.path.join(out, it["dest"]))]
    if missing:
        sys.exit(f"{len(missing)} items are not in {out} yet (e.g. {missing[:3]}). Run organise first.")
    victims = [os.path.join(root, r) for r in m["drop_files"] + m["junk_files"]]
    victims = [v for v in victims if os.path.exists(v)]
    print(f"{len(victims)} files to delete (dropped originals/dupes/.MP/json/.DS_Store)")
    if not a.run:
        print("DRY RUN. Add --run to delete.")
        return
    for v in victims:
        os.remove(v)
    removed = 0
    for t in sorted(os.listdir(root)):
        if re.match(r"^Takeout( \d+| \(\d+\))?$", t):
            for dp, dn, fn in os.walk(os.path.join(root, t), topdown=False):
                for f in fn:
                    if f == ".DS_Store":
                        os.remove(os.path.join(dp, f))
                try:
                    os.rmdir(dp); removed += 1
                except OSError:
                    pass
    left = [os.path.join(dp, f) for t in os.listdir(root) if re.match(r"^Takeout( \d+| \(\d+\))?$", t)
            for dp, _, fs in os.walk(os.path.join(root, t)) for f in fs]
    print(f"removed {len(victims)} files, {removed} empty folders. Unexpected leftovers: {len(left)}")
    for l in left[:20]:
        print("  ", l)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["organise", "cleanup"])
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="organise: only process this many items")
    a = ap.parse_args()
    {"organise": cmd_organise, "cleanup": cmd_cleanup}[a.cmd](a)
