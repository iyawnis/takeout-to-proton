#!/usr/bin/env python3
"""verify.py - read back metadata of organised files and compare with the manifest."""
import json, os, subprocess, sys, collections
man, out = sys.argv[1], os.path.expanduser(sys.argv[2])
m = json.load(open(man, encoding="utf-8"))
items = [i for i in m["items"] if os.path.exists(os.path.join(out, i["dest"]))]
res = collections.Counter(); bad = []
for k in range(0, len(items), 300):
    ch = items[k:k+300]
    r = subprocess.run(["exiftool", "-json", "-n", "-api", "QuickTimeUTC=1", "-DateTimeOriginal", "-CreateDate",
                        "-GPSLatitude", "-GPSLongitude", "-GPSCoordinates", "-XMP-dc:Description",
                        "-XMP-dc:Subject", "-PersonInImage", "-charset", "filename=utf8"]
                       + [os.path.join(out, i["dest"]) for i in ch], capture_output=True, text=True)
    got = {os.path.realpath(d["SourceFile"]): d for d in json.loads(r.stdout or "[]")}
    for i in ch:
        d = got.get(os.path.realpath(os.path.join(out, i["dest"])), {})
        res["files"] += 1
        if i["ext"] in (".mts",):
            res["mts-skipped"] += 1; continue
        dt = str(d.get("DateTimeOriginal") or d.get("CreateDate") or "")
        if i["taken_utc"] or i.get("taken_local"):
            if dt[:4] == str(i["year"]): res["date ok"] += 1
            else: res["date MISMATCH"] += 1; bad.append(("date", i["dest"], dt, i["year"]))
        if i["lat"] is not None:
            if d.get("GPSLatitude") is not None or d.get("GPSCoordinates"): res["gps ok"] += 1
            else: res["gps MISSING"] += 1; bad.append(("gps", i["dest"]))
        if i["albums"]:
            if "Album:" in str(d.get("Description", "")): res["album ok"] += 1
            else: res["album MISSING"] += 1; bad.append(("album", i["dest"], d.get("Description")))
        if i["people"]:
            if d.get("PersonInImage"): res["people ok"] += 1
            else: res["people MISSING"] += 1; bad.append(("people", i["dest"]))
for k, v in sorted(res.items()): print(f"{k}: {v}")
for b in bad[:20]: print("  ", b)
