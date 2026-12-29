# gmoccapy USER_COMMAND_FILE: run by gmoccapy at the end of its start-up,
# inside its own __init__ (self is the gmoccapy object).
#
# G7x_cycle: gmoccapy leaves the user tabs whenever the mode changes to
# AUTO.  The panel's GO switches to AUTO to run its cycle, but the user
# should keep the panel (and its tool path) in view; LOAD should show the
# normal interface.  The panel says which by its HAL pin
# g7x_cycle.keep-user-tab, set while it switches to AUTO for GO.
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
