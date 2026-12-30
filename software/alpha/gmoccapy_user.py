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
# G7x_cycle: LOAD / GO / STOP in the bottom button bar, so that the hardware
# buttons below the screen (gmoccapy.h-button.button-N, which press the N-th
# slot of the bar in view) work for them.  The bar is an extra page of
# ntb_button, shown while the G7x_cycle user tab is in view.  The buttons
# pulse the panel's pins g7x_cycle.load / go / stop; LOAD and GO follow
# g7x_cycle.ready.  The slots match the AUTO bar: LOAD 0, GO 2 (run),
# STOP 3.
from gi.repository import Gtk as _g7x_Gtk, GLib as _g7x_GLib


def _g7x_setup(gui=self, hal=_g7x_hal, Gtk=_g7x_Gtk, GLib=_g7x_GLib):
    nb = gui.widgets.ntb_button
    bar = Gtk.ButtonBox(orientation=Gtk.Orientation.HORIZONTAL)
    bar.set_homogeneous(True)

    def pulse(button, pin):
        try:
            hal.set_p("g7x_cycle." + pin, "1")
        except Exception:
            return      # no G7x_cycle panel
        GLib.timeout_add(200, lambda: hal.set_p("g7x_cycle." + pin, "0") and False)

    def button(text, pin):
        b = Gtk.Button(label=text)
        b.set_size_request(90, 56)
        b.set_halign(Gtk.Align.CENTER)
        b.set_valign(Gtk.Align.CENTER)
        b.connect("clicked", pulse, pin)
        b.get_child().set_markup("<b>%s</b>" % text)
        return b

    load = button("LOAD", "load")
    go = button("GO", "go")
    for w in [load, None, go, button("STOP", "stop")] + [None] * 6:
        bar.pack_start(w or Gtk.Label(label=""), True, True, 0)
    bar.show_all()
    page = nb.append_page(bar, None)
    prev = [None]       # the page of ntb_button the G7x bar replaced

    def tab_in_view():
        if not gui.widgets.tbtn_user_tabs.get_active():
            return False
        tabs = gui.widgets.ntb_user_tabs
        child = tabs.get_nth_page(tabs.get_current_page())
        return child is not None and (tabs.get_tab_label_text(child) or "").strip() == "G7x_cycle"

    def mode_page():
        # gmoccapy's bar for the mode: _BB_MANUAL 0, _BB_MDI 1, _BB_AUTO 2
        if gui.widgets.rbt_auto.get_active():
            return 2
        if gui.widgets.rbt_mdi.get_active():
            return 1
        return 0

    def sync(*_args):
        """Show the G7x bar exactly while the G7x_cycle tab is in view."""
        current = nb.get_current_page()
        if tab_in_view():
            if current != page:
                prev[0] = current
                nb.set_current_page(page)
        elif current == page:
            # gmoccapy sets its own page after this when it changes the mode
            nb.set_current_page(prev[0] if prev[0] is not None else mode_page())
            prev[0] = None

    def poll():
        try:
            ready = bool(hal.get_value("g7x_cycle.ready"))
        except Exception:
            ready = False
        load.set_sensitive(ready)
        go.set_sensitive(ready)
        return True

    gui.widgets.tbtn_user_tabs.connect("toggled", sync)
    gui.widgets.ntb_user_tabs.connect_after("switch-page", sync)
    GLib.timeout_add(100, poll)


_g7x_setup()
