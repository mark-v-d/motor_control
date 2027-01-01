#!/usr/bin/env python3
"""
G7x_cycle: "Do One" lathe cycle panel for gmoccapy.

Pick an event (Go To, Turn, Face, Taper, Arc, Thread, Drill, Groove),
fill in the prompts and press GO.  Turn, Face, Taper and Arc use LinuxCNC's
G71/G72 roughing and G70 finishing cycles; the other events call a
parametric subroutine from g7x_cycles/.  The cycle is written to a small program
that is loaded in AUTO mode before it starts, so gmoccapy's preview shows
the cycle's tool path, and it can be stopped, feed-held and overridden
like any other program.  The cycle stays loaded afterwards, so cycle
start runs it again.

All X values are diameters.  Depths of cut, finish allowances and
clearances are per side (radius).  Feeds are mm/rev, except Go To (mm/min).

Load it in the INI file:
    EMBED_TAB_NAME = G7x_cycle
    EMBED_TAB_LOCATION = ntb_user_tabs
    EMBED_TAB_COMMAND = gladevcp -x {XID} -u ../common/g7x_cycle.py ../common/g7x_cycle.glade
"""

import json
import math
import os
import re
from fractions import Fraction
import tempfile
import time

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, GLib

import hal
import hal_glib
import linuxcnc

try:
    import gcode
    from rs274.interpret import StatMixin, ArcsToSegmentsMixin
except ImportError:      # no preview of the cutting path without them
    gcode = None

STORE = os.path.join(os.getcwd(), "g7x_cycle.json")
# The generated programs.  Two names, used in turn: gmoccapy only reloads
# its preview when the loaded file name changes.
RUN_DIR = os.path.join(tempfile.gettempdir(), "g7x_cycle")
RUN_FILES = [os.path.join(RUN_DIR, "g7x_cycle_%s.ngc" % n) for n in "ab"]

# Field kinds
NUM = "num"        # plain number
XPOS = "x"         # diameter, can be taught from the current X position
ZPOS = "z"         # Z, can be taught from the current Z position
THREAD = "thread"  # thread designation, fills in the other thread prompts
OPT = "opt"        # number that may be left empty (None)

# ----------------------------------------------------------------------
# Thread sizes.
# Metric ISO (60°): coarse pitches from ISO 261.
METRIC_COARSE = {
    1: 0.25, 1.2: 0.25, 1.4: 0.3, 1.6: 0.35, 2: 0.4, 2.5: 0.45, 3: 0.5,
    3.5: 0.6, 4: 0.7, 5: 0.8, 6: 1.0, 7: 1.0, 8: 1.25, 10: 1.5, 12: 1.75,
    14: 2.0, 16: 2.0, 18: 2.5, 20: 2.5, 22: 2.5, 24: 3.0, 27: 3.0, 30: 3.5,
    33: 3.5, 36: 4.0, 39: 4.0, 42: 4.5, 45: 4.5, 48: 5.0, 52: 5.0, 56: 5.5,
    60: 5.5, 64: 6.0,
}
# Common fine pitches, only for the drop-down list: any MdxP can be typed.
METRIC_FINE = [
    (6, 0.75), (8, 1.0), (10, 1.0), (10, 1.25), (12, 1.0), (12, 1.25), (12, 1.5),
    (14, 1.5), (16, 1.5), (18, 1.5), (20, 1.5), (20, 2.0), (22, 1.5), (24, 1.0),
    (24, 1.5), (24, 2.0), (27, 2.0), (30, 1.5), (30, 2.0), (33, 2.0), (36, 3.0),
    (39, 3.0), (42, 3.0), (45, 3.0), (48, 3.0),
]
# BSP parallel (G series, ISO 228-1 / BS 2779), Whitworth form (55°):
# size -> (major diameter mm, threads per inch)
BSP = [
    ("1/16", 7.723, 28), ("1/8", 9.728, 28), ("1/4", 13.157, 19),
    ("3/8", 16.662, 19), ("1/2", 20.955, 14), ("5/8", 22.911, 14),
    ("3/4", 26.441, 14), ("7/8", 30.201, 14), ("1", 33.249, 11),
    ("1 1/8", 37.897, 11), ("1 1/4", 41.910, 11), ("1 1/2", 47.803, 11),
    ("1 3/4", 53.746, 11), ("2", 59.614, 11), ("2 1/4", 65.710, 11),
    ("2 1/2", 75.184, 11), ("2 3/4", 81.534, 11), ("3", 87.884, 11),
    ("3 1/2", 100.330, 11), ("4", 113.030, 11), ("4 1/2", 125.730, 11),
    ("5", 138.430, 11), ("5 1/2", 151.130, 11), ("6", 163.830, 11),
]


def _bsp_key(size):
    return size.replace(" ", "").replace("-", "")


BSP_BY_KEY = {_bsp_key(n): (d, tpi) for n, d, tpi in BSP}

# Unified inch threads (ASME B1.1, 60°): size -> threads per inch.
# Numbered sizes #n have a major diameter of 0.060 + 0.013 n inch.
UNC = {
    "#1": 64, "#2": 56, "#3": 48, "#4": 40, "#5": 40, "#6": 32, "#8": 32,
    "#10": 24, "#12": 24, "1/4": 20, "5/16": 18, "3/8": 16, "7/16": 14,
    "1/2": 13, "9/16": 12, "5/8": 11, "3/4": 10, "7/8": 9, "1": 8,
    "1 1/8": 7, "1 1/4": 7, "1 3/8": 6, "1 1/2": 6, "1 3/4": 5, "2": 4.5,
    "2 1/4": 4.5, "2 1/2": 4, "2 3/4": 4, "3": 4, "3 1/4": 4, "3 1/2": 4,
    "3 3/4": 4, "4": 4,
}
UNF = {
    "#0": 80, "#1": 72, "#2": 64, "#3": 56, "#4": 48, "#5": 44, "#6": 40,
    "#8": 36, "#10": 32, "#12": 28, "1/4": 28, "5/16": 24, "3/8": 24,
    "7/16": 20, "1/2": 20, "9/16": 18, "5/8": 18, "3/4": 16, "7/8": 14,
    "1": 12, "1 1/8": 12, "1 1/4": 12, "1 3/8": 12, "1 1/2": 12,
}
UN_SERIES = {"C": UNC, "F": UNF}


def _inch(key):
    """Major diameter in inch of a unified size key: #10, 1/4, 1 1/4, 2."""
    if key.startswith("#"):
        return 0.060 + 0.013 * int(key[1:])
    return float(sum(Fraction(part) for part in key.split(" ")))


def _unified(text):
    """Parse 1/4-20 UNC, 1/4 UNF, #10-32, 10-24 UNC, 1-1/4-7, 1/2-28 (UNS)."""
    u = re.sub(r"\s+", " ", text.split("(")[0].upper().replace('"', "")).strip()
    series = ""
    m = re.search(r"UN([CF]?)", u)
    if m:
        series = m.group(1)
        u = (u[:m.start()] + " " + u[m.end():]).strip(" -")
    m = re.fullmatch(r"(#\s*\d+|\d+[ -]\d+/\d+|\d+/\d+|\d*\.\d+|\d+)"
                     r"(?:\s*-\s*(\d+(?:\.\d+)?))?", u)
    if not m:
        return None, "Unknown inch thread '%s': use e.g. 1/4-20 UNC" % text.strip()
    size, tpi = m.group(1), (float(m.group(2)) if m.group(2) else None)
    if size.startswith("#"):
        keys = ["#" + size[1:].strip()]
    elif "/" in size:
        keys = [re.sub(r"[ -]", " ", size, count=1) if re.match(r"\d+[ -]", size) else size]
    elif "." in size:
        keys = [None]                       # decimal inch, needs a TPI
    else:
        n = int(size)
        keys = []
        if str(n) in UNC:
            keys.append(str(n))             # 1, 2, 3, 4 inch
        if n <= 12:
            keys.append("#%d" % n)          # 4-40 is #4, 10-24 is #10
    names = [series] if series else ["C", "F"]
    for key in keys:
        if key is None:
            continue
        for sr in names:
            table = UN_SERIES[sr]
            if key in table and (tpi is None or table[key] == tpi):
                return dict(major=_inch(key) * 25.4, pitch=25.4 / table[key],
                            form="unified"), None
    if tpi is None:
        if not series:
            return None, "Add UNC or UNF, or the TPI (e.g. 1/4-20)"
        return None, "No UN%s thread '%s'" % (series, text.strip())
    if series and keys[0] in UN_SERIES[series]:
        return None, "%s UN%s has %g TPI, not %g" % (
            keys[0], series, UN_SERIES[series][keys[0]], tpi)
    # a non-standard pitch (UNEF, UNS): take the size and TPI as given
    major = float(size) if keys[0] is None else _inch(keys[0])
    if tpi <= 0 or 1.0 / tpi >= major:
        return None, "%g TPI does not fit '%s'" % (tpi, text.strip())
    return dict(major=major * 25.4, pitch=25.4 / tpi, form="unified"), None


def thread_list():
    """Designations for the drop-down list."""
    def num(v):
        return ("%g" % v)
    items = ["M%s" % num(d) for d in METRIC_COARSE if d >= 3]
    items += ["M%sx%s" % (num(d), num(p)) for d, p in METRIC_FINE]
    items.sort(key=lambda t: [float(v) for v in t[1:].split("x")] + ([0] if "x" not in t else []))
    items += ["G%s (BSP)" % n for n, _d, _t in BSP]
    for sr, table in UN_SERIES.items():
        items += ["%s-%g UN%s" % (k, tpi, sr) for k, tpi in table.items()]
    return items


def thread_spec(text):
    """Parse a designation: M24, M24x1, G1/2, BSP 1 1/4, 1/2 BSP,
    1/4-20 UNC, #10-32 UNF ...
    Returns (dict(major, pitch, form), None) or (None, error); form is
    "metric" or "unified" (60°) or "bsp" (55° Whitworth)."""
    t = text.split("(")[0].strip().upper().replace(",", ".").replace("×", "X")
    t = t.replace(" ", "").replace('"', "")
    if not t:
        return None, None
    m = re.fullmatch(r"M(\d+(?:\.\d+)?)(?:X(\d+(?:\.\d+)?))?", t)
    if m:
        d = float(m.group(1))
        if m.group(2):
            p = float(m.group(2))
        elif d in METRIC_COARSE:
            p = METRIC_COARSE[d]
        else:
            return None, "M%g has no standard coarse pitch: enter M%gxPITCH" % (d, d)
        if p <= 0 or p >= d:
            return None, "Pitch %g does not fit M%g" % (p, d)
        return dict(major=d, pitch=p, form="metric"), None
    if "UN" in t or "#" in t or re.fullmatch(r"[\d/.-]+-\d+(?:\.\d+)?", t):
        return _unified(text)
    key = t
    for tag in ("BSPP", "BSP", "G"):
        if key.startswith(tag):
            key = key[len(tag):]
            break
    else:
        for tag in ("BSPP", "BSP"):
            if key.endswith(tag):
                key = key[:-len(tag)]
                break
        else:
            return None, ("Unknown thread '%s': use e.g. M24, M24x1, G1/2 or 1/4-20 UNC"
                          % text.strip())
    key = key.replace("-", "")
    if key not in BSP_BY_KEY:
        return None, "Unknown BSP size '%s'" % text.strip()
    d, tpi = BSP_BY_KEY[key]
    return dict(major=d, pitch=25.4 / tpi, form="bsp"), None


def thread_values(spec, internal):
    """Ø (major for external, minor = bore for internal), depth per side
    and compound angle for the G76 cycle."""
    p = spec["pitch"]
    if spec["form"] == "bsp":
        # Whitworth: H = 0.960491 P, depth h = 0.640327 P, same both sides
        depth = 0.640327 * p
        angle = 27.5
    else:
        # ISO metric and unified (same basic profile):
        # external h3 = 0.61343 P, internal H1 = 0.54127 P
        depth = 0.54127 * p if internal else 0.61343 * p
        angle = 29.5
    d = spec["major"] - 2 * depth if internal else spec["major"]
    return dict(d=d, pitch=p, depth=depth, angle=angle)


# Tolerance classes of metric threads (ISO 965-1), as (external, internal);
# the THREAD choice "Tolerance" is an index into this list.
THREAD_TOLS = [("6g", "6H"), ("6h", "6H"), ("4h", "5H"), ("6f", "6G"),
               ("6e", "6G"), ("8g", "7H"), None]
TOL_CHOICES = ["%s / %s" % t for t in THREAD_TOLS[:-1]] + ["None (basic size)"]

# ISO 965-1: the diameter ranges of the pitch Ø tolerance, the grade factors
_TD2_RANGES = [0.99, 1.4, 2.8, 5.6, 11.2, 22.4, 45.0, 90.0, 180.0, 355.0, 600.0]
_GRADES = {3: 0.5, 4: 0.63, 5: 0.8, 6: 1.0, 7: 1.25, 8: 1.6, 9: 2.0}


def thread_tolerance(cls, major, p):
    """Limits in mm (on diameter) of a metric thread of tolerance class cls
    ("6g", "6H", "5g6g"), from the ISO 965-1 formulas; the tables round
    them to the µm.  Returns dict(internal, d2 = basic pitch Ø, lo/hi of
    the pitch Ø, crest = "major" or "minor", crest_lo, crest_hi)."""
    m = re.fullmatch(r"(\d)([a-hA-H])(?:(\d)([a-hA-H]))?", cls.strip())
    if not m:
        raise ValueError("Tolerance class '%s': use e.g. 6g or 6H" % cls)
    g2, letter = int(m.group(1)), m.group(2)
    gc = int(m.group(3)) if m.group(3) else g2
    internal = letter.isupper()
    # fundamental deviation in µm: es (external, negative) or EI (internal)
    dev = {"e": -(50 + 11 * p), "f": -(30 + 11 * p), "g": -(15 + 11 * p), "h": 0.0,
           "G": 15 + 11 * p, "H": 0.0}.get(letter)
    if dev is None or (m.group(4) and m.group(4) != letter):
        raise ValueError("Tolerance class '%s': the position must be e, f, g, h "
                         "(external) or G, H (internal)" % cls)
    if internal and not (4 <= g2 <= 8 and 4 <= gc <= 8):
        raise ValueError("Tolerance class '%s': internal grades are 4 .. 8" % cls)
    if not internal and not (3 <= g2 <= 9 and gc in (4, 6, 8)):
        raise ValueError("Tolerance class '%s': external grades are 3 .. 9, "
                         "and 4, 6 or 8 for the major Ø" % cls)
    lo = max([r for r in _TD2_RANGES if r < major] or [_TD2_RANGES[0]])
    hi = min([r for r in _TD2_RANGES if r >= major] or [_TD2_RANGES[-1]])
    if hi <= lo:
        lo, hi = _TD2_RANGES[-2], _TD2_RANGES[-1]
    td2 = _GRADES[g2] * 90 * p ** 0.4 * math.sqrt(lo * hi) ** 0.1
    d2 = major - 0.649519 * p
    if internal:
        td2 *= 1.32
        td1 = 433 * p - 190 * p ** 1.22 if p < 1 else 230 * p ** 0.7
        td1 *= _GRADES[gc]
        d1 = major - 1.082532 * p
        return dict(internal=True, d2=d2, lo=d2 + dev / 1000, hi=d2 + (dev + td2) / 1000,
                    crest="minor", crest_lo=d1 + dev / 1000,
                    crest_hi=d1 + (dev + td1) / 1000)
    td = _GRADES[gc] * (180 * p ** (2.0 / 3) - 3.15 / math.sqrt(p))
    return dict(internal=False, d2=d2, lo=d2 + (dev - td2) / 1000, hi=d2 + dev / 1000,
                crest="major", crest_lo=major + (dev - td) / 1000, crest_hi=major + dev / 1000)


def thread_cut(v, nose=None):
    """What THREAD adds to its call: the extra depth per side that puts the
    pitch Ø in the middle of the tolerance, and the nose radius terms:
    the depth is for a tool with the standard root radius r0, a tool with
    nose radius r goes k (r0 - r) deeper, k = 1 / sin(half angle) - 1.
    Returns (dict(tolx, nosek, noser), info text); nose = the loaded tool's
    nose radius or None, for the info only.  Raises ValueError."""
    p = v["pitch"]
    internal = v["type"] == 1
    spec = None
    if str(v.get("size", "")).strip():
        spec, _err = thread_spec(v["size"])
    form = spec["form"] if spec else "metric"
    half = math.radians(27.5 if form == "bsp" else 30.0)
    k = 1 / math.sin(half) - 1
    if form == "bsp":
        r0 = 0.137329 * p
    else:
        r0 = (0.108253 if internal else 0.144338) * p
    tol = THREAD_TOLS[int(v.get("tol", 0))]
    tolx, info = 0.0, []
    if tol and form != "metric":
        info.append("tolerance classes are for metric threads: basic size")
    elif tol:
        if spec:
            major = spec["major"]
        else:
            major = v["d"] + 2 * 0.54127 * p if internal else v["d"]
        t = thread_tolerance(tol[internal], major, p)
        mid = (t["lo"] + t["hi"]) / 2
        tolx = (mid - t["d2"]) / 2 if internal else (t["d2"] - mid) / 2
        crest = "bore" if internal else "major"
        tol_info = "%s: pitch Ø %.3f .. %.3f, %s Ø %.3f .. %.3f" % (
            tol[internal], t["lo"], t["hi"], crest, t["crest_lo"], t["crest_hi"])
    depth = v["depth"] if v["depth"] > 0 else (0.5413 if internal else 0.6134) * p
    r = nose or 0.0
    cut = depth + k * (r0 - r) + tolx
    if cut <= 0:
        raise ValueError("The thread depth with this nose radius is %.3f: "
                         "check the depth and the tool" % cut)
    # the pitch Ø the cut gives (for the thread micrometer): the sharp V of
    # the tool lies k r beyond its tip; at the pitch Ø the groove is P / 2
    # wide, P / (4 tan(half angle)) from that apex
    y = p / (4 * math.tan(half))
    if internal:
        d2 = v["d"] + 2 * (cut + k * r) - 2 * y
    else:
        d2 = v["d"] - 2 * (cut + k * r) + 2 * y
    info.insert(0, "expected pitch Ø %.3f" % d2)
    if tol and form == "metric":
        info.insert(1, tol_info)
    if nose is None:
        info.append("depth %.3f / side: no nose radius in the tool table, "
                    "so to a sharp V" % cut)
    else:
        info.append("depth %.3f / side with nose radius %g" % (cut, r))
        if r > r0 + 1e-9:
            info.append("the nose is rounder than the root (r %.3f)" % r0)
    return dict(tolx=round(tolx, 5), nosek=round(k, 6), noser=round(r0, 5)), "; ".join(info)


def sub_args(event, vals):
    """The arguments of o<sub> call for a cycle that is a subroutine."""
    if event == "thread":
        vals = dict(vals, **thread_cut(vals)[0])
    args = []
    for a in EVENTS[event]["args"]:
        if a.startswith("@"):
            x = float(a[1:])
        elif a.startswith("!"):
            x = 0 if vals[a[1:]] else 1     # choice 0 = on
        elif a.endswith("+2"):
            x = vals[a[:-2]] + 2
        else:
            x = vals[a]
        args.append(x)
    return args

# ----------------------------------------------------------------------
# Turn, Face, Taper and Arc use LinuxCNC's G71/G72 roughing cycles and the
# G70 finishing cycle.  The profile is written as subroutine o100 in the
# generated program.  All X values are diameters (G7); D, I and R of the
# cycles are radius values.  G71/G72 cannot run with cutter compensation,
# so only the G70 finish pass is compensated (G41/G42), which uses the
# nose radius and orientation of the loaded tool from the tool table.

def _n(v):
    return ("%.4f" % float(v)).rstrip("0").rstrip(".")


def _sign(v):
    return -1 if v < 0 else 1


def _arc_centre(p1, p2, r, cw):
    """Centre (u, v) of the short arc from p1 to p2 in the (Z, X) frame;
    G2 (cw) is clockwise there."""
    (u1, v1), (u2, v2) = p1, p2
    du, dv = u2 - u1, v2 - v1
    d = math.hypot(du, dv)
    h = math.sqrt(max(r * r - d * d / 4, 0))
    side = 1 if cw else -1
    return (u1 + u2) / 2 + side * h * dv / d, (v1 + v2) / 2 - side * h * du / d


def _check_cut(v):
    if v["doc"] <= 0:
        raise ValueError("Depth of cut must be larger than 0")
    if v["fin"] < 0:
        raise ValueError("Allowance D cannot be negative")
    if v.get("e") is not None and v["e"] < 0:
        raise ValueError("Allowance E cannot be negative")
    if v["feed"] <= 0 or v["ffeed"] <= 0:
        raise ValueError("Feed must be larger than 0")
    if v["clr"] <= 0:
        raise ValueError("Clearance must be larger than 0")
    _check_spindle(v)


def _check_spindle(v):
    if v.get("css", 0) > 0 and v["rpm"] <= 0:
        raise ValueError("CSS needs a maximum RPM")
    if v["rpm"] < 0:
        raise ValueError("RPM cannot be negative")


def check_sub(event, v):
    """The checks of the cycles that are a subroutine call: the generated
    g-code has none, so bad values are refused here."""
    if event == "drill":
        if v["ze"] >= v["zb"]:
            raise ValueError("Z END must be below Z BEGIN")
        if v["feed"] <= 0:
            raise ValueError("Feed must be larger than 0")
        _check_spindle(v)
    elif event == "groove":
        if v["tw"] <= 0:
            raise ValueError("Tool width must be larger than 0")
        if v["w"] < v["tw"]:
            raise ValueError("Groove is narrower than the tool")
        if v["feed"] <= 0:
            raise ValueError("Feed must be larger than 0")
        _check_spindle(v)
    elif event == "thread":
        if v["pitch"] <= 0:
            raise ValueError("Pitch must be larger than 0")
        if v["rpm"] <= 0:
            raise ValueError("Threading needs an RPM")
        thread_cut(v)


# The boxes that take ANG[a] (as in G7x_editor): event -> the keys
ANG_KEYS = {"taper": ("xe", "ze")}


def taper_ang(key, text, v):
    """The value of X END or Z END of TAPER typed with ANG[a]: the taper
    runs at a degrees to the centre line from BEGIN, towards it (a < 0)
    or away from it (a > 0).  In X END ANG gives the Ø that goes with
    Z END; in Z END the Z (towards the chuck) that goes with X END.
    The box may hold an NGC expression around it.  Raises ValueError."""
    import g7x_editor       # here: it imports this module
    if key == "xe":
        dz = abs(v["ze"] - v["zb"])
        if dz == 0:
            raise ValueError("ANG in X END needs a Z END other than Z BEGIN")

        def ang(a):
            return v["xb"] + 2 * dz * math.tan(math.radians(a))
    else:
        dr = (v["xe"] - v["xb"]) / 2
        if dr == 0:
            raise ValueError("ANG in Z END needs an X END other than X BEGIN")

        def ang(a):
            if a == 0 or (a > 0) != (dr > 0):
                raise ValueError("ANG[%s] %s the centre line, X %s it"
                                 % (_n(a), "never reaches" if a == 0 else
                                    "moves away from" if a > 0 else "moves to",
                                    "moves away from" if dr > 0 else "moves to"))
            return v["zb"] - abs(dr) / math.tan(math.radians(abs(a)))
    return g7x_editor.ngc_value(text, ang)[0]


def tool_check(tool):
    """The only check in a written cycle: it was made for tool T<tool>."""
    return ["o900 if [#5400 NE %d]" % tool,
            "  (abort, This cycle was made for T%d: press GO or LOAD again with the loaded tool)" % tool,
            "o900 endif"]


# Where the nose centre lies from the controlled point, in nose radii, as
# (Z, X), for the orientations that control the middle of the nose on one
# axis (see latheorigin_x/z in src/emc/rs274ngc/interp_queue.cc).
NOSE_CENTRE = {5: (-1, 0), 6: (0, 1), 7: (1, 0), 8: (0, -1)}


def nose_allowance(normals, cut, orientation, r, d, e):
    """D and E for G71/G72 that keep the roughing off the finished contour
    with a tool of orientation 5-8 and nose radius r.  G71/G72 rough with
    the controlled point, without nose radius compensation; these tools
    control the middle of the nose on one axis, so the nose reaches past it.

    normals: the outward normals (Z, X) of the surfaces of the profile;
    cut: the direction of the passes (Z, X).  On a surface with normal n
    the nose reaches r * (1 - c.n) past the controlled point, c being the
    direction of the nose centre.  The surfaces the passes run into are
    moved by E along the passes and by D across them when E is given,
    leaving D*|across| + E*|along|; all other surfaces are offset by D.
    Returns (D, E): the values given, raised where needed; E stays None
    when it is not given."""
    cz, cx = NOSE_CENTRE[orientation]
    need_d, walls = 0.0, []
    for nz, nx in normals:
        req = r * (1 - (cz * nz + cx * nx))
        if req <= 1e-9:
            continue
        along = nz * cut[0] + nx * cut[1]
        across = abs(nz * cut[1] - nx * cut[0])
        if e is not None and along < -0.05:
            walls.append((req, across, -along))
        else:
            need_d = max(need_d, req)
    d2 = max(d, math.ceil(need_d * 1e4 - 1e-6) / 1e4)
    if e is None:
        return d2, None
    need_e = max([(req - d2 * across) / along for req, across, along in walls] + [0.0])
    return d2, max(e, math.ceil(need_e * 1e4 - 1e-6) / 1e4)


def allowance_geometry(event, v):
    """(normals, cut) of the profile of TURN, FACE, TAPER and ARC, for
    nose_allowance.  Raises ValueError on a bad contour."""
    if event == "face":
        xdir, zdir = _sign(v["xe"] - v["xb"]), _sign(v["ze"] - v["zb"])
        normals = [(-zdir, 0)]
        if v["xe"] > 0:
            normals.append((0, -xdir))      # the diameter left standing
        return normals, (0, xdir)
    c = _contour(event, v)
    cut = (0, c["side"]) if v.get("rough", 0) == 1 and event != "turn" else (-1, 0)
    return c["normals"], cut


def _with_nose_allowance(event, v):
    """v with D and E raised by nose_allowance for the tool the program is
    written for (v["_tool"]), so that the start point and everything else
    is worked out from the allowances that are actually used."""
    tool = v.get("_tool")
    if not tool or not 5 <= tool[0] <= 8:
        return v
    normals, cut = allowance_geometry(event, v)
    d2, e2 = nose_allowance(normals, cut, tool[0], tool[1] / 2.0, v["fin"], v.get("e"))
    return dict(v, fin=d2, e=e2)


def _g7x_program(cycle, profile, xs, zs, v, comp, approach, retract, nose_factor=0.0,
                 zsafe=None, xsafe=None, geometry=None):
    """Common part: spindle, approach, roughing, finish, retract.
    approach and retract give the order of the rapid moves to and from
    the start point (xs, zs): "XZ" moves X first, "ZX" Z first.
    zsafe, if given, is the Z of the retract moves instead of zs.
    xsafe, if given, is an X outside the stock: the approach goes there
    instead of xs and ends with a move in X to xs, the retract moves use it
    instead of xs.  geometry: (normals, cut) of the profile, for
    nose_allowance.  v["_tool"], if given, is (orientation, diameter in mm)
    of the tool the program is written for."""
    def f(a):
        return a if isinstance(a, str) else _n(a)
    def moves(order, z=zs, x=xs):
        m = {"X": "G0 X%s" % f(x), "Z": "G0 Z%s" % f(z)}
        return [m[a] for a in order]
    d = _n(v["fin"])
    # G71/G72 rough with the controlled point of the tool, without nose
    # radius compensation, so the allowance must cover the part of the nose
    # that reaches past it.  #5410 is the diameter of the loaded tool,
    # #5413 its orientation.
    #  - Orientations 1-4 control the corner of the nose: on surfaces that
    #    face away from the tip (a wall that dives away from the stock) the
    #    nose reaches up to its diameter past it, so add nose_factor times
    #    the nose radius to D.
    #  - Orientations 5-8 control the middle of the nose on one axis: the
    #    nose reaches past it along the other axis.  nose_allowance raises
    #    D and E for the tool the program is written for.
    # The program is only run with the tool it was written for (the file
    # written by GO/LOAD checks the tool number), so D and E are fixed
    # values here.
    has_e = v.get("e") is not None
    tool = v.get("_tool")
    rough_d = "[%s + %s * #5410 / 2]" % (d, _n(round(nose_factor, 4)))
    rough_e = _n(v["e"]) if has_e else None
    if tool and 5 <= tool[0] <= 8 and geometry:
        d2, e2 = nose_allowance(geometry[0], geometry[1], tool[0], tool[1] / 2.0,
                                v["fin"], v.get("e"))
        rough_d = _n(d2)
        if has_e:
            rough_e = _n(e2)
    rough = "%s Q100 X%s Z%s D%s I%s R%s" % (
        cycle, f(xs), f(zs), rough_d, _n(v["doc"]), _n(v["clr"]))
    if has_e:
        # E: the allowance on the walls the passes run into, D stays
        # the allowance across the passes
        rough += " E%s" % rough_e
    finish = "G70 Q100 X%s Z%s" % (f(xs), f(zs))
    lines = ["o100 sub"] + profile + ["o100 endsub",
             "G18 G21 G90 G40",
             "o<g7x_cycle_begin> call [%s] [%s]" % (_n(v["rpm"]), _n(v["css"])),
             "G7"]
    xr = xs if xsafe is None else xsafe
    lines += moves(approach, x=xr)
    if xsafe is not None:
        lines.append("G0 X%s" % f(xs))
    zr = zs if zsafe is None else zsafe
    lines += ["F%s" % _n(v["feed"]), rough] + moves(retract, zr, xr)
    lines += ["F%s" % _n(v["ffeed"])]
    if comp:
        lines += [comp, finish, "G40"]
    else:
        lines += [finish]
    lines += moves(retract, zr, xr) + ["o<g7x_cycle_end> call [1]"]
    summary = "%s\n%s%s" % (rough, comp + " " if comp else "", finish)
    return lines, summary


def clip_to_stock(stock, x1, z1, x2, z2):
    """A straight taper from (x1, z1) to (x2, z2), Ø, cut off where it
    leaves the stock: a part outside the stock Ø (above it when turning,
    inside it when boring) is air, and running the profile back to the
    stock Ø from there would cut back into the material.  Turning when an
    end lies below the stock Ø, as _contour decides.  Returns the ends,
    in the same order."""
    side = -1 if min(x1, x2) < stock - 1e-6 else 1
    def outside(x):
        return -side * (x - stock) > 1e-6     # above the stock turning, inside it boring
    if x1 == x2 or not (outside(x1) or outside(x2)) or (outside(x1) and outside(x2)):
        return x1, z1, x2, z2
    t = (stock - x1) / (x2 - x1)
    zc = z1 + t * (z2 - z1)
    if outside(x2):
        return x1, z1, stock, zc
    return stock, zc, x2, z2


def _contour(event, v):
    """The contour of TURN, TAPER and ARC, run towards the chuck.
    Returns a dict: stock, x1, z1 (tailstock end), x2, z2 (chuck end),
    arc (radius, 2/3) or None, pts (arc points (z, r)), side (-1 turning,
    +1 boring) and factor (nose allowance, see below)."""
    _check_cut(v)
    if event == "turn":
        stock, x1, z1, x2, z2 = v["xb"], v["xe"], v["zb"], v["xe"], v["ze"]
        arc = None
    else:
        stock, x1, z1, x2, z2 = v["stock"], v["xb"], v["zb"], v["xe"], v["ze"]
        arc = (v["r"], 2 if v["dir"] == 0 else 3) if event == "arc" else None
        if not arc:
            x1, z1, x2, z2 = clip_to_stock(stock, x1, z1, x2, z2)
    if z1 == z2:
        raise ValueError("Z BEGIN and Z END are equal: use FACE")
    if z2 > z1:
        # The cycles always cut towards the chuck, as a right hand turning
        # tool or boring bar does: run the same contour the other way round.
        x1, z1, x2, z2 = x2, z2, x1, z1
        if arc:
            arc = (arc[0], 5 - arc[1])
    pts = []
    if arc:
        if arc[0] <= 0:
            raise ValueError("Radius must be larger than 0")
        if math.hypot((x2 - x1) / 2, z2 - z1) > 2 * arc[0] + 1e-6:
            raise ValueError("Radius too small for BEGIN and END")
        pts = G7xCyclePanel._arc((z1, x1 / 2), (z2, x2 / 2), arc[0], arc[1] == 2)
        radii = [2 * r for _z, r in pts]
    else:
        radii = [x1, x2]
    if min(radii) < -1e-6:
        raise ValueError("The contour crosses the centre line")
    if min(radii) < stock - 1e-6:
        side = -1                      # turning: the contour is below the stock
    elif max(radii) > stock + 1e-6:
        side = 1                       # boring: the contour is outside the stock
    else:
        raise ValueError("The contour does not cut into the stock Ø")
    if arc and -side * (x2 - stock) > 1e-6:
        # its chuck end outside the stock: the shoulder from there back to
        # the stock Ø would cut into the material
        raise ValueError("The arc ends outside the stock Ø: let it end on the stock Ø "
                         "or within it")
    zdir = -1
    # How far must the tip stay off the contour so that the nose does not
    # cut into it?  The nose centre lies at (-zdir, -side) * r from the tip
    # (orientation 2 turning, 3 boring, cutting towards the chuck); on a
    # surface with outward normal n the tip needs r * (1 - a.n) clearance.
    cpts = [(z1, x1 / 2)] + (pts if arc else [(z2, x2 / 2)]) + [(z2, stock / 2)]
    s_n = -side * zdir
    factor = 0.0
    normals = [(0, -side)]             # the lead-in along Z at X BEGIN
    for (za, ra), (zb, rb) in zip(cpts, cpts[1:]):
        L = math.hypot(zb - za, rb - ra)
        if L < 1e-9:
            continue
        nz, nx = s_n * -(rb - ra) / L, s_n * (zb - za) / L
        normals.append((nz, nx))
        factor = max(factor, 1 - (-zdir * nz - side * nx))
    return dict(stock=stock, x1=x1, z1=z1, x2=x2, z2=z2, arc=arc, pts=pts,
                side=side, factor=factor, normals=normals)


def g71_program(event, v):
    """TURN, TAPER and ARC: G71 roughing along Z, G70 finish."""
    v = _with_nose_allowance(event, v)
    c = _contour(event, v)
    stock, x1, z1, x2, z2, arc, side = (c[k] for k in ("stock", "x1", "z1", "x2", "z2", "arc", "side"))
    zdir = -1
    if x2 != stock:
        # The contour ends with a shoulder back up to the stock.  If it
        # arrives there heading straight back to the centre line, the two
        # meet in a cusp that a turning tool cannot reach into.
        if arc:
            cu, cv = _arc_centre((z1, x1 / 2), (z2, x2 / 2), arc[0], arc[1] == 2)
            tz, tx = (x2 / 2 - cv, -(z2 - cu)) if arc[1] == 2 else (-(x2 / 2 - cv), z2 - cu)
        else:
            tz, tx = z2 - z1, (x2 - x1) / 2
        if side * tx / math.hypot(tz, tx) > 0.94:
            raise ValueError("The contour ends heading straight away from the stock: "
                             "the shoulder at Z END cannot be reached")
    clr = v["clr"]
    xsafe = stock - side * 2 * clr     # diameter, outside the stock
    # G71 makes its first pass at the start X: put that one depth of cut
    # into the stock, so it does not start with passes in the air.  The
    # start point lies in front of Z BEGIN, where the part is at X BEGIN or
    # smaller (larger when boring), so it keeps the clearance to X BEGIN.
    if side < 0:
        xs = min(xsafe, max(stock - 2 * v["doc"], x1 + 2 * clr))
    else:
        xs = max(xsafe, min(stock + 2 * v["doc"], x1 - 2 * clr))
    # The lead-in (below) is the clearance plus the nose diameter of the
    # loaded tool (#5410) long: with compensation the nose needs room on it
    # for the corner from the entry move and the corner into the contour.
    zl = "[%s + [%s + #5410]]" % (_n(z1), _n(clr))
    # The start point lies another clearance plus nose diameter beyond the
    # lead-in: G70 enters the compensation with the move from the start
    # point to the lead-in, and LinuxCNC refuses an entry move that is not
    # longer than the nose radius.
    zs = "[%s + [%s + 2 * #5410]]" % (_n(z1), _n(2 * clr))
    # The profile starts at BEGIN and ends with a shoulder up to the stock
    # at Z END.  G71 approaches BEGIN from the start point in front of it,
    # so the part in front of Z BEGIN must already be at X BEGIN or
    # smaller (the end face, or a diameter turned before): G71 roughs
    # without nose radius compensation, and a turning tool cannot cut a
    # wall that faces the chuck.
    # A lead-in along Z at X BEGIN, in front of Z BEGIN, makes the G70 finish
    # pass arrive along the surface in front, so with compensation the nose
    # follows the whole contour, also an arc that starts at right angles.
    profile = ["G1 X%s Z%s" % (_n(x1), zl)]
    if arc or x2 != x1:
        # (a straight turn continues along the lead-in: G7x refuses two
        # segments on one line)
        profile.append("G1 Z%s" % _n(z1))
    if arc:
        profile.append("G%d X%s Z%s R%s" % (arc[1], _n(x2), _n(z2), _n(arc[0])))
    else:
        profile.append("G1 X%s Z%s" % (_n(x2), _n(z2)))
    if x2 != stock:
        profile.append("G1 X%s" % _n(stock))
    # the tool is on the stock side of the path: in the G18 (Z, X) frame
    # that is the right of a path towards the chuck (G42) when turning,
    # the left (G41) when boring
    comp = ""
    if v.get("comp", 1) == 0:
        comp = "G42" if side < 0 else "G41"
    # turning: X out first; boring: Z first into the hole, X first out of it
    return _g7x_program("G71", profile, xs, zs, v, comp,
                        approach="XZ" if side < 0 else "ZX", retract="XZ", xsafe=xsafe,
                        nose_factor=c["factor"], geometry=(c["normals"], (-1, 0)))


def g72_contour_program(event, v):
    """TAPER and ARC: G72 roughing along X, G70 finish.

    G72 cuts passes along X, from outside the stock towards the contour,
    and steps them in Z from the tailstock side towards the chuck.  So the
    finished surface must face the tailstock: from the chuck end of the
    contour (larger Ø when turning, smaller when boring) its Ø must run
    steadily to the tailstock end.  Beyond the chuck end the stock is left
    standing (a shoulder at the chuck end Z), and on the tailstock side the
    part must be at the Ø of that end or smaller (larger for a bore)."""
    v = _with_nose_allowance(event, v)
    c = _contour(event, v)
    stock, x1, z1, x2, z2, arc, side = (c[k] for k in ("stock", "x1", "z1", "x2", "z2", "arc", "side"))
    radii = [2 * r for _z, r in c["pts"]] if arc else [x1, x2]
    # from the chuck end (x2) to the tailstock end (x1): towards the axis
    # when turning, away from it when boring, never back
    steps = [b - a for a, b in zip(radii[::-1], radii[::-1][1:])]
    if side * (x1 - x2) <= 1e-6 or any(side * d < -1e-6 for d in steps):
        raise ValueError("G72 needs the contour to face the tailstock: "
                         "a %s Ø at the chuck end, the Ø changing steadily "
                         "towards the other end.  Use G71"
                         % ("larger" if side < 0 else "smaller"))
    clr = v["clr"]
    zmax = max([z1, z2] + [z for z, _r in c["pts"]])
    # outside the stock in X: the lead-in, the start point further out
    sgn = "+" if side < 0 else "-"
    xl = "[%s %s 2 * [%s + #5410]]" % (_n(stock), sgn, _n(clr))
    # The start point lies another clearance plus nose diameter beyond the
    # lead-in: G70 enters the compensation with the move from the start
    # point to the lead-in, and LinuxCNC refuses an entry move that is not
    # longer than the nose radius.
    xs = "[%s %s 2 * [%s + 2 * #5410]]" % (_n(stock), sgn, _n(2 * clr))
    # G72 makes its first pass at the start Z: one depth of cut below the
    # top of the material (the tailstock end of the contour), but not
    # deeper than the finish allowance above Z END
    zs = zmax - max(0.0, min(v["doc"], zmax - z2 - v["fin"]))
    # The profile: in along the shoulder at the chuck end Z, the contour
    # from the chuck end to the tailstock end, and out along the part in
    # front of it (room for the compensated exit)
    profile = ["G1 X%s Z%s" % (xl, _n(z2)), "G1 X%s" % _n(x2)]
    if arc:
        profile.append("G%d X%s Z%s R%s" % (5 - arc[1], _n(x1), _n(z1), _n(arc[0])))
    else:
        profile.append("G1 X%s Z%s" % (_n(x1), _n(z1)))
    if x1 > 0:
        profile.append("G1 Z[%s + [%s + #5410]]" % (_n(z1), _n(clr)))
    # in along the shoulder (towards the axis when turning) the tool is on
    # the tailstock side of the path, its left (G41) in the G18 frame
    comp = ""
    if v.get("comp", 1) == 0:
        comp = "G41" if side < 0 else "G42"
    return _g7x_program("G72", profile, xs, zs, v, comp, approach="XZ", retract="XZ",
                        nose_factor=c["factor"], zsafe=zmax + clr,
                        geometry=(c["normals"], (0, side)))


def g72_program(v):
    """FACE: G72 roughing along X, G70 finish."""
    v = _with_nose_allowance("face", v)
    _check_cut(v)
    xb, zb, xe, ze = v["xb"], v["zb"], v["xe"], v["ze"]
    if xb == xe:
        raise ValueError("X BEGIN and X END are equal: nothing to face")
    if zb == ze:
        raise ValueError("Z BEGIN and Z END are equal: nothing to face")
    if min(xb, xe) < 0:
        raise ValueError("X cannot be below the centre line")
    xdir = _sign(xe - xb)
    zdir = _sign(ze - zb)
    clr = v["clr"]
    # G72 removes the material between its start point and the profile,
    # in passes along X that step from the start Z towards the profile.
    # The profile is the finished face at Z END, from outside the stock
    # (a lead-in of the clearance plus the nose diameter #5410, room for
    # the compensated entry) to X END; above X 0 it ends with a shoulder
    # back up to the stock face at Z BEGIN.  The start point lies outside
    # the stock Ø and in front of the stock face.
    sgn = "+" if xdir < 0 else "-"
    xl = "[%s %s 2 * [%s + #5410]]" % (_n(xb), sgn, _n(clr))
    # The start point lies another clearance plus nose diameter beyond the
    # lead-in: G70 enters the compensation with the move from the start
    # point to the lead-in, and LinuxCNC refuses an entry move that is not
    # longer than the nose radius.
    xs = "[%s %s 2 * [%s + 2 * #5410]]" % (_n(xb), sgn, _n(2 * clr))
    # G72 makes its first pass at the start Z: put that one depth of cut
    # into the stock, so it does not start with passes in the air.  The
    # start point lies outside the stock Ø, so the rapid there is clear.
    # (but not deeper than the finish allowance above Z END)
    zs = zb + zdir * max(0.0, min(v["doc"], abs(zb - ze) - v["fin"]))
    profile = ["G1 X%s Z%s" % (xl, _n(ze)),
               "G1 X%s" % _n(xe)]
    if xe > 0:
        profile.append("G1 Z%s" % _n(zb))
    # the finished face lies beyond Z END, the tool on the Z BEGIN side
    comp = ""
    if v.get("comp", 1) == 0:
        comp = "G41" if xdir == zdir else "G42"
    # the cycles end on the face: Z away from it first
    return _g7x_program("G72", profile, xs, zs, v, comp, approach="XZ", retract="ZX",
                        zsafe=zb - zdir * clr, geometry=allowance_geometry("face", v))


# Each event: title, subroutine, help text, fields, argument order.
# A field is (key, prompt, kind, default) or (key, prompt, [choices], default).
EVENTS = {
    "goto": dict(
        title="GO TO", sub="g7x_cycle_goto",
        help="Move the tool to an absolute position.\n"
             "Feed 0 = rapid.",
        fields=[
            ("x", "X  Ø", XPOS, 50.0),
            ("z", "Z", ZPOS, 5.0),
            ("order", "Order", ["X then Z", "Z then X", "Together"], 0),
            ("feed", "Feed mm/min (0 = rapid)", NUM, 0.0),
        ],
        args=["x", "z", "order", "feed"]),
    "turn": dict(
        title="TURN", gen="g71",
        help="Straight turn or bore: G71 roughing, G70 finish pass.\n"
             "X BEGIN is the stock Ø, X END the finished Ø.\n"
             "X END > X BEGIN makes it a bore.  The cycle cuts towards the chuck.\n"
             "D is left across the passes (on Ø with G71, on faces with G72),\n"
             "E on the walls the passes run into; empty E leaves D there too.\n"
             "Nose radius comp (finish pass) uses R and Q of the loaded tool.",
        fields=[
            ("xb", "X BEGIN  Ø stock", XPOS, 40.0),
            ("zb", "Z BEGIN", ZPOS, 0.0),
            ("xe", "X END  Ø finished", XPOS, 30.0),
            ("ze", "Z END", ZPOS, -25.0),
            ("doc", "Depth of cut / side", NUM, 1.0),
            ("fin", "Allowance D  across the passes", NUM, 0.2),
            ("e", "Allowance E  on walls (empty = D)", OPT, None),
            ("feed", "Rough feed mm/rev", NUM, 0.2),
            ("ffeed", "Finish feed mm/rev", NUM, 0.08),
            ("rpm", "RPM (max RPM with CSS)", NUM, 800.0),
            ("css", "CSS m/min (0 = off)", NUM, 0.0),
            ("comp", "Nose radius comp", ["On (tool table R, Q)", "Off"], 0),
            ("clr", "Clearance / side", NUM, 1.0),
        ]),
    "face": dict(
        title="FACE", gen="g72",
        help="Face from X BEGIN towards X END, from Z BEGIN down to Z END:\n"
             "G72 roughing, G70 finish pass.\n"
             "X BEGIN is the stock Ø, X END is usually 0.\n"
             "D is left across the passes (on Ø with G71, on faces with G72),\n"
             "E on the walls the passes run into; empty E leaves D there too.\n"
             "Nose radius comp (finish pass) uses R and Q of the loaded tool.\n"
             "SET Z0 in the bar below makes Z0 of the work offset where the\n"
             "tool is now (after the facing, or touch the face first).",
        fields=[
            ("xb", "X BEGIN  Ø", XPOS, 42.0),
            ("zb", "Z BEGIN  stock face", ZPOS, 1.0),
            ("xe", "X END  Ø", XPOS, 0.0),
            ("ze", "Z END  finished face", ZPOS, 0.0),
            ("doc", "Depth of cut", NUM, 0.5),
            ("fin", "Allowance D  across the passes", NUM, 0.1),
            ("e", "Allowance E  on walls (empty = D)", OPT, None),
            ("feed", "Rough feed mm/rev", NUM, 0.15),
            ("ffeed", "Finish feed mm/rev", NUM, 0.08),
            ("rpm", "RPM (max RPM with CSS)", NUM, 1500.0),
            ("css", "CSS m/min (0 = off)", NUM, 0.0),
            ("comp", "Nose radius comp", ["On (tool table R, Q)", "Off"], 0),
            ("clr", "Clearance", NUM, 1.0),
        ]),
    "taper": dict(
        title="TAPER", gen="g71",
        help="Taper or chamfer from BEGIN to END, cut down from the stock Ø:\n"
             "G71 (along Z) or G72 (along X) roughing, G70 finish pass.\n"
             "A contour outside the stock Ø makes it a bore.  The cycle cuts towards\n"
             "the chuck: on the tailstock side of the contour the part must be at\n"
             "the Ø of that end or smaller (larger for a bore).\n"
             "X END or Z END can be ANG[a]: a degrees to the centre line from BEGIN,\n"
             "towards it (a < 0) or away (a > 0); in Z END towards the chuck.\n"
             "A taper that leaves the stock Ø ends there.\n"
             "D is left across the passes (on Ø with G71, on faces with G72),\n"
             "E on the walls the passes run into; empty E leaves D there too.\n"
             "Nose radius comp (finish pass) uses R and Q of the loaded tool.",
        fields=[
            ("stock", "Stock  Ø", XPOS, 40.0),
            ("xb", "X BEGIN  Ø", XPOS, 30.0),
            ("zb", "Z BEGIN", ZPOS, 0.0),
            ("xe", "X END  Ø", XPOS, 40.0),
            ("ze", "Z END", ZPOS, -10.0),
            ("doc", "Depth of cut / side", NUM, 1.0),
            ("fin", "Allowance D  across the passes", NUM, 0.2),
            ("e", "Allowance E  on walls (empty = D)", OPT, None),
            ("feed", "Rough feed mm/rev", NUM, 0.2),
            ("ffeed", "Finish feed mm/rev", NUM, 0.08),
            ("rpm", "RPM (max RPM with CSS)", NUM, 800.0),
            ("css", "CSS m/min (0 = off)", NUM, 0.0),
            ("rough", "Roughing", ["G71 (passes along Z)", "G72 (passes along X)"], 0),
            ("comp", "Nose radius comp", ["On (tool table R, Q)", "Off"], 0),
            ("clr", "Clearance / side", NUM, 1.0),
        ]),
    "arc": dict(
        title="ARC", gen="g71",
        help="Radius from BEGIN to END, cut down from the stock Ø: G71 (along Z)\n"
             "or G72 (along X) roughing, G70 finish pass.  Check the direction in the sketch.\n"
             "The cycle cuts towards the chuck: on the tailstock side of the contour\n"
             "the part must be at the Ø of that end or smaller (larger for a bore).\n"
             "D is left across the passes (on Ø with G71, on faces with G72),\n"
             "E on the walls the passes run into; empty E leaves D there too.\n"
             "Nose radius comp (finish pass) uses R and Q of the loaded tool.",
        fields=[
            ("stock", "Stock  Ø", XPOS, 40.0),
            ("xb", "X BEGIN  Ø", XPOS, 30.0),
            ("zb", "Z BEGIN", ZPOS, 0.0),
            ("xe", "X END  Ø", XPOS, 40.0),
            ("ze", "Z END", ZPOS, -5.0),
            ("r", "Radius", NUM, 5.0),
            # labels are set in G7xCyclePanel.__init__, they depend on the tool side
            ("dir", "Direction", ["G2", "G3"], 1),
            ("doc", "Depth of cut / side", NUM, 1.0),
            ("fin", "Allowance D  across the passes", NUM, 0.2),
            ("e", "Allowance E  on walls (empty = D)", OPT, None),
            ("feed", "Rough feed mm/rev", NUM, 0.2),
            ("ffeed", "Finish feed mm/rev", NUM, 0.08),
            ("rpm", "RPM (max RPM with CSS)", NUM, 800.0),
            ("css", "CSS m/min (0 = off)", NUM, 0.0),
            ("rough", "Roughing", ["G71 (passes along Z)", "G72 (passes along X)"], 0),
            ("comp", "Nose radius comp", ["On (tool table R, Q)", "Off"], 0),
            ("clr", "Clearance / side", NUM, 1.0),
        ]),
    "thread": dict(
        title="THREAD", sub="g7x_cycle_thread",
        help="G76 thread.  Pick or type a size to fill in Ø, pitch, depth and angle,\n"
             "or leave it empty and enter them yourself.  Ø is the major Ø (external)\n"
             "or the bore Ø (internal).  Depth 0 = 0.6134 / 0.5413 x pitch (ext / int),\n"
             "for the standard root radius: the cycle corrects it for the nose radius\n"
             "(tool table) and cuts to the middle of the pitch Ø tolerance (ISO 965).\n"
             "First cut 0 = depth / 5.  The cycle starts a clearance before Z BEGIN.",
        fields=[
            ("type", "Thread", ["External", "Internal"], 0),
            ("size", "Size (M24, G1/2, 1/4-20 UNC)", THREAD, "M20x1.5"),
            ("d", "Ø", XPOS, 20.0),
            ("zb", "Z BEGIN", ZPOS, 0.0),
            ("ze", "Z END", ZPOS, -20.0),
            ("pitch", "Pitch", NUM, 1.5),
            ("tol", "Tolerance (external / internal)", TOL_CHOICES, 0),
            ("depth", "Thread depth / side (0 = auto)", NUM, 0.9201),
            ("first", "First cut / side (0 = auto)", NUM, 0.0),
            ("spring", "Spring passes", NUM, 1.0),
            ("rpm", "RPM", NUM, 400.0),
            ("clr", "Clearance / side", NUM, 1.0),
            ("angle", "Compound angle °", NUM, 29.5),
            ("degr", "Depth degression", NUM, 1.5),
        ],
        args=["d", "zb", "ze", "pitch", "depth", "first", "spring", "type",
              "rpm", "clr", "angle", "degr", "tolx", "nosek", "noser"]),
    "drill": dict(
        title="DRILL", sub="g7x_cycle_drill",
        help="Drill on the centre line.  Peck 0 = drill in one go.\n"
             "With a tool of orientation 7 loaded, TOUCH Z0 in the bar below\n"
             "sets its Z offset so that the tip is at Z0 where it is now\n"
             "(touch the face with it first).",
        fields=[
            ("zb", "Z BEGIN  face", ZPOS, 0.0),
            ("ze", "Z END  depth", ZPOS, -20.0),
            ("peck", "Peck depth (0 = none)", NUM, 5.0),
            ("mode", "Peck", ["Full retract", "Chip break"], 0),
            ("feed", "Feed mm/rev", NUM, 0.1),
            ("rpm", "RPM", NUM, 600.0),
            ("clr", "Clearance", NUM, 2.0),
        ],
        args=["zb", "ze", "peck", "feed", "rpm", "clr", "mode"]),
    "groove": dict(
        title="GROOVE", sub="g7x_cycle_groove",
        help="Plunge a groove WIDTH wide, from Z towards the chuck.\n"
             "The tool is touched off on its face-side edge, or in the middle\n"
             "of its width with orientation 6 or 8.\n"
             "X END > X BEGIN makes it an internal groove.",
        fields=[
            ("xb", "X BEGIN  Ø stock", XPOS, 40.0),
            ("xe", "X END  Ø bottom", XPOS, 34.0),
            ("z", "Z  face-side edge", ZPOS, -10.0),
            ("w", "Groove width", NUM, 5.0),
            ("tw", "Tool width", NUM, 3.0),
            ("peck", "Peck / side (0 = none)", NUM, 1.0),
            ("feed", "Feed mm/rev", NUM, 0.05),
            ("rpm", "RPM (max RPM with CSS)", NUM, 600.0),
            ("css", "CSS m/min (0 = off)", NUM, 0.0),
            ("clr", "Clearance / side", NUM, 1.0),
        ],
        args=["xb", "xe", "z", "w", "tw", "peck", "feed", "rpm", "css", "clr"]),
}
ORDER = ["goto", "turn", "face", "taper", "arc", "thread", "drill", "groove"]

CSS = b"""
#g7x_cycle { background-color: #202020; }
#g7x_cycle label { color: #e0e0e0; font-size: 13pt; }
#g7x_cycle button { background-image: none; background-color: #3a3a3a; border-color: #555555; }
#g7x_cycle button label { color: #e0e0e0; }
#g7x_cycle button:checked { background-color: #2e6b2e; }
#g7x_cycle button:checked label { color: white; }
#g7x_cycle button:disabled label { color: #707070; }
#g7x_cycle combobox cellview { color: #e0e0e0; font-size: 13pt; }
#g7x_cycle .prompt { font-size: 13pt; }
#g7x_cycle .title { font-size: 20pt; font-weight: bold; color: #7fdf7f; }
#g7x_cycle .help { font-size: 11pt; color: #b0b0b0; }
#g7x_cycle .dro { font-family: monospace; font-size: 22pt; font-weight: bold; color: #7fdf7f; }
#g7x_cycle .status { font-size: 12pt; color: #ffcf40; }
#g7x_cycle .gcode { font-family: monospace; font-size: 10pt; color: #9fc5ff; }
#g7x_cycle entry { font-size: 14pt; font-family: monospace; }
#g7x_cycle button.event { min-height: 44px; }
#g7x_cycle button.event label { font-size: 13pt; font-weight: bold; }
#g7x_cycle .teach { font-size: 11pt; }
"""


if gcode is not None:
    class _PathCanon(ArcsToSegmentsMixin, StatMixin):
        """Collects the feed moves of a program, as gcode.parse runs it
        through the interpreter, with the tool table of the machine (the
        nose radius compensation of G70 included).  Rapids are left out.
        The interpreter reports in inches, X as a radius, in work
        coordinates: no offsets and no rotation are applied."""
        rotation_xy = 0.0
        rotation_cos = 1.0
        rotation_sin = 0.0
        g68_active = 0
        g5x_offset_x = g5x_offset_y = g5x_offset_z = 0.0
        g5x_offset_a = g5x_offset_b = g5x_offset_c = 0.0
        g5x_offset_u = g5x_offset_v = g5x_offset_w = 0.0
        g92_offset_x = g92_offset_y = g92_offset_z = 0.0
        g92_offset_a = g92_offset_b = g92_offset_c = 0.0
        g92_offset_u = g92_offset_v = g92_offset_w = 0.0

        def __init__(self, stat, parameter_file):
            StatMixin.__init__(self, stat, 0)
            self.parameter_file = parameter_file
            self.lo = (0.0,) * 9
            self.plane = 1
            self.feeds = []
            self.messages = []

        def next_line(self, state):
            self.state = state

        def set_plane(self, plane):
            self.plane = plane

        def comment(self, text):
            pass

        def message(self, text):
            self.messages.append(text)

        def check_abort(self):
            return False

        def straight_traverse(self, *args):
            self.lo = args

        def straight_feed(self, *args):
            self.feeds.append((self.lo, args))
            self.lo = args

        def straight_arcsegments(self, segs):
            for seg in segs:
                self.straight_feed(*seg)

        def __getattr__(self, name):
            # every other canon call (spindle, feed rate, offsets, ...)
            if name.startswith("_"):
                raise AttributeError(name)
            return lambda *args, **kw: None



# Load bars: (HAL pin, name, full scale, unit, green up to, yellow up to),
# the pins and scales of the Axis_load (axis_load2.glade) and Spindle_load
# (spindle_load.glade) panels, which the user tabs cover.
LOADS = [
    ("axis_load2.load_x", "X", 6.0, "A", 0.70, 0.85),
    ("axis_load2.load_z", "Z", 6.0, "A", 0.70, 0.85),
    ("spindle_load.spindle_current", "S", 100.0, "%", 0.80, 0.90),
]


class LoadBar(Gtk.DrawingArea):
    """A horizontal bar with the value in it: green, yellow above the first
    border, red above the second, as the HAL_HBar of the load panels."""

    def __init__(self, name, full, unit, green, yellow):
        Gtk.DrawingArea.__init__(self)
        self.name, self.full, self.unit = name, full, unit
        self.green, self.yellow = green, yellow
        self.value = None
        self.set_size_request(120, 24)
        self.connect("draw", self._draw)

    def set_value(self, value):
        if value is not None:
            value = round(value, 1)
        if value != self.value:
            self.value = value
            self.queue_draw()

    def _draw(self, widget, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        cr.set_source_rgb(0.5, 0.5, 0.5)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        if self.value is None:
            text = "%s  -" % self.name
        else:
            frac = max(0.0, min(abs(self.value) / self.full, 1.0))
            if frac > self.yellow:
                cr.set_source_rgb(1.0, 0.0, 0.0)
            elif frac > self.green:
                cr.set_source_rgb(1.0, 1.0, 0.0)
            else:
                cr.set_source_rgb(0.2, 0.7, 0.2)
            cr.rectangle(0, 0, w * frac, h)
            cr.fill()
            text = "%s  %.1f %s" % (self.name, self.value, self.unit)
        cr.set_source_rgb(0.0, 0.0, 0.0)
        cr.select_font_face("monospace", 0, 1)
        cr.set_font_size(h * 0.6)
        ext = cr.text_extents(text)
        cr.move_to(6, (h - ext.height) / 2 - ext.y_bearing)
        cr.show_text(text)
        return False

class G7xCyclePanel:
    def __init__(self, halcomp, builder, useropts):
        self.builder = builder
        self.stat = linuxcnc.stat()
        self.cmd = linuxcnc.command()
        self.values = self._load()
        self.event = self.values.pop("_event", "turn")
        if self.event not in EVENTS:
            self.event = "turn"
        self.widgets = {}       # key -> entry / combo of the current event
        self.pos = (0.0, 0.0)   # current X diameter, Z in work coordinates
        self._frozen_view = None  # sketch extents kept while a cycle runs
        self._path = []         # feed moves of the cycle, ((z, r), (z, r)) in mm
        self._path_err = None   # what the interpreter said about the cycle
        self._path_job = None   # pending update of the path
        self.pending = None     # (program, time loaded, title) waiting to start
        self.switching = False  # going through MANUAL on the way to AUTO
        self.stops = 0          # STOP presses, to cancel a scheduled load
        # a cycle of GO, or a STOP: back to MANUAL once the interpreter is
        # idle, so the user can jog.  (time started, seen it running,
        # title of the cycle or None after STOP)
        self.to_manual = None
        # gmoccapy polls the status every [DISPLAY]CYCLE_TIME; give it a few
        # polls to see the new program and plot it before the cycle starts
        self.load_delay = max(0.5, 3 * self._display_cycle_time())
        # gmoccapy leaves the user tabs when the mode changes to AUTO; while
        # this pin is set it shows them again (gmoccapy_user.py): GO keeps
        # this panel in view, LOAD shows the normal interface
        self.keep_user_tab = halcomp.newpin("keep-user-tab", hal.Type.BOOL, hal.Dir.OUT)
        self._keep_job = None
        # LOAD / GO / STOP are buttons in gmoccapy's bottom button bar
        # (gmoccapy_user.py), so the hardware buttons below the screen work
        # for them: it pulses these pins, and greys LOAD and GO out while
        # ready is false
        self.ready = halcomp.newpin("ready", hal.Type.BOOL, hal.Dir.OUT)
        # TOUCH Z0 of DRILL, in the bar too: shown while touch-z-ok is true
        # (DRILL, a tool of orientation 7 loaded, the machine ready)
        self.touch_z_ok = halcomp.newpin("touch-z-ok", hal.Type.BOOL, hal.Dir.OUT)
        # the same button is SET Z0 of FACE: the bar shows that label while
        # set-z0 is true
        self.set_z0 = halcomp.newpin("set-z0", hal.Type.BOOL, hal.Dir.OUT)
        self.touch_armed = None    # time of the first press of TOUCH Z0
        for name, handler in (("load", self._on_load), ("go", self._on_go),
                              ("stop", self._on_stop), ("touch-z", self._on_touch_z)):
            pin = halcomp.newpin(name, hal.Type.BOOL, hal.Dir.IN)
            hal_glib.GPin(pin).connect("value_changed", self._on_cmd_pin, handler)

        # Follow the machine's tool side, like gmoccapy's lathe preview:
        # front tool (view y): X+ down, back tool (view y2): X+ up; Z+ right.
        self.back_tool = self._back_tool_lathe()
        cw, ccw = "CW on screen", "CCW on screen"
        if not self.back_tool:
            # seen from -Y, so a G2 arc turns counter-clockwise on screen
            cw, ccw = ccw, cw
        for i, f in enumerate(EVENTS["arc"]["fields"]):
            if f[0] == "dir":
                EVENTS["arc"]["fields"][i] = (f[0], f[1], ["G2 (%s)" % cw, "G3 (%s)" % ccw], f[3])

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        root = builder.get_object("g7x_cycle_root")
        root.set_name("g7x_cycle")
        self._build(root)
        self._select(self.event)
        root.show_all()
        GLib.timeout_add(100, self._poll)

    @staticmethod
    def _back_tool_lathe():
        """[DISPLAY]BACK_TOOL_LATHE from the INI file, as gmoccapy reads it."""
        path = os.environ.get("INI_FILE_NAME")
        if not path:
            return False
        try:
            value = linuxcnc.ini(path).find("DISPLAY", "BACK_TOOL_LATHE")
        except Exception:
            return False
        return str(value).strip().lower() in ("1", "true", "yes", "on")

    @staticmethod
    def _display_cycle_time():
        """[DISPLAY]CYCLE_TIME in seconds (it may be given in ms)."""
        try:
            t = float(linuxcnc.ini(os.environ["INI_FILE_NAME"]).find("DISPLAY", "CYCLE_TIME"))
        except Exception:
            return 0.1
        return t / 1000.0 if t > 1 else t

    # ------------------------------------------------------------------
    # persistence
    def _load(self):
        values = {k: {f[0]: f[3] for f in e["fields"]} for k, e in EVENTS.items()}
        try:
            with open(STORE) as f:
                saved = json.load(f)
            for ev, d in saved.items():
                if ev in values:
                    for k, v in d.items():
                        if k in values[ev]:
                            values[ev][k] = v
            if saved.get("_event") in EVENTS:
                values["_event"] = saved["_event"]
        except (OSError, ValueError, AttributeError):
            pass
        return values

    def _save(self):
        try:
            with open(STORE, "w") as f:
                json.dump(dict(self.values, _event=self.event), f, indent=1)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # layout
    def _label(self, text, cls=None, xalign=0.0):
        lbl = Gtk.Label(label=text)
        lbl.set_xalign(xalign)
        if cls:
            lbl.get_style_context().add_class(cls)
        return lbl

    def _build(self, root):
        root.set_spacing(6)
        root.set_border_width(6)

        # event selector, like soft keys
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, homogeneous=True)
        self.event_buttons = {}
        group = None
        for ev in ORDER:
            b = Gtk.RadioButton.new_with_label_from_widget(group, EVENTS[ev]["title"])
            b.set_mode(False)
            b.get_style_context().add_class("event")
            b.connect("toggled", self._on_event_toggled, ev)
            group = group or b
            self.event_buttons[ev] = b
            bar.pack_start(b, True, True, 0)
        root.pack_start(bar, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        root.pack_start(body, True, True, 0)

        # left: prompts only, so the longest event (Arc) still fits on a
        # 1280x853 screen; everything else goes in the right column
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.grid = Gtk.Grid(column_spacing=8, row_spacing=3)
        left.pack_start(self.grid, False, False, 0)
        body.pack_start(left, False, False, 0)

        # right: title, DRO, sketch, help, status and the buttons
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        body.pack_start(right, True, True, 0)

        self.title = self._label("", "title")
        right.pack_start(self.title, False, False, 0)

        dro = Gtk.Grid(column_spacing=16)
        self.dro_x = self._label("", "dro")
        self.dro_z = self._label("", "dro")
        self.dro_info = self._label("", "help")
        dro.attach(self.dro_x, 0, 0, 1, 1)
        dro.attach(self.dro_z, 1, 0, 1, 1)
        dro.attach(self.dro_info, 0, 1, 2, 1)
        right.pack_start(dro, False, False, 0)

        # drive loads, from the pins the Axis_load and Spindle_load panels show
        loads = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.load_bars = []
        for spec in LOADS:
            bar = LoadBar(*spec[1:])
            self.load_bars.append((spec[0], bar))
            loads.pack_start(bar, True, True, 0)
        right.pack_start(loads, False, False, 0)

        self.sketch = Gtk.DrawingArea()
        self.sketch.set_size_request(360, 220)
        self.sketch.connect("draw", self._on_draw)
        right.pack_start(self.sketch, True, True, 0)

        self.help = self._label("", "help")
        self.help.set_line_wrap(True)
        right.pack_start(self.help, False, False, 0)

        self.gcode = self._label("", "gcode")
        self.gcode.set_line_wrap(True)
        self.gcode.set_max_width_chars(50)
        self.gcode.set_xalign(0.0)
        self.gcode.set_selectable(True)
        right.pack_start(self.gcode, False, False, 0)

        # bottom of the right column: status; LOAD / GO / STOP are in
        # gmoccapy's button bar
        self.status = self._label("", "status")
        self.status.set_line_wrap(True)
        right.pack_start(self.status, False, False, 0)

    def _on_event_toggled(self, button, ev):
        if button.get_active() and ev != self.event:
            self._select(ev)
            self._save()

    def _select(self, ev):
        self.event = ev
        self.touch_armed = None     # a first press of TOUCH / SET Z0 is for one event
        if not self.event_buttons[ev].get_active():
            self.event_buttons[ev].set_active(True)
        spec = EVENTS[ev]
        self.title.set_text(spec["title"])
        self.help.set_text(spec["help"])
        for child in self.grid.get_children():
            self.grid.remove(child)
        self.widgets = {}
        vals = self.values[ev]
        for row, (key, prompt, kind, _default) in enumerate(spec["fields"]):
            self.grid.attach(self._label(prompt, "prompt"), 0, row, 1, 1)
            if isinstance(kind, list):
                w = Gtk.ComboBoxText()
                for c in kind:
                    w.append_text(c)
                w.set_active(int(vals[key]))
                w.connect("changed", self._on_changed)
            elif kind == THREAD:
                w = Gtk.ComboBoxText.new_with_entry()
                for c in thread_list():
                    w.append_text(c)
                w.set_wrap_width(4)
                w.get_child().set_width_chars(10)
                w.get_child().set_text(str(vals[key]))
                w.connect("changed", self._on_thread_size)
            else:
                w = Gtk.Entry()
                w.set_width_chars(10)
                w.set_alignment(1.0)
                w.set_text(self._fmt(vals[key]))
                w.connect("changed", self._on_changed)
                w.connect("activate", self._on_activate)
                if key in ("fin", "e"):
                    w.connect("focus-out-event", self._on_allowance_left)
                if kind in (XPOS, ZPOS):
                    t = Gtk.Button(label="◀ " + kind.upper())
                    t.get_style_context().add_class("teach")
                    t.set_tooltip_text("Take the current %s position" % kind.upper())
                    t.connect("clicked", self._on_teach, w, kind)
                    self.grid.attach(t, 2, row, 1, 1)
            self.grid.attach(w, 1, row, 1, 1)
            self.widgets[key] = w
        if ev == "thread":
            # internal and external use a different Ø and depth
            self.widgets["type"].connect("changed", self._on_thread_size)
        self.grid.show_all()
        self._path = []
        self._on_changed()
        self._fix_allowance()

    def _on_thread_size(self, *args):
        """Fill in the thread prompts from the size designation."""
        spec, err = thread_spec(self.widgets["size"].get_child().get_text())
        if spec:
            v = thread_values(spec, self.widgets["type"].get_active() == 1)
            for key in ("d", "depth", "angle"):
                self.widgets[key].set_text(self._fmt(round(v[key], 4)))
            # inch pitches (25.4 / TPI) need more decimals for an exact lead
            self.widgets["pitch"].set_text(("%.6f" % v["pitch"]).rstrip("0").rstrip("."))
        self._on_changed()
        if err:
            self.status.set_text(err)

    @staticmethod
    def _fmt(v):
        if v is None:
            return ""
        if isinstance(v, str):
            return v        # a box typed with ANG
        return ("%.6f" % float(v)).rstrip("0").rstrip(".")

    # ------------------------------------------------------------------
    # values
    def _read(self):
        """Read all prompts of the current event. Returns (dict, error).
        self.typed gets the boxes typed with ANG, as typed."""
        vals = {}
        self.typed = {}
        prompts = {}
        for key, prompt, kind, _d in EVENTS[self.event]["fields"]:
            prompts[key] = prompt.strip()
            w = self.widgets[key]
            if isinstance(kind, list):
                vals[key] = w.get_active()
            elif kind == THREAD:
                vals[key] = w.get_child().get_text().strip()
            elif kind == OPT and not w.get_text().strip():
                vals[key] = None
            else:
                text = w.get_text().strip().replace(",", ".")
                if key in ANG_KEYS.get(self.event, ()) and "ANG" in text.upper():
                    self.typed[key] = w.get_text().strip()
                    continue        # worked out when the other boxes are known
                try:
                    vals[key] = float(text)
                except ValueError:
                    return vals, "%s: '%s' is not a number" % (prompt.strip(), text)
        if len(self.typed) > 1:
            return vals, "ANG in %s: give the other one" % " and in ".join(
                prompts[k] for k in self.typed)
        for key, text in self.typed.items():
            try:
                vals[key] = taper_ang(key, text, vals)
            except ValueError as e:
                return vals, "%s: %s" % (prompts[key], e)
        if "size" in vals:
            # an unknown size would leave the prompts of the previous size
            _spec, err = thread_spec(vals["size"])
            if err:
                return vals, err
        return vals, None

    def _on_changed(self, *args):
        if args and isinstance(args[0], Gtk.ComboBox) and args[0] is self.widgets.get("rough"):
            # G71 or G72 changes which allowance must cover the nose
            GLib.idle_add(lambda: self._fix_allowance() and False)
        vals, err = self._read()
        if err:
            self.status.set_text(err)
            self.gcode.set_text("")
        else:
            self.values[self.event].update(vals)
            # an ANG box is kept as typed
            self.values[self.event].update(self.typed)
            self.status.set_text("")
            try:
                self.gcode.set_text(self._program(vals)[1])
            except ValueError as e:
                self.gcode.set_text("")
                self.status.set_text(str(e))
        self._schedule_path()
        self.sketch.queue_draw()

    # ------------------------------------------------------------------
    # the cutting path, as the interpreter runs the cycle
    def _schedule_path(self):
        if self._path_job:
            GLib.source_remove(self._path_job)
        self._path_job = GLib.timeout_add(250, self._update_path)

    def _update_path(self):
        self._path_job = None
        vals, err = self._read()
        path, self._path_err = [], None
        if not err and gcode is not None:
            try:
                lines = self._program(vals)[0]
            except ValueError:
                lines = None
            if lines:
                path, self._path_err = self._parse_path(lines)
        self._path = path
        if self._path_err and not self.status.get_text():
            self.status.set_text("Preview: %s" % self._path_err)
        self.sketch.queue_draw()
        return False

    def _parse_path(self, lines):
        """Run the cycle through the interpreter: its feed moves as
        ((z, r), (z, r)) in mm, and the error, if any."""
        try:
            os.makedirs(RUN_DIR, exist_ok=True)
            name = os.path.join(RUN_DIR, "preview.ngc")
            with open(name, "w") as f:
                f.write("\n".join(lines) + "\nM2\n")
            canon = _PathCanon(self.stat, os.path.join(RUN_DIR, "preview.var"))
            result, _seq = gcode.parse(name, canon, "G21", "G18")
        except Exception as e:      # never let the preview break the panel
            return [], str(e)
        mm = 25.4
        path = [((a[2] * mm, a[0] * mm), (b[2] * mm, b[0] * mm)) for a, b in canon.feeds]
        err = None
        if result > gcode.MIN_ERROR:
            err = gcode.strerror(result)
        return path, err

    # ------------------------------------------------------------------
    # the allowance must suit the loaded tool
    def _nose(self):
        """(nose radius in mm, orientation, tool number) of the loaded tool,
        or None."""
        t = getattr(self.stat, "loaded_tool", None)
        if t is None or t.id <= 0 or t.id != self.stat.tool_in_spindle or t.diameter <= 0:
            return None
        return t.diameter / 2.0 / (self.stat.linear_units or 1.0), t.orientation, t.id

    def _fix_allowance(self):
        """Orientations 5-8 control the middle of the nose on one axis, so
        G71/G72 could cut more than the G70 finish pass: raise D and/or E
        to what nose_allowance needs for the loaded tool, the contour and
        G71 or G72, and say so on the status line.  True if it changed a
        value."""
        if "fin" not in self.widgets or "e" not in self.widgets:
            return False
        nose = self._nose()
        if nose is None or not 5 <= nose[1] <= 8:
            return False
        vals, err = self._read()
        if err:
            return False
        try:
            normals, cut = allowance_geometry(self.event, vals)
        except (KeyError, ValueError, ZeroDivisionError):
            return False
        d2, e2 = nose_allowance(normals, cut, nose[1], nose[0], vals["fin"], vals["e"])
        raised = []
        for key, old, new in (("fin", vals["fin"], d2), ("e", vals["e"], e2)):
            if new is not None and new > old + 1e-9:
                self.widgets[key].set_text(self._fmt(new))
                raised.append("%s to %s" % ("D" if key == "fin" else "E", self._fmt(new)))
        if not raised:
            return False
        cycle = "G72" if cut[0] == 0 else "G71"
        self.status.set_text("Raised %s for T%d (orientation %d, nose radius %s) with %s"
                             % (" and ".join(raised), nose[2], nose[1],
                                self._fmt(round(nose[0], 4)), cycle))
        return True

    def _on_allowance_left(self, entry, _event):
        self._fix_allowance()
        return False

    def _on_activate(self, entry):
        entry.get_toplevel().child_focus(Gtk.DirectionType.TAB_FORWARD)

    def _on_teach(self, button, entry, kind):
        entry.set_text(self._fmt(round(self.pos[0] if kind == XPOS else self.pos[1], 4)))

    def _program(self, vals):
        """The program lines for the current event (without the final M2)
        and a short summary to show.  Raises ValueError on bad input."""
        gen = EVENTS[self.event].get("gen")
        nose = self._nose()
        # the allowances are set for this tool (see _fix_allowance)
        vals = dict(vals, _tool=(nose[1], round(2 * nose[0], 6)) if nose else None)
        if gen == "g71":
            if vals.get("rough", 0) == 1:
                return g72_contour_program(self.event, vals)
            return g71_program(self.event, vals)
        if gen == "g72":
            return g72_program(vals)
        check_sub(self.event, vals)
        line = self._mdi(vals)
        if self.event == "thread":
            info = thread_cut(vals, nose[0] if nose else None)[1]
            return [line], line + "\n" + info
        return [line], line

    def _mdi(self, vals):
        args = ["[%s]" % self._fmt(v) for v in sub_args(self.event, vals)]
        return "o<%s> call %s" % (EVENTS[self.event]["sub"], " ".join(args))

    # ------------------------------------------------------------------
    # machine
    def _poll(self):
        try:
            self.stat.poll()
        except linuxcnc.error:
            return True
        s = self.stat
        x = s.actual_position[0] - s.g5x_offset[0] - s.g92_offset[0] - s.tool_offset[0]
        z = s.actual_position[2] - s.g5x_offset[2] - s.g92_offset[2] - s.tool_offset[2]
        x *= 2  # the panel always works in diameter
        if s.tool_in_spindle != getattr(self, "_drawn_tool", None):
            # another tool: another nose radius and orientation
            self._drawn_tool = s.tool_in_spindle
            self._fix_allowance()
            self._on_changed()      # THREAD shows the depth for this tool
            self._schedule_path()
            self.sketch.queue_draw()
        if (round(x, 4), round(z, 4)) != (round(self.pos[0], 4), round(self.pos[1], 4)):
            self.pos = (x, z)
            self.sketch.queue_draw()
        self.dro_x.set_text("X Ø %9.3f" % x)
        self.dro_z.set_text("Z %9.3f" % z)
        # the measured speed (rps on spindle.0.speed-in), not the S word,
        # which is the RPM limit with CSS
        try:
            rpm = abs(float(hal.get_value("spindle.0.speed-in"))) * 60
        except (RuntimeError, TypeError, ValueError):
            rpm = abs(s.spindle[0]["speed"]) if s.spindle else 0
        self.dro_info.set_text("T%d   S %.0f rpm   %s" % (s.tool_in_spindle, rpm, self._state_text()))
        for pin, bar in self.load_bars:
            try:
                bar.set_value(float(hal.get_value(pin)))
            except (RuntimeError, TypeError, ValueError):
                bar.set_value(None)     # no such pin in this configuration

        running = s.interp_state != linuxcnc.INTERP_IDLE
        if (running or bool(self.pending)) != getattr(self, "_was_running", False):
            # the zoom is kept while a cycle runs: refit it when that ends
            self._was_running = running or bool(self.pending)
            self.sketch.queue_draw()
        if self.pending:
            self._start_pending()
        if self.to_manual:
            self._check_to_manual()
        idle = not running and not self.pending and not self.switching and self._ready() is None
        self.set_z0.set(self.event == "face")
        self.touch_z_ok.set(idle and (self.event == "face" or
                                      self.event == "drill" and self._drill_tool() is not None))
        self.ready.set(not running and not self.pending and not self.switching
                       and self._ready() is None)
        return True

    def _state_text(self):
        s = self.stat
        if s.task_state == linuxcnc.STATE_ESTOP:
            return "E-STOP"
        if s.task_state != linuxcnc.STATE_ON:
            return "machine off"
        if s.interp_state == linuxcnc.INTERP_PAUSED:
            return "paused"
        if s.interp_state != linuxcnc.INTERP_IDLE:
            return "running"
        return "ready"

    def _ready(self):
        s = self.stat
        if s.task_state != linuxcnc.STATE_ON:
            return "Machine is not on"
        if not all(s.homed[j] for j in range(s.joints)):
            return "Machine is not homed"
        if s.task_mode == linuxcnc.MODE_AUTO and s.interp_state != linuxcnc.INTERP_IDLE:
            return "A program is running"
        return None

    def _on_cmd_pin(self, pin, handler):
        """A button of gmoccapy's bar was pressed: its pin went true."""
        if not pin.get():
            return
        if handler == self._on_touch_z:
            if not self.touch_z_ok.get():
                return
        elif handler != self._on_stop and not self.ready.get():
            return
        handler(None)

    def _drill_tool(self):
        """The number of the loaded tool if it is a drill (orientation 7),
        else None."""
        t = getattr(self.stat, "loaded_tool", None)
        if t is None or t.id <= 0 or t.id != self.stat.tool_in_spindle or t.orientation != 7:
            return None
        return t.id

    # TOUCH Z0: the Z offset of the loaded drill such that its tip is at Z0
    # in the current work offset, where it is now (G10 L10); two presses
    # SET Z0 of FACE (the same button): Z0 of the current work offset where
    # the tool is now (G10 L20 P0); two presses
    def _on_touch_z(self, button):
        self.stat.poll()
        if self._ready():
            return
        if self.event == "face":
            name, lines = "SET Z0", ["G10 L20 P0 Z0"]
            ask = "to make Z0 of the work offset where the tool is now"
            done = "Z0 of the work offset is where the tool is now"
        else:
            tool = self._drill_tool()
            if self.event != "drill" or tool is None:
                return
            name, lines = "TOUCH Z0", ["G10 L10 P%d Z0" % tool, "G43"]
            ask = "to set the Z offset of T%d: its tip is at Z0 where it is now" % tool
            done = "T%d touched off: Z0 is at its tip" % tool
        now = time.monotonic()
        if self.touch_armed is None or now - self.touch_armed > 5:
            self.touch_armed = now
            self.status.set_text("Press %s again within 5 s %s" % (name, ask))
            return
        self.touch_armed = None
        mode = self.stat.task_mode
        # gmoccapy leaves the user tabs when the mode goes back to MANUAL
        self._set_keep_user_tab(True)
        self.cmd.mode(linuxcnc.MODE_MDI)
        self.cmd.wait_complete()
        for line in lines:
            self.cmd.mdi(line)
            self.cmd.wait_complete()
        if mode != linuxcnc.MODE_MDI:
            self.cmd.mode(mode)
            self.cmd.wait_complete()
        self.status.set_text(done)
        self._schedule_path()

    # LOAD: the cycle is loaded in AUTO mode, cycle start runs it
    def _on_load(self, button):
        self._on_go(button, start=False)

    def _on_go(self, button, start=True):
        """Write the cycle, load it in AUTO mode and, with start, run it
        as soon as gmoccapy has plotted it."""
        self.stat.poll()
        if self._fix_allowance():
            # a value changed under the user's hands: let them see it first
            self.status.set_text(self.status.get_text() + ".  Check it and press %s again"
                                 % ("GO" if start else "LOAD"))
            return
        vals, err = self._read()
        if err:
            self.status.set_text(err)
            return
        self.stat.poll()
        err = self._ready()
        if err:
            self.status.set_text(err)
            return
        self._save()
        # use the file name that is not loaded now, so the preview reloads
        path = RUN_FILES[1] if self.stat.file == RUN_FILES[0] else RUN_FILES[0]
        title = EVENTS[self.event]["title"]
        try:
            lines, _summary = self._program(vals)
            lines = tool_check(self.stat.tool_in_spindle) + lines
        except ValueError as e:
            self.status.set_text(str(e))
            return
        try:
            os.makedirs(RUN_DIR, exist_ok=True)
            with open(path, "w") as f:
                f.write("(G7x_cycle %s - written by g7x_cycle.py)\n" % title)
                f.write("\n".join(lines) + "\n")
                f.write("M2\n")
        except OSError as e:
            self.status.set_text("Cannot write %s: %s" % (path, e))
            return
        self._set_keep_user_tab(start)
        if self.stat.task_mode == linuxcnc.MODE_AUTO and not start:
            # LOAD: gmoccapy shows its AUTO page (and leaves the user tabs)
            # only when the mode changes to AUTO: go through MANUAL, and give
            # gmoccapy time to see that before switching back.  GO stays in
            # AUTO, so the user tabs stay in view.
            self.cmd.mode(linuxcnc.MODE_MANUAL)
            self.cmd.wait_complete()
            self.switching = True
            self.status.set_text("%s: switching to AUTO" % title)
            GLib.timeout_add(int(self.load_delay * 1000), self._open_cycle, path, title, start,
                             self.stops)
        else:
            self._open_cycle(path, title, start)

    def _set_keep_user_tab(self, keep):
        """Set keep-user-tab while gmoccapy sees the change to AUTO, and
        clear it again once it has had time to, so that switching to AUTO
        in gmoccapy itself still leaves the user tabs."""
        if self._keep_job:
            GLib.source_remove(self._keep_job)
            self._keep_job = None
        self.keep_user_tab.set(keep)
        if keep:
            self._keep_job = GLib.timeout_add(int(4 * self.load_delay * 1000),
                                              self._clear_keep_user_tab)

    def _clear_keep_user_tab(self):
        self._keep_job = None
        self.keep_user_tab.set(False)
        return False

    def _open_cycle(self, path, title, start, stops=None):
        """Switch to AUTO, open the cycle and, with start, run it as soon
        as gmoccapy has plotted it.  stops: STOP count when this was
        scheduled; STOP pressed since then cancels it."""
        self.switching = False
        if stops is not None and stops != self.stops:
            return False
        self.cmd.mode(linuxcnc.MODE_AUTO)
        self.cmd.wait_complete()
        self.cmd.program_open(path)
        if start:
            self.pending = (path, time.monotonic(), title)
            self.status.set_text("%s loaded, starting" % title)
        else:
            self.status.set_text("%s loaded: cycle start runs it" % title)
        return False

    def _start_pending(self):
        """Start the loaded cycle once gmoccapy has had time to plot it."""
        path, t0, title = self.pending
        s = self.stat
        if time.monotonic() - t0 > 5:
            self.pending = None
            self.status.set_text("The cycle did not load, not started")
            return
        if s.file != path or time.monotonic() - t0 < self.load_delay:
            return
        self.pending = None
        err = self._ready()
        if err or s.task_mode != linuxcnc.MODE_AUTO or s.interp_state != linuxcnc.INTERP_IDLE:
            self.status.set_text("Not started: %s" % (err or "the machine is not ready"))
            return
        self.cmd.auto(linuxcnc.AUTO_RUN, 0)
        self.to_manual = (time.monotonic(), False, title)
        self.status.set_text("%s started" % title)

    def _check_to_manual(self):
        """Switch to MANUAL when the cycle of GO has finished or STOP has
        stopped it, keeping this panel in view, so the user can jog."""
        t0, seen, title = self.to_manual
        s = self.stat
        if s.interp_state != linuxcnc.INTERP_IDLE:
            self.to_manual = (t0, True, title)
            return
        # the interpreter may not have left IDLE yet just after AUTO_RUN
        if not seen and time.monotonic() - t0 < 2:
            return
        self.to_manual = None
        if title:
            self.status.set_text("%s finished" % title)
        if s.task_mode == linuxcnc.MODE_MANUAL or s.task_state != linuxcnc.STATE_ON:
            return
        self._set_keep_user_tab(True)
        self.cmd.mode(linuxcnc.MODE_MANUAL)

    def _on_stop(self, button):
        self.pending = None
        self.stops += 1
        self.cmd.abort()
        self.to_manual = (time.monotonic(), True, None)
        self.status.set_text("Stopped")

    # ------------------------------------------------------------------
    # sketch: Z to the right, X (radius) up for a back tool lathe and
    # down for a front tool lathe, the same as gmoccapy's preview
    def _shapes(self, v):
        """Return (removed polygons, finished polylines, target points) in (z, r)."""
        ev = self.event
        rem, fin, pts = [], [], []
        if ev == "goto":
            pts.append((v["z"], v["x"] / 2))
        elif ev == "turn":
            rb, re = v["xb"] / 2, v["xe"] / 2
            rem.append([(v["zb"], rb), (v["ze"], rb), (v["ze"], re), (v["zb"], re)])
            fin.append([(v["zb"], re), (v["ze"], re), (v["ze"], rb)])
        elif ev == "face":
            rb, re = v["xb"] / 2, v["xe"] / 2
            rem.append([(v["zb"], rb), (v["ze"], rb), (v["ze"], re), (v["zb"], re)])
            fin.append([(v["ze"], rb), (v["ze"], re)])
        elif ev in ("taper", "arc"):
            rs = v["stock"] / 2
            p1, p2 = (v["zb"], v["xb"] / 2), (v["ze"], v["xe"] / 2)
            if ev == "taper":
                # the part outside the stock is not cut (clip_to_stock)
                x1, z1, x2, z2 = clip_to_stock(v["stock"], v["xb"], v["zb"], v["xe"], v["ze"])
                p1, p2 = (z1, x1 / 2), (z2, x2 / 2)
            if ev == "arc":
                line = self._arc(p1, p2, v["r"], v["dir"] == 0)
            else:
                line = [p1, p2]
            rem.append([(p1[0], rs)] + line + [(p2[0], rs)])
            fin.append(line)
        elif ev == "thread":
            r = v["d"] / 2
            depth = v["depth"] or (0.5413 if v["type"] else 0.6134) * v["pitch"]
            inner = r + depth if v["type"] else r - depth
            p = max(abs(v["pitch"]), 1e-3)
            n = int(min(abs(v["ze"] - v["zb"]) / p, 200))
            step = math.copysign(p, v["ze"] - v["zb"])
            zig = []
            for i in range(n + 1):
                z = v["zb"] + i * step
                zig.append((z, r))
                if i < n:
                    zig.append((z + step / 2, inner))
            fin.append(zig)
        elif ev == "drill":
            d = 2.0
            rem.append([(v["zb"], d), (v["ze"], d), (v["ze"] - d / 2, 0), (v["zb"], 0)])
        elif ev == "groove":
            rb, re = v["xb"] / 2, v["xe"] / 2
            z0, z1 = v["z"], v["z"] - v["w"]
            rem.append([(z0, rb), (z1, rb), (z1, re), (z0, re)])
            fin.append([(z0, rb), (z0, re), (z1, re), (z1, rb)])
        return rem, fin, pts

    @staticmethod
    def _arc(p1, p2, r, cw):
        (u1, v1), (u2, v2) = p1, p2
        du, dv = u2 - u1, v2 - v1
        d = math.hypot(du, dv)
        if d == 0 or r <= 0 or d > 2 * r + 1e-6:
            return [p1, p2]
        h = math.sqrt(max(r * r - d * d / 4, 0))
        # centre right of the travel direction for CW (short arc)
        side = 1 if cw else -1
        cu = (u1 + u2) / 2 + side * h * dv / d
        cv = (v1 + v2) / 2 - side * h * du / d
        a1 = math.atan2(v1 - cv, u1 - cu)
        a2 = math.atan2(v2 - cv, u2 - cu)
        if cw:
            while a2 > a1:
                a2 -= 2 * math.pi
        else:
            while a2 < a1:
                a2 += 2 * math.pi
        n = 24
        return [(cu + r * math.cos(a1 + (a2 - a1) * i / n),
                 cv + r * math.sin(a1 + (a2 - a1) * i / n)) for i in range(n + 1)]

    # gremlin's lathe tool shapes: nose centre per orientation, in (X, Z)
    LATHE_SHAPES = [None, (1, -1), (1, 1), (-1, 1), (-1, -1),
                    (0, -1), (1, 0), (0, 1), (-1, 0), (0, 0)]

    def _tool_shape(self, flank=None):
        """The loaded tool as gremlin draws it (rs274/glcanon_scene.py):
        the cross-hairs and the outline, as (dZ, dX radius) offsets from the
        controlled point, in machine units.  None without a lathe tool.
        flank, if given, is the length of the flanks instead of gremlin's
        3/8 inch (never shorter than 3 nose radii)."""
        t = getattr(self.stat, "loaded_tool", None)
        if (t is None or t.id <= 0 or t.id != self.stat.tool_in_spindle
                or not 0 < t.orientation <= 9 or t.diameter <= 0):
            return None
        radius = t.diameter / 2.0
        w = 3 / 8.0 * 25.4 * (self.stat.linear_units or 1.0)   # 3/8 inch
        cross = [((0, -radius / 2), (0, radius / 2)),
                 ((-radius / 2, 0), (radius / 2, 0))]
        pts = []                      # (X, Z) as in gremlin
        if t.orientation == 9:
            for i in range(37):
                a = i * math.pi / 18
                pts.append((radius * math.cos(a), radius * math.sin(a)))
        else:
            dx, dy = self.LATHE_SHAPES[t.orientation]
            amin = math.radians(min(t.backangle, t.frontangle))
            amax = math.radians(max(t.backangle, t.frontangle))
            cmin = -math.pi / 2 + amin
            cmax = -3 * math.pi / 2 + amax
            sz = max(w if flank is None else flank, 3 * radius)
            pts.append((radius * dx + radius * math.sin(cmin) + sz * math.sin(amin),
                        radius * dy + radius * math.cos(cmin) + sz * math.cos(amin)))
            for i in range(37):
                a = cmin + i * (cmax - cmin) / 36.0
                pts.append((radius * dx + radius * math.sin(a),
                            radius * dy + radius * math.cos(a)))
            pts.append((radius * dx + radius * math.sin(cmax) + sz * math.sin(amax),
                        radius * dy + radius * math.cos(cmax) + sz * math.cos(amax)))
        return cross, [(z, x) for x, z in pts]

    def _on_draw(self, area, cr):
        w, h = area.get_allocated_width(), area.get_allocated_height()
        cr.set_source_rgb(0.08, 0.08, 0.08)
        cr.paint()
        vals, err = self._read()
        if err:
            return
        try:
            rem, fin, pts = self._shapes(vals)
        except (KeyError, ValueError, ZeroDivisionError):
            return
        tool = (self.pos[1], self.pos[0] / 2)
        # the tool, scaled to the contour: flanks of 1/8 of its size, at most
        # gremlin's 3/8 inch, so it takes little room in the sketch
        cps = [p for poly in rem + fin for p in poly] + pts
        cspan = max(max(p[0] for p in cps) - min(p[0] for p in cps),
                    max(p[1] for p in cps) - min(p[1] for p in cps), 1.0) if cps else 8.0
        shape = self._tool_shape(min(9.525 * (self.stat.linear_units or 1.0), cspan / 8))
        # zoom to the contour and the tool, so the tool stays in view
        toolp = [(tool[0] + dz, tool[1] + dr) for dz, dr in shape[1]] if shape else [tool]
        allp = ([p for poly in rem + fin for p in poly] + pts + [(0.0, 0.0)] + toolp
                + [p for seg in self._path for p in seg])
        zs = [p[0] for p in allp]
        rs = [p[1] for p in allp]
        zmin, zmax = min(zs), max(zs)
        rmin, rmax = min(rs), max(rs)
        span = max(zmax - zmin, rmax - rmin, 1.0)
        zmin, zmax = zmin - 0.1 * span, zmax + 0.1 * span
        rmin, rmax = rmin - 0.1 * span, rmax + 0.1 * span
        # keep the zoom while a cycle runs (it may then leave the view)
        if self.stat.interp_state != linuxcnc.INTERP_IDLE or self.pending:
            if self._frozen_view is None:
                self._frozen_view = (zmin, zmax, rmin, rmax)
            zmin, zmax, rmin, rmax = self._frozen_view
        else:
            self._frozen_view = None
        sc = min((w - 20) / (zmax - zmin), (h - 20) / (rmax - rmin))
        ox = w / 2 - sc * (zmin + zmax) / 2
        ys = -1 if self.back_tool else 1   # screen y per +X
        oy = h / 2 - ys * sc * (rmin + rmax) / 2

        def tr(p):
            return ox + sc * p[0], oy + ys * sc * p[1]

        # centre line
        cr.set_source_rgb(0.4, 0.4, 0.4)
        cr.set_dash([6, 4])
        cr.move_to(0, oy)
        cr.line_to(w, oy)
        cr.stroke()
        cr.set_dash([])
        # material to remove
        for poly in rem:
            cr.move_to(*tr(poly[0]))
            for p in poly[1:]:
                cr.line_to(*tr(p))
            cr.close_path()
            cr.set_source_rgba(0.9, 0.6, 0.1, 0.45)
            cr.fill_preserve()
            cr.set_source_rgb(0.9, 0.6, 0.1)
            cr.set_line_width(1)
            cr.stroke()
        # finished contour
        cr.set_source_rgb(0.5, 0.9, 0.5)
        cr.set_line_width(2.5)
        for line in fin:
            cr.move_to(*tr(line[0]))
            for p in line[1:]:
                cr.line_to(*tr(p))
            cr.stroke()
        # targets
        cr.set_source_rgb(0.4, 0.7, 1.0)
        for p in pts:
            x, y = tr(p)
            cr.arc(x, y, 6, 0, 2 * math.pi)
            cr.stroke()
        # the cutting path, as the interpreter runs the cycle (no rapids),
        # on top of the contour
        if self._path:
            cr.set_source_rgb(0.2, 0.85, 1.0)
            cr.set_line_width(1.5)
            for a, b2 in self._path:
                cr.move_to(*tr(a))
                cr.line_to(*tr(b2))
            cr.stroke()
        # the loaded tool, drawn like gremlin draws a lathe tool
        if shape:
            cross, outline = shape
            cr.move_to(*tr((tool[0] + outline[0][0], tool[1] + outline[0][1])))
            for dz, dr in outline[1:]:
                cr.line_to(*tr((tool[0] + dz, tool[1] + dr)))
            cr.close_path()
            cr.set_source_rgba(0.85, 0.85, 0.85, 0.35)
            cr.fill_preserve()
            cr.set_source_rgb(0.85, 0.85, 0.85)
            cr.set_line_width(1)
            cr.stroke()
            for (z1, r1), (z2, r2) in cross:
                cr.move_to(*tr((tool[0] + z1, tool[1] + r1)))
                cr.line_to(*tr((tool[0] + z2, tool[1] + r2)))
            cr.stroke()
        else:
            x, y = tr(tool)
            cr.set_source_rgb(1.0, 0.3, 0.3)
            cr.move_to(x, y)
            cr.line_to(x + 8, y + ys * 14)
            cr.line_to(x - 8, y + ys * 14)
            cr.close_path()
            cr.fill()
        # axis directions, bottom left
        cr.set_source_rgb(0.6, 0.6, 0.6)
        cr.set_line_width(1.5)
        bx, by = 14, (h - 14 if ys < 0 else h - 44)
        cr.move_to(bx, by)
        cr.line_to(bx + 30, by)
        cr.move_to(bx, by)
        cr.line_to(bx, by + ys * 30)
        cr.stroke()
        cr.set_font_size(12)
        cr.move_to(bx + 33, by + 4)
        cr.show_text("Z+")
        cr.move_to(bx + 4, by + ys * 30 + (10 if ys > 0 else 0))
        cr.show_text("X+")


def get_handlers(halcomp, builder, useropts):
    return [G7xCyclePanel(halcomp, builder, useropts)]
