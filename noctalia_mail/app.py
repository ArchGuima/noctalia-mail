"""Aplicação principal Adw.Application com instância única, tray SNI, sync e monitor de tema."""

from __future__ import annotations

import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("WebKit", "6.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import APP_ID, APP_NAME
from .config import load_settings
from .db import MailDatabase, MessageRecord
from .mail_engine import sync_account
from .notifications import DesktopNotifier
from .theme import APP_CSS, NOCTALIA_GTK4_CSS
from .tray import NoctaliaTrayIcon
from .ui.compose_window import ComposeWindow
from .ui.main_window import MainWindow
from .ui.settings_dialog import SettingsWindow


class NoctaliaMailApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self.settings = load_settings()
        self.db = MailDatabase()
        self.is_quitting = False
        self._window: MainWindow | None = None
        self._settings_win: SettingsWindow | None = None
        self._sync_lock = threading.Lock()
        self._syncing = False
        self._pending_sync: tuple[str | None, str | None] | None = None
        self._sync_thread: threading.Thread | None = None
        self._sync_timer_id = 0
        self._theme_debounce_id = 0
        self._css_monitor: Gio.FileMonitor | None = None
        self._start_minimized = False

        self.tray = NoctaliaTrayIcon(
            on_toggle_window=self.toggle_main_window,
            on_compose=self.open_compose,
            on_sync=self.trigger_sync,
            on_settings=self.open_settings,
            on_quit=self.quit_app,
            is_window_visible=self._is_window_visible,
        )
        self.notifier = DesktopNotifier(on_open_message=self._open_from_notification)

        self.add_main_option(
            "minimized",
            ord("m"),
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Iniciar minimizado na bandeja do Noctalia",
            None,
        )

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        GLib.set_application_name(APP_NAME)
        GLib.set_prgname(APP_ID)

        # Mantém o app ativo em segundo plano mesmo com a janela oculta no tray
        self.hold()

        # Carrega CSS minimalista adaptado às variáveis do Noctalia
        provider = Gtk.CssProvider()
        provider.load_from_string(APP_CSS)
        display = Gdk.Display.get_default()
        if display:
            Gtk.StyleContext.add_provider_for_display(
                display,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

        self._watch_noctalia_theme()
        self.tray.start()
        self.notifier.start()
        self.update_unread_badge()
        self._reschedule_sync_timer()

        # Primeira sincronização após 2s se houver contas configuradas
        if self.settings.accounts:
            GLib.timeout_add_seconds(2, self._initial_sync)

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        opts = command_line.get_options_dict().end().unpack()
        self._start_minimized = bool(opts.get("minimized", False))
        self.activate()
        return 0

    def do_activate(self) -> None:
        if self._window is None:
            self._window = MainWindow(self)
            if self._start_minimized:
                self._window.set_visible(False)
                self._start_minimized = False
                self.tray.refresh_menu()
                return
        self._window.set_visible(True)
        self._window.present()
        self.tray.refresh_menu()

    def _is_window_visible(self) -> bool:
        return self._window is not None and self._window.get_visible()

    def toggle_main_window(self) -> None:
        if self._window is None:
            self._window = MainWindow(self)
            self._window.present()
        elif self._window.get_visible():
            self._window.set_visible(False)
        else:
            self._window.set_visible(True)
            self._window.present()
        self.tray.refresh_menu()

    def _open_from_notification(self, msg_id: int) -> None:
        if self._window is None:
            self._window = MainWindow(self)
        self._window.set_visible(True)
        self._window.present()
        self._window.open_message_by_id(msg_id)
        self.tray.refresh_menu()

    def open_compose(
        self,
        reply_to: MessageRecord | None = None,
        reply_all: bool = False,
        forward_msg: MessageRecord | None = None,
    ) -> None:
        if not self.settings.accounts:
            self.open_settings()
            if self._window:
                self._window.show_toast("Adicione uma conta antes de enviar e-mails.")
            return
        win = ComposeWindow(
            parent=self._window if self._is_window_visible() else None,
            accounts=self.settings.accounts,
            active_account_id=self.settings.active_account_id,
            db=self.db,
            on_sent_callback=self._on_email_sent,
            reply_to=reply_to,
            reply_all=reply_all,
            forward_msg=forward_msg,
        )
        win.present()

    def _on_email_sent(self, account_id: str) -> None:
        if self._window:
            self._window.show_toast("E-mail enviado com sucesso!")
        # Sincroniza brevemente para refletir em Enviados
        GLib.timeout_add_seconds(3, lambda: (self.trigger_sync(account_id), False)[1])

    def open_settings(self) -> None:
        if self._settings_win is not None:
            self._settings_win.present()
            return
        self._settings_win = SettingsWindow(
            parent=self._window if self._is_window_visible() else None,
            settings=self.settings,
            db=self.db,
            on_settings_changed=self._on_settings_changed,
        )
        self._settings_win.connect("close-request", self._on_settings_closed)
        self._settings_win.present()

    def _on_settings_closed(self, _win: Gtk.Window) -> bool:
        self._settings_win = None
        return False

    def _on_settings_changed(self, should_sync: bool) -> None:
        self._reschedule_sync_timer()
        if self._window:
            self._window.reload_all()
        self.update_unread_badge()
        if should_sync:
            self.trigger_sync()

    # ------------------------------------------------------------------
    # Sincronização em segundo plano
    # ------------------------------------------------------------------
    def _initial_sync(self) -> bool:
        self.trigger_sync()
        return False

    def _reschedule_sync_timer(self) -> None:
        if self._sync_timer_id:
            GLib.source_remove(self._sync_timer_id)
            self._sync_timer_id = 0
        secs = max(60, int(self.settings.sync_interval_minutes) * 60)
        self._sync_timer_id = GLib.timeout_add_seconds(secs, self._on_periodic_sync)

    def _on_periodic_sync(self) -> bool:
        if self.settings.accounts:
            self.trigger_sync()
        return True

    def trigger_sync(
        self, only_account_id: str | None = None, target_folder: str | None = None
    ) -> None:
        if not self.settings.accounts or self.is_quitting:
            return
        with self._sync_lock:
            if self._syncing:
                # Enfileira para rodar logo após a sincronização atual (não descarta cliques em pastas)
                self._pending_sync = (only_account_id, target_folder)
                return
            self._syncing = True

        self.tray.update_state(syncing=True)
        if self._window:
            self._window.set_sync_status(True)

        targets = [
            a
            for a in self.settings.accounts
            if a.enabled and (only_account_id is None or a.id == only_account_id)
        ]

        def worker() -> None:
            errors: list[str] = []
            new_arrivals: list[dict] = []

            def report_progress(text: str) -> None:
                if not self.is_quitting:
                    GLib.idle_add(self._on_sync_progress, text)

            for acc in targets:
                if self.is_quitting or self.db.is_closed:
                    break
                res = sync_account(
                    account=acc,
                    db=self.db,
                    max_per_folder=self.settings.max_messages_per_folder,
                    target_folder=target_folder,
                    on_progress=report_progress,
                )
                if res.error:
                    errors.append(f"{acc.email}: {res.error}")
                new_arrivals.extend(res.new_inbox_messages)
            if not self.is_quitting:
                GLib.idle_add(self._on_sync_finished, new_arrivals, " | ".join(errors))

        t = threading.Thread(target=worker, daemon=True)
        self._sync_thread = t
        t.start()

    def _on_sync_progress(self, text: str) -> bool:
        if self._window and self._syncing:
            self._window.set_sync_progress(text)
        return False

    def _on_sync_finished(self, new_arrivals: list[dict], error: str) -> bool:
        pending: tuple[str | None, str | None] | None = None
        with self._sync_lock:
            self._syncing = False
            if self._pending_sync is not None:
                pending = self._pending_sync
                self._pending_sync = None

        if self.is_quitting:
            return False

        self.update_unread_badge(syncing=False)
        if self._window:
            self._window.set_sync_status(False, error=error)
            self._window.reload_folders()
            self._window.reload_messages()

        if self.settings.notifications_enabled and new_arrivals:
            for item in new_arrivals[:4]:
                self.notifier.notify_new_mail(
                    msg_id=item["id"],
                    sender=item["from_name"],
                    subject=item["subject"],
                    snippet=item["snippet"],
                )

        if pending is not None:
            self.trigger_sync(only_account_id=pending[0], target_folder=pending[1])
        return False

    def update_unread_badge(self, syncing: bool | None = None) -> None:
        unread = self.db.get_total_unread_inbox()
        self.tray.update_state(unread_count=unread, syncing=syncing)

    # ------------------------------------------------------------------
    # Monitor do tema dinâmico do Noctalia
    # ------------------------------------------------------------------
    def _watch_noctalia_theme(self) -> None:
        try:
            gfile = Gio.File.new_for_path(str(NOCTALIA_GTK4_CSS))
            self._css_monitor = gfile.monitor_file(Gio.FileMonitorFlags.NONE, None)
            self._css_monitor.connect("changed", self._on_noctalia_css_changed)
        except Exception:
            pass

    def _on_noctalia_css_changed(self, *_args) -> None:
        if self._theme_debounce_id:
            GLib.source_remove(self._theme_debounce_id)
        self._theme_debounce_id = GLib.timeout_add(300, self._apply_theme_refresh)

    def _apply_theme_refresh(self) -> bool:
        self._theme_debounce_id = 0
        self.tray.refresh_theme()
        if self._window:
            self._window.refresh_theme()
        return False

    def quit_app(self) -> None:
        from .ui.message_view import cleanup_private_attachments

        self.is_quitting = True
        if self._sync_timer_id:
            GLib.source_remove(self._sync_timer_id)
            self._sync_timer_id = 0
        if self._theme_debounce_id:
            GLib.source_remove(self._theme_debounce_id)
            self._theme_debounce_id = 0
        self.tray.stop()
        self.notifier.stop()
        if self._window:
            self._window.cleanup_timers()
            self._window.destroy()
        if self._sync_thread and self._sync_thread.is_alive():
            self._sync_thread.join(timeout=1.5)
        self.db.close()
        cleanup_private_attachments()
        self.release()
        self.quit()


def main() -> int:
    app = NoctaliaMailApp()
    return app.run(sys.argv)
