"""Janela de contas (presets + teste IMAP/SMTP) e preferências gerais."""

from __future__ import annotations

import threading
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ..config import (
    PROVIDER_PRESETS,
    AccountConfig,
    AppSettings,
    delete_password,
    detect_preset_for_email,
    get_password,
    save_settings,
    store_password,
)
from ..db import MailDatabase
from ..mail_engine import test_account_connection

SECURITY_OPTIONS = ["ssl", "starttls", "none"]
SECURITY_LABELS = ["SSL / TLS", "STARTTLS", "Sem criptografia"]


class AccountEditorWindow(Adw.Window):
    def __init__(
        self,
        parent: Gtk.Window,
        account: AccountConfig | None,
        on_saved: Callable[[AccountConfig], None],
    ) -> None:
        super().__init__(transient_for=parent, modal=True)
        self._editing = account
        self._on_saved = on_saved
        self._preset_keys = list(PROVIDER_PRESETS.keys())
        self._updating_preset = False

        self.set_title("Editar conta" if account else "Adicionar conta de e-mail")
        self.set_default_size(520, 680)

        self._toast_overlay = Adw.ToastOverlay()
        tv = Adw.ToolbarView()

        header = Adw.HeaderBar()
        header.set_show_end_title_buttons(False)
        header.set_show_start_title_buttons(False)

        cancel_btn = Gtk.Button(label="Cancelar")
        cancel_btn.connect("clicked", lambda _b: self.close())
        header.pack_start(cancel_btn)

        self._save_btn = Gtk.Button(label="Salvar")
        self._save_btn.add_css_class("om-accent-btn")
        self._save_btn.connect("clicked", self._on_save_clicked)
        header.pack_end(self._save_btn)

        tv.add_top_bar(header)

        page = Adw.PreferencesPage()

        # Grupo Provedor e Identidade
        grp_id = Adw.PreferencesGroup(title="Conta")
        self._provider_row = Adw.ComboRow(title="Provedor")
        self._provider_row.set_model(
            Gtk.StringList.new([PROVIDER_PRESETS[k]["label"] for k in self._preset_keys])
        )
        self._provider_row.connect("notify::selected", self._on_provider_changed)
        grp_id.add(self._provider_row)

        self._hint_lbl = Gtk.Label(xalign=0.0)
        self._hint_lbl.set_wrap(True)
        self._hint_lbl.add_css_class("om-meta-dim")
        self._hint_lbl.set_margin_top(6)
        self._hint_lbl.set_margin_bottom(4)
        self._hint_lbl.set_margin_start(4)
        grp_id.add(self._hint_lbl)

        self._name_row = Adw.EntryRow(title="Nome de exibição")
        self._email_row = Adw.EntryRow(title="Endereço de e-mail")
        self._email_row.connect("changed", self._on_email_changed)
        self._pass_row = Adw.PasswordEntryRow(title="Senha / Senha de App")
        self._user_row = Adw.EntryRow(title="Usuário de login (opcional)")
        self._sig_row = Adw.EntryRow(title="Assinatura (opcional)")

        for r in (self._name_row, self._email_row, self._pass_row, self._user_row, self._sig_row):
            grp_id.add(r)
        page.add(grp_id)

        # Grupo IMAP
        grp_imap = Adw.PreferencesGroup(title="Recebimento (IMAP)")
        self._imap_host = Adw.EntryRow(title="Servidor IMAP")
        self._imap_port = Adw.SpinRow.new_with_range(1, 65535, 1)
        self._imap_port.set_title("Porta IMAP")
        self._imap_port.set_value(993)
        self._imap_sec = Adw.ComboRow(title="Segurança IMAP")
        self._imap_sec.set_model(Gtk.StringList.new(SECURITY_LABELS))
        grp_imap.add(self._imap_host)
        grp_imap.add(self._imap_port)
        grp_imap.add(self._imap_sec)
        page.add(grp_imap)

        # Grupo SMTP
        grp_smtp = Adw.PreferencesGroup(title="Envio (SMTP)")
        self._smtp_host = Adw.EntryRow(title="Servidor SMTP")
        self._smtp_port = Adw.SpinRow.new_with_range(1, 65535, 1)
        self._smtp_port.set_title("Porta SMTP")
        self._smtp_port.set_value(465)
        self._smtp_sec = Adw.ComboRow(title="Segurança SMTP")
        self._smtp_sec.set_model(Gtk.StringList.new(SECURITY_LABELS))
        grp_smtp.add(self._smtp_host)
        grp_smtp.add(self._smtp_port)
        grp_smtp.add(self._smtp_sec)
        page.add(grp_smtp)

        # Botão Testar Conexão
        grp_test = Adw.PreferencesGroup()
        test_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        test_box.set_halign(Gtk.Align.START)
        self._test_btn = Gtk.Button(label="Testar conexão IMAP/SMTP")
        self._test_btn.connect("clicked", self._on_test_clicked)
        self._test_spinner = Adw.Spinner()
        self._test_spinner.set_size_request(14, 14)
        self._test_spinner.set_valign(Gtk.Align.CENTER)
        self._test_spinner.set_visible(False)
        test_box.append(self._test_btn)
        test_box.append(self._test_spinner)
        grp_test.add(test_box)

        self._test_result = Gtk.Label(xalign=0.0)
        self._test_result.set_wrap(True)
        self._test_result.set_margin_top(8)
        self._test_result.set_visible(False)
        grp_test.add(self._test_result)
        page.add(grp_test)

        scroll = Gtk.ScrolledWindow()
        scroll.set_child(page)
        tv.set_content(scroll)
        self._toast_overlay.set_child(tv)
        self.set_content(self._toast_overlay)

        self._load_initial()

    def _load_initial(self) -> None:
        if self._editing:
            acc = self._editing
            self._updating_preset = True
            if acc.provider in self._preset_keys:
                self._provider_row.set_selected(self._preset_keys.index(acc.provider))
            else:
                self._provider_row.set_selected(self._preset_keys.index("custom"))
            self._updating_preset = False

            self._name_row.set_text(acc.name)
            self._email_row.set_text(acc.email)
            self._user_row.set_text(acc.username)
            self._sig_row.set_text(acc.signature)
            self._imap_host.set_text(acc.imap_host)
            self._imap_port.set_value(acc.imap_port)
            self._imap_sec.set_selected(
                SECURITY_OPTIONS.index(acc.imap_security) if acc.imap_security in SECURITY_OPTIONS else 0
            )
            self._smtp_host.set_text(acc.smtp_host)
            self._smtp_port.set_value(acc.smtp_port)
            self._smtp_sec.set_selected(
                SECURITY_OPTIONS.index(acc.smtp_security) if acc.smtp_security in SECURITY_OPTIONS else 0
            )
            existing_pw = get_password(acc.id, acc.email)
            if existing_pw:
                self._pass_row.set_text(existing_pw)
            self._update_hint()
        else:
            self._provider_row.set_selected(0)  # Gmail
            self._apply_selected_preset()

    def _on_provider_changed(self, *_args) -> None:
        if not self._updating_preset:
            self._apply_selected_preset()

    def _apply_selected_preset(self) -> None:
        key = self._preset_keys[self._provider_row.get_selected()]
        preset = PROVIDER_PRESETS[key]
        self._hint_lbl.set_text(preset["hint"])
        if key != "custom":
            self._imap_host.set_text(preset["imap_host"])
            self._imap_port.set_value(preset["imap_port"])
            self._imap_sec.set_selected(SECURITY_OPTIONS.index(preset["imap_security"]))
            self._smtp_host.set_text(preset["smtp_host"])
            self._smtp_port.set_value(preset["smtp_port"])
            self._smtp_sec.set_selected(SECURITY_OPTIONS.index(preset["smtp_security"]))

    def _update_hint(self) -> None:
        key = self._preset_keys[self._provider_row.get_selected()]
        self._hint_lbl.set_text(PROVIDER_PRESETS[key]["hint"])

    def _on_email_changed(self, entry: Adw.EntryRow) -> None:
        if self._editing:
            return
        detected = detect_preset_for_email(entry.get_text())
        if detected and detected in self._preset_keys:
            idx = self._preset_keys.index(detected)
            if self._provider_row.get_selected() != idx:
                self._provider_row.set_selected(idx)

    def _build_account(self) -> tuple[AccountConfig, str]:
        key = self._preset_keys[self._provider_row.get_selected()]
        preset = PROVIDER_PRESETS[key]
        acc = AccountConfig(
            id=self._editing.id if self._editing else AccountConfig().id,
            name=self._name_row.get_text().strip(),
            email=self._email_row.get_text().strip(),
            username=self._user_row.get_text().strip(),
            provider=key,
            imap_host=self._imap_host.get_text().strip(),
            imap_port=int(self._imap_port.get_value()),
            imap_security=SECURITY_OPTIONS[self._imap_sec.get_selected()],
            smtp_host=self._smtp_host.get_text().strip(),
            smtp_port=int(self._smtp_port.get_value()),
            smtp_security=SECURITY_OPTIONS[self._smtp_sec.get_selected()],
            signature=self._sig_row.get_text().strip(),
            auto_saves_sent=bool(preset.get("auto_saves_sent", False)),
        )
        password = self._pass_row.get_text()
        return acc, password

    def _validate(self, acc: AccountConfig, password: str) -> str | None:
        if (
            "@" not in acc.email
            or any(c in acc.email for c in " \t\r\n")
            or not acc.email.split("@", 1)[0]
            or "." not in acc.email.split("@", 1)[1]
        ):
            return "Informe um endereço de e-mail válido."
        if not password:
            return "Informe a senha ou senha de app."
        if (
            not acc.imap_host
            or not acc.smtp_host
            or any(c in acc.imap_host + acc.smtp_host for c in " \t\r\n")
        ):
            return "Informe servidores IMAP e SMTP válidos."
        loopback = {"127.0.0.1", "localhost", "::1"}
        if acc.imap_security == "none" and acc.imap_host.lower() not in loopback:
            return "IMAP sem criptografia só é permitido para servidores locais (localhost/127.0.0.1)."
        if acc.smtp_security == "none" and acc.smtp_host.lower() not in loopback:
            return "SMTP sem criptografia só é permitido para servidores locais (localhost/127.0.0.1)."
        return None

    def _on_test_clicked(self, _btn: Gtk.Button) -> None:
        acc, pw = self._build_account()
        err = self._validate(acc, pw)
        if err:
            self._toast_overlay.add_toast(Adw.Toast.new(err))
            return

        self._test_btn.set_sensitive(False)
        self._test_spinner.set_visible(True)
        self._test_result.set_visible(False)

        def worker() -> None:
            ok, msg = test_account_connection(acc, pw)
            GLib.idle_add(self._on_test_done, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_test_done(self, ok: bool, msg: str) -> bool:
        self._test_btn.set_sensitive(True)
        self._test_spinner.set_visible(False)
        self._test_result.set_text(f"{'✓ ' if ok else '✕ '}{msg}")
        self._test_result.set_visible(True)
        return False

    def _on_save_clicked(self, _btn: Gtk.Button) -> None:
        acc, pw = self._build_account()
        err = self._validate(acc, pw)
        if err:
            self._toast_overlay.add_toast(Adw.Toast.new(err))
            return
        # Remove entrada antiga do chaveiro caso o e-mail da conta tenha mudado
        if self._editing and self._editing.email != acc.email:
            delete_password(self._editing.id, self._editing.email)
        used_keyring = store_password(acc.id, acc.email, pw)
        if not used_keyring:
            self._toast_overlay.add_toast(
                Adw.Toast.new("Aviso: chaveiro indisponível; senha mantida apenas na memória desta sessão (não gravada em disco).")
            )
        self._on_saved(acc)
        self.close()


class SettingsWindow(Adw.Window):
    def __init__(
        self,
        parent: Gtk.Window | None,
        settings: AppSettings,
        db: MailDatabase,
        on_settings_changed: Callable[[bool], None],
    ) -> None:
        super().__init__(transient_for=parent)
        self._settings = settings
        self._db = db
        self._on_changed = on_settings_changed

        self.set_title("Contas e Configurações")
        self.set_default_size(600, 560)

        self._toast_overlay = Adw.ToastOverlay()
        tv = Adw.ToolbarView()

        header = Adw.HeaderBar()
        self._stack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher()
        switcher.set_stack(self._stack)
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)
        tv.add_top_bar(header)

        # Aba 1: Contas
        accounts_page = Adw.PreferencesPage()
        self._accounts_grp = Adw.PreferencesGroup(
            title="Contas configuradas",
            description="Senhas salvas com segurança no chaveiro do sistema (libsecret).",
        )
        add_btn = Gtk.Button(label="Adicionar conta")
        add_btn.add_css_class("om-accent-btn")
        add_btn.connect("clicked", lambda _b: self._open_editor(None))
        self._accounts_grp.set_header_suffix(add_btn)
        accounts_page.add(self._accounts_grp)
        self._account_rows: list[Gtk.Widget] = []
        self._rebuild_accounts_list()

        self._stack.add_titled_with_icon(accounts_page, "accounts", "Contas", "avatar-default-symbolic")

        # Aba 2: Preferências
        prefs_page = Adw.PreferencesPage()
        grp_sync = Adw.PreferencesGroup(title="Sincronização e Bandeja")

        self._interval_row = Adw.SpinRow.new_with_range(1, 60, 1)
        self._interval_row.set_title("Intervalo de verificação (minutos)")
        self._interval_row.set_value(settings.sync_interval_minutes)
        self._interval_row.connect("notify::value", self._on_pref_updated)
        grp_sync.add(self._interval_row)

        self._tray_row = Adw.SwitchRow(
            title="Minimizar para a bandeja ao fechar",
            subtitle="Mantém o Noctalia Mail recebendo e-mails no tray do Noctalia",
        )
        self._tray_row.set_active(settings.close_to_tray)
        self._tray_row.connect("notify::active", self._on_pref_updated)
        grp_sync.add(self._tray_row)

        self._notif_row = Adw.SwitchRow(
            title="Notificações de novos e-mails",
            subtitle="Exibe notificações nativas no Noctalia",
        )
        self._notif_row.set_active(settings.notifications_enabled)
        self._notif_row.connect("notify::active", self._on_pref_updated)
        grp_sync.add(self._notif_row)

        prefs_page.add(grp_sync)

        grp_priv = Adw.PreferencesGroup(title="Privacidade e Cache")
        self._img_row = Adw.SwitchRow(
            title="Bloquear imagens externas por padrão",
            subtitle="Evita rastreamento por pixels invisíveis em e-mails HTML",
        )
        self._img_row.set_active(settings.block_remote_images)
        self._img_row.connect("notify::active", self._on_pref_updated)
        grp_priv.add(self._img_row)

        self._max_row = Adw.SpinRow.new_with_range(30, 500, 10)
        self._max_row.set_title("Limite de e-mails sincronizados por pasta")
        self._max_row.set_value(settings.max_messages_per_folder)
        self._max_row.connect("notify::value", self._on_pref_updated)
        grp_priv.add(self._max_row)
        prefs_page.add(grp_priv)

        self._stack.add_titled_with_icon(prefs_page, "prefs", "Preferências", "preferences-system-symbolic")

        tv.set_content(self._stack)
        self._toast_overlay.set_child(tv)
        self.set_content(self._toast_overlay)

    def _rebuild_accounts_list(self) -> None:
        for row in self._account_rows:
            self._accounts_grp.remove(row)
        self._account_rows.clear()

        if not self._settings.accounts:
            empty_row = Adw.ActionRow(
                title="Nenhuma conta configurada",
                subtitle="Clique em 'Adicionar conta' para conectar Gmail, Outlook, IMAP/SMTP...",
            )
            self._accounts_grp.add(empty_row)
            self._account_rows.append(empty_row)
            return

        for acc in self._settings.accounts:
            row = Adw.ActionRow(
                title=acc.display_label,
                subtitle=f"{acc.email}  •  {acc.imap_host}",
            )
            edit_btn = Gtk.Button.new_from_icon_name("document-edit-symbolic")
            edit_btn.add_css_class("flat")
            edit_btn.set_valign(Gtk.Align.CENTER)
            edit_btn.set_tooltip_text("Editar conta")
            edit_btn.connect("clicked", lambda _b, a=acc: self._open_editor(a))

            del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            del_btn.add_css_class("flat")
            del_btn.add_css_class("destructive-action")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.set_tooltip_text("Remover conta")
            del_btn.connect("clicked", lambda _b, a=acc: self._remove_account(a))

            row.add_suffix(edit_btn)
            row.add_suffix(del_btn)
            self._accounts_grp.add(row)
            self._account_rows.append(row)

    def _open_editor(self, account: AccountConfig | None) -> None:
        editor = AccountEditorWindow(self, account, self._on_account_saved)
        editor.present()

    def _on_account_saved(self, saved: AccountConfig) -> None:
        replaced = False
        for i, existing in enumerate(self._settings.accounts):
            if existing.id == saved.id:
                self._settings.accounts[i] = saved
                replaced = True
                break
        if not replaced:
            self._settings.accounts.append(saved)
        if not self._settings.active_account_id:
            self._settings.active_account_id = saved.id

        save_settings(self._settings)
        self._rebuild_accounts_list()
        self._toast_overlay.add_toast(Adw.Toast.new(f"Conta {saved.email} salva!"))
        self._on_changed(True)

    def _remove_account(self, acc: AccountConfig) -> None:
        self._settings.accounts = [a for a in self._settings.accounts if a.id != acc.id]
        if self._settings.active_account_id == acc.id:
            self._settings.active_account_id = (
                self._settings.accounts[0].id if self._settings.accounts else ""
            )
        delete_password(acc.id, acc.email)
        self._db.delete_account_data(acc.id)
        save_settings(self._settings)
        self._rebuild_accounts_list()
        self._toast_overlay.add_toast(Adw.Toast.new(f"Conta {acc.email} removida."))
        self._on_changed(False)

    def _on_pref_updated(self, *_args) -> None:
        self._settings.sync_interval_minutes = int(self._interval_row.get_value())
        self._settings.close_to_tray = self._tray_row.get_active()
        self._settings.notifications_enabled = self._notif_row.get_active()
        self._settings.block_remote_images = self._img_row.get_active()
        self._settings.max_messages_per_folder = int(self._max_row.get_value())
        save_settings(self._settings)
        self._on_changed(False)
