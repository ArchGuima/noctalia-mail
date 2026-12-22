"""Paleta dinâmica do Noctalia + CSS compacto e reto (sem cantos redondos) inspirado no Omamail."""

from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup

NOCTALIA_GTK4_CSS = Path.home() / ".config/gtk-4.0/noctalia.css"


@dataclass
class NoctaliaPalette:
    window_bg: str = "#15162e"
    window_fg: str = "#ece9f4"
    card_bg: str = "#20213d"
    sidebar_bg: str = "#20213d"
    accent_bg: str = "#f7e9a8"
    accent_fg: str = "#302c1e"
    destructive_bg: str = "#ed8296"


def read_noctalia_palette() -> NoctaliaPalette:
    pal = NoctaliaPalette()
    if not NOCTALIA_GTK4_CSS.exists():
        return pal
    try:
        css = NOCTALIA_GTK4_CSS.read_text(encoding="utf-8")
    except Exception:
        return pal

    mapping = {
        "window_bg_color": "window_bg",
        "window_fg_color": "window_fg",
        "card_bg_color": "card_bg",
        "sidebar_bg_color": "sidebar_bg",
        "accent_bg_color": "accent_bg",
        "accent_fg_color": "accent_fg",
        "destructive_bg_color": "destructive_bg",
    }
    for css_name, attr in mapping.items():
        m = re.search(rf"@define-color\s+{css_name}\s+(#[0-9a-fA-F]{{6,8}})\s*;", css)
        if m:
            setattr(pal, attr, m.group(1)[:7])
    return pal


APP_CSS = """
/* Noctalia Mail — Compacto, reto (0px border-radius) e integrado à paleta do Noctalia */

* {
    border-radius: 0px;
}

window {
    background-color: @window_bg_color;
    color: @window_fg_color;
    font-size: 12.5px;
}

button,
togglebutton,
menubutton > button,
dropdown > button {
    border-radius: 0px;
    min-height: 24px;
    min-width: 24px;
    padding: 2px 6px;
    font-size: 12px;
}

entry,
searchentry,
popover > contents,
list,
row,
checkbutton check {
    border-radius: 0px;
}

headerbar {
    min-height: 32px;
    padding: 2px 6px;
}

/* Barra superior unificada compacta */
.om-topbar {
    background-color: @window_bg_color;
    border-bottom: 1px solid alpha(@window_fg_color, 0.11);
    padding: 3px 8px;
    min-height: 32px;
}

/* Barra de ações rápidas clássica de cliente de e-mail (compacta e reta) */
.om-actionbar {
    background-color: alpha(@card_bg_color, 0.42);
    border-bottom: 1px solid alpha(@window_fg_color, 0.11);
    padding: 2px 8px;
    min-height: 28px;
}

.om-actionbar button,
.om-actionbar togglebutton {
    min-height: 22px;
    padding: 1px 5px;
    font-size: 11.5px;
}

.om-actionbar button.om-accent-btn {
    padding: 2px 10px;
    min-height: 24px;
    font-weight: 700;
    font-size: 12px;
    background-color: @accent_bg_color;
    color: @accent_fg_color;
    border: 1px solid @accent_bg_color;
}

.om-actionbar button.om-accent-btn:hover {
    opacity: 0.9;
}

.om-actionbar togglebutton:checked {
    background-color: alpha(@accent_bg_color, 0.18);
    color: @accent_bg_color;
}

.om-brand {
    font-weight: 700;
    font-size: 12.5px;
    letter-spacing: 0.2px;
    color: @window_fg_color;
}

.om-search {
    border-radius: 0px;
    background-color: alpha(@card_bg_color, 0.6);
    border: 1px solid alpha(@window_fg_color, 0.16);
    min-height: 24px;
    font-size: 12px;
    padding: 0 6px;
}

.om-search:focus-within {
    border-color: @accent_bg_color;
    box-shadow: none;
}

.om-compose-outline {
    border-radius: 0px;
    padding: 2px 10px;
    min-height: 24px;
    font-weight: 600;
    font-size: 12px;
    background-color: alpha(@card_bg_color, 0.55);
    color: @window_fg_color;
    border: 1px solid alpha(@window_fg_color, 0.2);
}

.om-compose-outline:hover {
    background-color: alpha(@accent_bg_color, 0.14);
    border-color: @accent_bg_color;
    color: @accent_bg_color;
}

.om-accent-btn {
    border-radius: 0px;
    padding: 2px 11px;
    min-height: 24px;
    font-weight: 700;
    font-size: 12px;
    background-color: @accent_bg_color;
    color: @accent_fg_color;
    border: 1px solid @accent_bg_color;
}

.om-accent-btn:hover {
    opacity: 0.9;
}

/* Sidebar compacta */
.om-sidebar {
    background-color: @window_bg_color;
    border-right: 1px solid alpha(@window_fg_color, 0.11);
}

.om-folder-list {
    background: transparent;
    padding: 3px 0;
}

.om-folder-list row {
    border-radius: 0px;
    margin: 0;
    padding: 5px 10px;
    min-height: 26px;
    border-left: 2px solid transparent;
    font-size: 12.5px;
}

.om-folder-list row:hover {
    background-color: alpha(@card_bg_color, 0.6);
}

.om-folder-list row:selected {
    background-color: alpha(@accent_bg_color, 0.16);
    border-left: 2px solid @accent_bg_color;
    color: @window_fg_color;
    font-weight: 600;
}

.om-section-title {
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.6px;
    color: alpha(@window_fg_color, 0.45);
    padding: 8px 10px 2px 10px;
}

.om-folder-count {
    font-family: "JetBrains Mono", "Adwaita Mono", monospace;
    font-size: 11px;
    font-weight: 700;
    color: @accent_bg_color;
}

.om-folder-count-dim {
    font-family: "JetBrains Mono", "Adwaita Mono", monospace;
    font-size: 10.5px;
    font-weight: 500;
    color: alpha(@window_fg_color, 0.48);
}

.om-account-footer {
    border-top: 1px solid alpha(@window_fg_color, 0.11);
    padding: 6px 8px;
}

.om-avatar-sq {
    min-width: 22px;
    min-height: 22px;
    border-radius: 0px;
    background-color: alpha(@card_bg_color, 0.95);
    border: 1px solid alpha(@window_fg_color, 0.18);
    color: @accent_bg_color;
    font-family: "JetBrains Mono", "Adwaita Mono", monospace;
    font-weight: 700;
    font-size: 11px;
}

/* Lista central compacta */
.om-list-pane {
    background-color: @window_bg_color;
    border-right: 1px solid alpha(@window_fg_color, 0.11);
}

.om-batch-bar {
    background-color: @card_bg_color;
    border-bottom: 1px solid alpha(@accent_bg_color, 0.35);
    padding: 3px 6px;
    min-height: 28px;
}

.om-msg-list {
    background: transparent;
}

.om-msg-list row {
    border-radius: 0px;
    margin: 0;
    padding: 6px 10px;
    border-bottom: 1px solid alpha(@window_fg_color, 0.06);
    border-left: 2px solid transparent;
}

.om-msg-list row:hover {
    background-color: alpha(@card_bg_color, 0.52);
}

.om-msg-list row:selected {
    background-color: alpha(@card_bg_color, 0.92);
    border-left: 2px solid @accent_bg_color;
}

.om-row-checked {
    background-color: alpha(@accent_bg_color, 0.12);
}

.om-unread-dot {
    min-width: 5px;
    min-height: 5px;
    border-radius: 0px;
    background-color: @accent_bg_color;
}

.om-unread-dot-hidden {
    min-width: 5px;
    min-height: 5px;
    background-color: transparent;
}

.om-sender-unread {
    font-weight: 700;
    font-size: 12px;
    color: @window_fg_color;
}

.om-sender-read {
    font-weight: 400;
    font-size: 12px;
    color: alpha(@window_fg_color, 0.62);
}

.om-subject-unread {
    font-weight: 700;
    font-size: 12.5px;
    color: @window_fg_color;
}

.om-subject-read {
    font-weight: 400;
    font-size: 12.5px;
    color: alpha(@window_fg_color, 0.85);
}

.om-snippet {
    font-size: 11.5px;
    color: alpha(@window_fg_color, 0.48);
}

.om-mono-time {
    font-family: "JetBrains Mono", "Adwaita Mono", monospace;
    font-size: 10.5px;
    color: alpha(@window_fg_color, 0.52);
}

.om-thread-box {
    font-family: "JetBrains Mono", "Adwaita Mono", monospace;
    font-size: 10px;
    font-weight: 600;
    padding: 0px 4px;
    border-radius: 0px;
    background-color: alpha(@card_bg_color, 0.9);
    border: 1px solid alpha(@window_fg_color, 0.18);
    color: alpha(@window_fg_color, 0.82);
}

.om-star-btn {
    min-width: 18px;
    min-height: 18px;
    padding: 0px 2px;
}

.om-star-active {
    color: @accent_bg_color;
}

.om-star-dim {
    color: alpha(@window_fg_color, 0.32);
}

.om-row-del-btn {
    min-width: 18px;
    min-height: 18px;
    padding: 0px 2px;
    color: alpha(@window_fg_color, 0.45);
}

.om-row-del-btn:hover {
    color: @destructive_bg_color;
}

/* Painel de Leitura compacto */
.om-reader-pane {
    background-color: @window_bg_color;
}

.om-reader-header {
    padding: 12px 18px 10px 18px;
    border-bottom: 1px solid alpha(@window_fg_color, 0.08);
}

.om-reader-subject {
    font-size: 16.5px;
    font-weight: 700;
    color: @window_fg_color;
}

.om-meta-primary {
    font-size: 12.5px;
    color: @window_fg_color;
}

.om-meta-dim {
    font-size: 11.5px;
    color: alpha(@window_fg_color, 0.56);
}

.om-thread-strip {
    background-color: alpha(@card_bg_color, 0.42);
    border-bottom: 1px solid alpha(@window_fg_color, 0.09);
    padding: 5px 16px;
}

.om-thread-card {
    border-radius: 0px;
    padding: 3px 8px;
    min-height: 22px;
    background-color: alpha(@card_bg_color, 0.6);
    border: 1px solid alpha(@window_fg_color, 0.14);
}

.om-thread-card:hover {
    border-color: alpha(@window_fg_color, 0.34);
}

.om-thread-card-active {
    background-color: alpha(@accent_bg_color, 0.14);
    border-color: @accent_bg_color;
}

.om-banner-bar {
    background-color: alpha(@accent_bg_color, 0.11);
    border-bottom: 1px solid alpha(@accent_bg_color, 0.24);
    padding: 3px 16px;
}

.om-att-toggle {
    border-radius: 0px;
    padding: 2px 8px;
    min-height: 24px;
    font-size: 11.5px;
    background-color: alpha(@card_bg_color, 0.7);
    border: 1px solid alpha(@window_fg_color, 0.16);
    color: alpha(@window_fg_color, 0.86);
}

.om-att-chip {
    border-radius: 0px;
    padding: 2px 6px;
    background-color: @card_bg_color;
    border: 1px solid alpha(@window_fg_color, 0.14);
    font-size: 11.5px;
}

/* Barra de ações inferior do Leitor */
.om-reader-toolbar {
    background-color: @window_bg_color;
    border-top: 1px solid alpha(@window_fg_color, 0.11);
    padding: 4px 12px;
    min-height: 30px;
}

.om-seg-group {
    border: 1px solid alpha(@window_fg_color, 0.18);
    border-radius: 0px;
    background-color: alpha(@card_bg_color, 0.4);
}

.om-seg-btn {
    border-radius: 0px;
    padding: 2px 9px;
    font-size: 11.5px;
    font-weight: 500;
    border: none;
    background: transparent;
    color: alpha(@window_fg_color, 0.72);
    min-height: 22px;
}

.om-seg-btn:checked {
    background-color: @accent_bg_color;
    color: @accent_fg_color;
    font-weight: 700;
}

/* Barra de status inferior compacta */
.om-statusbar {
    background-color: @window_bg_color;
    border-top: 1px solid alpha(@window_fg_color, 0.11);
    padding: 2px 8px;
    min-height: 22px;
}

.om-mode-badge {
    font-family: "JetBrains Mono", "Adwaita Mono", monospace;
    font-size: 10px;
    font-weight: 800;
    letter-spacing: 0.4px;
    padding: 1px 6px;
    border-radius: 0px;
    background-color: @accent_bg_color;
    color: @accent_fg_color;
}

.om-kbd {
    font-family: "JetBrains Mono", "Adwaita Mono", monospace;
    font-size: 10px;
    padding: 0px 5px;
    border-radius: 0px;
    background-color: alpha(@card_bg_color, 0.85);
    border: 1px solid alpha(@window_fg_color, 0.18);
    color: alpha(@window_fg_color, 0.82);
}

.om-hint-text {
    font-size: 10.5px;
    color: alpha(@window_fg_color, 0.5);
}

/* Compositor compacto e reto */
.om-compose-field-label {
    font-size: 12px;
    color: alpha(@window_fg_color, 0.56);
    min-width: 54px;
}

.om-compose-input {
    border-radius: 0px;
    background-color: alpha(@card_bg_color, 0.35);
    border: 1px solid alpha(@window_fg_color, 0.14);
    min-height: 26px;
    padding: 0 8px;
    font-size: 12.5px;
}

.om-compose-input:focus-within {
    border-color: @accent_bg_color;
    box-shadow: none;
}

.om-compose-frame {
    border-radius: 0px;
    border: 1px solid alpha(@window_fg_color, 0.18);
    background-color: @window_bg_color;
}

.om-compose-frame:focus-within {
    border-color: @accent_bg_color;
}

.om-format-bar {
    background-color: alpha(@card_bg_color, 0.55);
    border-bottom: 1px solid alpha(@window_fg_color, 0.1);
    padding: 3px 6px;
}

.om-format-bar button,
.om-format-bar togglebutton {
    min-height: 22px;
    min-width: 24px;
    padding: 1px 5px;
    border-radius: 0px;
    font-size: 11.5px;
}

.om-format-bar togglebutton:checked {
    background-color: alpha(@accent_bg_color, 0.22);
    color: @accent_bg_color;
}

.om-chip {
    border-radius: 0px;
    padding: 1px 6px;
    background-color: alpha(@card_bg_color, 0.9);
    border: 1px solid alpha(@window_fg_color, 0.16);
    font-size: 11.5px;
}
"""


def build_email_html_document(
    body_html: str,
    body_text: str,
    palette: NoctaliaPalette,
    block_remote_images: bool = True,
    mode: str = "reader",  # reader | original | plain
) -> tuple[str, bool]:
    """Gera documento HTML seguro com CSP estrito para os 3 modos (Leitor, Original, Texto)."""
    blocked_any = False

    if mode == "plain" or not body_html.strip():
        inner_html = _plain_text_to_html(body_text if body_text.strip() else _strip_html(body_html))
        return _wrap_doc(inner_html, palette, light_paper=False, reader_clean=True, block_remote_images=True), False

    soup = BeautifulSoup(body_html, "html.parser")
    # Remove tags perigosas ou vetores de vazamento/execução
    for bad in soup(
        ["script", "iframe", "object", "embed", "form", "meta", "base", "link", "applet", "video", "audio", "source", "track"]
    ):
        bad.decompose()

    # Remove atributos de eventos inline (on*) e URIs javascript:
    for tag in soup.find_all(True):
        for attr_name in list(tag.attrs.keys()):
            low_attr = attr_name.lower()
            if low_attr.startswith("on"):
                del tag.attrs[attr_name]
            elif low_attr in ("href", "xlink:href", "action", "formaction"):
                val = str(tag.attrs.get(attr_name, "")).strip().lower()
                if val.startswith(("javascript:", "vbscript:", "file:", "data:")):
                    del tag.attrs[attr_name]

    if block_remote_images:
        ext_url_re = re.compile(r"url\(\s*['\"]?(?:https?:|//)[^)]+\)", re.IGNORECASE)
        ext_import_re = re.compile(r"@import\s+[^;]+;?", re.IGNORECASE)

        for img in soup.find_all("img"):
            src = (img.get("src") or "").strip()
            srcset = (img.get("srcset") or "").strip()
            if src.startswith(("http://", "https://", "//")):
                img["data-blocked-src"] = src
                img["src"] = ""
                img["style"] = "display:none;"
                blocked_any = True
            if srcset:
                del img["srcset"]
                blocked_any = True

        # Bloqueia imagens/fundos externos em atributos HTML (background, poster, svg image href)
        for tag in soup.find_all(True):
            for attr in ("background", "poster"):
                val = str(tag.get(attr, "")).strip()
                if val.startswith(("http://", "https://", "//")):
                    del tag[attr]
                    blocked_any = True
            if tag.name in ("image", "use"):
                for attr in ("href", "xlink:href"):
                    val = str(tag.get(attr, "")).strip()
                    if val.startswith(("http://", "https://", "//")):
                        del tag[attr]
                        blocked_any = True
            if "style" in tag.attrs:
                st = str(tag.get("style", ""))
                if ext_url_re.search(st):
                    tag["style"] = ext_url_re.sub("none", st)
                    blocked_any = True

        # Bloqueia @import, image-set e url(http...) dentro de <style> (usa get_text() para evitar style_tag.string == None)
        ext_imgset_re = re.compile(r"image-set\(\s*[^)]*(?:https?:|//)[^)]*\)", re.IGNORECASE)
        for style_tag in soup.find_all("style"):
            css_txt = style_tag.get_text() or ""
            if ext_import_re.search(css_txt) or ext_url_re.search(css_txt) or ext_imgset_re.search(css_txt):
                css_txt = ext_import_re.sub("", css_txt)
                css_txt = ext_imgset_re.sub("none", css_txt)
                css_txt = ext_url_re.sub("none", css_txt)
                style_tag.clear()
                style_tag.append(css_txt)
                blocked_any = True

    if mode == "reader":
        for tag in soup.find_all(True):
            if tag.name == "style":
                tag.decompose()
                continue
            for attr in ("bgcolor", "color", "background"):
                if attr in tag.attrs:
                    del tag.attrs[attr]
            if "style" in tag.attrs:
                cleaned = re.sub(
                    r"(background(-color)?|color|font-family)\s*:[^;]+;?",
                    "",
                    str(tag["style"]),
                    flags=re.IGNORECASE,
                )
                if cleaned.strip():
                    tag["style"] = cleaned
                else:
                    del tag.attrs["style"]

    body_node = soup.find("body")
    inner_html = body_node.decode_contents() if body_node else str(soup)

    if mode == "original":
        return _wrap_doc(inner_html, palette, light_paper=True, reader_clean=False, block_remote_images=block_remote_images), blocked_any
    return _wrap_doc(inner_html, palette, light_paper=False, reader_clean=True, block_remote_images=block_remote_images), blocked_any


def _wrap_doc(
    inner_html: str,
    palette: NoctaliaPalette,
    light_paper: bool,
    reader_clean: bool,
    block_remote_images: bool = True,
) -> str:
    if light_paper:
        bg = "#f8f9fb"
        fg = "#1d1e26"
        link = "#2b5cab"
        quote_border = "#9aa4bc"
        quote_fg = "#50566b"
    else:
        bg = palette.window_bg
        fg = palette.window_fg
        link = palette.accent_bg
        quote_border = palette.accent_bg
        quote_fg = "#a5a7c6"

    img_src = "data: cid:" if block_remote_images else "https: http: data: cid:"
    csp = (
        f"default-src 'none'; img-src {img_src}; style-src 'unsafe-inline'; "
        "font-src data:; script-src 'none'; frame-src 'none'; object-src 'none'; "
        "base-uri 'none'; form-action 'none';"
    )

    max_w = "740px" if reader_clean else "100%"
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<style>
  :root {{
    color-scheme: {"light" if light_paper else "dark"};
  }}
  html, body {{
    margin: 0;
    padding: 0;
    background-color: {bg};
    color: {fg};
    font-family: "Adwaita Sans", "Inter", system-ui, -apple-system, sans-serif;
    font-size: 13.5px;
    line-height: 1.58;
    word-wrap: break-word;
    overflow-wrap: anywhere;
  }}
  body {{
    padding: 14px 20px 26px 20px;
  }}
  .om-content {{
    max-width: {max_w};
  }}
  h1, h2, h3 {{
    line-height: 1.3;
    margin: 0.8em 0 0.4em 0;
  }}
  a {{
    color: {link};
    text-decoration: underline;
    text-underline-offset: 2px;
  }}
  img {{
    max-width: 100%;
    height: auto;
    border-radius: 0px;
  }}
  table {{
    max-width: 100% !important;
  }}
  pre, code {{
    font-family: "JetBrains Mono", "Adwaita Mono", monospace;
    background: rgba(128, 128, 150, 0.16);
    border-radius: 0px;
    padding: 2px 5px;
    font-size: 12.5px;
  }}
  pre {{
    padding: 10px;
    overflow-x: auto;
  }}
  blockquote {{
    margin: 10px 0;
    padding: 3px 0 3px 12px;
    border-left: 2px solid {quote_border};
    color: {quote_fg};
  }}
  hr {{
    border: none;
    border-top: 1px solid rgba(150, 155, 180, 0.22);
    margin: 12px 0;
  }}
</style>
</head>
<body><div class="om-content">{inner_html}</div></body>
</html>"""


def _strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    try:
        soup = BeautifulSoup(raw_html, "html.parser")
        for bad in soup(["script", "style", "head"]):
            bad.decompose()
        return soup.get_text("\n", strip=True)
    except Exception:
        return re.sub(r"<[^>]+>", "", raw_html)


def _linkify_escaped(raw_line: str) -> str:
    """Escapa texto puro e transforma URLs http/https em links sem corromper pontuação final ou &."""
    url_re = re.compile(r"(https?://[^\s<>\"']+)")
    out: list[str] = []
    last = 0
    for m in url_re.finditer(raw_line):
        start, end = m.span()
        if start > last:
            out.append(html_lib.escape(raw_line[last:start]))
        raw_url = m.group(1)
        trailing = ""
        while raw_url and raw_url[-1] in ".,;:!?)>]":
            if raw_url[-1] == ")" and raw_url.count("(") >= raw_url.count(")"):
                break
            trailing = raw_url[-1] + trailing
            raw_url = raw_url[:-1]
        if raw_url:
            esc_href = html_lib.escape(raw_url, quote=True)
            esc_text = html_lib.escape(raw_url)
            out.append(f'<a href="{esc_href}">{esc_text}</a>')
        if trailing:
            out.append(html_lib.escape(trailing))
        last = end
    if last < len(raw_line):
        out.append(html_lib.escape(raw_line[last:]))
    return "".join(out)


def _plain_text_to_html(text: str) -> str:
    if not text.strip():
        return '<p style="opacity:0.5">(Mensagem vazia)</p>'
    lines = text.splitlines()
    out: list[str] = []
    in_quote = False

    for line in lines:
        if line.startswith(">"):
            if not in_quote:
                out.append("<blockquote>")
                in_quote = True
            out.append(_linkify_escaped(line.lstrip(">").lstrip()) + "<br>")
        else:
            if in_quote:
                out.append("</blockquote>")
                in_quote = False
            out.append(_linkify_escaped(line) + "<br>")
    if in_quote:
        out.append("</blockquote>")
    return "\n".join(out)
