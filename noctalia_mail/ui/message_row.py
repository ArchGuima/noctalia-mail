"""Linha de conversa/mensagem estilo Omamail com thread badge, seleção múltipla e menu de contexto."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Callable

from gi.repository import Gdk, Gtk, Pango

from ..db import MessageRecord, ThreadSummary

MONTHS_PT = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
WEEKDAYS_PT = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]


def format_omamail_time(ts: int) -> str:
    if not ts:
        return ""
    now_ts = int(time.time())
    diff = now_ts - ts
    if 0 <= diff < 3600:
        mins = max(1, diff // 60)
        return f"{mins}m"
    dt = datetime.fromtimestamp(ts)
    now = datetime.now()
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    delta_days = (now.date() - dt.date()).days
    if 1 <= delta_days < 7:
        return WEEKDAYS_PT[dt.weekday()]
    if dt.year == now.year:
        return f"{dt.day:02d} {MONTHS_PT[dt.month - 1]}"
    return dt.strftime("%d/%m/%y")


class MessageRow(Gtk.ListBoxRow):
    def __init__(
        self,
        thread: ThreadSummary,
        selection_mode: bool,
        is_checked: bool,
        on_toggle_star: Callable[[ThreadSummary], None],
        on_toggle_check: Callable[[ThreadSummary, bool], None],
        on_context_action: Callable[[str, ThreadSummary], None],
    ) -> None:
        super().__init__()
        self.thread = thread
        self.message: MessageRecord = thread.latest
        self._on_toggle_star = on_toggle_star
        self._on_toggle_check = on_toggle_check
        self._on_context_action = on_context_action
        self._updating_check = False

        if is_checked:
            self.add_css_class("om-row-checked")

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        root.set_valign(Gtk.Align.START)

        # Checkbox de seleção múltipla (visível no modo seleção)
        self._check = Gtk.CheckButton()
        self._check.set_valign(Gtk.Align.CENTER)
        self._check.set_margin_top(2)
        self._check.set_active(is_checked)
        self._check.set_visible(selection_mode)
        self._check.connect("toggled", self._handle_check_toggled)
        root.append(self._check)

        # Ponto de não lido (estilo Omamail)
        self._dot = Gtk.Box()
        self._dot.set_valign(Gtk.Align.START)
        self._dot.set_margin_top(6)
        has_unread = thread.unread_count > 0
        self._dot.add_css_class("om-unread-dot" if has_unread else "om-unread-dot-hidden")
        root.append(self._dot)

        # Conteúdo em 3 linhas nítidas
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        col.set_hexpand(True)

        # Linha 1: Remetente(s) + estrela + [N] + anexo + timestamp mono
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sender_text = thread.participants or self.message.from_name or self.message.from_addr or "Desconhecido"
        self._sender_lbl = Gtk.Label(label=sender_text, xalign=0.0)
        self._sender_lbl.set_hexpand(True)
        self._sender_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self._sender_lbl.set_single_line_mode(True)
        self._sender_lbl.add_css_class("om-sender-unread" if has_unread else "om-sender-read")
        top.append(self._sender_lbl)

        if thread.any_attachments:
            att_icon = Gtk.Image.new_from_icon_name("mail-attachment-symbolic")
            att_icon.set_pixel_size(12)
            att_icon.add_css_class("om-mono-time")
            top.append(att_icon)

        self._star_btn = Gtk.Button()
        self._star_btn.add_css_class("flat")
        self._star_btn.add_css_class("om-star-btn")
        self._star_btn.set_valign(Gtk.Align.CENTER)
        self._star_btn.set_focusable(False)
        self._star_btn.set_tooltip_text("Favoritar")
        self._star_btn.connect("clicked", lambda _b: self._on_toggle_star(self.thread))
        self._update_star_visual()
        top.append(self._star_btn)

        # Ícone rápido de exclusão na linha (exibido ao passar o mouse)
        self._del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        self._del_btn.add_css_class("flat")
        self._del_btn.add_css_class("om-row-del-btn")
        self._del_btn.set_valign(Gtk.Align.CENTER)
        self._del_btn.set_focusable(False)
        self._del_btn.set_tooltip_text("Excluir")
        self._del_btn.set_visible(False)
        self._del_btn.connect("clicked", lambda _b: self._on_context_action("delete", self.thread))
        top.append(self._del_btn)

        if thread.count > 1:
            cnt_lbl = Gtk.Label(label=str(thread.count))
            cnt_lbl.add_css_class("om-thread-box")
            cnt_lbl.set_valign(Gtk.Align.CENTER)
            cnt_lbl.set_tooltip_text(f"{thread.count} mensagens nesta conversa")
            top.append(cnt_lbl)

        time_lbl = Gtk.Label(label=format_omamail_time(self.message.date_ts))
        time_lbl.add_css_class("om-mono-time")
        top.append(time_lbl)

        col.append(top)

        # Linha 2: Assunto
        self._subject_lbl = Gtk.Label(label=self.message.subject or "(Sem assunto)", xalign=0.0)
        self._subject_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self._subject_lbl.set_single_line_mode(True)
        self._subject_lbl.add_css_class("om-subject-unread" if has_unread else "om-subject-read")
        col.append(self._subject_lbl)

        # Linha 3: Snippet
        if self.message.snippet:
            snip = Gtk.Label(label=self.message.snippet, xalign=0.0)
            snip.set_ellipsize(Pango.EllipsizeMode.END)
            snip.set_single_line_mode(True)
            snip.add_css_class("om-snippet")
            col.append(snip)

        root.append(col)
        self.set_child(root)

        # Menu de contexto (botão direito)
        right_click = Gtk.GestureClick.new()
        right_click.set_button(3)
        right_click.connect("pressed", self._on_right_click)
        self.add_controller(right_click)

        # Ctrl+Clique para selecionar rapidamente
        ctrl_click = Gtk.GestureClick.new()
        ctrl_click.set_button(1)
        ctrl_click.connect("pressed", self._on_left_click)
        self.add_controller(ctrl_click)

        # Mostra o ícone de excluir ao passar o mouse sobre o e-mail na lista
        hover_ctrl = Gtk.EventControllerMotion.new()
        hover_ctrl.connect("enter", lambda _c, _x, _y: self._del_btn.set_visible(True))
        hover_ctrl.connect("leave", lambda _c: self._del_btn.set_visible(False))
        self.add_controller(hover_ctrl)

    def _on_left_click(self, gesture: Gtk.GestureClick, _n_press: int, _x: float, _y: float) -> None:
        state = gesture.get_current_event_state()
        if state & Gdk.ModifierType.CONTROL_MASK:
            self.set_checked(not self._check.get_active())
            self._on_toggle_check(self.thread, self._check.get_active())

    def _handle_check_toggled(self, btn: Gtk.CheckButton) -> None:
        if self._updating_check:
            return
        checked = btn.get_active()
        self._apply_checked_css(checked)
        self._on_toggle_check(self.thread, checked)

    def set_selection_mode(self, enabled: bool) -> None:
        self._check.set_visible(enabled)
        if not enabled:
            self.set_checked(False)

    def set_checked(self, checked: bool) -> None:
        self._updating_check = True
        self._check.set_active(checked)
        self._apply_checked_css(checked)
        self._updating_check = False

    def _apply_checked_css(self, checked: bool) -> None:
        if checked:
            self.add_css_class("om-row-checked")
        else:
            self.remove_css_class("om-row-checked")

    def set_unread_visual(self, has_unread: bool) -> None:
        self.thread.unread_count = 1 if has_unread else 0
        self.message.is_read = not has_unread
        self._dot.remove_css_class("om-unread-dot")
        self._dot.remove_css_class("om-unread-dot-hidden")
        self._dot.add_css_class("om-unread-dot" if has_unread else "om-unread-dot-hidden")

        self._sender_lbl.remove_css_class("om-sender-read")
        self._sender_lbl.remove_css_class("om-sender-unread")
        self._sender_lbl.add_css_class("om-sender-unread" if has_unread else "om-sender-read")

        self._subject_lbl.remove_css_class("om-subject-read")
        self._subject_lbl.remove_css_class("om-subject-unread")
        self._subject_lbl.add_css_class("om-subject-unread" if has_unread else "om-subject-read")

    def set_starred_visual(self, starred: bool) -> None:
        self.thread.any_starred = starred
        self.message.is_starred = starred
        self._update_star_visual()

    def _update_star_visual(self) -> None:
        starred = self.thread.any_starred
        self._star_btn.set_icon_name("starred-symbolic" if starred else "non-starred-symbolic")
        self._star_btn.remove_css_class("om-star-active")
        self._star_btn.remove_css_class("om-star-dim")
        self._star_btn.add_css_class("om-star-active" if starred else "om-star-dim")

    def _on_right_click(self, _gesture: Gtk.GestureClick, _n_press: int, x: float, y: float) -> None:
        pop = Gtk.Popover()
        pop.set_parent(self)
        pop.set_has_arrow(False)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        pop.set_pointing_to(rect)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)

        has_unread = self.thread.unread_count > 0
        read_lbl = "Marcar como lido" if has_unread else "Marcar como não lido"
        star_lbl = "Remover dos favoritos" if self.thread.any_starred else "Favoritar"

        entries: list[tuple[str, str, str] | None] = [
            ("reply", "mail-reply-sender-symbolic", "Responder"),
            ("reply_all", "mail-reply-all-symbolic", "Responder a todos"),
            ("forward", "mail-forward-symbolic", "Encaminhar"),
            None,
            ("toggle_read", "mail-mark-read-symbolic" if has_unread else "mail-mark-unread-symbolic", read_lbl),
            ("toggle_star", "starred-symbolic", star_lbl),
            ("select", "selection-mode-symbolic", "Selecionar"),
            None,
            ("archive", "folder-download-symbolic", "Arquivar"),
            ("delete", "user-trash-symbolic", "Excluir"),
        ]

        for entry in entries:
            if entry is None:
                box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
                continue
            act_id, icon_name, label = entry
            btn = Gtk.Button()
            btn.add_css_class("flat")
            if act_id == "delete":
                btn.add_css_class("destructive-action")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            inner.append(Gtk.Image.new_from_icon_name(icon_name))
            lbl = Gtk.Label(label=label, xalign=0.0)
            lbl.set_hexpand(True)
            inner.append(lbl)
            btn.set_child(inner)
            btn.connect("clicked", lambda _b, aid=act_id, p=pop: self._run_ctx(aid, p))
            box.append(btn)

        pop.set_child(box)
        pop.connect("closed", lambda p: p.unparent())
        pop.popup()

    def _run_ctx(self, action_id: str, popover: Gtk.Popover) -> None:
        popover.popdown()
        self._on_context_action(action_id, self.thread)
