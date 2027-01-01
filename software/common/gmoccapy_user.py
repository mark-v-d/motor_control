# gmoccapy USER_COMMAND_FILE: run by gmoccapy at the end of its start-up,
# inside its own __init__ (self is the gmoccapy object).
#
# G7x_cycle: gmoccapy leaves the user tabs whenever the mode changes to
# AUTO or MANUAL.  The panel's GO switches to AUTO to run its cycle, and
# back to MANUAL when it has finished or STOP stopped it, but the user
# should keep the panel (and its tool path) in view; LOAD should show the
# normal interface.  The panel says which by its HAL pin
# g7x_cycle.keep-user-tab, set while it switches the mode for GO and STOP.
# This handler is connected after gmoccapy's own, so it runs after it and
# undoes its hiding of the user tabs.
import hal as _g7x_hal


def _g7x_keep_user_tab(widget, gui=self, hal=_g7x_hal):
    try:
        keep = hal.get_value("g7x_cycle.keep-user-tab")
    except Exception:
        return          # no G7x_cycle panel
    if keep and gui.user_tabs_enabled and not gui.widgets.tbtn_user_tabs.get_active():
        gui.widgets.tbtn_user_tabs.set_active(True)


self.widgets.hal_status.connect("mode-auto", _g7x_keep_user_tab)
self.widgets.hal_status.connect("mode-manual", _g7x_keep_user_tab)


# (gmoccapy exec()s this file inside a method: a function here sees the
# names defined here only when they are passed as default arguments.)
#
# Bottom bars of the user tabs, so that the hardware buttons below the
# screen (gmoccapy.h-button.button-N, which press the N-th slot of the bar
# in view) work for them.  Each bar is an extra page of ntb_button, shown
# while its user tab is in view; its buttons pulse the panel's pins.
#  - G7x_cycle: LOAD / GO / STOP pulse g7x_cycle.load / go / stop; LOAD and
#    GO follow g7x_cycle.ready.  The slots match the AUTO bar: LOAD 0,
#    GO 2 (run), STOP 3.  TOUCH Z0 (slot 9, g7x_cycle.touch-z) is shown
#    only while g7x_cycle.touch-z-ok is true: DRILL with a drill loaded,
#    or FACE, where it is labelled SET Z0 (g7x_cycle.set-z0).
#  - G7x_editor: LOAD (slot 0, as in G7x_cycle) and from slot 2 the row
#    buttons, pins
#    g7x_editor.load / add / insert / remove / up / down / reverse; LOAD
#    follows g7x_editor.ready.
#  - G7x_program: LOAD (slot 0) and from slot 2 the step buttons, pins
#    g7x_program.load / add / insert / remove / up / down / copy; LOAD
#    follows g7x_program.ready.
from gi.repository import Gtk as _g7x_Gtk, GLib as _g7x_GLib


def _g7x_setup(gui=self, hal=_g7x_hal, Gtk=_g7x_Gtk, GLib=_g7x_GLib):
    nb = gui.widgets.ntb_button
    pages = {}          # user tab label -> page of ntb_button
    prev = [None]       # the page of ntb_button a tab's bar replaced

    def pulse(button, pin):
        try:
            hal.set_p(pin, "1")
        except Exception:
            return      # no such panel
        GLib.timeout_add(200, lambda: hal.set_p(pin, "0") and False)

    def bar(tab, comp, slots):
        """A bar of 10 slots for user tab `tab`: slots are (text, pin of
        component comp) or None.  Returns {pin: button}."""
        box = Gtk.ButtonBox(orientation=Gtk.Orientation.HORIZONTAL)
        box.set_homogeneous(True)
        buttons = {}
        for slot in (list(slots) + [None] * 10)[:10]:
            if slot is None:
                box.pack_start(Gtk.Label(label=""), True, True, 0)
                continue
            text, pin = slot
            b = Gtk.Button(label=text)
            b.set_size_request(90, 56)
            b.set_halign(Gtk.Align.CENTER)
            b.set_valign(Gtk.Align.CENTER)
            b.connect("clicked", pulse, "%s.%s" % (comp, pin))
            b.get_child().set_markup("<b>%s</b>" % text)
            box.pack_start(b, True, True, 0)
            buttons[pin] = b
        box.show_all()
        pages[tab] = nb.append_page(box, None)
        return buttons

    cycle = bar("G7x_cycle", "g7x_cycle",
                [("LOAD", "load"), None, ("GO", "go"), ("STOP", "stop"),
                 None, None, None, None, None, ("TOUCH Z0", "touch-z")])
    editor = bar("G7x_editor", "g7x_editor",
                 [("LOAD", "load"), None, ("ADD", "add"), ("INSERT", "insert"),
                  ("REMOVE", "remove"), ("▲ UP", "up"), ("▼ DOWN", "down"),
                  ("REVERSE", "reverse")])
    program = bar("G7x_program", "g7x_program",
                  [("LOAD", "load"), None, ("ADD", "add"), ("INSERT", "insert"),
                   ("REMOVE", "remove"), ("▲ UP", "up"), ("▼ DOWN", "down"),
                   ("COPY", "copy")])

    def tab_in_view():
        """The label of the user tab in view, or None."""
        if not gui.widgets.tbtn_user_tabs.get_active():
            return None
        tabs = gui.widgets.ntb_user_tabs
        child = tabs.get_nth_page(tabs.get_current_page())
        return None if child is None else (tabs.get_tab_label_text(child) or "").strip()

    def mode_page():
        # gmoccapy's bar for the mode: _BB_MANUAL 0, _BB_MDI 1, _BB_AUTO 2
        if gui.widgets.rbt_auto.get_active():
            return 2
        if gui.widgets.rbt_mdi.get_active():
            return 1
        return 0

    def sync(*_args):
        """Show a tab's bar exactly while that user tab is in view."""
        current = nb.get_current_page()
        want = pages.get(tab_in_view())
        ours = current in pages.values()
        if want is not None:
            if current != want:
                if not ours:
                    prev[0] = current
                nb.set_current_page(want)
        elif ours:
            # gmoccapy sets its own page after this when it changes the mode
            nb.set_current_page(prev[0] if prev[0] is not None else mode_page())
            prev[0] = None

    def ready(pin):
        try:
            return bool(hal.get_value(pin))
        except Exception:
            return False

    def poll():
        r = ready("g7x_cycle.ready")
        cycle["load"].set_sensitive(r)
        cycle["go"].set_sensitive(r)
        # hidden, not removed, so the other buttons keep their slots
        touch = ready("g7x_cycle.touch-z-ok")
        cycle["touch-z"].set_opacity(1.0 if touch else 0.0)
        cycle["touch-z"].set_sensitive(touch)
        text = "SET Z0" if ready("g7x_cycle.set-z0") else "TOUCH Z0"
        if cycle["touch-z"].get_child().get_text() != text:
            cycle["touch-z"].get_child().set_markup("<b>%s</b>" % text)
        editor["load"].set_sensitive(ready("g7x_editor.ready"))
        program["load"].set_sensitive(ready("g7x_program.ready"))
        return True

    gui.widgets.tbtn_user_tabs.connect("toggled", sync)
    gui.widgets.ntb_user_tabs.connect_after("switch-page", sync)
    GLib.timeout_add(100, poll)


_g7x_setup()


# LEDs in the vertical keys: gmoccapy.mode_setup is high while the settings
# page is shown, gmoccapy.mode_user while the user tabs are shown.  gmoccapy
# is already ready when this file runs, so the pins are added between
# unready() and ready().  POSTGUI_HALFILE runs after this file, so it can
# net them.  A gmoccapy that makes the pins itself is left alone.
def _led_setup(gui=self, hal=_g7x_hal):
    try:
        hal.get_value("gmoccapy.mode_setup")
        return          # this gmoccapy has the pins already
    except Exception:
        pass
    comp = gui.halcomp
    comp.unready()
    comp.newpin("mode_setup", hal.Type.BOOL, hal.Dir.OUT)
    comp.newpin("mode_user", hal.Type.BOOL, hal.Dir.OUT)
    comp.ready()

    # read the button, not the signal: when access to the settings is
    # refused, gmoccapy turns the button off again inside its handler
    def setup(widget):
        comp["mode_setup"] = gui.widgets.tbtn_setup.get_active()

    def user(widget):
        comp["mode_user"] = gui.widgets.tbtn_user_tabs.get_active()

    gui.widgets.tbtn_setup.connect_after("toggled", setup)
    gui.widgets.tbtn_user_tabs.connect_after("toggled", user)
    setup(None)
    user(None)


_led_setup()


# Keep the screen from blanking while a program runs or while the buttons
# of the panel (hal_input, pins input.N.key-* / btn-*) are used: X does not
# see either as activity.  The screensaver timers are reset with
# "xset s reset" and "xdg-screensaver reset", at most every 30 s; no fake
# key or pointer events are sent, as these could disturb shift-jog.
import os as _ss_os
import shutil as _ss_shutil
import subprocess as _ss_subprocess
import time as _ss_time


def _screensaver_setup(gui=self, hal=_g7x_hal, GLib=_g7x_GLib, os=_ss_os,
                       shutil=_ss_shutil, subprocess=_ss_subprocess,
                       time=_ss_time):
    interval = 30.0
    cmds = []
    if shutil.which("xset") and os.environ.get("DISPLAY"):
        cmds.append(["xset", "s", "reset"])
    if shutil.which("xdg-screensaver"):
        cmds.append(["xdg-screensaver", "reset"])
    if not cmds:
        return
    state = {"last": -interval, "children": [], "pins": None,
             "values": {}, "scan": 0.0}

    def poke():
        now = time.monotonic()
        if now - state["last"] < interval:
            return
        state["last"] = now
        # reap the previous poke's children, so no zombies are left behind
        state["children"] = [p for p in state["children"] if p.poll() is None]
        for cmd in cmds:
            try:
                state["children"].append(subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, close_fds=True))
            except OSError:
                pass

    def input_pins():
        names = []
        for p in hal.get_info_pins():
            name = p["NAME"]
            parts = name.split(".")
            if (len(parts) == 3 and parts[0] == "input"
                    and parts[2].startswith(("key-", "btn-"))
                    and not parts[2].endswith("-not")
                    and p["TYPE"] == hal.Type.BOOL
                    and p["DIRECTION"] == hal.Dir.OUT):
                names.append(name)
        return names

    def buttons():
        # find the hal_input pins; look again now and then while there are none
        now = time.monotonic()
        if not state["pins"] and now - state["scan"] > 5.0:
            state["scan"] = now
            state["pins"] = input_pins()
        changed = False
        for name in state["pins"] or ():
            try:
                value = hal.get_value(name)
            except Exception:
                state["pins"] = None        # hal_input went away
                break
            if state["values"].get(name, value) != value:
                changed = True
            state["values"][name] = value
        if changed:
            poke()
        return True

    def running():
        if gui.GSTAT.is_interp_running():
            poke()
        return True

    GLib.timeout_add(100, buttons)
    GLib.timeout_add(1000, running)


_screensaver_setup()


# Lathe tool editor: an "ISO" button next to the calculator button fills
# the selected tool's D (2 x nose radius), I, J and Q from an ISO 5608
# holder or ISO 6261 boring bar code, optionally followed by an ISO 1832
# insert code (iso_tool.py, iso_tool_dialog.py, next to this file).  The
# code and the toolpost position ("@P<n>") go into the tool comment.
import os as _iso_os
import sys as _iso_sys


def _iso_setup(gui=self, os=_iso_os, sys=_iso_sys, Gtk=_g7x_Gtk):
    if not gui.lathe_mode or hasattr(gui, "on_btn_iso_tool_code_clicked"):
        return          # no lathe, or a gmoccapy with its own ISO button
    here = os.path.dirname(os.path.abspath(os.path.expanduser(
        gui.get_ini_info.get_user_command_file())))
    if here not in sys.path:
        sys.path.insert(0, here)
    import iso_tool
    import iso_tool_dialog

    def clicked(widget):
        tooledit = gui.widgets.tooledit1
        model, treeiter = tooledit.view1.get_selection().get_selected()
        if treeiter is None:
            gui.dialogs.warning_dialog(gui, _("No tool selected"),
                                       _("Select the tool to fill in first."))
            return
        # the view shows a filtered model; write to the underlying list store
        if isinstance(model, Gtk.TreeModelFilter):
            treeiter = model.convert_iter_to_child_iter(treeiter)
            model = model.get_model()
        row = model.get_path(treeiter).get_indices()[0]
        tool = model[row][1]
        comment = model[row][16]
        orientation = model[row][15]
        if comment.strip() == "comment":
            comment = ""

        result = iso_tool_dialog.iso_tool_dialog(
            gui.widgets.window1, iso_tool, tool, comment, orientation,
            gui.backtool_lathe)
        if result is None:
            return
        if result["diameter"] is not None:
            tooledit.validate_input(row, str(result["diameter"]), 12)
        tooledit.validate_input(row, str(result["front"]), 13)
        tooledit.validate_input(row, str(result["back"]), 14)
        tooledit.validate_input(row, str(result["orientation"]), 15)
        # the comment keeps the code and the toolpost position ("@P<n>")
        tooledit.validate_input(row, result["code"], 16)
        tooledit.edited = True

    calculator = gui.widgets.tooledit1.btn_calculator
    box = calculator.get_parent()
    button = Gtk.Button.new_with_label("ISO")
    button.set_size_request(56, 56)
    button.set_tooltip_text(_("Fill diameter, angles and orientation of the selected tool from an ISO tool code"))
    button.connect("clicked", clicked)
    button.show_all()
    box.pack_start(button, False, False, 0)
    # right after the calculator button, as in the gmoccapy patch
    box.reorder_child(button, box.get_children().index(calculator) + 1)


_iso_setup()


# Tool editor: save the tool table the way LinuxCNC itself writes it
# (tooldata_format_toolline: "T1   P1   D+0.400000 X+52.532100 ... ;comment"),
# leaving out the zero values, instead of the editor's "Y0.0 A0.0 B0.0 ...".
# Replaces the editor's save(); gmoccapy's Save button calls
# tooledit1.save(None).  Checks, the .bak copy and the reload into LinuxCNC
# are as in the editor's own save().
def _tooltable_setup(gui=self):
    import os
    import shutil
    import linuxcnc

    tooledit = gui.widgets.tooledit1
    # columns of the editor's model: 1 T, 2 P, 3-11 X Y Z A B C U V W,
    # 12 D, 13 I, 14 J, 15 Q, 16 comment; LinuxCNC writes D first
    floats = [(12, "D"), (3, "X"), (4, "Y"), (5, "Z"), (6, "A"), (7, "B"),
              (8, "C"), (9, "U"), (10, "V"), (11, "W"), (13, "I"), (14, "J")]

    def warn(msg):
        header = _("Tool table, value error:")
        if tooledit.ext_dialog is not None:
            tooledit.ext_dialog(msg, header)
        else:
            tooledit.warning_dialog(header + msg)

    def line(values):
        text = "T%-3d P%-3d" % (values[1], values[2])
        for col, letter in floats:
            value = float(str(values[col]).strip())
            if value:
                text += " %s%+f" % (letter, value)
        if values[15]:
            text += " Q%d" % values[15]
        comment = str(values[16]).strip()
        if comment:
            text += " ;" + comment
        return text

    def save(widget=None):
        if tooledit.toolfile is None:
            return
        # commit the text when click on save while in edit mode
        tooledit.commit_active_edit()
        rows = [list(row) for row in tooledit.model]
        tool_nbrs = []
        lines = []
        for number, values in enumerate(rows, 1):
            if values[1] in tool_nbrs:
                return warn(f"\nDuplicate tool number '{values[1]}'")
            if values[15] not in range(10):
                return warn(f"\nError in tool table line {number} in column orientation.\nValid range is 0 ~ 9.")
            tool_nbrs.append(values[1])
            try:
                lines.append(line(values))
            except ValueError:
                return warn(f"\nError in tool table line {number}: not a number.")

        shutil.copy(tooledit.toolfile, tooledit.toolfile + ".bak")
        with open(tooledit.toolfile, "w") as f:
            for text in lines:
                print(text, file=f)
            # make sure LinuxCNC reads the new table, not a cached one
            f.flush()
            os.fsync(f.fileno())
        # tell linuxcnc we changed the tool table entries
        try:
            linuxcnc.command().load_tool_table()
        except Exception:
            print(_("Reloading tooltable into linuxcnc failed"))

    tooledit.save = save


_tooltable_setup()


# G-code editor: a vi mode (gmoccapy_vi.py, next to this file), switched
# on and off with the VI button next to the search boxes; the choice is kept
# in the preference file.  While it is on and the editor has the focus, keys
# go to vi first, before gmoccapy's own shortcuts (which turn Escape into an
# abort and eat "$"); F-keys (F1 E-stop) stay gmoccapy's.  :w is the Save
# button (Save as for a new file), :q the Back button.
def _vi_setup(gui=self, os=_iso_os, sys=_iso_sys, Gtk=_g7x_Gtk, GLib=_g7x_GLib):
    from gi.repository import Gdk
    here = os.path.dirname(os.path.abspath(os.path.expanduser(
        gui.get_ini_info.get_user_command_file())))
    if here not in sys.path:
        sys.path.insert(0, here)
    import gmoccapy_vi
    w = gui.widgets
    view = w.gcode_view
    EDIT_PAGE = 6               # gmoccapy's _BB_EDIT

    def editing():
        return w.ntb_button.get_current_page() == EDIT_PAGE and view.get_editable()

    def save():
        if w.btn_save.get_sensitive():
            w.btn_save.clicked()
            gui.file_changed = False
            return True
        w.btn_save_as.clicked()
        return None

    def quit(force):
        if force:
            gui.file_changed = False
        w.btn_back_edit.clicked()

    vi = gmoccapy_vi.ViMode(view, save=save, quit=quit,
                            modified=lambda: gui.file_changed)
    gui.vi_mode = vi
    box = view.get_parent().get_parent()        # vbox_gcode
    box.pack_start(vi.bar, False, False, 0)
    vi.bar.set_no_show_all(True)
    vi.bar.hide()

    def show():
        on = vi.enabled and editing()
        vi.bar.set_visible(on)
        if on:
            for child in vi.bar.get_children():
                if child is not vi.entry:
                    child.show()
        view.set_overwrite(on and vi.mode != gmoccapy_vi.INSERT)

    def on_event(widget, event):
        if event.type not in (Gdk.EventType.KEY_PRESS, Gdk.EventType.KEY_RELEASE):
            return False
        if not (vi.enabled and editing() and (view.is_focus() or vi.entry.is_focus())):
            return False
        if event.type == Gdk.EventType.KEY_RELEASE:
            # gmoccapy aborts on an Escape release too
            name = Gdk.keyval_name(event.keyval) or ""
            return name in ("Escape", "dollar")
        return vi.on_key(event)

    w.window1.connect("event", on_event)

    def toggled(button):
        vi.set_enabled(button.get_active())
        gui.prefs.putpref("vi_mode", button.get_active())
        show()
        if editing():
            view.grab_focus()

    def page_switched(notebook, page, num):
        # after the switch (connect_after): gmoccapy's own handler has made
        # the editor read-only again when leaving it
        if num == EDIT_PAGE:
            vi.reset()
        show()

    button = Gtk.ToggleButton.new_with_label("VI")
    button.set_tooltip_text("vi keys in the editor: Esc for normal mode, i to type, "
                            ":w save, :q back")
    button.set_size_request(56, -1)
    button.connect("toggled", toggled)
    w.grid_search.attach(button, 9, 0, 1, 2)
    button.show()
    w.ntb_button.connect_after("switch-page", page_switched)
    # entering the editor, gmoccapy switches the page before it makes the
    # text editable
    view.connect("notify::editable", lambda *_a: show())
    button.set_active(bool(gui.prefs.getpref("vi_mode", False, bool)))
    show()


_vi_setup()
