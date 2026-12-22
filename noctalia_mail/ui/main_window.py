"""Janela principal inspirada no Omamail: barra superior unificada, threads, seleção em lote e status bar."""

from __future__ import annotations

import threading
from datetime import datetime
from typing import TYPE_CHECKING

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from .. import APP_NAME
from ..config import AccountConfig, save_settings
from ..db import FolderRecord, MessageRecord, ThreadSummary
from ..mail_engine import (
    move_remote_message,
    move_remote_messages_batch,
    set_remote_flag,
    set_remote_flags_batch,
)
from .message_row import MessageRow
from .message_view import MessageView

if TYPE_CHECKING:
    from ..app import NoctaliaMailApp

FOLDER_ICONS = {
    "inbox": "mail-inbox-symbolic",
    "unread": "mail-unread-symbolic",
    "starred": "starred-symbolic",
    "drafts": "document-edit-symbolic",
    "sent": "mail-send-symbolic",
    "archive": "folder-download-symbolic",
    "junk": "dialog-warning-symbolic",
    "trash": "user-trash-symbolic",
    "custom": "tag-symbolic",
}

MODE_BADGE_MAP = {
    "inbox": "INBOX",
    "unread": "NÃO LIDOS",
    "starred": "ESTRELA",
    "drafts": "RASCUNHOS",
    "sent": "ENVIADOS",
    "archive": "ARQUIVO",
    "junk": "SPAM",
    "trash": "LIXEIRA",
}


class ShortcutHelpWindow(Adw.Window):
    """Folha de atalhos de teclado estilo Omamail (?)."""

    def __init__(self, parent: Gtk.Window) -> None:
        super().__init__(transient_for=parent, modal=True)
        self.set_title("Atalhos de teclado")
        self.set_default_size(480, 470)

        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())

        page = Adw.PreferencesPage()
        sections = [
            (
                "Navegação",
                [
                    ("J / K", "Próxima / mensagem anterior"),
                    ("/", "Focar busca (suporta from:, subject:, has:attachment, is:unread)"),
                    ("F5 / Ctrl+R", "Sincronizar contas"),
                    ("Ctrl+,", "Abrir contas e configurações"),
                    ("?", "Mostrar esta ajuda"),
                ],
            ),
            (
                "Mensagens e Lote",
                [
                    ("C / Ctrl+N", "Escrever novo e-mail"),
                    ("R / A / F", "Responder / Responder a todos / Encaminhar"),
                    ("S / U", "Favoritar / Alternar lido e não lido"),
                    ("E / Del", "Arquivar / Excluir"),
                    ("X / Ctrl+Clique", "Selecionar para ações em lote"),
                    ("Ctrl+= / Ctrl+- / Ctrl+0", "Zoom no leitor"),
                ],
            ),
        ]
        for title, items in sections:
            grp = Adw.PreferencesGroup(title=title)
            for key, desc in items:
                row = Adw.ActionRow(title=desc)
                kbd = Gtk.Label(label=key)
                kbd.add_css_class("om-kbd")
                kbd.set_valign(Gtk.Align.CENTER)
                row.add_suffix(kbd)
                grp.add(row)
            page.add(grp)

        tv.set_content(page)
        self.set_content(tv)

        kc = Gtk.EventControllerKey()
        kc.connect("key-pressed", lambda _c, kv, _k, _s: (self.close(), True)[1] if kv == Gdk.KEY_Escape else False)
        self.add_controller(kc)


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: "NoctaliaMailApp") -> None:
        super().__init__(application=app)
        self._app = app
        self._selected_folder: str | None = "INBOX"
        self._virtual_mode: str = ""  # "" | "unread" | "starred"
        self._active_role: str = "inbox"
        self._search_text = ""
        self._search_timer_id = 0
        self._current_thread_key: str | None = None
        self._current_msg_id: int | None = None
        self._row_by_key: dict[str, MessageRow] = {}
        self._folder_rows_meta: list[tuple[str, str, str]] = []  # (key, role, label)
        self._selection_mode = False
        self._checked_keys: set[str] = set()
        self._last_sync_text = "Pronto"
        self._reloading_folders = False
        self._reloading_messages = False

        self.set_title(APP_NAME)
        self.set_default_size(app.settings.window_width, app.settings.window_height)
        self.set_icon_name("dev.noctalia.Mail")

        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._toast_overlay.set_child(outer)

        # --------------------------------------------------------------
        # 1. Barra Superior Unificada estilo Omamail
        # --------------------------------------------------------------
        topbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        topbar.add_css_class("om-topbar")

        brand = Gtk.Label(label=APP_NAME)
        brand.add_css_class("om-brand")
        brand.set_margin_start(4)
        topbar.append(brand)

        # Botão menu principal (≡)
        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name("open-menu-symbolic")
        menu_btn.add_css_class("flat")
        menu_btn.set_tooltip_text("Menu")
        menu_btn.set_popover(self._build_app_menu_popover())
        topbar.append(menu_btn)

        # Toggle barra lateral (◫)
        side_btn = Gtk.Button.new_from_icon_name("sidebar-show-symbolic")
        side_btn.add_css_class("flat")
        side_btn.set_tooltip_text("Alternar painel lateral")
        side_btn.connect("clicked", self._toggle_sidebar)
        topbar.append(side_btn)

        # Busca centralizada com operadores estilo Omamail
        search_spacer_l = Gtk.Box()
        search_spacer_l.set_hexpand(True)
        topbar.append(search_spacer_l)

        # Botão estático de sincronizar antes da busca (nunca desloca a barra)
        self._sync_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self._sync_btn.add_css_class("flat")
        self._sync_btn.set_tooltip_text("Receber / sincronizar contas (F5)")
        self._sync_btn.connect("clicked", lambda _b: self._app.trigger_sync())
        topbar.append(self._sync_btn)

        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text("Buscar — from:nome has:attachment is:unread")
        self._search_entry.add_css_class("om-search")
        self._search_entry.set_size_request(330, -1)
        self._search_entry.connect("search-changed", self._on_search_changed)
        topbar.append(self._search_entry)

        search_spacer_r = Gtk.Box()
        search_spacer_r.set_hexpand(True)
        topbar.append(search_spacer_r)

        cfg_btn = Gtk.Button.new_from_icon_name("preferences-system-symbolic")
        cfg_btn.add_css_class("flat")
        cfg_btn.set_tooltip_text("Contas e configurações (Ctrl+,)")
        cfg_btn.connect("clicked", lambda _b: self._app.open_settings())
        topbar.append(cfg_btn)

        tray_btn = Gtk.Button.new_from_icon_name("window-minimize-symbolic")
        tray_btn.add_css_class("flat")
        tray_btn.set_tooltip_text("Minimizar para a bandeja do Noctalia")
        tray_btn.connect("clicked", lambda _b: self._minimize_to_tray())
        topbar.append(tray_btn)

        outer.append(topbar)

        # --------------------------------------------------------------
        # 2. Área principal de 3 colunas
        # --------------------------------------------------------------
        workspace = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        workspace.set_vexpand(True)
        workspace.set_hexpand(True)
        outer.append(workspace)

        # 2.1 Sidebar esquerda (compacta)
        self._sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._sidebar.add_css_class("om-sidebar")
        self._sidebar.set_size_request(184, -1)
        self._sidebar.set_visible(app.settings.sidebar_visible)

        folder_scroll = Gtk.ScrolledWindow()
        folder_scroll.set_vexpand(True)
        folder_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self._folder_list = Gtk.ListBox()
        self._folder_list.add_css_class("om-folder-list")
        self._folder_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._folder_list.connect("row-selected", self._on_folder_selected)
        folder_scroll.set_child(self._folder_list)
        self._sidebar.append(folder_scroll)

        # Rodapé de conta fixo na base da sidebar (estilo Omamail)
        self._account_btn = Gtk.MenuButton()
        self._account_btn.add_css_class("flat")
        self._account_btn.add_css_class("om-account-footer")
        self._account_btn.set_direction(Gtk.ArrowType.UP)
        self._account_btn.set_tooltip_text("Trocar conta ou abrir configurações")

        acc_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._acc_avatar = Gtk.Label(label="?")
        self._acc_avatar.add_css_class("om-avatar-sq")
        self._acc_avatar.set_valign(Gtk.Align.CENTER)
        acc_box.append(self._acc_avatar)

        acc_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        acc_text.set_hexpand(True)
        self._acc_name_lbl = Gtk.Label(label="Sem conta", xalign=0.0)
        self._acc_name_lbl.add_css_class("om-sender-unread")
        self._acc_name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self._acc_email_lbl = Gtk.Label(label="Clique para configurar", xalign=0.0)
        self._acc_email_lbl.add_css_class("om-meta-dim")
        self._acc_email_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        acc_text.append(self._acc_name_lbl)
        acc_text.append(self._acc_email_lbl)
        acc_box.append(acc_text)

        self._account_btn.set_child(acc_box)
        self._sidebar.append(self._account_btn)
        workspace.append(self._sidebar)

        # 2.2 Divisor central: Lista de mensagens | Leitor
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_hexpand(True)
        paned.set_vexpand(True)
        paned.set_position(330)
        paned.set_shrink_start_child(False)
        paned.set_shrink_end_child(False)

        list_pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        list_pane.add_css_class("om-list-pane")
        list_pane.set_size_request(255, -1)

        # Barra de controles da lista (posicionada no topo da coluna de mensagens)
        list_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        list_bar.add_css_class("om-actionbar")

        self._thread_toggle = Gtk.ToggleButton()
        self._thread_toggle.add_css_class("flat")
        t_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        t_box.append(Gtk.Image.new_from_icon_name("view-list-symbolic"))
        t_box.append(Gtk.Label(label="Conversas"))
        self._thread_toggle.set_child(t_box)
        self._thread_toggle.set_active(app.settings.group_conversations)
        self._thread_toggle.set_tooltip_text("Agrupar e-mails em conversas (threads)")
        self._thread_toggle.connect("toggled", self._on_thread_grouping_toggled)
        list_bar.append(self._thread_toggle)

        self._select_toggle = Gtk.ToggleButton()
        self._select_toggle.add_css_class("flat")
        s_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        s_box.append(Gtk.Image.new_from_icon_name("selection-mode-symbolic"))
        s_box.append(Gtk.Label(label="Selecionar"))
        self._select_toggle.set_child(s_box)
        self._select_toggle.set_tooltip_text("Seleção múltipla (ações em lote)")
        self._select_toggle.connect("toggled", self._on_selection_mode_toggled)
        list_bar.append(self._select_toggle)

        list_bar_spacer = Gtk.Box()
        list_bar_spacer.set_hexpand(True)
        list_bar.append(list_bar_spacer)

        self._list_delete_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        self._list_delete_btn.add_css_class("flat")
        self._list_delete_btn.add_css_class("destructive-action")
        self._list_delete_btn.set_tooltip_text("Excluir e-mail selecionado (Del)")
        self._list_delete_btn.connect("clicked", lambda _b: self._act_list_delete())
        list_bar.append(self._list_delete_btn)

        self._act_all_read_btn = Gtk.Button.new_from_icon_name("mail-mark-read-symbolic")
        self._act_all_read_btn.add_css_class("flat")
        self._act_all_read_btn.set_tooltip_text("Marcar todas da pasta atual como lidas")
        self._act_all_read_btn.connect("clicked", lambda _b: self._mark_all_visible_read())
        list_bar.append(self._act_all_read_btn)

        list_pane.append(list_bar)

        # Barra de ações em lote (Gtk.Revealer)
        self._batch_revealer = Gtk.Revealer()
        self._batch_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self._batch_revealer.set_transition_duration(140)

        batch_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        batch_bar.add_css_class("om-batch-bar")

        self._select_all_chk = Gtk.CheckButton()
        self._select_all_chk.set_tooltip_text("Selecionar todos")
        self._select_all_chk.connect("toggled", self._on_select_all_toggled)
        batch_bar.append(self._select_all_chk)

        self._batch_count_lbl = Gtk.Label(label="0 selecionados", xalign=0.0)
        self._batch_count_lbl.add_css_class("om-mono-time")
        self._batch_count_lbl.set_hexpand(True)
        batch_bar.append(self._batch_count_lbl)

        for icon, tip, action in (
            ("mail-mark-read-symbolic", "Marcar selecionados como lidos", "read"),
            ("mail-mark-unread-symbolic", "Marcar selecionados como não lidos", "unread"),
            ("starred-symbolic", "Favoritar selecionados", "star"),
            ("folder-download-symbolic", "Arquivar selecionados", "archive"),
            ("user-trash-symbolic", "Excluir selecionados", "delete"),
        ):
            b = Gtk.Button.new_from_icon_name(icon)
            b.add_css_class("flat")
            if action == "delete":
                b.add_css_class("destructive-action")
            b.set_tooltip_text(tip)
            b.connect("clicked", lambda _btn, act=action: self._run_batch_action(act))
            batch_bar.append(b)

        close_batch = Gtk.Button.new_from_icon_name("window-close-symbolic")
        close_batch.add_css_class("flat")
        close_batch.set_tooltip_text("Sair do modo seleção")
        close_batch.connect("clicked", lambda _b: self._set_selection_mode(False))
        batch_bar.append(close_batch)

        self._batch_revealer.set_child(batch_bar)
        list_pane.append(self._batch_revealer)

        # Stack da lista
        self._list_stack = Gtk.Stack()
        self._list_stack.set_vexpand(True)

        msg_scroll = Gtk.ScrolledWindow()
        msg_scroll.set_vexpand(True)
        msg_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._msg_list = Gtk.ListBox()
        self._msg_list.add_css_class("om-msg-list")
        self._msg_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._msg_list.connect("row-selected", self._on_message_selected)
        msg_scroll.set_child(self._msg_list)
        self._list_stack.add_named(msg_scroll, "list")

        empty_folder = Adw.StatusPage()
        empty_folder.set_icon_name("mail-inbox-symbolic")
        empty_folder.set_title("Caixa limpa")
        empty_folder.set_description("Nenhuma conversa nesta visualização.")
        self._list_stack.add_named(empty_folder, "empty")

        no_acc = Adw.StatusPage()
        no_acc.set_icon_name("mail-unread-symbolic")
        no_acc.set_title("Bem-vindo ao Noctalia Mail")
        no_acc.set_description("Conecte sua conta Gmail, Outlook ou IMAP/SMTP para começar.")
        setup_btn = Gtk.Button(label="Adicionar conta de e-mail")
        setup_btn.add_css_class("om-accent-btn")
        setup_btn.set_halign(Gtk.Align.CENTER)
        setup_btn.connect("clicked", lambda _b: self._app.open_settings())
        no_acc.set_child(setup_btn)
        self._list_stack.add_named(no_acc, "no_account")

        list_pane.append(self._list_stack)
        paned.set_start_child(list_pane)

        # 2.3 Coluna da Mensagem Aberta (barra de ações do e-mail + leitor)
        reader_pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        reader_pane.set_hexpand(True)
        reader_pane.set_vexpand(True)

        msg_actionbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        msg_actionbar.add_css_class("om-actionbar")

        compose_btn = self._tb_btn("mail-message-new-symbolic", "Escrever", "Novo e-mail (C)", lambda: self._app.open_compose())
        compose_btn.remove_css_class("flat")
        compose_btn.add_css_class("om-accent-btn")
        msg_actionbar.append(compose_btn)

        msg_actionbar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        self._act_reply_btn = self._tb_btn("mail-reply-sender-symbolic", "Responder", "Responder (R)", self._act_current_reply)
        self._act_reply_all_btn = self._tb_btn("mail-reply-all-symbolic", "Resp. todos", "Responder a todos (A)", self._act_current_reply_all)
        self._act_forward_btn = self._tb_btn("mail-forward-symbolic", "Encaminhar", "Encaminhar (F)", self._act_current_forward)

        self._act_archive_btn = self._tb_btn("folder-download-symbolic", "Arquivar", "Arquivar (E)", self._act_current_archive)
        self._act_spam_btn = self._tb_btn("dialog-warning-symbolic", "Spam", "Mover para Spam", self._act_current_spam)
        self._act_delete_btn = self._tb_btn("user-trash-symbolic", "Excluir", "Excluir (Del)", self._act_current_delete)
        self._act_delete_btn.add_css_class("destructive-action")

        self._act_read_btn = Gtk.Button.new_from_icon_name("mail-mark-unread-symbolic")
        self._act_read_btn.add_css_class("flat")
        self._act_read_btn.set_tooltip_text("Alternar lido/não lido (U)")
        self._act_read_btn.connect("clicked", lambda _b: self._act_current_toggle_read())

        self._act_star_btn = Gtk.Button.new_from_icon_name("starred-symbolic")
        self._act_star_btn.add_css_class("flat")
        self._act_star_btn.set_tooltip_text("Favoritar / remover estrela (S)")
        self._act_star_btn.connect("clicked", lambda _b: self._act_current_toggle_star())

        self._act_print_btn = Gtk.Button.new_from_icon_name("printer-symbolic")
        self._act_print_btn.add_css_class("flat")
        self._act_print_btn.set_tooltip_text("Imprimir e-mail")
        self._act_print_btn.connect("clicked", lambda _b: self._reader.print_current())

        self._msg_action_btns = [
            self._act_reply_btn,
            self._act_reply_all_btn,
            self._act_forward_btn,
            self._act_archive_btn,
            self._act_spam_btn,
            self._act_delete_btn,
            self._act_read_btn,
            self._act_star_btn,
            self._act_print_btn,
            self._list_delete_btn,
        ]

        for b in (self._act_reply_btn, self._act_reply_all_btn, self._act_forward_btn):
            msg_actionbar.append(b)
        msg_actionbar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        for b in (self._act_archive_btn, self._act_spam_btn, self._act_delete_btn):
            msg_actionbar.append(b)

        msg_ab_spacer = Gtk.Box()
        msg_ab_spacer.set_hexpand(True)
        msg_actionbar.append(msg_ab_spacer)

        for b in (self._act_read_btn, self._act_star_btn, self._act_print_btn):
            msg_actionbar.append(b)

        reader_pane.append(msg_actionbar)

        self._reader = MessageView(
            on_reply=self._on_reply,
            on_forward=self._on_forward,
            on_toggle_star=self._on_toggle_star_msg,
            on_toggle_read=self._on_toggle_read_msg,
            on_archive=self._on_archive_msg,
            on_delete=self._on_delete_msg,
            on_select_thread_msg=self._on_thread_msg_focused,
            on_toast=self.show_toast,
            block_remote_images_getter=lambda: self._app.settings.block_remote_images,
            attachment_data_loader=self._app.db.get_attachment_data,
        )
        reader_pane.append(self._reader)
        paned.set_end_child(reader_pane)
        workspace.append(paned)

        # --------------------------------------------------------------
        # 3. Barra de Status Inferior estilo Omamail
        # --------------------------------------------------------------
        statusbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        statusbar.add_css_class("om-statusbar")

        self._mode_badge = Gtk.Label(label="INBOX")
        self._mode_badge.add_css_class("om-mode-badge")
        statusbar.append(self._mode_badge)

        self._status_account_lbl = Gtk.Label(label="", xalign=0.0)
        self._status_account_lbl.add_css_class("om-meta-dim")
        statusbar.append(self._status_account_lbl)

        # Spinner animado de sincronização na barra de status
        self._sync_spinner = Adw.Spinner()
        self._sync_spinner.set_size_request(12, 12)
        self._sync_spinner.set_valign(Gtk.Align.CENTER)
        self._sync_spinner.set_visible(False)
        statusbar.append(self._sync_spinner)

        self._status_sync_lbl = Gtk.Label(label="", xalign=0.0)
        self._status_sync_lbl.add_css_class("om-mono-time")
        self._status_sync_lbl.set_hexpand(True)
        statusbar.append(self._status_sync_lbl)

        for key_txt, desc in (("c", "escrever"), ("r", "responder"), ("/", "buscar"), ("?", "atalhos")):
            k = Gtk.Label(label=key_txt)
            k.add_css_class("om-kbd")
            d = Gtk.Label(label=desc)
            d.add_css_class("om-hint-text")
            statusbar.append(k)
            statusbar.append(d)

        outer.append(statusbar)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

        self.connect("close-request", self._on_close_request)
        self._update_actionbar_sensitivity()
        self.reload_all()

    @staticmethod
    def _tb_btn(icon_name: str, label: str, tooltip: str, cb) -> Gtk.Button:
        btn = Gtk.Button()
        btn.add_css_class("flat")
        btn.set_tooltip_text(tooltip)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        ic = Gtk.Image.new_from_icon_name(icon_name)
        ic.set_pixel_size(13)
        box.append(ic)
        box.append(Gtk.Label(label=label))
        btn.set_child(box)
        btn.connect("clicked", lambda _b: cb())
        return btn

    def _minimize_to_tray(self) -> None:
        self.set_visible(False)
        self._app.tray.refresh_menu()

    def _update_actionbar_sensitivity(self) -> None:
        has_msg = self._reader.current_message is not None
        for b in self._msg_action_btns:
            b.set_sensitive(has_msg)

    def _act_current_reply(self) -> None:
        if self._reader.current_message:
            self._on_reply(self._reader.current_message, False)

    def _act_current_reply_all(self) -> None:
        if self._reader.current_message:
            self._on_reply(self._reader.current_message, True)

    def _act_current_forward(self) -> None:
        if self._reader.current_message:
            self._on_forward(self._reader.current_message)

    def _act_current_archive(self) -> None:
        if self._reader.current_message:
            self._on_archive_msg(self._reader.current_message)

    def _act_current_spam(self) -> None:
        if self._reader.current_message:
            self._move_messages_batch([self._reader.current_message], "junk", "Movido para Spam")

    def _act_current_delete(self) -> None:
        if self._reader.current_message:
            self._on_delete_msg(self._reader.current_message)

    def _act_list_delete(self) -> None:
        # Se houver itens marcados no modo seleção, exclui o lote; senão exclui a mensagem atual
        if self._selection_mode and self._checked_keys:
            self._run_batch_action("delete")
        else:
            self._act_current_delete()

    def _act_current_toggle_read(self) -> None:
        if self._reader.current_message:
            self._on_toggle_read_msg(self._reader.current_message)

    def _act_current_toggle_star(self) -> None:
        if self._reader.current_message:
            self._on_toggle_star_msg(self._reader.current_message)

    def _mark_all_visible_read(self) -> None:
        acc = self._active_account()
        if not acc:
            return
        msgs = self._app.db.list_messages(
            account_id=acc.id,
            folder=None if self._virtual_mode else self._selected_folder,
            starred_only=self._virtual_mode == "starred",
            unread_only=True,
            search=self._search_text,
            limit=500,
        )
        if not msgs:
            self.show_toast("Nenhum e-mail não lido nesta pasta.")
            return
        self._set_messages_read_state(msgs, True)
        self.show_toast(f"{len(msgs)} marcados como lidos")

    # ------------------------------------------------------------------
    # Popovers de menu e contas
    # ------------------------------------------------------------------
    def _build_app_menu_popover(self) -> Gtk.Popover:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)

        items = [
            ("preferences-system-symbolic", "Contas e configurações (Ctrl+,)", lambda: self._app.open_settings()),
            ("view-refresh-symbolic", "Sincronizar agora (F5)", lambda: self._app.trigger_sync()),
            ("selection-mode-symbolic", "Alternar seleção múltipla", lambda: self._set_selection_mode(not self._selection_mode)),
            ("help-about-symbolic", "Atalhos de teclado (?)", self._open_shortcuts),
            None,
            ("application-exit-symbolic", "Sair completamente", lambda: self._app.quit_app()),
        ]
        for item in items:
            if item is None:
                box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
                continue
            icon, label, cb = item
            btn = Gtk.Button()
            btn.add_css_class("flat")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            inner.append(Gtk.Image.new_from_icon_name(icon))
            inner.append(Gtk.Label(label=label, xalign=0.0))
            btn.set_child(inner)
            btn.connect("clicked", lambda _b, fn=cb, p=pop: (p.popdown(), fn()))
            box.append(btn)

        pop.set_child(box)
        return pop

    def _rebuild_account_footer(self) -> None:
        acc = self._active_account()
        if acc:
            initials = (acc.name or acc.email or "?").strip()[:1].upper()
            self._acc_avatar.set_text(initials)
            self._acc_name_lbl.set_text(acc.display_label)
            self._acc_email_lbl.set_text(acc.email)
            self._status_account_lbl.set_text(acc.email)
        else:
            self._acc_avatar.set_text("+")
            self._acc_name_lbl.set_text("Adicionar conta")
            self._acc_email_lbl.set_text("Nenhuma conta conectada")
            self._status_account_lbl.set_text("sem conta")

        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)

        for a in self._app.settings.accounts:
            btn = Gtk.Button()
            btn.add_css_class("flat")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            mark = "● " if acc and a.id == acc.id else "   "
            inner.append(Gtk.Label(label=f"{mark}{a.email}", xalign=0.0))
            btn.set_child(inner)
            btn.connect("clicked", lambda _b, aid=a.id, p=pop: (p.popdown(), self._switch_account(aid)))
            box.append(btn)

        if self._app.settings.accounts:
            box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        cfg_btn = Gtk.Button(label="Gerenciar contas e configurações...")
        cfg_btn.add_css_class("flat")
        cfg_btn.connect("clicked", lambda _b, p=pop: (p.popdown(), self._app.open_settings()))
        box.append(cfg_btn)

        pop.set_child(box)
        self._account_btn.set_popover(pop)

    def _switch_account(self, account_id: str) -> None:
        self._app.settings.active_account_id = account_id
        save_settings(self._app.settings)
        self._virtual_mode = ""
        self._selected_folder = None
        self._current_thread_key = None
        self._current_msg_id = None
        self._set_selection_mode(False)
        self._reader.clear()
        self.reload_all()

    def _open_shortcuts(self) -> None:
        ShortcutHelpWindow(self).present()

    # ------------------------------------------------------------------
    # Ciclo de vida da janela
    # ------------------------------------------------------------------
    def cleanup_timers(self) -> None:
        if self._search_timer_id:
            GLib.source_remove(self._search_timer_id)
            self._search_timer_id = 0

    def _on_close_request(self, _win: Gtk.Window) -> bool:
        w, h = self.get_width(), self.get_height()
        if w > 400 and h > 300:
            self._app.settings.window_width = w
            self._app.settings.window_height = h
            save_settings(self._app.settings)

        if self._app.settings.close_to_tray and not self._app.is_quitting:
            self.set_visible(False)
            self._app.tray.refresh_menu()
            return True
        return False

    def _toggle_sidebar(self, _btn: Gtk.Button) -> None:
        vis = not self._sidebar.get_visible()
        self._sidebar.set_visible(vis)
        self._app.settings.sidebar_visible = vis
        save_settings(self._app.settings)

    def _on_thread_grouping_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._app.settings.group_conversations = btn.get_active()
        save_settings(self._app.settings)
        self._checked_keys.clear()
        self._update_batch_ui()
        self.reload_messages()

    def show_toast(self, text: str) -> None:
        self._toast_overlay.add_toast(Adw.Toast.new(text))

    def set_sync_status(self, syncing: bool, error: str = "") -> None:
        self._sync_spinner.set_visible(syncing)
        self._sync_btn.set_sensitive(not syncing)
        if syncing:
            self._last_sync_text = "· sincronizando..."
        else:
            if error:
                self._last_sync_text = "· erro de sincronização"
                self.show_toast(f"Sync: {error}")
            else:
                self._last_sync_text = f"· atualizado {datetime.now().strftime('%H:%M')}"
        self._status_sync_lbl.set_text(self._last_sync_text)

    def set_sync_progress(self, detail: str) -> None:
        self._last_sync_text = f"· sincronizando {detail}"
        self._status_sync_lbl.set_text(self._last_sync_text)

    def refresh_theme(self) -> None:
        self._reader.refresh_theme()

    # ------------------------------------------------------------------
    # Pastas e mensagens
    # ------------------------------------------------------------------
    def _active_account(self) -> AccountConfig | None:
        return self._app.settings.get_active_account()

    def reload_all(self) -> None:
        self._rebuild_account_footer()
        acc = self._active_account()
        if not acc:
            self._clear_folders()
            self._list_stack.set_visible_child_name("no_account")
            self._reader.clear()
            self._update_mode_badge()
            return
        self.reload_folders()
        self.reload_messages()

    def _clear_folders(self) -> None:
        while child := self._folder_list.get_first_child():
            self._folder_list.remove(child)
        self._folder_rows_meta.clear()

    def reload_folders(self) -> None:
        acc = self._active_account()
        if not acc:
            self._clear_folders()
            return

        folders = self._app.db.get_folders(acc.id)
        if not folders:
            folders = [
                FolderRecord(
                    account_id=acc.id,
                    remote_name="INBOX",
                    role="inbox",
                    display_name="Caixa de Entrada",
                )
            ]

        inbox = next((f for f in folders if f.role == "inbox"), folders[0])
        inbox_unread = inbox.remote_unread if inbox.remote_unread > inbox.unread_count else inbox.unread_count
        starred_cnt = self._app.db.get_starred_count(acc.id)

        valid_remotes = {f.remote_name for f in folders}
        if not self._virtual_mode and (not self._selected_folder or self._selected_folder not in valid_remotes):
            self._selected_folder = inbox.remote_name

        self._clear_folders()

        def folder_display_count(f: FolderRecord) -> tuple[int, bool]:
            """Retorna (numero_para_exibir, destacar_em_accent)."""
            unread = max(f.unread_count, f.remote_unread)
            total = max(f.total_count, f.remote_total)
            if f.role in ("inbox", "junk"):
                return (unread, True) if unread > 0 else (total, False)
            if f.role in ("drafts", "sent", "trash", "archive"):
                if f.role == "archive" and unread > 0:
                    return (unread, True)
                return (total, False)
            # custom
            if unread > 0:
                return (unread, True)
            return (total, False)

        # Ordem estilo Omamail: Inbox, Não lidos, Com estrela, Rascunhos, Enviados, Arquivo, Spam, Lixeira + Pastas
        primary_entries: list[tuple[str, str, str, int, bool]] = [
            (inbox.remote_name, "inbox", "Caixa de Entrada", inbox_unread, True),
            ("__UNREAD__", "unread", "Não lidos", inbox_unread, True),
            ("__STARRED__", "starred", "Com estrela", starred_cnt, False),
        ]
        for role in ("drafts", "sent", "archive", "junk", "trash"):
            match = next((f for f in folders if f.role == role), None)
            if match:
                cnt, highlight = folder_display_count(match)
                primary_entries.append((match.remote_name, role, match.display_name, cnt, highlight))

        custom_entries = []
        for f in folders:
            if f.role == "custom":
                cnt, highlight = folder_display_count(f)
                custom_entries.append((f.remote_name, "custom", f.display_name, cnt, highlight))

        select_row: Gtk.ListBoxRow | None = None

        def add_folder_row(key: str, role: str, label: str, count: int, highlight: bool) -> None:
            nonlocal select_row
            row = Gtk.ListBoxRow()
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            icon = Gtk.Image.new_from_icon_name(FOLDER_ICONS.get(role, "folder-symbolic"))
            icon.set_pixel_size(13)
            lbl = Gtk.Label(label=label, xalign=0.0)
            lbl.set_hexpand(True)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            box.append(icon)
            box.append(lbl)

            if count > 0:
                badge = Gtk.Label(label=str(count))
                badge.add_css_class("om-folder-count" if highlight else "om-folder-count-dim")
                box.append(badge)

            row.set_child(box)
            self._folder_list.append(row)
            self._folder_rows_meta.append((key, role, label))

            is_match = (
                (self._virtual_mode == "unread" and key == "__UNREAD__")
                or (self._virtual_mode == "starred" and key == "__STARRED__")
                or (not self._virtual_mode and key == self._selected_folder)
            )
            if is_match:
                select_row = row

        for entry in primary_entries:
            add_folder_row(*entry)

        if custom_entries:
            sep_row = Gtk.ListBoxRow()
            sep_row.set_selectable(False)
            sep_row.set_activatable(False)
            sec = Gtk.Label(label="PASTAS", xalign=0.0)
            sec.add_css_class("om-section-title")
            sep_row.set_child(sec)
            self._folder_list.append(sep_row)
            self._folder_rows_meta.append(("__HEADER__", "header", ""))

            for entry in custom_entries:
                add_folder_row(*entry)

        if select_row is not None:
            self._reloading_folders = True
            try:
                self._folder_list.select_row(select_row)
            finally:
                self._reloading_folders = False

    def _on_folder_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if self._reloading_folders or row is None:
            return
        idx = row.get_index()
        if idx < 0 or idx >= len(self._folder_rows_meta):
            return
        key, role, _label = self._folder_rows_meta[idx]
        if key == "__HEADER__":
            return
        self._active_role = role
        if key == "__UNREAD__":
            self._virtual_mode = "unread"
        elif key == "__STARRED__":
            self._virtual_mode = "starred"
        else:
            self._virtual_mode = ""
            self._selected_folder = key

        self._checked_keys.clear()
        self._update_batch_ui()
        self._update_mode_badge()
        self.reload_messages()

        # Se clicou numa pasta customizada ainda sem mensagens locais, sincroniza sob demanda
        if not self._virtual_mode and self._selected_folder:
            acc = self._active_account()
            if acc:
                f_rec = next((f for f in self._app.db.get_folders(acc.id) if f.remote_name == self._selected_folder), None)
                if f_rec and f_rec.total_count == 0 and f_rec.remote_total > 0:
                    self._app.trigger_sync(acc.id, target_folder=self._selected_folder)

    def _update_mode_badge(self) -> None:
        if self._selection_mode and self._checked_keys:
            self._mode_badge.set_text(f"SELEÇÃO ({len(self._checked_keys)})")
            return
        badge = MODE_BADGE_MAP.get(self._active_role, (self._selected_folder or "MAIL").upper()[:12])
        self._mode_badge.set_text(badge)

    def _fetch_visible_threads(self, acc: AccountConfig) -> list[ThreadSummary]:
        starred_only = self._virtual_mode == "starred"
        unread_only = self._virtual_mode == "unread"
        folder = None if self._virtual_mode else self._selected_folder

        if self._app.settings.group_conversations:
            return self._app.db.list_threads(
                account_id=acc.id,
                folder=folder,
                starred_only=starred_only,
                unread_only=unread_only,
                search=self._search_text,
            )

        msgs = self._app.db.list_messages(
            account_id=acc.id,
            folder=folder,
            starred_only=starred_only,
            unread_only=unread_only,
            search=self._search_text,
        )
        return [
            ThreadSummary(
                thread_key=f"msg-{m.id}",
                latest=m,
                message_ids=[m.id],
                count=1,
                unread_count=0 if m.is_read else 1,
                any_starred=m.is_starred,
                any_attachments=m.has_attachments,
                participants=m.from_name or m.from_addr or "Desconhecido",
            )
            for m in msgs
        ]

    def reload_messages(self) -> None:
        acc = self._active_account()
        if not acc:
            self._list_stack.set_visible_child_name("no_account")
            return

        threads = self._fetch_visible_threads(acc)

        while child := self._msg_list.get_first_child():
            self._msg_list.remove(child)
        self._row_by_key.clear()

        if not threads:
            self._list_stack.set_visible_child_name("empty")
            self._update_batch_ui()
            return

        selected_row: MessageRow | None = None
        for t in threads:
            row = MessageRow(
                thread=t,
                selection_mode=self._selection_mode,
                is_checked=t.thread_key in self._checked_keys,
                on_toggle_star=self._on_toggle_star_thread,
                on_toggle_check=self._on_row_checked,
                on_context_action=self._on_context_action,
            )
            self._msg_list.append(row)
            self._row_by_key[t.thread_key] = row
            if t.thread_key == self._current_thread_key or (
                self._current_msg_id is not None and self._current_msg_id in t.message_ids
            ):
                selected_row = row

        self._list_stack.set_visible_child_name("list")
        if selected_row is not None:
            self._reloading_messages = True
            try:
                self._msg_list.select_row(selected_row)
            finally:
                self._reloading_messages = False
        self._update_batch_ui()

    def open_message_by_id(self, msg_id: int) -> None:
        full = self._app.db.get_message(msg_id)
        if not full:
            return
        self._app.settings.active_account_id = full.account_id
        self._virtual_mode = ""
        self._selected_folder = full.folder
        self._current_msg_id = full.id
        self.reload_all()
        self._open_thread_messages([full], full.id)

    def _on_message_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if self._reloading_messages or not isinstance(row, MessageRow):
            return
        self._current_thread_key = row.thread.thread_key
        full_msgs = self._app.db.get_messages_by_ids(row.thread.message_ids)
        if not full_msgs:
            return
        self._current_msg_id = full_msgs[-1].id
        self._open_thread_messages(full_msgs, self._current_msg_id)

    def _open_thread_messages(self, msgs: list[MessageRecord], active_id: int) -> None:
        self._reader.show_thread(msgs, active_msg_id=active_id)
        self._update_actionbar_sensitivity()
        active = next((m for m in msgs if m.id == active_id), msgs[-1])
        if not active.is_read:
            self._set_messages_read_state([active], True)

    def _on_thread_msg_focused(self, msg: MessageRecord) -> None:
        self._current_msg_id = msg.id
        if not msg.is_read:
            self._set_messages_read_state([msg], True)

    # ------------------------------------------------------------------
    # Seleção múltipla e ações em lote
    # ------------------------------------------------------------------
    def _on_selection_mode_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._set_selection_mode(btn.get_active())

    def _set_selection_mode(self, enabled: bool) -> None:
        self._selection_mode = enabled
        if self._select_toggle.get_active() != enabled:
            self._select_toggle.set_active(enabled)
        if not enabled:
            self._checked_keys.clear()
        for row in self._row_by_key.values():
            row.set_selection_mode(enabled)
        self._update_batch_ui()

    def _on_row_checked(self, thread: ThreadSummary, checked: bool) -> None:
        if checked:
            if not self._selection_mode:
                self._set_selection_mode(True)
            self._checked_keys.add(thread.thread_key)
        else:
            self._checked_keys.discard(thread.thread_key)
        self._update_batch_ui()

    def _on_select_all_toggled(self, chk: Gtk.CheckButton) -> None:
        select_all = chk.get_active()
        self._checked_keys.clear()
        for key, row in self._row_by_key.items():
            row.set_checked(select_all)
            if select_all:
                self._checked_keys.add(key)
        self._update_batch_ui(update_checkbox=False)

    def _update_batch_ui(self, update_checkbox: bool = True) -> None:
        n = len(self._checked_keys)
        self._batch_revealer.set_reveal_child(self._selection_mode or n > 0)
        word = "selecionado" if n == 1 else "selecionados"
        self._batch_count_lbl.set_text(f"{n} {word}")
        if update_checkbox:
            all_selected = n > 0 and n == len(self._row_by_key)
            self._select_all_chk.handler_block_by_func(self._on_select_all_toggled)
            self._select_all_chk.set_active(all_selected)
            self._select_all_chk.handler_unblock_by_func(self._on_select_all_toggled)
        self._update_mode_badge()

    def _get_checked_messages(self) -> list[MessageRecord]:
        ids: list[int] = []
        for key in list(self._checked_keys):
            row = self._row_by_key.get(key)
            if row:
                ids.extend(row.thread.message_ids)
        return self._app.db.get_messages_by_ids(list(dict.fromkeys(ids)))

    def _run_batch_action(self, action: str) -> None:
        msgs = self._get_checked_messages()
        if not msgs:
            self.show_toast("Selecione ao menos uma conversa.")
            return

        if action == "read":
            self._set_messages_read_state(msgs, True)
            self.show_toast(f"{len(msgs)} marcados como lidos")
        elif action == "unread":
            self._set_messages_read_state(msgs, False)
            self.show_toast(f"{len(msgs)} marcados como não lidos")
        elif action == "star":
            self._set_messages_star_state(msgs, True)
            self.show_toast(f"{len(msgs)} favoritados")
        elif action == "archive":
            self._move_messages_batch(msgs, "archive", f"{len(msgs)} arquivados")
        elif action == "delete":
            self._request_delete_messages(msgs)

        self._set_selection_mode(False)

    # ------------------------------------------------------------------
    # Menu de contexto (botão direito)
    # ------------------------------------------------------------------
    def _on_context_action(self, action: str, thread: ThreadSummary) -> None:
        msgs = self._app.db.get_messages_by_ids(thread.message_ids)
        if not msgs:
            return
        latest = msgs[-1]

        if action == "reply":
            self._on_reply(latest, False)
        elif action == "reply_all":
            self._on_reply(latest, True)
        elif action == "forward":
            self._on_forward(latest)
        elif action == "toggle_read":
            mark_read = thread.unread_count > 0
            self._set_messages_read_state(msgs, mark_read)
            self.show_toast("Marcado como lido" if mark_read else "Marcado como não lido")
        elif action == "toggle_star":
            self._set_messages_star_state(msgs, not thread.any_starred)
        elif action == "select":
            self._set_selection_mode(True)
            row = self._row_by_key.get(thread.thread_key)
            if row:
                row.set_checked(True)
                self._checked_keys.add(thread.thread_key)
                self._update_batch_ui()
        elif action == "archive":
            self._move_messages_batch(msgs, "archive", "Conversa arquivada")
        elif action == "delete":
            self._request_delete_messages(msgs)

    # ------------------------------------------------------------------
    # Busca
    # ------------------------------------------------------------------
    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._search_text = entry.get_text()
        if self._search_timer_id:
            GLib.source_remove(self._search_timer_id)
        self._search_timer_id = GLib.timeout_add(160, self._run_debounced_search)

    def _run_debounced_search(self) -> bool:
        self._search_timer_id = 0
        self.reload_messages()
        return False

    # ------------------------------------------------------------------
    # Operações de leitura/estrela/mover (individuais e em lote)
    # ------------------------------------------------------------------
    def _group_by_account_folder(
        self, msgs: list[MessageRecord]
    ) -> dict[str, dict[str, list[int]]]:
        grouped: dict[str, dict[str, list[int]]] = {}
        for m in msgs:
            grouped.setdefault(m.account_id, {}).setdefault(m.folder, []).append(m.uid)
        return grouped

    def _set_messages_read_state(self, msgs: list[MessageRecord], is_read: bool) -> None:
        changed_ids: set[int] = set()
        for m in msgs:
            self._app.db.update_message_flags_by_id(m.id, is_read=is_read)
            m.is_read = is_read
            changed_ids.add(m.id)

        self.reload_folders()
        # Atualiza visualmente in-place para preservar scroll/foco (só recarrega se estiver na aba Não lidos)
        if self._virtual_mode == "unread":
            self.reload_messages()
        else:
            for row in self._row_by_key.values():
                if any(mid in changed_ids for mid in row.thread.message_ids):
                    row.set_unread_visual(not is_read)

        self._app.update_unread_badge()

        grouped = self._group_by_account_folder(msgs)
        for acc_id, folder_uids in grouped.items():
            acc = self._app.settings.get_account(acc_id)
            if acc:
                threading.Thread(
                    target=self._safe_batch_flag,
                    args=(acc, folder_uids, r"\Seen", is_read),
                    daemon=True,
                ).start()

    def _set_messages_star_state(self, msgs: list[MessageRecord], is_starred: bool) -> None:
        changed_ids: set[int] = set()
        for m in msgs:
            self._app.db.update_message_flags_by_id(m.id, is_starred=is_starred)
            m.is_starred = is_starred
            changed_ids.add(m.id)

        if self._reader.current_message and any(m.id == self._reader.current_message.id for m in msgs):
            self._reader.update_star_state(is_starred)
        self.reload_folders()
        if self._virtual_mode == "starred":
            self.reload_messages()
        else:
            for row in self._row_by_key.values():
                if any(mid in changed_ids for mid in row.thread.message_ids):
                    row.set_starred_visual(is_starred)

        grouped = self._group_by_account_folder(msgs)
        for acc_id, folder_uids in grouped.items():
            acc = self._app.settings.get_account(acc_id)
            if acc:
                threading.Thread(
                    target=self._safe_batch_flag,
                    args=(acc, folder_uids, r"\Flagged", is_starred),
                    daemon=True,
                ).start()

    def _request_delete_messages(self, msgs: list[MessageRecord]) -> None:
        """Move para a Lixeira ou pede confirmação explícita se já estiver na Lixeira."""
        if not msgs:
            return
        acc = self._app.settings.get_account(msgs[0].account_id)
        if not acc:
            return
        trash = self._app.db.get_folder_by_role(acc.id, "trash")
        permanent = any(not trash or m.folder == trash.remote_name for m in msgs)

        if permanent:
            dlg = Adw.AlertDialog.new(
                "Excluir permanentemente?",
                f"{len(msgs)} mensagem(ns) será(ão) apagada(s) definitivamente do servidor.",
            )
            dlg.add_response("cancel", "Cancelar")
            dlg.add_response("delete", "Excluir")
            dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
            dlg.set_default_response("cancel")
            dlg.set_close_response("cancel")
            dlg.connect(
                "response",
                lambda _d, resp, targets=list(msgs): (
                    self._execute_delete_messages(targets, permanent=True) if resp == "delete" else None
                ),
            )
            dlg.present(self)
        else:
            self._execute_delete_messages(msgs, permanent=False)

    def _execute_delete_messages(self, msgs: list[MessageRecord], permanent: bool) -> None:
        if permanent:
            label = (
                "E-mail excluído permanentemente"
                if len(msgs) == 1
                else f"{len(msgs)} e-mails excluídos permanentemente"
            )
            self._move_messages_batch(msgs, "__PERMANENT_DELETE__", label)
        else:
            label = (
                "Movido para a lixeira"
                if len(msgs) == 1
                else f"{len(msgs)} movidos para a lixeira"
            )
            self._move_messages_batch(msgs, "trash", label)

    def _move_messages_batch(self, msgs: list[MessageRecord], role: str, toast_text: str) -> None:
        acc = self._active_account()
        if not acc:
            return
        dst_name: str | None = None
        if role != "__PERMANENT_DELETE__":
            target_folder = self._app.db.get_folder_by_role(acc.id, role)
            if role == "archive" and not target_folder:
                self.show_toast("Pasta de Arquivo não encontrada nesta conta.")
                return
            if role == "junk" and not target_folder:
                self.show_toast("Pasta de Spam não encontrada nesta conta.")
                return
            dst_name = target_folder.remote_name if target_folder else None

        for m in msgs:
            self._app.db.delete_message_by_id(m.id)
            if dst_name and dst_name != m.folder:
                self._app.db.adjust_folder_counts(
                    m.account_id,
                    dst_name,
                    total_delta=1,
                    unread_delta=0 if m.is_read else 1,
                )
            if self._current_msg_id == m.id:
                self._current_msg_id = None
                self._reader.clear()
                self._update_actionbar_sensitivity()

        self.reload_folders()
        self.reload_messages()
        self._app.update_unread_badge()
        self.show_toast(toast_text)

        grouped = self._group_by_account_folder(msgs)
        for acc_id, folder_uids in grouped.items():
            account = self._app.settings.get_account(acc_id)
            if account:
                threading.Thread(
                    target=self._safe_batch_move,
                    args=(account, folder_uids, dst_name),
                    daemon=True,
                ).start()

    def _on_toggle_star_thread(self, thread: ThreadSummary) -> None:
        msgs = self._app.db.get_messages_by_ids(thread.message_ids)
        if msgs:
            self._set_messages_star_state(msgs, not thread.any_starred)

    def _on_toggle_star_msg(self, msg: MessageRecord) -> None:
        self._set_messages_star_state([msg], not msg.is_starred)

    def _on_toggle_read_msg(self, msg: MessageRecord) -> None:
        new_state = not msg.is_read
        self._set_messages_read_state([msg], new_state)
        self.show_toast("Marcado como lido" if new_state else "Marcado como não lido")

    def _on_archive_msg(self, msg: MessageRecord) -> None:
        self._move_messages_batch([msg], "archive", "E-mail arquivado")

    def _on_delete_msg(self, msg: MessageRecord) -> None:
        self._request_delete_messages([msg])

    def _on_reply(self, msg: MessageRecord, reply_all: bool) -> None:
        self._app.open_compose(reply_to=msg, reply_all=reply_all)

    def _on_forward(self, msg: MessageRecord) -> None:
        self._app.open_compose(forward_msg=msg)

    def _report_remote_error(self, context: str, exc: Exception) -> None:
        if not self._app.is_quitting:
            GLib.idle_add(lambda: (self.show_toast(f"Falha ao sincronizar {context} no servidor: {exc}"), False)[1])

    def _safe_batch_flag(
        self, acc: AccountConfig, folder_uids: dict[str, list[int]], flag: str, enabled: bool
    ) -> None:
        try:
            set_remote_flags_batch(acc, folder_uids, flag, enabled)
        except Exception as exc:
            self._report_remote_error("marcadores", exc)

    def _safe_batch_move(
        self, acc: AccountConfig, folder_uids: dict[str, list[int]], dst: str | None
    ) -> None:
        try:
            move_remote_messages_batch(acc, folder_uids, dst)
        except Exception as exc:
            self._report_remote_error("movimentação", exc)

    def _safe_remote_move(
        self, acc: AccountConfig, src_folder: str, dst_folder: str | None, uid: int
    ) -> None:
        try:
            move_remote_message(acc, src_folder, dst_folder, uid)
        except Exception as exc:
            self._report_remote_error("exclusão", exc)

    # ------------------------------------------------------------------
    # Atalhos de teclado estilo Omamail
    # ------------------------------------------------------------------
    def _on_key_pressed(
        self, _ctrl: Gtk.EventControllerKey, keyval: int, _keycode: int, state: Gdk.ModifierType
    ) -> bool:
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if keyval == Gdk.KEY_F5 or (ctrl and keyval in (Gdk.KEY_r, Gdk.KEY_R)):
            self._app.trigger_sync()
            return True
        if ctrl and keyval in (Gdk.KEY_n, Gdk.KEY_N):
            self._app.open_compose()
            return True
        if ctrl and keyval == Gdk.KEY_comma:
            self._app.open_settings()
            return True
        if ctrl and keyval in (Gdk.KEY_equal, Gdk.KEY_plus):
            self._reader.adjust_zoom(0.1)
            return True
        if ctrl and keyval == Gdk.KEY_minus:
            self._reader.adjust_zoom(-0.1)
            return True
        if ctrl and keyval == Gdk.KEY_0:
            self._reader.adjust_zoom(None)
            return True

        focus = self.get_focus()
        if isinstance(focus, (Gtk.Editable, Gtk.TextView, Gtk.SearchEntry)):
            if keyval == Gdk.KEY_Escape and isinstance(focus, Gtk.SearchEntry):
                self._search_entry.set_text("")
                self._msg_list.grab_focus()
                return True
            return False

        if keyval == Gdk.KEY_Escape and self._selection_mode:
            self._set_selection_mode(False)
            return True
        if keyval == Gdk.KEY_question:
            self._open_shortcuts()
            return True
        if keyval == Gdk.KEY_slash:
            self._search_entry.grab_focus()
            return True
        if keyval in (Gdk.KEY_c, Gdk.KEY_C):
            self._app.open_compose()
            return True
        if keyval in (Gdk.KEY_j, Gdk.KEY_J):
            self._step_selection(1)
            return True
        if keyval in (Gdk.KEY_k, Gdk.KEY_K):
            self._step_selection(-1)
            return True
        if keyval in (Gdk.KEY_x, Gdk.KEY_X):
            sel = self._msg_list.get_selected_row()
            if isinstance(sel, MessageRow):
                new_state = sel.thread.thread_key not in self._checked_keys
                self._on_row_checked(sel.thread, new_state)
                sel.set_checked(new_state)
            return True

        cur = self._reader.current_message
        if cur:
            if keyval in (Gdk.KEY_r, Gdk.KEY_R):
                self._on_reply(cur, False)
                return True
            if keyval in (Gdk.KEY_a, Gdk.KEY_A):
                self._on_reply(cur, True)
                return True
            if keyval in (Gdk.KEY_f, Gdk.KEY_F):
                self._on_forward(cur)
                return True
            if keyval in (Gdk.KEY_s, Gdk.KEY_S):
                self._on_toggle_star_msg(cur)
                return True
            if keyval in (Gdk.KEY_u, Gdk.KEY_U):
                self._on_toggle_read_msg(cur)
                return True
            if keyval in (Gdk.KEY_e, Gdk.KEY_E):
                self._on_archive_msg(cur)
                return True
            if keyval == Gdk.KEY_Delete:
                self._on_delete_msg(cur)
                return True
        return False

    def _step_selection(self, delta: int) -> None:
        sel = self._msg_list.get_selected_row()
        idx = sel.get_index() + delta if sel else 0
        nxt = self._msg_list.get_row_at_index(max(0, idx))
        if nxt:
            self._msg_list.select_row(nxt)
            nxt.grab_focus()
