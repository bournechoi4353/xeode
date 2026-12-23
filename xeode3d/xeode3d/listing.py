"""What to buy and what to make for a design. Only what the design says: no shops, links or prices."""
from __future__ import annotations

import csv
import io
import re

FASTENER = re.compile(r"\b(screws?|bolts?|nuts?|washers?|inserts?|standoffs?|rivets?|pins?|keys?|clips?|rings?|spacers?|shims?|dowels?)\b", re.I)
COLUMNS = ("Kind", "Count", "What", "Material", "Size in mm", "Weight each in g", "Parts")


def shopping(report: dict) -> list[dict]:
    """What to buy, alike things together. Motors and bearings come first, screws and the like last."""
    held = {h for g in report["fastened"] for h in g["by"]}
    found: dict[str, dict] = {}
    for p in report["parts"]:
        if p["buy"] and p["qty"]:
            row = found.setdefault(" ".join(p["buy"].split()), {"count": 0, "parts": [], "small": True, "mass": 0})
            row["count"] += p["qty"]
            row["mass"] += p["mass"]
            row["parts"].append(p["id"])
            row["small"] &= p["id"] in held or bool(FASTENER.search(p["buy"].split(",")[0]))
    return [{"what": what} | row for what, row in sorted(found.items(), key=lambda e: (e[1]["small"], -e[1]["mass"] if not e[1]["small"] else 0, e[0]))]


def making(report: dict) -> list[dict]:
    """The parts to make, the largest first."""
    made = [p for p in report["parts"] if not p["buy"]]
    return [{"id": p["id"], "count": p["qty"], "material": p["material"], "size": [round(v, 1) for v in p["size"]], "mass": round(p["mass"], 1)} for p in sorted(made, key=lambda p: -max(p["size"]))]


def rows(report: dict) -> list[str]:
    """Both lists as text."""
    buy, make = shopping(report), making(report)
    return [*(["to buy:"] if buy else ["nothing to buy"]), *(f"  {b['count']} x {b['what']}: {', '.join(b['parts'])}" for b in buy),
            *(["to make:"] if make else []), *(f"  {m['count']} x {m['id']}: {m['material']}, {' x '.join(f'{v:g}' for v in m['size'])} mm, {m['mass']:g} g" for m in make)]


def table(report: dict) -> str:
    """Both lists for a spreadsheet."""
    out = io.StringIO()
    write = csv.writer(out, lineterminator="\r\n")
    write.writerow(COLUMNS)
    weight = {p["id"]: p["mass"] / max(p["qty"], 1) for p in report["parts"]}
    for b in shopping(report):
        write.writerow(["buy", b["count"], _harmless(b["what"]), "", "", f"{weight[b['parts'][0]]:.1f}", ", ".join(b["parts"])])
    for m in making(report):
        write.writerow(["make", m["count"], m["id"], _harmless(m["material"]), " x ".join(f"{v:g}" for v in m["size"]), f"{m['mass']:g}", m["id"]])
    return out.getvalue()


def _harmless(text: str) -> str:
    """A spreadsheet runs what starts like a formula."""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text
