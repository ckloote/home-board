"""Draw a board as a picture for an e-ink panel (reTerminal E1001: 800x480, black and white).

The panel can't run a browser, so it downloads this PNG, shows it, and goes back
to sleep. Everything about the layout lives here, so changing the design never
means reflashing the panel.

Choices made for e-ink:

- Pure black and white, text drawn without antialiasing. A two-tone panel would
  turn grey edges into ragged pixels; hard edges stay crisp.
- No clock. The picture can sit on the panel for an hour or more, so a clock
  would be wrong most of the time. The footer says when the picture was drawn,
  which also shows at a glance when the panel has stopped updating.
- Text only, as on the tablet page: whatever a writer posts is drawn as text.
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image, ImageDraw, ImageFont, ImageOps

WIDTH, HEIGHT = 800, 480
MARGIN = 14
GUTTER = 12
HEADER_H = 46
FOOTER_H = 24
PAD = 10
BLACK, WHITE = 0, 255

FONT_DIR = os.environ.get("BOARD_FONT_DIR", "/usr/share/fonts/truetype/dejavu")


@lru_cache(maxsize=None)
def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    try:
        return ImageFont.truetype(os.path.join(FONT_DIR, name), size)
    except OSError:
        # No DejaVu on this machine: Pillow's built-in font still renders.
        return ImageFont.load_default(size)


def local_zone() -> ZoneInfo | None:
    name = os.environ.get("BOARD_TZ") or os.environ.get("TZ")
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _clock(dt: datetime) -> str:
    return dt.strftime("%-I:%M %p")


def _width(text: str, font) -> int:
    return int(font.getlength(text))


def _wrap(text: str, font, max_width: int) -> list[str]:
    """Wrap to max_width pixels, keeping explicit line breaks and breaking
    words that are too long for a line on their own."""
    lines: list[str] = []
    for para in text.split("\n"):
        words = para.split()
        if not words:
            lines.append("")
            continue
        line = ""
        for word in words:
            while _width(word, font) > max_width:
                cut = len(word)
                while cut > 1 and _width(word[:cut] + "-", font) > max_width:
                    cut -= 1
                if line:
                    lines.append(line)
                    line = ""
                lines.append(word[:cut] + "-")
                word = word[cut:]
            trial = f"{line} {word}" if line else word
            if _width(trial, font) <= max_width:
                line = trial
            else:
                lines.append(line)
                line = word
        lines.append(line)
    return lines


def _ellipsize(text: str, font, max_width: int) -> str:
    if _width(text, font) <= max_width:
        return text
    while text and _width(text + "…", font) > max_width:
        text = text[:-1]
    return text.rstrip() + "…"


@dataclass
class _Block:
    """One card, laid out as lines ready to draw."""

    title: list[str]
    lines: list[tuple[str, str]]  # (kind, text), kind is "body" or "item"
    meta: str
    priority: int

    def height(self, n_lines: int | None = None) -> int:
        lines = self.lines if n_lines is None else self.lines[:n_lines]
        h = PAD + len(self.title) * 24 + (10 if self.priority >= 2 else 4)
        h += sum(22 for _ in lines)
        h += 18 + PAD
        return h


def _layout_card(card: dict, inner_width: int, zone: ZoneInfo | None) -> _Block:
    title_font, body_font = _font(20, bold=True), _font(17)
    title = _wrap(card["title"], title_font, inner_width)[:2]
    lines: list[tuple[str, str]] = []
    if card.get("body"):
        lines += [("body", ln) for ln in _wrap(card["body"], body_font, inner_width)]
    for item in card.get("items", []):
        wrapped = _wrap(item, body_font, inner_width - 16)
        lines.append(("item", wrapped[0]))
        lines += [("cont", ln) for ln in wrapped[1:]]
    updated = datetime.fromisoformat(card["updated_at"])
    if zone:
        updated = updated.astimezone(zone)
    meta = f"{card['source']} · {_clock(updated)}"
    return _Block(title=title, lines=lines, meta=meta, priority=card.get("priority", 0))


def _draw_card(draw: ImageDraw.ImageDraw, block: _Block, x: int, y: int, w: int, h: int,
               n_lines: int) -> None:
    title_font, body_font, meta_font = _font(20, bold=True), _font(17), _font(13)
    draw.rounded_rectangle((x, y, x + w, y + h), radius=8, outline=BLACK,
                           width=3 if block.priority >= 1 else 1, fill=WHITE)
    tx, ty = x + PAD, y + PAD
    inner = w - 2 * PAD
    if block.priority >= 2:
        # Urgent: the title band is drawn inverted, white on black.
        band_h = len(block.title) * 24 + 6
        draw.rounded_rectangle((x, y, x + w, y + PAD + band_h), radius=8, fill=BLACK)
        draw.rectangle((x, y + PAD + band_h - 8, x + w, y + PAD + band_h), fill=BLACK)
    title_color = WHITE if block.priority >= 2 else BLACK
    for line in block.title:
        draw.text((tx, ty), line, font=title_font, fill=title_color)
        ty += 24
    ty += 10 if block.priority >= 2 else 4
    shown = block.lines[:n_lines]
    for i, (kind, text) in enumerate(shown):
        if i == len(shown) - 1 and n_lines < len(block.lines):
            text = _ellipsize(text + " …", body_font, inner - 16)
        if kind == "item":
            draw.ellipse((tx + 2, ty + 7, tx + 8, ty + 13), fill=BLACK)
            draw.text((tx + 16, ty), text, font=body_font, fill=BLACK)
        elif kind == "cont":
            draw.text((tx + 16, ty), text, font=body_font, fill=BLACK)
        else:
            draw.text((tx, ty), text, font=body_font, fill=BLACK)
        ty += 22
    draw.text((tx, y + h - PAD - 15), _ellipsize(block.meta, meta_font, inner),
              font=meta_font, fill=BLACK)


def render(board: str, cards: list[dict], now: datetime, *, invert: bool = False) -> bytes:
    """The board as an 800x480 greyscale PNG holding only black and white.

    `cards` are the display feed's cards, already sorted and with expired ones
    removed. `invert` swaps black and white, for firmware that draws a
    greyscale image's light pixels as ink.
    """
    zone = local_zone()
    if zone:
        now = now.astimezone(zone)
    img = Image.new("L", (WIDTH, HEIGHT), WHITE)
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"  # no antialiasing: hard edges for a two-tone panel

    # Header: board name, date. A rule underneath.
    draw.text((MARGIN, 10), board.replace("-", " ").replace("_", " ").title(),
              font=_font(26, bold=True), fill=BLACK)
    date = now.strftime("%A, %B %-d")
    draw.text((WIDTH - MARGIN - _width(date, _font(18)), 16), date, font=_font(18), fill=BLACK)
    draw.line((MARGIN, HEADER_H, WIDTH - MARGIN, HEADER_H), fill=BLACK, width=2)

    # Footer: when this picture was drawn, which also shows when the panel has stopped updating.
    footer = f"Updated {_clock(now)}"
    draw.text((WIDTH - MARGIN - _width(footer, _font(14)), HEIGHT - FOOTER_H + 4), footer,
              font=_font(14), fill=BLACK)

    top, bottom = HEADER_H + 10, HEIGHT - FOOTER_H - 4
    col_w = (WIDTH - 2 * MARGIN - GUTTER) // 2
    if not cards:
        msg = "Nothing on the board."
        draw.text(((WIDTH - _width(msg, _font(22))) // 2, (top + bottom) // 2 - 12), msg,
                  font=_font(22), fill=BLACK)
    else:
        # Fill two columns in order, each card going to the shorter column.
        heights = [top, top]
        hidden = 0
        for card in cards:
            block = _layout_card(card, col_w - 2 * PAD, zone)
            col = 0 if heights[0] <= heights[1] else 1
            x, y = MARGIN + col * (col_w + GUTTER), heights[col]
            room = bottom - y
            n_lines = len(block.lines)
            while n_lines > 0 and block.height(n_lines) > room:
                n_lines -= 1
            if block.height(n_lines) > room or (n_lines == 0 and block.lines and room < 90):
                hidden += 1
                continue
            h = block.height(n_lines)
            _draw_card(draw, block, x, y, col_w, h, n_lines)
            heights[col] = y + h + GUTTER
        if hidden:
            more = f"+{hidden} more on the board"
            draw.text((MARGIN, HEIGHT - FOOTER_H + 4), more, font=_font(14, bold=True), fill=BLACK)

    if invert:
        img = ImageOps.invert(img)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()
