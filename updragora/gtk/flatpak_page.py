"""Flatpak (Flathub) page.

Two modes:
- Basic: searchable table with checkboxes, visually matching the
  Install / Remove tabs (rpmdrake style).
- Advanced: graphical store - a grid of application cards with icons,
  and a dedicated application page with description, logo and
  screenshots, in the spirit of GNOME Software / KDE Discover.
"""

import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from updragora.core import flatpak
from updragora.core.i18n import _

MAX_CARDS = 120   # cards shown at once in the advanced grid


class FlatpakItem(GObject.Object):
    __gtype_name__ = "UPDragoraFlatpakItem"

    selected = GObject.Property(type=bool, default=False)

    def __init__(self, app):
        super().__init__()
        self.app = app


def _app_icon_widget(app, size):
    """Gtk.Image for an app: cached icon file or generic fallback."""
    image = Gtk.Image(pixel_size=size)
    if app.icon_path:
        image.set_from_file(app.icon_path)
    else:
        image.set_from_icon_name("application-x-executable-symbolic")
    return image


def _load_remote_icon_async(app, image, size):
    """If the app only has a remote icon URL, fetch it in the background."""
    if app.icon_path or not app.icon_url:
        return

    def worker():
        path = flatpak.fetch_media(app.icon_url)
        if path:
            app.icon_path = path
            GLib.idle_add(image.set_from_file, path)

    threading.Thread(target=worker, daemon=True).start()


# ---------------------------------------------------------------------------
# Transaction dialog
# ---------------------------------------------------------------------------

class FlatpakTransactionDialog(Adw.Window):
    def __init__(self, parent, title, argv, on_done=None):
        super().__init__(transient_for=parent, modal=True,
                         default_width=560, default_height=380,
                         title=title)
        self.on_done = on_done
        self._success = None

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False,
                               show_start_title_buttons=False)
        toolbar.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      margin_top=12, margin_bottom=12,
                      margin_start=12, margin_end=12)

        self.status_label = Gtk.Label(label=_("Starting…"), xalign=0,
                                      ellipsize=Pango.EllipsizeMode.END)
        box.append(self.status_label)

        self.progress = Gtk.ProgressBar()
        self.progress.pulse()
        box.append(self.progress)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.add_css_class("card")
        self.textview = Gtk.TextView(editable=False, cursor_visible=False,
                                     monospace=True,
                                     wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                     left_margin=8, right_margin=8,
                                     top_margin=8, bottom_margin=8)
        scroll.set_child(self.textview)
        box.append(scroll)

        self.close_button = Gtk.Button(label=_("Close"), sensitive=False,
                                       halign=Gtk.Align.END)
        self.close_button.connect("clicked", self._on_close)
        box.append(self.close_button)

        toolbar.set_content(box)
        self.set_content(toolbar)

        self._pulse_id = GLib.timeout_add(120, self._pulse)
        self.runner = flatpak.FlatpakRunner(
            argv,
            on_line=lambda t: GLib.idle_add(self._on_line, t),
            on_finished=lambda ok, log: GLib.idle_add(self._on_finished, ok),
        )
        self.runner.start()
        self.connect("close-request", self._on_close_request)

    def _pulse(self):
        self.progress.pulse()
        return True

    def _on_line(self, text):
        self.status_label.set_text(text)
        buf = self.textview.get_buffer()
        buf.insert(buf.get_end_iter(), text + "\n")
        return False

    def _on_finished(self, success):
        self._success = success
        if self._pulse_id:
            GLib.source_remove(self._pulse_id)
            self._pulse_id = None
        self.progress.set_fraction(1.0)
        self.status_label.set_text(
            _("Transaction completed successfully") if success
            else _("Transaction failed"))
        if success:
            self.progress.add_css_class("success")
        else:
            self.progress.add_css_class("error")
        self.close_button.set_sensitive(True)
        return False

    def _on_close_request(self, *args):
        if self._success is None:
            self.runner.cancel()
        return False

    def _on_close(self, *args):
        self.close()
        if self.on_done and self._success is not None:
            self.on_done(self._success)


# ---------------------------------------------------------------------------
# Basic view - table with checkboxes
# ---------------------------------------------------------------------------

class FlatpakBasicView(Gtk.Box):
    def __init__(self, page):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.page = page
        self._all_items = []

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.search_entry = Gtk.SearchEntry(
            hexpand=True, placeholder_text=_("Search applications…"))
        self.search_entry.connect("search-changed",
                                  lambda *a: self.filter.changed(
                                      Gtk.FilterChange.DIFFERENT))
        top.append(self.search_entry)
        self.only_installed_btn = Gtk.ToggleButton(
            icon_name="object-select-symbolic",
            tooltip_text=_("Show only installed applications"))
        self.only_installed_btn.connect(
            "toggled", lambda *a: self.filter.changed(
                Gtk.FilterChange.DIFFERENT))
        top.append(self.only_installed_btn)
        self.append(top)

        self.store = Gio.ListStore(item_type=FlatpakItem)
        self.filter = Gtk.CustomFilter.new(self._filter_func, None)
        self.filter_model = Gtk.FilterListModel(model=self.store,
                                                filter=self.filter)
        selection = Gtk.NoSelection(model=self.filter_model)
        self.column_view = Gtk.ColumnView(model=selection,
                                          show_row_separators=True)
        self.column_view.add_css_class("data-table")

        self._add_check_column()
        self._add_text_column(_("Application"), lambda a: a.name,
                              expand=True)
        self._add_status_column()
        self._add_text_column(_("Version"), self._version_text)
        self._add_text_column(_("Summary"), lambda a: a.summary, expand=True)
        self._add_text_column("ID", lambda a: a.app_id, expand=True)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.add_css_class("card")
        scroll.set_child(self.column_view)
        self.append(scroll)

        bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.selection_label = Gtk.Label(label="", xalign=0, hexpand=True)
        self.selection_label.add_css_class("dim-label")
        bottom.append(self.selection_label)
        clear_btn = Gtk.Button(label=_("Clear selection"))
        clear_btn.connect("clicked", self._on_clear)
        bottom.append(clear_btn)
        self.remove_button = Gtk.Button(label=_("Remove Selected"),
                                        sensitive=False)
        self.remove_button.add_css_class("destructive-action")
        self.remove_button.connect("clicked", self._on_remove)
        bottom.append(self.remove_button)
        self.install_button = Gtk.Button(label=_("Install Selected"),
                                         sensitive=False)
        self.install_button.add_css_class("suggested-action")
        self.install_button.connect("clicked", self._on_install)
        bottom.append(self.install_button)
        self.append(bottom)

    # -- columns -------------------------------------------------------
    def _add_check_column(self):
        factory = Gtk.SignalListItemFactory()

        def setup(_f, li):
            li.set_child(Gtk.CheckButton(halign=Gtk.Align.CENTER))

        def bind(_f, li):
            item = li.get_item()
            check = li.get_child()
            check.set_active(item.selected)
            handler = check.connect("toggled", self._on_toggled, item)
            check._handler = handler

        def unbind(_f, li):
            check = li.get_child()
            if getattr(check, "_handler", None):
                check.disconnect(check._handler)
                check._handler = None

        factory.connect("setup", setup)
        factory.connect("bind", bind)
        factory.connect("unbind", unbind)
        col = Gtk.ColumnViewColumn(title="", factory=factory)
        self.column_view.append_column(col)

    def _add_status_column(self):
        factory = Gtk.SignalListItemFactory()

        def setup(_f, li):
            li.set_child(Gtk.Image(halign=Gtk.Align.CENTER))

        def bind(_f, li):
            item = li.get_item()
            image = li.get_child()
            if item.app.installed:
                image.set_from_icon_name("object-select-symbolic")
                image.add_css_class("dim-label")
                image.set_tooltip_text(_("Installed"))
            else:
                image.set_from_icon_name(None)
                image.set_tooltip_text(None)

        factory.connect("setup", setup)
        factory.connect("bind", bind)
        col = Gtk.ColumnViewColumn(title=_("Status"), factory=factory)
        col.set_resizable(True)
        self.column_view.append_column(col)

    def _add_text_column(self, title, getter, expand=False):
        factory = Gtk.SignalListItemFactory()

        def setup(_f, li):
            label = Gtk.Label(xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            li.set_child(label)

        def bind(_f, li):
            li.get_child().set_text(getter(li.get_item().app) or "")

        factory.connect("setup", setup)
        factory.connect("bind", bind)
        col = Gtk.ColumnViewColumn(title=title, factory=factory)
        col.set_expand(expand)
        col.set_resizable(True)
        self.column_view.append_column(col)

    @staticmethod
    def _version_text(app):
        if app.installed and app.installed_version:
            return app.installed_version
        return app.version

    # -- behavior ------------------------------------------------------
    def _filter_func(self, item, _data):
        app = item.app
        if self.only_installed_btn.get_active() and not app.installed:
            return False
        text = self.search_entry.get_text().strip().lower()
        if not text:
            return True
        return (text in app.name.lower()
                or text in app.app_id.lower()
                or text in (app.summary or "").lower())

    def set_apps(self, apps):
        self._all_items = [FlatpakItem(a) for a in apps]
        self.store.remove_all()
        for it in self._all_items:
            self.store.append(it)
        self._update_selection()

    def _on_toggled(self, check, item):
        item.selected = check.get_active()
        self._update_selection()

    def _on_clear(self, *args):
        for it in self._all_items:
            it.selected = False
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        self._update_selection()

    def _update_selection(self):
        to_install = [it for it in self._all_items
                      if it.selected and not it.app.installed]
        to_remove = [it for it in self._all_items
                     if it.selected and it.app.installed]
        total = len(to_install) + len(to_remove)
        self.selection_label.set_text(
            _("{0} applications selected").format(total))
        self.install_button.set_sensitive(bool(to_install))
        self.remove_button.set_sensitive(bool(to_remove))

    def _on_install(self, *args):
        ids = [it.app.app_id for it in self._all_items
               if it.selected and not it.app.installed]
        if ids:
            self.page.run_transaction(
                _("Installing applications"), flatpak.install_cmd(ids))

    def _on_remove(self, *args):
        ids = [it.app.app_id for it in self._all_items
               if it.selected and it.app.installed]
        if ids:
            self.page.run_transaction(
                _("Removing applications"), flatpak.remove_cmd(ids))


# ---------------------------------------------------------------------------
# Advanced view - graphical store
# ---------------------------------------------------------------------------

class FlatpakAdvancedView(Gtk.Stack):
    def __init__(self, page):
        super().__init__(
            transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.page = page
        self._apps = []
        self._current = None

        # ---- grid of cards ------------------------------------------
        grid_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.search_entry = Gtk.SearchEntry(
            hexpand=True, placeholder_text=_("Search applications…"))
        self.search_entry.connect("search-changed", self._refill)
        top.append(self.search_entry)
        self.only_installed_btn = Gtk.ToggleButton(
            icon_name="object-select-symbolic",
            tooltip_text=_("Show only installed applications"))
        self.only_installed_btn.connect("toggled", self._refill)
        top.append(self.only_installed_btn)
        grid_box.append(top)

        self.count_label = Gtk.Label(xalign=0)
        self.count_label.add_css_class("dim-label")
        grid_box.append(self.count_label)

        self.flowbox = Gtk.FlowBox(
            valign=Gtk.Align.START, homogeneous=True,
            selection_mode=Gtk.SelectionMode.NONE,
            min_children_per_line=2, max_children_per_line=6,
            row_spacing=8, column_spacing=8)
        self.flowbox.connect("child-activated", self._on_card_activated)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_child(self.flowbox)
        grid_box.append(scroll)
        self.add_named(grid_box, "grid")

        # ---- details page --------------------------------------------
        self.add_named(self._build_details(), "details")
        self.set_visible_child_name("grid")

    # -- grid ----------------------------------------------------------
    def set_apps(self, apps):
        self._apps = apps
        self._refill()

    def _matches(self, app, text):
        if self.only_installed_btn.get_active() and not app.installed:
            return False
        if not text:
            return True
        return (text in app.name.lower()
                or text in app.app_id.lower()
                or text in (app.summary or "").lower())

    def _refill(self, *args):
        self.flowbox.remove_all()
        text = self.search_entry.get_text().strip().lower()
        shown = 0
        matched = 0
        for app in self._apps:
            if not self._matches(app, text):
                continue
            matched += 1
            if shown >= MAX_CARDS:
                continue
            self.flowbox.append(self._make_card(app))
            shown += 1
        if matched > shown:
            self.count_label.set_text(
                _("Showing {0} of {1} applications - refine your search")
                .format(shown, matched))
        else:
            self.count_label.set_text(
                _("{0} applications").format(matched))

    def _make_card(self, app):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                       margin_top=12, margin_bottom=12,
                       margin_start=8, margin_end=8,
                       width_request=150)
        icon = _app_icon_widget(app, 64)
        _load_remote_icon_async(app, icon, 64)
        card.append(icon)
        name = Gtk.Label(label=app.name, justify=Gtk.Justification.CENTER,
                         wrap=True, lines=2,
                         ellipsize=Pango.EllipsizeMode.END)
        name.add_css_class("heading")
        card.append(name)
        summary = Gtk.Label(label=app.summary or "",
                            justify=Gtk.Justification.CENTER,
                            wrap=True, lines=2,
                            ellipsize=Pango.EllipsizeMode.END)
        summary.add_css_class("dim-label")
        summary.add_css_class("caption")
        card.append(summary)
        if app.installed:
            badge = Gtk.Label(label=_("Installed"))
            badge.add_css_class("caption")
            badge.add_css_class("accent")
            card.append(badge)

        child = Gtk.FlowBoxChild()
        child.set_child(card)
        child.add_css_class("card")
        child.add_css_class("activatable")
        child._app = app
        return child

    def _on_card_activated(self, _fb, child):
        self.show_app(child._app)

    # -- details -------------------------------------------------------
    def _build_details(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        back = Gtk.Button(icon_name="go-previous-symbolic",
                          tooltip_text=_("Back"))
        back.connect("clicked",
                     lambda *a: self.set_visible_child_name("grid"))
        bar.append(back)
        outer.append(bar)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        clamp = Adw.Clamp(maximum_size=760)
        self.detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                  spacing=18, margin_top=12,
                                  margin_bottom=24,
                                  margin_start=12, margin_end=12)
        clamp.set_child(self.detail_box)
        scroll.set_child(clamp)
        outer.append(scroll)
        return outer

    def show_app(self, app):
        self._current = app
        box = self.detail_box
        while box.get_first_child() is not None:
            box.remove(box.get_first_child())

        # header: icon + title + action button
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        icon = _app_icon_widget(app, 96)
        _load_remote_icon_async(app, icon, 96)
        header.append(icon)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                            spacing=4, hexpand=True,
                            valign=Gtk.Align.CENTER)
        title = Gtk.Label(label=app.name, xalign=0, wrap=True)
        title.add_css_class("title-1")
        title_box.append(title)
        if app.developer:
            dev = Gtk.Label(label=app.developer, xalign=0)
            dev.add_css_class("dim-label")
            title_box.append(dev)
        subtitle = Gtk.Label(label=app.app_id, xalign=0,
                             selectable=True)
        subtitle.add_css_class("caption")
        subtitle.add_css_class("dim-label")
        title_box.append(subtitle)
        header.append(title_box)

        self.action_button = Gtk.Button(valign=Gtk.Align.CENTER)
        if app.installed:
            self.action_button.set_label(_("Remove"))
            self.action_button.add_css_class("destructive-action")
        else:
            self.action_button.set_label(_("Install"))
            self.action_button.add_css_class("suggested-action")
        self.action_button.connect("clicked", self._on_action, app)
        header.append(self.action_button)
        box.append(header)

        # facts row
        facts = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                            max_children_per_line=6, column_spacing=18)
        for label, value in (
                (_("Version"), app.installed_version or app.version),
                (_("License"), app.license),
                (_("Installed"), _("Yes") if app.installed else _("No"))):
            if not value:
                continue
            fbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            v = Gtk.Label(label=value, xalign=0)
            v.add_css_class("heading")
            k = Gtk.Label(label=label, xalign=0)
            k.add_css_class("dim-label")
            k.add_css_class("caption")
            fbox.append(v)
            fbox.append(k)
            child = Gtk.FlowBoxChild()
            child.set_child(fbox)
            child.set_focusable(False)
            facts.append(child)
        box.append(facts)

        if app.homepage:
            link = Gtk.LinkButton(uri=app.homepage,
                                  label=_("Project website"),
                                  halign=Gtk.Align.START)
            box.append(link)

        # screenshots carousel
        if app.screenshots:
            carousel = Adw.Carousel(allow_scroll_wheel=True,
                                    height_request=320)
            dots = Adw.CarouselIndicatorDots(carousel=carousel)
            box.append(carousel)
            box.append(dots)
            self._load_screenshots(app, carousel)

        # description
        if app.description:
            desc = Gtk.Label(label=app.description, xalign=0, wrap=True,
                             selectable=True)
            box.append(desc)
        elif app.summary:
            desc = Gtk.Label(label=app.summary, xalign=0, wrap=True)
            box.append(desc)

        self.set_visible_child_name("details")

    def _load_screenshots(self, app, carousel):
        current = app

        def worker():
            for url in app.screenshots[:6]:
                path = flatpak.fetch_media(url)
                if path and self._current is current:
                    GLib.idle_add(add_picture, path)

        def add_picture(path):
            if self._current is not current:
                return False
            picture = Gtk.Picture.new_for_filename(path)
            picture.set_content_fit(Gtk.ContentFit.CONTAIN)
            picture.set_size_request(-1, 320)
            picture.add_css_class("card")
            carousel.append(picture)
            return False

        threading.Thread(target=worker, daemon=True).start()

    def _on_action(self, _btn, app):
        if app.installed:
            self.page.run_transaction(
                _("Removing applications"),
                flatpak.remove_cmd([app.app_id]))
        else:
            self.page.run_transaction(
                _("Installing applications"),
                flatpak.install_cmd([app.app_id]))


# ---------------------------------------------------------------------------
# Page - mode switcher + loading
# ---------------------------------------------------------------------------

class FlatpakPage(Gtk.Box):
    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                         margin_top=12, margin_bottom=12,
                         margin_start=12, margin_end=12)
        self.window = window
        self._loaded = False

        if not flatpak.flatpak_available():
            self.append(Adw.StatusPage(
                icon_name="application-x-addon-symbolic",
                title=_("Flatpak is not available"),
                description=_("Install the \"flatpak\" package to manage "
                              "Flathub applications."),
                vexpand=True))
            return

        # mode switcher
        switch_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                             halign=Gtk.Align.CENTER)
        switch_box.add_css_class("linked")
        self.basic_btn = Gtk.ToggleButton(label=_("Basic"), active=True)
        self.advanced_btn = Gtk.ToggleButton(label=_("Advanced"))
        self.advanced_btn.set_group(self.basic_btn)
        self.basic_btn.connect("toggled", self._on_mode_toggled)
        switch_box.append(self.basic_btn)
        switch_box.append(self.advanced_btn)

        top = Gtk.CenterBox()
        top.set_center_widget(switch_box)
        refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic",
                                 tooltip_text=_("Reload application list"))
        refresh_btn.connect("clicked", lambda *a: self.load_apps(force=True))
        top.set_end_widget(refresh_btn)
        self.append(top)

        self.stack = Gtk.Stack(
            vexpand=True,
            transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.append(self.stack)

        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                          valign=Gtk.Align.CENTER)
        spinner = Gtk.Spinner(spinning=True, width_request=32,
                              height_request=32, halign=Gtk.Align.CENTER)
        loading.append(spinner)
        loading.append(Gtk.Label(label=_("Loading application list…")))
        self.stack.add_named(loading, "loading")

        views = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.basic_view = FlatpakBasicView(self)
        self.advanced_view = FlatpakAdvancedView(self)
        views.add_named(self.basic_view, "basic")
        views.add_named(self.advanced_view, "advanced")
        self.views = views
        self.stack.add_named(views, "views")

        self.error_page = Adw.StatusPage(
            icon_name="dialog-error-symbolic",
            title=_("Failed to load applications"))
        retry = Gtk.Button(label=_("Try again"), halign=Gtk.Align.CENTER)
        retry.add_css_class("pill")
        retry.connect("clicked", lambda *a: self.load_apps(force=True))
        self.error_page.set_child(retry)
        self.stack.add_named(self.error_page, "error")

        self.stack.set_visible_child_name("loading")
        self.connect("map", self._on_map)

    def _on_map(self, *args):
        if not self._loaded:
            self.load_apps()

    def _on_mode_toggled(self, *args):
        self.views.set_visible_child_name(
            "basic" if self.basic_btn.get_active() else "advanced")

    # -- loading -------------------------------------------------------
    def load_apps(self, force=False):
        self._loaded = True
        self.stack.set_visible_child_name("loading")
        threading.Thread(target=self._load_worker, daemon=True).start()

    def _load_worker(self):
        apps, error = flatpak.load_catalog()
        if not error:
            flatpak.mark_installed(apps)
        GLib.idle_add(self._load_done, apps, error)

    def _load_done(self, apps, error):
        if error:
            self.error_page.set_description(str(error))
            self.stack.set_visible_child_name("error")
            return False
        self.basic_view.set_apps(apps)
        self.advanced_view.set_apps(apps)
        self.stack.set_visible_child_name("views")
        return False

    # -- transactions ----------------------------------------------------
    def run_transaction(self, title, argv):
        FlatpakTransactionDialog(
            self.window, title, argv,
            on_done=self._on_transaction_done).present()

    def _on_transaction_done(self, success):
        if success:
            self.window.show_toast(_("Transaction completed successfully"))
        self.load_apps(force=True)
