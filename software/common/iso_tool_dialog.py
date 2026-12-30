"""The "Tool from ISO code" dialog of gmoccapy's tool editor (lathe).

Run from gmoccapy_user.py: the ISO button next to the tool editor's
calculator button opens it, and it fills the selected tool's D, I, J and Q
from an ISO tool code (see iso_tool.py).
"""

import math

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango

try:
    _                   # gmoccapy installs gettext's _ as a builtin
except NameError:
    def _(text):
        return text


# (dx, dz) of the nose centre relative to the imaginary tool tip, per orientation
_LATHE_SHAPES = {1: (1, -1), 2: (1, 1), 3: (-1, 1), 4: (-1, -1),
                 5: (0, -1), 6: (1, 0), 7: (0, 1), 8: (-1, 0)}


def _fg_color(widget):
    c = widget.get_style_context().get_color(Gtk.StateFlags.NORMAL)
    return c.red, c.green, c.blue


def _draw_orientation_picker(widget, cr, selected, xsign):
    """3x3 grid like the LinuxCNC orientation chart: each cell shows the nose
    circle with the imaginary tool tip (the point offsets refer to) as a dot.
    Screen: Z+ to the right, X+ down (front tool lathe) or up (back tool)."""
    w, h = widget.get_allocated_width(), widget.get_allocated_height()
    cell = min(w, h) / 3.0
    fg = _fg_color(widget)
    cr.set_line_width(1.5)
    for q in list(_LATHE_SHAPES) + [9]:
        dx, dz = _LATHE_SHAPES.get(q, (0, 0))
        col, row = 1 - dz, 1 - dx * xsign
        x0, y0 = col * cell, row * cell
        cx, cy = x0 + cell / 2, y0 + cell / 2
        r = cell * 0.22
        if q == selected:
            cr.set_source_rgba(0.25, 0.5, 0.95, 0.55)
            cr.rectangle(x0 + 2, y0 + 2, cell - 4, cell - 4)
            cr.fill()
        cr.set_source_rgba(fg[0], fg[1], fg[2], 0.35 if q == 9 else 1.0)
        cr.rectangle(x0 + 2, y0 + 2, cell - 4, cell - 4)
        cr.stroke()
        cr.arc(cx, cy, r, 0, 2 * math.pi)
        cr.stroke()
        # imaginary tip: on the circle's bounding box in the tip direction
        tx, ty = cx - dz * r, cy - dx * xsign * r
        if q != 9:
            # the two tangents that meet at the imaginary tip
            cr.set_source_rgba(fg[0], fg[1], fg[2], 0.6)
            if dz:
                cr.move_to(tx, ty); cr.line_to(cx, ty)
            if dx:
                cr.move_to(tx, ty); cr.line_to(tx, cy)
            cr.stroke()
            cr.set_source_rgb(0.9, 0.15, 0.15)
            cr.arc(tx, ty, 3.5, 0, 2 * math.pi)
            cr.fill()
        cr.set_source_rgba(fg[0], fg[1], fg[2], 0.35 if q == 9 else 1.0)
        cr.move_to(x0 + 6, y0 + 16)
        cr.show_text(str(q))
    return False


def _picker_cell_to_orientation(widget, x, y, xsign):
    w, h = widget.get_allocated_width(), widget.get_allocated_height()
    cell = min(w, h) / 3.0
    col, row = int(x // cell), int(y // cell)
    for q, (dx, dz) in _LATHE_SHAPES.items():
        if (col, row) == (1 - dz, 1 - dx * xsign):
            return q
    return None


def _draw_tool_preview(widget, cr, values, xsign):
    """The tool as the gremlin preview draws it, from I, J and Q."""
    w, h = widget.get_allocated_width(), widget.get_allocated_height()
    fg = _fg_color(widget)
    # axis arrows, bottom left
    cr.set_source_rgb(*fg)
    cr.set_line_width(1.5)
    ox, oy = 14, h - 50 if xsign > 0 else h - 14
    for (ex, ey, text) in ((40, 0, "Z+"), (0, 36 * xsign, "X+")):
        cr.move_to(ox, oy); cr.line_to(ox + ex, oy + ey); cr.stroke()
        ang = math.atan2(ey, ex)
        for da in (2.6, -2.6):
            cr.move_to(ox + ex, oy + ey)
            cr.line_to(ox + ex + 7 * math.cos(ang + da), oy + ey + 7 * math.sin(ang + da))
        cr.stroke()
        cr.move_to(ox + ex + (4 if ex else -6), oy + ey + (4 if ex else 12 * xsign))
        cr.show_text(text)
    cr.move_to(w - 150, h - 8)
    cr.show_text(_("red dot = tool tip point"))
    if values is None:
        return False

    dx, dz = _LATHE_SHAPES[values["orientation"]]
    lo = math.radians(min(values["front"], values["back"]))
    hi = math.radians(max(values["front"], values["back"]))
    # exaggerated nose radius, so the orientation is visible
    r = 12.0 if values["diameter"] != 0 else 0.0
    sz = min(w, h) * 0.38
    cmin, cmax = -math.pi / 2 + lo, -3 * math.pi / 2 + hi
    # same outline as the gremlin preview, in (X, Z)
    pts = [(r * dx + r * math.sin(cmin) + sz * math.sin(lo),
            r * dz + r * math.cos(cmin) + sz * math.cos(lo))]
    for i in range(37):
        t = cmin + i * (cmax - cmin) / 36.0
        pts.append((r * dx + r * math.sin(t), r * dz + r * math.cos(t)))
    pts.append((r * dx + r * math.sin(cmax) + sz * math.sin(hi),
                r * dz + r * math.cos(cmax) + sz * math.cos(hi)))

    # centre the drawing on the tool's bounding box
    xs = [z for x, z in pts] + [0]
    ys = [x * xsign for x, z in pts] + [0]
    cx = w / 2 - (min(xs) + max(xs)) / 2
    cy = h / 2 - (min(ys) + max(ys)) / 2 - 8
    def to_screen(x, z):
        return cx + z, cy + x * xsign

    cr.move_to(*to_screen(*pts[0]))
    for p in pts[1:]:
        cr.line_to(*to_screen(*p))
    cr.close_path()
    cr.set_source_rgba(0.95, 0.6, 0.1, 0.75)
    cr.fill_preserve()
    cr.set_source_rgb(*fg)
    cr.stroke()
    tx, ty = to_screen(0, 0)
    cr.set_source_rgb(0.9, 0.15, 0.15)
    cr.arc(tx, ty, 4, 0, 2 * math.pi)
    cr.fill()
    return False


# dialog to fill a lathe tool from its ISO code
# returns the iso_tool.tool_values() dict plus 'code', or None on cancel
def iso_tool_dialog(parent, iso_tool, tool, code, orientation, backtool):
    dialog = Gtk.Dialog(_("Tool from ISO code"),
                        parent,
                        Gtk.DialogFlags.DESTROY_WITH_PARENT)
    dialog.set_border_width(10)
    content = dialog.get_content_area()
    content.set_spacing(8)

    label = Gtk.Label(_("Tool {0}: holder code, optionally followed by the insert code").format(tool))
    label.set_halign(Gtk.Align.START)
    content.pack_start(label, False, False, 0)
    example = Gtk.Label()
    example.set_markup("<small>" + _("e.g. MWLNR 2020K08 WNMG080404  or  A16R-SDUCR11 DCMT11T304") + "</small>")
    example.set_halign(Gtk.Align.START)
    content.pack_start(example, False, False, 0)

    entry = Gtk.Entry()
    code, saved_position = iso_tool.split_position(
        code, orientation in ((1, 2, 6) if backtool else (3, 4, 8)))
    entry.set_text(code)
    entry.modify_font(Pango.FontDescription("sans 16"))
    content.pack_start(entry, False, False, 0)

    # the internal orientations for a front tool lathe, mirrored for a back tool lathe
    internal_q = (1, 2, 6) if backtool else (3, 4, 8)
    chk_internal = Gtk.CheckButton.new_with_label(_("Internal (boring bar)"))
    chk_internal.set_active(orientation in internal_q)
    content.pack_start(chk_internal, False, False, 0)

    # front tool lathe preview: X+ down; back tool lathe: X+ up
    xsign = -1 if backtool else 1

    hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    hbox.pack_start(Gtk.Label(_("Orientation (Q)")), False, False, 0)
    spin_q = Gtk.SpinButton.new_with_range(1, 8, 1)
    spin_q.set_value(orientation if 1 <= orientation <= 8 else 2)
    hbox.pack_start(spin_q, False, False, 0)
    # indexing toolpost: the index the holder is clamped at
    hbox.pack_start(Gtk.Label(_("Toolpost position")), False, False, 12)
    spin_pos = Gtk.SpinButton.new_with_range(0, iso_tool.TOOLPOST_POSITIONS - 1, 1)
    spin_pos.set_wrap(True)
    if saved_position is None:
        spin_pos.set_value(iso_tool.default_position(chk_internal.get_active()))
    else:
        spin_pos.set_value(saved_position)
    spin_pos.set_tooltip_text(
        _("Index of the holder on the toolpost, {0:g}° per position. "
          "Normal mounting: {1} for a holder, {2} for a boring bar").format(
            iso_tool.TOOLPOST_STEP, iso_tool.DEFAULT_POSITION_EXTERNAL,
            iso_tool.DEFAULT_POSITION_BORING))
    hbox.pack_start(spin_pos, False, False, 0)
    lbl_pos = Gtk.Label("0°")
    hbox.pack_start(lbl_pos, False, False, 0)
    content.pack_start(hbox, False, False, 0)

    # pictures: clickable orientation chart and the resulting tool shape
    pics = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    picker = Gtk.DrawingArea()
    picker.set_size_request(165, 165)
    picker.set_tooltip_text(_("Click to choose the orientation"))
    picker.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
    picker.connect("draw", lambda w, cr: _draw_orientation_picker(
        w, cr, spin_q.get_value_as_int(), xsign))
    def on_picker_click(widget, event):
        q = _picker_cell_to_orientation(widget, event.x, event.y, xsign)
        if q is not None:
            spin_q.set_value(q)
        return True
    picker.connect("button-press-event", on_picker_click)
    preview = Gtk.DrawingArea()
    preview.set_size_request(300, 165)
    pics.pack_start(picker, False, False, 0)
    pics.pack_start(preview, True, True, 0)
    content.pack_start(pics, False, False, 0)

    result_label = Gtk.Label()
    result_label.set_halign(Gtk.Align.START)
    result_label.set_line_wrap(True)
    content.pack_start(result_label, False, False, 0)

    cancel_button = Gtk.Button.new_with_mnemonic(_("_Cancel"))
    apply_button = Gtk.Button.new_with_mnemonic(_("_Apply"))
    for button in (cancel_button, apply_button):
        button.set_size_request(-1, 56)
    cancel_button.connect("clicked", lambda w: dialog.response(Gtk.ResponseType.CANCEL))
    apply_button.connect("clicked", lambda w: dialog.response(Gtk.ResponseType.ACCEPT))
    box = Gtk.HButtonBox()
    box.add(cancel_button)
    box.add(apply_button)
    box.set_spacing(10)
    box.set_layout(Gtk.ButtonBoxStyle.CENTER)
    dialog.action_area.add(box)

    state = {"values": None, "q_manual": False, "updating": False,
             "pos_manual": saved_position is not None}
    preview.connect("draw", lambda w, cr: _draw_tool_preview(
        w, cr, state["values"], xsign))

    def update(*args):
        update_values()
        picker.queue_draw()
        preview.queue_draw()

    def update_values():
        text = entry.get_text()
        parsed = iso_tool.parse(text)
        # a boring bar prefix in the code means internal
        if parsed["internal"] and not chk_internal.get_active():
            state["updating"] = True
            chk_internal.set_active(True)
            state["updating"] = False
        internal = chk_internal.get_active()
        if not state["pos_manual"]:
            state["updating"] = True
            spin_pos.set_value(iso_tool.default_position(internal))
            state["updating"] = False
        position = spin_pos.get_value_as_int()
        rotation = iso_tool.position_to_rotation(position, internal)
        lbl_pos.set_text("{:+g}°".format(rotation) if rotation else "0°")
        if not state["q_manual"] and parsed["hand"]:
            state["updating"] = True
            spin_q.set_value(iso_tool.rotate_orientation(
                iso_tool.suggest_orientation(
                    parsed["hand"], chk_internal.get_active(), backtool),
                rotation))
            state["updating"] = False
        try:
            values = iso_tool.tool_values(text, spin_q.get_value_as_int(), backtool,
                                          chk_internal.get_active(), rotation)
        except iso_tool.IsoCodeError as e:
            state["values"] = None
            apply_button.set_sensitive(False)
            result_label.set_markup("<b>{}</b>".format(GLib.markup_escape_text(str(e))))
            return
        values["code"] = iso_tool.join_position(text, position, internal)
        state["values"] = values
        apply_button.set_sensitive(True)
        d = (_("unchanged (no insert code)") if values["diameter"] is None
             else "{:g}".format(values["diameter"]))
        lines = [values["description"],
                 "D = {}   I = {:g}   J = {:g}   Q = {}".format(
                     d, values["front"], values["back"], values["orientation"])]
        lines += values["warnings"]
        result_label.set_markup(GLib.markup_escape_text("\n".join(lines)))

    def on_internal_toggled(widget):
        if not state["updating"]:
            state["q_manual"] = False
            update()

    def on_q_changed(widget):
        if not state["updating"]:
            state["q_manual"] = True
            update()

    entry.connect("changed", update)
    entry.connect("activate", lambda w: state["values"] and apply_button.clicked())
    chk_internal.connect("toggled", on_internal_toggled)
    spin_q.connect("value-changed", on_q_changed)
    def on_pos_changed(widget):
        if not state["updating"]:
            state["pos_manual"] = True
            update()
    spin_pos.connect("value-changed", on_pos_changed)
    update()

    dialog.set_decorated(True)
    dialog.show_all()
    entry.grab_focus()
    response = dialog.run()
    values = state["values"]
    dialog.destroy()
    if response == Gtk.ResponseType.ACCEPT and values is not None:
        return values
    return None
