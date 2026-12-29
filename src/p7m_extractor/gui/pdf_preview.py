# SPDX-License-Identifier: GPL-3.0-or-later
"""Lightweight read-only PDF preview window using Poppler + Cairo.

Poppler and pycairo are imported lazily only when a user opens a preview,
so app startup time stays unaffected.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from p7m_extractor.data.cms import BerError, decode_container, extract_econtent
from p7m_extractor.i18n import _

ZOOM_MIN = 0.5
ZOOM_MAX = 3.0
ZOOM_STEP = 0.25
DEFAULT_ZOOM = 1.25


def is_pdf_path(path: Path | None) -> bool:
    """True for .pdf files and .pdf.p7m (including nested .p7m envelopes)."""
    if path is None:
        return False
    name = path.name.lower()
    while name.endswith(".p7m") and len(name) > 4:
        name = name[:-4]
    return name.endswith(".pdf")


def load_pdf_bytes(path: Path) -> bytes:
    """Return raw PDF bytes from a .pdf file or unwrapped in memory from .p7m."""
    data = path.read_bytes()
    if path.name.lower().endswith(".p7m"):
        der = decode_container(data)
        while True:
            content = extract_econtent(der)
            try:
                der = decode_container(content)
                extract_econtent(der)
            except BerError:
                return content
    return data


def _pdf_name(path: Path) -> str:
    """Strip trailing .p7m extensions so the temporary file is a plain .pdf."""
    name = path.name
    while name.lower().endswith(".p7m") and len(name) > 4:
        name = name[:-4]
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def _external_path(path: Path, pdf_bytes: bytes) -> Path:
    """Return a plain .pdf path suitable for handing to an external viewer."""
    if not path.name.lower().endswith(".p7m"):
        return path
    tmpdir = Path(tempfile.mkdtemp(prefix="p7m-preview-"))
    target = tmpdir / _pdf_name(path)
    target.write_bytes(pdf_bytes)
    return target


def open_preview(parent, path: Path, on_open_external, title: str | None = None) -> None:
    """Open a scrollable, zoomable read-only preview window for a PDF."""
    import cairo
    import gi

    if not hasattr(cairo, "Context"):
        raise ImportError("pycairo is required")

    gi.require_version("Poppler", "0.18")
    from gi.repository import Gdk, GLib, Gtk, Poppler

    pdf_bytes = load_pdf_bytes(path)
    doc = Poppler.Document.new_from_bytes(GLib.Bytes.new(pdf_bytes), None)
    n_pages = doc.get_n_pages()
    if n_pages <= 0:
        raise ValueError(_("The PDF document has no pages."))

    pages = [doc.get_page(i) for i in range(n_pages)]
    zoom = [DEFAULT_ZOOM]

    win = Gtk.Window(
        transient_for=parent,
        title=title or path.name,
        default_width=860,
        default_height=920,
    )

    header = Gtk.HeaderBar()
    page_label = Gtk.Label(
        label=_("{n} page").format(n=n_pages)
        if n_pages == 1
        else _("{n} pages").format(n=n_pages)
    )
    page_label.add_css_class("dim-label")
    header.pack_start(page_label)

    zoom_out_btn = Gtk.Button(icon_name="zoom-out-symbolic", tooltip_text=_("Zoom out"))
    zoom_label = Gtk.Label(label=f"{int(zoom[0] * 100)}%", width_chars=5)
    zoom_in_btn = Gtk.Button(icon_name="zoom-in-symbolic", tooltip_text=_("Zoom in"))
    zoom_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
    zoom_box.add_css_class("linked")
    zoom_box.append(zoom_out_btn)
    zoom_box.append(zoom_label)
    zoom_box.append(zoom_in_btn)

    external_btn = Gtk.Button(
        icon_name="external-link-symbolic",
        tooltip_text=_("Open externally"),
    )
    external_target: list[Path | None] = [None]

    def _on_external_clicked(_btn):
        if external_target[0] is None:
            external_target[0] = _external_path(path, pdf_bytes)
        on_open_external(external_target[0])

    external_btn.connect("clicked", _on_external_clicked)

    header.pack_end(external_btn)
    header.pack_end(zoom_box)
    win.set_titlebar(header)

    pages_box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=12,
        halign=Gtk.Align.CENTER,
        margin_top=12,
        margin_bottom=12,
        margin_start=12,
        margin_end=12,
    )

    areas = []
    for page in pages:
        pw, ph = page.get_size()
        area = Gtk.DrawingArea(
            content_width=max(1, int(pw * zoom[0])),
            content_height=max(1, int(ph * zoom[0])),
        )
        area.add_css_class("card")

        def _draw(_area, ctx, _width, _height, p=page):
            ctx.set_source_rgb(1.0, 1.0, 1.0)
            ctx.paint()
            ctx.scale(zoom[0], zoom[0])
            p.render(ctx)

        area.set_draw_func(_draw)
        pages_box.append(area)
        areas.append((area, pw, ph))

    def _set_zoom(new_zoom: float) -> None:
        clamped = max(ZOOM_MIN, min(ZOOM_MAX, round(new_zoom, 2)))
        if clamped == zoom[0]:
            return
        zoom[0] = clamped
        zoom_label.set_label(f"{int(zoom[0] * 100)}%")
        zoom_out_btn.set_sensitive(zoom[0] > ZOOM_MIN)
        zoom_in_btn.set_sensitive(zoom[0] < ZOOM_MAX)
        for area, pw, ph in areas:
            area.set_content_width(max(1, int(pw * zoom[0])))
            area.set_content_height(max(1, int(ph * zoom[0])))
            area.queue_draw()

    zoom_out_btn.connect("clicked", lambda _b: _set_zoom(zoom[0] - ZOOM_STEP))
    zoom_in_btn.connect("clicked", lambda _b: _set_zoom(zoom[0] + ZOOM_STEP))

    key_ctrl = Gtk.EventControllerKey()

    def _on_key(_ctrl, keyval, _keycode, state):
        if keyval == Gdk.KEY_Escape:
            win.close()
            return True
        if state & Gdk.ModifierType.CONTROL_MASK:
            if keyval in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
                _set_zoom(zoom[0] + ZOOM_STEP)
                return True
            if keyval in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
                _set_zoom(zoom[0] - ZOOM_STEP)
                return True
        return False

    key_ctrl.connect("key-pressed", _on_key)
    win.add_controller(key_ctrl)

    scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
    scroller.set_child(pages_box)
    win.set_child(scroller)
    win.present()
