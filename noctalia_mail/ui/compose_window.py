"""Compositor HTML completo estilo Omamail com formatação rica, imagens inline e anexos."""

from __future__ import annotations

import base64
import email.utils
import html as html_lib
import json
import mimetypes
import secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("WebKit", "6.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, WebKit

from ..config import AccountConfig
from ..db import MailDatabase, MessageRecord
from ..mail_engine import _extract_valid_envelope_addresses, save_draft, send_email
from ..theme import read_noctalia_palette


def _split_addresses(raw: str) -> list[str]:
    if not raw.strip():
        return []
    return [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]


def _build_editor_html(initial_html: str) -> str:
    pal = read_noctalia_palette()
    nonce = secrets.token_hex(16)
    csp = (
        f"default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
        f"script-src 'nonce-{nonce}'; font-src data:; frame-src 'none'; "
        "object-src 'none'; base-uri 'none'; form-action 'none';"
    )
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<style>
  :root {{ color-scheme: dark; }}
  html, body {{
    margin: 0;
    padding: 0;
    height: 100%;
    background-color: {pal.window_bg};
    color: {pal.window_fg};
    font-family: "Adwaita Sans", "Inter", system-ui, -apple-system, sans-serif;
    font-size: 14px;
    line-height: 1.62;
  }}
  #editor {{
    min-height: calc(100vh - 36px);
    padding: 16px 20px;
    outline: none;
    word-wrap: break-word;
    overflow-wrap: anywhere;
  }}
  #editor:empty:before {{
    content: "Escreva sua mensagem...";
    opacity: 0.42;
    pointer-events: none;
  }}
  a {{ color: {pal.accent_bg}; text-decoration: underline; }}
  h1 {{ font-size: 20px; margin: 10px 0 6px; }}
  h2 {{ font-size: 17px; margin: 8px 0 4px; }}
  blockquote {{
    margin: 10px 0;
    padding: 4px 0 4px 12px;
    border-left: 3px solid {pal.accent_bg};
    opacity: 0.78;
  }}
  pre {{
    font-family: "JetBrains Mono", "Adwaita Mono", monospace;
    background: rgba(128, 128, 160, 0.16);
    padding: 8px 10px;
    border-radius: 0px;
    font-size: 12.5px;
    overflow-x: auto;
  }}
  img {{
    max-width: 100%;
    height: auto;
    border-radius: 0px;
    margin: 4px 0;
  }}
  ul, ol {{ padding-left: 24px; }}
</style>
</head>
<body>
<div id="editor" contenteditable="true" spellcheck="true">{initial_html}</div>
<script nonce="{nonce}">
const ed = document.getElementById('editor');

function pushState() {{
  try {{
    const payload = {{
      html: ed.innerHTML,
      text: ed.innerText || '',
      bold: document.queryCommandState('bold'),
      italic: document.queryCommandState('italic'),
      underline: document.queryCommandState('underline'),
      strike: document.queryCommandState('strikeThrough'),
      ul: document.queryCommandState('insertUnorderedList'),
      ol: document.queryCommandState('insertOrderedList')
    }};
    window.webkit.messageHandlers.editor.postMessage(JSON.stringify(payload));
  }} catch (e) {{}}
}}

ed.addEventListener('input', pushState);
ed.addEventListener('keyup', pushState);
ed.addEventListener('mouseup', pushState);
document.addEventListener('selectionchange', pushState);

// Colar seguro: aceita imagens como data URI e higieniza qualquer HTML externo para texto puro (evita XSS)
ed.addEventListener('paste', (ev) => {{
  const cd = ev.clipboardData;
  if (!cd) return;
  const items = cd.items || [];
  for (const item of items) {{
    if (item.type && item.type.startsWith('image/')) {{
      ev.preventDefault();
      const file = item.getAsFile();
      if (!file || file.size > 10 * 1024 * 1024) return;
      const reader = new FileReader();
      reader.onload = () => {{
        const img = document.createElement('img');
        img.src = String(reader.result || '');
        const sel = window.getSelection();
        if (sel && sel.rangeCount > 0) {{
          const range = sel.getRangeAt(0);
          range.deleteContents();
          range.insertNode(img);
          range.setStartAfter(img);
          range.collapse(true);
          sel.removeAllRanges();
          sel.addRange(range);
        }} else {{
          ed.appendChild(img);
        }}
        pushState();
      }};
      reader.readAsDataURL(file);
      return;
    }}
  }}
  ev.preventDefault();
  const text = cd.getData('text/plain') || '';
  document.execCommand('insertText', false, text);
  pushState();
}});

// Impede drag-and-drop de HTML malicioso de abas externas (aceita apenas texto ou imagem <= 10MB)
ed.addEventListener('drop', (ev) => {{
  ev.preventDefault();
  const dt = ev.dataTransfer;
  if (!dt) return;
  if (dt.files && dt.files.length > 0) {{
    for (const file of dt.files) {{
      if (file.type && file.type.startsWith('image/') && file.size <= 10 * 1024 * 1024) {{
        const reader = new FileReader();
        reader.onload = () => {{
          const img = document.createElement('img');
          img.src = String(reader.result || '');
          ed.appendChild(img);
          pushState();
        }};
        reader.readAsDataURL(file);
      }}
    }}
    return;
  }}
  const plain = dt.getData('text/plain') || '';
  if (plain) {{
    document.execCommand('insertText', false, plain);
    pushState();
  }}
}});

window.nmExec = function(cmd, val) {{
  ed.focus();
  document.execCommand(cmd, false, val === undefined ? null : val);
  pushState();
}};

window.nmInsertHtml = function(snippet) {{
  ed.focus();
  document.execCommand('insertHTML', false, snippet);
  pushState();
}};

window.nmFocusTop = function() {{
  ed.focus();
  const range = document.createRange();
  range.setStart(ed, 0);
  range.collapse(true);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
}};

pushState();
</script>
</body>
</html>"""


class ComposeWindow(Adw.Window):
    def __init__(
        self,
        parent: Gtk.Window | None,
        accounts: list[AccountConfig],
        active_account_id: str,
        db: MailDatabase,
        on_sent_callback: Callable[[str], None],
        reply_to: MessageRecord | None = None,
        reply_all: bool = False,
        forward_msg: MessageRecord | None = None,
    ) -> None:
        super().__init__(transient_for=parent)
        self._accounts = accounts
        self._db = db
        self._on_sent = on_sent_callback
        self._attachments: list[Path] = []
        self._in_reply_to = ""
        self._references = ""
        self._sending = False
        self._syncing_toggles = False
        self._body_html = ""
        self._body_text = ""

        if reply_to:
            title = "Responder a todos" if reply_all else "Responder"
        elif forward_msg:
            title = "Encaminhar mensagem"
        else:
            title = "Nova mensagem"

        self.set_title(title)
        self.set_default_size(840, 620)

        self._toast_overlay = Adw.ToastOverlay()
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # --------------------------------------------------------------
        # 1. Topbar estilo Omamail
        # --------------------------------------------------------------
        topbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        topbar.add_css_class("om-topbar")

        back_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        back_btn.add_css_class("flat")
        back_btn.set_tooltip_text("Fechar (Esc)")
        back_btn.connect("clicked", lambda _b: self.close())
        topbar.append(back_btn)

        title_lbl = Gtk.Label(label=title, xalign=0.0)
        title_lbl.add_css_class("om-brand")
        title_lbl.set_hexpand(True)
        topbar.append(title_lbl)

        self._spinner = Gtk.Spinner()
        self._spinner.set_visible(False)
        topbar.append(self._spinner)

        draft_btn = Gtk.Button.new_from_icon_name("document-save-symbolic")
        draft_btn.add_css_class("flat")
        draft_btn.set_tooltip_text("Salvar rascunho")
        draft_btn.connect("clicked", self._on_save_draft)
        topbar.append(draft_btn)

        discard_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        discard_btn.add_css_class("flat")
        discard_btn.add_css_class("destructive-action")
        discard_btn.set_tooltip_text("Descartar mensagem")
        discard_btn.connect("clicked", lambda _b: self.close())
        topbar.append(discard_btn)

        self._send_btn = Gtk.Button(label="Enviar")
        self._send_btn.add_css_class("om-accent-btn")
        self._send_btn.set_tooltip_text("Enviar e-mail (Ctrl+Enter)")
        self._send_btn.connect("clicked", self._on_send_clicked)
        topbar.append(self._send_btn)

        outer.append(topbar)

        # --------------------------------------------------------------
        # 2. Campos (De, Para, CC, CCO, Assunto) estilo Omamail
        # --------------------------------------------------------------
        fields = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        fields.set_margin_top(8)
        fields.set_margin_start(12)
        fields.set_margin_end(12)
        fields.set_margin_bottom(8)

        # De
        from_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        from_lbl = Gtk.Label(label="De", xalign=1.0)
        from_lbl.add_css_class("om-compose-field-label")
        from_row.append(from_lbl)

        acc_labels = [f"{a.email} · {a.name}" if a.name else a.email for a in accounts]
        self._from_dropdown = Gtk.DropDown.new_from_strings(acc_labels)
        selected_idx = 0
        for idx, acc in enumerate(accounts):
            if acc.id == active_account_id:
                selected_idx = idx
                break
        self._from_dropdown.set_selected(selected_idx)
        self._from_dropdown.connect("notify::selected", self._on_account_changed)
        from_row.append(self._from_dropdown)
        fields.append(from_row)

        # Para + botões CC / CCO
        to_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        to_lbl = Gtk.Label(label="Para", xalign=1.0)
        to_lbl.add_css_class("om-compose-field-label")
        self._to_entry = Gtk.Entry()
        self._to_entry.set_placeholder_text("destinatario@exemplo.com")
        self._to_entry.add_css_class("om-compose-input")
        self._to_entry.set_hexpand(True)

        self._cc_toggle = Gtk.ToggleButton(label="Cc")
        self._cc_toggle.add_css_class("flat")
        self._cc_toggle.connect("toggled", lambda b: self._cc_row.set_visible(b.get_active()))

        self._bcc_toggle = Gtk.ToggleButton(label="Cco")
        self._bcc_toggle.add_css_class("flat")
        self._bcc_toggle.connect("toggled", lambda b: self._bcc_row.set_visible(b.get_active()))

        to_row.append(to_lbl)
        to_row.append(self._to_entry)
        to_row.append(self._cc_toggle)
        to_row.append(self._bcc_toggle)
        fields.append(to_row)

        # CC
        self._cc_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        cc_lbl = Gtk.Label(label="Cc", xalign=1.0)
        cc_lbl.add_css_class("om-compose-field-label")
        self._cc_entry = Gtk.Entry()
        self._cc_entry.set_placeholder_text("copia@exemplo.com")
        self._cc_entry.add_css_class("om-compose-input")
        self._cc_entry.set_hexpand(True)
        self._cc_row.append(cc_lbl)
        self._cc_row.append(self._cc_entry)
        self._cc_row.set_visible(False)
        fields.append(self._cc_row)

        # CCO
        self._bcc_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        bcc_lbl = Gtk.Label(label="Cco", xalign=1.0)
        bcc_lbl.add_css_class("om-compose-field-label")
        self._bcc_entry = Gtk.Entry()
        self._bcc_entry.set_placeholder_text("copia.oculta@exemplo.com")
        self._bcc_entry.add_css_class("om-compose-input")
        self._bcc_entry.set_hexpand(True)
        self._bcc_row.append(bcc_lbl)
        self._bcc_row.append(self._bcc_entry)
        self._bcc_row.set_visible(False)
        fields.append(self._bcc_row)

        # Assunto
        subj_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        subj_lbl = Gtk.Label(label="Assunto", xalign=1.0)
        subj_lbl.add_css_class("om-compose-field-label")
        self._subject_entry = Gtk.Entry()
        self._subject_entry.set_placeholder_text("Assunto da mensagem")
        self._subject_entry.add_css_class("om-compose-input")
        self._subject_entry.set_hexpand(True)
        subj_row.append(subj_lbl)
        subj_row.append(self._subject_entry)
        fields.append(subj_row)

        outer.append(fields)

        # --------------------------------------------------------------
        # 3. Frame do Editor HTML com Barra de Formatação Completa
        # --------------------------------------------------------------
        editor_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        editor_frame.add_css_class("om-compose-frame")
        editor_frame.set_margin_start(12)
        editor_frame.set_margin_end(12)
        editor_frame.set_vexpand(True)
        editor_frame.set_hexpand(True)

        fmt_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        fmt_bar.add_css_class("om-format-bar")

        self._btn_bold = self._fmt_toggle("B", "Negrito (Ctrl+B)", "bold", markup="<b>B</b>")
        self._btn_italic = self._fmt_toggle("I", "Itálico (Ctrl+I)", "italic", markup="<i>I</i>")
        self._btn_under = self._fmt_toggle("U", "Sublinhado (Ctrl+U)", "underline", markup="<u>U</u>")
        self._btn_strike = self._fmt_toggle("S", "Tachado", "strikeThrough", markup="<s>S</s>")

        for b in (self._btn_bold, self._btn_italic, self._btn_under, self._btn_strike):
            fmt_bar.append(b)

        fmt_bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        fmt_bar.append(self._fmt_btn("H1", "Título grande", lambda: self._exec("formatBlock", "H1")))
        fmt_bar.append(self._fmt_btn("H2", "Subtítulo", lambda: self._exec("formatBlock", "H2")))
        fmt_bar.append(self._fmt_btn("P", "Parágrafo normal", lambda: self._exec("formatBlock", "P")))

        fmt_bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        self._btn_ul = self._fmt_toggle("•", "Lista com marcadores", "insertUnorderedList")
        self._btn_ol = self._fmt_toggle("1.", "Lista numerada", "insertOrderedList")
        fmt_bar.append(self._btn_ul)
        fmt_bar.append(self._btn_ol)
        fmt_bar.append(self._fmt_btn("❝", "Citação", lambda: self._exec("formatBlock", "BLOCKQUOTE")))
        fmt_bar.append(self._fmt_btn("</>", "Bloco de código", lambda: self._exec("formatBlock", "PRE")))

        fmt_bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        # Botão Inserir Link com popover limpo
        self._link_btn = Gtk.MenuButton()
        self._link_btn.set_icon_name("insert-link-symbolic")
        self._link_btn.add_css_class("flat")
        self._link_btn.set_tooltip_text("Inserir link")
        self._link_btn.set_popover(self._build_link_popover())
        fmt_bar.append(self._link_btn)

        # Botão Inserir Imagem inline
        img_btn = Gtk.Button.new_from_icon_name("insert-image-symbolic")
        img_btn.add_css_class("flat")
        img_btn.set_tooltip_text("Inserir imagem no corpo do e-mail")
        img_btn.connect("clicked", self._on_pick_inline_image)
        fmt_bar.append(img_btn)

        clear_btn = Gtk.Button.new_from_icon_name("edit-clear-symbolic")
        clear_btn.add_css_class("flat")
        clear_btn.set_tooltip_text("Limpar formatação")
        clear_btn.connect("clicked", lambda _b: self._exec("removeFormat"))
        fmt_bar.append(clear_btn)

        editor_frame.append(fmt_bar)

        # WebKitGTK 6.0 ContentEditable
        ucm = WebKit.UserContentManager()
        ucm.register_script_message_handler("editor")
        ucm.connect("script-message-received::editor", self._on_editor_message)

        self._webview = WebKit.WebView(user_content_manager=ucm)
        self._webview.set_vexpand(True)
        self._webview.set_hexpand(True)
        wk_settings = self._webview.get_settings()
        wk_settings.set_enable_javascript(True)
        wk_settings.set_enable_developer_extras(False)
        self._webview.connect("decide-policy", self._on_compose_decide_policy)
        pal = read_noctalia_palette()
        rgba = Gdk.RGBA()
        rgba.parse(pal.window_bg)
        self._webview.set_background_color(rgba)
        editor_frame.append(self._webview)

        outer.append(editor_frame)

        # --------------------------------------------------------------
        # 4. Linha de anexos + dica Ctrl+Enter (estilo Omamail)
        # --------------------------------------------------------------
        attach_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        attach_bar.set_margin_start(12)
        attach_bar.set_margin_end(12)
        attach_bar.set_margin_top(5)
        attach_bar.set_margin_bottom(5)

        attach_btn = Gtk.Button()
        attach_btn.add_css_class("flat")
        att_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        att_inner.append(Gtk.Image.new_from_icon_name("mail-attachment-symbolic"))
        att_inner.append(Gtk.Label(label="Anexar..."))
        attach_btn.set_child(att_inner)
        attach_btn.connect("clicked", self._on_pick_attachment)
        attach_bar.append(attach_btn)

        self._att_box = Gtk.FlowBox()
        self._att_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self._att_box.set_column_spacing(6)
        self._att_box.set_row_spacing(4)
        self._att_box.set_hexpand(True)
        attach_bar.append(self._att_box)

        hint_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        k1 = Gtk.Label(label="Ctrl+Enter")
        k1.add_css_class("om-kbd")
        h1 = Gtk.Label(label="enviar")
        h1.add_css_class("om-hint-text")
        hint_box.append(k1)
        hint_box.append(h1)
        attach_bar.append(hint_box)

        outer.append(attach_bar)

        # --------------------------------------------------------------
        # 5. Barra de status inferior estilo Omamail
        # --------------------------------------------------------------
        statusbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        statusbar.add_css_class("om-statusbar")

        mode_lbl = Gtk.Label(label="ESCREVER")
        mode_lbl.add_css_class("om-mode-badge")
        statusbar.append(mode_lbl)

        self._status_email = Gtk.Label(label=self._current_account().email, xalign=0.0)
        self._status_email.add_css_class("om-meta-dim")
        self._status_email.set_hexpand(True)
        statusbar.append(self._status_email)

        for key_txt, desc in (("Ctrl+Enter", "enviar"), ("esc", "fechar")):
            k = Gtk.Label(label=key_txt)
            k.add_css_class("om-kbd")
            d = Gtk.Label(label=desc)
            d.add_css_class("om-hint-text")
            statusbar.append(k)
            statusbar.append(d)

        outer.append(statusbar)

        self._toast_overlay.set_child(outer)
        self.set_content(self._toast_overlay)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

        self._prefill(reply_to, reply_all, forward_msg)

    @staticmethod
    def _on_compose_decide_policy(
        _webview: WebKit.WebView,
        decision: WebKit.PolicyDecision,
        decision_type: WebKit.PolicyDecisionType,
    ) -> bool:
        if decision_type == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION:
            decision.ignore()
            return True
        if decision_type == WebKit.PolicyDecisionType.NAVIGATION_ACTION:
            nav = decision.get_navigation_action()
            req = nav.get_request() if nav else None
            uri = (req.get_uri() if req else "") or ""
            nav_type = nav.get_navigation_type() if nav else WebKit.NavigationType.OTHER
            if nav_type == WebKit.NavigationType.OTHER and uri in ("about:blank", ""):
                return False
            decision.ignore()
            return True
        return False

    # ------------------------------------------------------------------
    # Barra de formatação HTML
    # ------------------------------------------------------------------
    def _fmt_toggle(
        self, label: str, tooltip: str, cmd: str, markup: str | None = None
    ) -> Gtk.ToggleButton:
        btn = Gtk.ToggleButton()
        btn.add_css_class("flat")
        btn.set_tooltip_text(tooltip)
        btn.set_focusable(False)
        lbl = Gtk.Label()
        if markup:
            lbl.set_markup(markup)
        else:
            lbl.set_text(label)
        btn.set_child(lbl)
        btn.connect("toggled", lambda b, c=cmd: self._on_fmt_toggled(b, c))
        return btn

    def _fmt_btn(self, label: str, tooltip: str, cb: Callable[[], None]) -> Gtk.Button:
        btn = Gtk.Button(label=label)
        btn.add_css_class("flat")
        btn.set_tooltip_text(tooltip)
        btn.set_focusable(False)
        btn.connect("clicked", lambda _b: cb())
        return btn

    def _on_fmt_toggled(self, _btn: Gtk.ToggleButton, cmd: str) -> None:
        if self._syncing_toggles:
            return
        self._exec(cmd)

    def _exec(self, cmd: str, val: str | None = None) -> None:
        js = f"window.nmExec({json.dumps(cmd)}, {json.dumps(val)});"
        self._webview.evaluate_javascript(js, -1, None, None, None, None)

    def _insert_html(self, snippet: str) -> None:
        js = f"window.nmInsertHtml({json.dumps(snippet)});"
        self._webview.evaluate_javascript(js, -1, None, None, None, None)

    def _build_link_popover(self) -> Gtk.Popover:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(10)
        box.set_margin_end(10)

        url_entry = Gtk.Entry()
        url_entry.set_placeholder_text("https://exemplo.com")
        url_entry.set_width_chars(30)

        text_entry = Gtk.Entry()
        text_entry.set_placeholder_text("Texto do link (opcional)")

        insert_btn = Gtk.Button(label="Inserir link")
        insert_btn.add_css_class("om-accent-btn")

        def do_insert(*_args) -> None:
            url = url_entry.get_text().strip()
            if not url:
                return
            if any(c in url for c in " \t\r\n\x00"):
                self._toast("URL inválida (não pode conter espaços ou caracteres de controle).")
                return
            if not url.startswith(("http://", "https://", "mailto:")):
                url = "https://" + url
            label = text_entry.get_text().strip() or url
            safe_url = html_lib.escape(url, quote=True)
            safe_lbl = html_lib.escape(label)
            self._insert_html(f'<a href="{safe_url}">{safe_lbl}</a> ')
            url_entry.set_text("")
            text_entry.set_text("")
            pop.popdown()

        insert_btn.connect("clicked", do_insert)
        url_entry.connect("activate", do_insert)
        text_entry.connect("activate", do_insert)

        box.append(Gtk.Label(label="Inserir link", xalign=0.0))
        box.append(url_entry)
        box.append(text_entry)
        box.append(insert_btn)
        pop.set_child(box)
        return pop

    def _on_pick_inline_image(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("Inserir imagem no corpo")
        ff = Gtk.FileFilter()
        ff.set_name("Imagens (PNG, JPEG, WEBP, GIF)")
        for pattern in ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.gif"):
            ff.add_pattern(pattern)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(ff)
        dialog.set_filters(filters)
        dialog.open(self, None, self._on_inline_image_picked)

    def _on_inline_image_picked(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error as exc:
            if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self._toast(f"Erro ao abrir imagem: {exc.message}")
            return
        except Exception:
            return

        if not gfile or not gfile.get_path():
            return
        try:
            path = Path(gfile.get_path())
            if not path.is_file():
                return
            if path.stat().st_size > 10 * 1024 * 1024:
                self._toast("Imagem muito grande para embutir (máx. 10 MB). Use Anexar.")
                return
            ctype, _ = mimetypes.guess_type(str(path))
            if not ctype or not ctype.startswith("image/"):
                ctype = "image/png"
            b64 = base64.b64encode(path.read_bytes()).decode("ascii")
            self._insert_html(f'<img src="data:{ctype};base64,{b64}" alt="{html_lib.escape(path.name)}"><br>')
        except Exception as exc:
            self._toast(f"Falha ao inserir imagem: {exc}")

    def _on_editor_message(self, _ucm: WebKit.UserContentManager, js_result: object) -> None:
        try:
            raw = js_result.to_string()
            data = json.loads(raw)
        except Exception:
            return

        if "html" in data:
            self._body_html = str(data.get("html", ""))
        if "text" in data:
            self._body_text = str(data.get("text", ""))

        self._syncing_toggles = True
        self._btn_bold.set_active(bool(data.get("bold", False)))
        self._btn_italic.set_active(bool(data.get("italic", False)))
        self._btn_under.set_active(bool(data.get("underline", False)))
        self._btn_strike.set_active(bool(data.get("strike", False)))
        self._btn_ul.set_active(bool(data.get("ul", False)))
        self._btn_ol.set_active(bool(data.get("ol", False)))
        self._syncing_toggles = False

    # ------------------------------------------------------------------
    # Dados da conta e preenchimento inicial
    # ------------------------------------------------------------------
    def _current_account(self) -> AccountConfig:
        idx = self._from_dropdown.get_selected()
        if 0 <= idx < len(self._accounts):
            return self._accounts[idx]
        return self._accounts[0]

    def _on_account_changed(self, *_args) -> None:
        self._status_email.set_text(self._current_account().email)

    def _prefill(
        self,
        reply_to: MessageRecord | None,
        reply_all: bool,
        forward_msg: MessageRecord | None,
    ) -> None:
        acc = self._current_account()
        sig_html = (
            f"<br><br><div>--<br>{html_lib.escape(acc.signature.strip()).replace(chr(10), '<br>')}</div>"
            if acc.signature.strip()
            else ""
        )
        initial_html = sig_html

        if reply_to:
            self._to_entry.set_text(reply_to.from_addr or reply_to.from_name)
            if reply_all:
                others = []
                for raw in (reply_to.to_addrs, reply_to.cc_addrs):
                    for _n, addr in email.utils.getaddresses([raw]):
                        if (
                            addr
                            and addr.lower() != acc.email.lower()
                            and addr.lower() != reply_to.from_addr.lower()
                        ):
                            others.append(addr)
                if others:
                    self._cc_entry.set_text(", ".join(dict.fromkeys(others)))
                    self._cc_toggle.set_active(True)
            subj = " ".join((reply_to.subject or "").split())
            if not subj.lower().startswith("re:"):
                subj = f"Re: {subj}"
            self._subject_entry.set_text(subj)
            self._in_reply_to = " ".join((reply_to.message_id or "").split())
            refs_clean = " ".join((reply_to.references_hdr or "").split())
            self._references = f"{refs_clean} {self._in_reply_to}".strip()

            dt = datetime.fromtimestamp(reply_to.date_ts).strftime("%d/%m/%Y %H:%M") if reply_to.date_ts else ""
            quoted_src = html_lib.escape((reply_to.body_text or reply_to.snippet or "")).replace("\n", "<br>")
            sender_disp = html_lib.escape((reply_to.from_name or reply_to.from_addr or ""))
            initial_html = (
                f"<br>{sig_html}<br>"
                f"<div style='opacity:0.65'>Em {dt}, {sender_disp} escreveu:</div>"
                f"<blockquote>{quoted_src}</blockquote>"
            )
            self._webview.grab_focus()
        elif forward_msg:
            subj = " ".join((forward_msg.subject or "").split())
            if not subj.lower().startswith(("fwd:", "enc:")):
                subj = f"Fwd: {subj}"
            self._subject_entry.set_text(subj)
            dt = datetime.fromtimestamp(forward_msg.date_ts).strftime("%d/%m/%Y %H:%M") if forward_msg.date_ts else ""
            orig = html_lib.escape((forward_msg.body_text or forward_msg.snippet or "")).replace("\n", "<br>")
            initial_html = (
                f"<br>{sig_html}<br>"
                f"<blockquote><b>Mensagem encaminhada</b><br>"
                f"De: {html_lib.escape(forward_msg.from_name or '')} &lt;{html_lib.escape(forward_msg.from_addr or '')}&gt;<br>"
                f"Data: {dt}<br>"
                f"Assunto: {html_lib.escape(subj)}<br>"
                f"Para: {html_lib.escape(forward_msg.to_addrs or '')}<br><br>{orig}</blockquote>"
            )
            self._to_entry.grab_focus()
        else:
            self._to_entry.grab_focus()

        self._body_html = initial_html
        self._webview.load_html(_build_editor_html(initial_html), None)

    def _on_key_pressed(
        self, _ctrl: Gtk.EventControllerKey, keyval: int, _keycode: int, state: Gdk.ModifierType
    ) -> bool:
        if keyval == Gdk.KEY_Return and (state & Gdk.ModifierType.CONTROL_MASK):
            self._on_send_clicked(self._send_btn)
            return True
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    # ------------------------------------------------------------------
    # Anexos de arquivo
    # ------------------------------------------------------------------
    def _on_pick_attachment(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("Anexar arquivos")
        dialog.open_multiple(self, None, self._on_attachments_picked)

    def _on_attachments_picked(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            files = dialog.open_multiple_finish(result)
        except GLib.Error as exc:
            if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self._toast(f"Erro ao selecionar anexos: {exc.message}")
            return
        except Exception:
            return

        if not files:
            return
        for i in range(files.get_n_items()):
            gfile = files.get_item(i)
            path_str = gfile.get_path() if gfile else None
            if not path_str:
                continue
            path = Path(path_str)
            if path.is_file() and path not in self._attachments:
                self._attachments.append(path)
        self._rebuild_attachment_chips()

    def _rebuild_attachment_chips(self) -> None:
        while child := self._att_box.get_first_child():
            self._att_box.remove(child)
        for path in self._attachments:
            chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            chip.add_css_class("om-chip")
            chip.append(Gtk.Label(label=path.name))
            rm = Gtk.Button.new_from_icon_name("window-close-symbolic")
            rm.add_css_class("flat")
            rm.connect("clicked", lambda _b, p=path: self._remove_attachment(p))
            chip.append(rm)
            self._att_box.append(chip)

    def _remove_attachment(self, path: Path) -> None:
        if path in self._attachments:
            self._attachments.remove(path)
            self._rebuild_attachment_chips()

    # ------------------------------------------------------------------
    # Envio e Rascunho
    # ------------------------------------------------------------------
    def _set_busy(self, busy: bool) -> None:
        self._sending = busy
        self._send_btn.set_sensitive(not busy)
        self._spinner.set_visible(busy)
        if busy:
            self._spinner.start()
        else:
            self._spinner.stop()

    def _on_send_clicked(self, _btn: Gtk.Button) -> None:
        if self._sending:
            return
        to_list = _split_addresses(self._to_entry.get_text())
        cc_list = _split_addresses(self._cc_entry.get_text())
        bcc_list = _split_addresses(self._bcc_entry.get_text())
        if not to_list and not cc_list and not bcc_list:
            self._toast("Informe pelo menos um destinatário.")
            self._to_entry.grab_focus()
            return
        try:
            _extract_valid_envelope_addresses(to_list + cc_list + bcc_list)
        except ValueError as exc:
            self._toast(str(exc))
            self._to_entry.grab_focus()
            return

        account = self._current_account()
        subject = self._subject_entry.get_text().strip() or "(Sem assunto)"
        body_html = self._body_html
        body_text = self._body_text
        atts = list(self._attachments)

        self._set_busy(True)

        def worker() -> None:
            try:
                send_email(
                    account=account,
                    db=self._db,
                    to_addrs=to_list,
                    subject=subject,
                    body_text=body_text,
                    body_html=body_html,
                    cc_addrs=cc_list,
                    bcc_addrs=bcc_list,
                    attachments=atts,
                    in_reply_to=self._in_reply_to,
                    references=self._references,
                )
                GLib.idle_add(self._on_send_success, account.id)
            except Exception as exc:
                GLib.idle_add(self._on_send_error, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_send_success(self, account_id: str) -> bool:
        self._set_busy(False)
        self._on_sent(account_id)
        self.close()
        return False

    def _on_send_error(self, error_msg: str) -> bool:
        self._set_busy(False)
        self._toast(f"Falha ao enviar: {error_msg}")
        return False

    def _on_save_draft(self, _btn: Gtk.Button) -> None:
        if self._sending:
            return
        account = self._current_account()
        to_list = _split_addresses(self._to_entry.get_text())
        cc_list = _split_addresses(self._cc_entry.get_text())
        bcc_list = _split_addresses(self._bcc_entry.get_text())
        subject = self._subject_entry.get_text().strip() or "(Sem assunto)"
        body_html = self._body_html
        body_text = self._body_text
        atts = list(self._attachments)

        self._set_busy(True)

        def worker() -> None:
            try:
                save_draft(
                    account=account,
                    db=self._db,
                    to_addrs=to_list,
                    subject=subject,
                    body_text=body_text,
                    body_html=body_html,
                    cc_addrs=cc_list,
                    bcc_addrs=bcc_list,
                    attachments=atts,
                )
                GLib.idle_add(self._on_draft_saved)
            except Exception as exc:
                GLib.idle_add(self._on_send_error, f"Rascunho: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _on_draft_saved(self) -> bool:
        self._set_busy(False)
        self._toast("Rascunho salvo na conta.")
        return False

    def _toast(self, text: str) -> None:
        self._toast_overlay.add_toast(Adw.Toast.new(text))
