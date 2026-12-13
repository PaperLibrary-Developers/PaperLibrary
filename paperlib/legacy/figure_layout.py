"""Infer the content above a figure caption in unrotated PDF points."""
from __future__ import annotations

from paperlib.legacy.caption_matcher import fitz


def _overlap(a, b):
    return min(a.x1, b.x1) - max(a.x0, b.x0)


def _prose(block):
    # Count individual lines, not blocks: several short chemical labels at the
    # same height can form a single very long text block.
    return any(len(text) >= 38 and (size >= 8 or len(text) >= 55)
               for _, text, size in block.lines)


def _artwork(page, drawings):
    for r in drawings:
        if r.width < 2 and r.height > page.height * .65:
            continue
        if r.height < 2 and r.width > page.width * .7 and (
                r.y0 < page.height * .12 or r.y1 > page.height * .9):
            continue
        if r.width > page.width * .95 and r.height > page.height * .9:
            continue
        # Horizontal/vertical paths have an empty Rect before stroke padding.
        yield (r + (-.5, -.5, .5, .5)) & page


def _connected_above(rectangles, bottom, max_gap):
    """Follow rows of panels up to a whitespace break."""
    bounds = fitz.Rect()
    for r in sorted(rectangles, key=lambda r: r.y1, reverse=True):
        if bottom - r.y1 > max_gap:
            break
        bounds |= r
        bottom = min(bottom, r.y0)
    return bounds


def figure_clip(page, caption, drawings, blocks, captions):
    cap = fitz.Rect(caption["bbox"])
    bottom = cap.y0 - 1
    middle = page.width / 2
    left, right = cap.x1 <= middle + 4, cap.x0 >= middle - 4
    band = fitz.Rect(0, 0, page.width, bottom)
    others = [fitz.Rect(c["bbox"]) for c in captions if c is not caption]
    prose = [b.rect for b in blocks if b.rect.y1 <= bottom and _prose(b)]
    barriers = others + prose
    for b in barriers:
        if b.y1 <= bottom and _overlap(b, cap) > 4:
            band.y0 = max(band.y0, b.y1 + 1)

    # A short caption may label a full-width diagram. Look for actual paths
    # crossing the gutter, or aligned panels with no competing caption.
    paths = [r for r in _artwork(page, drawings)
             if not r.is_empty and r.y0 >= band.y0 and r.y1 <= cap.y0]
    gap = max(48, page.height * .085)
    # A short centered label can sit entirely in the gap between panels.
    seed = _connected_above((r for r in paths if _overlap(r, cap) > -24), bottom, gap)
    if seed.is_empty:
        return None
    if left or right:
        neighbor = any(_overlap(b, cap) <= 0 and b.y1 > seed.y0 and b.y0 < cap.y1
                       for b in barriers)
        crosses = any(r.x0 < middle - 6 and r.x1 > middle + 6
                      and r.y1 >= seed.y0 for r in paths)
        if neighbor and not crosses:
            if left:
                band.x1 = middle
            else:
                band.x0 = middle

    art = _connected_above((r for r in paths if band.x0 <= (r.x0 + r.x1) / 2 <= band.x1),
                           bottom, gap)
    if art.is_empty:
        return None
    # Include labels (panel letters, legends, axis ticks) just outside the ink.
    near = (art + (-40, -32, 40, 32)) & band
    for block in blocks:
        for r, text, size in block.lines:
            if (r.y1 <= bottom and r.y0 >= band.y0 and r.intersects(near)
                    and band.x0 <= (r.x0 + r.x1) / 2 <= band.x1
                    and not (r.y0 < page.height * .055 and size > 10)):
                art |= r
    clip = (art + (-4, -3, 4, 3)) & band
    return clip if clip.width >= 40 and clip.height >= 24 else None
