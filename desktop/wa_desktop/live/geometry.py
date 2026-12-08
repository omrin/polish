"""Rectangle maths for the overlay. Pure; rectangles are (left, top, right, bottom).

The OS reports text and window positions in physical pixels. The overlay window is placed in physical
pixels too, and Qt paints in device-independent pixels, so a point inside it is (phys - origin) / dpr.
"""
import math


def from_xywh(x, y, w, h):
    return (int(math.floor(x)), int(math.floor(y)), int(math.ceil(x + w)), int(math.ceil(y + h)))


def from_uia_doubles(values) -> list:
    """UIA GetBoundingRectangles: a flat (x, y, w, h, x, y, w, h, ...) list of doubles."""
    vals = list(values or ())
    out = []
    for i in range(0, len(vals) - 3, 4):
        x, y, w, h = vals[i:i + 4]
        if w < 0:  # right-to-left text: some providers (the Win32 EDIT proxy) measure from the run's start
            x, w = x + w, -w
        if h < 0:
            y, h = y + h, -h
        if w > 0 and h > 0:
            out.append(from_xywh(x, y, w, h))
    return out


def is_empty(r) -> bool:
    return r is None or r[2] <= r[0] or r[3] <= r[1]


def intersect(a, b):
    if a is None or b is None:
        return None
    r = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    return None if is_empty(r) else r


def clip_rects(rects, clip) -> list:
    out = []
    for r in rects or ():
        c = intersect(r, clip)
        if c is not None:
            out.append(c)
    return out


def inflate(r, d):
    return (r[0] - d, r[1] - d, r[2] + d, r[3] + d)


def contains(r, pt) -> bool:
    return r[0] <= pt[0] < r[2] and r[1] <= pt[1] < r[3]


def hit_test(items_rects, pt, pad: int = 3):
    """Index of the first item whose (inflated) rectangle contains pt, else None."""
    for idx, rects in enumerate(items_rects):
        for r in rects:
            if contains(inflate(r, pad), pt):
                return idx
    return None


def union(rects):
    rects = [r for r in rects if not is_empty(r)]
    if not rects:
        return None
    return (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))


def to_local(r, origin, dpr: float):
    """Physical screen rect -> (x, y, w, h) in the overlay's device-independent pixels."""
    dpr = dpr or 1.0
    return ((r[0] - origin[0]) / dpr, (r[1] - origin[1]) / dpr, (r[2] - r[0]) / dpr, (r[3] - r[1]) / dpr)


def size_physical(r):
    return (r[2] - r[0], r[3] - r[1])


def card_position(anchor, card_size, screen, gap: int = 6):
    """Top-left (physical px) for a card below the anchor rect, flipped above it or shifted to stay on screen."""
    w, h = card_size
    x = anchor[0]
    y = anchor[3] + gap
    if screen is not None:
        if y + h > screen[3]:
            y = max(screen[1], anchor[1] - gap - h)
        x = min(max(x, screen[0]), max(screen[0], screen[2] - w))
    return int(x), int(y)
