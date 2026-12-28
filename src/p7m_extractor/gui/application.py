"""The GTK 4 window: the application, the main window, the dialogs."""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from p7m_extractor import APP_ID, APP_NAME, GITHUB_REPO, PACKAGE_DIR, SLUG, __version__, _mark
from p7m_extractor import i18n
from p7m_extractor.app import services, sign, updates, verify
from p7m_extractor.app.extract import extract_file, iter_p7m
from p7m_extractor.app.settings import Settings, config_dir
from p7m_extractor.app.windows_shell import (
    win_current_handler,
    win_is_default,
    win_make_default,
    win_register,
    win_unregister,
)
from p7m_extractor.app.winsys import win_allow_foreground, win_bring_to_front
from p7m_extractor.cli import build_parser
from p7m_extractor.core import verdict
from p7m_extractor.data.cms import BerError
from p7m_extractor.i18n import _

from . import pdf_preview
from .style_values import (
    SIZE_DROP_AREA_PADDING, SIZE_RESULT_ROW_GAP, SIZE_UPDATE_CONTENT, SIZE_UPDATE_HEIGHT, SIZE_UPDATE_WIDTH, SPACE_L, SPACE_M, SPACE_S, SPACE_XL, SPACE_XS,
)
from .winquirks import hwnd_of, win_watch_quirks

# GTK 4 GUI

UPDATE_RECHECK_DELAY_S = 5     # after the window comes back from the taskbar

# Plain GTK 4 (Windows, or Linux without libadwaita): GTK's own named colours.
_CSS = b"""
.dropzone {
    border: 2px dashed alpha(currentColor, 0.25);
    border-radius: 12px;
}
.dropzone.hover {
    border-color: @theme_selected_bg_color;
    background: alpha(@theme_selected_bg_color, 0.08);
}
.p7m-banner {
    background: alpha(@theme_selected_bg_color, 0.14);
    border-radius: 8px;
    padding: 6px 6px 6px 12px;
}
/* With the system's title bar: a hairline between it and the content,
   in the text's colour, faint (the class is given on Windows only). */
window.system-titlebar headerbar {
    box-shadow: inset 0 1px alpha(currentColor, 0.09);
}
"""

# libadwaita: the accent colour it exports; messages are toasts, no banner.
_CSS_ADW = b"""
.dropzone {
    border: 2px dashed alpha(currentColor, 0.25);
    border-radius: 12px;
}
.dropzone.hover {
    border-color: @accent_bg_color;
    background: alpha(@accent_bg_color, 0.08);
}
/* The drop zone is an AdwStatusPage; even "compact" it would take more than
   half of the default window, leaving the results list no room. */
.dropzone > scrolledwindow > viewport > box {
    margin: 14px 12px;
}
.dropzone .icon {
    -gtk-icon-size: 56px;
    margin-bottom: 8px;
}
.dropzone .title {
    font-size: 15pt;
}
/* With the system's title bar: a hairline between it and the content,
   in the text's colour, faint (the class is given on Windows only). */
window.system-titlebar headerbar {
    box-shadow: inset 0 1px alpha(currentColor, 0.09);
}
"""


def window_colours(widget):
    """The window's background and text colours as the style has them now,
    each (red, green, blue) 0-255, for Windows' title bar; (None, None)
    when the style does not name them. libadwaita names them window_*,
    plain GTK theme_*; a translucent text colour is given as it looks over
    the background."""
    import warnings
    with warnings.catch_warnings():
        # GTK 4.10 deprecates the style context and gives no other way to
        # read a named colour of the style
        warnings.simplefilter("ignore", DeprecationWarning)
        context = widget.get_style_context()
        for back_name, text_name in (("window_bg_color", "window_fg_color"), ("theme_bg_color", "theme_fg_color")):
            has_back, back = context.lookup_color(back_name)
            has_text, fore = context.lookup_color(text_name)
            if has_back and has_text:
                break
        else:
            return None, None
    base, ink = (back.red, back.green, back.blue), (fore.red, fore.green, fore.blue)
    over = [ink[i] * fore.alpha + base[i] * (1 - fore.alpha) for i in range(3)]
    return tuple(round(c * 255) for c in base), tuple(round(c * 255) for c in over)


def larger_system_font(factor: float = 7 / 6) -> None:
    """Windows: the system font a size larger (Segoe UI 9 -> 10.5 points).
    libadwaita is drawn for an 11-point font, and at 100% the smaller text it
    derives from the system's 9 points (subtitles, captions) is hard to read.
    The factor applies to the size Windows gives, so a larger text size
    chosen in Windows' settings is followed, also when it changes."""
    from gi.repository import Gtk, Pango
    settings = Gtk.Settings.get_default()
    if settings is None:
        return
    ours = [""]

    def apply(*_args):
        name = settings.props.gtk_font_name
        if not name or name == ours[0]:
            return
        font = Pango.FontDescription.from_string(name)
        size = font.get_size()
        if size <= 0 or font.get_size_is_absolute():
            return
        half_point = Pango.SCALE // 2
        font.set_size(round(size * factor / half_point) * half_point)
        ours[0] = font.to_string()
        settings.props.gtk_font_name = ours[0]

    apply()
    settings.connect("notify::gtk-font-name", apply)


def run_gui(argv, settings: Settings) -> int:
    is_win = sys.platform == "win32"
    # The Windows title bar (system decorations): GTK honours GTK_CSD only
    # before it initialises, hence the environment variable set up front.
    use_csd = not (is_win and settings.get_bool("system_title_bar"))
    if is_win:
        os.environ["GTK_CSD"] = "0"
    if is_win:
        # The GL renderers spend ~1 s compiling shaders before the first
        # frame on Windows; this UI needs none of their features.
        os.environ.setdefault("GSK_RENDERER", "cairo")
    theme = None  # ThemeManager, created once GTK is up (App.do_startup)

    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, Gio, GLib, Gtk, Pango
    except (ImportError, ValueError):
        print(
            _("GTK 4 / PyGObject not available. Install:") + "\n"
            "  Debian/Ubuntu:  sudo apt install python3-gi gir1.2-gtk-4.0 "
            "gir1.2-adw-1\n"
            "  Fedora:         sudo dnf install python3-gobject gtk4 libadwaita\n"
            "  Arch:           sudo pacman -S python-gobject gtk4 libadwaita\n"
            "  Windows(MSYS2 UCRT64): pacman -S mingw-w64-ucrt-x86_64-gtk4 "
            "mingw-w64-ucrt-x86_64-libadwaita mingw-w64-ucrt-x86_64-python-gobject\n"
            + _("or download the portable build from the GitHub Releases.") + "\n"
            + _("Headless use:  p7m-extractor FILE_OR_FOLDER..."),
            file=sys.stderr,
        )
        return 2

    # libadwaita is the GNOME platform library: it supplies the current HIG
    # widgets and follows the system light/dark preference by itself (GTK
    # deprecated gtk-application-prefer-dark-theme in 4.20). Also on Windows,
    # for the content only when the window keeps the system title bar (an
    # AdwApplicationWindow always draws its own, and Snap needs Windows'
    # own: GTK's imitation of it does not work).
    try:
        gi.require_version("Adw", "1")
        from gi.repository import Adw
        # AdwDialog (About, Preferences) needs 1.5, AdwToolbarView 1.4:
        # older libadwaita takes the plain GTK 4 path below instead.
        if (Adw.MAJOR_VERSION, Adw.MINOR_VERSION) < (1, 5):
            Adw = None
    except (ImportError, ValueError):
        Adw = None
    use_adw = Adw is not None
    from . import signatures, sizing
    from .secondaries import (
        centre_on_parent, fit_preferences, header_bars_below, present_secondary, title_once, watch_dialog,
    )
    if use_adw:
        from . import about_widgets, update_widgets
        from .release_dialog import UpdateDialog as SharedUpdateDialog, UpdateLayout
    _mark("gtk-imported")

    import queue
    import threading

    has_filedialog = Gtk.check_version(4, 10, 0) is None
    in_flatpak = not is_win and Path("/.flatpak-info").is_file()

    # --- small helpers ----------------------------------------------------

    def set_margins(widget, value=None, **sides):
        for side in ("top", "bottom", "start", "end"):
            v = sides.get(side, value)
            if v is not None:
                getattr(widget, f"set_margin_{side}")(v)

    def close_on_escape(window):
        ctl = Gtk.EventControllerKey()

        def on_key(_ctl, keyval, _code, _state):
            if keyval == Gdk.KEY_Escape:
                window.close()
                return True
            return False
        ctl.connect("key-pressed", on_key)
        window.add_controller(ctl)

    def init_dialog(win):
        """Common set-up of secondary windows: GTK header bar when using
        client-side decorations, Escape closes, native title bar follows the
        colour scheme on Windows."""
        if is_win:
            win.add_css_class("system-titlebar")
            win.connect("map", lambda window: centre_on_parent(window, hwnd_of))
        elif use_csd:
            win.set_titlebar(Gtk.HeaderBar())
        close_on_escape(win)
        theme.watch_window(win)

    def present_dialog(dialog, parent):
        present_secondary(dialog, parent)
        if is_win and use_adw and isinstance(dialog, Adw.Dialog):
            def align_native_header():
                root = dialog.get_root()
                if isinstance(root, Gtk.Window) and root is not parent:
                    for header in header_bars_below(dialog, Adw):
                        if isinstance(dialog, Adw.PreferencesDialog):
                            # Our one preferences page uses a custom title stack.
                            header.set_title_widget(Gtk.Box())
                        else:
                            title_once(header, root.get_title() or "", Adw)
                        header.set_show_start_title_buttons(False)
                        header.set_show_end_title_buttons(False)
                return False

            GLib.idle_add(align_native_header)

    def run_in_thread(work, done):
        def target():
            try:
                result = work()
            except Exception as error:
                GLib.idle_add(done, None, error)
            else:
                GLib.idle_add(done, result, None)

        threading.Thread(target=target, daemon=True).start()

    def open_path(path, parent=None, on_error=None):
        file_path = str(path)
        uri = Path(file_path).as_uri()
        if has_filedialog and hasattr(Gtk, "FileLauncher"):  # GTK >= 4.10
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(file_path))

            def _on_done(obj, result):
                try:
                    obj.launch_finish(result)
                except GLib.Error as err:
                    try:
                        Gio.AppInfo.launch_default_for_uri(uri, None)
                    except GLib.Error:
                        if on_error is not None:
                            on_error(err.message or str(err))

            launcher.launch(parent, None, _on_done)
        else:
            try:
                open_uri(uri, parent)
            except GLib.Error as err:
                if on_error is not None:
                    on_error(err.message or str(err))

    def available_size(parent):
        return sizing.available_size(parent, margin=SPACE_XL)

    def button_row(*buttons):
        row = Gtk.Box(spacing=SPACE_M, halign=Gtk.Align.END)
        row.set_margin_top(SPACE_M)
        for b in buttons:
            row.append(b)
        return row

    def open_uri(uri, parent=None):
        if has_filedialog:  # GTK >= 4.10
            Gtk.UriLauncher.new(uri).launch(parent, None, None)
        elif is_win:
            os.startfile(uri)  # noqa: S606 - opens the GitHub release page on user action
        else:
            Gio.AppInfo.launch_default_for_uri(uri, None)

    def host_paths(paths):
        """Inside a Flatpak, files dropped or picked through the portals may
        arrive as /run/user/UID/doc/ID/... paths. The output is written next
        to the source, so map them back to the real location whenever the
        sandbox can write there (org.freedesktop.portal.Documents.GetHostPaths)."""
        if not in_flatpak:
            return paths
        doc_root = Path(GLib.get_user_runtime_dir()) / "doc"
        rels = {}
        for p in paths:
            try:
                rels[p] = Path(p).relative_to(doc_root)
            except ValueError:
                pass
        ids = sorted({r.parts[0] for r in rels.values() if len(r.parts) >= 2})
        if not ids:
            return paths
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            reply = bus.call_sync(
                "org.freedesktop.portal.Documents",
                "/org/freedesktop/portal/documents",
                "org.freedesktop.portal.Documents", "GetHostPaths",
                GLib.Variant("(as)", (ids,)), GLib.VariantType("(a{say})"),
                Gio.DBusCallFlags.NONE, 3000, None)
            mapping = reply.unpack()[0]
        except GLib.Error:
            return paths
        out = []
        for p in paths:
            rel = rels.get(p)
            host = mapping.get(rel.parts[0]) if rel is not None and len(rel.parts) >= 2 else None
            if host is None:
                out.append(p)
                continue
            if isinstance(host, list):
                host = bytes(host)
            real = Path(os.fsdecode(bytes(host).rstrip(b"\0"))).joinpath(*rel.parts[2:])
            target_dir = real if real.is_dir() else real.parent
            out.append(str(real) if real.exists() and os.access(target_dir, os.W_OK) else p)
        return out

    # --- colour scheme ----------------------------------------------------

    class ThemeManager:
        """Light/dark colour scheme: explicit, or automatic following the
        system. With libadwaita that is AdwStyleManager's job, the Windows
        title bar following it; on plain GTK 4 (no libadwaita) the preference
        is read by hand from the personalization key / the freedesktop
        settings portal."""

        def __init__(self):
            self.dark = False
            self._portal = None
            self._poll_id = 0
            self._watching = False
            self.apply()

        def apply(self):
            mode = settings.get("color_scheme")
            if use_adw:
                # libadwaita tracks the system preference itself, settings
                # portal included: DEFAULT means "follow the system".
                manager = Adw.StyleManager.get_default()
                manager.set_color_scheme({
                    "dark": Adw.ColorScheme.FORCE_DARK,
                    "light": Adw.ColorScheme.FORCE_LIGHT,
                }.get(mode, Adw.ColorScheme.DEFAULT))
                self.dark = manager.get_dark()
                if is_win and not self._watching:
                    # the system title bar follows libadwaita's shade
                    self._watching = True
                    manager.connect("notify::dark", self._on_adw_dark)
                if is_win:
                    self._title_bars()
                return
            if mode == "dark":
                dark = True
            elif mode == "light":
                dark = False
            else:
                dark = self._system_prefers_dark()
            self._set_dark(dark)
            if is_win:  # Windows gives no change notification here: poll cheaply
                if mode == "auto" and not self._poll_id:
                    self._poll_id = GLib.timeout_add_seconds(3, self._poll)
                elif mode != "auto" and self._poll_id:
                    GLib.source_remove(self._poll_id)
                    self._poll_id = 0

        def _on_adw_dark(self, manager, _pspec):
            self.dark = manager.get_dark()
            self._title_bars()

        def _poll(self):
            dark = self._system_prefers_dark()
            if dark != self.dark:
                self._set_dark(dark)
            return True  # keep polling

        def _set_dark(self, dark):
            self.dark = bool(dark)
            gtk_settings = Gtk.Settings.get_default()
            if gtk_settings is not None:
                gtk_settings.set_property("gtk-application-prefer-dark-theme", self.dark)
            if is_win:
                self._title_bars()

        def _title_bars(self, again=True):
            """Windows: the native title bars as the content is, dark or light,
            and on Windows 11 in the window's own colours; once more a
            moment later, when the style has followed a change of scheme."""
            windows = Gtk.Window.list_toplevels()
            background, text = window_colours(windows[0]) if windows else (None, None)
            from p7m_extractor.app import win32  # Windows only
            win32.title_bars(self.dark, background, text)
            if getattr(sys, "frozen", False):           # a run from the sources has no icon of its own
                win32.window_icons(sys.executable)
            if again:
                GLib.idle_add(lambda: self._title_bars(False) and False)

        def watch_window(self, win):
            """Paint the native title bar of a new window in the right shade,
            and work around GTK 4.24's restore and popover quirks."""
            if is_win:
                win.connect("map", lambda _w: self._title_bars(False))
                win_watch_quirks(win)
                if not use_csd:
                    win.add_css_class("system-titlebar")    # the hairline under the system's title bar (the CSS)

        def _system_prefers_dark(self):
            if is_win:
                import winreg
                try:
                    with winreg.OpenKey(
                            winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
                        return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
                except OSError:
                    return False
            # org.freedesktop.portal.Settings works inside and outside Flatpak
            try:
                if self._portal is None:
                    self._portal = Gio.DBusProxy.new_for_bus_sync(
                        Gio.BusType.SESSION, Gio.DBusProxyFlags.NONE, None,
                        "org.freedesktop.portal.Desktop",
                        "/org/freedesktop/portal/desktop",
                        "org.freedesktop.portal.Settings", None)
                    self._portal.connect("g-signal", self._on_portal_signal)
                reply = self._portal.call_sync(
                    "Read",
                    GLib.Variant("(ss)", ("org.freedesktop.appearance", "color-scheme")),
                    Gio.DBusCallFlags.NONE, 1000, None)
                value = reply.unpack()[0]
                while isinstance(value, GLib.Variant):
                    value = value.unpack()
                return int(value) == 1  # 0 no preference, 1 dark, 2 light
            except (GLib.Error, TypeError, ValueError):
                return False

        def _on_portal_signal(self, _proxy, _sender, signal, params):
            if signal != "SettingChanged" or settings.get("color_scheme") != "auto":
                return
            namespace, key = params.unpack()[:2]
            if (namespace, key) == ("org.freedesktop.appearance", "color-scheme"):
                self.apply()

    # --- results list row -------------------------------------------------

    class ResultRow(Gtk.ListBoxRow):
        """One file in the results list: queued → extracting → outcome."""

        def __init__(self, src, on_reveal, checks_signature=False, on_preview=None):
            super().__init__(activatable=False)  # activatable once extracted
            self.src = src
            self._on_reveal = on_reveal
            self._on_preview = on_preview
            self.dest = None
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=SIZE_RESULT_ROW_GAP)
            set_margins(box, top=6, bottom=6, start=10, end=10)
            self.icon = Gtk.Image.new_from_icon_name("content-loading-symbolic")
            self.icon.add_css_class("dim-label")
            self.spinner = Gtk.Spinner()
            self.stack = Gtk.Stack(valign=Gtk.Align.CENTER)
            self.stack.add_named(self.icon, "icon")
            self.stack.add_named(self.spinner, "spinner")
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True,
                            valign=Gtk.Align.CENTER)
            name = Gtk.Label(label=src.name, xalign=0.0)
            name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            self.status = Gtk.Label(label=_("Queued"), xalign=0.0)
            self.status.set_ellipsize(Pango.EllipsizeMode.END)
            self.status.add_css_class("dim-label")
            self.bar = Gtk.ProgressBar(visible=False)
            self.bar.set_margin_top(SPACE_XS)
            # what the verification found, under the outcome of the extraction
            self.signature = Gtk.Label(xalign=0.0, visible=False)
            self.signature.set_ellipsize(Pango.EllipsizeMode.END)
            self.signature.add_css_class("dim-label")
            self.layers = []         # the signatures, one list per envelope, outermost first
            for w in (name, self.status, self.bar, self.signature):
                texts.append(w)
            self.sign_btn = Gtk.Button(valign=Gtk.Align.CENTER, visible=False, tooltip_text=_("Signatures…"))
            self.sign_btn.add_css_class("flat")
            if checks_signature:
                # said from the start, and with its place kept: the row does not
                # grow when the outcome comes, nor the text move for the button
                self.signature.set_label(_("Signature: waiting to be checked"))
                self.signature.set_visible(True)
                self.sign_btn.set_icon_name("content-loading-symbolic")
                self.sign_btn.set_sensitive(False)
                self.sign_btn.set_visible(True)
            self.preview_btn = Gtk.Button(icon_name="document-print-preview-symbolic",
                                          valign=Gtk.Align.CENTER,
                                          visible=bool(on_preview and pdf_preview.is_pdf_path(src)),
                                          tooltip_text=_("Preview PDF"))
            self.preview_btn.add_css_class("flat")
            if on_preview is not None:
                self.preview_btn.connect(
                    "clicked", lambda _b: self._on_preview(self.dest or self.src)
                )
            self.open_btn = Gtk.Button(icon_name="folder-open-symbolic",
                                       valign=Gtk.Align.CENTER, visible=False,
                                       tooltip_text=_("Open folder"))
            self.open_btn.add_css_class("flat")
            for w in (self.stack, texts, self.sign_btn, self.preview_btn, self.open_btn):
                box.append(w)
            self.set_child(box)

        def verifying(self):
            self.signature.set_label(_("Signature: being checked…"))
            self.signature.set_visible(True)

        def signed(self, layers, on_details):
            """What the verification found: one line, and a button for the rest."""
            self.layers = layers
            if not signatures.everyone(layers):     # no .p7m, unreadable: the extraction said so already
                self.signature.set_label(_("Signature: could not be checked"))
                self.sign_btn.set_visible(False)
                return
            state = verdict.worst(signatures.everyone(layers))
            text = signatures.one_line(layers)
            self.signature.set_label(text)
            self.signature.set_tooltip_text(text)
            self.signature.set_visible(True)
            self.sign_btn.set_icon_name(signatures.icon_of(state))
            for cls in ("success", "warning", "error"):
                self.sign_btn.remove_css_class(cls)
            self.sign_btn.add_css_class(signatures.class_of(state))
            self.sign_btn.set_sensitive(True)
            self.sign_btn.set_visible(True)
            self.sign_btn.connect("clicked", lambda _b: on_details(self))

        def document_name(self):
            """The name of what was signed: the extracted file's, or the
            source's without its .p7m endings."""
            if self.dest is not None:
                return self.dest.name
            name = self.src.name
            while name.lower().endswith(".p7m") and len(name) > 4:
                name = name[:-4]
            return name

        def start(self, label=None):
            self.status.set_label(label or _("Extracting…"))
            self.bar.set_fraction(0.0)
            self.bar.set_visible(True)
            self.spinner.start()
            self.stack.set_visible_child_name("spinner")

        def progress(self, fraction):
            self.bar.set_fraction(fraction)
            self.status.set_label(_("Extracting… {percent}%").format(
                percent=int(fraction * 100)))

        def finish(self, dest, layers, err):
            """Show the outcome; return the counter to bump (0 ok, 1 skipped, 2 error)."""
            self.spinner.stop()
            self.bar.set_visible(False)
            if err is None:
                icon_name, cls = "object-select-symbolic", None
                extra = (" " + _("({n} nested signatures)").format(n=layers)) if layers > 1 else ""
                text, outcome = _("Extracted{extra} → {name}").format(extra=extra, name=dest.name), 0
                self.dest = dest.absolute()
                self.set_activatable(True)  # double-click / Enter opens the document
                self.set_tooltip_text(str(self.dest))
                if self._on_preview and pdf_preview.is_pdf_path(self.dest):
                    self.preview_btn.set_visible(True)
                self.open_btn.set_visible(True)
                self.open_btn.connect("clicked", lambda _b: self._on_reveal(self.dest))
            elif err == "exists":
                icon_name, cls = "action-unavailable-symbolic", "dim-label"
                text, outcome = _("Extraction skipped: the extracted file already exists (enable Overwrite)"), 1
            else:
                icon_name, cls = "dialog-error-symbolic", "error"
                text, outcome = _("Error: {error}").format(error=err), 2
            self.icon.set_from_icon_name(icon_name)
            self.icon.remove_css_class("dim-label")
            if cls:
                self.icon.add_css_class(cls)
            self.stack.set_visible_child_name("icon")
            self.status.set_label(text)
            return outcome

        def finish_sign(self, dest, err):
            """Show the signing outcome; return counter index (0 ok, 1 skipped, 2 error)."""
            self.spinner.stop()
            self.bar.set_visible(False)
            if err is None:
                icon_name, cls = "object-select-symbolic", None
                text, outcome = _("Signed → {name}").format(name=dest.name), 0
                self.dest = dest.absolute()
                self.set_activatable(True)
                self.set_tooltip_text(str(self.dest))
                if self._on_preview and pdf_preview.is_pdf_path(self.dest):
                    self.preview_btn.set_visible(True)
                self.open_btn.set_visible(True)
                self.open_btn.connect("clicked", lambda _b: self._on_reveal(self.dest))
            elif err == "exists":
                icon_name, cls = "action-unavailable-symbolic", "dim-label"
                text, outcome = _("Signing skipped: the .p7m file already exists (enable Overwrite)"), 1
            else:
                icon_name, cls = "dialog-error-symbolic", "error"
                text, outcome = _("Error: {error}").format(error=err), 2
            self.icon.set_from_icon_name(icon_name)
            self.icon.remove_css_class("dim-label")
            if cls:
                self.icon.add_css_class(cls)
            self.stack.set_visible_child_name("icon")
            self.status.set_label(text)
            return outcome

    # --- main window ------------------------------------------------------

    # The system title bar needs a plain GTK window: libadwaita's always
    # draws its own. Its content is libadwaita's all the same.
    WindowBase = Adw.ApplicationWindow if use_adw and not is_win else Gtk.ApplicationWindow

    class Window(WindowBase):
        def __init__(self, app):
            super().__init__(
                application=app, title=APP_NAME,
                default_width=680, default_height=560,
            )
            self.settings = app.settings
            self._overwrite = False
            self._jobs: queue.Queue = queue.Queue()
            self._counts = [0, 0, 0]  # ok, skipped, errors
            self._pending = 0         # batches queued or running
            self._rows = {}           # row key -> ResultRow
            self._listed = {}         # row key -> ResultRow, once its extraction is over (for the verification)
            self._seq = itertools.count()
            self._native = None       # keep FileChooserNative alive
            self._banner_cb = None
            self._toast = None        # the last one (libadwaita)
            self._about = None
            self._update_cb = None
            self._update_dialog = None
            self.connect("map", lambda _w: _mark("window-mapped"))

            header = Adw.HeaderBar() if use_adw else Gtk.HeaderBar()
            if not use_csd:  # native title bar: the header bar becomes a plain toolbar
                if use_adw:
                    header.set_show_start_title_buttons(False)
                    header.set_show_end_title_buttons(False)
                else:
                    header.set_show_title_buttons(False)
                header.set_title_widget(Gtk.Box())
            elif is_win or not use_adw:
                self.set_titlebar(header)

            menu = Gio.Menu()
            if is_win:
                section = Gio.Menu()
                section.append(_("Check for updates…"), "app.check-updates")
                menu.append_section(None, section)
            section = Gio.Menu()
            if sign.available():
                section.append(_("Sign files…"), "app.sign-file")
            section.append(_("Preferences"), "app.preferences")
            menu.append_section(None, section)
            if use_adw:
                section = about_widgets.troubleshooting_menu(APP_NAME)
            else:
                section = Gio.Menu()
                section.append(_("Open the Error Log"), "app.error-log")
                section.append(_("About {app}").format(app=APP_NAME), "app.about")
            menu.append_section(None, section)
            self.menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                           primary=True, tooltip_text=_("Main menu (F10)"))
            if not use_csd:
                # with the system's title bar the button is the last thing before
                # the window's edge: the menu's arrow would stand on the menu's
                # own rounded corner (and off it, with the window half off the
                # screen). No arrow, the menu's edge on the button's, and the
                # gap the arrow would have left between the two
                self.menu_btn.get_popover().set_has_arrow(False)
                self.menu_btn.get_popover().set_halign(Gtk.Align.END)
                self.menu_btn.get_popover().set_offset(0, 6)
            header.pack_end(self.menu_btn)
            self.spinner = Gtk.Spinner(tooltip_text=_("Extracting…"))
            header.pack_end(self.spinner)
            if sign.available():
                b_sign = Gtk.Button(
                    label=_("Sign…"),
                    action_name="app.sign-file",
                    tooltip_text=_("Sign files with your smart card (.p7m)"),
                )
                header.pack_start(b_sign)
            if is_win:  # Windows habit: a tap on Alt opens the main menu (F10 in GTK)
                self._alt_solo = False
                # Key events only propagate inside the surface that receives
                # them: while the menu is open that is the popover, not the
                # window, so both need a controller (capture phase, ahead of
                # GTK's own mnemonic handling of Alt).
                for widget in (self, self.menu_btn.get_popover()):
                    keys = Gtk.EventControllerKey()
                    keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
                    keys.connect("key-pressed", self._on_key_pressed)
                    keys.connect("key-released", self._on_key_released)
                    widget.add_controller(keys)
                self.connect("notify::is-active",
                             lambda _w, _p: setattr(self, "_alt_solo", False))

            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=SPACE_L)
            if use_adw:
                # HIG layout: the toolbar view carries the header bar, the page
                # lives in a toast overlay so messages arrive as toasts. The
                # 16 px page margin goes on each child here, not on the box:
                # the results card needs a scrolled window wider than itself.
                self.toasts = Adw.ToastOverlay(child=content)
                view = Adw.ToolbarView()
                if not (is_win and use_csd):
                    view.add_top_bar(header)
                self.update_strip = update_widgets.update_banner(self.show_update)
                view.add_top_bar(self.update_strip)
                view.set_content(self.toasts)
                if not is_win:
                    self.set_content(view)
                else:
                    self.set_child(view)
            else:
                set_margins(content, 16)
                root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                if not use_csd:
                    root.append(header)
                root.append(content)
                self.set_child(root)
                # --- in-app notification banner -----------------------------
                self.banner = Gtk.Revealer(
                    transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
                bbox = Gtk.Box(spacing=SPACE_L)
                bbox.add_css_class("p7m-banner")
                self.banner_label = Gtk.Label(hexpand=True, xalign=0.0, wrap=True)
                self.banner_button = Gtk.Button(valign=Gtk.Align.CENTER)
                self.banner_button.connect("clicked", self._on_banner_button)
                close_btn = Gtk.Button(icon_name="window-close-symbolic",
                                       valign=Gtk.Align.CENTER,
                                       tooltip_text=_("Close"))
                close_btn.add_css_class("flat")
                close_btn.connect(
                    "clicked", lambda _b: self.banner.set_reveal_child(False))
                for w in (self.banner_label, self.banner_button, close_btn):
                    bbox.append(w)
                self.banner.set_child(bbox)
                content.append(self.banner)
            theme.watch_window(self)

            # --- drop zone -------------------------------------------------
            btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=SPACE_M,
                           halign=Gtk.Align.CENTER)
            b_files = Gtk.Button(label=_("Choose files…"), action_name="app.open-files")
            b_folder = Gtk.Button(label=_("Choose folder…"), action_name="app.open-folder")
            btns.append(b_files)
            btns.append(b_folder)
            if use_adw:
                # AdwStatusPage is the HIG widget for this; the "compact" style
                # keeps it from taking the whole window.
                self.dropzone = Adw.StatusPage(
                    icon_name="document-open-symbolic",
                    title=_("Drop .p7m files or folders here"),
                    description=_("The original document is extracted next to "
                                  "the signed file"),
                    child=btns, vexpand=False)
                self.dropzone.add_css_class("compact")
            else:
                self.dropzone = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                        spacing=SPACE_M)
                icon = Gtk.Image.new_from_icon_name("document-open-symbolic")
                icon.set_pixel_size(48)
                icon.set_margin_top(SIZE_DROP_AREA_PADDING)
                title = Gtk.Label(label=_("Drop .p7m files or folders here"))
                title.add_css_class("title-4")
                hint = Gtk.Label(label=_("The original document is extracted next to the signed file"))
                hint.add_css_class("dim-label")
                btns.set_margin_bottom(SIZE_DROP_AREA_PADDING)
                for w in (icon, title, hint, btns):
                    self.dropzone.append(w)
            self.dropzone.add_css_class("dropzone")
            if use_adw:
                set_margins(self.dropzone, top=20, bottom=0, start=16, end=16)
            else:
                set_margins(self.dropzone, top=4, bottom=4)
            content.append(self.dropzone)

            # --- results list ---------------------------------------------
            self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
            self.listbox.connect("row-activated", self._on_row_activated)
            placeholder = Gtk.Label(label=_("Extracted files will appear here"))
            placeholder.add_css_class("dim-label")
            scrolled = Gtk.ScrolledWindow(vexpand=True, child=self.listbox)
            scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            if use_adw:
                # The HIG card (boxed-list) hugs its rows, and sits inset in a
                # scrolled window wider than itself: the viewport clips at its
                # edges, so the card's shadow needs room around it. The card
                # still lines up with the drop zone at 16 px from the window.
                self.listbox.add_css_class("boxed-list")
                self.listbox.set_valign(Gtk.Align.START)
                set_margins(self.listbox, top=4, bottom=12, start=8, end=8)
                set_margins(scrolled, start=8, end=8)
                # No card while there is nothing to show: an empty white card
                # on the window background is what looks wrong.
                placeholder.set_vexpand(True)
                set_margins(placeholder, start=16, end=16)
                self.list_stack = Gtk.Stack(
                    vexpand=True, transition_type=Gtk.StackTransitionType.CROSSFADE)
                self.list_stack.add_named(placeholder, "empty")
                self.list_stack.add_named(scrolled, "list")
                content.append(self.list_stack)
            else:
                set_margins(placeholder, top=24, bottom=24)
                self.listbox.set_placeholder(placeholder)
                content.append(Gtk.Frame(child=scrolled))

            # --- bottom bar ------------------------------------------------
            bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=SPACE_M)
            if use_adw:
                set_margins(bottom, bottom=16, start=16, end=16)
            check = Gtk.CheckButton(label=_("Overwrite existing files"))
            check.connect("toggled", self.on_overwrite_toggled)
            self.summary = Gtk.Label(label="", hexpand=True, xalign=1.0)
            self.summary.add_css_class("dim-label")
            bottom.append(check)
            bottom.append(self.summary)
            content.append(bottom)

            # --- drag & drop ----------------------------------------------
            drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
            drop.connect("drop", self.on_drop)
            drop.connect("enter", self.on_drop_enter)
            # "motion" must keep returning COPY on every pointer move:
            # without it Windows gets DROPEFFECT_NONE mid-drag and hides
            # the drag cursor/icon while hovering the window.
            drop.connect("motion", self.on_drop_motion)
            drop.connect("leave", self.on_drop_leave)
            self.add_controller(drop)

            threading.Thread(target=self._worker, daemon=True).start()

        # --- public API used by the application ------------------------------
        def enqueue(self, paths):
            paths = [p for p in paths if p]
            if not paths:
                return
            self._pending += 1
            self.spinner.start()
            self.summary.set_label(_("Extracting…"))
            self._jobs.put(paths)

        def first_shown(self):
            """One-shot tasks after the window is on screen (Windows only:
            default-app prompt and the update check)."""
            if is_win:
                threading.Thread(target=updates.clean_downloads, args=(services.project(),), daemon=True).start()
                if self.settings.get_bool("ask_default_app") and not win_is_default():
                    ask_default_app(self)
                self._update_timer = 0
                self._automatic_update_check()
                # seen again: restored from the taskbar (GTK keeps a minimized
                # window mapped: only `suspended` changes)
                self.connect("notify::suspended", lambda *_args: self._came_back())
            return False  # one-shot GLib.idle_add

        def _came_back(self):
            """The window restored from the taskbar: a check, a moment later,
            if the last one is old enough. One waiting at a time: a window
            minimized and restored again and again makes one check at most."""
            if not self.is_suspended() and not self._update_timer:
                self._update_timer = GLib.timeout_add_seconds(UPDATE_RECHECK_DELAY_S,
                                                              self._automatic_update_check)

        def _automatic_update_check(self):
            """A check made by itself: at start and when the window comes
            back, at most every updates.CHECK_EVERY_HOURS (4). A newer
            version is a toast with its button, never a dialog."""
            self._update_timer = 0
            if not self.settings.get_bool("check_updates"):
                return False
            now = datetime.now()
            if updates.check_due(self.settings.get("last_update_check"), now):
                self.settings.set("last_update_check", updates.check_stamp(now))
                self.check_updates(manual=False)
            return False

        def show_banner(self, text, button_label=None, callback=None):
            self._banner_cb = callback
            if use_adw:
                # A toast: transient on its own, persistent when it carries an
                # action. AdwToast has no signal, hence the app action.
                toast = self._toast = Adw.Toast(title=text, use_markup=False)
                if button_label:
                    toast.set_button_label(button_label)
                    toast.set_action_name("app.banner-action")
                    toast.set_timeout(0)
                self.toasts.add_toast(toast)
                return
            self.banner_label.set_label(text)
            self.banner_button.set_label(button_label or "")
            self.banner_button.set_visible(bool(button_label))
            self.banner.set_reveal_child(True)

        def run_banner_action(self):
            if self._banner_cb:
                self._banner_cb()

        def hide_banner(self):
            if use_adw:
                if self._toast is not None:
                    self._toast.dismiss()
            else:
                self.banner.set_reveal_child(False)

        def _on_banner_button(self, _btn):
            self.banner.set_reveal_child(False)
            self.run_banner_action()

        def show_about(self):
            metadata = dict(
                version=__version__, website=f"https://github.com/{GITHUB_REPO}",
                comments=_("Extracts the original document from digitally signed files (.p7m, CAdES)."),
                license_type=Gtk.License.GPL_3_0, copyright="© 2026 Daniel Grasso",
            )
            from p7m_extractor.app import diagnostics
            s = self.settings
            prefs = diagnostics.Preferences(theme=s.get("color_scheme"), language=s.get("language"),
                                            check_updates=s.get_bool("check_updates"))
            paths = services.app_paths()
            toolkit = f"GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}"
            if use_adw:
                toolkit += (f", libadwaita {Adw.get_major_version()}.{Adw.get_minor_version()}"
                            f".{Adw.get_micro_version()}")
                dialog = about_widgets.about_dialog(
                    dict(metadata, application_name=APP_NAME, application_icon=APP_ID,
                         issue_url=f"https://github.com/{GITHUB_REPO}/issues",
                         developer_name="Daniel Grasso", developers=["Daniel Grasso"]),
                    prefs, paths, toolkit, run_in_thread, debug_filename=f"{APP_ID}-debug-info.txt",
                )
            else:
                if self._about is None:
                    self._about = Gtk.AboutDialog(
                        **metadata, program_name=APP_NAME, authors=["Daniel Grasso"], logo_icon_name=APP_ID,
                        hide_on_close=True, use_header_bar=False,
                    )
                    init_dialog(self._about)
                dialog = self._about
                report = diagnostics.summary(APP_NAME, __version__, prefs, paths, toolkit)
                dialog.set_system_information(report)
                run_in_thread(lambda: diagnostics.storage(paths),
                              lambda text, error: dialog.set_system_information(
                                  report + "\n" + (text if error is None else str(error))))
            present_dialog(dialog, self)

        def open_error_log(self):
            paths = services.app_paths()

            def _open(target):
                open_path(
                    target,
                    self,
                    lambda msg: self.show_banner(
                        _("Could not open {path}: {error}").format(path=target, error=msg)
                    ),
                )

            if use_adw:
                about_widgets.open_error_log(paths, _open, self.show_banner)
                return
            from p7m_extractor.app.errorlog import log_file
            path = log_file(paths.state)
            if path.is_file():
                _open(str(path))
            else:
                self.show_banner(_("No errors have been recorded."))

        def show_update(self):
            if self._update_cb:
                self._update_cb()

        def offer_update(self, version, show):
            self._update_cb = show
            if use_adw:
                self.update_strip.set_title(update_widgets.update_title(APP_NAME, version))
                self.update_strip.set_revealed(True)
            else:
                self.show_banner(_("Version {version} of {app} is available.").format(
                    version=version, app=APP_NAME), _("Update…"), show)

        def open_update(self, release):
            if self._update_dialog is not None:
                return
            if use_adw:
                dialog = SharedUpdateDialog(
                    release, project=services.project(), app_name=APP_NAME, app_icon=APP_ID,
                    layout=UpdateLayout(SIZE_UPDATE_WIDTH, SIZE_UPDATE_HEIGHT, SIZE_UPDATE_CONTENT,
                                        SPACE_L, SPACE_XL),
                    channel=updates.distribution_channel(), run_in_thread=run_in_thread,
                    can_install=lambda: self._pending == 0, launch=self.launch_update,
                )
                dialog.connect("closed", lambda *_args: setattr(self, "_update_dialog", None))
            else:
                dialog = PlainUpdateDialog(self, release)
                dialog.connect("close-request", lambda *_args: setattr(self, "_update_dialog", None) or False)
            self._update_dialog = dialog
            present_dialog(dialog, self)

        def launch_update(self, installer):
            command = updates.installer_command(installer, restart=True)
            subprocess.Popen([*command, f"/UPDATEPID={os.getpid()}"], close_fds=True)
            self.get_application().quit()

        # --- update check (Windows) -----------------------------------------
        def check_updates(self, manual):
            if manual:
                self.show_banner(_("Checking for updates…"))

            def work():
                try:
                    project = services.project()
                    rel = updates.latest_release(project)
                    if updates.is_newer(rel.version, __version__):
                        rel = updates.with_localized_notes(project, rel, i18n.language())
                except updates.UpdateError as e:
                    GLib.idle_add(self._update_result, None, str(e), manual)
                    return
                GLib.idle_add(self._update_result, rel, None, manual)
            threading.Thread(target=work, daemon=True).start()

        def _update_result(self, rel, err, manual):
            if err:
                if manual:
                    self.show_banner(_("Update check failed: {error}").format(error=err))
                return False
            if updates.is_newer(rel.version, __version__):
                def show():
                    self.present()
                    self.open_update(rel)

                if manual:
                    self.hide_banner()
                if use_adw:
                    update_widgets.announce_update(
                        APP_NAME, rel.version, requested=manual, active=self.is_active(),
                        banner=self.offer_update, show=show, notify=self.get_application().notify_update,
                    )
                else:
                    self.offer_update(rel.version, show)
                    if manual:
                        show()
                    elif not self.is_active():
                        self.get_application().notify_update(
                            _("Version {version} of {app} is available.").format(
                                version=rel.version, app=APP_NAME),
                            _("Click to see what is new and update."), tag="update", on_click=show,
                        )
            elif manual:
                self.show_banner(_("{app} {version} is up to date: no newer version.").format(
                    app=APP_NAME, version=__version__))
            return False

        # --- signal handlers ----------------------------------------------
        def _on_key_pressed(self, _ctl, keyval, _code, _state):
            # remember whether Alt is being pressed on its own
            self._alt_solo = keyval in (Gdk.KEY_Alt_L, Gdk.KEY_Alt_R)
            return False

        def _on_key_released(self, _ctl, keyval, _code, _state):
            if keyval in (Gdk.KEY_Alt_L, Gdk.KEY_Alt_R) and self._alt_solo:
                self._alt_solo = False
                if self.menu_btn.get_active():
                    self.menu_btn.popdown()
                else:
                    self.menu_btn.popup()

        def on_overwrite_toggled(self, check):
            self._overwrite = check.get_active()

        def _on_row_activated(self, _listbox, row):
            """Open the extracted document with its default application."""
            dest = getattr(row, "dest", None)
            if dest is None:
                return
            try:
                if is_win:
                    os.startfile(str(dest))  # noqa: S606 - opens the extracted document on user action
                elif has_filedialog:  # GTK >= 4.10
                    Gtk.FileLauncher.new(Gio.File.new_for_path(str(dest))).launch(
                        self, None, None)
                else:
                    Gio.AppInfo.launch_default_for_uri(dest.as_uri(), None)
            except (OSError, GLib.Error) as e:
                self.show_banner(_("Cannot open {name}: {error}").format(
                    name=dest.name, error=e))

        def on_drop_enter(self, _target, _x, _y):
            self.dropzone.add_css_class("hover")
            return Gdk.DragAction.COPY

        def on_drop_motion(self, _target, _x, _y):
            return Gdk.DragAction.COPY

        def on_drop_leave(self, _target):
            self.dropzone.remove_css_class("hover")

        def on_drop(self, _target, value, _x, _y):
            self.dropzone.remove_css_class("hover")
            self.enqueue([f.get_path() for f in value.get_files()])
            return True

        def on_pick_files(self):
            if has_filedialog:
                dlg = Gtk.FileDialog(title=_("Choose .p7m files"))
                f_p7m = Gtk.FileFilter()
                f_p7m.set_name(_("Signed files (*.p7m)"))
                f_p7m.add_pattern("*.p7m")
                f_p7m.add_pattern("*.P7M")
                f_all = Gtk.FileFilter()
                f_all.set_name(_("All files"))
                f_all.add_pattern("*")
                store = Gio.ListStore.new(Gtk.FileFilter)
                store.append(f_p7m)
                store.append(f_all)
                dlg.set_filters(store)
                dlg.set_default_filter(f_p7m)
                dlg.open_multiple(self, None, self._files_chosen)
            else:
                self._native = Gtk.FileChooserNative.new(
                    _("Choose .p7m files"), self, Gtk.FileChooserAction.OPEN,
                    _("Open"), _("Cancel"))
                self._native.set_select_multiple(True)
                self._native.connect("response", self._native_response)
                self._native.show()

        def on_pick_folder(self):
            if has_filedialog:
                dlg = Gtk.FileDialog(title=_("Choose a folder"))
                dlg.select_folder(self, None, self._folder_chosen)
            else:
                self._native = Gtk.FileChooserNative.new(
                    _("Choose a folder"), self,
                    Gtk.FileChooserAction.SELECT_FOLDER, _("Open"), _("Cancel"))
                self._native.connect("response", self._native_response)
                self._native.show()

        def _files_chosen(self, dlg, res):
            try:
                files = dlg.open_multiple_finish(res)
            except GLib.Error:
                return
            self.enqueue([files.get_item(i).get_path()
                          for i in range(files.get_n_items())])

        def _folder_chosen(self, dlg, res):
            try:
                folder = dlg.select_folder_finish(res)
            except GLib.Error:
                return
            if folder:
                self.enqueue([folder.get_path()])

        def _native_response(self, native, response):
            if response == Gtk.ResponseType.ACCEPT:
                files = native.get_files()
                self.enqueue([files.get_item(i).get_path()
                              for i in range(files.get_n_items())])
            self._native = None

        # --- smart-card signing -------------------------------------------
        def on_sign_file(self):
            if has_filedialog:
                dlg = Gtk.FileDialog(title=_("Choose files to sign"))
                dlg.open_multiple(self, None, self._sign_files_chosen)
            else:
                self._native = Gtk.FileChooserNative.new(
                    _("Choose files to sign"), self, Gtk.FileChooserAction.OPEN,
                    _("Open"), _("Cancel"))
                self._native.set_select_multiple(True)
                self._native.connect("response", self._sign_native_response)
                self._native.show()

        def _sign_files_chosen(self, dlg, res):
            try:
                files = dlg.open_multiple_finish(res)
            except GLib.Error:
                return
            paths = [
                files.get_item(i).get_path()
                for i in range(files.get_n_items())
                if files.get_item(i).get_path()
            ]
            paths = list(dict.fromkeys(host_paths(paths)))
            if paths:
                self._prompt_sign_pin(paths)

        def _sign_native_response(self, native, response):
            if response == Gtk.ResponseType.ACCEPT:
                files = native.get_files()
                paths = [
                    files.get_item(i).get_path()
                    for i in range(files.get_n_items())
                    if files.get_item(i).get_path()
                ]
                self._native = None
                paths = list(dict.fromkeys(host_paths(paths)))
                if paths:
                    self._prompt_sign_pin(paths)
            else:
                self._native = None

        def _prompt_sign_pin(self, input_paths):
            if len(input_paths) == 1:
                prompt_body = _("Sign “{name}” into a .p7m file").format(
                    name=Path(input_paths[0]).name
                )
            else:
                prompt_body = _("Sign {n} files into .p7m files").format(
                    n=len(input_paths)
                )

            pin_entry = Gtk.PasswordEntry(
                placeholder_text=_("Smart card PIN"),
                show_peek_icon=True,
            )
            if use_adw:
                dialog = Adw.AlertDialog(
                    heading=_("Enter Smart Card PIN"),
                    body=prompt_body,
                )
                dialog.add_response("cancel", _("Cancel"))
                dialog.add_response("sign", _("Sign"))
                dialog.set_response_appearance("sign", Adw.ResponseAppearance.SUGGESTED)
                dialog.set_default_response("sign")
                dialog.set_close_response("cancel")
                submitted = [False]

                def submit_adw(pin):
                    if submitted[0] or not pin:
                        return
                    submitted[0] = True
                    self._start_signing(input_paths, pin)

                def on_activate(_e):
                    pin = pin_entry.get_text()
                    dialog.close()
                    submit_adw(pin)

                pin_entry.connect("activate", on_activate)
                dialog.set_extra_child(pin_entry)

                def on_response(_dlg, response):
                    if response == "sign":
                        submit_adw(pin_entry.get_text())

                dialog.connect("response", on_response)
                dialog.present(self)
                pin_entry.grab_focus()
            else:
                win = Gtk.Window(transient_for=self, modal=True, resizable=False,
                                 title=_("Enter Smart Card PIN"), default_width=380)
                init_dialog(win)
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=SPACE_M)
                set_margins(box, 20)
                box.append(Gtk.Label(label=prompt_body, xalign=0.0, wrap=True))
                box.append(pin_entry)
                cancel = Gtk.Button(label=_("Cancel"))
                cancel.connect("clicked", lambda _b: win.close())
                ok = Gtk.Button(label=_("Sign"))
                ok.add_css_class("suggested-action")

                def submit(*_args):
                    pin = pin_entry.get_text()
                    win.close()
                    if pin:
                        self._start_signing(input_paths, pin)

                ok.connect("clicked", submit)
                pin_entry.connect("activate", submit)
                box.append(button_row(cancel, ok))
                win.set_child(box)
                win.present()
                pin_entry.grab_focus()

        def _start_signing(self, input_paths, pin):
            module_path = sign.resolve_module(self.settings)
            overwrite = self._overwrite
            paths = [Path(p) for p in input_paths]
            keys = [next(self._seq) for _p in paths]

            for key, src in zip(keys, paths, strict=True):
                row = ResultRow(src, self._reveal, checks_signature=False, on_preview=self._preview)
                self._rows[key] = row
                self.listbox.append(row)
            if use_adw and paths:
                self.list_stack.set_visible_child_name("list")

            self._pending += 1
            self.spinner.start()
            self.summary.set_label(_("Signing…"))

            def on_item_start(idx, _src):
                GLib.idle_add(self._row_call, keys[idx], "start", _("Signing…"))

            def on_item_done(idx, outcome):
                GLib.idle_add(self._sign_row_done, keys[idx], outcome.output_path, outcome.error)

            def work():
                return sign.sign_files(
                    paths,
                    pin,
                    module_path,
                    overwrite=overwrite,
                    on_item_start=on_item_start,
                    on_item_done=on_item_done,
                )

            def done(result, error):
                self._pending = max(0, self._pending - 1)
                if self._pending == 0:
                    self.spinner.stop()
                    self.summary.set_label("")

                if error is not None:
                    message = sign.format_error(error)
                    for key in keys:
                        self._sign_row_done(key, None, message)
                    self.show_banner(_("Signing failed: {error}").format(error=message))
                    return False

                signer_cn, outcomes = result
                ok_items = [o for o in outcomes if o.error is None and o.output_path is not None]
                skipped = sum(1 for o in outcomes if o.error == "exists")
                failed = sum(1 for o in outcomes if o.error not in (None, "exists"))

                if len(outcomes) == 1 and len(ok_items) == 1:
                    out = ok_items[0].output_path
                    self.show_banner(
                        _("Signed as {cn} → {name}").format(cn=signer_cn, name=out.name),
                        _("Open folder"),
                        lambda: self._reveal(out),
                    )
                elif ok_items:
                    first_out = ok_items[0].output_path
                    self.show_banner(
                        _("Signed {ok} of {total} files as {cn}").format(
                            ok=len(ok_items), total=len(outcomes), cn=signer_cn
                        ),
                        _("Open folder"),
                        lambda: self._reveal(first_out),
                    )
                elif skipped and not failed:
                    self.show_banner(
                        _("Signing skipped: the .p7m files already exist (enable Overwrite)")
                    )
                else:
                    self.show_banner(_("Signing failed for all selected files."))
                return False

            run_in_thread(work, done)

        def _sign_row_done(self, key, dest, err):
            row = self._rows.pop(key, None)
            if row is not None:
                row.finish_sign(dest, err)
            return False

        # --- worker thread ------------------------------------------------
        def _worker(self):
            while True:
                batch = self._jobs.get()
                files = iter_p7m(host_paths(batch))
                if not files:
                    GLib.idle_add(self._set_summary, _("No .p7m files found."))
                keys = [next(self._seq) for _f in files]
                for key, f in zip(keys, files, strict=True):  # every file shows up at once, queued
                    GLib.idle_add(self._row_add, key, f)
                for key, f in zip(keys, files, strict=True):
                    GLib.idle_add(self._row_call, key, "start")
                    try:
                        dest, layers = extract_file(f, self._overwrite,
                                                    self._progress_reporter(key))
                        GLib.idle_add(self._row_done, key, dest, layers, None)
                    except FileExistsError:
                        GLib.idle_add(self._row_done, key, None, 0, "exists")
                    except (BerError, OSError) as e:
                        GLib.idle_add(self._row_done, key, None, 0, str(e))
                if self._checks_signatures():
                    # after the extractions, which never wait for the network
                    lists = config_dir() / "trusted-lists"
                    for key, f in zip(keys, files, strict=True):
                        GLib.idle_add(self._row_listed, key, "verifying")
                        try:
                            layers = verify.verify_file(f, online=True, lists_folder=lists)
                        except Exception:       # no .p7m, unreadable: the extraction said so already
                            layers = []
                        GLib.idle_add(self._row_listed, key, "signed", layers, self._signatures)
                GLib.idle_add(self._batch_done)

        def _progress_reporter(self, key):
            """progress(fraction) callback for extract_file, throttled so the
            main loop is not flooded on fast disks."""
            last = [-1.0, 0.0]  # fraction, monotonic time

            def report(fraction):
                now = time.monotonic()
                if fraction - last[0] >= 0.02 and now - last[1] >= 0.05:
                    last[0], last[1] = fraction, now
                    GLib.idle_add(self._row_call, key, "progress", fraction)
            return report

        # --- UI updates (main thread) -------------------------------------
        def _batch_done(self):
            self._pending = max(0, self._pending - 1)
            if self._pending == 0:
                self.spinner.stop()
                if any(self._counts):
                    self._set_counts()
            return False

        def _row_add(self, key, src):
            row = ResultRow(src, self._reveal, checks_signature=self._checks_signatures(),
                            on_preview=self._preview)
            self._rows[key] = row
            self.listbox.append(row)
            if use_adw:  # first row: swap the empty state for the card
                self.list_stack.set_visible_child_name("list")
            return False  # one-shot GLib.idle_add

        def _row_call(self, key, method, *args):
            row = self._rows.get(key)
            if row is not None:
                getattr(row, method)(*args)
            return False

        def _row_done(self, key, dest, layers, err):
            row = self._rows.pop(key, None)
            if row is not None:
                self._listed[key] = row
                self._counts[row.finish(dest, layers, err)] += 1
                self._set_counts()
            return False

        def _checks_signatures(self):
            return verify.available() and self.settings.get_bool("verify_signatures")

        def _row_listed(self, key, method, *args):
            row = self._listed.get(key)
            if row is not None:
                getattr(row, method)(*args)
                if method == "signed":
                    self._listed.pop(key, None)
            return False

        def _signatures(self, row):
            """The details of a file's signatures, in an inner window as the others are."""
            SignaturesDialog(self, row).open()

        def _set_counts(self):
            ok, skip, errn = self._counts
            self._set_summary(_("{ok} extracted · {skipped} skipped · {errors} errors").format(
                ok=ok, skipped=skip, errors=errn))

        def _set_summary(self, text):
            self.summary.set_label(text)
            return False

        def _preview(self, path):
            """Open the built-in Poppler PDF previewer for `path`."""
            try:
                pdf_preview.open_preview(
                    self,
                    Path(path),
                    lambda p: open_path(
                        p,
                        self,
                        lambda msg: self.show_banner(
                            _("Could not open {path}: {error}").format(path=p, error=msg)
                        ),
                    ),
                )
            except Exception as err:
                self.show_banner(
                    _("Could not preview {name}: {error}").format(name=Path(path).name, error=err)
                )

        def _reveal(self, dest):
            """Show the extracted file in the platform file manager.

            Gio.AppInfo.launch_default_for_uri silently fails for file://
            URIs on Windows, hence the per-platform paths.
            """
            if is_win:
                # Explorer wants exactly  /select,"<path>" : passing a list
                # lets Popen quote the whole switch, which Explorer ignores
                # (it then opens Documents). Drive letters are kept as they
                # are (no resolve()), so mapped network drives stay mapped.
                try:
                    subprocess.Popen(f'explorer /select,"{dest}"')
                except OSError:
                    os.startfile(dest.parent)  # noqa: S606 - opens the containing folder on user action
            elif has_filedialog:  # GTK >= 4.10
                launcher = Gtk.FileLauncher.new(
                    Gio.File.new_for_path(str(dest)))
                launcher.open_containing_folder(self, None, None)
            else:
                Gio.AppInfo.launch_default_for_uri(
                    dest.parent.as_uri(), None)

    # The switch to the system title bar, in either kind of preferences
    TITLE_BAR_HINT = _("Needed to snap the window to the screen edges "
                       "(takes effect at the next start)")

    # --- File Explorer actions (Windows): what each one tells the user -------

    def handler_text():
        try:
            if win_is_default():
                return _("Currently: {app}").format(app=APP_NAME)
            handler = win_current_handler()
        except OSError:
            handler = None
        if handler:
            return _("Currently: {app}").format(app=handler)
        return _("Currently: no app")

    def make_default():
        try:
            outcome = win_make_default()
        except OSError as e:
            return _("Could not set the default: {error}").format(error=e)
        if outcome == "done":
            return _("{app} is now the default app for .p7m files.").format(app=APP_NAME)
        return _("In the Settings page that just opened, choose {app} for .p7m.").format(
            app=APP_NAME)

    def register():
        try:
            win_register()
            return _("File Explorer integration registered.")
        except OSError as e:
            return _("Registration failed: {error}").format(error=e)

    def unregister():
        try:
            win_unregister()
            return _("File Explorer entries removed for the current user.")
        except OSError as e:
            return _("Removal failed: {error}").format(error=e)

    # --- "open .p7m with this app?" prompt (Windows) ------------------------

    def ask_default_app(parent):
        if not use_adw:
            DefaultAppDialog(parent).present()
            return
        dialog = Adw.AlertDialog(
            heading=_("Open .p7m files with {app}?").format(app=APP_NAME),
            body=_("Double-clicking a signed file extracts the original "
                   "document right away, next to the original. You can "
                   "change your mind at any time in Windows Settings."))
        dont_ask = Gtk.CheckButton(label=_("Don't ask again"), halign=Gtk.Align.CENTER)
        dialog.set_extra_child(dont_ask)
        dialog.add_response("later", _("Not now"))
        dialog.add_response("default", _("Set as default"))
        dialog.set_response_appearance("default", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("default")
        dialog.set_close_response("later")

        def on_response(_dialog, response):
            if dont_ask.get_active():
                settings.set("ask_default_app", False)
            if response == "default":
                parent.show_banner(make_default())
        dialog.connect("response", on_response)
        dialog.present(parent)

    class DefaultAppDialog(Gtk.Window):
        def __init__(self, parent):
            super().__init__(transient_for=parent, modal=True, resizable=False,
                             title=_("Default app"), default_width=440)
            init_dialog(self)
            self._parent = parent
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=SPACE_L)
            set_margins(box, 24)
            icon = Gtk.Image.new_from_icon_name(APP_ID)
            icon.set_pixel_size(64)
            heading = Gtk.Label(label=_("Open .p7m files with {app}?").format(app=APP_NAME),
                                wrap=True, justify=Gtk.Justification.CENTER)
            heading.add_css_class("title-2")
            body = Gtk.Label(
                label=_("Double-clicking a signed file extracts the original "
                        "document right away, next to the original. You can "
                        "change your mind at any time in Windows Settings."),
                wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=48)
            body.add_css_class("dim-label")
            self.dont_ask = Gtk.CheckButton(label=_("Don't ask again"),
                                            halign=Gtk.Align.CENTER)
            later = Gtk.Button(label=_("Not now"))
            later.connect("clicked", lambda _b: self._finish(False))
            yes = Gtk.Button(label=_("Set as default"))
            yes.add_css_class("suggested-action")
            yes.connect("clicked", lambda _b: self._finish(True))
            for w in (icon, heading, body, self.dont_ask, button_row(later, yes)):
                box.append(w)
            self.set_child(box)
            self.set_default_widget(yes)

        def _finish(self, accepted):
            if self.dont_ask.get_active():
                self._parent.settings.set("ask_default_app", False)
            self.close()
            if accepted:
                self._parent.show_banner(make_default())

    # --- update dialog (Windows) --------------------------------------------

    class SignaturesDialog(Adw.Dialog if use_adw else Gtk.Window):
        """Who signed a file and how each signature stands (gui/signatures.py)."""

        def __init__(self, parent, row):
            age = verify.lists_age(config_dir() / "trusted-lists")
            days = age.days if age is not None else None
            if use_adw:
                super().__init__(title=_("Signatures"), content_width=600, content_height=640)
                view = Adw.ToolbarView()
                view.add_top_bar(Adw.HeaderBar())
                view.set_content(signatures.content(row.layers, row.document_name(), days))
                self.set_child(view)
            else:
                super().__init__(transient_for=parent, modal=True, title=_("Signatures"),
                                 default_width=600, default_height=640)
                init_dialog(self)
                self.set_child(signatures.plain(row.layers, row.document_name(), days))
            self._parent = parent

        def open(self):
            present_dialog(self, self._parent)

    class PlainUpdateDialog(Gtk.Window):
        def __init__(self, parent, rel):
            super().__init__(transient_for=parent, modal=True, resizable=True,
                             title=_("Update available"),
                             default_width=SIZE_UPDATE_WIDTH, default_height=SIZE_UPDATE_HEIGHT)
            init_dialog(self)
            self.connect("close-request", self._on_close)
            self._parent = parent
            self._rel = rel
            self._cancel = threading.Event()

            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=SPACE_L)
            set_margins(box, 24)
            heading = Gtk.Label(label=_("{app} {version} is available").format(
                app=APP_NAME, version=rel.version), xalign=0.0, wrap=True)
            heading.add_css_class("title-2")
            sub = Gtk.Label(label=_("You are using version {version}.").format(
                version=__version__), xalign=0.0)
            sub.add_css_class("dim-label")
            box.append(heading)
            box.append(sub)
            notes = rel.notes.strip()
            if rel.notes_in_english:
                box.append(Gtk.Label(label=_("Release notes in English"), xalign=0.0, wrap=True))
            if notes:
                lbl = Gtk.Label(label=notes, xalign=0.0, yalign=0.0,
                                wrap=True, selectable=True, max_width_chars=56)
                set_margins(lbl, 8)
                sc = Gtk.ScrolledWindow(child=lbl, min_content_height=120,
                                        max_content_height=240,
                                        propagate_natural_height=True)
                sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
                box.append(Gtk.Frame(child=sc))
            self.progress = Gtk.ProgressBar(show_text=True, visible=False)
            self.status = Gtk.Label(xalign=0.0, wrap=True)
            self.status.add_css_class("dim-label")
            box.append(self.progress)
            box.append(self.status)

            later = Gtk.Button(label=_("Later"))
            later.connect("clicked", lambda _b: self.close())
            # the installed build updates itself; the portable one and a run
            # from the sources open the release's page
            self._project = services.project()
            self.asset = updates.installer_of(self._project, rel) if updates.installed_build() else None
            if self.asset:
                self.action = Gtk.Button(label=_("Download and install"))
                self.action.connect("clicked", self._download)
                self.status.set_label(_("The installation replaces the current "
                                        "version; the app closes and opens again."))
            else:
                self.action = Gtk.Button(label=_("Open the download page"))
                self.action.connect("clicked", self._open_page)
            self.action.add_css_class("suggested-action")
            box.append(button_row(later, self.action))
            self.set_child(box)
            self.set_default_widget(self.action)
            # the notes are selectable: the dialog would open with them
            # focused and all their text selected
            self.set_focus(self.action)

        def _on_close(self, _win):
            self._cancel.set()
            return False

        def _open_page(self, _btn):
            open_uri(self._rel.url, self.get_root())     # a window, also from an AdwDialog
            self.close()

        def _download(self, _btn):
            if self._parent._pending:
                return self._on_error(_("Finish the current work before installing the update."))
            self.action.set_sensitive(False)
            self.progress.set_visible(True)
            self.progress.set_fraction(0)
            self.status.set_label(_("Downloading…"))

            def progress(done, total):
                GLib.idle_add(self._on_progress, done, total)

            def work():
                try:
                    dest = updates.download_folder(self._project) / self.asset.name
                    updates.download(self._project, self.asset, dest, progress, self._cancel)
                except Exception as e:  # whatever it is, said: never stuck on "Downloading…"
                    GLib.idle_add(self._on_error, str(e))
                    return
                GLib.idle_add(self._on_downloaded, dest)
            threading.Thread(target=work, daemon=True).start()

        def _on_progress(self, done, total):
            if total:
                self.progress.set_fraction(min(done / total, 1.0))
                self.progress.set_text(f"{done / 1e6:.1f} / {total / 1e6:.1f} MB")
            else:
                self.progress.pulse()
            return False

        def _on_error(self, msg):
            self.progress.set_visible(False)
            self.status.set_label(_("Download failed: {error}").format(error=msg))
            self.action.set_sensitive(True)
            return False

        def _on_downloaded(self, dest):
            if self._cancel.is_set():
                return False
            if self._parent._pending:
                return self._on_error(_("Finish the current work before installing the update."))
            self.status.set_label(_("Starting the installer…"))
            try:
                self._parent.launch_update(dest)
            except OSError as error:
                self._on_error(str(error))
            return False

    # --- preferences --------------------------------------------------------

    class PreferencesWindow(Gtk.Window):
        def __init__(self, parent):
            width, height = sizing.preference_size(600, 640, *available_size(parent))
            super().__init__(transient_for=parent, modal=True, resizable=True,
                             title=_("Preferences"), default_width=width, default_height=height)
            init_dialog(self)
            self._parent = parent
            self.handler_label = None
            self._schemes = (("auto", _("Automatic (follow the system)")),
                             ("light", _("Light")), ("dark", _("Dark")))
            self._languages = (("auto", _("Automatic (system language)")),
                               ("it", "Italiano"), ("en", "English"))
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=SPACE_M)
            set_margins(box, 24)

            box.append(self._section(_("Appearance")))
            look = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            look.append(self._row(
                _("Theme"), _("“Automatic” follows the system settings"),
                self._dropdown(self._schemes, "color_scheme", self._on_scheme)))
            look.append(self._row(
                _("Language"), _("Takes effect at the next start"),
                self._dropdown(self._languages, "language", self._on_language)))
            if is_win:
                look.append(self._row(
                    _("Windows title bar"), TITLE_BAR_HINT, self._switch("system_title_bar")))
            box.append(Gtk.Frame(child=look))

            if is_win:
                box.append(self._section(_("General")))
                general = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
                general.append(self._row(
                    _("Ask to become the default app at start-up"),
                    _("Only until {app} already opens .p7m files").format(app=APP_NAME),
                    self._switch("ask_default_app")))
                box.append(Gtk.Frame(child=general))

                box.append(self._section(_("Updates")))
                update_rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
                update_rows.append(self._row(
                    _("Check for updates automatically"),
                    _("Every 4 hours at most, from the project's GitHub Releases"),
                    self._switch("check_updates")))
                check = Gtk.Button(label=_("Check for Updates…"))
                check.connect("clicked", lambda *_args: (self.close(), parent.check_updates(manual=True)))
                update_rows.append(self._row(_("Updates"), "", check))
                box.append(Gtk.Frame(child=update_rows))

            if verify.available():
                box.append(self._section(_("Signatures")))
                signing = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
                signing.append(self._row(
                    _("Verify the signatures"),
                    _("Asks the European trusted lists and the certifier; no document leaves the computer"),
                    self._switch("verify_signatures")))
                box.append(Gtk.Frame(child=signing))

                if sign.available():
                    box.append(self._section(_("Smart Card")))
                    card = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
                    entry = Gtk.Entry(text=settings.get("pkcs11_module"), valign=Gtk.Align.CENTER)
                    entry.set_placeholder_text(sign.resolve_module(settings) or _("Path to .so driver"))
                    entry.connect("changed", lambda e: settings.set("pkcs11_module", e.get_text().strip()))
                    card.append(self._row(
                        _("PKCS#11 library path (.so)"),
                        _("Leave empty to use the bundled driver"),
                        entry))
                    box.append(Gtk.Frame(child=card))

                box.append(self._section(_("File Explorer")))
                shell = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
                set_btn = Gtk.Button(label=_("Set…"), valign=Gtk.Align.CENTER)
                set_btn.connect("clicked", self._on_set_default)
                row, self.handler_label = self._row(
                    _("Default app for .p7m files"), handler_text(), set_btn,
                    return_subtitle=True)
                shell.append(row)
                reg = Gtk.Box(spacing=SPACE_S, valign=Gtk.Align.CENTER)
                b_reg = Gtk.Button(label=_("Register"))
                b_reg.connect("clicked", self._on_register)
                b_unreg = Gtk.Button(label=_("Remove"))
                b_unreg.connect("clicked", self._on_unregister)
                reg.append(b_reg)
                reg.append(b_unreg)
                shell.append(self._row(
                    _("Context menu and “Open with”"),
                    _("“Extract content” entry on .p7m files and presence in the "
                      "app list (current user)"), reg))
                box.append(Gtk.Frame(child=shell))
            self.set_child(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER))

        @staticmethod
        def _dropdown(options, key, callback):
            keys = [k for k, _label in options]
            drop = Gtk.DropDown.new_from_strings([label for _k, label in options])
            drop.set_valign(Gtk.Align.CENTER)
            current = settings.get(key)
            drop.set_selected(keys.index(current) if current in keys else 0)
            drop.connect("notify::selected", callback)
            return drop

        def _on_scheme(self, drop, _pspec):
            settings.set("color_scheme", self._schemes[drop.get_selected()][0])
            theme.apply()

        def _on_language(self, drop, _pspec):
            settings.set("language", self._languages[drop.get_selected()][0])
            self._parent.show_banner(_("The new language will be used at the next start."))

        @staticmethod
        def _section(text):
            lbl = Gtk.Label(label=text, xalign=0.0)
            lbl.add_css_class("heading")
            lbl.set_margin_top(SPACE_M)
            return lbl

        @staticmethod
        def _switch(key):
            sw = Gtk.Switch(active=settings.get_bool(key), valign=Gtk.Align.CENTER)
            sw.connect("state-set",
                       lambda _s, state: (settings.set(key, bool(state)), False)[1])
            return sw

        @staticmethod
        def _row(title, subtitle, widget, return_subtitle=False):
            row = Gtk.ListBoxRow(activatable=False)
            hbox = Gtk.Box(spacing=SPACE_L)
            set_margins(hbox, top=8, bottom=8, start=12, end=12)
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True,
                            valign=Gtk.Align.CENTER)
            t = Gtk.Label(label=title, xalign=0.0, wrap=True)
            st = Gtk.Label(label=subtitle, xalign=0.0, wrap=True)
            st.add_css_class("dim-label")
            st.add_css_class("caption")
            texts.append(t)
            texts.append(st)
            hbox.append(texts)
            hbox.append(widget)
            row.set_child(hbox)
            return (row, st) if return_subtitle else row

        def _refresh(self, message=None):
            self.handler_label.set_label(handler_text())
            if message:
                self._parent.show_banner(message)

        def _on_set_default(self, _btn):
            self._refresh(make_default())

        def _on_register(self, _btn):
            self._refresh(register())

        def _on_unregister(self, _btn):
            self._refresh(unregister())

    def adw_preferences(parent):
        """Preferences as an AdwPreferencesDialog: HIG boxed list, combo rows.
        The plain-GTK PreferencesWindow above serves the windows without
        libadwaita."""
        dialog = Adw.PreferencesDialog(title=_("Preferences"))
        schemes = (("auto", _("Automatic (follow the system)")),
                   ("light", _("Light")), ("dark", _("Dark")))
        languages = (("auto", _("Automatic (system language)")),
                     ("it", "Italiano"), ("en", "English"))

        def on_scheme(value):
            settings.set("color_scheme", value)
            theme.apply()

        def tell(message):      # over the dialog, where the user is looking
            dialog.add_toast(Adw.Toast(title=message, use_markup=False))

        def on_language(value):
            settings.set("language", value)
            tell(_("The new language will be used at the next start."))

        def combo(title, subtitle, options, key, callback):
            keys = [k for k, _label in options]
            row = Adw.ComboRow(
                title=title, subtitle=subtitle, use_markup=False,
                model=Gtk.StringList.new([label for _k, label in options]))
            current = settings.get(key)
            row.set_selected(keys.index(current) if current in keys else 0)
            row.connect("notify::selected",
                        lambda r, _p: callback(keys[r.get_selected()]))
            return row

        def switch(title, subtitle, key):
            row = Adw.SwitchRow(title=title, subtitle=subtitle, use_markup=False,
                                active=settings.get_bool(key))
            row.connect("notify::active", lambda r, _p: settings.set(key, r.get_active()))
            return row

        def action_row(title, subtitle, *buttons):
            row = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)
            for label, callback in buttons:
                button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
                button.connect("clicked", lambda _b, c=callback: c(row))
                row.add_suffix(button)
            return row

        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(title=_("Appearance"))
        group.add(combo(_("Theme"), _("“Automatic” follows the system settings"),
                        schemes, "color_scheme", on_scheme))
        group.add(combo(_("Language"), _("Takes effect at the next start"),
                        languages, "language", on_language))
        if is_win:
            group.add(switch(_("Windows title bar"), TITLE_BAR_HINT, "system_title_bar"))
        page.add(group)

        if verify.available():
            group = Adw.PreferencesGroup(title=_("Signatures"))
            group.add(switch(_("Verify the signatures"),
                             _("Asks the European trusted lists and the certifier; no document leaves the computer"),
                             "verify_signatures"))
            page.add(group)

        if sign.available():
            group = Adw.PreferencesGroup(
                title=_("Smart Card"),
                description=_("Leave empty to use the bundled driver"),
            )
            entry = Adw.EntryRow(title=_("PKCS#11 library path (.so)"))
            entry.set_text(settings.get("pkcs11_module"))

            active_row = Adw.ActionRow(
                title=_("Active library"),
                subtitle=sign.resolve_module(settings) or _("Not configured"),
                use_markup=False,
            )

            def on_path_changed(row):
                settings.set("pkcs11_module", row.get_text().strip())
                active_row.set_subtitle(sign.resolve_module(settings) or _("Not configured"))

            entry.connect("changed", on_path_changed)

            if has_filedialog:
                browse = Gtk.Button(
                    icon_name="document-open-symbolic",
                    valign=Gtk.Align.CENTER,
                    tooltip_text=_("Browse for PKCS#11 library…"),
                )
                browse.add_css_class("flat")

                def on_browse(_btn):
                    dlg = Gtk.FileDialog(title=_("Select PKCS#11 library (.so)"))
                    f_so = Gtk.FileFilter()
                    f_so.set_name(_("Shared libraries (*.so)"))
                    f_so.add_pattern("*.so*")
                    store = Gio.ListStore.new(Gtk.FileFilter)
                    store.append(f_so)
                    dlg.set_filters(store)

                    def chosen(d, res):
                        try:
                            f = d.open_finish(res)
                        except GLib.Error:
                            return
                        if f and f.get_path():
                            entry.set_text(f.get_path())

                    dlg.open(parent, None, chosen)

                browse.connect("clicked", on_browse)
                entry.add_suffix(browse)

            group.add(entry)
            group.add(active_row)
            page.add(group)

        if is_win:
            group = Adw.PreferencesGroup(title=_("General"))
            group.add(switch(_("Ask to become the default app at start-up"),
                             _("Only until {app} already opens .p7m files").format(app=APP_NAME),
                             "ask_default_app"))
            page.add(group)

            def check_updates():
                dialog.close()
                parent.check_updates(manual=True)

            group = update_widgets.update_preferences(
                updates.distribution_channel(), settings.get_bool("check_updates"),
                lambda enabled: settings.set("check_updates", enabled), check_updates,
            )
            if group is not None:
                page.add(group)

            def then_refresh(action):
                def run(row):
                    tell(action())
                    default_row.set_subtitle(handler_text())
                return run

            group = Adw.PreferencesGroup(title=_("File Explorer"))
            default_row = action_row(_("Default app for .p7m files"), handler_text(),
                                     (_("Set…"), then_refresh(make_default)))
            group.add(default_row)
            group.add(action_row(
                _("Context menu and “Open with”"),
                _("“Extract content” entry on .p7m files and presence in the "
                  "app list (current user)"),
                (_("Register"), then_refresh(register)),
                (_("Remove"), then_refresh(unregister))))
            page.add(group)

        dialog.add(page)
        if is_win:
            fit_preferences(dialog, parent, available_size)
        present_dialog(dialog, parent)

    # --- application --------------------------------------------------------

    AppBase = Adw.Application if use_adw else Gtk.Application

    class App(AppBase):
        """Single-instance application: a second launch (double-click on a
        .p7m, context-menu entry, several files selected at once) forwards its
        command line to the running window instead of opening another one."""

        def __init__(self):
            super().__init__(application_id=APP_ID,
                             flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
            self.settings = settings
            self.window = None
            self._update_toasts = None

        def notify_update(self, title, body, *, tag, on_click):
            from p7m_extractor.app import log, wintoast
            try:
                if self._update_toasts is None:
                    icon = f"{sys.executable},0" if getattr(sys, "frozen", False) else ""
                    wintoast.register_app(APP_ID, APP_NAME, icon)
                    self._update_toasts = wintoast.Toasts(APP_ID, SLUG)
                self._update_toasts.show(title, body, tag, lambda: GLib.idle_add(on_click))
            except (OSError, wintoast.WinRTError) as error:
                log.complain("showing an update notification", error)

        def do_startup(self):
            nonlocal theme
            AppBase.do_startup(self)
            if is_win:
                larger_system_font()
            _mark("startup")
            display = Gdk.Display.get_default()
            bundle = getattr(sys, "_MEIPASS", None)
            if bundle:  # icons shipped inside the PyInstaller bundle
                Gtk.IconTheme.get_for_display(display).add_search_path(
                    os.path.join(bundle, "share", "icons"))
            else:  # source checkout: data/icons at its root (no-op when installed)
                icons = PACKAGE_DIR.parent.parent / "data" / "icons"
                if icons.is_dir():
                    Gtk.IconTheme.get_for_display(display).add_search_path(str(icons))
            Gtk.Window.set_default_icon_name(APP_ID)

            style = Gtk.CssProvider()
            style.load_from_path(str(Path(__file__).with_name("style.css")))
            Gtk.StyleContext.add_provider_for_display(
                display, style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            css = Gtk.CssProvider()
            css_data = _CSS_ADW if use_adw else _CSS
            try:  # GTK >= 4.12
                css.load_from_string(css_data.decode())
            except AttributeError:  # older GTK 4, PyGObject signature varies
                try:
                    css.load_from_data(css_data)
                except TypeError:
                    css.load_from_data(css_data, len(css_data))
            Gtk.StyleContext.add_provider_for_display(
                display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            theme = ThemeManager()
            if is_win and use_adw:
                windows = Gtk.Window.get_toplevels()

                def watch_secondaries(model, first, _removed, count):
                    for index in range(first, first + count):
                        window = model.get_item(index)
                        window.connect("map", lambda *_args: theme._title_bars(False))
                        watch_dialog(window, Adw, hwnd_of)

                windows.connect("items-changed", watch_secondaries)

            self._action("quit", lambda _a, _p: self.quit(), ["<Control>q"])
            self._action("about", lambda _a, _p: self._win().show_about())
            self._action("error-log", lambda _a, _p: self._win().open_error_log())
            self._action("open-files", lambda _a, _p: self._win().on_pick_files(),
                         ["<Control>o"])
            self._action("open-folder", lambda _a, _p: self._win().on_pick_folder(),
                         ["<Control><Shift>o"])
            if sign.available():
                self._action("sign-file", lambda _a, _p: self._win().on_sign_file(),
                             ["<Control>s"])
            self._action("preferences", lambda _a, _p: (
                adw_preferences(self._win()) if use_adw
                else PreferencesWindow(self._win()).present()),
                ["<Control>comma"])
            self._action("banner-action",
                         lambda _a, _p: self._win().run_banner_action())
            if is_win:
                self._action("check-updates",
                             lambda _a, _p: self._win().check_updates(manual=True))

        def _action(self, name, callback, accels=()):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            if accels:
                self.set_accels_for_action(f"app.{name}", list(accels))

        def _win(self):
            if self.window is None:
                self.window = Window(self)
            return self.window

        def do_activate(self):
            self._show(())

        def do_open(self, files, _n_files, _hint):  # D-Bus activation
            self._show([f.get_path() for f in files])

        def do_command_line(self, cmdline):
            # Runs in the primary instance, also for command lines forwarded
            # by later launches (their cwd may differ from ours).
            _mark("command-line")
            args = list(cmdline.get_arguments())[1:]
            try:
                ns, _unknown = build_parser().parse_known_args(args)
            except SystemExit:
                return 1
            cwd = cmdline.get_cwd() or os.getcwd()
            self._show([os.path.normpath(os.path.join(cwd, p)) for p in ns.paths])
            return 0

        def _show(self, paths):
            first = self.window is None
            win = self._win()
            win.present()
            if is_win and not first:  # files handed over by a later launch
                win_bring_to_front(APP_NAME)
            if paths:
                win.enqueue(list(paths))
            if first:
                GLib.idle_add(win.first_shown)

    if is_win:
        win_allow_foreground()
    return App().run(argv)
