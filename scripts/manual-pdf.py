#!/usr/bin/env python3
"""Builds linkeffekt-manual.pdf from manual.html, with reportlab.

The page is the only source: every chapter, table, picture and diagram is read
from manual.html and set again for A4, in the same world as the site (black and
white, Archivo, heavy headings, lines in full ink). Folded parts are open, links
inside the manual jump to their place in the PDF, links to other pages go to
linkeffekt.com. The quick start is the one page in the opposite ground, like the
field on the site.

    python3 scripts/manual-pdf.py            writes linkeffekt-manual.pdf
    python3 scripts/manual-pdf.py --out X    writes X instead

The pre-commit hook runs it whenever manual.html, a picture in img/manual or this
script changes, and adds the new PDF to the commit.
"""

import argparse
import hashlib
import io
import math
import os
import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer
from PIL import Image as PILImage
from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont as RLTTFont
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Flowable, Frame, Image, NextPageTemplate,
                                PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle)
from reportlab.platypus.flowables import HRFlowable

ROOT = Path(__file__).resolve().parent.parent
SITE = "https://linkeffekt.com/"
FONT_VERSION = b"1"   # raise when the way the static fonts are made changes

# ---------- page and type ----------

PAGE_W, PAGE_H = A4
CW = 372.0                                # text column: about 78 characters of body text (measured)
ML = (PAGE_W - CW) / 2
MT, MB = 62.0, 74.0
FRAME_H = PAGE_H - MT - MB
MQ = 40.0                                 # the quick start page has no footer, its field reaches further
PX = CW / 736.0                           # one CSS pixel: the site's text column is 46rem
IMG_PX = 420.0 / 736.0                    # screenshots keep their size, two side by side shrink to the column

SMALL, BODY, H3, H2, H1 = 8.75, 10.5, 14.5, 25.0, 46.0    # five sizes, as on the site
L_SMALL, L_BODY = 12.5, 15.0              # 1.43 at 78 characters a line
REM = BODY / 1.0625                       # one rem of the site: its body text is 1.0625rem

WEIGHT_CODE = {450: "R", 500: "M", 600: "S", 700: "B", 800: "X"}


class Theme:
    def __init__(self, ink, ground, idle, dim, rule):
        self.ink, self.ground, self.idle, self.dim, self.rule = (HexColor(c) for c in (ink, ground, idle, dim, rule))
        self.hex = dict(ink=ink, ground=ground, idle=idle, dim=dim, rule=rule)


LIGHT = Theme("#000000", "#ffffff", "#e9e9e9", "#636363", "#d0d0d0")
DARK = Theme("#ffffff", "#000000", "#1f1f1f", "#9a9a9a", "#333333")


# ---------- fonts ----------

def _slant(font, degrees=9.0):
    """Archivo has no italic in the site's file; browsers slant the roman, so do we."""
    t = math.tan(math.radians(degrees))
    glyf, hmtx = font["glyf"], font["hmtx"]
    order = font.getGlyphOrder()
    for name in order:
        g = glyf[name]
        if g.isComposite():
            for c in g.components:
                c.x = round(c.x + c.y * t)
        elif g.numberOfContours > 0:
            coords = g.coordinates
            for i in range(len(coords)):
                x, y = coords[i]
                coords[i] = (round(x + y * t), y)
        if hasattr(g, "program"):
            g.program.fromBytecode(b"")          # hinting no longer fits the slanted outlines
    for name in order:
        g = glyf[name]
        g.recalcBounds(glyf)
        adv, _ = hmtx[name]
        hmtx[name] = (adv, getattr(g, "xMin", 0) if g.numberOfContours else 0)
    font["post"].italicAngle = -degrees
    font["head"].macStyle |= 2


def _rename(font, ps_name):
    names = font["name"]
    names.removeNames(nameID=6)
    names.setName(ps_name, 6, 3, 1, 0x409)
    names.setName(ps_name, 6, 1, 0, 0)
    names.setName(ps_name, 4, 3, 1, 0x409)


def register_fonts():
    src = ROOT / "fonts" / "archivo-var.woff2"
    key = hashlib.sha1(src.read_bytes() + FONT_VERSION).hexdigest()[:12]
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / "Library" / "Caches")) / "linkeffekt-manual-pdf" / key
    cache.mkdir(parents=True, exist_ok=True)
    variable = None
    for weight, code in WEIGHT_CODE.items():
        for italic in (False, True):
            name = f"Archivo-{code}{'I' if italic else ''}"
            path = cache / f"{name}.ttf"
            if not path.exists():
                if variable is None:
                    variable = TTFont(src)
                static = instancer.instantiateVariableFont(variable, {"wght": weight, "wdth": 100})
                static.flavor = None
                if italic:
                    _slant(static)
                _rename(static, name)
                static.save(path)
            pdfmetrics.registerFont(RLTTFont(name, str(path)))
    cmap = TTFont(cache / "Archivo-R.ttf").getBestCmap()
    # Arrows, the gear and infinity are missing in Archivo; Apple Symbols has them and allows embedding.
    symbols = Path("/System/Library/Fonts/Apple Symbols.ttf")
    if symbols.exists():
        pdfmetrics.registerFont(RLTTFont("Sym", str(symbols)))
        sym_cmap = set(TTFont(symbols).getBestCmap())
    else:
        sym_cmap = set()
    return set(cmap), sym_cmap


ARCHIVO, SYMBOLS = set(), set()


def font(weight=450, italic=False):
    return f"Archivo-{WEIGHT_CODE[weight]}{'I' if italic else ''}"


def cap_height(size):
    return size * 0.70


# ---------- inline text ----------

WS = re.compile(r"[ \t\r\n\f]+")


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def run(text, weight, italic):
    """One run of text in one face; characters Archivo lacks go to the symbol font."""
    out, seg, seg_sym = [], "", None
    for ch in text:
        sym = ord(ch) not in ARCHIVO and ord(ch) in SYMBOLS and ch not in " \xa0"
        if seg and sym != seg_sym:
            out.append((seg, seg_sym))
            seg = ""
        seg_sym = sym
        seg += ch
    if seg:
        out.append((seg, seg_sym))
    parts = []
    for s, sym in out:
        name = "Sym" if sym else font(weight, italic)
        parts.append(f'<font name="{name}">{esc(s)}</font>')
    return "".join(parts)


# Apple Symbols draws these smaller and lower than Archivo: (scale, rise in em) puts them on Archivo's axis
SYM_FIT = {"\u2190": (1.15, 0.087), "\u2192": (1.15, 0.087), "\u21c4": (1.3, -0.03),
           "\u221e": (1.55, -0.05), "\u2699": (1.3, 0.0)}
SYM_RUN = re.compile(r'<font name="Sym">(.*?)</font>')


def fit_symbols(markup, size):
    def one(m):
        out = []
        for ch in m.group(1):
            scale, rise = SYM_FIT.get(ch, (1.0, 0.0))
            tag = "sup" if rise >= 0 else "sub"       # reportlab lowers only with sub
            out.append(f'<{tag} rise="{abs(rise) * size:.2f}" size="{scale * size:.2f}"><font name="Sym">{ch}</font></{tag}>')
        return "".join(out)
    return SYM_RUN.sub(one, markup)


class P(Paragraph):
    def __init__(self, text, style, **kw):
        super().__init__(fit_symbols(text, style.fontSize) if text is not None else None, style, **kw)


def resolve(href):
    if href.startswith("#"):
        return href
    if re.match(r"^(https?:|mailto:)", href):
        return href
    if href in ("./", ""):
        return SITE
    return SITE + href.lstrip("./")


class Ctx:
    """What a block is set in: colours, and whether em means bold (status lines)."""
    def __init__(self, theme=LIGHT, em_bold=False):
        self.theme, self.em_bold = theme, em_bold

    def but(self, **kw):
        c = Ctx(self.theme, self.em_bold)
        c.__dict__.update(kw)
        return c


def inline_nodes(nodes, ctx, weight=450, italic=False):
    out = []
    for ch in nodes:
        if isinstance(ch, Comment):
            continue
        if isinstance(ch, NavigableString):
            t = WS.sub(" ", str(ch))
            if t:
                out.append(run(t, weight, italic))
            continue
        name, cls = ch.name, set(ch.get("class") or [])
        if name in ("strong", "b"):
            out.append(inline_nodes(ch.children, ctx, max(weight, 700), italic))
        elif name in ("em", "i"):
            if ctx.em_bold:
                out.append(inline_nodes(ch.children, ctx, 700, False))
            else:
                out.append(inline_nodes(ch.children, ctx, weight, True))
        elif name == "a":
            inner = inline_nodes(ch.children, ctx, weight, italic)
            out.append(f'<a href="{esc(resolve(ch.get("href", "")))}"><u>{inner}</u></a>')
        elif name == "br":
            out.append("<br/>")
        elif name == "span" and cls & {"lbl", "st"}:
            out.append(inline_nodes(ch.children, ctx, 700, italic))
        elif name in ("script", "svg"):
            continue
        else:
            out.append(inline_nodes(ch.children, ctx, weight, italic))
    return "".join(out)


def inline(node, ctx, weight=450, italic=False):
    return inline_nodes(node.children, ctx, weight, italic).strip()


def no_widow(markup):
    """No word alone on the last line (text-wrap: pretty on the site)."""
    depth, i = 0, len(markup) - 1
    tail_len = 0
    while i >= 0:
        c = markup[i]
        if c == ">":
            depth += 1
        elif c == "<":
            depth -= 1
        elif depth == 0:
            if c == " ":
                if 0 < tail_len <= 14:
                    return markup[:i] + "\xa0" + markup[i + 1:]
                return markup
            tail_len += 1
        i -= 1
    return markup


# ---------- styles ----------

def pstyle(ctx, size=BODY, leading=None, weight=450, before=0, after=0, indent=0, color=None, **kw):
    leading = leading or (L_SMALL if size == SMALL else L_BODY if size == BODY else size * 1.2)
    return ParagraphStyle(
        "s", fontName=font(weight), fontSize=size, leading=leading,
        textColor=color or ctx.theme.ink, spaceBefore=before, spaceAfter=after,
        leftIndent=indent, alignment=TA_LEFT, allowWidows=0, allowOrphans=0,
        underlineWidth=0.75 if size <= SMALL else 0.9, underlineOffset="-0.22*F",
        **kw)


def para(markup, style):
    return P(no_widow(markup), style)


# ---------- anchors, outline and the running chapter ----------

class Anchor(Flowable):
    """A place links jump to. Records its page for the contents and names the chapter."""
    def __init__(self, key, doc_state, outline=None, level=0, chapter=None):
        super().__init__()
        self.key, self.state, self.outline, self.level, self.chapter = key, doc_state, outline, level, chapter
        self.keepWithNext = True
        self.width = self.height = 0

    def wrap(self, aw, ah):
        return 0, 0

    def draw(self):
        c = self.canv
        x, y = c.absolutePosition(0, 0)
        c.bookmarkPage(self.key, fit="XYZ", left=0, top=y + 24, zoom=0)
        self.state.pages[self.key] = c.getPageNumber()
        if self.outline:
            c.addOutlineEntry(self.outline, self.key, level=self.level)
        if self.chapter:
            self.state.chapter = self.chapter


class Heading(Flowable):
    """A heading set like the site's: heavy, tight, lines balanced. The box runs
    from the top of the capitals to the descenders of the last line, so the
    space around it is what one sees."""
    def __init__(self, text, size, weight=800, track=-0.03, leading=None, color=None, before=0, after=0):
        super().__init__()
        self.text, self.size, self.fname = text, size, font(weight)
        self.cs = track * size
        self.leading = leading or size * 1.04
        self.color = color
        self.spaceBefore, self.spaceAfter = before, after
        self.keepWithNext = True

    def _w(self, s):
        return pdfmetrics.stringWidth(s, self.fname, self.size) + self.cs * max(len(s) - 1, 0)

    def _lines(self, width):
        words, lines, cur = self.text.split(), [], ""
        for w in words:
            t = f"{cur} {w}" if cur else w
            if cur and self._w(t) > width:
                lines.append(cur)
                cur = w
            else:
                cur = t
        lines.append(cur)
        return lines

    def wrap(self, aw, ah):
        lines = self._lines(aw)
        if len(lines) > 1:                       # balance: narrowest width with the same count
            lo, hi = aw * 0.4, aw
            for _ in range(18):
                mid = (lo + hi) / 2
                if len(self._lines(mid)) == len(lines):
                    hi = mid
                else:
                    lo = mid
            lines = self._lines(hi)
        self.lines = lines
        self.width = aw
        self.height = cap_height(self.size) + (len(lines) - 1) * self.leading + self.size * 0.2
        return aw, self.height

    def draw(self):
        c = self.canv
        y = self.height - cap_height(self.size)
        for line in self.lines:
            t = c.beginText(0, y)
            t.setFont(self.fname, self.size)
            t.setCharSpace(self.cs)
            t.setFillColor(self.color)
            t.textOut(line)
            c.drawText(t)
            y -= self.leading


# ---------- drawings from the page ----------

def draw_dot(c, x, y, d, color):
    c.setFillColor(color)
    c.circle(x, y, d / 2, stroke=0, fill=1)


def draw_arrow(c, x_tip, y, color, length=9 * PX, height=10 * PX, left=False):
    c.setFillColor(color)
    p = c.beginPath()
    if left:
        p.moveTo(x_tip, y); p.lineTo(x_tip + length, y + height / 2); p.lineTo(x_tip + length, y - height / 2)
    else:
        p.moveTo(x_tip, y); p.lineTo(x_tip - length, y + height / 2); p.lineTo(x_tip - length, y - height / 2)
    p.close()
    c.drawPath(p, stroke=0, fill=1)


class Route(Flowable):
    """node — wire — node, the way named above the wire (the workflows)."""
    def __init__(self, label, left, right, both, ctx):
        super().__init__()
        self.label, self.left, self.right, self.both, self.t = label, left, right, both, ctx.theme
        self.spaceBefore, self.spaceAfter = 1.5 * REM, 1.5 * REM
        self.keepWithNext = True

    def wrap(self, aw, ah):
        self.width = aw
        self.height = L_SMALL + 2 + L_SMALL
        return aw, self.height

    def draw(self):
        c, t = self.canv, self.t
        fn = font(700)
        wl = pdfmetrics.stringWidth(self.left, fn, SMALL)
        wr = pdfmetrics.stringWidth(self.right, fn, SMALL)
        base = (L_SMALL - cap_height(SMALL)) / 2 + 0.5
        c.setFillColor(t.ink)
        c.setFont(fn, SMALL)
        c.drawString(0, base, self.left)
        c.drawString(self.width - wr, base, self.right)
        gap = 0.9 * REM
        x0, x1 = wl + gap, self.width - wr - gap
        ymid = base + cap_height(SMALL) / 2
        c.setStrokeColor(t.ink)
        c.setLineWidth(2 * PX)
        c.line(x0 + 2, ymid, x1 - 2, ymid)
        draw_arrow(c, x1, ymid, t.ink)
        if self.both:
            draw_arrow(c, x0, ymid, t.ink, left=True)
        else:
            draw_dot(c, x0 + 5 * PX, ymid, 10 * PX, t.ink)
        fl = font(500)
        c.setFillColor(t.dim)
        c.setFont(fl, SMALL)
        c.drawCentredString((x0 + x1) / 2, L_SMALL + 2 + (L_SMALL - cap_height(SMALL)) / 2, self.label)


class Ways(Flowable):
    """LinkEffekt Send on the left, Receive on the right, the three ways as lines between."""
    def __init__(self, left, right, ways, ctx):
        super().__init__()
        self.ends, self.ways, self.t = (left, right), ways, ctx.theme

    def _end_lines(self, end, width):
        title, sub = end
        return simpleSplit(title, font(800), H3, width), sub

    def wrap(self, aw, ah):
        self.width = aw
        fn = font(800)
        self.end_w = max(max(pdfmetrics.stringWidth(w, fn, H3) for w in e[0].split()) for e in self.ends)
        self.end_w = max(self.end_w, max(pdfmetrics.stringWidth(e[1], font(500), SMALL) for e in self.ends))
        self.row_h = 0.8 * REM + 2 * L_SMALL + 0.5 * REM
        self.height = 3 * self.row_h + 6
        return aw, self.height

    def _draw_end(self, c, x, title, sub):
        t = self.t
        lines = simpleSplit(title, font(800), H3, self.end_w + 1)
        block = len(lines) * H3 * 1.05 + 0.3 * REM + L_SMALL
        y = self.height / 2 + block / 2 - cap_height(H3)
        c.setFillColor(t.ink)
        for ln in lines:
            tx = c.beginText(x, y)
            tx.setFont(font(800), H3)
            tx.setCharSpace(-0.025 * H3)
            tx.textOut(ln)
            c.drawText(tx)
            y -= H3 * 1.05
        c.setFillColor(t.dim)
        c.setFont(font(500), SMALL)
        c.drawString(x, y - 0.3 * REM + (H3 * 1.05 - L_SMALL), sub)

    def draw(self):
        c, t = self.canv, self.t
        gap = 1.5 * REM
        self._draw_end(c, 0, *self.ends[0])
        self._draw_end(c, self.width - self.end_w, *self.ends[1])
        x0, x1 = self.end_w + gap, self.width - self.end_w - gap
        y_top = self.height - 3
        for strong, span in self.ways:
            y_line = y_top - self.row_h
            ty = y_top - 0.8 * REM - cap_height(SMALL)
            c.setFillColor(t.ink)
            c.setFont(font(700), SMALL)
            c.drawString(x0 + 1.1 * REM, ty, strong)
            c.setFillColor(t.dim)
            c.setFont(font(500), SMALL)
            c.drawString(x0 + 1.1 * REM, ty - L_SMALL, span.replace("\xa0", " "))
            c.setStrokeColor(t.ink)
            c.setLineWidth(2 * PX)
            c.line(x0, y_line, x1 - 2, y_line)
            draw_dot(c, x0 + 4 * PX, y_line, 10 * PX, t.ink)
            draw_arrow(c, x1 + 1, y_line, t.ink)
            y_top = y_line


class Seq(Flowable):
    """Two tracks of two bars: where the sent downbeat lands (quick start)."""
    def __init__(self, tracks, lanes, tie, kind, ctx):
        super().__init__()
        self.tracks, self.lanes, self.tie, self.kind, self.t = tracks, lanes, tie, kind, ctx.theme
        self.spaceBefore = 0.9 * REM

    def wrap(self, aw, ah):
        self.width = aw
        self.lab = 4.6 * REM
        self.g, self.sp = 0.25 * REM, 0.45 * REM
        self.w = (aw - self.lab - self.sp - 8 * self.g) / 8
        self.tie_h = 2.2 * REM
        self.height = 2 * self.w + self.tie_h
        return aw, self.height

    def _pad_x(self, i):
        return self.lab + i * (self.w + self.g) + (self.sp + self.g if i >= 4 else 0)

    def _lane(self, c, y, label, pads):
        t = self.t
        c.setFont(font(700), SMALL)
        c.setFillColor(t.ink)
        c.drawString(0, y + self.w / 2 - cap_height(SMALL) / 2, label)
        for i, (num, hit) in enumerate(pads):
            x = self._pad_x(i)
            c.setFillColor(t.ink if hit else t.idle)
            c.rect(x, y, self.w, self.w, stroke=0, fill=1)
            c.setFillColor(t.ground if hit else t.dim)
            c.setFont(font(700), SMALL)
            c.drawCentredString(x + self.w / 2, y + self.w / 2 - cap_height(SMALL) / 2, num)

    def draw(self):
        c, t = self.canv, self.t
        top_y = self.height - self.w
        self._lane(c, top_y, self.tracks[0], self.lanes[0])
        self._lane(c, 0, self.tracks[1], self.lanes[1])
        x1 = self._pad_x(0) + self.w / 2
        x5 = self._pad_x(4) + self.w / 2
        y0, y1 = self.w, self.w + self.tie_h
        lw = 3 * PX
        c.setStrokeColor(t.ink)
        c.setLineWidth(lw)
        c.setLineCap(0)
        if self.kind == "same":
            c.line(x1, y0, x1, y1)
            c.line(x5, y0, x5, y1)
        else:
            ym = (y0 + y1) / 2
            p = c.beginPath()
            p.moveTo(x1, y1); p.lineTo(x1, ym); p.lineTo(x5, ym)
            c.setLineJoin(0)
            c.drawPath(p, stroke=1, fill=0)
            c.line(x5, ym + lw / 2, x5, y0)
        avail = self.width - (x5 + 0.6 * REM)
        lines = simpleSplit(self.tie, font(600), SMALL, avail)
        lh = SMALL * 1.15
        block = len(lines) * lh
        y = (y0 + y1) / 2 + block / 2 - cap_height(SMALL) - (lh - SMALL) / 2
        c.setFillColor(t.ink)
        c.setFont(font(600), SMALL)
        for ln in lines:
            c.drawString(x5 + 0.6 * REM, y, ln)
            y -= lh


class Shots(Flowable):
    """Screenshots side by side, at the size they have in the site's column."""
    def __init__(self, images, ctx):
        super().__init__()
        self.images, self.t = images, ctx.theme
        self.spaceBefore = 1.75 * REM

    def wrap(self, aw, ah):
        gap = 1 * REM
        ws = [w * IMG_PX for _, w, _ in self.images]
        total = sum(ws) + gap * (len(ws) - 1)
        k = min(1.0, aw / total)
        self.sizes = [(w * IMG_PX * k, h * IMG_PX * k) for _, w, h in self.images]
        self.gap = gap * k
        self.width = aw
        self.height = max(h for _, h in self.sizes)
        return aw, self.height

    def draw(self):
        c, t = self.canv, self.t
        x = 0
        r = 10 * PX
        for (path, _, _), (w, h) in zip(self.images, self.sizes):
            y = self.height - h
            c.saveState()
            p = c.beginPath()
            p.roundRect(x, y, w, h, r)
            c.clipPath(p, stroke=0, fill=0)
            c.setFillColor(HexColor("#000000"))
            c.rect(x, y, w, h, stroke=0, fill=1)
            c.drawImage(ImageReader(str(path)), x, y, w, h, mask="auto")
            c.restoreState()
            c.setStrokeColor(t.rule)
            c.setLineWidth(1 * PX)
            c.roundRect(x, y, w, h, r, stroke=1, fill=0)
            x += w + self.gap


class Callout(Flowable):
    """A numbered marker like the ones in the pictures, with its text hung next to it."""
    def __init__(self, num, markup, ctx):
        super().__init__()
        self.num = num
        self.p = P(no_widow(markup), pstyle(ctx, SMALL))
        self.indent = 1.35 * REM + 0.65 * REM

    def wrap(self, aw, ah):
        self.width = aw
        _, h = self.p.wrap(aw - self.indent, ah)
        self.height = max(h, 1.35 * REM)
        return aw, self.height

    def draw(self):
        c = self.canv
        d = 1.35 * REM
        base = self.height - (L_SMALL + SMALL) / 2 + 0.6  # first baseline of the text
        cy = base + cap_height(SMALL) / 2
        c.setFillColor(HexColor("#ffffff"))
        c.setStrokeColor(HexColor("#000000"))
        c.setLineWidth(1.5 * PX)
        c.circle(d / 2, cy, d / 2 - 0.75 * PX, stroke=1, fill=1)
        c.setFillColor(HexColor("#000000"))
        size = 0.74 * REM
        c.setFont(font(800), size)
        c.drawCentredString(d / 2, cy - cap_height(size) / 2, self.num)
        self.p.drawOn(c, self.indent, self.height - self.p.height)


class TocRow(Flowable):
    """One line of the contents: title on the left, page on the right, all of it a link."""
    def __init__(self, title, key, state, level, ctx):
        super().__init__()
        self.title, self.key, self.state, self.level, self.t = title, key, state, level, ctx.theme
        self.size = BODY if level == 0 else SMALL
        self.weight = 700 if level == 0 else 450
        self.spaceBefore = 0.55 * REM if level == 0 else 0

    def wrap(self, aw, ah):
        self.width = aw
        self.height = (L_BODY if self.level == 0 else L_SMALL)
        return aw, self.height

    def draw(self):
        c, t = self.canv, self.t
        ind = 0 if self.level == 0 else 0.9 * REM
        y = (self.height - cap_height(self.size)) / 2
        c.setFillColor(t.ink)
        c.setFont(font(self.weight), self.size)
        c.drawString(ind, y, self.title)
        page = str(self.state.known.get(self.key, ""))
        c.setFont(font(self.weight), self.size)
        c.drawRightString(self.width, y, page)
        c.linkRect("", self.key, (0, 0, self.width, self.height), relative=1, thickness=0)


class PageNo(Flowable):
    """A page number for a link target, known after the first pass."""
    def __init__(self, key, state, ctx):
        super().__init__()
        self.key, self.state, self.t = key, state, ctx.theme

    def wrap(self, aw, ah):
        self.width, self.height = aw, L_SMALL
        return aw, self.height

    def draw(self):
        c = self.canv
        c.setFillColor(self.t.ink)
        c.setFont(font(450), SMALL)
        c.drawRightString(self.width, (L_SMALL - cap_height(SMALL)) / 2, str(self.state.known.get(self.key, "")))
        c.linkRect("", self.key, (0, 0, self.width, self.height), relative=1, thickness=0)


# ---------- blocks ----------

def classes(node):
    return set(node.get("class") or [])


def rule(ctx, thick=False, before=0, after=0):
    return HRFlowable(width="100%", thickness=(2 if thick else 1) * PX, color=ctx.theme.ink if thick else ctx.theme.rule,
                      spaceBefore=before, spaceAfter=after, hAlign="LEFT")


def split_li(li):
    inl, blk = [], []
    for ch in li.children:
        if isinstance(ch, Tag) and ch.name in ("ul", "ol", "div", "p", "table"):
            blk.append(ch)
        else:
            inl.append(ch)
    return inl, blk


def ul_flow(ul, ctx, size=BODY, level=0):
    out = []
    ind = 1.2 * REM
    for li in ul.find_all("li", recursive=False):
        inl, blk = split_li(li)
        st = pstyle(ctx, size, indent=ind * (level + 1), after=0.4 * REM, bulletIndent=ind * level + 1,
                    bulletFontName=font(450), bulletFontSize=size)
        out.append(P(no_widow(inline_nodes(inl, ctx).strip()), st, bulletText="•"))
        for b in blk:
            if b.name == "ul":
                out += ul_flow(b, ctx, size, level + 1)
            else:
                out += block(b, ctx, size=size)
    if out and hasattr(out[-1], "style"):
        out[-1].style = ParagraphStyle("last", parent=out[-1].style, spaceAfter=0.9 * REM)
    return out


def ol_flow(ol, ctx, size=BODY):
    out = []
    for n, li in enumerate(ol.find_all("li", recursive=False), 1):
        inl, blk = split_li(li)
        st = pstyle(ctx, size, indent=2 * REM, after=0.7 * REM, bulletIndent=0,
                    bulletFontName=font(800), bulletFontSize=size)
        out.append(P(no_widow(inline_nodes(inl, ctx).strip()), st, bulletText=str(n)))
        for b in blk:
            out += block(b, ctx, size=size)
    return out


def col_widths(rows, avail, nowrap_first):
    """The browser's auto table layout: short columns get what they need, long ones share the rest."""
    n = max(len(r) for r in rows)
    pad = 1.25 * REM
    nat, minw = [0.0] * n, [0.0] * n
    for r in rows:
        for j, (text, weight) in enumerate(r):
            fn = font(weight)
            w = pdfmetrics.stringWidth(text, fn, SMALL) + (pad if j < n - 1 else 0)
            longest = max((pdfmetrics.stringWidth(x, fn, SMALL) for x in text.split()), default=0) + (pad if j < n - 1 else 0)
            nat[j] = max(nat[j], w)
            minw[j] = max(minw[j], w if (nowrap_first and j == 0) else longest)
    if sum(nat) <= avail:
        extra = avail - sum(nat)
        return [w + extra * w / sum(nat) for w in nat]
    if sum(minw) >= avail:
        return [w * avail / sum(minw) for w in minw]
    flex = [nat[j] - minw[j] for j in range(n)]
    rest = avail - sum(minw)
    return [minw[j] + rest * flex[j] / sum(flex) for j in range(n)]


def table_flow(table, ctx):
    rows, plain = [], []
    for tr in table.find_all("tr"):
        cells, pl = [], []
        for cell in tr.find_all(["th", "td"], recursive=False):
            head = cell.name == "th"
            weight = 700 if head else 450
            markup = inline(cell, ctx.but(em_bold=False), weight)
            cells.append(P(markup, pstyle(ctx, SMALL)))     # cells are too narrow to join the last words
            text = WS.sub(" ", cell.get_text()).strip()
            bold_first = cell.find(["strong", "span"], recursive=False)
            pl.append((text, 700 if head or (bold_first is not None and len(cell.contents) == 1) else 450))
        rows.append(cells)
        plain.append(pl)
    widths = col_widths(plain, CW, "host-table" in classes(table))
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-2, -1), 1.25 * REM),
        ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0.6 * REM),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0.75 * REM),
        ("LINEBELOW", (0, 0), (-1, 0), 2 * PX, ctx.theme.ink),
        ("LINEBELOW", (0, 1), (-1, -1), 1 * PX, ctx.theme.rule),
    ]
    t = Table(rows, colWidths=widths, repeatRows=1, hAlign="LEFT", style=TableStyle(style))
    t.spaceBefore, t.spaceAfter = 1.5 * REM, 1.5 * REM
    return [t]


def diag_flow(div, ctx, size=BODY):
    c = ctx.but(em_bold=True)
    if "single" in classes(div):
        return [para(inline(div, c), pstyle(ctx, BODY, indent=2 * REM, before=0, after=0.9 * REM))]
    msg = div.find("span", class_="msg")
    head = inline(msg, c) if msg else ""
    rest = inline_nodes([ch for ch in div.children if ch is not msg], c).strip()
    out = [para(f"{head}<br/>{rest}", pstyle(ctx, SMALL, before=0.75 * REM, after=0.75 * REM))]
    nxt = div.find_next_sibling()
    if nxt is not None and nxt.name == "div" and "diag" in classes(nxt):
        out.append(rule(ctx))
    return out


def vst_flow(div, ctx):
    """Steinberg's logo with the trademark line, black on white like the page (at least 15 mm wide)."""
    img = div.select_one("img.on-light")
    w = 0.75 * float(img["width"])
    h = w * float(img["height"]) / float(img["width"])
    t = Table([[Image(str(ROOT / img["src"]), w, h), para(inline(div.find("p"), ctx), pstyle(ctx, SMALL))]],
              colWidths=[w + 1.25 * REM, CW - w - 1.25 * REM], hAlign="LEFT",
              style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                                ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    t.spaceBefore, t.spaceAfter = 1.25 * REM, 1.25 * REM
    return [t]


def shot_flow(fig, ctx):
    imgs = []
    for img in fig.select(".shot-imgs img"):
        imgs.append((ROOT / img["src"], float(img["width"]), float(img["height"])))
    out = [Shots(imgs, ctx)]
    cap = fig.find("figcaption")
    if cap:
        items = []
        for li in cap.select("ul.callouts > li"):
            cn = li.find("span", class_="cn")
            num = cn.get_text(strip=True)
            text = inline_nodes([ch for ch in li.children if ch is not cn], ctx).strip()
            items.append(Callout(num, text, ctx))
        ul = cap.find("ul", class_="callouts")
        if items:
            if ul is not None and "compact" in classes(ul):
                half = (len(items) + 1) // 2
                data = [[items[2 * i], items[2 * i + 1] if 2 * i + 1 < len(items) else ""] for i in range(half)]
                t = Table(data, colWidths=[(CW - 1.5 * REM) / 2 + 1.5 * REM, (CW - 1.5 * REM) / 2], hAlign="LEFT",
                          style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, -1), 1.5 * REM),
                                            ("RIGHTPADDING", (1, 0), (1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                                            ("BOTTOMPADDING", (0, 0), (-1, -1), 0.45 * REM), ("BOTTOMPADDING", (0, -1), (-1, -1), 0),
                                            ("VALIGN", (0, 0), (-1, -1), "TOP")]))
                t.spaceBefore = 1 * REM
                out.append(t)
            else:
                first = True
                for it in items:
                    it.spaceBefore = 1 * REM if first else 0.45 * REM
                    first = False
                    out.append(it)
        for note in cap.find_all("p", class_="shot-note"):
            out.append(para(inline(note, ctx), pstyle(ctx, SMALL, before=0.8 * REM)))
    # one table cell keeps picture and markers together and, unlike KeepTogether, can be kept with the
    # heading above it; the spaces between the parts are set as padding because a cell adds them up
    cell, prev_after = [], 0.0
    for i, f in enumerate(out):
        before = 0 if i == 0 else max(f.getSpaceBefore() - prev_after, 0)
        prev_after = f.getSpaceAfter()
        if before:
            cell.append(Spacer(0, before))
        if isinstance(f, Paragraph):
            f.style = ParagraphStyle("fc", parent=f.style, spaceBefore=0, spaceAfter=0)
        else:
            f.spaceBefore = f.spaceAfter = 0
        cell.append(f)
    t = Table([[cell]], colWidths=[CW], hAlign="LEFT",
              style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    # below the captions more air than above the picture (Alex 02.12.: „unter der beschriftung bischen mehr luft“)
    t.spaceBefore, t.spaceAfter = 1.75 * REM, 2.25 * REM
    return [t]


def route_flow(div, ctx):
    nodes = [n.get_text(strip=True) for n in div.find_all("span", class_="route-node")]
    label = div.find("span", class_="route-label").get_text(strip=True)
    both = "both" in classes(div.find("span", class_="route-wire"))
    return [Route(label, nodes[0], nodes[1], both, ctx)]


def wf_index_flow(div, ctx, state):
    rows, style = [], [("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                       ("RIGHTPADDING", (0, 0), (-1, -1), 0)]
    small_dim = pstyle(ctx, SMALL, weight=500, color=ctx.theme.dim)
    first = True
    for ch in div.children:
        if not isinstance(ch, Tag):
            continue
        r = len(rows)
        if ch.name == "p":
            rows.append([P(run(ch.get_text(strip=True), 800, False), pstyle(ctx)), "", ""])
            style += [("SPAN", (0, r), (-1, r)), ("LINEBELOW", (0, r), (-1, r), 2 * PX, ctx.theme.ink),
                      ("TOPPADDING", (0, r), (-1, r), 0 if first else 2.25 * REM), ("BOTTOMPADDING", (0, r), (-1, r), 0.5 * REM)]
            first = False
        else:
            key = ch["href"][1:]
            name = ch.find("span", class_="wf-name").get_text(strip=True)
            route = ch.find("span", class_="wf-route").get_text(strip=True)
            rows.append([P(f'<a href="#{key}"><u>{run(name, 600, False)}</u></a>', pstyle(ctx)),
                         P(run(route, 500, False), small_dim), PageNo(key, state, ctx)])
            style += [("LINEBELOW", (0, r), (-1, r), 1 * PX, ctx.theme.rule),
                      ("TOPPADDING", (0, r), (-1, r), 0.6 * REM), ("BOTTOMPADDING", (0, r), (-1, r), 0.6 * REM),
                      ("RIGHTPADDING", (0, r), (1, r), 1.5 * REM)]
    route_w = max(pdfmetrics.stringWidth(WS.sub(" ", s.get_text(strip=True)), font(500), SMALL)
                  for s in div.select(".wf-route")) + 1.5 * REM + 2
    page_w = 1.6 * REM
    t = Table(rows, colWidths=[CW - route_w - page_w, route_w, page_w], hAlign="LEFT", style=TableStyle(style))
    t.spaceBefore, t.spaceAfter = 2 * REM, 0
    return [t]


def details_flow(det, ctx, state, first_ts):
    cls = classes(det)
    summary = det.find("summary", recursive=False)
    out = []
    key = det.get("id")
    if "ts" in cls:
        if first_ts:
            out.append(rule(ctx, thick=True))
        if key:
            out.append(Anchor(key, state, *state.outline_for(key)))
        sp = para(inline(summary, ctx, 700), pstyle(ctx, BODY, weight=700, before=0.85 * REM, after=0.6 * REM))
        sp.keepWithNext = True
        out.append(sp)
        body = det.find("div", class_="ts-body")
        inner = []
        for ch in body.children:
            if isinstance(ch, Tag):
                inner += block(ch, ctx, state=state)
        out += inner
        out.append(Spacer(0, 0.5 * REM))
        out.append(rule(ctx))
        return out
    small = "gtk" in cls
    if key:
        out.append(Anchor(key, state, *state.outline_for(key)))
    sp = para(inline(summary, ctx, 700), pstyle(ctx, BODY, weight=700, before=1.75 * REM, after=0.8 * REM))
    sp.keepWithNext = True
    out.append(sp)
    for ch in det.children:
        if isinstance(ch, Tag) and ch.name != "summary":
            out += block(ch, ctx, size=SMALL if small else BODY, state=state)
    return out


def block(node, ctx, size=BODY, state=None):
    if not isinstance(node, Tag):
        return []
    name, cls = node.name, classes(node)
    if name == "p":
        if "wf-lead" in cls:
            nxt = node.find_next_sibling()
            after = 1.5 * REM if nxt is not None and nxt.name == "ol" else 0   # a workflow without a route line
            lead = para(inline(node, ctx, 500), pstyle(ctx, size, weight=500, before=0.6 * REM, after=after))
            lead.keepWithNext = True                  # heading, lead, route and first step stay together
            return [lead]
        if "need" in cls:
            return [para(inline(node, ctx, 700), pstyle(ctx, size, weight=700, after=1 * REM))]
        return [para(inline(node, ctx), pstyle(ctx, size, after=0.9 * REM))]
    if name == "ul":
        return ul_flow(node, ctx, size)
    if name == "ol":
        return ol_flow(node, ctx, size)
    if name == "div" and "table-scroll" in cls:
        return table_flow(node.find("table"), ctx)
    if name == "div" and "diag" in cls:
        return diag_flow(node, ctx, size)
    if name == "div" and "vst" in cls:
        return vst_flow(node, ctx)
    if name == "div" and "route" in cls:
        return route_flow(node, ctx)
    if name == "div" and "wf-index" in cls:
        return wf_index_flow(node, ctx, state)
    if name == "figure":
        return shot_flow(node, ctx)
    if name == "details":
        prev = node.find_previous_sibling()
        first_ts = "ts" in cls and prev is not None and prev.name == "h2"
        return details_flow(node, ctx, state, first_ts)
    if name == "h3":
        out = []
        if node.get("id"):
            out.append(Anchor(node["id"], state, *state.outline_for(node["id"], node.get_text(strip=True))))
        out.append(Heading(node.get_text(strip=True), H3, 800, -0.025, H3 * 1.12, ctx.theme.ink,
                           before=state.h3_before, after=0.9 * REM))
        return out
    if name == "article":
        # a workflow starts on a new page when less than a fifth of the page is left
        out = [CondPageBreak(FRAME_H / 5), Anchor(node["id"], state, *state.outline_for(node["id"], node.find("h3").get_text(strip=True)))]
        old = state.h3_before
        state.h3_before = 0
        first = True
        for ch in node.children:
            if isinstance(ch, Tag):
                fl = block(ch, ctx, state=state)
                if first and fl:
                    fl[0].spaceBefore = 3.6 * REM if isinstance(fl[0], Heading) else fl[0].spaceBefore
                    first = False
                out += fl
        state.h3_before = old
        return out
    if name == "div":
        out = []
        for ch in node.children:
            out += block(ch, ctx, size, state)
        return out
    return []


# ---------- the quick start page ----------

def quick_flow(sec, state):
    ctx = Ctx(DARK)
    out = [Anchor("start", state, "Quick start", 0, "Quick start")]
    for ch in sec.children:
        if not isinstance(ch, Tag):
            continue
        cls = classes(ch)
        if ch.name == "h2":
            if ch.get("id"):
                out.append(Anchor(ch["id"], state))
            before = 3.6 * REM if "quick-second" in cls else 0
            out.append(Heading(ch.get_text(strip=True), H2, 800, -0.035, H2 * 1.02, DARK.ink, before=before, after=1.75 * REM))
        elif ch.name == "div" and "ways" in cls:
            ends = []
            for p in ch.find_all("p", class_="ways-end"):
                sub = p.find("span").get_text(strip=True)
                title = "".join(str(s) for s in p.children if isinstance(s, NavigableString)).strip()
                ends.append((title, sub))
            ways = [(li.find("strong").get_text(strip=True), li.find("span").get_text(strip=True))
                    for li in ch.select("ul.ways-lines > li")]
            out.append(Ways(ends[0], ends[1], ways, ctx))
        elif ch.name == "p" and "ways-live" in cls:
            out.append(para(inline(ch, ctx, 500), pstyle(ctx, SMALL, weight=500, before=1.5 * REM, after=1.75 * REM)))
        elif ch.name == "ol":
            out += ol_flow(ch, ctx)
        elif ch.name == "div" and "quick-sync" in cls:
            cells = []
            for col in ch.find_all("div", recursive=False):
                kicker = col.find("p", class_="sync-kicker")
                seq = col.find("div", class_="seq")
                lanes = [[(i.get_text(strip=True), "hit" in classes(i)) for i in lane.find_all("i")]
                         for lane in seq.find_all("div", class_="lane")]
                tracks = [s.get_text(strip=True) for s in seq.find_all("span", class_="trk")]
                tie = seq.find("div", class_="tie").get_text(strip=True)
                kind = "same" if "seq-same" in classes(seq) else "bar"
                text = [p for p in col.find_all("p", recursive=False) if p is not kicker][0]
                cells.append([para(run(kicker.get_text(strip=True), 800, False), pstyle(ctx, BODY, weight=800)),
                              Seq(tracks, lanes, tie, kind, ctx),
                              para(inline(text, ctx), pstyle(ctx, SMALL, before=0.9 * REM))])
            gap = 2.5 * REM
            t = Table([cells], colWidths=[(CW - gap) / 2 + gap, (CW - gap) / 2], hAlign="LEFT",
                      style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), gap),
                                        ("RIGHTPADDING", (1, 0), (1, 0), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                                        ("BOTTOMPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            t.spaceBefore = 3.6 * REM
            out.append(t)
        elif ch.name == "p" and "quick-next" in cls:
            out.append(para(inline(ch, ctx, 500), pstyle(ctx, SMALL, weight=500, before=1.75 * REM)))
    return out


def height_of(flows, width):
    """Height as the frame sets it: the space between two blocks is the larger of the two, as in CSS."""
    h, prev_after = 0.0, 0.0
    for i, f in enumerate(flows):
        _, fh = f.wrap(width, PAGE_H)
        if i:
            h += max(f.getSpaceBefore() - prev_after, 0)
        prev_after = f.getSpaceAfter()
        h += fh + prev_after
    return h - prev_after


# ---------- document ----------

class State:
    def __init__(self, known, outline):
        self.known = known           # page per anchor from the first pass
        self.pages = {}              # page per anchor in this pass
        self.chapter = ""
        self.h3_before = 3.6 * REM
        self.outline = outline       # anchor -> (title, level, chapter)

    def outline_for(self, key, fallback=None):
        if key in self.outline:
            title, level, chapter = self.outline[key]
            return title, level, chapter
        if fallback:
            return fallback, 1, None
        return None, 0, None


def black_logo():
    im = PILImage.open(ROOT / "logo@3x.png").convert("RGBA")
    r, g, b, a = im.split()
    zero = PILImage.new("L", im.size, 0)
    out = PILImage.merge("RGBA", (zero, zero, zero, a))
    buf = io.BytesIO()
    out.save(buf, "PNG")
    buf.seek(0)
    return ImageReader(buf), im.size


class Logo(Flowable):
    def __init__(self):
        super().__init__()
        self.img, (w, h) = black_logo()
        self.h = 15.0
        self.w = self.h * w / h

    def wrap(self, aw, ah):
        return self.w, self.h

    def draw(self):
        self.canv.drawImage(self.img, 0, 0, self.w, self.h, mask="auto")


def build(html_path, out_path, known):
    soup = BeautifulSoup(html_path.read_text(encoding="utf-8"), "html.parser")
    main = soup.select_one("main.prose")

    # the contents and the outline follow the site's running table of contents
    toc, outline = [("Quick start", "start", 0)], {}
    for el in soup.select("#side-nav > a, #side-nav > div.sub > a"):
        key = el["href"][1:]
        level = 1 if el.parent.name == "div" else 0
        toc.append((el.get_text(strip=True), key, level))
    for title, key, level in toc[1:]:
        outline[key] = (title, level, title if level == 0 else None)

    state = State(known, outline)
    ctx = Ctx(LIGHT)
    story = []

    # page 1: title and contents
    h1 = main.select_one("header.page-head h1").get_text(strip=True)
    meta = main.select_one("header.page-head .pagemeta")
    story.append(Logo())
    story.append(Heading(h1, H1, 800, -0.04, H1 * 0.96, LIGHT.ink, before=5.5 * REM, after=1.25 * REM))
    story.append(para(inline(meta, ctx, 500), pstyle(ctx, BODY, weight=500, color=LIGHT.dim)))
    story.append(para(f'{run("The latest version is always at ", 500, False)}<a href="{SITE}manual.html"><u>{run("linkeffekt.com/manual.html", 500, False)}</u></a>{run(".", 500, False)}',
                      pstyle(ctx, BODY, weight=500, color=LIGHT.dim, before=0.3 * REM)))
    story.append(Heading("Contents", H3, 800, -0.025, H3 * 1.12, LIGHT.ink, before=4 * REM, after=0.4 * REM))
    rows = [TocRow(t, k, state, lv, ctx) for t, k, lv in toc]
    # two columns, split at a chapter so each column is about as long as the other
    heights = [r.wrap(CW, 0)[1] + r.spaceBefore for r in rows]
    best, cut = None, 1
    for i, (_, _, lv) in enumerate(toc):
        if lv == 0 and i:
            diff = abs(sum(heights[:i]) - sum(heights[i:]))
            if best is None or diff < best:
                best, cut = diff, i
    gap = 2 * REM
    col_w = (CW - gap) / 2
    left, right = rows[:cut], rows[cut:]
    right[0].spaceBefore = 0
    t = Table([[left, right]], colWidths=[col_w + gap, col_w], hAlign="LEFT",
              style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), gap),
                                ("RIGHTPADDING", (1, 0), (1, 0), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(t)

    # page 2: the quick start in the opposite ground, centred on the page
    story.append(NextPageTemplate("quick"))
    story.append(PageBreak())
    quick = quick_flow(main.select_one("section.quick"), state)
    h = height_of(quick, CW)
    if h > PAGE_H - 2 * MQ:
        sys.exit(f"Quick start is {h:.0f} pt tall, the page holds {PAGE_H - 2 * MQ:.0f} pt")
    # measured: round capitals reach 1.2 pt above the heading's box, the last line ends 1.8 pt above
    # its box, so the field moves down 1.5 pt to look the same at the top and the bottom
    story.append(Spacer(0, (PAGE_H - h) / 2 - MQ + 1.5))
    story += quick
    story.append(NextPageTemplate("body"))
    story.append(PageBreak())

    # the chapters, each on a new page
    for ch in main.children:
        if not isinstance(ch, Tag):
            continue
        cls = classes(ch)
        if ch.name in ("header", "nav", "script") or (ch.name == "section" and "quick" in cls):
            continue
        if ch.name == "h2":
            # chapters run on; one starts a new page when less than 30 percent of the page is left
            story.append(CondPageBreak(FRAME_H * 0.3))
            key = ch.get("id")
            title, level, chap = state.outline_for(key, ch.get_text(strip=True))
            story.append(Anchor(key, state, title, 0, chap or title))
            story.append(Heading(ch.get_text(strip=True), H2, 800, -0.035, H2 * 1.02, LIGHT.ink,
                                 before=5.5 * REM, after=1.4 * REM))
            continue
        if ch.name == "footer":
            spans = ch.find_all("span", recursive=False)
            support = [s for s in spans if "Support" in s.get_text()]
            story.append(rule(ctx, thick=True, before=4 * REM, after=1.2 * REM))
            if support:
                story.append(para(inline(support[0], ctx, 500), pstyle(ctx, SMALL, weight=500)))
            story.append(para(f'<a href="{SITE}"><u>{run("linkeffekt.com", 500, False)}</u></a>',
                              pstyle(ctx, SMALL, weight=500, before=0.5 * REM)))
            continue
        story += block(ch, ctx, state=state)

    # reportlab leaves out the space above a flowable that follows one without height when it
    # keeps a heading with its text, so the anchor takes that space and the heading none
    for i, f in enumerate(story[:-1]):
        nxt = story[i + 1]
        if isinstance(f, Anchor) and not isinstance(nxt, Anchor):
            f.spaceBefore = nxt.getSpaceBefore()
            if isinstance(nxt, Paragraph):
                nxt.style = ParagraphStyle("nb", parent=nxt.style, spaceBefore=0)
            else:
                nxt.spaceBefore = 0

    doc = BaseDocTemplate(str(out_path), pagesize=A4, leftMargin=ML, rightMargin=ML, topMargin=MT, bottomMargin=MB,
                          title="LinkEffekt Manual", author="LinkEffekt", creator="linkeffekt.com",
                          subject=(soup.find("meta", attrs={"name": "description"}) or {}).get("content", ""),
                          invariant=1, lang="en")
    frame = Frame(ML, MB, CW, FRAME_H, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="f")

    def black(c, d):
        c.saveState()
        c.setFillColor(DARK.ground)
        c.rect(-2, -2, PAGE_W + 4, PAGE_H + 4, stroke=0, fill=1)
        c.restoreState()

    def footer(c, d):
        c.saveState()
        y = MB - 34
        c.setFont(font(500), SMALL)
        c.setFillColor(LIGHT.dim)
        c.drawString(ML, y, state.chapter)
        c.setFillColor(LIGHT.ink)
        c.setFont(font(600), SMALL)
        c.drawRightString(ML + CW, y, str(c.getPageNumber()))
        c.restoreState()

    doc.addPageTemplates([
        PageTemplate("cover", [frame]),
        PageTemplate("quick", [Frame(ML, MQ, CW, PAGE_H - 2 * MQ, leftPadding=0, rightPadding=0, topPadding=0,
                                     bottomPadding=0, id="q")], onPage=black),
        PageTemplate("body", [frame], onPageEnd=footer),
    ])
    doc.build(story)
    return state.pages, doc.page


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(ROOT / "linkeffekt-manual.pdf"))
    args = ap.parse_args()
    global ARCHIVO, SYMBOLS
    ARCHIVO, SYMBOLS = register_fonts()
    html = ROOT / "manual.html"
    out = Path(args.out)
    known, _ = build(html, out, {})
    for _ in range(3):                        # later passes: the contents know the pages
        pages, count = build(html, out, known)
        if pages == known:
            break
        known = pages
    else:
        sys.exit("page numbers of the contents did not settle")
    print(f"{out.name}: {count} pages, {out.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
