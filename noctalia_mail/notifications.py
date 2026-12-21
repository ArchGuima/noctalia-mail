"""Notificações nativas via org.freedesktop.Notifications (integrado ao Noctalia)."""

from __future__ import annotations

from typing import Callable

from gi.repository import Gio, GLib

from . import APP_ID, APP_NAME


class DesktopNotifier:
    def __init__(self, on_open_message: Callable[[int], None]) -> None:
        self._on_open_message = on_open_message
        self._conn: Gio.DBusConnection | None = None
        self._notif_to_msg: dict[int, int] = {}
        self._sub_id = 0

    def start(self) -> None:
        try:
            self._conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self._sub_id = self._conn.signal_subscribe(
                "org.freedesktop.Notifications",
                "org.freedesktop.Notifications",
                "ActionInvoked",
                "/org/freedesktop/Notifications",
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_action_invoked,
                None,
            )
        except Exception:
            self._conn = None

    def stop(self) -> None:
        if self._conn and self._sub_id:
            self._conn.signal_unsubscribe(self._sub_id)
            self._sub_id = 0

    def notify_new_mail(self, msg_id: int, sender: str, subject: str, snippet: str) -> None:
        if not self._conn:
            return
        body = subject
        if snippet:
            body = f"{subject}\n{snippet[:110]}"
        try:
            self._conn.call(
                "org.freedesktop.Notifications",
                "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications",
                "Notify",
                GLib.Variant(
                    "(susssasa{sv}i)",
                    (
                        APP_NAME,
                        0,
                        "mail-unread",
                        sender or "Novo e-mail",
                        body,
                        ["default", "Abrir"],
                        {
                            "desktop-entry": GLib.Variant("s", APP_ID),
                            "category": GLib.Variant("s", "email.arrived"),
                        },
                        6000,
                    ),
                ),
                GLib.VariantType("(u)"),
                Gio.DBusCallFlags.NONE,
                2000,
                None,
                self._on_notify_reply,
                msg_id,
            )
        except Exception:
            pass

    def _on_notify_reply(
        self, conn: Gio.DBusConnection, result: Gio.AsyncResult, msg_id: int
    ) -> None:
        try:
            res = conn.call_finish(result)
            notif_id = int(res.unpack()[0])
            self._notif_to_msg[notif_id] = msg_id
            if len(self._notif_to_msg) > 40:
                oldest = next(iter(self._notif_to_msg))
                self._notif_to_msg.pop(oldest, None)
        except Exception:
            pass

    def _on_action_invoked(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
        _user_data: object,
    ) -> None:
        notif_id, _action_key = params.unpack()
        msg_id = self._notif_to_msg.pop(int(notif_id), None)
        if msg_id is not None:
            GLib.idle_add(self._on_open_message, msg_id)
