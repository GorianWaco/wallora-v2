"""Separate window for still-image correction."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk, Pango

from wallora.adjustments import (
    BLUR_SCALING,
    GROUPS,
    PRESET_OVERRIDES,
    SliderSpec,
    coerce,
    matching_preset,
    neutral,
    preset_values,
)


class CorrectionWindow(Adw.Window):
    """Live correction. Closing hides the window and keeps the sliders."""

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.set_transient_for(host)
        self.set_modal(False)
        self.set_hide_on_close(True)
        self.set_title("Korekcja obrazu")
        self.set_default_size(1180, 740)

        self._updating = False
        self._silence_compare = False
        self._item = None
        self._scaling = "fit"
        self._scales: dict[str, Gtk.Scale] = {}
        self._preset_btns: dict[str, Gtk.Button] = {}

        toolbar = Adw.ToolbarView()
        self.set_content(toolbar)

        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        reset_btn = Gtk.Button(label="Przywróć oryginał", icon_name="edit-undo-symbolic")
        reset_btn.set_tooltip_text("Wszystkie suwaki wracają do wartości, które nie zmieniają zdjęcia")
        reset_btn.connect("clicked", self._on_reset)
        header.pack_start(reset_btn)

        self.apply_btn = Gtk.Button(label="Ustaw jako tapetę")
        self.apply_btn.add_css_class("suggested-action")
        self.apply_btn.set_sensitive(False)
        self.apply_btn.connect("clicked", self._on_apply)
        header.pack_end(self.apply_btn)

        self.compare_btn = Gtk.ToggleButton(label="Oryginał")
        self.compare_btn.set_tooltip_text("Pokaż zdjęcie bez korekcji. Suwaki zostają.")
        self.compare_btn.connect("toggled", self._on_compare)
        header.pack_end(self.compare_btn)

        self.banner = Adw.Banner(
            title="Wideo nie korzysta z korekcji. Suwaki zostają na następny obraz."
        )
        self.banner.set_revealed(False)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(self.banner)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_shrink_start_child(False)
        paned.set_shrink_end_child(False)
        paned.set_resize_start_child(True)
        paned.set_resize_end_child(False)
        paned.set_position(680)
        paned.set_vexpand(True)
        body.append(paned)
        toolbar.set_content(body)

        preview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preview_box.set_margin_top(12)
        preview_box.set_margin_bottom(12)
        preview_box.set_margin_start(12)
        preview_box.set_margin_end(6)

        self.preview_frame = Gtk.Frame()
        self.preview_frame.set_size_request(520, 320)
        self.preview_frame.set_hexpand(True)
        self.preview_frame.set_vexpand(True)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        self.picture = Gtk.Picture()
        self.picture.set_can_shrink(True)
        self.picture.set_keep_aspect_ratio(True)
        self.stack.add_named(self.picture, "image")

        empty = Gtk.Label(label="Wybierz zdjęcie w bibliotece.", wrap=True)
        empty.add_css_class("dim-label")
        self.stack.add_named(empty, "empty")

        video = Gtk.Label(
            label="To jest wideo albo GIF.\nKorekcja dotyczy zdjęć.",
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        video.add_css_class("dim-label")
        self.stack.add_named(video, "video")
        self.stack.set_visible_child_name("empty")
        self.preview_frame.set_child(self.stack)
        preview_box.append(self.preview_frame)

        self.file_label = Gtk.Label(label="Wybierz obraz w bibliotece", xalign=0)
        self.file_label.add_css_class("dim-label")
        self.file_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.file_label.set_max_width_chars(64)
        preview_box.append(self.file_label)
        paned.set_start_child(preview_box)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_width(420)
        scroll.set_propagate_natural_width(True)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        page.set_margin_top(12)
        page.set_margin_bottom(18)
        page.set_margin_start(12)
        page.set_margin_end(12)
        scroll.set_child(page)
        paned.set_end_child(scroll)

        looks = Gtk.Label(label="Wyglądy", xalign=0)
        looks.add_css_class("heading")
        page.append(looks)

        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_homogeneous(True)
        flow.set_min_children_per_line(2)
        flow.set_max_children_per_line(4)
        flow.set_column_spacing(6)
        flow.set_row_spacing(6)
        for name in PRESET_OVERRIDES:
            btn = Gtk.Button(label=name)
            btn.set_hexpand(True)
            btn.connect("clicked", self._on_preset, name)
            flow.append(btn)
            self._preset_btns[name] = btn
        page.append(flow)

        self._bg_group: Adw.PreferencesGroup | None = None
        for title, description, specs in GROUPS:
            group = Adw.PreferencesGroup(title=title, description=description)
            if title == "Tło po bokach":
                self._bg_group = group
            for spec in specs:
                group.add(self._make_row(spec))
            page.append(group)

        note = Gtk.Label(
            label="Podgląd jest na żywo. Pulpit zmienia się po „Ustaw jako tapetę”.",
            xalign=0,
            wrap=True,
        )
        note.add_css_class("dim-label")
        page.append(note)

        self._set_slider_values(neutral())

    def showing_original(self) -> bool:
        return bool(self.compare_btn.get_active())

    def preview_allocation(self) -> tuple[int, int]:
        width = self.preview_frame.get_allocated_width()
        height = self.preview_frame.get_allocated_height()
        if width < 80 or height < 80:
            return 960, 540
        return width, height

    def sync(self, values: dict, item, scaling: str) -> None:
        self._set_slider_values(values)
        self._mark_preset(matching_preset(values))
        self.note_scaling(scaling)
        self.sync_item(item)

    def sync_item(self, item) -> None:
        self._item = item
        animated = bool(item is not None and getattr(item, "is_animated", False))
        self.banner.set_revealed(animated)
        self.apply_btn.set_sensitive(item is not None)
        if item is None:
            self.file_label.set_text("Wybierz obraz w bibliotece")
            self.stack.set_visible_child_name("empty")
            return
        self.file_label.set_text(item.name)
        if animated:
            self.stack.set_visible_child_name("video")
        else:
            self.picture.set_paintable(None)
            self.stack.set_visible_child_name("empty")

    def note_scaling(self, scaling: str) -> None:
        self._scaling = scaling
        if self._bg_group is None:
            return
        useful = scaling in BLUR_SCALING
        self._bg_group.set_sensitive(useful)
        if useful:
            self._bg_group.set_description("Rozmyte boki. Widać je przy tym skalowaniu.")
        else:
            self._bg_group.set_description(
                "Działa przy skalowaniu „Dopasuj + rozmyte tło” i „Wyśrodkuj + rozmyte tło”."
            )

    def show_texture(self, texture) -> None:
        if texture is None:
            return
        self.picture.set_paintable(texture)
        if self._item is not None and not getattr(self._item, "is_animated", False):
            self.stack.set_visible_child_name("image")

    def _make_row(self, spec: SliderSpec) -> Gtk.ListBoxRow:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(12)
        box.set_margin_end(12)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        label = Gtk.Label(label=spec.label, xalign=0, hexpand=True)
        if spec.tooltip:
            label.set_tooltip_text(spec.tooltip)
        top.append(label)

        reset = Gtk.Button(icon_name="edit-undo-symbolic")
        reset.add_css_class("flat")
        reset.set_tooltip_text("Wartość, która nie zmienia zdjęcia")
        reset.connect("clicked", self._on_reset_one, spec)
        top.append(reset)
        box.append(top)

        adjustment = Gtk.Adjustment(
            value=spec.default,
            lower=spec.minimum,
            upper=spec.maximum,
            step_increment=spec.step,
            page_increment=spec.step * 10,
        )
        line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adjustment)
        scale.set_hexpand(True)
        scale.set_draw_value(False)
        scale.connect("value-changed", self._on_scale, spec.key)
        spin = Gtk.SpinButton(adjustment=adjustment, climb_rate=0.1, digits=spec.digits)
        spin.set_width_chars(6)
        spin.set_numeric(True)
        line.append(scale)
        line.append(spin)
        box.append(line)

        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        row.set_selectable(False)
        row.set_child(box)
        self._scales[spec.key] = scale
        return row

    def _set_slider_values(self, values: dict) -> None:
        coerced = coerce(values)
        self._updating = True
        try:
            for key, scale in self._scales.items():
                scale.set_value(coerced[key])
        finally:
            self._updating = False

    def current_values(self) -> dict[str, float]:
        return {key: float(scale.get_value()) for key, scale in self._scales.items()}

    def _mark_preset(self, name: str | None) -> None:
        for preset, button in self._preset_btns.items():
            if preset == name:
                button.add_css_class("suggested-action")
            else:
                button.remove_css_class("suggested-action")

    def _clear_compare(self) -> None:
        if not self.compare_btn.get_active():
            return
        self._silence_compare = True
        try:
            self.compare_btn.set_active(False)
        finally:
            self._silence_compare = False

    def _on_scale(self, scale: Gtk.Scale, key: str) -> None:
        if self._updating:
            return
        self._mark_preset(None)
        self._clear_compare()
        self.host.note_adjustment(key, scale.get_value())

    def _on_reset_one(self, _btn, spec: SliderSpec) -> None:
        self._scales[spec.key].set_value(spec.default)

    def _on_preset(self, _btn, name: str) -> None:
        values = preset_values(name)
        self._set_slider_values(values)
        self._mark_preset(name)
        self._clear_compare()
        self.host.replace_adjustments(values)

    def _on_reset(self, *_args) -> None:
        self._on_preset(None, "Oryginał")

    def _on_compare(self, _btn) -> None:
        if self._silence_compare or self._updating:
            return
        self.host.request_preview()

    def _on_apply(self, *_args) -> None:
        self.host.apply_current_wallpaper()
