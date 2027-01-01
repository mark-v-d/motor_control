"""
A vi mode for a Gtk.TextView / GtkSource.View: gmoccapy's g-code editor
(see gmoccapy_user.py), but it knows nothing of gmoccapy.

Normal mode
    motions   h j k l  w b e  W B E  0 ^ $  gg G  f F t T ; ,  %
              Ctrl-d Ctrl-u Ctrl-f Ctrl-b  Return / BackSpace  (with a count)
    insert    i a I A o O
    change    x X s S C D J r~ ~  d c y + a motion, dd cc yy, Y
              p P  u Ctrl-r  .  (repeat the last change)
    visual    v V, then a motion and d x y c
    search    /text ?text n N *  (Python regular expressions)
    command   :N (line)  :w :q :q! :wq :x  :s/a/b/[gi] :%s/a/b/[gi] :N,Ms/a/b/
Esc leaves insert mode, visual mode or the command line.

ViMode.on_key(event) handles a key press and says whether it did; the
owner calls it only while the view has the focus and is editable, before
anything else sees the key (gmoccapy turns Escape into an abort).
ViMode.bar is a status line: the mode, the keys typed so far, the command
line and messages.  Hooks: save() for :w (True saved, False not, None
unknown), quit(force) for :q, modified() so that :q refuses unsaved text.
"""

import re

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk, Gdk

NORMAL, INSERT, VISUAL, VLINE = "NORMAL", "INSERT", "VISUAL", "VISUAL LINE"

CSS = b"""
#vi_bar label { font-family: monospace; font-size: 11pt; }
#vi_bar .vi-mode { font-weight: bold; color: #7fdf7f; }
#vi_bar .vi-insert { font-weight: bold; color: #ffcf40; }
#vi_bar .vi-msg { color: #ff8080; }
#vi_bar entry { font-family: monospace; font-size: 11pt; }
"""


def _cls(ch):
    """Character class for word motions: 0 blank, 1 word, 2 other."""
    if ch is None or ch.isspace():
        return 0
    if ch.isalnum() or ch == "_":
        return 1
    return 2


class _Key:
    """A recorded key press, for the repeat of a change."""
    def __init__(self, keyval, state):
        self.keyval, self.state = keyval, state


class ViMode:
    def __init__(self, view, save=None, quit=None, modified=None):
        self.view = view
        self.buf = view.get_buffer()
        self.save_hook, self.quit_hook, self.modified = save, quit, modified
        self.enabled = False
        self.mode = NORMAL
        self.pending = ""           # keys of a command not finished yet
        self.register = ("", False)  # (text, linewise)
        self.last_find = None       # (command f/F/t/T, char)
        self.last_search = None     # (pattern, forward)
        self.want_col = None        # column j / k try to keep
        self._col_at = None         # where the cursor was left by j / k
        self.recording = None       # keys of the change being made
        self.last_change = []       # keys of the last change, for .
        self.replaying = False
        self.in_user_action = False
        self.anchor = self.buf.create_mark("vi_anchor", self.buf.get_start_iter(), True)
        self._build_bar()

    # ------------------------------------------------------------------
    # status line
    def _build_bar(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.bar.set_name("vi_bar")
        self.l_mode = Gtk.Label(label="")
        self.l_keys = Gtk.Label(label="")
        self.l_prompt = Gtk.Label(label="")
        self.entry = Gtk.Entry()
        self.entry.set_has_frame(False)
        self.entry.set_hexpand(True)
        self.entry.set_no_show_all(True)
        self.l_msg = Gtk.Label(label="")
        self.l_msg.get_style_context().add_class("vi-msg")
        self.l_msg.set_hexpand(True)
        self.l_msg.set_xalign(0.0)
        self.l_pos = Gtk.Label(label="")
        for w in (self.l_mode, self.l_keys, self.l_prompt, self.entry, self.l_msg):
            self.bar.pack_start(w, False, False, 0)
        self.bar.set_child_packing(self.entry, True, True, 0, Gtk.PackType.START)
        self.bar.set_child_packing(self.l_msg, True, True, 0, Gtk.PackType.START)
        self.bar.pack_end(self.l_pos, False, False, 0)
        self.buf.connect("mark-set", lambda *a: self._show_pos())
        self.buf.connect("changed", lambda *a: self._show_pos())

    def _show(self):
        if not self.enabled:
            return
        ctx = self.l_mode.get_style_context()
        ctx.remove_class("vi-mode")
        ctx.remove_class("vi-insert")
        ctx.add_class("vi-insert" if self.mode == INSERT else "vi-mode")
        self.l_mode.set_text("-- %s --" % self.mode if self.mode != NORMAL else "NORMAL")
        self.l_keys.set_text(self.pending)
        self._show_pos()

    def _show_pos(self):
        if self.enabled:
            it = self._cur()
            self.l_pos.set_text("%d,%d" % (it.get_line() + 1, it.get_line_offset() + 1))

    def message(self, text):
        self.l_msg.set_text(text)

    # ------------------------------------------------------------------
    # switching on and off
    def set_enabled(self, on):
        self.enabled = on
        self.bar.set_visible(on)
        if on:
            self.bar.show_all()
            self.entry.hide()
            self.reset()
        else:
            self._end_user_action()
            self.view.set_overwrite(False)

    def reset(self):
        """Back to normal mode, nothing pending (entering the editor)."""
        self._end_user_action()
        self.pending = ""
        self.recording = None
        self._close_cmdline()
        self._set_mode(NORMAL)
        self.message("")

    def _set_mode(self, mode):
        if self.mode in (VISUAL, VLINE) and mode not in (VISUAL, VLINE):
            it = self._cur()
            self.buf.select_range(it, it)
        self.mode = mode
        # a block cursor in normal mode, a line in insert mode
        self.view.set_overwrite(mode != INSERT)
        if mode == NORMAL:
            self._clamp()
        self._show()

    # ------------------------------------------------------------------
    # the cursor
    def _cur(self):
        return self.buf.get_iter_at_mark(self.buf.get_insert())

    def _place(self, it, keep_col=False):
        if self.mode in (VISUAL, VLINE):
            self.buf.move_mark(self.buf.get_insert(), it)
            self._show_visual()
        else:
            self.buf.place_cursor(it)
        if not keep_col:
            self.want_col = None
        self.view.scroll_mark_onscreen(self.buf.get_insert())

    def _clamp(self):
        """In normal mode the cursor is on a character, not after the
        last one of a line."""
        it = self._cur()
        if it.ends_line() and not it.starts_line():
            it.backward_char()
            self.buf.place_cursor(it)

    def _line_start(self, line):
        line = max(0, min(line, self.buf.get_line_count() - 1))
        return self.buf.get_iter_at_line(line)

    def _line_end(self, it):
        it = it.copy()
        if not it.ends_line():
            it.forward_to_line_end()
        return it

    def _first_nonblank(self, line):
        it = self._line_start(line)
        while not it.ends_line() and it.get_char() in " \t":
            it.forward_char()
        return it

    def _char(self, it):
        return None if it.is_end() else it.get_char()

    # ------------------------------------------------------------------
    # undo groups: one command, or a whole insert, is one undo step
    def _begin_user_action(self):
        if not self.in_user_action:
            self.buf.begin_user_action()
            self.in_user_action = True

    def _end_user_action(self):
        if self.in_user_action:
            self.buf.end_user_action()
            self.in_user_action = False

    # ------------------------------------------------------------------
    # keys
    def on_key(self, event):
        """Handle a key press; True when it is handled (not to be typed)."""
        if not self.enabled:
            return False
        if self.entry.get_visible():
            return self._cmdline_key(event)
        keyval = event.keyval
        name = Gdk.keyval_name(keyval) or ""
        if re.fullmatch(r"F\d+", name):
            return False                # F1 E-stop and the like stay the owner's
        if name in ("Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
                    "Caps_Lock", "Super_L", "Super_R", "ISO_Level3_Shift", "Meta_L", "Meta_R"):
            return False
        if self.recording is not None and not self.replaying:
            self.recording.append(_Key(keyval, event.state))
        if self.mode == INSERT:
            return self._insert_key(event, name)
        handled = self._normal_key(event, name)
        self._finish_change()
        self._show()
        return handled

    def _finish_change(self):
        """A change is complete once back in normal mode with nothing
        pending: keep its keys for the repeat."""
        if self.mode == NORMAL and not self.pending:
            self._end_user_action()
            if self.recording is not None:
                if not self.replaying:
                    self.last_change = self.recording
                self.recording = None

    def _start_change(self):
        if self.recording is None and not self.replaying:
            self.recording = list(self._keys_so_far)
        self._begin_user_action()

    # --- insert mode
    def _insert_key(self, event, name):
        ctrl = event.state & Gdk.ModifierType.CONTROL_MASK
        if name == "Escape" or (ctrl and name in ("bracketleft", "c")):
            self._end_user_action()
            # vi leaves the cursor on the last character typed
            it = self._cur()
            if not it.starts_line():
                it.backward_char()
                self.buf.place_cursor(it)
            self._set_mode(NORMAL)
            self._finish_change()
            self._show()
            return True
        if ctrl:
            return False
        if name in ("Return", "KP_Enter"):
            self._type("\n")
            return True
        if name == "Tab":
            self._type("\t")
            return True
        if name == "BackSpace":
            it = self._cur()
            if not it.is_start():
                start = it.copy()
                start.backward_char()
                self.buf.delete_interactive(start, it, True)
            return True
        if name in ("Delete", "KP_Delete"):
            it = self._cur()
            if not it.is_end():
                end = it.copy()
                end.forward_char()
                self.buf.delete_interactive(it, end, True)
            return True
        ch = Gdk.keyval_to_unicode(event.keyval)
        if ch >= 32 and ch != 127:
            # typed here rather than by the view: gmoccapy eats some keys
            # ($), and the repeat of a change replays them
            self._type(chr(ch))
            return True
        return False

    def _type(self, text):
        if self.buf.get_has_selection():
            self.buf.delete_selection(True, True)
        self.buf.insert_interactive_at_cursor(text, -1, True)
        self.view.scroll_mark_onscreen(self.buf.get_insert())

    # --- normal and visual mode
    MOTION_KEYS = set("hjklwbeWBE0^$G%;,") | {"gg", "BackSpace", "Return", "space",
                                             "Left", "Right", "Up", "Down", "Home", "End"}

    def _normal_key(self, event, name):
        ctrl = event.state & Gdk.ModifierType.CONTROL_MASK
        ch = Gdk.keyval_to_unicode(event.keyval)
        ch = chr(ch) if ch >= 32 and ch != 127 else ""
        if not hasattr(self, "_keys_so_far") or not self.pending:
            self._keys_so_far = []
            if self.mode == NORMAL:
                self._clamp()           # a mouse click can leave it after the line
        self._keys_so_far.append(_Key(event.keyval, event.state))
        if name == "Escape":
            self.pending = ""
            if self.mode in (VISUAL, VLINE):
                self._set_mode(NORMAL)
            self.message("")
            return True
        if ctrl:
            key = {"r": "C-r", "d": "C-d", "u": "C-u", "f": "C-f", "b": "C-b",
                   "bracketleft": "Escape"}.get(name.lower())
            if key is None:
                return False        # Ctrl-c / Ctrl-v and the like: as they are
            if key == "Escape":
                return self._normal_key(_Key(Gdk.KEY_Escape, 0), "Escape")
        else:
            key = ch or {"BackSpace": "BackSpace", "Return": "Return", "KP_Enter": "Return",
                         "Left": "Left", "Right": "Right", "Up": "Up", "Down": "Down",
                         "Home": "Home", "End": "End", "Delete": "x",
                         "KP_Delete": "x"}.get(name)
            if key is None:
                return name not in ("Page_Up", "Page_Down", "KP_Page_Up", "KP_Page_Down")
        self.pending += key
        self._run_pending()
        return True

    def _run_pending(self):
        """Parse and run self.pending once it is a whole command:
        [count] command, [count] operator [count] motion, or a char arg."""
        p = self.pending
        m = re.fullmatch(r"([1-9]\d*)?(.*)", p, re.S)
        count1, rest = m.group(1), m.group(2)
        if not rest:
            return                          # a count so far
        count = int(count1) if count1 else None
        cmd = rest[0]
        # commands that wait for a character
        if cmd in "fFtTr" and len(rest) == 1:
            return
        if cmd == "g" and len(rest) == 1:
            return
        if self.mode in (VISUAL, VLINE):
            self.pending = ""
            self._visual_command(rest, count)
            return
        if cmd in "dcy" and rest[:1] == cmd:
            ops = rest[1:]
            m2 = re.fullmatch(r"([1-9]\d*)?(.*)", ops, re.S)
            count2, motion = m2.group(1), m2.group(2)
            if not motion:
                return
            if motion[0] in "fFtT" and len(motion) == 1:
                return
            if motion == "g":
                return
            n = (count or 1) * (int(count2) if count2 else 1)
            has_count = bool(count or count2)
            self.pending = ""
            self._operator(cmd, motion, n, has_count)
            return
        self.pending = ""
        self._command(rest, count)

    # --- motions: (iter, linewise, inclusive) or None
    def _motion(self, key, n, has_count, for_op=False):
        it = self._cur()
        line = it.get_line()
        if key in ("h", "Left", "BackSpace"):
            for _i in range(n):
                if key == "BackSpace" and it.starts_line() and not it.is_start():
                    it.backward_char()
                elif not it.starts_line():
                    it.backward_char()
            return it, False, False
        if key in ("l", "Right", "space"):
            for _i in range(n):
                nxt = it.copy()
                nxt.forward_char()
                if key == "space" and it.ends_line() and not it.is_end():
                    it.forward_char()
                elif not it.ends_line() and (for_op or not nxt.ends_line()):
                    it = nxt
            return it, False, False
        if key in ("j", "k", "Down", "Up", "Return", "C-d", "C-u", "C-f", "C-b"):
            step = {"j": 1, "Down": 1, "Return": 1, "k": -1, "Up": -1}.get(key)
            if step is None:
                page = self._visible_lines()
                step = {"C-d": page // 2, "C-u": -(page // 2),
                        "C-f": page - 2, "C-b": -(page - 2)}[key]
            target = max(0, min(line + step * n, self.buf.get_line_count() - 1))
            if key == "Return":
                return self._first_nonblank(target), True, False
            # the column j and k keep, unless the cursor moved otherwise
            if self.want_col is None or self._col_at != it.get_offset():
                self.want_col = it.get_line_offset()
            t = self._line_start(target)
            end = self._line_end(t)
            col = min(self.want_col, max(end.get_line_offset() - (0 if for_op else 1), 0))
            t.set_line_offset(min(col, end.get_line_offset()))
            self._col_at = t.get_offset()
            return t, True, False
        if key in ("0", "Home"):
            return self._line_start(line), False, False
        if key == "^":
            return self._first_nonblank(line), False, False
        if key in ("$", "End"):
            t = self._line_end(self._line_start(line + n - 1))
            if not for_op and not t.starts_line():
                t.backward_char()
            return t, False, for_op and not t.starts_line() and False
        if key in ("gg", "G"):
            if has_count:
                target = n - 1
            else:
                target = 0 if key == "gg" else self.buf.get_line_count() - 1
            return self._first_nonblank(target), True, False
        if key in "wW" and len(key) == 1:
            big = key == "W"
            for _i in range(n):
                it = self._word_forward(it, big)
            if for_op and it.get_line() > line and it.starts_line():
                # dw at the end of a line does not take the newline
                it = self._line_end(self._line_start(it.get_line() - 1))
            return it, False, False
        if key in "bB" and len(key) == 1:
            for _i in range(n):
                it = self._word_backward(it, key == "B")
            return it, False, False
        if key in "eE" and len(key) == 1:
            for _i in range(n):
                it = self._word_end(it, key == "E")
            return it, False, True
        if len(key) == 2 and key[0] in "fFtT":
            self.last_find = (key[0], key[1])
            t = self._find(it, key[0], key[1], n)
            return (t, False, key[0] in "ft") if t else None
        if key in (";", ","):
            if not self.last_find:
                return None
            c, target = self.last_find
            if key == ",":
                c = {"f": "F", "F": "f", "t": "T", "T": "t"}[c]
            t = self._find(it, c, target, n, repeat=True)
            return (t, False, c in "ft") if t else None
        if key == "%":
            t = self._match_bracket(it)
            return (t, False, True) if t else None
        return None

    def _visible_lines(self):
        rect = self.view.get_visible_rect()
        top, _h = self.view.get_line_yrange(self.buf.get_start_iter())
        _y, h = self.view.get_line_yrange(self._cur())
        return max(int(rect.height / max(h, 1)), 4)

    def _word_forward(self, it, big):
        it = it.copy()
        c = _cls(self._char(it))
        if big:
            c = 1 if c else 0
        if c:
            while not it.is_end():
                k = _cls(self._char(it))
                if (1 if k else 0) != 1 if big else k != c:
                    break
                it.forward_char()
        while not it.is_end() and _cls(self._char(it)) == 0:
            if it.ends_line() and it.starts_line():
                break               # an empty line is a word
            it.forward_char()
            if it.starts_line() and it.ends_line():
                break
        return it

    def _word_backward(self, it, big):
        it = it.copy()
        if it.is_start():
            return it
        it.backward_char()
        while not it.is_start() and _cls(self._char(it)) == 0:
            it.backward_char()
        c = _cls(self._char(it))
        while not it.is_start():
            prev = it.copy()
            prev.backward_char()
            k = _cls(self._char(prev))
            if (k == 0) if big else (k != c):
                break
            it = prev
        return it

    def _word_end(self, it, big):
        it = it.copy()
        if not it.is_end():
            it.forward_char()
        while not it.is_end() and _cls(self._char(it)) == 0:
            it.forward_char()
        c = _cls(self._char(it))
        while not it.is_end():
            nxt = it.copy()
            nxt.forward_char()
            k = _cls(self._char(nxt))
            if nxt.is_end() or ((k == 0) if big else (k != c)):
                break
            it = nxt
        return it

    def _find(self, it, c, target, n, repeat=False):
        it = it.copy()
        line = it.get_line()
        fwd = c in "ft"
        for i in range(n):
            t = it.copy()
            if c in "tT" and (repeat or i > 0):
                # ; after t must get past the character it stopped before
                (t.forward_char if fwd else t.backward_char)()
            while True:
                ok = t.forward_char() if fwd else t.backward_char()
                if not ok or t.get_line() != line or (fwd and t.ends_line()):
                    return None
                if t.get_char() == target:
                    break
            it = t
        if c == "t":
            it.backward_char()
        elif c == "T":
            it.forward_char()
        return it

    def _match_bracket(self, it):
        pairs = {"(": ")", "[": "]", "{": "}"}
        back = {v: k for k, v in pairs.items()}
        it = it.copy()
        end = self._line_end(it)
        while it.compare(end) < 0 and self._char(it) not in pairs and self._char(it) not in back:
            it.forward_char()
        ch = self._char(it)
        if ch in pairs:
            want, fwd = pairs[ch], True
        elif ch in back:
            want, fwd = back[ch], False
        else:
            return None
        depth = 0
        t = it.copy()
        while True:
            c = self._char(t)
            if c == ch:
                depth += 1
            elif c == want:
                depth -= 1
                if depth == 0:
                    return t
            if not (t.forward_char() if fwd else t.backward_char()):
                return None

    # --- ranges and the register
    def _range(self, target, linewise, inclusive):
        a, b = self._cur(), target.copy()
        if a.compare(b) > 0:
            a, b = b, a
        if linewise:
            a = self._line_start(a.get_line())
            b = self._line_start(b.get_line())
            if not b.forward_line():
                b = self.buf.get_end_iter()
        elif inclusive and not b.is_end():
            b.forward_char()
        return a, b

    def _yank(self, a, b, linewise):
        text = self.buf.get_text(a, b, True)
        if linewise and not text.endswith("\n"):
            text += "\n"
        self.register = (text, linewise)

    def _delete_lines(self, a, b):
        """Delete whole lines a..b; at the end of the buffer also the
        newline before them."""
        if b.is_end() and not a.is_start() and not self.buf.get_text(a, b, True).endswith("\n"):
            a.backward_char()
        self.buf.delete_interactive(a, b, True)

    def _operator(self, op, motion, n, has_count):
        if motion == op:                    # dd cc yy
            line = self._cur().get_line()
            last = min(line + n - 1, self.buf.get_line_count() - 1)
            target = self._line_start(last)
            linewise, inclusive = True, False
        else:
            if op == "c" and motion in ("w", "W") and _cls(self._char(self._cur())) != 0:
                # cw is ce, as in vi, but from the last character of a word
                # it changes only that character
                big = motion == "W"
                t = self._cur()
                nxt = t.copy()
                nxt.forward_char()
                k, c = _cls(self._char(nxt)), _cls(self._char(t))
                if not ((k != 0) if big else (k == c)):
                    n -= 1
                for _i in range(n):
                    t = self._word_end(t, big)
                r = (t, False, True)
            else:
                r = self._motion(motion, n, has_count, for_op=True)
            if r is None:
                return
            target, linewise, inclusive = r
        a, b = self._range(target, linewise, inclusive)
        if op != "y":
            self._start_change()
        self._yank(a, b, linewise)
        if op == "y":
            self._place(a)
            self._clamp()
            self.message("%d line(s) yanked" % self.register[0].count("\n") if linewise else "")
            return
        if op == "d":
            if linewise:
                self._delete_lines(a, b)
                self._place(self._first_nonblank(a.get_line()))
            else:
                self.buf.delete_interactive(a, b, True)
                self._place(a)
            self._clamp()
        else:                               # c
            if linewise:
                # keep the line, empty it
                b2 = b.copy()
                if b2.get_line() > a.get_line() or (b2.is_end() and b2.starts_line() and not b2.is_start()):
                    b2.backward_char()
                if b2.get_char() != "\n" and not b2.is_end():
                    b2 = self._line_end(b2)
                self.buf.delete_interactive(a, b2, True)
            else:
                self.buf.delete_interactive(a, b, True)
            self._set_mode(INSERT)

    # --- the other commands of normal mode
    def _command(self, rest, count):
        n = count or 1
        cmd = rest
        r = self._motion(cmd, n, count is not None) if cmd in self.MOTION_KEYS or \
            (len(cmd) == 2 and cmd[0] in "fFtT") or cmd.startswith("C-") and cmd != "C-r" else None
        if r is not None:
            self._place(r[0], keep_col=r[1] and cmd not in ("gg", "G", "Return"))
            self._clamp()
            return
        it = self._cur()
        line = it.get_line()
        if cmd in ("i", "a", "I", "A", "o", "O"):
            self._start_change()
            if cmd == "a" and not it.ends_line():
                it.forward_char()
            elif cmd == "I":
                it = self._first_nonblank(line)
            elif cmd == "A":
                it = self._line_end(it)
            elif cmd == "o":
                it = self._line_end(it)
                self.buf.place_cursor(it)
                self._type("\n")
                it = self._cur()
            elif cmd == "O":
                it = self._line_start(line)
                self.buf.place_cursor(it)
                self._type("\n")
                it = self._line_start(line)
            self.buf.place_cursor(it)
            self._set_mode(INSERT)
        elif cmd in ("x", "X", "s", "D", "C", "S", "Y"):
            mapping = {"x": ("d", "l"), "X": ("d", "h"), "s": ("c", "l"), "D": ("d", "$"),
                       "C": ("c", "$"), "S": ("c", "c"), "Y": ("y", "y")}
            op, motion = mapping[cmd]
            if cmd in ("x", "s") and self._cur().ends_line():
                if cmd == "s":
                    self._start_change()
                    self._set_mode(INSERT)
                return
            self._operator(op, motion, n, count is not None)
        elif cmd in ("p", "P"):
            text, linewise = self.register
            if not text:
                return
            self._start_change()
            text = text * n
            if linewise:
                if cmd == "p":
                    at = self._line_end(it)
                    if at.is_end():
                        self.buf.place_cursor(at)
                        self._type("\n" + text.rstrip("\n"))
                        self._place(self._first_nonblank(line + 1))
                        return
                    at.forward_char()
                else:
                    at = self._line_start(line)
                target = at.get_line()
                self.buf.place_cursor(at)
                self._type(text)
                self._place(self._first_nonblank(target))
            else:
                if cmd == "p" and not it.ends_line():
                    it.forward_char()
                self.buf.place_cursor(it)
                self._type(text)
                it = self._cur()
                it.backward_char()
                self._place(it)
        elif cmd == "J":
            self._start_change()
            for _i in range(max(n - 1, 1)):
                end = self._line_end(self._cur())
                if end.is_end():
                    break
                nxt = end.copy()
                nxt.forward_char()
                while not nxt.ends_line() and nxt.get_char() in " \t":
                    nxt.forward_char()
                start = end.copy()
                while not start.starts_line():
                    prev = start.copy()
                    prev.backward_char()
                    if prev.get_char() not in " \t":
                        break
                    start = prev
                join = "" if nxt.ends_line() or self._char(nxt) == ")" else " "
                self.buf.delete_interactive(start, nxt, True)
                it = self._cur()
                it = self._line_end(it) if False else start
                self.buf.place_cursor(start)
                self._type(join)
                it = self._cur()
                if join:
                    it.backward_char()
                self._place(it)
        elif len(cmd) == 2 and cmd[0] == "r":
            end = it.copy()
            for _i in range(n):
                if end.ends_line():
                    return
                end.forward_char()
            self._start_change()
            self.buf.delete_interactive(it, end, True)
            self.buf.place_cursor(self._cur())
            self._type(cmd[1] * n)
            it = self._cur()
            it.backward_char()
            self._place(it)
        elif cmd == "~":
            self._start_change()
            for _i in range(n):
                it = self._cur()
                if it.ends_line():
                    break
                end = it.copy()
                end.forward_char()
                c = it.get_char()
                self.buf.delete_interactive(it, end, True)
                self._type(c.lower() if c.isupper() else c.upper())
            self._clamp()
        elif cmd == "u":
            for _i in range(n):
                self._undo()
            self._clamp()
        elif cmd == "C-r":
            for _i in range(n):
                self._redo()
            self._clamp()
        elif cmd == ".":
            self._repeat(n)
        elif cmd in ("v", "V"):
            self.buf.move_mark(self.anchor, it)
            self._set_mode(VISUAL if cmd == "v" else VLINE)
            self._show_visual()
        elif cmd in (":", "/", "?"):
            self._open_cmdline(cmd)
        elif cmd in ("n", "N"):
            if self.last_search:
                pat, fwd = self.last_search
                self._search(pat, fwd if cmd == "n" else not fwd, n)
        elif cmd == "*":
            a, b = it.copy(), it.copy()
            while not a.starts_line():
                prev = a.copy()
                prev.backward_char()
                if _cls(prev.get_char()) != 1:
                    break
                a = prev
            while not b.ends_line() and _cls(b.get_char()) == 1:
                b.forward_char()
            word = self.buf.get_text(a, b, True)
            if word:
                self.last_search = (r"\b%s\b" % re.escape(word), True)
                self._search(self.last_search[0], True, n)
        elif cmd in ("gg",):
            pass
        else:
            self.message("Not a vi command here: %s" % rest)

    def _undo(self):
        if hasattr(self.view, "undo"):
            self.view.undo()
        elif self.buf.can_undo():
            self.buf.undo()

    def _redo(self):
        if hasattr(self.view, "redo"):
            self.view.redo()
        elif self.buf.can_redo():
            self.buf.redo()

    def _repeat(self, n):
        keys = list(self.last_change)
        if not keys:
            return
        self.replaying = True
        try:
            for _i in range(n):
                for k in keys:
                    self.on_key(k)
                if self.mode == INSERT:
                    self.on_key(_Key(Gdk.KEY_Escape, 0))
        finally:
            self.replaying = False
            self._finish_change()

    # --- visual mode
    def _show_visual(self):
        a = self.buf.get_iter_at_mark(self.anchor)
        c = self._cur()
        if self.mode == VLINE:
            s, e = (a, c) if a.compare(c) <= 0 else (c, a)
            s = self._line_start(s.get_line())
            e = self._line_end(e)
            if not e.is_end():
                e.forward_char()
            lo, hi = s, e
        else:
            lo, hi = (a, c.copy()) if a.compare(c) <= 0 else (c.copy(), a.copy())
            if not hi.is_end():
                hi.forward_char()
        # select lo..hi; the insert mark stays where the cursor is
        cursor = c.get_offset()
        self.buf.select_range(hi, lo) if cursor >= a.get_offset() else self.buf.select_range(lo, hi)
        self._visual_span = (lo.get_offset(), hi.get_offset(), cursor)

    def _visual_cursor(self):
        return self.buf.get_iter_at_offset(self._visual_span[2])

    def _visual_command(self, rest, count):
        n = count or 1
        # motions move the cursor end of the selection
        self.buf.place_cursor(self._visual_cursor())
        r = self._motion(rest, n, count is not None) if rest in self.MOTION_KEYS or \
            (len(rest) == 2 and rest[0] in "fFtT") or rest in ("C-d", "C-u", "C-f", "C-b") else None
        if r is not None:
            self.buf.move_mark(self.buf.get_insert(), r[0])
            self._show_visual()
            return
        lo = self.buf.get_iter_at_offset(self._visual_span[0])
        hi = self.buf.get_iter_at_offset(self._visual_span[1])
        linewise = self.mode == VLINE
        if rest in ("v", "V"):
            new = VISUAL if rest == "v" else VLINE
            if new == self.mode:
                self.buf.place_cursor(self._visual_cursor())
                self._set_mode(NORMAL)
            else:
                self.mode = new
                self._show_visual()
            return
        if rest in ("d", "x", "y", "c", "D", "X", "Y", "C", "s"):
            op = {"x": "d", "X": "d", "D": "d", "Y": "y", "C": "c", "s": "c"}.get(rest, rest)
            if rest in ("D", "X", "Y", "C"):
                linewise = True
                lo = self._line_start(lo.get_line())
                hi2 = hi.copy()
                if not hi2.starts_line() or hi2.compare(lo) == 0:
                    hi2 = self._line_end(hi2)
                    if not hi2.is_end():
                        hi2.forward_char()
                hi = hi2
            self._yank(lo, hi, linewise)
            self.mode = NORMAL
            self.buf.select_range(lo, lo)
            if op == "y":
                self.buf.place_cursor(lo)
                self._set_mode(NORMAL)
                return
            if self.recording is None and not self.replaying:
                self.recording = []
            self._begin_user_action()
            if op == "d":
                if linewise:
                    line = lo.get_line()
                    self._delete_lines(lo, hi)
                    self.buf.place_cursor(self._first_nonblank(line))
                else:
                    self.buf.delete_interactive(lo, hi, True)
                    self.buf.place_cursor(self._cur())
                self._set_mode(NORMAL)
            else:
                if linewise and hi.starts_line() and hi.compare(lo) > 0:
                    hi.backward_char()
                self.buf.delete_interactive(lo, hi, True)
                self._set_mode(INSERT)
            return
        if rest in (":",):
            self.buf.place_cursor(self._visual_cursor())
            self._set_mode(NORMAL)
            self._open_cmdline(":", "'<,'>" if False else "%d,%d" % (
                lo.get_line() + 1, max(hi.get_line() + (0 if hi.starts_line() and hi.compare(lo) > 0 else 1), lo.get_line() + 1)))
            return
        if rest == "~":
            text = self.buf.get_text(lo, hi, True).swapcase()
            self._begin_user_action()
            self.buf.delete_interactive(lo, hi, True)
            self.buf.insert_interactive(lo, text, -1, True)
            self._end_user_action()
            self.buf.place_cursor(self.buf.get_iter_at_offset(self._visual_span[0]))
            self._set_mode(NORMAL)
            return
        self.message("Not a visual command: %s" % rest)

    # --- the command line
    def _open_cmdline(self, prompt, text=""):
        self.l_prompt.set_text(prompt)
        self.entry.set_text(text)
        self.entry.show()
        self.l_msg.hide()
        self.entry.grab_focus()
        self.entry.set_position(-1)

    def _close_cmdline(self):
        self.entry.hide()
        self.l_prompt.set_text("")
        self.l_msg.show()
        self.view.grab_focus()

    def _cmdline_key(self, event):
        name = Gdk.keyval_name(event.keyval) or ""
        if name == "Escape" or (name == "BackSpace" and not self.entry.get_text()):
            self._close_cmdline()
            self._show()
            return True
        if name in ("Return", "KP_Enter"):
            prompt, text = self.l_prompt.get_text(), self.entry.get_text()
            self._close_cmdline()
            if prompt == ":":
                self._ex(text.strip())
            elif text:
                self.last_search = (text, prompt == "/")
                self._search(text, prompt == "/", 1)
            elif self.last_search:
                self._search(self.last_search[0], prompt == "/", 1)
            self._show()
            return True
        ch = Gdk.keyval_to_unicode(event.keyval)
        if ch == ord("$"):
            # gmoccapy would eat it
            pos = self.entry.get_position()
            self.entry.insert_text("$", pos)
            self.entry.set_position(pos + 1)
            return True
        return False

    def _search(self, pattern, forward, n):
        text = self.buf.get_text(self.buf.get_start_iter(), self.buf.get_end_iter(), True)
        try:
            rx = re.compile(pattern)
        except re.error as e:
            self.message("Bad pattern: %s" % e)
            return
        pos = self._cur().get_offset()
        hits = [m.start() for m in rx.finditer(text)]
        if not hits:
            self.message("Not found: %s" % pattern)
            return
        for _i in range(n):
            if forward:
                after = [h for h in hits if h > pos]
                pos, wrapped = (after[0], False) if after else (hits[0], True)
            else:
                before = [h for h in hits if h < pos]
                pos, wrapped = (before[-1], False) if before else (hits[-1], True)
        self.message("search wrapped" if wrapped else "")
        self._place(self.buf.get_iter_at_offset(pos))

    def _ex(self, text):
        """: commands"""
        if not text:
            return
        if re.fullmatch(r"\d+", text):
            self._place(self._first_nonblank(int(text) - 1))
            return
        if text == "$":
            self._place(self._first_nonblank(self.buf.get_line_count() - 1))
            return
        if text in ("w", "w!"):
            self._save()
            return
        if text in ("wq", "x", "wq!", "x!"):
            if self._save():
                self._quit(False)
            return
        if text in ("q", "q!"):
            self._quit(text == "q!")
            return
        m = re.fullmatch(r"(%|\d+(?:,\d+)?|\.)?\s*s(\W)(.*?)(?<!\\)\2(.*?)(?:(?<!\\)\2([gi]*))?", text)
        if m:
            self._substitute(m.group(1), m.group(3), m.group(4), m.group(5) or "")
            return
        self.message("Not a command: %s" % text)

    def _save(self):
        if self.save_hook is None:
            self.message("Cannot save here")
            return False
        ok = self.save_hook()
        if ok is not None:
            self.message("Saved" if ok else "Not saved")
        return ok is not False

    def _quit(self, force):
        if self.quit_hook is None:
            self.message("Cannot quit here")
            return
        if not force and self.modified is not None and self.modified():
            self.message("No write since last change (add ! to override)")
            return
        self.quit_hook(force)

    def _substitute(self, rng, pat, rep, flags):
        cur = self._cur().get_line()
        if rng == "%":
            first, last = 0, self.buf.get_line_count() - 1
        elif rng and rng != ".":
            parts = [int(x) - 1 for x in rng.split(",")]
            first, last = parts[0], parts[-1]
        else:
            first = last = cur
        try:
            rx = re.compile(pat, re.I if "i" in flags else 0)
        except re.error as e:
            self.message("Bad pattern: %s" % e)
            return
        # vi writes & for the match, \1 for a group
        rep = re.sub(r"(?<!\\)&", r"\\g<0>", rep)
        a = self._line_start(first)
        b = self._line_start(last)
        b = self._line_end(b)
        old = self.buf.get_text(a, b, True)
        lines = old.split("\n")
        total = 0
        out = []
        for ln in lines:
            new, k = rx.subn(rep, ln, count=0 if "g" in flags else 1)
            out.append(new)
            total += k
        if not total:
            self.message("Not found: %s" % pat)
            return
        self._begin_user_action()
        self.buf.delete_interactive(a, b, True)
        self.buf.insert_interactive(a, "\n".join(out), -1, True)
        self._end_user_action()
        self._place(self._first_nonblank(last))
        self.message("%d substitution(s)" % total)
