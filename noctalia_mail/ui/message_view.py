"""Painel de leitura estilo Omamail com suporte a conversas (threads), anexos e modo Leitor|Original|Texto."""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("WebKit", "6.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango, WebKit

from ..db import AttachmentRecord, MessageRecord
from ..mail_engine import sanitize_attachment_display_name
from ..theme import build_email_html_document, read_noctalia_palette
from .message_row import format_omamail_time

DANGEROUS_EXTENSIONS = {
    ".desktop", ".sh", ".bash", ".zsh", ".csh", ".fish", ".ksh",
    ".py", ".pyc", ".pl", ".rb", ".php", ".lua",
    ".appimage", ".run", ".bin", ".elf", ".so",
    ".exe", ".msi", ".bat", ".cmd", ".com", ".scr", ".vbs", ".ps1",
    ".js", ".mjs", ".cjs", ".jar", ".jnlp", ".html", ".htm", ".hta", ".svg",
}


def _safe_attachment_filename(raw_name: str, att_id: int) -> str:
    base = sanitize_attachment_display_name(raw_name, fallback=f"anexo_{att_id}")
    return f"{att_id}_{base[:140]}"


def safe_resolve_attachment_path(base_dir: Path, raw_filename: str, att_id: int) -> Path:
    """Resolve caminho seguro dentro de base_dir impedindo Path Traversal (ex: ../../etc/passwd)."""
    resolved_base = base_dir.resolve()
    safe_name = _safe_attachment_filename(raw_filename, att_id)
    dest = (resolved_base / safe_name).resolve()
    if not dest.is_relative_to(resolved_base) or dest == resolved_base:
        raise ValueError(f"Path traversal detectado no nome do anexo: {raw_filename!r}")
    return dest


def _private_attachments_dir() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and Path(runtime).is_dir():
        d = Path(runtime) / "noctalia-mail-attachments"
    else:
        d = Path.home() / ".cache" / "noctalia-mail" / "attachments"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def cleanup_private_attachments() -> None:
    """Remove anexos temporários abertos durante a sessão."""
    try:
        att_dir = _private_attachments_dir()
        for child in att_dir.iterdir():
            if child.is_file() or child.is_symlink():
                child.unlink(missing_ok=True)
    except OSError:
        pass


def _format_bytes(num: int) -> str:
    val = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024
    return f"{val:.1f} GB"


class MessageView(Gtk.Box):
    def __init__(
        self,
        on_reply: Callable[[MessageRecord, bool], None],
        on_forward: Callable[[MessageRecord], None],
        on_toggle_star: Callable[[MessageRecord], None],
        on_toggle_read: Callable[[MessageRecord], None],
        on_archive: Callable[[MessageRecord], None],
        on_delete: Callable[[MessageRecord], None],
        on_select_thread_msg: Callable[[MessageRecord], None],
        on_toast: Callable[[str], None],
        block_remote_images_getter: Callable[[], bool],
        attachment_data_loader: Callable[[int], bytes],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("om-reader-pane")
        self.set_hexpand(True)
        self.set_vexpand(True)

        self._on_reply = on_reply
        self._on_forward = on_forward
        self._on_toggle_star = on_toggle_star
        self._on_toggle_read = on_toggle_read
        self._on_archive = on_archive
        self._on_delete = on_delete
        self._on_select_thread_msg = on_select_thread_msg
        self._on_toast = on_toast
        self._block_remote_getter = block_remote_images_getter
        self._load_att_data = attachment_data_loader

        self._thread_messages: list[MessageRecord] = []
        self._current: MessageRecord | None = None
        self._allow_images_once = False
        self._render_mode = "reader"  # reader | original | plain
        self._zoom_level = 1.0
        self._atts_expanded = False

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_transition_duration(100)
        self._stack.set_vexpand(True)
        self._stack.set_hexpand(True)
        self.append(self._stack)

        # Estado vazio
        empty = Adw.StatusPage()
        empty.set_icon_name("mail-read-symbolic")
        empty.set_title("Nenhuma mensagem selecionada")
        empty.set_description("Use J/K para navegar, C para escrever ou ? para ver os atalhos.")
        self._stack.add_named(empty, "empty")

        # Área principal da mensagem
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content_box.set_vexpand(True)
        content_box.set_hexpand(True)

        # Cabeçalho limpo estilo Omamail
        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        header.add_css_class("om-reader-header")

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._subject_lbl = Gtk.Label(xalign=0.0)
        self._subject_lbl.add_css_class("om-reader-subject")
        self._subject_lbl.set_hexpand(True)
        self._subject_lbl.set_wrap(True)
        self._subject_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._subject_lbl.set_selectable(True)
        title_row.append(self._subject_lbl)

        self._thread_badge = Gtk.Label()
        self._thread_badge.add_css_class("om-thread-box")
        self._thread_badge.set_valign(Gtk.Align.CENTER)
        self._thread_badge.set_visible(False)
        title_row.append(self._thread_badge)

        self._btn_star = Gtk.Button.new_from_icon_name("non-starred-symbolic")
        self._btn_star.add_css_class("flat")
        self._btn_star.set_valign(Gtk.Align.START)
        self._btn_star.set_tooltip_text("Favoritar (S)")
        self._btn_star.connect("clicked", lambda _b: self._act_star())
        title_row.append(self._btn_star)
        header.append(title_row)

        self._from_lbl = Gtk.Label(xalign=0.0)
        self._from_lbl.add_css_class("om-meta-primary")
        self._from_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self._from_lbl.set_selectable(True)
        self._from_lbl.set_margin_top(4)
        header.append(self._from_lbl)

        self._to_lbl = Gtk.Label(xalign=0.0)
        self._to_lbl.add_css_class("om-meta-dim")
        self._to_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self._to_lbl.set_selectable(True)
        header.append(self._to_lbl)

        self._cc_lbl = Gtk.Label(xalign=0.0)
        self._cc_lbl.add_css_class("om-meta-dim")
        self._cc_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self._cc_lbl.set_selectable(True)
        self._cc_lbl.set_visible(False)
        header.append(self._cc_lbl)

        self._date_lbl = Gtk.Label(xalign=0.0)
        self._date_lbl.add_css_class("om-mono-time")
        self._date_lbl.set_margin_top(2)
        header.append(self._date_lbl)

        content_box.append(header)

        # Faixa de conversa (visível quando há 2+ mensagens na thread)
        self._thread_strip_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._thread_strip_wrap.add_css_class("om-thread-strip")
        self._thread_strip_wrap.set_visible(False)

        strip_scroll = Gtk.ScrolledWindow()
        strip_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        strip_scroll.set_propagate_natural_height(True)
        self._thread_strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        strip_scroll.set_child(self._thread_strip)
        self._thread_strip_wrap.append(strip_scroll)
        content_box.append(self._thread_strip_wrap)

        # Banner de privacidade (imagens remotas)
        self._img_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._img_banner.add_css_class("om-banner-bar")
        self._img_banner.set_visible(False)
        img_lbl = Gtk.Label(label="Imagens externas bloqueadas por privacidade.", xalign=0.0)
        img_lbl.set_hexpand(True)
        img_lbl.add_css_class("om-meta-dim")
        load_img_btn = Gtk.Button(label="Carregar imagens")
        load_img_btn.add_css_class("flat")
        load_img_btn.connect("clicked", self._on_load_remote_images)
        self._img_banner.append(img_lbl)
        self._img_banner.append(load_img_btn)
        content_box.append(self._img_banner)

        # Corpo WebKitGTK 6.0
        self._webview = WebKit.WebView()
        self._webview.set_vexpand(True)
        self._webview.set_hexpand(True)
        wk_settings = self._webview.get_settings()
        wk_settings.set_enable_javascript(False)
        wk_settings.set_enable_developer_extras(False)
        wk_settings.set_enable_smooth_scrolling(True)
        self._webview.connect("decide-policy", self._on_decide_policy)
        self._apply_webview_bg()
        content_box.append(self._webview)

        # Faixa de anexos expansível estilo Omamail ("📎 2 anexos · Mostrar")
        self._att_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self._att_section.set_margin_start(18)
        self._att_section.set_margin_end(18)
        self._att_section.set_margin_top(4)
        self._att_section.set_margin_bottom(6)
        self._att_section.set_visible(False)

        self._att_toggle_btn = Gtk.Button()
        self._att_toggle_btn.add_css_class("om-att-toggle")
        self._att_toggle_btn.set_halign(Gtk.Align.START)
        self._att_toggle_btn.connect("clicked", self._on_toggle_attachments)
        self._att_section.append(self._att_toggle_btn)

        self._att_box = Gtk.FlowBox()
        self._att_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self._att_box.set_column_spacing(8)
        self._att_box.set_row_spacing(6)
        self._att_box.set_visible(False)
        self._att_section.append(self._att_box)
        content_box.append(self._att_section)

        # Barra de ações inferior estilo Omamail: [↩ ↩↩ ↪ | 📥 🗑 ✉]  ...  [Leitor | Original | Texto]
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        toolbar.add_css_class("om-reader-toolbar")

        toolbar.append(self._icon_btn("mail-reply-sender-symbolic", "Responder (R)", lambda: self._act_reply(False)))
        toolbar.append(self._icon_btn("mail-reply-all-symbolic", "Responder a todos (A)", lambda: self._act_reply(True)))
        toolbar.append(self._icon_btn("mail-forward-symbolic", "Encaminhar (F)", self._act_forward))

        sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        sep.set_margin_start(4)
        sep.set_margin_end(4)
        toolbar.append(sep)

        toolbar.append(self._icon_btn("folder-download-symbolic", "Arquivar (E)", self._act_archive))
        toolbar.append(self._icon_btn("mail-mark-unread-symbolic", "Alternar lido/não lido (U)", self._act_toggle_read))
        del_btn = self._icon_btn("user-trash-symbolic", "Excluir (Del)", self._act_delete)
        del_btn.add_css_class("destructive-action")
        toolbar.append(del_btn)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        toolbar.append(spacer)

        # Seletor segmentado Leitor | Original | Texto (estilo Omamail)
        seg_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        seg_box.add_css_class("om-seg-group")

        self._mode_reader_btn = Gtk.ToggleButton(label="Leitor")
        self._mode_original_btn = Gtk.ToggleButton(label="Original")
        self._mode_plain_btn = Gtk.ToggleButton(label="Texto")
        self._mode_original_btn.set_group(self._mode_reader_btn)
        self._mode_plain_btn.set_group(self._mode_reader_btn)
        self._mode_reader_btn.set_active(True)

        for btn, mode in (
            (self._mode_reader_btn, "reader"),
            (self._mode_original_btn, "original"),
            (self._mode_plain_btn, "plain"),
        ):
            btn.add_css_class("om-seg-btn")
            btn.connect("toggled", self._on_mode_toggled, mode)
            seg_box.append(btn)

        toolbar.append(seg_box)
        content_box.append(toolbar)

        self._stack.add_named(content_box, "message")
        self._stack.set_visible_child_name("empty")

    def _icon_btn(self, icon_name: str, tooltip: str, cb: Callable[[], None]) -> Gtk.Button:
        btn = Gtk.Button.new_from_icon_name(icon_name)
        btn.add_css_class("flat")
        btn.set_tooltip_text(tooltip)
        btn.connect("clicked", lambda _b: cb())
        return btn

    def _apply_webview_bg(self) -> None:
        pal = read_noctalia_palette()
        rgba = Gdk.RGBA()
        rgba.parse("#f8f9fb" if self._render_mode == "original" else pal.window_bg)
        self._webview.set_background_color(rgba)

    def clear(self) -> None:
        self._current = None
        self._thread_messages = []
        self._stack.set_visible_child_name("empty")

    def show_thread(self, messages: list[MessageRecord], active_msg_id: int | None = None) -> None:
        if not messages:
            self.clear()
            return
        self._thread_messages = messages
        chosen = messages[-1]
        if active_msg_id is not None:
            for m in messages:
                if m.id == active_msg_id:
                    chosen = m
                    break
        self._show_single(chosen)
        self._rebuild_thread_strip()

    def _show_single(self, msg: MessageRecord) -> None:
        self._current = msg
        self._allow_images_once = False
        self._atts_expanded = False

        self._subject_lbl.set_text(msg.subject or "(Sem assunto)")
        if len(self._thread_messages) > 1:
            self._thread_badge.set_text(f"{len(self._thread_messages)} msgs")
            self._thread_badge.set_visible(True)
        else:
            self._thread_badge.set_visible(False)

        if msg.from_name and msg.from_addr and msg.from_name.lower() != msg.from_addr.lower():
            self._from_lbl.set_text(f"{msg.from_name} <{msg.from_addr}>")
        else:
            self._from_lbl.set_text(msg.from_addr or msg.from_name or "Desconhecido")

        self._to_lbl.set_text(f"Para: {msg.to_addrs}" if msg.to_addrs else "")
        if msg.cc_addrs:
            self._cc_lbl.set_text(f"Cc: {msg.cc_addrs}")
            self._cc_lbl.set_visible(True)
        else:
            self._cc_lbl.set_visible(False)

        if msg.date_ts:
            dt = datetime.fromtimestamp(msg.date_ts)
            self._date_lbl.set_text(dt.strftime("%d/%m/%Y %H:%M"))
        else:
            self._date_lbl.set_text("")

        self._update_star_btn()
        self._populate_attachments(msg.attachments)
        self._render_body()
        self._stack.set_visible_child_name("message")

    def _rebuild_thread_strip(self) -> None:
        while child := self._thread_strip.get_first_child():
            self._thread_strip.remove(child)

        if len(self._thread_messages) <= 1:
            self._thread_strip_wrap.set_visible(False)
            return

        self._thread_strip_wrap.set_visible(True)
        for idx, m in enumerate(self._thread_messages, start=1):
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.add_css_class("om-thread-card")
            if self._current and m.id == self._current.id:
                btn.add_css_class("om-thread-card-active")

            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            dot = Gtk.Box()
            dot.set_valign(Gtk.Align.CENTER)
            dot.add_css_class("om-unread-dot" if not m.is_read else "om-unread-dot-hidden")
            card.append(dot)

            sender = (m.from_name or m.from_addr or "?").split()[0]
            lbl = Gtk.Label(label=f"#{idx} {sender}")
            lbl.add_css_class("om-sender-unread" if not m.is_read else "om-sender-read")
            card.append(lbl)

            tm = Gtk.Label(label=format_omamail_time(m.date_ts))
            tm.add_css_class("om-mono-time")
            card.append(tm)

            btn.set_child(card)
            btn.set_tooltip_text(f"{m.from_name or m.from_addr}\n{m.snippet[:90]}")
            btn.connect("clicked", lambda _b, target=m: self._select_msg_in_thread(target))
            self._thread_strip.append(btn)

    def _select_msg_in_thread(self, msg: MessageRecord) -> None:
        self._show_single(msg)
        self._rebuild_thread_strip()
        self._on_select_thread_msg(msg)

    def adjust_zoom(self, delta: float | None) -> None:
        if delta is None:
            self._zoom_level = 1.0
        else:
            self._zoom_level = max(0.7, min(1.8, self._zoom_level + delta))
        self._webview.set_zoom_level(self._zoom_level)

    def print_current(self) -> None:
        if not self._current:
            return
        try:
            op = WebKit.PrintOperation.new(self._webview)
            root = self.get_root()
            parent = root if isinstance(root, Gtk.Window) else None
            op.run_dialog(parent)
        except Exception as exc:
            self._on_toast(f"Erro ao imprimir: {exc}")

    def refresh_theme(self) -> None:
        if self._current is not None:
            self._render_body()

    def update_star_state(self, is_starred: bool) -> None:
        if self._current:
            self._current.is_starred = is_starred
            self._update_star_btn()

    def _update_star_btn(self) -> None:
        if not self._current:
            return
        icon = "starred-symbolic" if self._current.is_starred else "non-starred-symbolic"
        self._btn_star.set_icon_name(icon)
        self._btn_star.remove_css_class("om-star-active")
        self._btn_star.remove_css_class("om-star-dim")
        self._btn_star.add_css_class("om-star-active" if self._current.is_starred else "om-star-dim")

    def _on_mode_toggled(self, btn: Gtk.ToggleButton, mode: str) -> None:
        if btn.get_active() and self._render_mode != mode:
            self._render_mode = mode
            self._render_body()

    def _render_body(self) -> None:
        if not self._current:
            return
        self._apply_webview_bg()
        pal = read_noctalia_palette()
        block_imgs = self._block_remote_getter() and not self._allow_images_once
        doc, blocked_any = build_email_html_document(
            body_html=self._current.body_html,
            body_text=self._current.body_text,
            palette=pal,
            block_remote_images=block_imgs,
            mode=self._render_mode,
        )
        self._img_banner.set_visible(blocked_any)
        self._webview.load_html(doc, None)
        self._webview.set_zoom_level(self._zoom_level)

    def _on_load_remote_images(self, _btn: Gtk.Button) -> None:
        self._allow_images_once = True
        self._render_body()

    def _populate_attachments(self, attachments: list[AttachmentRecord]) -> None:
        while child := self._att_box.get_first_child():
            self._att_box.remove(child)

        visible_atts = [a for a in attachments if a.filename]
        if not visible_atts:
            self._att_section.set_visible(False)
            return

        self._att_section.set_visible(True)
        self._att_box.set_visible(False)
        self._update_att_toggle_label(len(visible_atts))

        for att in visible_atts:
            disp_name = sanitize_attachment_display_name(att.filename)
            chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            chip.add_css_class("om-att-chip")

            open_btn = Gtk.Button()
            open_btn.add_css_class("flat")
            open_btn.set_tooltip_text(f"Abrir {disp_name}")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            inner.append(Gtk.Image.new_from_icon_name("mail-attachment-symbolic"))
            lbl = Gtk.Label(label=f"{disp_name} ({_format_bytes(att.size)})")
            lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            lbl.set_max_width_chars(28)
            inner.append(lbl)
            open_btn.set_child(inner)
            open_btn.connect("clicked", lambda _b, a=att: self._open_attachment(a))
            chip.append(open_btn)

            save_btn = Gtk.Button.new_from_icon_name("document-save-symbolic")
            save_btn.add_css_class("flat")
            save_btn.set_tooltip_text(f"Salvar {disp_name}")
            save_btn.connect("clicked", lambda _b, a=att: self._save_attachment(a))
            chip.append(save_btn)

            self._att_box.append(chip)

    def _update_att_toggle_label(self, count: int) -> None:
        word = "anexo" if count == 1 else "anexos"
        action = "Ocultar" if self._atts_expanded else "Mostrar"
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.append(Gtk.Image.new_from_icon_name("mail-attachment-symbolic"))
        box.append(Gtk.Label(label=f"{count} {word} · {action}"))
        self._att_toggle_btn.set_child(box)

    def _on_toggle_attachments(self, _btn: Gtk.Button) -> None:
        if not self._current:
            return
        self._atts_expanded = not self._atts_expanded
        self._att_box.set_visible(self._atts_expanded)
        count = len([a for a in self._current.attachments if a.filename])
        self._update_att_toggle_label(count)

    def _open_attachment(self, att: AttachmentRecord) -> None:
        try:
            safe_name = _safe_attachment_filename(att.filename, att.id)
            ext = Path(safe_name).suffix.lower()
            if ext in DANGEROUS_EXTENSIONS:
                self._on_toast(
                    f"Abertura direta bloqueada para '{Path(att.filename).name}' por segurança. Salve o arquivo se confiar no remetente."
                )
                self._save_attachment(att)
                return

            raw = att.data if att.data else self._load_att_data(att.id)
            if not raw and att.size > 0:
                self._on_toast("Não foi possível carregar os dados do anexo.")
                return

            att_dir = _private_attachments_dir()
            dest = safe_resolve_attachment_path(att_dir, att.filename, att.id)
            if dest.is_symlink():
                dest.unlink(missing_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(str(dest), flags, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            Gio.AppInfo.launch_default_for_uri(dest.as_uri(), None)
        except Exception as exc:
            self._on_toast(f"Erro ao abrir anexo: {exc}")

    def _save_attachment(self, att: AttachmentRecord) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("Salvar anexo")
        clean_name = sanitize_attachment_display_name(att.filename, fallback="anexo")
        dialog.set_initial_name(clean_name)
        root = self.get_root()
        parent = root if isinstance(root, Gtk.Window) else None
        dialog.save(parent, None, self._on_save_dialog_done, att)

    def _on_save_dialog_done(
        self, dialog: Gtk.FileDialog, result: Gio.AsyncResult, att: AttachmentRecord
    ) -> None:
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error as exc:
            if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self._on_toast(f"Erro ao selecionar destino: {exc.message}")
            return
        except Exception as exc:
            self._on_toast(f"Erro ao salvar anexo: {exc}")
            return

        if not gfile:
            return
        try:
            raw = att.data if att.data else self._load_att_data(att.id)
            path_str = gfile.get_path()
            if path_str:
                Path(path_str).write_bytes(raw)
                self._on_toast(f"Anexo salvo em {Path(path_str).name}")
            else:
                gfile.replace_contents(raw, None, False, Gio.FileCreateFlags.PRIVATE, None)
                self._on_toast("Anexo salvo.")
        except Exception as exc:
            self._on_toast(f"Falha ao gravar anexo: {exc}")

    def _on_decide_policy(
        self,
        _webview: WebKit.WebView,
        decision: WebKit.PolicyDecision,
        decision_type: WebKit.PolicyDecisionType,
    ) -> bool:
        if decision_type == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION:
            nav = decision.get_navigation_action()
            req = nav.get_request() if nav else None
            uri = (req.get_uri() if req else "") or ""
            if uri.startswith(("http://", "https://", "mailto:")):
                try:
                    Gio.AppInfo.launch_default_for_uri(uri, None)
                except Exception:
                    pass
            decision.ignore()
            return True

        if decision_type == WebKit.PolicyDecisionType.NAVIGATION_ACTION:
            nav = decision.get_navigation_action()
            req = nav.get_request() if nav else None
            uri = (req.get_uri() if req else "") or ""
            nav_type = nav.get_navigation_type() if nav else WebKit.NavigationType.OTHER

            # Permite apenas o carregamento inicial local (about:blank)
            if nav_type == WebKit.NavigationType.OTHER and uri in ("about:blank", ""):
                return False

            # Links http/https/mailto abrem no navegador externo; todo o resto é bloqueado
            if nav_type == WebKit.NavigationType.LINK_CLICKED and uri.startswith(("http://", "https://", "mailto:")):
                try:
                    Gio.AppInfo.launch_default_for_uri(uri, None)
                except Exception:
                    pass
            decision.ignore()
            return True

        if decision_type == WebKit.PolicyDecisionType.RESPONSE:
            resp_dec = decision
            req = resp_dec.get_request() if hasattr(resp_dec, "get_request") else None
            uri = (req.get_uri() if req else "") or ""
            if uri and not uri.startswith(("about:", "data:")):
                if self._block_remote_getter() and not self._allow_images_once:
                    decision.ignore()
                    return True
            return False

        return False

    @property
    def current_message(self) -> MessageRecord | None:
        return self._current

    def _act_reply(self, reply_all: bool) -> None:
        if self._current:
            self._on_reply(self._current, reply_all)

    def _act_forward(self) -> None:
        if self._current:
            self._on_forward(self._current)

    def _act_star(self) -> None:
        if self._current:
            self._on_toggle_star(self._current)

    def _act_toggle_read(self) -> None:
        if self._current:
            self._on_toggle_read(self._current)

    def _act_archive(self) -> None:
        if self._current:
            self._on_archive(self._current)

    def _act_delete(self) -> None:
        if self._current:
            self._on_delete(self._current)
