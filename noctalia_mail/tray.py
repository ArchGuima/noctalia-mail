"""Tray icon nativo para Noctalia via D-Bus (org.kde.StatusNotifierItem + com.canonical.dbusmenu)."""

from __future__ import annotations

import os
from typing import Callable

from gi.repository import Gio, GLib
from PIL import Image, ImageDraw

from . import APP_NAME
from .theme import read_noctalia_palette

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewOverlayIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
  </interface>
</node>
"""

DBUSMENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{sv})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg name="id" type="i" direction="in"/>
      <arg name="name" type="s" direction="in"/>
      <arg name="value" type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg name="events" type="a(isvu)" direction="in"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="updatesNeeded" type="ai" direction="out"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg name="updatedProps" type="a(ia{sv})"/>
      <arg name="removedProps" type="a(ias)"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg name="revision" type="u"/>
      <arg name="parent" type="i"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg name="id" type="i"/>
      <arg name="timestamp" type="u"/>
    </signal>
  </interface>
</node>
"""

SNI_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"


def _hex_to_rgba(hex_color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    h = (hex_color or "").lstrip("#")
    if len(h) >= 6:
        try:
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)
        except ValueError:
            pass
    return (236, 233, 244, alpha)


def _render_tray_pixmap(size: int, unread_count: int) -> tuple[int, int, bytes]:
    """Desenha um envelope minimalista com badge de não lidos na paleta do Noctalia (ARGB32)."""
    pal = read_noctalia_palette()
    fg = _hex_to_rgba(pal.window_fg, 255)
    accent = _hex_to_rgba(pal.accent_bg, 255)
    bg_cut = _hex_to_rgba(pal.window_bg, 255)

    # Supersampling 4x para bordas super nítidas
    scale = 4
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad_x = int(s * 0.12)
    pad_y = int(s * 0.21)
    x0, y0 = pad_x, pad_y
    x1, y1 = s - pad_x, s - pad_y
    stroke = max(scale * 2, int(s * 0.085))
    radius = int(s * 0.11)

    # Corpo do envelope reto e nítido (sem cantos redondos)
    draw.rectangle([x0, y0, x1, y1], outline=fg, width=stroke)

    # Aba superior em V suave
    mid_x = s // 2
    flap_y = int(y0 + (y1 - y0) * 0.52)
    inset = int(stroke * 0.65)
    draw.line(
        [(x0 + inset, y0 + inset), (mid_x, flap_y), (x1 - inset, y0 + inset)],
        fill=fg,
        width=stroke,
        joint="curve",
    )

    # Badge de e-mails não lidos no canto superior direito
    if unread_count > 0:
        r_outer = int(s * 0.21)
        r_inner = int(s * 0.15)
        cx = int(x1 - s * 0.03)
        cy = int(y0 + s * 0.03)
        draw.ellipse([cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer], fill=bg_cut)
        draw.ellipse([cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner], fill=accent)

    resized = img.resize((size, size), Image.Resampling.LANCZOS)
    raw_rgba = resized.tobytes()
    # Converter RGBA -> ARGB big-endian exigido pelo protocolo StatusNotifierItem
    argb = bytearray(len(raw_rgba))
    argb[0::4] = raw_rgba[3::4]  # A
    argb[1::4] = raw_rgba[0::4]  # R
    argb[2::4] = raw_rgba[1::4]  # G
    argb[3::4] = raw_rgba[2::4]  # B
    return (size, size, bytes(argb))


class NoctaliaTrayIcon:
    """Ícone de bandeja StatusNotifierItem + DBusMenu compatível com Noctalia."""

    MENU_TOGGLE = 1
    MENU_COMPOSE = 2
    MENU_SYNC = 3
    MENU_SEP1 = 4
    MENU_SETTINGS = 5
    MENU_SEP2 = 6
    MENU_QUIT = 7

    def __init__(
        self,
        on_toggle_window: Callable[[], None],
        on_compose: Callable[[], None],
        on_sync: Callable[[], None],
        on_settings: Callable[[], None],
        on_quit: Callable[[], None],
        is_window_visible: Callable[[], bool],
    ) -> None:
        self._on_toggle = on_toggle_window
        self._on_compose = on_compose
        self._on_sync = on_sync
        self._on_settings = on_settings
        self._on_quit = on_quit
        self._is_visible = is_window_visible

        self._unread_count = 0
        self._syncing = False
        self._menu_revision = 1
        self._conn: Gio.DBusConnection | None = None
        self._bus_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._name_owner_id = 0
        self._watcher_id = 0
        self._sni_reg_id = 0
        self._menu_reg_id = 0
        self._pixmaps: list[tuple[int, int, bytes]] = []
        self._rebuild_pixmaps()

    def start(self) -> None:
        self._conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        sni_info = Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces[0]
        menu_info = Gio.DBusNodeInfo.new_for_xml(DBUSMENU_XML).interfaces[0]

        self._sni_reg_id = self._conn.register_object(
            SNI_PATH,
            sni_info,
            self._handle_sni_call,
            self._handle_sni_get_prop,
            None,
        )
        self._menu_reg_id = self._conn.register_object(
            MENU_PATH,
            menu_info,
            self._handle_menu_call,
            self._handle_menu_get_prop,
            None,
        )

        self._name_owner_id = Gio.bus_own_name_on_connection(
            self._conn,
            self._bus_name,
            Gio.BusNameOwnerFlags.NONE,
            self._on_name_acquired,
            None,
        )
        # Re-registra automaticamente caso o Noctalia reinicie
        self._watcher_id = Gio.bus_watch_name_on_connection(
            self._conn,
            "org.kde.StatusNotifierWatcher",
            Gio.BusNameWatcherFlags.NONE,
            lambda *_args: self._register_with_watcher(),
            None,
        )

    def stop(self) -> None:
        if self._watcher_id:
            Gio.bus_unwatch_name(self._watcher_id)
            self._watcher_id = 0
        if self._name_owner_id:
            Gio.bus_unown_name(self._name_owner_id)
            self._name_owner_id = 0
        if self._conn:
            if self._sni_reg_id:
                self._conn.unregister_object(self._sni_reg_id)
                self._sni_reg_id = 0
            if self._menu_reg_id:
                self._conn.unregister_object(self._menu_reg_id)
                self._menu_reg_id = 0

    def update_state(self, unread_count: int | None = None, syncing: bool | None = None) -> None:
        changed_icon = False
        if unread_count is not None and unread_count != self._unread_count:
            self._unread_count = unread_count
            changed_icon = True
        if syncing is not None:
            self._syncing = syncing

        if changed_icon:
            self._rebuild_pixmaps()
            self._emit_sni("NewIcon")
            self._emit_sni("NewStatus", GLib.Variant("(s)", (self._status_str(),)))
        self._emit_sni("NewToolTip")
        self.refresh_menu()

    def refresh_theme(self) -> None:
        self._rebuild_pixmaps()
        self._emit_sni("NewIcon")

    def refresh_menu(self) -> None:
        self._menu_revision += 1
        if self._conn:
            try:
                self._conn.emit_signal(
                    None,
                    MENU_PATH,
                    "com.canonical.dbusmenu",
                    "LayoutUpdated",
                    GLib.Variant("(ui)", (self._menu_revision, 0)),
                )
            except Exception:
                pass

    def _rebuild_pixmaps(self) -> None:
        self._pixmaps = [
            _render_tray_pixmap(24, self._unread_count),
            _render_tray_pixmap(32, self._unread_count),
            _render_tray_pixmap(48, self._unread_count),
        ]

    def _on_name_acquired(self, _conn: Gio.DBusConnection, _name: str) -> None:
        self._register_with_watcher()

    def _register_with_watcher(self) -> None:
        if not self._conn:
            return
        try:
            self._conn.call(
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.kde.StatusNotifierWatcher",
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", (self._bus_name,)),
                None,
                Gio.DBusCallFlags.NONE,
                3000,
                None,
                None,
            )
        except Exception:
            pass

    def _emit_sni(self, signal_name: str, params: GLib.Variant | None = None) -> None:
        if not self._conn:
            return
        try:
            self._conn.emit_signal(
                None,
                SNI_PATH,
                "org.kde.StatusNotifierItem",
                signal_name,
                params,
            )
        except Exception:
            pass

    def _status_str(self) -> str:
        return "NeedsAttention" if self._unread_count > 0 else "Active"

    def _tooltip_subtitle(self) -> str:
        if self._syncing:
            return "Sincronizando mensagens..."
        if self._unread_count == 0:
            return "Nenhum e-mail não lido"
        if self._unread_count == 1:
            return "1 e-mail não lido"
        return f"{self._unread_count} e-mails não lidos"

    # ------------------------------------------------------------------
    # Handlers D-Bus: org.kde.StatusNotifierItem
    # ------------------------------------------------------------------
    def _handle_sni_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _obj_path: str,
        _iface: str,
        method: str,
        _params: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if method == "Activate":
            GLib.idle_add(self._on_toggle)
        elif method == "SecondaryActivate":
            GLib.idle_add(self._on_compose)
        elif method == "ContextMenu":
            GLib.idle_add(self._on_toggle)
        invocation.return_value(None)

    def _handle_sni_get_prop(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _obj_path: str,
        _iface: str,
        prop: str,
    ) -> GLib.Variant:
        if prop == "Category":
            return GLib.Variant("s", "Communications")
        if prop == "Id":
            return GLib.Variant("s", "noctalia-mail")
        if prop == "Title":
            return GLib.Variant("s", APP_NAME)
        if prop == "Status":
            return GLib.Variant("s", self._status_str())
        if prop == "WindowId":
            return GLib.Variant("i", 0)
        if prop == "IconName":
            return GLib.Variant("s", "")
        if prop == "IconPixmap":
            return GLib.Variant("a(iiay)", self._pixmaps)
        if prop == "OverlayIconName":
            return GLib.Variant("s", "")
        if prop == "OverlayIconPixmap":
            return GLib.Variant("a(iiay)", [])
        if prop == "AttentionIconName":
            return GLib.Variant("s", "")
        if prop == "AttentionIconPixmap":
            return GLib.Variant("a(iiay)", self._pixmaps)
        if prop == "AttentionMovieName":
            return GLib.Variant("s", "")
        if prop == "ToolTip":
            return GLib.Variant("(sa(iiay)ss)", ("", [], APP_NAME, self._tooltip_subtitle()))
        if prop == "ItemIsMenu":
            return GLib.Variant("b", False)
        if prop == "Menu":
            return GLib.Variant("o", MENU_PATH)
        return GLib.Variant("s", "")

    # ------------------------------------------------------------------
    # Handlers D-Bus: com.canonical.dbusmenu
    # ------------------------------------------------------------------
    def _menu_items_map(self) -> dict[int, dict[str, GLib.Variant]]:
        toggle_label = "Ocultar Noctalia Mail" if self._is_visible() else "Abrir Noctalia Mail"
        if self._unread_count > 0:
            toggle_label += f" ({self._unread_count})"
        sync_label = "Sincronizando..." if self._syncing else "Sincronizar agora"

        return {
            self.MENU_TOGGLE: {
                "label": GLib.Variant("s", toggle_label),
                "enabled": GLib.Variant("b", True),
                "visible": GLib.Variant("b", True),
            },
            self.MENU_COMPOSE: {
                "label": GLib.Variant("s", "Novo e-mail"),
                "icon-name": GLib.Variant("s", "mail-message-new"),
                "enabled": GLib.Variant("b", True),
                "visible": GLib.Variant("b", True),
            },
            self.MENU_SYNC: {
                "label": GLib.Variant("s", sync_label),
                "icon-name": GLib.Variant("s", "view-refresh-symbolic"),
                "enabled": GLib.Variant("b", not self._syncing),
                "visible": GLib.Variant("b", True),
            },
            self.MENU_SEP1: {
                "type": GLib.Variant("s", "separator"),
                "visible": GLib.Variant("b", True),
            },
            self.MENU_SETTINGS: {
                "label": GLib.Variant("s", "Contas e configurações"),
                "icon-name": GLib.Variant("s", "preferences-system-symbolic"),
                "enabled": GLib.Variant("b", True),
                "visible": GLib.Variant("b", True),
            },
            self.MENU_SEP2: {
                "type": GLib.Variant("s", "separator"),
                "visible": GLib.Variant("b", True),
            },
            self.MENU_QUIT: {
                "label": GLib.Variant("s", "Sair"),
                "icon-name": GLib.Variant("s", "application-exit-symbolic"),
                "enabled": GLib.Variant("b", True),
                "visible": GLib.Variant("b", True),
            },
        }

    def _build_layout_node(self, item_id: int) -> GLib.Variant:
        items = self._menu_items_map()
        if item_id == 0:
            children = [
                GLib.Variant("(ia{sv}av)", (cid, props, []))
                for cid, props in items.items()
            ]
            return GLib.Variant(
                "(ia{sv}av)",
                (0, {"children-display": GLib.Variant("s", "submenu")}, children),
            )
        props = items.get(item_id, {})
        return GLib.Variant("(ia{sv}av)", (item_id, props, []))

    def _handle_menu_get_prop(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _obj_path: str,
        _iface: str,
        prop: str,
    ) -> GLib.Variant:
        if prop == "Version":
            return GLib.Variant("u", 3)
        if prop == "TextDirection":
            return GLib.Variant("s", "ltr")
        if prop == "Status":
            return GLib.Variant("s", "normal")
        if prop == "IconThemePath":
            return GLib.Variant("as", [])
        return GLib.Variant("s", "")

    def _handle_menu_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _obj_path: str,
        _iface: str,
        method: str,
        params: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if method == "GetLayout":
            parent_id = params.unpack()[0]
            layout = self._build_layout_node(parent_id)
            invocation.return_value(
                GLib.Variant.new_tuple(
                    GLib.Variant("u", self._menu_revision),
                    layout,
                )
            )
            return

        if method == "GetGroupProperties":
            ids, prop_names = params.unpack()
            items = self._menu_items_map()
            result = []
            for i in ids:
                if i not in items:
                    continue
                if prop_names:
                    filtered = {k: v for k, v in items[i].items() if k in prop_names}
                else:
                    filtered = items[i]
                result.append((i, filtered))
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (result,)))
            return

        if method == "GetProperty":
            item_id, name = params.unpack()
            items = self._menu_items_map()
            val = items.get(item_id, {}).get(name, GLib.Variant("s", ""))
            invocation.return_value(GLib.Variant("(v)", (val,)))
            return

        if method == "Event":
            item_id, event_id, _data, _ts = params.unpack()
            if event_id == "clicked":
                self._dispatch_menu_click(item_id)
            invocation.return_value(None)
            return

        if method == "EventGroup":
            events = params.unpack()[0]
            for item_id, event_id, _data, _ts in events:
                if event_id == "clicked":
                    self._dispatch_menu_click(item_id)
            invocation.return_value(GLib.Variant("(ai)", ([],)))
            return

        if method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (True,)))
            return

        if method == "AboutToShowGroup":
            ids = params.unpack()[0]
            invocation.return_value(GLib.Variant("(aiai)", (ids, [])))
            return

        invocation.return_value(None)

    def _dispatch_menu_click(self, item_id: int) -> None:
        if item_id == self.MENU_TOGGLE:
            GLib.idle_add(self._on_toggle)
        elif item_id == self.MENU_COMPOSE:
            GLib.idle_add(self._on_compose)
        elif item_id == self.MENU_SYNC:
            GLib.idle_add(self._on_sync)
        elif item_id == self.MENU_SETTINGS:
            GLib.idle_add(self._on_settings)
        elif item_id == self.MENU_QUIT:
            GLib.idle_add(self._on_quit)
