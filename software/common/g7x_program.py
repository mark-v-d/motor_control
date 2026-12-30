#!/usr/bin/env python3
"""
G7x_program: put a lathe program together from steps.

A program is a list of steps, run from top to bottom:
    TOOL     tool change: M5, T<n> M6 G43
    GO TO    a rapid (or feed) move to X Ø and Z
    G7x      a profile of the G7x_editor tab (<Q>.ngc): G71/G72 roughing
             and/or the G70 finish pass, with the settings saved in the
             profile file
    THREAD   G76 threading, o<g7x_cycle_thread> as in G7x_cycle
    DRILL    peck drilling on the centre line, o<g7x_cycle_drill>
    GROOVE   plunge grooving, o<g7x_cycle_groove>
    CODE     a block of g-code, written as typed
SAVE writes <name>.ngc in [DISPLAY]PROGRAM_PREFIX (~/nc_files), an ordinary
program that gmoccapy can open and run.  The settings of each step are kept
in "; G7x step:" comments of the file, so OPEN reads the program back;
changes made to the file by hand are lost then.  A G7x step calls the
profile <Q>.ngc, but its start point and cycle settings are copied into the
program: after the profile is changed in G7x_editor, SAVE the program again
(the state line says "changed").

The sketch shows the tool path as the interpreter runs the whole program
(rapids dashed), the selected step highlighted; an error is reported with
the step it is in.  LOAD loads the program (as it is in the panel, saved or
not) in AUTO mode; cycle start runs it.

Load it in the INI file:
    EMBED_TAB_NAME = G7x_program
    EMBED_TAB_LOCATION = ntb_user_tabs
    EMBED_TAB_COMMAND = gladevcp -x {XID} -u ../common/g7x_program.py ../common/g7x_program.glade
The buttons are in gmoccapy's bottom bar (gmoccapy_user.py).
"""

import copy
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
import g7x_cycle        # noqa: E402  the cycles, thread sizes, the interpreter preview
import g7x_editor       # noqa: E402  the profiles and their programs

gcode = g7x_cycle.gcode
EVENTS = g7x_cycle.EVENTS
_n = g7x_editor._n

STORE = os.path.join(os.getcwd(), "g7x_program.json")
RUN_DIR = os.path.join(tempfile.gettempdir(), "g7x_program")
# the programs LOAD writes, two names used in turn: gmoccapy only reloads
# its preview when the loaded file name changes
LOAD_FILES = [os.path.join(RUN_DIR, "g7x_program_%s.ngc" % n) for n in "ab"]

# the comments that keep the program and its steps in the file; a JSON
# text longer than CHUNK goes on "; G7x +:" lines (the interpreter
# refuses lines of 255 characters or more)
PROGRAM_TAG = "; G7x program: "
STEP_TAG = "; G7x step: "
MORE_TAG = "; G7x +: "
CHUNK = 180

# field kinds besides those of g7x_cycle (NUM, XPOS, ZPOS, OPT, THREAD, list)
THREAD = g7x_cycle.THREAD
TOOL = "tool"           # tool number, picked from the tool table
PROFILE = "profile"     # Q of a G7x_editor profile
TEXT = "text"           # a line of text
CODE = "code"           # lines of g-code

KINDS = ["tool", "goto", "g7x", "thread", "drill", "groove", "code"]
# "empty": a step that ADD or INSERT made, its kind not picked yet; it
# writes nothing
TITLES = {"empty": "-", "tool": "TOOL", "goto": "GO TO", "g7x": "G7x", "thread": "THREAD",
          "drill": "DRILL", "groove": "GROOVE", "code": "CODE"}
PARTS = ["Rough G71/G72 + finish G70", "Rough G71/G72 only", "Finish G70 only"]
PART_NAMES = ["all", "rough", "finish"]

FIELDS = {
    "tool": [("t", "Tool", TOOL, "1")],
    "goto": EVENTS["goto"]["fields"],
    "g7x": [("q", "Profile  Q", PROFILE, ""),
            ("part", "Cycles", PARTS, 0)],
    "thread": EVENTS["thread"]["fields"],
    "drill": EVENTS["drill"]["fields"],
    "groove": EVENTS["groove"]["fields"],
    "empty": [],
    "code": [("title", "Title", TEXT, ""),
             ("code", "G-code", CODE, "")],
}

HELP = {
    "empty": "A new step: pick its kind with the buttons above.",
    "tool": "Stops the spindle and changes the tool: T<n> M6 G43.\n"
            "Add a GO TO before it to a safe tool change position.",
    "goto": "A move to X Ø and Z.  Feed 0 = rapid.",
    "g7x": "A profile of the G7x_editor tab: its start point and cycle\n"
           "settings (D, I, E, F, S, comp) are those saved in <Q>.ngc.\n"
           "Rough and finish can be separate steps, each with its own tool.",
    "code": "G-code, written into the program as typed.\n"
            "Do not end the program here (M2 / M30).",
}
for _k in ("thread", "drill", "groove"):
    HELP[_k] = EVENTS[_k]["help"]


def default_values(kind):
    """The values of a new step: box texts, choices as numbers."""
    out = {}
    for key, _prompt, f, default in FIELDS[kind]:
        if isinstance(f, list):
            out[key] = int(default)
        elif default is None:
            out[key] = ""
        elif isinstance(default, float):
            out[key] = g7x_cycle.G7xCyclePanel._fmt(default)
        else:
            out[key] = str(default)
    return out


def new_step(kind, values=None):
    v = default_values(kind)
    v.update({k: x for k, x in (values or {}).items() if k in v})
    return dict(kind=kind, v=v)


def clean_step(step):
    """A step as read from a file or the store, or None if it is not one."""
    if not isinstance(step, dict) or step.get("kind") not in FIELDS:
        return None
    s = new_step(step["kind"])
    for key, _prompt, f, _d in FIELDS[s["kind"]]:
        x = (step.get("v") or {}).get(key)
        if x is None:
            continue
        if isinstance(f, list):
            try:
                x = int(x)
            except (TypeError, ValueError):
                continue
            if 0 <= x < len(f):
                s["v"][key] = x
        else:
            s["v"][key] = str(x)
    return s


def tool_number(text):
    m = re.match(r"\s*T?\s*(\d+)", text or "", re.I)
    return int(m.group(1)) if m else None


def _one_line(text):
    return re.sub(r"\s+", " ", text).strip().replace("(", "[").replace(")", "]")


def summary(step, tools=None, profiles=None):
    """A short description of a step, for the list."""
    k, v = step["kind"], step["v"]
    try:
        if k == "empty":
            return "(pick a kind)"
        if k == "tool":
            t = tool_number(v["t"])
            name = (tools or {}).get(t, "")
            return ("T%s  %s" % (t, name)).strip() if t is not None else "?"
        if k == "goto":
            how = "rapid" if not _num_or(v["feed"]) else "F%s" % v["feed"].strip()
            return "X%s Z%s  %s, %s" % (v["x"].strip(), v["z"].strip(),
                                        ["X then Z", "Z then X", "together"][v["order"]], how)
        if k == "g7x":
            name = (profiles or {}).get(_q(v["q"]), "")
            return ("Q%s %s" % (v["q"].strip(), name)).strip() + "  " + ["rough + finish",
                                                                          "rough", "finish"][v["part"]]
        if k == "thread":
            return "%s %s  Z%s .. %s" % (v["size"].strip() or "Ø%s P%s" % (v["d"], v["pitch"]),
                                         ["ext", "int"][v["type"]], v["zb"], v["ze"])
        if k == "drill":
            return "Z%s .. %s  peck %s" % (v["zb"], v["ze"], v["peck"])
        if k == "groove":
            return "Ø%s > %s  Z%s  W%s" % (v["xb"], v["xe"], v["z"], v["w"])
        if k == "code":
            if v["title"].strip():
                return v["title"].strip()
            first = [ln.strip() for ln in v["code"].splitlines() if ln.strip()]
            return first[0] if first else "(empty)"
    except (KeyError, IndexError, TypeError):
        pass
    return ""


def _num_or(text, default=0.0):
    try:
        return g7x_editor.ngc_value(text)[0] if str(text).strip() else default
    except ValueError:
        return default


def _q(text):
    try:
        return int(str(text).strip())
    except ValueError:
        return None


OPT_KIND = g7x_cycle.OPT


def _values(kind, v, n):
    """The step's values as numbers (choices and the thread size as they
    are).  Raises ValueError."""
    out = {}
    for key, prompt, f, _d in FIELDS[kind]:
        x = v[key]
        if isinstance(f, list) or f in (THREAD, TEXT, CODE, TOOL, PROFILE):
            out[key] = x
        elif f == OPT_KIND and not x.strip():
            out[key] = None
        else:
            if not x.strip():
                raise ValueError("Step %d: %s is empty" % (n, prompt.strip()))
            try:
                out[key] = g7x_editor.ngc_value(x)[0]
            except ValueError as e:
                raise ValueError("Step %d: %s '%s': %s" % (n, prompt.strip(), x.strip(), e))
    return out


def call_line(kind, vals):
    """o<g7x_cycle_...> call [..] of a cycle, as G7x_cycle writes it."""
    fmt = g7x_cycle.G7xCyclePanel._fmt
    args = []
    for a in EVENTS[kind]["args"]:
        if a.startswith("@"):
            x = float(a[1:])
        elif a.startswith("!"):
            x = 0 if vals[a[1:]] else 1     # choice 0 = on
        elif a.endswith("+2"):
            x = vals[a[:-2]] + 2
        else:
            x = vals[a]
        args.append("[%s]" % fmt(x))
    return "o<%s> call %s" % (EVENTS[kind]["sub"], " ".join(args))


class Context:
    """What the steps need from outside: the profile directory, the WCS."""
    def __init__(self, profile_dir, wcs="54"):
        self.profile_dir = profile_dir
        self.wcs = wcs

    def profile(self, q):
        """(name, rows, cut values) of profile q.  Raises ValueError."""
        if not self.profile_dir:
            raise ValueError("no %s directory" % g7x_editor.PROFILE_DIR_NAME)
        path = os.path.join(self.profile_dir, "%d.ngc" % q)
        try:
            with open(path) as f:
                text = f.read()
        except OSError:
            raise ValueError("there is no profile %d.ngc (SAVE it in G7x_editor)" % q)
        fq, name, rows, settings = g7x_editor.parse_sub(text)
        if fq != q:
            raise ValueError("%d.ngc holds o%d" % (q, fq))
        return name, rows, g7x_editor.check_cut(dict(g7x_editor.DEFAULT_CUT, **settings))


_ENDS_RE = re.compile(r"(?<![A-Z0-9.#\[])M0*(2|30)(?![0-9.])")


def step_code(step, n, ctx):
    """The g-code lines of step n (counted from 1), without the comment that
    keeps its settings.  Raises ValueError."""
    k, v = step["kind"], step["v"]
    vals = _values(k, v, n)
    lines = ["(Step %d: %s  %s)" % (n, TITLES[k], _one_line(summary(step)))]
    if k == "empty":
        pass
    elif k == "tool":
        t = tool_number(v["t"])
        if t is None:
            raise ValueError("Step %d: no tool number" % n)
        lines += ["M5", "T%d M6 G43" % t]
    elif k == "goto":
        x, z = _n(vals["x"]), _n(vals["z"])
        if vals["feed"] < 0:
            raise ValueError("Step %d: the feed cannot be negative" % n)
        move = "G0" if vals["feed"] == 0 else "G94 G1"
        feed = "" if vals["feed"] == 0 else " F%s" % _n(vals["feed"])
        if vals["order"] == 2:
            lines.append("%s X%s Z%s%s" % (move, x, z, feed))
        else:
            first, second = ("X" + x, "Z" + z)[::1 if vals["order"] == 0 else -1]
            lines += ["%s %s%s" % (move, first, feed), "%s %s" % (move.split()[-1], second)]
    elif k == "g7x":
        q = _q(v["q"])
        if q is None or q <= 0:
            raise ValueError("Step %d: pick a profile" % n)
        try:
            name, rows, cut = ctx.profile(q)
            pts = g7x_editor.resolve(rows)
        except ValueError as e:
            raise ValueError("Step %d: profile %d: %s" % (n, q, e))
        prog = g7x_editor.program_lines(q, name, pts, cut, ctx.wcs,
                                        part=PART_NAMES[vals["part"]])
        lines += prog[1:-1]     # without its title and M2
    elif k in ("thread", "drill", "groove"):
        if k == "thread" and vals["size"].strip():
            _spec, err = g7x_cycle.thread_spec(vals["size"])
            if err:
                raise ValueError("Step %d: %s" % (n, err))
        try:
            g7x_cycle.check_sub(k, vals)
        except ValueError as e:
            raise ValueError("Step %d: %s" % (n, e))
        lines.append(call_line(k, vals))
    elif k == "code":
        for ln in v["code"].splitlines():
            code = re.sub(r"\(.*?\)", "", ln.split(";")[0]).upper().replace(" ", "")
            if code.startswith("%") or _ENDS_RE.search(code):
                raise ValueError("Step %d: '%s' ends the program" % (n, ln.strip()))
            if len(ln) > 250:
                raise ValueError("Step %d: a line is longer than 250 characters" % n)
            lines.append(ln.rstrip())
    return lines


def _tagged(tag, data):
    text = json.dumps(data, separators=(",", ":"), ensure_ascii=True)
    parts = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)] or [""]
    return [tag + parts[0]] + [MORE_TAG + p for p in parts[1:]]


def program_text(name, wcs, steps, ctx):
    """The whole program.  Raises ValueError (the first bad step)."""
    lines = ["(%s)" % _one_line(name or "G7x program")]
    lines += _tagged(PROGRAM_TAG, dict(name=name, wcs=wcs, version=1))
    lines += ["(written by G7x_program: OPEN it there to change it;)",
              "(changes made here by hand are lost then)",
              "G%s G18 G21 G90 G40 G7 G94 G97" % wcs]
    for n, step in enumerate(steps, 1):
        lines.append("")
        lines += _tagged(STEP_TAG, step)
        lines += step_code(step, n, ctx)
    lines += ["", "(end)", "G40", "M5", "M9", "M2"]
    return "\n".join(lines) + "\n"


def parse_program(text):
    """(name, wcs, steps) of a file written by program_text.  Raises
    ValueError when it is not one."""
    head, steps, cur = None, [], None      # the JSON texts, in parts
    for line in text.splitlines():
        if line.startswith(MORE_TAG):
            if cur is None:
                raise ValueError("a continued G7x comment without its start")
            cur.append(line[len(MORE_TAG):])
        elif line.startswith(PROGRAM_TAG):
            cur = head = [line[len(PROGRAM_TAG):]]
        elif line.startswith(STEP_TAG):
            cur = [line[len(STEP_TAG):]]
            steps.append(cur)
        else:
            cur = None
    if head is None:
        raise ValueError("it was not written by G7x_program")
    try:
        h = json.loads("".join(head))
        out = []
        for s in steps:
            step = clean_step(json.loads("".join(s)))
            if step is None:
                raise ValueError("a step of an unknown kind")
            out.append(step)
    except (ValueError, TypeError) as e:
        raise ValueError("a G7x comment cannot be read: %s" % e)
    wcs = str(h.get("wcs", "54"))
    return str(h.get("name", "")), wcs if wcs in g7x_editor.WCS else "54", out


def read_tool_table(path):
    """{tool number: comment} of a LinuxCNC tool table."""
    out = {}
    try:
        with open(path) as f:
            for line in f:
                code, _sep, comment = line.partition(";")
                m = re.search(r"\bT\s*(\d+)", code, re.I)
                if m:
                    out[int(m.group(1))] = comment.strip()
    except OSError:
        pass
    return out


if gcode is not None:
    class _StepCanon(g7x_cycle._PathCanon):
        """The moves of the program, rapids too, each with the step it
        belongs to: the "(Step n: ...)" comments say where a step starts."""
        def __init__(self, stat, parameter_file):
            super().__init__(stat, parameter_file)
            self.lo = None
            self.step = -1
            self.moves = []         # (step, rapid, (z, r), (z, r)) in inch

        def comment(self, text):
            m = re.match(r"\s*step\s+(\d+):", text, re.I)
            if m:
                self.step = int(m.group(1)) - 1

        def _move(self, rapid, args):
            if self.lo is not None:
                self.moves.append((self.step, rapid, (self.lo[2], self.lo[0]),
                                   (args[2], args[0])))
            self.lo = args

        def straight_traverse(self, *args):
            self._move(True, args)

        def straight_feed(self, *args):
            self._move(False, args)


CSS = b"""
#g7x_program { background-color: #202020; }
#g7x_program label { color: #e0e0e0; font-size: 13pt; }
#g7x_program button { background-image: none; background-color: #3a3a3a; border-color: #555555; min-height: 40px; }
#g7x_program button label { color: #e0e0e0; font-weight: bold; }
#g7x_program button:disabled label { color: #707070; }
#g7x_program button:checked { background-color: #2e6b2e; }
#g7x_program button:checked label { color: white; }
#g7x_program button.armed { background-color: #8b2e2e; }
#g7x_program combobox cellview { color: #e0e0e0; font-size: 13pt; }
#g7x_program entry { font-size: 14pt; font-family: monospace; }
#g7x_program textview, #g7x_program textview text { background-color: #2a2a2a; color: #e0e0e0; font-size: 12pt; font-family: monospace; }
#g7x_program treeview { background-color: #2a2a2a; color: #e0e0e0; font-size: 13pt; }
#g7x_program treeview:selected { background-color: #2e6b2e; color: white; }
#g7x_program treeview header button label { font-size: 11pt; }
#g7x_program .title { font-size: 20pt; font-weight: bold; color: #7fdf7f; }
#g7x_program .help { font-size: 11pt; color: #b0b0b0; }
#g7x_program .status { font-size: 12pt; color: #ffcf40; }
#g7x_program .teach { font-size: 11pt; min-height: 0; }
#g7x_program button.kind { min-height: 44px; }
"""

COL_N, COL_KIND, COL_WHAT = range(3)


class G7xProgramPanel:
    LATHE_SHAPES = g7x_cycle.G7xCyclePanel.LATHE_SHAPES

    def __init__(self, halcomp, builder, useropts):
        self.stat = linuxcnc.stat()
        self.cmd = linuxcnc.command()
        self.pos = (0.0, 0.0)          # current X Ø, Z in work coordinates
        self.loading = False           # filling in widgets, not the user
        self.armed = None              # (button, action, time) of a press to confirm
        self._job = None               # pending check
        self.moves = []                # (step, rapid, (z, r), (z, r)) in mm
        self.check_error = None        # what the check said, or None
        self.opened = None             # (path, text) of the file in the panel

        ini = g7x_editor.G7xEditorPanel._ini()
        self.back_tool = False
        self.profile_dir = self.program_dir = self.tool_file = None
        if ini:
            base = os.path.dirname(os.path.abspath(os.environ["INI_FILE_NAME"]))
            v = ini.find("DISPLAY", "BACK_TOOL_LATHE") or ""
            self.back_tool = v.strip().lower() in ("1", "true", "yes", "on")
            self.profile_dir, _note = g7x_editor.G7xEditorPanel._find_profile_dir(ini)
            prefix = ini.find("DISPLAY", "PROGRAM_PREFIX")
            if prefix:
                self.program_dir = os.path.join(base, os.path.expanduser(prefix.strip()))
            table = ini.find("EMCIO", "TOOL_TABLE")
            if table:
                self.tool_file = os.path.join(base, os.path.expanduser(table.strip()))
        if not self.program_dir:
            self.program_dir = os.path.expanduser("~/nc_files")
        self.tools = read_tool_table(self.tool_file) if self.tool_file else {}
        self.profiles = self._profiles()

        state = self._load_state()
        self.name, self.wcs, self.steps = state["name"], state["wcs"], state["steps"]
        self.last = state["last"]      # kind -> the values of the last step of that kind
        self.sel = min(state["sel"], len(self.steps) - 1)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        # LOAD and the step buttons are in gmoccapy's bottom button bar
        # (gmoccapy_user.py), which pulses these pins
        self.ready = None
        self.switching = False         # going through MANUAL on the way to AUTO
        self.load_delay = max(0.5, 3 * g7x_cycle.G7xCyclePanel._display_cycle_time())
        if halcomp is not None:
            self.ready = halcomp.newpin("ready", hal.Type.BOOL, hal.Dir.OUT)
            for name, handler in (("load", self._on_load), ("add", self._on_add),
                                  ("insert", self._on_insert), ("remove", self._on_remove),
                                  ("up", self._on_up), ("down", self._on_down),
                                  ("copy", self._on_copy)):
                pin = halcomp.newpin(name, hal.Type.BOOL, hal.Dir.IN)
                hal_glib.GPin(pin).connect("value_changed", self._on_cmd_pin, handler)

        root = builder.get_object("g7x_program_root")
        root.set_name("g7x_program")
        self._build(root)
        self._refresh_programs()
        self._read_opened(state.get("path"))
        self._fill_header()
        self._fill_list()
        self._select_step(self.sel)
        root.show_all()
        self._show_form()
        GLib.timeout_add(100, self._poll)

    # ------------------------------------------------------------------
    # persistence of the work in progress
    def _default_steps(self):
        return [new_step("tool"), new_step("goto")]

    def _load_state(self):
        state = dict(name="", wcs="54", steps=self._default_steps(), last={}, sel=0, path=None)
        try:
            with open(STORE) as f:
                saved = json.load(f)
            state["name"] = str(saved.get("name", ""))
            if saved.get("wcs") in g7x_editor.WCS:
                state["wcs"] = saved["wcs"]
            steps = [clean_step(s) for s in saved.get("steps", [])]
            steps = [s for s in steps if s]
            if steps:
                state["steps"] = steps
            for k, v in (saved.get("last") or {}).items():
                s = clean_step(dict(kind=k, v=v))
                if s:
                    state["last"][k] = s["v"]
            state["sel"] = max(0, int(saved.get("sel", 0)))
            state["path"] = saved.get("path")
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return state

    def _save_state(self):
        try:
            with open(STORE, "w") as f:
                json.dump(dict(name=self.name, wcs=self.wcs, steps=self.steps, last=self.last,
                               sel=self.sel, path=self.opened[0] if self.opened else None),
                          f, indent=1)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # files
    def _profiles(self):
        """{q: name} of the G7x_editor profiles."""
        if not self.profile_dir:
            return {}
        out = {}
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
            out[int(m.group(1))] = name
        return out

    def _programs(self):
        """[file name] of the programs written by this panel, by name."""
        out = []
        try:
            names = sorted(os.listdir(self.program_dir), key=str.lower)
        except OSError:
            return out
        for fn in names:
            if not fn.lower().endswith(".ngc"):
                continue
            try:
                with open(os.path.join(self.program_dir, fn)) as f:
                    head = [f.readline() for _i in range(3)]
            except (OSError, UnicodeDecodeError):
                continue
            if any(h.startswith(PROGRAM_TAG) for h in head):
                out.append(fn)
        return out

    def _path(self):
        name = self.name.strip()
        if not name:
            return None
        if not name.lower().endswith(".ngc"):
            name += ".ngc"
        return os.path.join(self.program_dir, name)

    def _ctx(self):
        return Context(self.profile_dir, self.wcs)

    def _text(self):
        return program_text(self.name.strip(), self.wcs, self.steps, self._ctx())

    def _modified(self):
        if self.opened is None and not self.name.strip() and self.steps == self._default_steps():
            return False        # a new program, not touched yet
        try:
            text = self._text()
        except ValueError:
            return True
        return self.opened != (self._path(), text)

    def _read_opened(self, path):
        """At start-up: the file the work in progress was opened from or
        saved to, if it is still there."""
        self.opened = None
        if path and os.path.exists(path):
            try:
                with open(path) as f:
                    self.opened = (path, f.read())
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

    def _button(self, text, handler, tip=None):
        b = Gtk.Button(label=text)
        b.connect("clicked", handler)
        if tip:
            b.set_tooltip_text(tip)
        return b

    def _build(self, root):
        root.set_spacing(6)
        root.set_border_width(6)

        # header: name, WCS, the files
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top.pack_start(self._label("G7x PROGRAM", "title"), False, False, 0)
        top.pack_start(self._label("Name"), False, False, 0)
        self.e_name = Gtk.Entry()
        self.e_name.set_width_chars(16)
        self.e_name.set_tooltip_text("SAVE writes <name>.ngc in %s" % self.program_dir)
        self.e_name.connect("changed", self._on_header)
        top.pack_start(self.e_name, True, True, 0)
        self.c_wcs = Gtk.ComboBoxText()
        for w in g7x_editor.WCS:
            self.c_wcs.append_text("G" + w)
        self.c_wcs.set_tooltip_text("Work offset of the program")
        self.c_wcs.connect("changed", self._on_header)
        top.pack_start(self.c_wcs, False, False, 0)
        self.c_open = Gtk.ComboBoxText()
        self.c_open.set_tooltip_text("Open a program written by this panel")
        self.c_open.connect("changed", self._on_open)
        top.pack_start(self.c_open, False, False, 0)
        self.b_new = self._button("NEW", self._on_new, "Start a new program")
        self.b_save = self._button("SAVE", self._on_save, "Write the program to <name>.ngc")
        self.b_delete = self._button("DELETE", self._on_delete, "Delete the file <name>.ngc")
        for b in (self.b_new, self.b_save, self.b_delete):
            b.set_size_request(90, -1)
            top.pack_start(b, False, False, 0)
        root.pack_start(top, False, False, 0)

        # the kind of the selected step
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, homogeneous=True)
        self.kind_buttons = {}
        group = None
        for k in KINDS:
            b = Gtk.RadioButton.new_with_label_from_widget(group, TITLES[k])
            b.set_mode(False)
            b.get_style_context().add_class("kind")
            b.set_tooltip_text("Make the selected step a %s step" % TITLES[k])
            b.connect("toggled", self._on_kind, k)
            group = group or b
            self.kind_buttons[k] = b
            bar.pack_start(b, True, True, 0)
        # not shown: active while an empty step is selected, so that none
        # of the others is
        self.kind_buttons["empty"] = Gtk.RadioButton.new_from_widget(group)
        root.pack_start(bar, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        root.pack_start(body, True, True, 0)

        # left: the form of the selected step, one page per kind
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        body.pack_start(left, False, False, 0)
        # the file and its state; the step
        self.l_file = self._label("", "help")
        self.l_file.set_ellipsize(Pango.EllipsizeMode.START)
        self.l_file.set_max_width_chars(40)
        left.pack_start(self.l_file, False, False, 0)
        self.l_step = self._label("", "help")
        left.pack_start(self.l_step, False, False, 0)
        self.forms = Gtk.Stack()
        self.forms.set_homogeneous(False)
        self.widgets = {}              # kind -> {key: widget}
        for k in KINDS + ["empty"]:
            self.forms.add_named(self._build_form(k), k)
        left.pack_start(self.forms, False, False, 0)
        self.help = self._label("", "help")
        self.help.set_max_width_chars(48)
        self.help.set_ellipsize(Pango.EllipsizeMode.END)
        left.pack_start(self.help, False, False, 0)

        # right: the steps, the sketch, the code of the step, status
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        body.pack_start(right, True, True, 0)
        self.store = Gtk.ListStore(str, str, str)
        self.view = Gtk.TreeView(model=self.store)
        for col, title in enumerate(["#", "Step", ""]):
            cell = Gtk.CellRendererText()
            if col == COL_N:
                cell.set_property("xalign", 1.0)
            else:
                cell.set_property("ellipsize", Pango.EllipsizeMode.END)
            c = Gtk.TreeViewColumn(title, cell, text=col)
            c.set_min_width(36 if col == COL_N else 90)
            c.set_expand(col == COL_WHAT)
            self.view.append_column(c)
        self.view.get_selection().connect("changed", self._on_step_selected)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_min_content_height(145)     # the header and four steps
        sw.add(self.view)
        right.pack_start(sw, False, False, 0)

        self.sketch = Gtk.DrawingArea()
        self.sketch.set_size_request(360, 180)
        self.sketch.connect("draw", self._on_draw)
        right.pack_start(self.sketch, True, True, 0)

        self.status = self._label("", "status")
        self.status.set_line_wrap(True)
        right.pack_start(self.status, False, False, 0)

    def _build_form(self, kind):
        grid = Gtk.Grid(column_spacing=8, row_spacing=3)
        ws = self.widgets[kind] = {}
        for row, (key, prompt, f, _d) in enumerate(FIELDS[kind]):
            grid.attach(self._label(prompt), 0, row, 1, 1)
            if isinstance(f, list):
                w = Gtk.ComboBoxText()
                for c in f:
                    w.append_text(c)
                w.connect("changed", self._on_field, kind)
            elif f in (THREAD, TOOL, PROFILE):
                w = Gtk.ComboBoxText.new_with_entry()
                w.get_child().set_width_chars(12)
                if f == THREAD:
                    for c in g7x_cycle.thread_list():
                        w.append_text(c)
                    w.set_wrap_width(4)
                    w.connect("changed", self._on_thread_size)
                else:
                    w.connect("changed", self._on_field, kind)
            elif f == CODE:
                w = Gtk.TextView()
                w.set_monospace(True)
                w.set_wrap_mode(Gtk.WrapMode.NONE)
                w.get_buffer().connect("changed", self._on_field, kind)
                sw = Gtk.ScrolledWindow()
                sw.set_size_request(380, 300)
                sw.add(w)
                grid.attach(sw, 0, row + 1, 3, 1)
                ws[key] = w
                continue
            else:
                w = Gtk.Entry()
                w.set_width_chars(12 if f != TEXT else 24)
                if f != TEXT:
                    w.set_alignment(1.0)
                w.connect("changed", self._on_field, kind)
                w.connect("activate", lambda e: e.get_toplevel().child_focus(
                    Gtk.DirectionType.TAB_FORWARD))
                if f in (g7x_cycle.XPOS, g7x_cycle.ZPOS):
                    t = Gtk.Button(label="◀ " + f.upper())
                    t.get_style_context().add_class("teach")
                    t.set_tooltip_text("Take the current %s position" % f.upper())
                    t.connect("clicked", self._on_teach, w, f)
                    grid.attach(t, 2, row, 1, 1)
            grid.attach(w, 1, row, 1, 1)
            ws[key] = w
        if kind == "thread":
            ws["type"].connect("changed", self._on_thread_size)
        return grid

    # ------------------------------------------------------------------
    # filling in the widgets
    def _fill_header(self):
        self.loading = True
        self.e_name.set_text(self.name)
        self.c_wcs.set_active(g7x_editor.WCS.index(self.wcs))
        self.loading = False

    def _refresh_programs(self):
        self.loading = True
        self.c_open.remove_all()
        self.c_open.append_text("OPEN ...")
        self.open_list = self._programs()
        for fn in self.open_list:
            self.c_open.append_text(fn)
        self.c_open.set_active(0)
        self.loading = False

    def _row_texts(self, i, step):
        return [str(i + 1), TITLES[step["kind"]], summary(step, self.tools, self.profiles)]

    def _fill_list(self):
        self.loading = True
        self.store.clear()
        for i, step in enumerate(self.steps):
            self.store.append(self._row_texts(i, step))
        self.loading = False

    def _select_step(self, i):
        self.sel = max(0, min(i, len(self.steps) - 1))
        self.loading = True
        self.view.get_selection().select_path(Gtk.TreePath(self.sel))
        self.loading = False
        self.view.scroll_to_cell(Gtk.TreePath(self.sel), None, False, 0, 0)
        self._fill_form()

    def _fill_choices(self, kind):
        """The tools and the profiles in their drop-down lists."""
        self.loading = True
        if kind == "tool":
            w = self.widgets["tool"]["t"]
            w.remove_all()
            for t in sorted(self.tools):
                w.append_text(("T%d  %s" % (t, self.tools[t])).strip())
        elif kind == "g7x":
            w = self.widgets["g7x"]["q"]
            w.remove_all()
            for q in sorted(self.profiles):
                w.append_text(("%d  %s" % (q, self.profiles[q])).strip())
        self.loading = False

    def _fill_form(self):
        step = self.steps[self.sel]
        kind, v = step["kind"], step["v"]
        self._fill_choices(kind)
        self.loading = True
        if not self.kind_buttons[kind].get_active():
            self.kind_buttons[kind].set_active(True)
        self.l_step.set_text("Step %d of %d: %s" % (self.sel + 1, len(self.steps), TITLES[kind]))
        # two lines, so the longest form still fits; all of it in the tooltip
        lines = HELP[kind].splitlines()
        self.help.set_text("\n".join(lines[:2]) + (" ..." if len(lines) > 2 else ""))
        self.help.set_tooltip_text(HELP[kind])
        ws = self.widgets[kind]
        for key, _prompt, f, _d in FIELDS[kind]:
            w = ws[key]
            if isinstance(f, list):
                w.set_active(v[key])
            elif f == TOOL:
                t = tool_number(v[key])
                text = ("T%d  %s" % (t, self.tools.get(t, ""))).strip() if t is not None else v[key]
                w.get_child().set_text(text)
            elif f == PROFILE:
                q = _q(v[key])
                w.get_child().set_text(("%d  %s" % (q, self.profiles.get(q, ""))).strip()
                                       if q is not None else v[key])
            elif f == THREAD:
                w.get_child().set_text(v[key])
            elif f == CODE:
                w.get_buffer().set_text(v[key])
            else:
                w.set_text(v[key])
        self.loading = False
        self._show_form()
        self._update()

    def _show_form(self):
        if self.forms.get_visible_child_name() != self.steps[self.sel]["kind"]:
            self.forms.set_visible_child_name(self.steps[self.sel]["kind"])

    # ------------------------------------------------------------------
    # user input
    def _on_step_selected(self, selection):
        if self.loading:
            return
        model, it = selection.get_selected()
        if it is not None:
            self.sel = model.get_path(it).get_indices()[0]
            self._fill_form()
            self._save_state()

    def _on_kind(self, button, kind):
        if self.loading or not button.get_active():
            return
        step = self.steps[self.sel]
        if step["kind"] == kind:
            return
        if step["kind"] == "empty":
            self.steps[self.sel] = new_step(kind)
        else:
            self.last[step["kind"]] = dict(step["v"])
            self.steps[self.sel] = new_step(kind, self.last.get(kind))
        self._set_row(self.sel)
        self._fill_form()
        self._changed()

    def _read_field(self, kind, key, f, w):
        if isinstance(f, list):
            return max(w.get_active(), 0)
        if f == TOOL:
            t = tool_number(w.get_child().get_text())
            return str(t) if t is not None else w.get_child().get_text().strip()
        if f == PROFILE:
            q = _q((w.get_child().get_text().split() or [""])[0])
            return str(q) if q is not None else w.get_child().get_text().strip()
        if f == THREAD:
            return w.get_child().get_text()
        if f == CODE:
            buf = w.get_buffer()
            return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        return w.get_text()

    def _on_field(self, widget, kind):
        if self.loading:
            return
        step = self.steps[self.sel]
        if step["kind"] != kind:
            return
        for key, _prompt, f, _d in FIELDS[kind]:
            step["v"][key] = self._read_field(kind, key, f, self.widgets[kind][key])
        self.last[kind] = dict(step["v"])
        self._set_row(self.sel)
        self._changed()

    def _on_thread_size(self, *args):
        """Fill in the thread boxes from the size designation, as G7x_cycle."""
        if self.loading:
            return
        ws = self.widgets["thread"]
        spec, err = g7x_cycle.thread_spec(ws["size"].get_child().get_text())
        if spec:
            v = g7x_cycle.thread_values(spec, ws["type"].get_active() == 1)
            self.loading = True
            for key in ("d", "depth", "angle"):
                ws[key].set_text(g7x_cycle.G7xCyclePanel._fmt(round(v[key], 4)))
            ws["pitch"].set_text(("%.6f" % v["pitch"]).rstrip("0").rstrip("."))
            self.loading = False
        self._on_field(None, "thread")
        if err:
            self.status.set_text(err)

    def _on_header(self, widget):
        if self.loading:
            return
        self.name = self.e_name.get_text()
        self.wcs = g7x_editor.WCS[max(self.c_wcs.get_active(), 0)]
        self._changed()

    def _on_teach(self, button, entry, f):
        value = self.pos[0] if f == g7x_cycle.XPOS else self.pos[1]
        entry.set_text(_n(round(value, 4)))

    def _set_row(self, i):
        it = self.store.get_iter(Gtk.TreePath(i))
        for col, text in enumerate(self._row_texts(i, self.steps[i])):
            self.store.set_value(it, col, text)

    def _changed(self):
        self._disarm()
        self._save_state()
        self._update()

    def _edit_steps(self, steps, sel):
        self._disarm()
        self.steps = steps
        self._fill_list()
        self._select_step(sel)
        self._save_state()

    def _on_cmd_pin(self, pin, handler):
        """A button of gmoccapy's bar was pressed: its pin went true."""
        if pin.get():
            handler(None)

    def _on_add(self, b):
        steps = list(self.steps)
        steps.insert(self.sel + 1, new_step("empty"))
        self._edit_steps(steps, self.sel + 1)
        self.status.set_text("Step %d added: pick its kind above" % (self.sel + 1))

    def _on_insert(self, b):
        steps = list(self.steps)
        steps.insert(self.sel, new_step("empty"))
        self._edit_steps(steps, self.sel)
        self.status.set_text("Step %d inserted: pick its kind above" % (self.sel + 1))

    def _on_copy(self, b):
        steps = list(self.steps)
        steps.insert(self.sel + 1, copy.deepcopy(self.steps[self.sel]))
        self._edit_steps(steps, self.sel + 1)

    def _on_remove(self, b):
        if len(self.steps) <= 1:
            self.status.set_text("A program needs a step")
            return
        steps = list(self.steps)
        del steps[self.sel]
        self._edit_steps(steps, min(self.sel, len(steps) - 1))

    def _move(self, d):
        j = self.sel + d
        if not 0 <= j < len(self.steps):
            return
        steps = list(self.steps)
        steps[self.sel], steps[j] = steps[j], steps[self.sel]
        self._edit_steps(steps, j)

    def _on_up(self, b):
        self._move(-1)

    def _on_down(self, b):
        self._move(1)

    # two presses to confirm DELETE, NEW / OPEN over unsaved changes, SAVE
    # over another file or with an error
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

    def _on_new(self, b):
        if self._modified() and not self._confirmed(b, "new"):
            self._arm(b, "new", "The program has unsaved changes: press NEW again to drop them")
            return
        self._disarm()
        self.name, self.opened = "", None
        self._fill_header()
        self._edit_steps(self._default_steps(), 0)
        self.status.set_text("New program: give it a name before SAVE")

    def _on_open(self, combo):
        if self.loading or combo.get_active() <= 0:
            return
        fn = self.open_list[combo.get_active() - 1]
        if self._modified() and not self._confirmed(None, ("open", fn)):
            self._arm(None, ("open", fn), "The program has unsaved changes: "
                      "pick %s again to drop them and open it" % fn)
            self._refresh_programs()
            return
        self._disarm()
        path = os.path.join(self.program_dir, fn)
        try:
            with open(path) as f:
                text = f.read()
            name, wcs, steps = parse_program(text)
            if not steps:
                raise ValueError("it has no steps")
        except (OSError, ValueError, UnicodeDecodeError) as e:
            self.status.set_text("Cannot open %s: %s" % (fn, e))
            self._refresh_programs()
            return
        # the file name is the name: SAVE writes it back there
        self.name, self.wcs = fn[:-4] if fn.lower().endswith(".ngc") else fn, wcs
        self.opened = (path, text)
        self.profiles = self._profiles()
        self._fill_header()
        self._edit_steps(steps, 0)
        self._refresh_programs()
        self.status.set_text("Opened %s" % path)

    def _on_save(self, b):
        path = self._path()
        if not path:
            self.status.set_text("Give the program a name first")
            return
        if os.sep in self.name.strip() or self.name.strip().startswith("."):
            self.status.set_text("The name cannot hold a '/' or start with a '.'")
            return
        try:
            text = self._text()
        except ValueError as e:
            self.status.set_text("Not saved: %s" % e)
            return
        if self._job:
            GLib.source_remove(self._job)
            self._run_check()
        if self.check_error and not self._confirmed(b, ("err", path)):
            self._arm(b, ("err", path), "The check gave an error (%s): press SAVE again "
                      "to save it anyway" % self.check_error)
            return
        if (os.path.exists(path) and (self.opened is None or self.opened[0] != path)
                and not self._confirmed(b, ("over", path))):
            self._arm(b, ("over", path), "%s already exists: press SAVE again to "
                      "overwrite it" % os.path.basename(path))
            return
        self._disarm()
        try:
            os.makedirs(self.program_dir, exist_ok=True)
            with open(path + ".tmp", "w") as f:
                f.write(text)
            os.replace(path + ".tmp", path)
        except OSError as e:
            self.status.set_text("Cannot write %s: %s" % (path, e))
            return
        self.opened = (path, text)
        self._refresh_programs()
        self._save_state()
        self._update()
        self.status.set_text("Saved %s" % path)

    def _on_delete(self, b):
        path = self._path()
        if not path or not os.path.exists(path):
            self.status.set_text("There is no file %s" % (os.path.basename(path) if path else
                                                         "for a program without a name"))
            return
        if not self._confirmed(b, ("del", path)):
            self._arm(b, ("del", path), "Press DELETE again to delete %s" % path)
            return
        self._disarm()
        try:
            os.remove(path)
        except OSError as e:
            self.status.set_text("Cannot delete %s: %s" % (path, e))
            return
        if self.opened and self.opened[0] == path:
            self.opened = None
        self._refresh_programs()
        self._save_state()
        self._update()
        self.status.set_text("Deleted %s; the program is still in the panel" % path)

    # ------------------------------------------------------------------
    # the program and its check by the interpreter
    def _update(self):
        """Show the code of the selected step and the state, and check the
        program (later)."""
        try:
            text = self._text()
            err = None
        except ValueError as e:
            text, err = None, str(e)
        path = self._path()
        where = path or "(no name)"
        if text is not None and self.opened == (path, text):
            state = "saved"
        elif path and os.path.exists(path) and (self.opened is None or self.opened[0] != path):
            state = "not saved; SAVE overwrites it"
        elif self.opened is None or not path:
            state = "not saved"
        else:
            state = "changed, not saved"
        self.l_file.set_text("%s: %s" % (where, state))
        self.l_file.set_tooltip_text(where)
        # the whole program in the tooltip of the sketch
        self.sketch.set_tooltip_text(text if text is not None else err)
        self.check_error = err
        if not (self.armed and self.status.get_text()):
            self.status.set_text(err or "")
        if self._job:
            GLib.source_remove(self._job)
            self._job = None
        if text is None:
            self.moves = []
        else:
            self._job = GLib.timeout_add(400, self._run_check)
        self.sketch.queue_draw()

    def _run_check(self):
        self._job = None
        self.moves = []
        if gcode is None:
            return False
        try:
            text = self._text()
        except ValueError:
            return False
        try:
            os.makedirs(RUN_DIR, exist_ok=True)
            name = os.path.join(RUN_DIR, "check.ngc")
            with open(name, "w") as f:
                f.write(text)
            canon = _StepCanon(self.stat, os.path.join(RUN_DIR, "check.var"))
            result, _seq = gcode.parse(name, canon, "G21", "G18")
        except Exception as e:      # never let the check break the panel
            self.check_error = str(e)
            self.status.set_text("Check: %s" % e)
            return False
        mm = 25.4
        self.moves = [(s, rapid, (a[0] * mm, a[1] * mm), (b[0] * mm, b[1] * mm))
                      for s, rapid, a, b in canon.moves]
        if result > gcode.MIN_ERROR:
            err = gcode.strerror(result)
            where = "step %d" % (canon.step + 1) if canon.step >= 0 else "the start"
            self.check_error = "%s: %s" % (where, err)
            if not self.armed:
                self.status.set_text("Check, %s" % self.check_error)
        self.sketch.queue_draw()
        return False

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
        x *= 2
        if s.tool_in_spindle != getattr(self, "_drawn_tool", None):
            self._drawn_tool = s.tool_in_spindle
            self.sketch.queue_draw()
        if (round(x, 3), round(z, 3)) != (round(self.pos[0], 3), round(self.pos[1], 3)):
            self.pos = (x, z)
            self.sketch.queue_draw()
        if self.armed and time.monotonic() - self.armed[2] > 5:
            self._disarm()
            self.status.set_text("")
        if self.ready is not None:
            self.ready.set(not self.switching and self._ready() is None)
        # the tool table and the profiles may be changed in other tabs
        now = time.monotonic()
        if now - getattr(self, "_scanned", 0) > 2:
            self._scanned = now
            self._rescan()
        return True

    def _rescan(self):
        tools = read_tool_table(self.tool_file) if self.tool_file else {}
        profiles = self._profiles()
        if (tools, profiles) == (self.tools, self.profiles):
            return
        self.tools, self.profiles = tools, profiles
        for i in range(len(self.steps)):
            self._set_row(i)
        if self.steps[self.sel]["kind"] in ("tool", "g7x") and not self._editing_choice():
            self._fill_form()
        else:
            self._update()

    def _editing_choice(self):
        k = self.steps[self.sel]["kind"]
        w = self.widgets[k]["t" if k == "tool" else "q"]
        return w.get_child().has_focus()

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
        try:
            text = self._text()
        except ValueError as e:
            self.status.set_text("Not loaded: %s" % e)
            return
        if self._job:
            GLib.source_remove(self._job)
            self._run_check()
        if self.check_error and not self._confirmed(None, "load"):
            self._arm(None, "load", "The check gave an error (%s): press LOAD again to "
                      "load it anyway" % self.check_error)
            return
        self._disarm()
        path = LOAD_FILES[1] if self.stat.file == LOAD_FILES[0] else LOAD_FILES[0]
        try:
            os.makedirs(RUN_DIR, exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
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
        self.status.set_text("%s loaded: cycle start runs it" % (self.name.strip() or "The program"))
        return False

    # ------------------------------------------------------------------
    # sketch: Z to the right, X (radius) up for a back tool lathe, down for
    # a front tool lathe, as gmoccapy's preview
    def _on_draw(self, area, cr):
        w, h = area.get_allocated_width(), area.get_allocated_height()
        cr.set_source_rgb(0.08, 0.08, 0.08)
        cr.paint()
        pts = [p for m in self.moves for p in m[2:]] + [(0.0, 0.0)]
        zl = [p[0] for p in pts]
        rl = [p[1] for p in pts]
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
        # the other steps first, the selected one on top
        for selected in (False, True):
            for rapid in (True, False):
                segs = [(a, b) for s, r, a, b in self.moves
                        if r == rapid and (s == self.sel) == selected]
                if not segs:
                    continue
                if rapid:
                    cr.set_dash([4, 4])
                    cr.set_line_width(1.5 if selected else 1)
                    cr.set_source_rgba(*((1.0, 0.95, 0.3, 0.9) if selected
                                         else (0.4, 0.7, 1.0, 0.6)))
                else:
                    cr.set_dash([])
                    cr.set_line_width(2.5 if selected else 1.2)
                    cr.set_source_rgb(*((1.0, 0.95, 0.3) if selected else (0.5, 0.9, 0.5)))
                for a, b in segs:
                    cr.move_to(*tr(a))
                    cr.line_to(*tr(b))
                cr.stroke()
        cr.set_dash([])
        # step numbers where a step ends
        cr.set_font_size(12)
        ends = {}
        for s, _r, _a, b in self.moves:
            if s >= 0:
                ends[s] = b
        for s, b in sorted(ends.items(), key=lambda e: e[0] == self.sel):
            x, y = tr(b)
            cr.set_source_rgb(1.0, 0.95, 0.3) if s == self.sel else cr.set_source_rgb(0.85, 0.85, 0.85)
            cr.arc(x, y, 3, 0, 2 * math.pi)
            cr.fill()
            cr.move_to(x + 5, y - 5)
            cr.show_text(str(s + 1))
        # the loaded tool at its position
        tool = (self.pos[1], self.pos[0] / 2)
        shape = g7x_cycle.G7xCyclePanel._tool_shape(
            self, min(9.525 * (self.stat.linear_units or 1.0), span / 10))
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
        cr.set_font_size(11)
        for k, (rgb, text) in enumerate((((0.5, 0.9, 0.5), "feed"),
                                         ((0.4, 0.7, 1.0), "rapid"),
                                         ((1.0, 0.95, 0.3), "step %d" % (self.sel + 1)))):
            cr.set_source_rgb(*rgb)
            cr.move_to(w - 80, 16 + 15 * k)
            cr.show_text(text)


def get_handlers(halcomp, builder, useropts):
    return [G7xProgramPanel(halcomp, builder, useropts)]
