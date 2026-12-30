#!/usr/bin/env python3
"""
Turn an ISO turning tool code into LinuxCNC lathe tool table values.

Understands an ISO 5608 tool holder code (e.g. "MWLNR 2020K08", "SVJCR"),
an ISO 6261 boring bar code (e.g. "A16R-SDUCR11") and, optionally, an
ISO 1832 insert code (e.g. "WNMG 080408", "DCMT11T304") in the same string.

From the holder it takes the insert shape (point angle), the holder style
(cutting edge angle) and the hand; from the insert it takes the nose radius.
It returns the tool table's D (diameter = 2 x nose radius), I (front angle),
J (back angle) and a suggested Q (orientation).

Angles follow the convention gremlin draws them with: measured from Z+
towards X+, the front angle being the edge leading in the main feed
direction, the back angle the trailing one.
"""

import math
import re

# ISO 1832 insert shape letter -> point angle in degrees
INSERT_ANGLE = {
    "A": 85.0, "B": 82.0, "C": 80.0, "D": 55.0, "E": 75.0, "H": 120.0,
    "K": 55.0, "L": 90.0, "M": 86.0, "O": 135.0, "P": 108.0, "S": 90.0,
    "T": 60.0, "V": 35.0, "W": 80.0,
}

# ISO 5608 / 6261 holder style letter -> (cutting edge angle kr, reference)
# The reference is the line kr is measured from in the ISO style pictures,
# which draw the shank horizontally:
#   'V': perpendicular to the shank,
#   'H': parallel to the shank,
#   'B': both (the style cuts in both directions, e.g. L), use the main feed.
# An external holder's shank is perpendicular to Z, a boring bar's lies along
# Z, so the same letter means turning on one and facing on the other.
HOLDER_STYLE = {
    "A": (90.0, "V"), "B": (75.0, "V"), "C": (90.0, "H"), "D": (45.0, "V"),
    "E": (60.0, "V"), "F": (90.0, "H"), "G": (90.0, "V"), "H": (107.5, "V"),
    "J": (93.0, "V"), "K": (75.0, "H"), "L": (95.0, "B"), "M": (50.0, "V"),
    "N": (63.0, "V"), "P": (117.5, "B"), "Q": (None, "B"), "R": (75.0, "V"),
    "S": (45.0, "V"), "T": (60.0, "V"), "U": (93.0, "H"), "V": (72.5, "V"),
    "W": (60.0, "H"), "Y": (85.0, "V"),
}


def _style(style, eps):
    """(kr, ref) for a holder style and insert point angle eps.
    Style Q is defined by the insert's bisector lying at 45° to the axis, so
    its kr depends on the insert: 135 - eps/2 (117.5° with a V insert)."""
    kr, ref = HOLDER_STYLE[style]
    if kr is None:
        kr = 135.0 - eps / 2.0
    return kr, ref


def _measured_against_z(ref, boring_bar):
    """True when kr is measured against the longitudinal (Z) feed."""
    if ref == "B":
        return True
    return ref == ("H" if boring_bar else "V")

# ISO 1832 nose radius code -> radius in mm
_RADIUS_SPECIAL = {"00": 0.0, "M0": 0.0}

# (dx, dz) of the nose centre relative to the imaginary tool tip,
# the same table gremlin uses to draw the tool
LATHE_SHAPES = {
    1: (1, -1), 2: (1, 1), 3: (-1, 1), 4: (-1, -1),
    5: (0, -1), 6: (1, 0), 7: (0, 1), 8: (-1, 0),
}

# optional boring bar prefix (material, diameter, length, '-'),
# then clamping, shape, style, clearance, hand
_HOLDER_RE = re.compile(
    r"(?<![A-Z0-9])(?P<bar>[A-Z]\d{2}[A-Z]-?)?"
    r"(?P<clamp>[A-Z])(?P<shape>[A-Z])(?P<style>[A-Z])(?P<clear>[A-Z])(?P<hand>[RLN])"
    r"(?![A-Z])")
# shape, clearance, tolerance, type, size, thickness, nose radius
_INSERT_RE = re.compile(
    r"(?<![A-Z0-9])(?P<shape>[A-Z])[A-Z][A-Z][A-Z]\s?"
    r"(?P<size>\d{2})\s?(?P<thick>[0-9T]\d)\s?(?P<radius>\d{2}|M0)(?![0-9])")


class IsoCodeError(ValueError):
    pass


def parse(text):
    """Split the text into holder and insert data.

    Returns a dict with: shape, style, hand, internal (bool or None when no
    holder was found), radius (mm, or None) and warnings (list of str).
    """
    s = split_position(text)[0].upper()
    result = {"shape": None, "style": None, "hand": None, "internal": None,
              "radius": None, "warnings": []}

    m = _INSERT_RE.search(s)
    if m:
        r = m.group("radius")
        result["radius"] = _RADIUS_SPECIAL.get(r, int(r) / 10.0)
        insert_shape = m.group("shape")
        s = s[:m.start()] + " " + s[m.end():]
    else:
        insert_shape = None

    h = _HOLDER_RE.search(s)
    if h:
        result["shape"] = h.group("shape")
        result["style"] = h.group("style")
        result["hand"] = h.group("hand")
        result["internal"] = h.group("bar") is not None
        if insert_shape and insert_shape != result["shape"]:
            result["warnings"].append(
                "Insert shape {} does not match holder shape {}".format(
                    insert_shape, result["shape"]))
    else:
        result["shape"] = insert_shape

    return result


def suggest_orientation(hand, internal, backtool=False):
    """Usual orientation for a tool mounted the normal way up."""
    if hand == "N":
        q = 8 if internal else 6
    elif hand == "L":
        q = 4 if internal else 1
    else:
        q = 3 if internal else 2
    if backtool:
        # the tool sits on the other side of the spindle: mirror in X
        q = {1: 4, 4: 1, 2: 3, 3: 2, 6: 8, 8: 6}.get(q, q)
    return q


# indexing toolpost (e.g. Multifix): number of positions per turn
TOOLPOST_POSITIONS = 40
TOOLPOST_STEP = 360.0 / TOOLPOST_POSITIONS

# toolpost index at which a tool is in its normal mounting (rotation 0)
DEFAULT_POSITION_EXTERNAL = 10
DEFAULT_POSITION_BORING = 20


def default_position(boring_bar):
    return DEFAULT_POSITION_BORING if boring_bar else DEFAULT_POSITION_EXTERNAL


def position_to_rotation(position, boring_bar):
    """Degrees the tool is turned from its normal mounting, in (-180, 180]."""
    steps = (position - default_position(boring_bar)) % TOOLPOST_POSITIONS
    if steps > TOOLPOST_POSITIONS // 2:
        steps -= TOOLPOST_POSITIONS
    return steps * TOOLPOST_STEP


# toolpost position as kept in the tool comment: "@P15" (index on the post);
# the older form "@+45" (degrees from the normal mounting) is still read
_POSITION_RE = re.compile(r"\s*@\s*(?:[Pp]\s*(\d+)|([+-]?\d+(?:\.\d+)?))")


def split_position(text, boring_bar=False):
    """Return (text without the position token, toolpost index or None)."""
    m = _POSITION_RE.search(text)
    if not m:
        return text.strip(), None
    rest = (text[:m.start()] + text[m.end():]).strip()
    if m.group(1) is not None:
        position = int(m.group(1))
    else:
        position = default_position(boring_bar) + round(float(m.group(2)) / TOOLPOST_STEP)
    return rest, position % TOOLPOST_POSITIONS


def join_position(text, position, boring_bar):
    """Text with the position token appended; none at the default position."""
    text = split_position(text)[0]
    if position % TOOLPOST_POSITIONS == default_position(boring_bar):
        return text
    return "{} @P{}".format(text, position % TOOLPOST_POSITIONS)


def rotate_orientation(orientation, rotation):
    """Orientation after turning the tool by rotation degrees (same sense as
    the front and back angles: from Z+ towards X+). The tip direction is
    rotated and snapped to the nearest of the eight orientations."""
    if orientation not in LATHE_SHAPES or rotation % 360.0 == 0:
        return orientation
    dx, dz = LATHE_SHAPES[orientation]
    tip = math.degrees(math.atan2(-dx, -dz)) + rotation
    tip = math.radians(45.0 * round(tip / 45.0))
    snapped = (-round(math.sin(tip)), -round(math.cos(tip)))
    for q, shape in LATHE_SHAPES.items():
        if shape == snapped:
            return q
    return orientation


def _normalise(front, back):
    """Shift both angles by the same multiple of 360 so that the smaller one
    lies in [0, 360). If that pushes the other one to 360 or more, shift down
    once more: gremlin fans from min to max, so the pair must not wrap."""
    shift = -360.0 * math.floor(min(front, back) / 360.0)
    front, back = front + shift, back + shift
    if max(front, back) >= 360.0:
        front, back = front - 360.0, back - 360.0
    return round(front, 4), round(back, 4)


def angles(style, shape, orientation, boring_bar=False):
    """Front and back angle for a holder style and insert shape."""
    if shape == "R":
        raise IsoCodeError("Round inserts have no edge angles; enter I and J by hand")
    if shape not in INSERT_ANGLE:
        raise IsoCodeError("Unknown insert shape letter '{}'".format(shape))
    if style not in HOLDER_STYLE:
        raise IsoCodeError("Unknown holder style letter '{}'".format(style))
    if orientation not in LATHE_SHAPES:
        raise IsoCodeError("Orientation must be 1 to 8")

    eps = INSERT_ANGLE[shape]
    kr, ref = _style(style, eps)

    # theta: angle of an edge, measured from the feed direction f towards
    # the direction b in which the tool body extends away from the tip
    if _measured_against_z(ref, boring_bar):
        lead = kr
    else:
        lead = (270.0 - kr) - eps
    trail = lead + eps

    dx, dz = LATHE_SHAPES[orientation]
    if dx == 0:          # tip on the Z side: body along Z, feed towards X-
        b, f = (0, dz), (-1, 0)
    elif dz == 0:        # tip on the X side (neutral): feed towards Z-
        b, f = (dx, 0), (0, -1)
    else:                # corner tool: main feed along Z towards the tip side
        b, f = (dx, 0), (0, -dz)

    def to_gremlin(theta):
        t = math.radians(theta)
        x = b[0] * math.sin(t) + f[0] * math.cos(t)
        z = b[1] * math.sin(t) + f[1] * math.cos(t)
        return math.degrees(math.atan2(x, z))

    front = to_gremlin(lead)
    # unwrap the back angle so the pair keeps its eps-wide spacing
    back = to_gremlin(trail)
    while back - front > 180.0:
        back -= 360.0
    while front - back > 180.0:
        back += 360.0
    return _normalise(front, back)


def tool_values(text, orientation=None, backtool=False, boring_bar=None,
                rotation=0.0):
    """Everything the tool editor needs from an ISO code.

    Returns a dict with keys: diameter (or None when no insert radius was
    given), front, back, orientation, description, warnings.
    Raises IsoCodeError when the code cannot be used.

    rotation: degrees the holder is turned on an indexing toolpost, measured
    like the front and back angles. orientation, when given, is the final
    orientation after that rotation.
    """
    p = parse(text)
    if p["style"] is None:
        raise IsoCodeError("No holder code found (e.g. 'SVJCR 2020K16' or "
                           "'A16R-SDUCR11'); an insert code alone does not give "
                           "the cutting edge angle")
    if boring_bar is None:
        boring_bar = p["internal"]
    if orientation is None:
        mounted = suggest_orientation(p["hand"], boring_bar, backtool)
        orientation = rotate_orientation(mounted, rotation)
    else:
        # the orientation the tool would have before turning the holder
        mounted = rotate_orientation(orientation, -rotation)
    front, back = angles(p["style"], p["shape"], mounted, boring_bar)
    if rotation:
        front, back = _normalise(front + rotation, back + rotation)
    diameter = None if p["radius"] is None else round(2.0 * p["radius"], 4)
    kr, ref = _style(p["style"], INSERT_ANGLE[p["shape"]])
    desc = "{} insert {:g}°, {} kr {:g}°{}, hand {}".format(
        p["shape"], INSERT_ANGLE[p["shape"]],
        "boring bar" if boring_bar else "holder", kr,
        "" if _measured_against_z(ref, boring_bar) else " (facing)", p["hand"])
    if rotation:
        desc += ", turned {:+g}°".format(rotation)
    return {"diameter": diameter, "front": front, "back": back,
            "orientation": orientation, "description": desc,
            "internal": boring_bar, "hand": p["hand"],
            "warnings": p["warnings"]}
