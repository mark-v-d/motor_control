#!/usr/bin/env python3
"""
G7x_editor: write the profile subroutine of the G70 / G71 / G72 cycles.

G71 and G72 rough a profile, G70 finishes it; the profile is a numbered
subroutine, given with Q (G71 Q100 ... calls o100).  The interpreter finds
a numbered subroutine that is not in the program itself in the file
<number>.ngc on [RS274NGC]SUBROUTINE_PATH.  This panel edits such a file:
one row per point of the profile, saved as <Q>.ngc in the directory
g7x_profiles of SUBROUTINE_PATH (~/nc_files/g7x_profiles).  Any program,
and MDI, can then use the profile:

    G71 Q100 X42 Z2 D0.2 I1 R0.5
    G70 Q100 X42 Z2

The first row is the start point: the X and Z given to the G7x cycle.  It
is not in the subroutine; it is kept in a comment of the file, for the
calls shown and for the check.  Every next row is a move of the
subroutine, a line or arc to the next point, the first one from the start
point, optionally with a chamfer (C) or fillet (A) at its end point.  X is a
diameter (G7).  A box takes an NGC expression ([5*SIN[60]]), and the
X/U or Z/W box of a move also ANG[a]: the line runs at a degrees to the
centre line, towards it (a < 0) or away from it (a > 0), as far as the other
box of the row says.  The cycle settings are kept in comments of the file
(G7x rough / finish / spindle).  An empty X or Z keeps that of the row before.  Instead of
X and Z a move can give U and W, increments from the point before (U of
the diameter), as G7x reads them in the profile.  The profile
starts at the end where the passes start and runs in the direction of the
cut.  The sketch shows the profile and the roughing
passes as the interpreter runs them with the check settings, so an
error in the profile (not monotonic, a fillet that does not fit) shows up
before it is saved.

Load it in the INI file:
    EMBED_TAB_NAME = G7x_editor
    EMBED_TAB_LOCATION = ntb_user_tabs
    EMBED_TAB_COMMAND = gladevcp -x {XID} -u ../common/g7x_editor.py ../common/g7x_editor.glade
and add ~/nc_files/g7x_profiles to [RS274NGC]SUBROUTINE_PATH.
"""

import json
import math
import os
import re
import sys
import tempfile
import time

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, GLib, Pango

import hal
import hal_glib
import linuxcnc

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import g7x_cycle        # noqa: E402  the interpreter preview and the arc helper

gcode = g7x_cycle.gcode

STORE = os.path.join(os.getcwd(), "g7x_editor.json")
PROFILE_DIR_NAME = "g7x_profiles"
RUN_DIR = os.path.join(tempfile.gettempdir(), "g7x_editor")
# the programs LOAD writes, two names used in turn: gmoccapy only reloads
# its preview when the loaded file name changes
LOAD_FILES = [os.path.join(RUN_DIR, "g7x_profile_%s.ngc" % n) for n in "ab"]

# move of a row: 0 the start point, 1 line, 2 / 3 arc
START, LINE, CW, CCW = 0, 1, 2, 3
# corner at the end point of a row
NONE, CHAMFER, FILLET = 0, 1, 2
CORNER_WORD = {CHAMFER: "C", FILLET: "A"}


def _n(v):
    return ("%.4f" % float(v)).rstrip("0").rstrip(".")


# ----------------------------------------------------------------------
# NGC expressions in the boxes: [5*SIN[60]], SQRT[2], 10/3 ...
# Evaluated as LinuxCNC's interpreter does (interp_read.cc, interp_execute.cc):
# angles in degrees, ATAN[y]/[x], binary operators left to right with the
# precedence ** > * / MOD > + - > EQ NE LT LE GE GT > AND OR XOR, a sign
# in front of a value.  Parameters (#) are not allowed: the editor
# must know the value.

_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)")
_OPS = [("**", 6), ("*", 5), ("/", 5), ("MOD", 5), ("+", 4), ("-", 4),
        ("EQ", 3), ("NE", 3), ("LT", 3), ("LE", 3), ("GE", 3), ("GT", 3),
        ("AND", 2), ("OR", 2), ("XOR", 2)]


def _round(a):
    return float(int(a + (-0.5 if a < 0 else 0.5)))


_FUNCS = {
    "SIN": lambda a: math.sin(math.radians(a)),
    "COS": lambda a: math.cos(math.radians(a)),
    "TAN": lambda a: math.tan(math.radians(a)),
    "ASIN": lambda a: math.degrees(math.asin(a)),
    "ACOS": lambda a: math.degrees(math.acos(a)),
    "ABS": abs, "EXP": math.exp, "LN": math.log, "SQRT": math.sqrt,
    "ROUND": _round, "FIX": lambda a: float(math.floor(a)),
    "FUP": lambda a: float(math.ceil(a)),
}


def _binop(op, a, b):
    if op == "**":
        return a ** b
    if op == "*":
        return a * b
    if op == "/":
        return a / b
    if op == "MOD":
        r = math.fmod(a, b)
        return r + abs(b) if r < 0 else r
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op in ("AND", "OR", "XOR"):
        x, y = a != 0, b != 0
        return float(x and y if op == "AND" else x or y if op == "OR" else x != y)
    return float({"EQ": a == b, "NE": a != b, "LT": a < b, "LE": a <= b,
                  "GE": a >= b, "GT": a > b}[op])


class _Expr:
    def __init__(self, text, ang=None):
        self.t = re.sub(r"\s+", "", text.upper())
        self.i = 0
        self.ang = ang          # ANG[a] -> the value of the box, or None
        self.used_ang = False

    def error(self, msg):
        raise ValueError(msg)

    def peek(self, s):
        return self.t.startswith(s, self.i)

    def expect(self, s):
        if not self.peek(s):
            self.error("'%s' expected at '%s'" % (s, self.t[self.i:] or "the end"))
        self.i += len(s)

    def value(self):
        """number, [expression], FUNC[expression] or ATAN[y]/[x]"""
        if self.peek("["):
            self.i += 1
            v = self.expression()
            self.expect("]")
            return v
        if self.peek("#"):
            self.error("parameters (#) cannot be used here")
        if self.t[self.i:self.i + 1] in ("-", "+") and not _NUM_RE.match(self.t, self.i):
            # a sign in front of [..] or a function
            sign = -1.0 if self.t[self.i] == "-" else 1.0
            self.i += 1
            return sign * self.value()
        m = re.match(r"[A-Z]+", self.t[self.i:])
        if m:
            name = m.group(0)
            if name == "ATAN":
                self.i += 4
                y = self.value_bracket()
                self.expect("/")
                return math.degrees(math.atan2(y, self.value_bracket()))
            if name == "ANG":
                self.i += 3
                a = self.value_bracket()
                if self.ang is None:
                    self.error("ANG[..] can only be used in the X/U or Z/W box of a move")
                if not -90 < a < 90:
                    self.error("the angle of ANG must lie between -90 and 90")
                self.used_ang = True
                return self.ang(a)
            if name not in _FUNCS:
                self.error("unknown function %s" % name)
            self.i += len(name)
            try:
                return _FUNCS[name](self.value_bracket())
            except (ValueError, OverflowError):
                self.error("%s of that value is not defined" % name)
        m = _NUM_RE.match(self.t, self.i)
        if not m:
            self.error("a number expected at '%s'" % (self.t[self.i:] or "the end"))
        self.i = m.end()
        return float(m.group(0))

    def value_bracket(self):
        if not self.peek("["):
            self.error("'[' expected after a function")
        return self.value()

    def op(self):
        for name, prec in _OPS:
            if self.peek(name):
                return name, prec
        return None, 0

    def expression(self):
        # the interpreter's stack algorithm: operators of higher precedence
        # are applied first, equal ones from left to right
        values, ops = [self.value()], []
        while True:
            name, prec = self.op()
            if not name:
                break
            self.i += len(name)
            while ops and ops[-1][1] >= prec:
                o, _p = ops.pop()
                b, a = values.pop(), values.pop()
                values.append(self._apply(o, a, b))
            ops.append((name, prec))
            values.append(self.value())
        while ops:
            o, _p = ops.pop()
            b, a = values.pop(), values.pop()
            values.append(self._apply(o, a, b))
        return values[0]

    def _apply(self, o, a, b):
        try:
            return _binop(o, a, b)
        except ZeroDivisionError:
            self.error("division by zero")
        except (OverflowError, ValueError):
            self.error("%s cannot be worked out" % o)


def ngc_value(text, ang=None):
    """(value, the text for the g-code) of a box: a number, or an NGC
    expression.  The expression is written as typed; one that is not a
    single value (5*SIN[60]) is put in brackets.  With ANG[a] (see
    resolve; ang works its value out) the g-code gets the value, as the
    interpreter does not know ANG.  Raises ValueError."""
    t = text.strip().replace(",", ".") if _NUM_RE.fullmatch(text.strip().replace(",", ".")) \
        else text.strip()
    if _NUM_RE.fullmatch(t):
        return float(t), _n(t)
    for code in (t, "[%s]" % t):
        e = _Expr(code, ang)
        try:
            v = e.value()
        except ValueError as err:
            first = err
            continue
        if e.i == len(e.t):
            if math.isnan(v) or math.isinf(v):
                raise ValueError("not a finite number")
            if e.used_ang:
                return v, ("%.6f" % v).rstrip("0").rstrip(".")
            return v, code
        first = ValueError("'%s' is not understood" % e.t[e.i:])
    raise first


def _num(text, what, row, allow_empty=False, ang=None, code=False):
    """The value of a box (with code: (value, g-code text)), None for an
    empty one if allowed."""
    t = (text or "").strip()
    if not t:
        if allow_empty:
            return (None, None) if code else None
        raise ValueError("Row %d: %s is empty" % (row, what))
    try:
        v = ngc_value(t, ang)
    except ValueError as e:
        raise ValueError("Row %d: %s '%s': %s" % (row, what, t, e))
    return v if code else v[0]


def _has_ang(text):
    return "ANG" in re.sub(r"\s+", "", (text or "").upper())


def _code(text):
    """The g-code text of a box that resolve() has accepted."""
    return ngc_value(text)[1]


def new_row(g=LINE, x="", z="", r="", corner=NONE, c="", xm=0, zm=0):
    """xm / zm: 0 when x / z is absolute (X, Z), 1 when it is an increment
    from the point before (U, a diameter; W)."""
    return dict(g=g, x=x, z=z, r=r, corner=corner, c=c, xm=xm, zm=zm)


ROW_KEYS = ("g", "x", "z", "r", "corner", "c", "xm", "zm")


def blank(row):
    """A move without X and Z: not filled in yet, left out of the profile."""
    return row["g"] != START and not row["x"].strip() and not row["z"].strip()


def resolve(rows):
    """Check the rows and fill in the empty X and Z.  Returns a list of
    dicts, one per row: g, x (Ø), z, r (None for lines), corner, c (None
    without corner), skip (a blank row: left out, at the point before).
    Raises ValueError on a bad row."""
    if sum(1 for row in rows[1:] if not blank(row)) < 2:
        raise ValueError("A profile needs the start point and at least two moves")
    out = []
    x = z = None
    first_move = True
    for i, row in enumerate(rows, 1):
        if i > 1 and blank(row):
            out.append(dict(out[-1], g=LINE, r=None, corner=NONE, c=None, skip=True))
            continue
        g = START if i == 1 else row["g"]
        xinc = i > 1 and row.get("xm", 0) == 1
        zinc = i > 1 and row.get("zm", 0) == 1
        xw, zw = "U" if xinc else "X", "W" if zinc else "Z"
        xang, zang = i > 1 and _has_ang(row["x"]), i > 1 and _has_ang(row["z"])
        if xang and zang:
            raise ValueError("Row %d: ANG in X and in Z: give the other one" % i)
        px, pz = x, z
        xc = zc = None
        # ANG[a]: the line runs at a degrees to the centre line, towards it
        # (a < 0) or away from it (a > 0); the other axis of the row gives
        # how far.  ANG stands for the value of the box (absolute or the
        # increment) that puts the end point on that line.
        if not xang:
            xn, xc = _num(row["x"], xw, i, allow_empty=i > 1, code=True)
            if xn is not None:
                x = x + xn if xinc else xn
        if not zang:
            zn, zc = _num(row["z"], zw, i, allow_empty=i > 1, code=True)
            if zn is not None:
                z = z + zn if zinc else zn
        if xang:
            if z == pz:
                raise ValueError("Row %d: ANG in X needs a move in Z" % i)
            def ang_x(a, dz=abs(z - pz)):
                du = 2 * dz * math.tan(math.radians(a))      # diameter
                return du if xinc else px + du
            xn, xc = _num(row["x"], xw, i, ang=ang_x, code=True)
            x = x + xn if xinc else xn
        if zang:
            dr = (x - px) / 2
            if dr == 0:
                raise ValueError("Row %d: ANG in Z needs a move in X" % i)
            # Z runs on in the direction of the last move in Z (towards
            # the chuck if there was none)
            zdir = -1.0
            for p in reversed(out):
                if p["z"] != pz:
                    zdir = 1.0 if pz > p["z"] else -1.0
                    break
            def ang_z(a, dr=dr, zdir=zdir):
                if a == 0 or (a > 0) != (dr > 0):
                    raise ValueError("ANG[%s] %s the centre line, X %s it"
                                     % (_n(a), "never reaches" if a == 0 else
                                        "moves away from" if a > 0 else "moves to",
                                        "moves away from" if dr > 0 else "moves to"))
                dz = zdir * abs(dr) / math.tan(math.radians(abs(a)))
                return dz if zinc else pz + dz
            zn, zc = _num(row["z"], zw, i, ang=ang_z, code=True)
            z = z + zn if zinc else zn
        if i > 1 and first_move:
            first_move = False
            if g in (CW, CCW):
                raise ValueError("Row %d: the move from the start point must be a line" % i)
        r = None
        if g in (CW, CCW):
            r = _num(row["r"], "R", i)
            if r <= 0:
                raise ValueError("Row %d: R must be larger than 0" % i)
            px, pz = out[-1]["x"], out[-1]["z"]
            if math.hypot((x - px) / 2, z - pz) > 2 * r + 1e-6:
                raise ValueError("Row %d: R %s is too small for this arc" % (i, _n(r)))
        corner, c = (NONE, None) if i == 1 else (row["corner"], None)
        if corner != NONE:
            c = _num(row["c"], "the corner size", i)
            if c <= 0:
                raise ValueError("Row %d: the corner size must be larger than 0" % i)
        if out and (x, z) == (out[-1]["x"], out[-1]["z"]):
            raise ValueError("Row %d does not move" % i)
        out.append(dict(g=g, x=x, z=z, r=r, corner=corner, c=c, skip=False,
                        xc=xc, zc=zc))
    last = max(k for k, p in enumerate(out) if not p["skip"])
    if out[last]["corner"] != NONE:
        raise ValueError("Row %d: the last move cannot have a corner" % (last + 1))
    return out


def _setting(text):
    """A box value for a settings comment: no spaces, no parentheses."""
    return re.sub(r"\s+", "", str(text)).replace("(", "[").replace(")", "]")


def settings_comments(cut):
    """The G71/G72 and G70 settings (the boxes as typed) as comments of the
    profile file, read back by parse_settings:
        (G7x rough: G71 D0.2 I1 E0.1 R0.5 F0.2)
        (G7x finish: G70 F0.08 COMP=ON)
        (G7x spindle: S800 CSS0)"""
    rough = "G%d D%s I%s" % (cut["cycle"], _setting(cut["d"]), _setting(cut["i"]))
    if str(cut.get("e", "")).strip():
        rough += " E%s" % _setting(cut["e"])
    rough += " R0.5 F%s" % _setting(cut["f"])
    return ["(G7x rough: %s)" % rough,
            "(G7x finish: G70 F%s COMP=%s)" % (_setting(cut["ff"]),
                                               "ON" if cut.get("comp", 0) == 0 else "OFF"),
            "(G7x spindle: S%s CSS%s)" % (_setting(cut["s"]), _setting(cut["css"]))]


def parse_settings(comments):
    """The settings (box texts, as the panel keeps them) from the comments
    written by settings_comments; only the ones found."""
    out = {}
    for c in comments:
        m = re.match(r"G7x (rough|finish|spindle):\s*(.*)", c)
        if not m:
            continue
        for tok in m.group(2).split():
            t = tok.upper()
            if m.group(1) == "rough" and t in ("G71", "G72"):
                out["cycle"] = int(t[1:])
            elif t.startswith("COMP="):
                out["comp"] = 0 if t[5:] == "ON" else 1
            elif t.startswith("CSS"):
                out["css"] = tok[3:]
            elif t[:1] in "DIEF" and m.group(1) in ("rough", "finish"):
                key = {"D": "d", "I": "i", "E": "e"}.get(t[0],
                                                          "f" if m.group(1) == "rough" else "ff")
                out[key] = tok[1:]
            elif t[:1] == "S" and m.group(1) == "spindle":
                out["s"] = tok[1:]
    if "cycle" in out and "e" not in out:
        out["e"] = ""           # E was not given
    return out


def sub_lines(q, name, rows, cut=None):
    """The lines of file <q>.ngc.  The start point (row 1) and the cycle
    settings (cut, the boxes as typed) go in comments; the subroutine holds
    the moves.  Each row writes only the axes it gives, as the user wrote
    them (an empty X or Z keeps the one before: the first move starts at the
    start point, where the cycle has moved the tool).  A box with ANG gets
    its value, and a comment with what was typed: (X=ANG[-60])."""
    pts = resolve(rows)
    lines = []
    if name.strip():
        lines.append("(%s)" % name.strip().replace("(", "[").replace(")", "]"))
    lines.append("(G7x profile, written by G7x_editor.  X is a diameter: G7)")
    lines.append("(G7x start X%s Z%s: the X and Z of the cycle)"
                 % (_code(rows[0]["x"]), _code(rows[0]["z"])))
    if cut:
        lines += settings_comments(cut)
    lines.append("o%d sub" % q)
    for row, p in zip(rows[1:], pts[1:]):
        if p["skip"]:
            continue
        words, notes = ["G%d" % p["g"]], []
        for axis, inc in (("x", "U"), ("z", "W")):
            if row[axis].strip():
                # U and W, increments in the profile, as G7x reads them
                letter = inc if row.get(axis + "m", 0) == 1 else axis.upper()
                words.append("%s%s" % (letter, p[axis + "c"]))
                if _has_ang(row[axis]):
                    notes.append("(%s=%s)" % (letter, _setting(row[axis])))
        if p["r"] is not None:
            words.append("R%s" % _code(row["r"]))
        if p["corner"] != NONE:
            words.append("%s%s" % (CORNER_WORD[p["corner"]], _code(row["c"])))
        lines.append(" ".join(words + notes))
    lines.append("o%d endsub" % q)
    return lines


def _words(code):
    """[(letter, value text)] of a line; a value is a number or an NGC
    expression ([..], FUNC[..], ATAN[..]/[..])."""
    out, i, t = [], 0, code.strip()
    while i < len(t):
        if t[i].isspace():
            i += 1
            continue
        letter = t[i].upper()
        if not letter.isalpha():
            raise ValueError("cannot read '%s'" % t[i:])
        i += 1
        while i < len(t) and t[i].isspace():
            i += 1
        start = i
        if t[i:i + 1] in ("-", "+") and not _NUM_RE.match(t, i):
            i += 1                                  # a sign in front of [..] or a function
        j = i
        m = re.match(r"[A-Za-z]+", t[i:])
        if m and t[i + len(m.group(0)):].lstrip().startswith("["):
            j = i + len(m.group(0))                 # a function
        if j < len(t) and t[j:].lstrip().startswith("["):
            depth = 0
            while j < len(t):
                depth += {"[": 1, "]": -1}.get(t[j], 0)
                j += 1
                if depth == 0:
                    if m and m.group(0).upper() == "ATAN" and t[j:].lstrip().startswith("/"):
                        j = t.index("/", j) + 1
                        while t[j].isspace():
                            j += 1
                        continue
                    break
        else:
            mm = _NUM_RE.match(t, i)
            if not mm:
                raise ValueError("no value after %s" % letter)
            j = mm.end()
        out.append((letter, t[start:j].strip()))
        i = j
    return out


def parse_sub(text):
    """Read a profile file back: (q, name, rows, settings), settings as
    parse_settings gives them.  Reads absolute G0-G3
    moves with X, Z, R, A and C, as this editor writes them; raises
    ValueError on anything else that moves."""
    q, name, rows, g = None, "", [new_row(START)], 1
    comments = []
    for raw in text.splitlines():
        line = raw.strip()
        m = re.fullmatch(r"\((.*)\)", line)
        if m and q is None:
            comments.append(m.group(1))
            mm = re.match(r"G7x start (.*?): ", m.group(1))
            if mm:
                w = dict(_words(mm.group(1)))
                rows[0] = new_row(START, w.get("X", ""), w.get("Z", ""))
            elif not name and not m.group(1).startswith("G7x"):
                name = m.group(1).strip()
            continue
        # (X=ANG[-60]): what was typed in a box with ANG
        typed = dict((a.upper(), v) for a, v in
                     re.findall(r"\(([XZUWxzuw])=([^()]*)\)", line.split(";")[0]))
        code = re.sub(r"\(.*?\)", "", line.split(";")[0]).strip().upper()
        if not code:
            continue
        m = re.fullmatch(r"O\s*(\d+)\s+(END)?SUB", code)
        if m:
            if m.group(2):
                break
            q = int(m.group(1))
            continue
        if q is None:
            continue
        words = _words(code)
        if not words:
            continue
        w = {}
        for letter, value in words:
            if letter == "G":
                gv = float(value)
                if gv in (0, 1, 2, 3):
                    g = int(gv)
                elif gv in (90, 7, 18, 21):
                    pass
                else:
                    raise ValueError("G%s cannot be edited here" % value)
            elif letter in "XZUWRAC":
                w[letter] = typed.get(letter, value)
            elif letter in "FST":
                pass
            else:
                raise ValueError("'%s' cannot be edited here: only X, Z, U, W, R, A and C" % letter)
        if ("X" in w and "U" in w) or ("Z" in w and "W" in w):
            raise ValueError("X and U, or Z and W, on one line")
        if not any(a in w for a in "XZUW"):
            continue
        if g in (2, 3) and "R" not in w:
            raise ValueError("Arcs with I and K cannot be edited here, only with R")
        corner, c = NONE, ""
        if "A" in w:
            corner, c = FILLET, w["A"]
        elif "C" in w:
            corner, c = CHAMFER, w["C"]
        rows.append(new_row(LINE if g in (0, 1) else g,
                            w.get("X", w.get("U", "")), w.get("Z", w.get("W", "")),
                            w.get("R", "") if g in (2, 3) else "", corner, c,
                            xm=1 if "U" in w else 0, zm=1 if "W" in w else 0))
    if q is None:
        raise ValueError("No 'oNNN sub' in the file")
    return q, name, rows, parse_settings(comments)


def reverse_rows(rows):
    """The same moves the other way round: arcs swap G2 / G3, corners stay
    on their points.  The start point stays: it must be moved to the other
    end by the user."""
    pts = [p for p in resolve(rows) if not p["skip"]]
    out = [new_row(START, rows[0]["x"], rows[0]["z"]),
           new_row(LINE, _n(pts[-1]["x"]), _n(pts[-1]["z"]))]
    for j in range(len(pts) - 1, 1, -1):
        seg, end = pts[j], pts[j - 1]
        g = LINE if seg["g"] == LINE else (CCW if seg["g"] == CW else CW)
        out.append(new_row(g, _n(end["x"]), _n(end["z"]),
                           _n(seg["r"]) if seg["r"] is not None else "",
                           end["corner"], _n(end["c"]) if end["c"] is not None else ""))
    return out


# the cycle settings of a new profile, and of a profile file without them
DEFAULT_CUT = dict(cycle=71, d="0.2", i="1", e="", f="0.2", ff="0.08",
                   s="800", css="0", comp=0)

WCS = ["54", "55", "56", "57", "58", "59", "59.1", "59.2", "59.3"]


def comp_side(pts):
    """G41 or G42 for the G70 finish pass: the tool is on the side of the
    profile where the start point is (turning towards the chuck G42,
    boring G41, as in G7x_cycle)."""
    p = [q for q in pts if not q["skip"]]
    st, first, last = p[0], p[1], p[-1]
    dz, dx = last["z"] - first["z"], last["x"] - first["x"]
    sz, sx = st["z"] - first["z"], st["x"] - first["x"]
    return "G42" if dz * sx - dx * sz < 0 else "G41"


def check_cut(cut):
    """The cycle settings as numbers; raises ValueError."""
    out = dict(cycle=cut["cycle"], comp=cut["comp"])
    for key, what in (("d", "D"), ("i", "I"), ("f", "F"), ("ff", "F finish"),
                      ("s", "S"), ("css", "CSS")):
        try:
            out[key] = ngc_value(str(cut[key]))[0]
        except ValueError as err:
            raise ValueError("%s '%s': %s" % (what, str(cut[key]).strip(), err))
    # E: the allowance on the walls the passes run into; empty = not given
    # (D there too).  Negative cuts past the walls, as G7x allows.
    e = str(cut.get("e", "")).strip()
    try:
        out["e"] = ngc_value(e)[0] if e else None
    except ValueError as err:
        raise ValueError("E '%s': %s" % (e, err))
    if out["i"] <= 0 or out["d"] < 0:
        raise ValueError("I must be larger than 0, D not negative")
    if out["f"] <= 0 or out["ff"] <= 0:
        raise ValueError("The feeds must be larger than 0")
    if out["s"] <= 0 or out["css"] < 0:
        raise ValueError("S (the maximum rpm with CSS) must be larger than 0, CSS not negative")
    return out


def program_lines(q, name, pts, cut, wcs="54", part="all", sub=None):
    """The program that runs profile Q: G71 or G72 roughing and the G70
    finish pass, from the start point (row 1).  cut: check_cut's values.
    part "rough" or "finish" leaves the other cycle out (for the check);
    sub, if given, are the lines of the subroutine to put in the program
    (unsaved edits), else it is called from <Q>.ngc."""
    xs, zs = _n(pts[0]["x"]), _n(pts[0]["z"])
    moves = [p for p in pts[1:] if not p["skip"]]
    cycle = cut["cycle"]
    lines = ["(G7x_editor: profile %d%s, written by g7x_editor.py)"
             % (q, "  " + name.strip().replace("(", "[").replace(")", "]") if name.strip() else "")]
    lines += sub or []
    lines.append("G%s G18 G21 G90 G40 G7 G95" % wcs)
    if cut["css"] > 0:
        lines.append("G96 D%s S%s M3" % (_n(cut["s"]), _n(cut["css"])))
    else:
        lines.append("G97 S%s M3" % _n(cut["s"]))
    # to the start point: turning (start above the profile) X first, so the
    # tool comes down onto the start from outside; boring Z first, so it
    # goes into the hole at the start X
    turning = pts[0]["x"] >= max(p["x"] for p in moves)
    approach = ["G0 X%s" % xs, "G0 Z%s" % zs]
    lines += approach if turning else approach[::-1]
    # back to it after a cycle: G71 ends at the far end of the profile,
    # X first; G72 ends on the face, Z first
    retract = ["G0 X%s" % xs, "G0 Z%s" % zs]
    if cycle == 72:
        retract = retract[::-1]
    if part in ("all", "rough"):
        lines += ["F%s" % _n(cut["f"]),
                  "G%d Q%d X%s Z%s D%s I%s R0.5%s" % (
                      cycle, q, xs, zs, _n(cut["d"]), _n(cut["i"]),
                      "" if cut["e"] is None else " E%s" % _n(cut["e"]))]
        lines += retract
    if part in ("all", "finish"):
        comp = comp_side(pts) if cut["comp"] == 0 else None
        lines.append("F%s" % _n(cut["ff"]))
        lines.append("%sG70 Q%d X%s Z%s" % (comp + " " if comp else "", q, xs, zs))
        if comp:
            lines.append("G40")
        lines += retract
    lines += ["M5", "G97 G94", "M2"]
    return lines


CSS = b"""
#g7x_editor { background-color: #202020; }
#g7x_editor label { color: #e0e0e0; font-size: 13pt; }
#g7x_editor button { background-image: none; background-color: #3a3a3a; border-color: #555555; min-height: 40px; }
#g7x_editor button label { color: #e0e0e0; font-weight: bold; }
#g7x_editor button:disabled label { color: #707070; }
#g7x_editor button.armed { background-color: #8b2e2e; }
#g7x_editor combobox cellview { color: #e0e0e0; font-size: 13pt; }
#g7x_editor entry { font-size: 14pt; font-family: monospace; }
#g7x_editor entry:disabled { color: #606060; }
#g7x_editor treeview { background-color: #2a2a2a; color: #e0e0e0; font-size: 13pt; font-family: monospace; }
#g7x_editor treeview:selected { background-color: #2e6b2e; color: white; }
#g7x_editor treeview header button label { font-size: 11pt; }
#g7x_editor .title { font-size: 20pt; font-weight: bold; color: #7fdf7f; }
#g7x_editor .help { font-size: 11pt; color: #b0b0b0; }
#g7x_editor .status { font-size: 12pt; color: #ffcf40; }
#g7x_editor .gcode { font-family: monospace; font-size: 10pt; color: #9fc5ff; }
#g7x_editor .teach { font-size: 11pt; min-height: 0; }
"""

COL_N, COL_MOVE, COL_X, COL_Z, COL_R, COL_CORNER = range(6)


class G7xEditorPanel:
    # for g7x_cycle's _tool_shape
    LATHE_SHAPES = g7x_cycle.G7xCyclePanel.LATHE_SHAPES

    def __init__(self, halcomp, builder, useropts):
        self.stat = linuxcnc.stat()
        self.cmd = linuxcnc.command()
        self.pos = (0.0, 0.0)          # current X Ø, Z in work coordinates
        self.loading = False           # filling in widgets, not the user
        self._keep_text = False        # a mode typed in a box: keep its text
        self._hint = None              # a note for the status line after an edit
        self._saved_for_load = False   # LOAD saved the profile first
        self.armed = None              # (button, action, time) of a press to confirm
        self._job = None               # pending update of the preview
        self.contour = []              # G70 feed moves ((z, r), (z, r)) in mm
        self.rough = []                # G71/G72 feed moves
        self.opened = None             # (q, text) of the file in the editor, to see changes

        ini = self._ini()
        self.back_tool = False
        self.profile_dir, dir_note = None, None
        if ini:
            v = ini.find("DISPLAY", "BACK_TOOL_LATHE") or ""
            self.back_tool = v.strip().lower() in ("1", "true", "yes", "on")
            self.profile_dir, dir_note = self._find_profile_dir(ini)
        cw, ccw = "CW on screen", "CCW on screen"
        if not self.back_tool:
            cw, ccw = ccw, cw      # seen from -Y: G2 turns counter-clockwise on screen
        self.move_names = ["START", "G1 line", "G2 arc (%s)" % cw, "G3 arc (%s)" % ccw]

        state = self._load_state()
        self.q = state["q"]
        self.name = state["name"]
        self.rows = state["rows"]
        self.check = state["check"]
        self.sel = 0

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        # The row buttons are in gmoccapy's bottom button bar
        # (gmoccapy_user.py), so the hardware buttons below the screen work
        # for them: it pulses these pins.
        # LOAD saves the profile if it has changes, writes the program that
        # runs it and loads that in AUTO mode; the bar greys LOAD out while
        # ready is false.
        self.ready = None
        self.switching = False         # going through MANUAL on the way to AUTO
        self.load_delay = max(0.5, 3 * g7x_cycle.G7xCyclePanel._display_cycle_time())
        if halcomp is not None:
            self.ready = halcomp.newpin("ready", hal.Type.BOOL, hal.Dir.OUT)
            for name, handler in (("load", self._on_load),
                                  ("add", self._on_add), ("insert", self._on_insert),
                                  ("remove", self._on_remove), ("up", self._on_up),
                                  ("down", self._on_down), ("reverse", self._on_reverse)):
                pin = halcomp.newpin(name, hal.Type.BOOL, hal.Dir.IN)
                hal_glib.GPin(pin).connect("value_changed", self._on_cmd_pin, handler)

        root = builder.get_object("g7x_editor_root")
        root.set_name("g7x_editor")
        self._build(root)
        self._refresh_profiles()
        self._read_opened()
        self._fill_header()
        self._fill_list()
        self._select_row(0)
        root.show_all()
        if dir_note:
            self.status.set_text(dir_note)
        GLib.timeout_add(100, self._poll)

    # ------------------------------------------------------------------
    # configuration
    @staticmethod
    def _ini():
        path = os.environ.get("INI_FILE_NAME")
        if not path:
            return None
        try:
            return linuxcnc.ini(path)
        except Exception:
            return None

    @staticmethod
    def _find_profile_dir(ini):
        """The g7x_profiles directory of SUBROUTINE_PATH, made if missing.
        Returns (path or None, note for the status line or None)."""
        base = os.path.dirname(os.path.abspath(os.environ["INI_FILE_NAME"]))
        for entry in (ini.find("RS274NGC", "SUBROUTINE_PATH") or "").split(":"):
            entry = entry.strip()
            if os.path.basename(entry.rstrip("/")) != PROFILE_DIR_NAME:
                continue
            path = os.path.join(base, os.path.expanduser(entry))
            if os.path.isdir(path):
                return path, None
            try:
                os.makedirs(path)
            except OSError as e:
                return None, "Cannot make %s: %s" % (path, e)
            return path, ("Made %s: restart LinuxCNC once, so that the "
                          "interpreter finds the profiles there" % path)
        return None, ("No %s directory in [RS274NGC]SUBROUTINE_PATH: "
                      "profiles cannot be saved" % PROFILE_DIR_NAME)

    # ------------------------------------------------------------------
    # persistence of the work in progress
    def _default_rows(self):
        return [new_row(START, "22", "1"), new_row(LINE, "20", ""), new_row(LINE, "", "-20")]

    def _load_state(self):
        state = dict(q=self._free_q(), name="", rows=self._default_rows(),
                     check=dict(DEFAULT_CUT))
        try:
            with open(STORE) as f:
                saved = json.load(f)
            state["q"] = int(saved.get("q", state["q"]))
            state["name"] = str(saved.get("name", ""))
            rows = [new_row(**{k: r[k] for k in ROW_KEYS if k in r})
                    for r in saved.get("rows", [])]
            if len(rows) >= 1:
                rows[0]["g"] = START
                state["rows"] = rows
            state["check"].update({k: v for k, v in saved.get("check", {}).items()
                                   if k in state["check"]})
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return state

    def _save_state(self):
        try:
            with open(STORE, "w") as f:
                json.dump(dict(q=self.q, name=self.name, rows=self.rows,
                               check=self.check), f, indent=1)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # profile files
    def _path(self, q):
        return os.path.join(self.profile_dir, "%d.ngc" % q) if self.profile_dir else None

    def _profiles(self):
        """[(q, name)] of the profile files, by number."""
        out = []
        if not self.profile_dir:
            return out
        try:
            names = os.listdir(self.profile_dir)
        except OSError:
            return out
        for fn in names:
            m = re.fullmatch(r"(\d+)\.ngc", fn)
            if not m:
                continue
            name = ""
            try:
                with open(os.path.join(self.profile_dir, fn)) as f:
                    first = f.readline().strip()
                mm = re.fullmatch(r"\((.*)\)", first)
                if mm and not mm.group(1).startswith("G7x"):
                    name = mm.group(1)
            except OSError:
                pass
            out.append((int(m.group(1)), name))
        return sorted(out)

    def _free_q(self):
        used = {q for q, _n in self._profiles()} if getattr(self, "profile_dir", None) else set()
        q = 100
        while q in used:
            q += 1
        return q

    # ------------------------------------------------------------------
    # layout
    def _label(self, text, cls=None, xalign=0.0):
        lbl = Gtk.Label(label=text)
        lbl.set_xalign(xalign)
        if cls:
            lbl.get_style_context().add_class(cls)
        return lbl

    def _button(self, text, handler, tip=None):
        b = Gtk.Button(label=text)
        b.connect("clicked", handler)
        if tip:
            b.set_tooltip_text(tip)
        return b

    def _entry(self, width, handler):
        e = Gtk.Entry()
        e.set_width_chars(width)
        e.set_alignment(1.0)
        e.connect("changed", handler)
        e.connect("activate", self._on_activate)
        return e

    def _on_activate(self, entry):
        if entry in self._box_cycle():
            self._focus_box(entry, 1)
        else:
            entry.get_toplevel().child_focus(Gtk.DirectionType.TAB_FORWARD)

    def _box_cycle(self):
        """The boxes of the selected row that Tab goes through."""
        if self.sel == 0:
            return [self.e_x, self.e_z]
        boxes = [self.e_x, self.e_z]
        if self.rows[self.sel]["g"] in (CW, CCW):
            boxes.append(self.e_r)
        return boxes + [self.e_c]

    def _focus_box(self, entry, step):
        boxes = self._box_cycle()
        if entry in boxes:
            boxes[(boxes.index(entry) + step) % len(boxes)].grab_focus()

    # a letter typed first in a box switches its mode: U / X in the X box,
    # W / Z in the Z box, A / C / N in the corner size box, G in any of
    # them the move (G1, G2, G3).  Only as the
    # first character (at the start, or over the selected text), so that
    # expressions such as ROUND[..] or ABS[..] can still be typed after it.
    KEY_MODES = {"x": {"u": 1, "x": 0}, "z": {"w": 1, "z": 0},
                 "c": {"a": FILLET, "c": CHAMFER, "n": NONE}}

    def _on_box_key(self, entry, event):
        keyval = event.keyval
        if keyval in (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_KP_Up, Gdk.KEY_KP_Down):
            # the row above or below, its X box to type in
            j = self.sel + (-1 if keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up) else 1)
            if 0 <= j < len(self.rows):
                self._select_row(j)
                self.e_x.grab_focus()
            return True
        if keyval in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_KP_Tab):
            back = keyval == Gdk.KEY_ISO_Left_Tab or event.state & Gdk.ModifierType.SHIFT_MASK
            self._focus_box(entry, -1 if back else 1)
            return True
        if event.state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK):
            return False
        box = {self.e_x: "x", self.e_z: "z", self.e_c: "c", self.e_r: "r"}.get(entry)
        ch = chr(Gdk.keyval_to_unicode(keyval) or 0).lower()
        if box is None or self.sel == 0 or (ch != "g" and ch not in self.KEY_MODES.get(box, {})):
            return False
        sel = entry.get_selection_bounds()
        start = sel[0] if sel else entry.get_position()
        if start != 0:
            return False            # not the first character: type it
        if ch == "g":
            # G in any box of a move: G1 -> G2 -> G3 -> G1; the text stays
            g = self.rows[self.sel]["g"]
            self.c_move.set_active(LINE if g == CCW else g + 1)
            return True
        if sel:
            entry.delete_text(sel[0], sel[1])
        mode = self.KEY_MODES[box][ch]
        row = self.rows[self.sel]
        if box == "c":
            if row["corner"] == NONE and mode != NONE:
                row["c"] = ""       # the box was empty: a new size follows
            self.c_corner.set_active(mode)
        else:
            # the text stays as typed: U5 is an increment of 5
            self._keep_text = True
            (self.c_xm if box == "x" else self.c_zm).set_active(mode)
            self._keep_text = False
        entry.grab_focus_without_selecting()
        entry.set_position(-1)
        return True

    def _build(self, root):
        root.set_spacing(6)
        root.set_border_width(6)

        # header: number, name, the files
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top.pack_start(self._label("G7x PROFILE", "title"), False, False, 0)
        top.pack_start(self._label("Q"), False, False, 0)
        self.e_q = self._entry(6, self._on_header)
        top.pack_start(self.e_q, False, False, 0)
        top.pack_start(self._label("Name"), False, False, 0)
        self.e_name = Gtk.Entry()
        self.e_name.set_width_chars(18)
        self.e_name.connect("changed", self._on_header)
        top.pack_start(self.e_name, True, True, 0)
        self.c_open = Gtk.ComboBoxText()
        self.c_open.set_tooltip_text("Open a saved profile")
        self.c_open.connect("changed", self._on_open)
        top.pack_start(self.c_open, False, False, 0)
        self.b_new = self._button("NEW", self._on_new, "Start a new profile")
        self.b_save = self._button("SAVE", self._on_save, "Write the profile to <Q>.ngc")
        self.b_delete = self._button("DELETE", self._on_delete, "Delete the file <Q>.ngc")
        for b in (self.b_new, self.b_save, self.b_delete):
            b.set_size_request(90, -1)
            top.pack_start(b, False, False, 0)
        root.pack_start(top, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        root.pack_start(body, True, True, 0)

        # left: the rows, the editor of the selected row, the row buttons
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        body.pack_start(left, False, False, 0)
        self.store = Gtk.ListStore(str, str, str, str, str, str)
        self.view = Gtk.TreeView(model=self.store)
        for col, title in enumerate(["#", "Move", "X Ø", "Z", "R", "Corner"]):
            cell = Gtk.CellRendererText()
            if col in (COL_N, COL_X, COL_Z, COL_R):
                cell.set_property("xalign", 1.0)
            if col != COL_N:
                # a long expression is cut off, it does not widen the panel
                cell.set_property("ellipsize", Pango.EllipsizeMode.END)
            c = Gtk.TreeViewColumn(title, cell, text=col)
            c.set_min_width(40 if col == COL_N else 90)
            self.view.append_column(c)
        self.view.get_selection().connect("changed", self._on_row_selected)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_min_content_height(200)
        sw.add(self.view)
        left.pack_start(sw, True, True, 0)

        grid = Gtk.Grid(column_spacing=8, row_spacing=3)
        self.c_move = Gtk.ComboBoxText()
        for t in self.move_names:
            self.c_move.append_text(t)
        self.c_move.connect("changed", self._on_edit)
        self.e_x = self._entry(10, self._on_edit)
        self.e_z = self._entry(10, self._on_edit)
        self.e_r = self._entry(10, self._on_edit)
        self.c_corner = Gtk.ComboBoxText()
        for t in ("None", "Chamfer C", "Fillet A"):
            self.c_corner.append_text(t)
        self.c_corner.connect("changed", self._on_edit)
        self.e_c = self._entry(10, self._on_edit)
        self.e_c.set_placeholder_text("A / C + size")
        self.e_c.set_tooltip_text("Type A (fillet), C (chamfer) or N (none) first to "
                                  "pick the corner, then its size")
        self.e_x.set_tooltip_text("Type U first for an increment of the Ø, X for "
                                  "an absolute Ø")
        self.e_z.set_tooltip_text("Type W first for an increment, Z for an absolute Z")
        self.e_r.set_tooltip_text("Arc radius")
        for e in (self.e_x, self.e_z, self.e_r, self.e_c):
            e.set_tooltip_text(e.get_tooltip_text() + ".  Type G first to switch "
                               "between G1, G2 and G3")
        # Tab and Enter go X -> Z -> (R of an arc) -> corner size -> X;
        # Up and Down select the row above or below
        for e in (self.e_x, self.e_z, self.e_r, self.e_c):
            e.connect("key-press-event", self._on_box_key)
        self.l_row = self._label("", "help")
        grid.attach(self.l_row, 0, 0, 3, 1)
        # X or U (an increment of the Ø), Z or W (an increment)
        self.c_xm = Gtk.ComboBoxText()
        for t in ("X  Ø  (empty = same)", "U  Ø increment"):
            self.c_xm.append_text(t)
        self.c_xm.connect("changed", self._on_edit)
        self.c_zm = Gtk.ComboBoxText()
        for t in ("Z  (empty = same)", "W  increment"):
            self.c_zm.append_text(t)
        self.c_zm.connect("changed", self._on_edit)
        rows = [("Move", self.c_move, None), (self.c_xm, self.e_x, "x"),
                (self.c_zm, self.e_z, "z"), ("R  arc radius", self.e_r, None),
                ("Corner at the end", self.c_corner, None), ("Corner size", self.e_c, None)]
        for i, (prompt, w, teach) in enumerate(rows, 1):
            grid.attach(self._label(prompt) if isinstance(prompt, str) else prompt, 0, i, 1, 1)
            grid.attach(w, 1, i, 1, 1)
            if teach:
                t = Gtk.Button(label="◀ " + teach.upper())
                t.get_style_context().add_class("teach")
                t.set_tooltip_text("Take the current %s position" % teach.upper())
                t.connect("clicked", self._on_teach, w, teach)
                grid.attach(t, 2, i, 1, 1)
        left.pack_start(grid, False, False, 0)

        # ADD / INSERT / REMOVE / UP / DOWN / REVERSE are in gmoccapy's
        # bottom button bar (gmoccapy_user.py)

        # right: sketch, check settings, the subroutine, status
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        body.pack_start(right, True, True, 0)
        self.sketch = Gtk.DrawingArea()
        self.sketch.set_size_request(360, 200)
        self.sketch.connect("draw", self._on_draw)
        right.pack_start(self.sketch, True, True, 0)

        chk = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        chk.pack_start(self._label("Cycle"), False, False, 0)
        self.c_cycle = Gtk.ComboBoxText()
        self.c_cycle.append_text("G71 (passes along Z)")
        self.c_cycle.append_text("G72 (passes along X)")
        self.c_cycle.connect("changed", self._on_check)
        chk.pack_start(self.c_cycle, False, False, 0)
        self.e_d, self.e_i, self.e_e = (self._entry(5, self._on_check) for _i in range(3))
        for prompt, w, tip in (
                ("D", self.e_d, "Allowance across the passes"),
                ("I", self.e_i, "Depth of cut"),
                ("E", self.e_e, "Allowance on the walls the passes run into; "
                                "empty = D there too, negative cuts past them")):
            chk.pack_start(self._label(prompt), False, False, 0)
            w.set_tooltip_text(tip)
            chk.pack_start(w, False, False, 0)
        right.pack_start(chk, False, False, 0)
        # the rest of the program LOAD writes
        cut = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.e_f, self.e_ff, self.e_s, self.e_css = (self._entry(4, self._on_check)
                                                     for _i in range(4))
        for prompt, w, tip in (("F", self.e_f, "Rough feed, mm/rev"),
                               ("F fin", self.e_ff, "Finish feed, mm/rev"),
                               ("S", self.e_s, "RPM; the maximum RPM with CSS"),
                               ("CSS", self.e_css, "Constant surface speed, m/min; 0 = off")):
            cut.pack_start(self._label(prompt), False, False, 0)
            w.set_tooltip_text(tip)
            cut.pack_start(w, False, False, 0)
        self.c_comp = Gtk.ComboBoxText()
        self.c_comp.append_text("Comp G41/G42")
        self.c_comp.append_text("Comp off")
        self.c_comp.set_tooltip_text("Nose radius compensation of the G70 finish pass, "
                                     "with the R and Q of the loaded tool")
        self.c_comp.connect("changed", self._on_check)
        cut.pack_start(self.c_comp, False, False, 0)
        right.pack_start(cut, False, False, 0)

        # four lines: the file and its state, and the calls; the whole file
        # is in the tooltip, so the sketch gets the room
        self.gcode = self._label("", "gcode")
        self.gcode.set_selectable(True)
        self.gcode.set_lines(4)
        self.gcode.set_ellipsize(Pango.EllipsizeMode.END)
        right.pack_start(self.gcode, False, False, 0)

        self.status = self._label("", "status")
        self.status.set_line_wrap(True)
        right.pack_start(self.status, False, False, 0)

    # ------------------------------------------------------------------
    # filling in the widgets
    def _fill_header(self):
        self.loading = True
        self.e_q.set_text(str(self.q))
        self.e_name.set_text(self.name)
        self.c_cycle.set_active(0 if self.check["cycle"] == 71 else 1)
        self.e_d.set_text(self.check["d"])
        self.e_i.set_text(self.check["i"])
        self.e_e.set_text(self.check.get("e", ""))
        self.e_f.set_text(self.check["f"])
        self.e_ff.set_text(self.check["ff"])
        self.e_s.set_text(self.check["s"])
        self.e_css.set_text(self.check["css"])
        self.c_comp.set_active(self.check["comp"])
        self.loading = False

    def _refresh_profiles(self):
        self.loading = True
        self.c_open.remove_all()
        self.c_open.append_text("OPEN ...")
        self.open_list = self._profiles()
        for q, name in self.open_list:
            self.c_open.append_text("%d  %s" % (q, name) if name else str(q))
        self.c_open.set_active(0)
        self.loading = False

    def _row_texts(self, i, row):
        corner = ""
        if i and row["corner"] != NONE:
            corner = "%s%s" % (CORNER_WORD[row["corner"]], row["c"].strip())
        move = ["START", "G1", "G2", "G3"][START if i == 0 else row["g"]]
        r = row["r"].strip() if i and row["g"] in (CW, CCW) else ""
        if i and blank(row):
            return [str(i + 1), move, "", "", r, corner]
        def axis(key, inc):
            text = row[key].strip()
            if not text:
                return "="
            return inc + text if i and row.get(key + "m", 0) == 1 else text
        return [str(i + 1), move, axis("x", "U"), axis("z", "W"), r, corner]

    def _fill_list(self):
        self.loading = True
        self.store.clear()
        for i, row in enumerate(self.rows):
            self.store.append(self._row_texts(i, row))
        self.loading = False

    def _select_row(self, i):
        self.sel = max(0, min(i, len(self.rows) - 1))
        self.view.get_selection().select_path(Gtk.TreePath(self.sel))
        self.view.scroll_to_cell(Gtk.TreePath(self.sel), None, False, 0, 0)
        self._fill_editor()

    def _fill_editor(self):
        self.loading = True
        row = self.rows[self.sel]
        first = self.sel == 0
        self.l_row.set_text("Row %d: %s" % (self.sel + 1, "start point, the X and Z of the G7x cycle" if first
                                             else "move to the next point"))
        self.c_move.set_active(START if first else row["g"])
        self.c_move.set_sensitive(not first)
        self.c_xm.set_active(0 if first else row.get("xm", 0))
        self.c_zm.set_active(0 if first else row.get("zm", 0))
        self.c_xm.set_sensitive(not first)
        self.c_zm.set_sensitive(not first)
        self.e_x.set_text(row["x"])
        self.e_z.set_text(row["z"])
        self.e_r.set_text(row["r"])
        self.c_corner.set_active(NONE if first else row["corner"])
        self.c_corner.set_sensitive(not first)
        self.loading = False
        self._sensitivity()
        self._update()

    def _sensitivity(self):
        row = self.rows[self.sel]
        first = self.sel == 0
        loading, self.loading = self.loading, True
        self.e_r.set_sensitive(not first and row["g"] in (CW, CCW))
        # open without a corner too, so that A or C can be typed in it
        self.e_c.set_sensitive(not first)
        self.e_c.set_text(row["c"] if row["corner"] != NONE else "")
        self.loading = loading

    # ------------------------------------------------------------------
    # user input
    def _on_row_selected(self, selection):
        if self.loading:
            return
        model, it = selection.get_selected()
        if it is not None:
            self.sel = model.get_path(it).get_indices()[0]
            self._fill_editor()
            if self.view.is_focus():
                # the user picked another row in the list: edit its X, once
                # the list has finished with the click or key
                GLib.idle_add(lambda: self.e_x.grab_focus() and False)

    def _on_edit(self, widget):
        if self.loading:
            return
        row = self.rows[self.sel]
        if widget is self.c_move and self.sel > 0 and widget.get_active() >= 0:
            if widget.get_active() == START:
                # only the first row is the start
                self.loading = True
                widget.set_active(row["g"])
                self.loading = False
                return
            row["g"] = widget.get_active()
            self._sensitivity()
        elif widget is self.c_corner and self.sel > 0 and widget.get_active() >= 0:
            row["corner"] = widget.get_active()
            self._sensitivity()
        elif widget in (self.c_xm, self.c_zm) and self.sel > 0 and widget.get_active() >= 0:
            axis = "x" if widget is self.c_xm else "z"
            mode = widget.get_active()
            # keep the point: rewrite the value as an increment or absolute
            try:
                pts = resolve(self.rows)
            except ValueError:
                pts = None
            if (pts and row[axis].strip() and not _has_ang(row[axis])
                    and mode != row.get(axis + "m", 0) and not self._keep_text):
                value = pts[self.sel][axis] - (pts[self.sel - 1][axis] if mode == 1 else 0)
                row[axis] = _n(round(value, 4))
                self.loading = True
                (self.e_x if axis == "x" else self.e_z).set_text(row[axis])
                self.loading = False
            row[axis + "m"] = mode
        elif widget is self.e_x:
            row["x"] = widget.get_text()
        elif widget is self.e_z:
            row["z"] = widget.get_text()
        elif widget is self.e_r:
            row["r"] = widget.get_text()
        elif widget is self.e_c:
            row["c"] = widget.get_text()
            if row["corner"] == NONE and row["c"].strip():
                self._hint = "No corner: type A (fillet) or C (chamfer) in front of the size"
        it = self.store.get_iter(Gtk.TreePath(self.sel))
        for col, text in enumerate(self._row_texts(self.sel, row)):
            self.store.set_value(it, col, text)
        self._changed()
        if self._hint and not self.status.get_text():
            self.status.set_text(self._hint)
        self._hint = None

    def _on_header(self, widget):
        if self.loading:
            return
        self.name = self.e_name.get_text()
        try:
            q = int(self.e_q.get_text().strip())
            if q > 0:
                self.q = q
        except ValueError:
            pass
        self._changed()

    def _on_check(self, widget):
        if self.loading:
            return
        self.check = dict(cycle=71 if self.c_cycle.get_active() == 0 else 72,
                          d=self.e_d.get_text(), i=self.e_i.get_text(),
                          e=self.e_e.get_text(), f=self.e_f.get_text(), ff=self.e_ff.get_text(),
                          s=self.e_s.get_text(), css=self.e_css.get_text(),
                          comp=max(self.c_comp.get_active(), 0))
        self._changed()

    def _on_teach(self, button, entry, axis):
        value = self.pos[0] if axis == "x" else self.pos[1]
        if self.sel > 0 and self.rows[self.sel].get(axis + "m", 0) == 1:
            # U / W: the increment from the point before
            try:
                prev = resolve(self.rows)[self.sel - 1]
            except ValueError as e:
                self.status.set_text("U / W need the rows before: %s" % e)
                return
            value -= prev[axis]
        entry.set_text(_n(round(value, 4)))

    def _changed(self):
        self._disarm()
        self._save_state()
        self._update()

    def _edit_rows(self, rows, sel):
        self._disarm()
        self.rows = rows
        self.rows[0]["g"] = START
        self.rows[0]["corner"] = NONE
        self._fill_list()
        self._select_row(sel)
        self._save_state()

    def _on_cmd_pin(self, pin, handler):
        """A button of gmoccapy's bar was pressed: its pin went true."""
        if pin.get():
            handler(None)

    def _on_add(self, b):
        rows = list(self.rows)
        rows.insert(self.sel + 1, new_row())
        self._edit_rows(rows, self.sel + 1)
        self.e_x.grab_focus()

    def _on_insert(self, b):
        rows = list(self.rows)
        at = max(self.sel, 1)       # nothing goes before the start point
        rows.insert(at, new_row())
        self._edit_rows(rows, at)

    def _on_remove(self, b):
        if self.sel == 0:
            self.status.set_text("The start point cannot be removed")
            return
        if len(self.rows) <= 3:
            self.status.set_text("A profile needs at least two moves")
            return
        rows = list(self.rows)
        del rows[self.sel]
        self._edit_rows(rows, min(self.sel, len(rows) - 1))

    def _move(self, d):
        j = self.sel + d
        if not 1 <= j < len(self.rows) or self.sel == 0:
            return          # the start point stays the first row
        try:
            pts = resolve(self.rows)
        except ValueError as e:
            self.status.set_text(str(e))
            return
        rows = [dict(r) for r in self.rows]
        # write both axes, so the rows keep their points when they swap: the
        # two rows and the next move after them
        after = [k for k in range(max(self.sel, j) + 1, len(rows)) if not pts[k]["skip"]]
        for k in [self.sel, j] + after[:1]:
            if not pts[k]["skip"]:
                rows[k].update(x=_n(pts[k]["x"]), z=_n(pts[k]["z"]), xm=0, zm=0)
        rows[self.sel], rows[j] = rows[j], rows[self.sel]
        self._edit_rows(rows, j)

    def _on_up(self, b):
        self._move(-1)

    def _on_down(self, b):
        self._move(1)

    def _on_reverse(self, b):
        try:
            rows = reverse_rows(self.rows)
        except ValueError as e:
            self.status.set_text(str(e))
            return
        self._edit_rows(rows, 0)
        self.status.set_text("Reversed: the profile now starts at the other end; "
                             "move the start point there")

    # two presses to confirm DELETE, OPEN over unsaved changes, SAVE over another file
    def _arm(self, button, action, text):
        self._disarm()
        self.armed = (button, action, time.monotonic())
        if button:
            button.get_style_context().add_class("armed")
        self.status.set_text(text)

    def _disarm(self):
        if self.armed and self.armed[0]:
            self.armed[0].get_style_context().remove_class("armed")
        self.armed = None

    def _confirmed(self, button, action):
        return (self.armed is not None and self.armed[:2] == (button, action)
                and time.monotonic() - self.armed[2] < 5)

    def _modified(self):
        """True when the editor holds something its file does not."""
        try:
            text = "\n".join(sub_lines(self.q, self.name, self.rows, self.check)) + "\n"
        except ValueError:
            return True
        return self.opened != (self.q, text)

    def _read_opened(self):
        """At start-up: the file of Q, if there is one, is the one in the
        editor (the work in progress may differ from it)."""
        self.opened = None
        path = self._path(self.q)
        if path and os.path.exists(path):
            try:
                with open(path) as f:
                    self.opened = (self.q, f.read())
            except OSError:
                pass

    def _on_new(self, b):
        if self._modified() and not self._confirmed(b, "new"):
            self._arm(b, "new", "The profile has unsaved changes: press NEW again to drop them")
            return
        self._disarm()
        self.q, self.name = self._free_q(), ""
        self._fill_header()
        self.opened = None
        self._edit_rows(self._default_rows(), 0)
        self.status.set_text("New profile %d" % self.q)

    def _on_open(self, combo):
        if self.loading or combo.get_active() <= 0:
            return
        q = self.open_list[combo.get_active() - 1][0]
        if self._modified() and not self._confirmed(None, ("open", q)):
            self._arm(None, ("open", q), "The profile has unsaved changes: "
                      "pick %d again to drop them and open it" % q)
            self._refresh_profiles()
            return
        self._disarm()
        try:
            with open(self._path(q)) as f:
                text = f.read()
            fq, name, rows, settings = parse_sub(text)
            if fq != q:
                raise ValueError("the file holds o%d, not o%d" % (fq, q))
            if len(rows) < 2:
                raise ValueError("it has fewer than two moves")
        except (OSError, ValueError) as e:
            self.status.set_text("Cannot open %d.ngc: %s" % (q, e))
            self._refresh_profiles()
            return
        self.q, self.name = q, name
        self.check = dict(self.check, **settings)
        self._fill_header()
        self.opened = (q, text)
        self._edit_rows(rows, 0)
        self._refresh_profiles()
        self.status.set_text("Opened %s" % self._path(q))

    def _save_target(self):
        """(q, path, text) of SAVE: Q from its box.  Raises ValueError."""
        if not self.profile_dir:
            raise ValueError("No %s directory in SUBROUTINE_PATH" % PROFILE_DIR_NAME)
        try:
            q = int(self.e_q.get_text().strip())
            if q <= 0:
                raise ValueError
        except ValueError:
            raise ValueError("Q must be a whole number larger than 0")
        self.q = q
        text = "\n".join(sub_lines(q, self.name, self.rows, self.check)) + "\n"
        return q, self._path(q), text

    def _overwrites(self, q, path):
        """True when saving as q replaces a file that is not the one opened."""
        return os.path.exists(path) and (self.opened is None or self.opened[0] != q)

    def _finish_check(self):
        if self._job:
            # the check of the last change has not run yet
            GLib.source_remove(self._job)
            self._run_check()

    def _write(self, q, path, text):
        """Write the profile file; True when it was written."""
        try:
            with open(path + ".tmp", "w") as f:
                f.write(text)
            os.replace(path + ".tmp", path)
        except OSError as e:
            self.status.set_text("Cannot write %s: %s" % (path, e))
            return False
        self.opened = (q, text)
        self._refresh_profiles()
        self._save_state()
        self._update()
        self.status.set_text("Saved %s" % path)
        return True

    def _on_save(self, b):
        try:
            q, path, text = self._save_target()
        except ValueError as e:
            self.status.set_text("Not saved: %s" % e)
            return
        self._finish_check()
        if self.preview_error and not self._confirmed(b, ("err", q)):
            self._arm(b, ("err", q), "The check gave an error (%s): press SAVE again "
                      "to save it anyway" % self.preview_error)
            return
        if self._overwrites(q, path) and not self._confirmed(b, ("over", q)):
            self._arm(b, ("over", q), "%d.ngc already exists: press SAVE again to "
                      "overwrite it" % q)
            return
        self._disarm()
        self._write(q, path, text)

    def _on_delete(self, b):
        path = self._path(self.q)
        if not path or not os.path.exists(path):
            self.status.set_text("There is no file %d.ngc" % self.q)
            return
        if not self._confirmed(b, ("del", self.q)):
            self._arm(b, ("del", self.q), "Press DELETE again to delete %s" % path)
            return
        self._disarm()
        try:
            os.remove(path)
        except OSError as e:
            self.status.set_text("Cannot delete %s: %s" % (path, e))
            return
        if self.opened and self.opened[0] == self.q:
            self.opened = None
        self._refresh_profiles()
        self._update()
        self.status.set_text("Deleted %s; the profile is still in the editor" % path)

    # ------------------------------------------------------------------
    # the subroutine, the call and the check by the interpreter
    def _cut(self):
        return check_cut(self.check)

    def _wcs(self):
        try:
            return WCS[self.stat.g5x_index - 1]
        except (AttributeError, IndexError, TypeError):
            return "54"

    preview_error = None

    def _update(self):
        """Show the subroutine and the calls, and check them (later)."""
        self.preview_error = None
        try:
            pts = resolve(self.rows)
            lines = sub_lines(self.q, self.name, self.rows, self.check)
        except ValueError as e:
            self.gcode.set_text("")
            self.status.set_text(str(e))
            self.preview_error = str(e)
            self.contour, self.rough = [], []
            self.sketch.queue_draw()
            return
        calls = []
        try:
            prog = program_lines(self.q, self.name, pts, self._cut())
            calls = [l for l in prog if re.search(r"G7[012] Q", l)]
        except ValueError as e:
            self.status.set_text(str(e))
        where = self._path(self.q) or "%d.ngc" % self.q
        path = self._path(self.q)
        if not self._modified():
            state = "saved"
        elif self.opened is None and not (path and os.path.exists(path)):
            state = "not saved"
        elif self.opened is None or self.opened[0] != self.q:
            state = "not saved; SAVE overwrites %d.ngc" % self.q
        else:
            state = "changed, not saved"
        self.gcode.set_text("(%s: %s)\n(call it with, e.g.:)\n%s"
                            % (where, state, "\n".join(calls)))
        self.gcode.set_tooltip_text("\n".join(lines))
        if not (self.armed and self.status.get_text()):
            self.status.set_text("")
        if self._job:
            GLib.source_remove(self._job)
        self._job = GLib.timeout_add(250, self._run_check)
        self.sketch.queue_draw()

    def _run_check(self):
        self._job = None
        self.contour, self.rough = [], []
        if gcode is None:
            return False
        try:
            pts = resolve(self.rows)
            sub = sub_lines(self.q, self.name, self.rows, self.check)
            cut = self._cut()
        except ValueError:
            return False
        # the program LOAD writes, with the subroutine as it is in the
        # editor, each cycle on its own: the finish pass with the nose
        # radius compensation of the loaded tool
        def run(part):
            return self._parse(program_lines(self.q, self.name, pts, cut, self._wcs(),
                                             part=part, sub=sub)[:-1])
        self.contour, err1 = run("finish")
        self.rough, err2 = run("rough")
        err = (err1 and "G70: %s" % err1) or (err2 and "G%d: %s" % (cut["cycle"], err2))
        if err:
            self.preview_error = err
            if not self.armed:
                self.status.set_text("Check: %s" % err)
        self.sketch.queue_draw()
        return False

    def _parse(self, lines):
        try:
            os.makedirs(RUN_DIR, exist_ok=True)
            name = os.path.join(RUN_DIR, "check.ngc")
            with open(name, "w") as f:
                f.write("\n".join(lines) + "\nM2\n")
            canon = g7x_cycle._PathCanon(self.stat, os.path.join(RUN_DIR, "check.var"))
            result, _seq = gcode.parse(name, canon, "G21", "G18")
        except Exception as e:      # never let the check break the panel
            return [], str(e)
        mm = 25.4
        path = [((a[2] * mm, a[0] * mm), (b[2] * mm, b[0] * mm)) for a, b in canon.feeds]
        err = gcode.strerror(result) if result > gcode.MIN_ERROR else None
        return path, err

    # ------------------------------------------------------------------
    # machine position, for the teach buttons and the sketch
    def _poll(self):
        try:
            self.stat.poll()
        except linuxcnc.error:
            return True
        s = self.stat
        x = s.actual_position[0] - s.g5x_offset[0] - s.g92_offset[0] - s.tool_offset[0]
        z = s.actual_position[2] - s.g5x_offset[2] - s.g92_offset[2] - s.tool_offset[2]
        x *= 2
        if s.tool_in_spindle != getattr(self, "_drawn_tool", None):
            self._drawn_tool = s.tool_in_spindle     # another tool shape
            self.sketch.queue_draw()
        if (round(x, 3), round(z, 3)) != (round(self.pos[0], 3), round(self.pos[1], 3)):
            self.pos = (x, z)
            self.sketch.queue_draw()
        if self.armed and time.monotonic() - self.armed[2] > 5:
            self._disarm()
            self.status.set_text("")
        if self.ready is not None:
            self.ready.set(not self.switching and self._ready() is None)
        return True

    def _ready(self):
        s = self.stat
        if s.task_state != linuxcnc.STATE_ON:
            return "Machine is not on"
        if not all(s.homed[j] for j in range(s.joints)):
            return "Machine is not homed"
        if s.interp_state != linuxcnc.INTERP_IDLE:
            return "A program is running"
        return None

    # LOAD: write the program, load it in AUTO mode; cycle start runs it
    def _on_load(self, b):
        try:
            self.stat.poll()
        except linuxcnc.error:
            pass
        err = self._ready()
        if err:
            self.status.set_text("Not loaded: %s" % err)
            return
        # the program calls <Q>.ngc: save the profile first when it has
        # changes.  One second press confirms everything: a check error and
        # overwriting another file.
        save = self._modified()
        try:
            if save:
                q, spath, text = self._save_target()
            pts = resolve(self.rows)
            lines = program_lines(self.q, self.name, pts, self._cut(), self._wcs())
        except ValueError as e:
            self.status.set_text("Not loaded: %s" % e)
            return
        self._finish_check()
        doubts = []
        if self.preview_error:
            doubts.append("the check gave an error (%s)" % self.preview_error)
        if save and self._overwrites(q, spath):
            doubts.append("saving overwrites %d.ngc" % q)
        if doubts and not self._confirmed(None, ("load", self.q)):
            self._arm(None, ("load", self.q), "%s: press LOAD again to %sload it anyway"
                      % ("; ".join(doubts).capitalize(), "save and " if save else ""))
            return
        self._disarm()
        if save and not self._write(q, spath, text):
            return
        self._saved_for_load = save
        # the name that is not loaded now, so gmoccapy reloads its preview
        path = LOAD_FILES[1] if self.stat.file == LOAD_FILES[0] else LOAD_FILES[0]
        try:
            os.makedirs(RUN_DIR, exist_ok=True)
            with open(path, "w") as f:
                f.write("\n".join(lines) + "\n")
        except OSError as e:
            self.status.set_text("Cannot write %s: %s" % (path, e))
            return
        if self.stat.task_mode == linuxcnc.MODE_AUTO:
            # gmoccapy shows its AUTO page only when the mode changes to
            # AUTO: go through MANUAL, and give it time to see that
            self.cmd.mode(linuxcnc.MODE_MANUAL)
            self.cmd.wait_complete()
            self.switching = True
            self.status.set_text("Switching to AUTO")
            GLib.timeout_add(int(self.load_delay * 1000), self._open_program, path)
        else:
            self._open_program(path)

    def _open_program(self, path):
        self.switching = False
        self.cmd.mode(linuxcnc.MODE_AUTO)
        self.cmd.wait_complete()
        self.cmd.program_open(path)
        self.status.set_text("Profile %d %sloaded: cycle start runs it"
                             % (self.q, "saved and " if self._saved_for_load else ""))
        return False

    # ------------------------------------------------------------------
    # sketch: Z to the right, X (radius) up for a back tool lathe, down for
    # a front tool lathe, as gmoccapy's preview
    def _polyline(self, pts):
        """The rows as (z, r) points, arcs as segments, without corners;
        and the index in it where each row ends."""
        line, ends = [(pts[0]["z"], pts[0]["x"] / 2)], [0]
        for p in pts[1:]:
            a, b = line[-1], (p["z"], p["x"] / 2)
            if p["skip"]:
                pass
            elif p["r"] is not None:
                line += g7x_cycle.G7xCyclePanel._arc(a, b, p["r"], p["g"] == CW)[1:]
            else:
                line.append(b)
            ends.append(len(line) - 1)
        return line, ends

    def _on_draw(self, area, cr):
        w, h = area.get_allocated_width(), area.get_allocated_height()
        cr.set_source_rgb(0.08, 0.08, 0.08)
        cr.paint()
        try:
            pts = resolve(self.rows)
        except ValueError:
            pts = None
        line, ends = self._polyline(pts) if pts else ([], [])
        start = (pts[0]["z"], pts[0]["x"] / 2) if pts else None
        allp = (line + [(0.0, 0.0)] + [p for s in self.rough + self.contour for p in s]
                + ([start] if start else []))
        zl = [p[0] for p in allp]
        rl = [p[1] for p in allp]
        span = max(max(zl) - min(zl), max(rl) - min(rl), 1.0)
        zmin, zmax = min(zl) - 0.08 * span, max(zl) + 0.08 * span
        rmin, rmax = min(rl) - 0.08 * span, max(rl) + 0.08 * span
        sc = min((w - 20) / (zmax - zmin), (h - 20) / (rmax - rmin))
        ox = w / 2 - sc * (zmin + zmax) / 2
        ys = -1 if self.back_tool else 1
        oy = h / 2 - ys * sc * (rmin + rmax) / 2

        def tr(p):
            return ox + sc * p[0], oy + ys * sc * p[1]

        cr.set_source_rgb(0.4, 0.4, 0.4)
        cr.set_dash([6, 4])
        cr.move_to(0, oy)
        cr.line_to(w, oy)
        cr.stroke()
        cr.set_dash([])
        # roughing passes
        if self.rough:
            cr.set_source_rgba(0.9, 0.6, 0.1, 0.8)
            cr.set_line_width(1)
            for a, b in self.rough:
                cr.move_to(*tr(a))
                cr.line_to(*tr(b))
            cr.stroke()
        # the profile: as the interpreter finishes it (corners included),
        # or the rows without corners when it cannot
        cr.set_source_rgb(0.5, 0.9, 0.5)
        cr.set_line_width(2.5)
        if self.contour:
            for a, b in self.contour:
                cr.move_to(*tr(a))
                cr.line_to(*tr(b))
            cr.stroke()
        elif line:
            cr.move_to(*tr(line[0]))
            for p in line[1:]:
                cr.line_to(*tr(p))
            cr.stroke()
        # the selected row
        if line and self.sel < len(ends):
            cr.set_source_rgb(1.0, 0.95, 0.3)
            cr.set_line_width(4)
            if self.sel == 0 or pts[self.sel]["skip"]:
                # the start point, or where a blank row would start
                x, y = tr(line[ends[self.sel]])
                cr.arc(x, y, 7, 0, 2 * math.pi)
            else:
                seg = line[ends[self.sel - 1]:ends[self.sel] + 1]
                cr.move_to(*tr(seg[0]))
                for p in seg[1:]:
                    cr.line_to(*tr(p))
            cr.stroke()
        # row numbers at the points
        cr.set_font_size(12)
        for i, k in enumerate(ends):
            if pts[i]["skip"]:
                continue
            x, y = tr(line[k])
            cr.set_source_rgb(0.85, 0.85, 0.85)
            cr.arc(x, y, 3, 0, 2 * math.pi)
            cr.fill()
            cr.move_to(x + 5, y - 5)
            cr.show_text(str(i + 1))
        # the start point, and the move from it to the profile (rapid in G70)
        if start and len(line) >= 2:
            cr.set_source_rgb(0.4, 0.7, 1.0)
            cr.set_line_width(1.5)
            cr.set_dash([4, 4])
            cr.move_to(*tr(line[0]))
            cr.line_to(*tr(line[1]))
            cr.stroke()
            cr.set_dash([])
        if start:
            x, y = tr(start)
            cr.set_source_rgb(0.4, 0.7, 1.0)
            cr.set_line_width(1.5)
            cr.move_to(x - 6, y - 6)
            cr.line_to(x + 6, y + 6)
            cr.move_to(x - 6, y + 6)
            cr.line_to(x + 6, y - 6)
            cr.stroke()
        if len(line) >= 2:
            (x1, y1), (x2, y2) = tr(line[0]), tr(line[1])
            L = math.hypot(x2 - x1, y2 - y1)
            if L > 1:
                ux, uy = (x2 - x1) / L, (y2 - y1) / L
                mx, my = x1 + ux * min(L / 2, 30), y1 + uy * min(L / 2, 30)
                cr.set_source_rgb(0.5, 0.9, 0.5)
                cr.move_to(mx + 9 * ux, my + 9 * uy)
                cr.line_to(mx - 5 * ux - 5 * uy, my - 5 * uy + 5 * ux)
                cr.line_to(mx - 5 * ux + 5 * uy, my - 5 * uy - 5 * ux)
                cr.close_path()
                cr.fill()
        # the loaded tool at its position, drawn like gremlin draws a lathe
        # tool (flanks scaled to the profile); it is not zoomed for: outside
        # the view it is not seen
        tool = (self.pos[1], self.pos[0] / 2)
        cspan = max(max(zl) - min(zl), max(rl) - min(rl), 1.0)
        shape = g7x_cycle.G7xCyclePanel._tool_shape(
            self, min(9.525 * (self.stat.linear_units or 1.0), cspan / 8))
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
            cr.line_to(x + 7, y + ys * 12)
            cr.line_to(x - 7, y + ys * 12)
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
        cr.move_to(bx + 33, by + 4)
        cr.show_text("Z+")
        cr.move_to(bx + 4, by + ys * 30 + (10 if ys > 0 else 0))
        cr.show_text("X+")
        # legend
        cr.set_font_size(11)
        for k, (rgb, text) in enumerate((((0.5, 0.9, 0.5), "profile (G70)"),
                                         ((0.9, 0.6, 0.1), "roughing (G%d)" % self.check["cycle"]),
                                         ((0.4, 0.7, 1.0), "X start point"))):
            cr.set_source_rgb(*rgb)
            cr.move_to(w - 130, 16 + 15 * k)
            cr.show_text(text)


def get_handlers(halcomp, builder, useropts):
    return [G7xEditorPanel(halcomp, builder, useropts)]
