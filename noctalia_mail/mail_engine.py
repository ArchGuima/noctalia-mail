"""Motor IMAP/SMTP: sincronização incremental, parser MIME robusto, envio e ações."""

from __future__ import annotations

import base64
from contextlib import contextmanager
import email
import email.header
import email.policy
import email.utils
import imaplib
import mimetypes
import os
import re
import smtplib
import socket
import ssl
import time
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Iterator

from bs4 import BeautifulSoup

from .config import AccountConfig, get_password
from .db import FolderRecord, MailDatabase

IMAP_TIMEOUT = 25
SMTP_TIMEOUT = 25
CLOSE_TIMEOUT = 2.0
MAX_ATTACHMENT_CACHE_BYTES = 25 * 1024 * 1024  # 25 MB por anexo no cache local
MAX_OUTGOING_ATTACHMENT_BYTES = 25 * 1024 * 1024  # 25 MB por anexo enviado
MAX_BODY_CHARS = 5 * 1024 * 1024  # 5 MB de corpo HTML/texto

_FORBIDDEN_HEADER_CHARS_RE = re.compile(r"[\r\n\x00\v\f\u0085\u2028\u2029]")
_BIDI_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_STRICT_EMAIL_RE = re.compile(r"^[^@\s<>]+@(?:[^@\s<>]+\.[^@\s<>]+|localhost)$")


def sanitize_attachment_display_name(raw_name: str, fallback: str = "anexo") -> str:
    """Normaliza nome de anexo removendo Path Traversal, controle ASCII e Unicode Bidi (anti-RLO spoofing)."""
    normalized = (raw_name or "").replace("\\", "/")
    base = os.path.basename(normalized)
    base = _BIDI_CONTROL_RE.sub("", base).lstrip(".").strip()
    if not base or base in (".", ".."):
        return fallback
    return base[:180]

# Mapeamento de nomes traduzidos para pastas especiais
ROLE_DISPLAY_NAMES = {
    "inbox": "Caixa de Entrada",
    "sent": "Enviados",
    "drafts": "Rascunhos",
    "archive": "Arquivo",
    "junk": "Spam",
    "trash": "Lixeira",
}

SPECIAL_USE_FLAGS = {
    r"\sent": "sent",
    r"\drafts": "drafts",
    r"\trash": "trash",
    r"\junk": "junk",
    r"\archive": "archive",
    r"\all": "archive",
}

NAME_HEURISTICS = {
    "inbox": "inbox",
    "sent": "sent",
    "sent mail": "sent",
    "sent messages": "sent",
    "sent items": "sent",
    "enviados": "sent",
    "itens enviados": "sent",
    "e-mails enviados": "sent",
    "drafts": "drafts",
    "rascunhos": "drafts",
    "trash": "trash",
    "deleted": "trash",
    "deleted items": "trash",
    "deleted messages": "trash",
    "bin": "trash",
    "lixeira": "trash",
    "itens excluídos": "trash",
    "junk": "junk",
    "spam": "junk",
    "junk email": "junk",
    "lixo eletrônico": "junk",
    "archive": "archive",
    "arquivo": "archive",
    "all mail": "archive",
    "todos os e-mails": "archive",
}


@dataclass
class SyncResult:
    account_id: str
    new_inbox_messages: list[dict[str, Any]]
    error: str = ""


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _ensure_secure_transport(host: str, security: str, proto: str) -> None:
    if security == "none" and host.strip().lower() not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"Conexão {proto} sem criptografia é permitida apenas para servidores locais (localhost/127.0.0.1). Use SSL/TLS ou STARTTLS."
        )


def _force_close_imap(conn: imaplib.IMAP4) -> None:
    sock = getattr(conn, "sock", None)
    if sock is not None:
        try:
            sock.settimeout(CLOSE_TIMEOUT)
        except Exception:
            pass
    try:
        conn.logout()
    except Exception:
        try:
            conn.shutdown()
        except Exception:
            pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _force_close_smtp(srv: smtplib.SMTP) -> None:
    sock = getattr(srv, "sock", None)
    if sock is not None:
        try:
            sock.settimeout(CLOSE_TIMEOUT)
        except Exception:
            pass
    try:
        srv.quit()
    except Exception:
        pass
    finally:
        try:
            srv.close()
        except Exception:
            pass
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


@contextmanager
def _imap_session(account: AccountConfig, password: str) -> Iterator[imaplib.IMAP4]:
    """Gerenciador de contexto seguro para IMAP com timeout, TLS estrito e fechamento garantido de socket."""
    _ensure_secure_transport(account.imap_host, account.imap_security, "IMAP")
    conn: imaplib.IMAP4 | None = None
    try:
        if account.imap_security == "ssl":
            conn = imaplib.IMAP4_SSL(
                account.imap_host,
                int(account.imap_port),
                ssl_context=_make_ssl_context(),
                timeout=IMAP_TIMEOUT,
            )
        else:
            conn = imaplib.IMAP4(account.imap_host, int(account.imap_port), timeout=IMAP_TIMEOUT)
            if account.imap_security == "starttls":
                conn.starttls(ssl_context=_make_ssl_context())
        conn.login(account.effective_username, password)
        yield conn
    finally:
        if conn is not None:
            _force_close_imap(conn)


@contextmanager
def _smtp_session(account: AccountConfig, password: str) -> Iterator[smtplib.SMTP]:
    """Gerenciador de contexto seguro para SMTP com timeout, TLS estrito e fechamento garantido de socket."""
    _ensure_secure_transport(account.smtp_host, account.smtp_security, "SMTP")
    srv: smtplib.SMTP | None = None
    try:
        if account.smtp_security == "ssl":
            srv = smtplib.SMTP_SSL(
                account.smtp_host,
                int(account.smtp_port),
                context=_make_ssl_context(),
                timeout=SMTP_TIMEOUT,
            )
        else:
            srv = smtplib.SMTP(account.smtp_host, int(account.smtp_port), timeout=SMTP_TIMEOUT)
            srv.ehlo()
            if account.smtp_security == "starttls":
                srv.starttls(context=_make_ssl_context())
                srv.ehlo()
        srv.login(account.effective_username, password)
        yield srv
    finally:
        if srv is not None:
            _force_close_smtp(srv)


def test_account_connection(account: AccountConfig, password: str) -> tuple[bool, str]:
    """Testa login IMAP e SMTP e retorna (sucesso, mensagem em PT-BR)."""
    try:
        with _imap_session(account, password):
            pass
    except imaplib.IMAP4.error as exc:
        msg = _decode_bytes(exc.args[0]) if exc.args else str(exc)
        hint = ""
        if "gmail" in account.imap_host.lower():
            hint = "\nDica Gmail: use uma Senha de App (não a senha normal da conta)."
        return False, f"Falha IMAP: {msg}{hint}"
    except (socket.timeout, TimeoutError, imaplib.IMAP4.abort):
        return False, f"Tempo esgotado ou conexão interrompida ({IMAP_TIMEOUT}s) no IMAP ({account.imap_host}:{account.imap_port})."
    except ssl.SSLError as exc:
        return False, f"Erro SSL/TLS no IMAP ({account.imap_host}:{account.imap_port}): {exc}"
    except Exception as exc:
        return False, f"Erro ao conectar no IMAP ({account.imap_host}:{account.imap_port}): {exc}"

    try:
        with _smtp_session(account, password):
            pass
    except smtplib.SMTPAuthenticationError as exc:
        return False, f"IMAP ok, mas falha de autenticação SMTP: {exc.smtp_error or exc}"
    except (socket.timeout, TimeoutError, smtplib.SMTPServerDisconnected):
        return False, f"IMAP ok, mas tempo esgotado ou conexão interrompida ({SMTP_TIMEOUT}s) no SMTP ({account.smtp_host}:{account.smtp_port})."
    except ssl.SSLError as exc:
        return False, f"IMAP ok, mas erro SSL/TLS no SMTP ({account.smtp_host}:{account.smtp_port}): {exc}"
    except Exception as exc:
        return False, f"IMAP ok, mas erro ao conectar no SMTP ({account.smtp_host}:{account.smtp_port}): {exc}"

    return True, "Conexão IMAP e SMTP verificada com sucesso!"


# ---------------------------------------------------------------------------
# Utilitários IMAP & MIME
# ---------------------------------------------------------------------------

def _decode_bytes(val: Any) -> str:
    if isinstance(val, bytes):
        for enc in ("utf-8", "latin-1", "cp1252"):
            try:
                return val.decode(enc)
            except Exception:
                continue
        return val.decode("utf-8", errors="replace")
    return str(val)


def _decode_imap_utf7(s: str) -> str:
    """Decodifica nomes de pastas IMAP Modified UTF-7 (RFC 3501)."""
    if "&" not in s:
        return s
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        if s[i] == "&":
            end = s.find("-", i + 1)
            if end == -1:
                out.append(s[i:])
                break
            if end == i + 1:
                out.append("&")
            else:
                b64 = s[i + 1 : end].replace(",", "/")
                pad = (4 - len(b64) % 4) % 4
                try:
                    raw = base64.b64decode(b64 + "=" * pad)
                    out.append(raw.decode("utf-16-be"))
                except Exception:
                    out.append(s[i : end + 1])
            i = end + 1
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def _quote_mailbox(name: str) -> str:
    if "\r" in name or "\n" in name or "\x00" in name:
        raise ValueError("Nome de pasta IMAP inválido (contém caracteres de controle).")
    escaped = name.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _parse_list_line(line: bytes) -> tuple[list[str], str, str] | None:
    text = _decode_bytes(line)
    m = re.match(r'^\(([^)]*)\)\s+(?:"([^"]*)"|NIL)\s+(.+)$', text)
    if not m:
        return None
    flags = [f.strip().lower() for f in m.group(1).split() if f.strip()]
    delim = m.group(2) or "/"
    mailbox = m.group(3).strip()
    if mailbox.startswith('"') and mailbox.endswith('"'):
        mailbox = mailbox[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return flags, delim, mailbox


def discover_folders(imap: imaplib.IMAP4, account_id: str) -> list[FolderRecord]:
    status, data = imap.list()
    if status != "OK" or not data:
        return [
            FolderRecord(
                account_id=account_id,
                remote_name="INBOX",
                role="inbox",
                display_name=ROLE_DISPLAY_NAMES["inbox"],
            )
        ]

    discovered: list[FolderRecord] = []
    assigned_roles: set[str] = set()

    parsed_entries: list[tuple[list[str], str, str]] = []
    for item in data:
        if isinstance(item, tuple):
            item = item[0]
        if not isinstance(item, bytes):
            continue
        parsed = _parse_list_line(item)
        if not parsed:
            continue
        flags, delim, remote_name = parsed
        if r"\noselect" in flags:
            continue
        parsed_entries.append((flags, delim, remote_name))

    # 1ª passagem: INBOX e flags oficiais RFC 6154 (\Sent, \Drafts, \Trash, \Junk, \Archive, \All)
    roles_by_remote: dict[str, str] = {}
    skip_remotes: set[str] = set()

    for flags, delim, remote_name in parsed_entries:
        if r"\flagged" in flags:
            # Pasta virtual "Com estrela" do Gmail (já existe como visualização nativa na sidebar)
            skip_remotes.add(remote_name)
            continue
        if remote_name.upper() == "INBOX":
            roles_by_remote[remote_name] = "inbox"
            assigned_roles.add("inbox")
            continue
        for fl in flags:
            if fl in SPECIAL_USE_FLAGS:
                candidate = SPECIAL_USE_FLAGS[fl]
                if candidate not in assigned_roles:
                    roles_by_remote[remote_name] = candidate
                    assigned_roles.add(candidate)
                    break

    # 2ª passagem: heurística por nome apenas para papéis ainda não atribuídos
    for flags, delim, remote_name in parsed_entries:
        if remote_name in skip_remotes:
            continue
        decoded = _decode_imap_utf7(remote_name)
        leaf = decoded.split(delim)[-1] if delim else decoded
        role = roles_by_remote.get(remote_name, "")

        if not role:
            key = leaf.strip().lower()
            candidate = NAME_HEURISTICS.get(key, "")
            if candidate and candidate not in assigned_roles:
                role = candidate
                assigned_roles.add(role)

        if role:
            display = ROLE_DISPLAY_NAMES.get(role, leaf)
        else:
            role = "custom"
            display = leaf

        discovered.append(
            FolderRecord(
                account_id=account_id,
                remote_name=remote_name,
                role=role,
                display_name=display,
            )
        )

    if "inbox" not in assigned_roles:
        discovered.insert(
            0,
            FolderRecord(
                account_id=account_id,
                remote_name="INBOX",
                role="inbox",
                display_name=ROLE_DISPLAY_NAMES["inbox"],
            ),
        )

    return discovered


def _decode_header_str(value: str | None) -> str:
    if not value:
        return ""
    try:
        parts = email.header.decode_header(value)
        chunks: list[str] = []
        for raw, charset in parts:
            if isinstance(raw, bytes):
                enc = charset or "utf-8"
                try:
                    chunks.append(raw.decode(enc, errors="replace"))
                except LookupError:
                    chunks.append(raw.decode("utf-8", errors="replace"))
            else:
                chunks.append(str(raw))
        return "".join(chunks).strip()
    except Exception:
        return str(value).strip()


def _parse_address_single(raw: str | None) -> tuple[str, str]:
    decoded = _decode_header_str(raw)
    name, addr = email.utils.parseaddr(decoded)
    return name.strip(), addr.strip()


def _parse_address_list(raw_values: list[str]) -> str:
    if not raw_values:
        return ""
    addrs = email.utils.getaddresses([_decode_header_str(v) for v in raw_values])
    formatted: list[str] = []
    for name, addr in addrs:
        if name and addr:
            formatted.append(f"{name} <{addr}>")
        elif addr:
            formatted.append(addr)
    return ", ".join(formatted)


def _parse_date_ts(date_hdr: str | None) -> int:
    if not date_hdr:
        return int(time.time())
    try:
        dt = email.utils.parsedate_to_datetime(date_hdr)
        if dt is None:
            return int(time.time())
        return int(dt.timestamp())
    except Exception:
        return int(time.time())


def _html_to_snippet(html: str) -> str:
    try:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "head", "title"]):
            tag.decompose()
        text = soup.get_text(" ", strip=True)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", text).strip()[:220]


def _make_snippet(text: str, html: str) -> str:
    if text.strip():
        clean = re.sub(r"\s+", " ", text).strip()
        return clean[:220]
    if html.strip():
        return _html_to_snippet(html)
    return ""


def parse_raw_email(raw_bytes: bytes, is_read: bool, is_starred: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.compat32)

    subject = re.sub(r"[\r\n]+", " ", _decode_header_str(msg.get("Subject"))).strip() or "(Sem assunto)"
    from_name, from_addr = _parse_address_single(msg.get("From"))
    to_addrs = _parse_address_list(msg.get_all("To", []))
    cc_addrs = _parse_address_list(msg.get_all("Cc", []))
    date_ts = _parse_date_ts(msg.get("Date"))
    message_id = re.sub(r"[\r\n\t]+", " ", (msg.get("Message-ID") or "")).strip()
    in_reply_to = re.sub(r"[\r\n\t]+", " ", (msg.get("In-Reply-To") or "")).strip()
    references_hdr = re.sub(r"[\r\n\t]+", " ", (msg.get("References") or "")).strip()

    text_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []
    cid_map: dict[str, tuple[str, bytes]] = {}

    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            ctype = (part.get_content_type() or "application/octet-stream").lower()
            disp = (part.get("Content-Disposition") or "").lower()
            filename = _decode_header_str(part.get_filename())
            cid = (part.get("Content-ID") or "").strip().strip("<>")

            payload = part.get_payload(decode=True)
            if payload is None:
                continue

            is_attachment = "attachment" in disp or bool(filename and ctype not in ("text/plain", "text/html"))
            if is_attachment:
                if len(payload) > MAX_ATTACHMENT_CACHE_BYTES:
                    continue
                if cid and ctype.startswith("image/") and "inline" in disp and len(cid) <= 256:
                    cid_map[cid] = (ctype, payload)
                ext_guess = re.sub(r"[^a-z0-9]", "", ctype.split("/")[-1])[:12] or "bin"
                safe_fname = sanitize_attachment_display_name(filename, fallback=f"anexo.{ext_guess}")
                attachments.append(
                    {
                        "filename": safe_fname,
                        "content_type": ctype,
                        "content_id": cid[:256],
                        "data": payload,
                    }
                )
            elif cid and ctype.startswith("image/") and len(cid) <= 256:
                if len(payload) <= MAX_ATTACHMENT_CACHE_BYTES:
                    cid_map[cid] = (ctype, payload)
            elif ctype == "text/html":
                charset = part.get_content_charset() or "utf-8"
                html_parts.append(_safe_decode(payload[:MAX_BODY_CHARS], charset))
            elif ctype == "text/plain":
                charset = part.get_content_charset() or "utf-8"
                text_parts.append(_safe_decode(payload[:MAX_BODY_CHARS], charset))
    else:
        payload = msg.get_payload(decode=True) or b""
        ctype = (msg.get_content_type() or "text/plain").lower()
        charset = msg.get_content_charset() or "utf-8"
        if ctype == "text/html":
            html_parts.append(_safe_decode(payload[:MAX_BODY_CHARS], charset))
        else:
            text_parts.append(_safe_decode(payload[:MAX_BODY_CHARS], charset))

    body_text = "\n".join(text_parts).strip()
    body_html = "\n".join(html_parts).strip()

    # Resolver imagens inline cid: diretamente em data URIs (lambda evita interpretação de \ em re.sub)
    if body_html and cid_map:
        for cid, (ctype, raw_img) in cid_map.items():
            b64 = base64.b64encode(raw_img).decode("ascii")
            data_uri = f"data:{ctype};base64,{b64}"
            body_html = re.sub(
                rf"cid:{re.escape(cid)}",
                lambda _m, uri=data_uri: uri,
                body_html,
                flags=re.IGNORECASE,
            )

    snippet = _make_snippet(body_text, body_html)

    parsed = {
        "message_id": message_id,
        "subject": subject,
        "from_name": from_name or from_addr,
        "from_addr": from_addr,
        "to_addrs": to_addrs,
        "cc_addrs": cc_addrs,
        "date_ts": date_ts,
        "snippet": snippet,
        "body_text": body_text,
        "body_html": body_html,
        "is_read": is_read,
        "is_starred": is_starred,
        "in_reply_to": in_reply_to,
        "references_hdr": references_hdr,
    }
    return parsed, attachments


def _safe_decode(payload: bytes, charset: str) -> str:
    for enc in (charset, "utf-8", "latin-1", "cp1252"):
        try:
            return payload.decode(enc)
        except Exception:
            continue
    return payload.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Sincronização IMAP
# ---------------------------------------------------------------------------

def sync_account(
    account: AccountConfig,
    db: MailDatabase,
    max_per_folder: int = 120,
    target_folder: str | None = None,
    on_progress: Any | None = None,
) -> SyncResult:
    password = get_password(account.id, account.email)
    if not password:
        return SyncResult(account.id, [], "Senha não encontrada no chaveiro. Reconfigure a conta.")

    new_inbox: list[dict[str, Any]] = []
    try:
        with _imap_session(account, password) as imap:
            if on_progress:
                on_progress("listando pastas...")
            # Descobre/atualiza pastas e consulta contagem real (STATUS) de todas as pastas
            folders = discover_folders(imap, account.id)
            db.upsert_folders(account.id, folders)

            for f in folders:
                total, unseen = _fetch_folder_status(imap, f.remote_name)
                if total is not None:
                    db.update_folder_remote_counts(account.id, f.remote_name, total, unseen or 0)

            if target_folder:
                folders_to_sync = [f for f in folders if f.remote_name == target_folder]
            else:
                # Sincroniza pastas principais + pastas customizadas (inbox primeiro)
                priority_roles = {"inbox", "sent", "drafts", "archive", "junk", "trash"}
                primary = [f for f in folders if f.role in priority_roles]
                customs = [f for f in folders if f.role == "custom"][:8]
                folders_to_sync = primary + customs
                folders_to_sync.sort(key=lambda x: 0 if x.role == "inbox" else (1 if x.role in priority_roles else 2))

            for folder in folders_to_sync:
                cap = max_per_folder if folder.role != "custom" else min(max_per_folder, 60)
                if on_progress:
                    on_progress(f"{folder.display_name}...")
                fetched_new = _sync_folder(imap, account, folder, db, cap, on_progress=on_progress)
                if folder.role == "inbox":
                    new_inbox.extend(fetched_new)

        return SyncResult(account.id, new_inbox)
    except (socket.timeout, TimeoutError, imaplib.IMAP4.abort):
        return SyncResult(account.id, [], f"Tempo esgotado ou conexão interrompida ao sincronizar {account.imap_host}.")
    except ssl.SSLError as exc:
        return SyncResult(account.id, [], f"Erro SSL/TLS: {exc}")
    except Exception as exc:
        return SyncResult(account.id, [], str(exc))


def _fetch_folder_status(imap: imaplib.IMAP4, remote_name: str) -> tuple[int | None, int | None]:
    try:
        st, data = imap.status(_quote_mailbox(remote_name), "(MESSAGES UNSEEN)")
        if st != "OK" or not data or not data[0]:
            return None, None
        text = _decode_bytes(data[0])
        m_tot = re.search(r"MESSAGES\s+(\d+)", text, re.IGNORECASE)
        m_unseen = re.search(r"UNSEEN\s+(\d+)", text, re.IGNORECASE)
        total = int(m_tot.group(1)) if m_tot else 0
        unseen = int(m_unseen.group(1)) if m_unseen else 0
        return total, unseen
    except Exception:
        return None, None


def _sync_folder(
    imap: imaplib.IMAP4,
    account: AccountConfig,
    folder: FolderRecord,
    db: MailDatabase,
    max_messages: int,
    on_progress: Any | None = None,
) -> list[dict[str, Any]]:
    status, _ = imap.select(_quote_mailbox(folder.remote_name), readonly=True)
    if status != "OK":
        return []

    # Verifica UIDVALIDITY
    uidvalidity_resp = imap.response("UIDVALIDITY")
    remote_uidval = 0
    if uidvalidity_resp and uidvalidity_resp[1] and uidvalidity_resp[1][0]:
        try:
            remote_uidval = int(_decode_bytes(uidvalidity_resp[1][0]))
        except ValueError:
            remote_uidval = 0

    local_uidval = db.get_folder_uidvalidity(account.id, folder.remote_name)
    had_local_messages = bool(db.get_folder_uids(account.id, folder.remote_name))

    if remote_uidval and local_uidval and remote_uidval != local_uidval:
        db.clear_folder_messages(account.id, folder.remote_name)
        had_local_messages = False
    if remote_uidval:
        db.set_folder_uidvalidity(account.id, folder.remote_name, remote_uidval)

    status, search_data = imap.uid("SEARCH", None, "ALL")
    if status != "OK" or not search_data or not search_data[0]:
        db.clear_folder_messages(account.id, folder.remote_name)
        return []

    all_uids = [int(u) for u in search_data[0].split() if u.isdigit()]
    window_uids = all_uids[-max_messages:] if len(all_uids) > max_messages else all_uids
    window_set = set(window_uids)

    local_map = db.get_folder_uids(account.id, folder.remote_name)
    local_set = set(local_map.keys())

    # Remove mensagens excluídas/movidas no servidor
    removed_uids = list(local_set - window_set)
    if removed_uids:
        db.delete_uids(account.id, folder.remote_name, removed_uids)

    # Atualiza flags das mensagens já conhecidas
    common_uids = sorted(local_set & window_set)
    if common_uids:
        remote_flags = _fetch_flags_batch(imap, common_uids)
        for uid, (is_read, is_starred) in remote_flags.items():
            if local_map.get(uid) != (is_read, is_starred):
                db.update_message_flags_by_uid(account.id, folder.remote_name, uid, is_read, is_starred)

    # Baixa mensagens novas (mais recentes primeiro)
    missing_uids = sorted(window_set - local_set, reverse=True)
    newly_arrived_unread: list[dict[str, Any]] = []

    batch_size = 15
    total_missing = len(missing_uids)
    for i in range(0, total_missing, batch_size):
        batch = missing_uids[i : i + batch_size]
        if on_progress and total_missing > 0:
            done = min(i + len(batch), total_missing)
            on_progress(f"{folder.display_name} ({done}/{total_missing})")
        uid_str = ",".join(str(u) for u in batch)
        st, fetch_data = imap.uid("FETCH", uid_str, "(UID FLAGS BODY.PEEK[])")
        if st != "OK" or not fetch_data:
            continue

        for idx_item, item in enumerate(fetch_data):
            if not isinstance(item, tuple) or len(item) < 2:
                continue
            meta = _decode_bytes(item[0])
            # Alguns servidores IMAP (Dovecot/Exchange) enviam FLAGS após o literal BODY[]
            if idx_item + 1 < len(fetch_data) and isinstance(fetch_data[idx_item + 1], bytes):
                meta += " " + _decode_bytes(fetch_data[idx_item + 1])
            raw_bytes = item[1]
            if not isinstance(raw_bytes, bytes):
                continue

            uid_match = re.search(r"UID\s+(\d+)", meta)
            if not uid_match:
                continue
            uid = int(uid_match.group(1))

            flags_match = re.search(r"FLAGS\s+\(([^)]*)\)", meta)
            flags_str = flags_match.group(1) if flags_match else ""
            is_read = r"\Seen" in flags_str
            is_starred = r"\Flagged" in flags_str

            parsed, attachments = parse_raw_email(raw_bytes, is_read, is_starred)
            msg_db_id = db.upsert_message(account.id, folder.remote_name, uid, parsed, attachments)
            # Cede brevemente o GIL para manter animações da UI suaves durante sync grande
            time.sleep(0.002)

            # Notifica apenas se a pasta já havia sido sincronizada antes (evita spam na 1ª sync)
            if had_local_messages and not is_read:
                newly_arrived_unread.append(
                    {
                        "id": msg_db_id,
                        "account_id": account.id,
                        "from_name": parsed["from_name"],
                        "subject": parsed["subject"],
                        "snippet": parsed["snippet"],
                    }
                )

    return newly_arrived_unread


def _fetch_flags_batch(imap: imaplib.IMAP4, uids: list[int]) -> dict[int, tuple[bool, bool]]:
    result: dict[int, tuple[bool, bool]] = {}
    chunk_size = 100
    for i in range(0, len(uids), chunk_size):
        chunk = uids[i : i + chunk_size]
        uid_str = ",".join(str(u) for u in chunk)
        st, data = imap.uid("FETCH", uid_str, "(UID FLAGS)")
        if st != "OK" or not data:
            continue
        for item in data:
            raw = item[0] if isinstance(item, tuple) else item
            if not isinstance(raw, bytes):
                continue
            text = _decode_bytes(raw)
            uid_m = re.search(r"UID\s+(\d+)", text)
            fl_m = re.search(r"FLAGS\s+\(([^)]*)\)", text)
            if uid_m:
                flags_str = fl_m.group(1) if fl_m else ""
                result[int(uid_m.group(1))] = (
                    r"\Seen" in flags_str,
                    r"\Flagged" in flags_str,
                )
    return result


# ---------------------------------------------------------------------------
# Ações IMAP (marcar lido, estrela, mover, excluir, salvar rascunho)
# ---------------------------------------------------------------------------

def set_remote_flag(
    account: AccountConfig,
    folder: str,
    uid: int,
    flag: str,
    enabled: bool,
) -> None:
    password = get_password(account.id, account.email)
    if not password:
        return
    with _imap_session(account, password) as imap:
        st, _ = imap.select(_quote_mailbox(folder), readonly=False)
        if st == "OK":
            op = "+FLAGS.SILENT" if enabled else "-FLAGS.SILENT"
            imap.uid("STORE", str(uid), op, f"({flag})")


def move_remote_message(
    account: AccountConfig,
    src_folder: str,
    dst_folder: str | None,
    uid: int,
) -> None:
    """Move para dst_folder (ou exclui permanentemente se dst_folder for None ou igual a src)."""
    password = get_password(account.id, account.email)
    if not password:
        return
    with _imap_session(account, password) as imap:
        st, _ = imap.select(_quote_mailbox(src_folder), readonly=False)
        if st != "OK":
            return
        if dst_folder and dst_folder != src_folder:
            st_copy, _ = imap.uid("COPY", str(uid), _quote_mailbox(dst_folder))
            if st_copy == "OK":
                imap.uid("STORE", str(uid), "+FLAGS.SILENT", r"(\Deleted)")
                imap.expunge()
        else:
            imap.uid("STORE", str(uid), "+FLAGS.SILENT", r"(\Deleted)")
            imap.expunge()


def set_remote_flags_batch(
    account: AccountConfig,
    folder_uids: dict[str, list[int]],
    flag: str,
    enabled: bool,
) -> None:
    """Aplica uma flag IMAP em lote reutilizando uma única conexão."""
    password = get_password(account.id, account.email)
    if not password or not folder_uids:
        return
    with _imap_session(account, password) as imap:
        op = "+FLAGS.SILENT" if enabled else "-FLAGS.SILENT"
        for folder, uids in folder_uids.items():
            if not uids:
                continue
            st, _ = imap.select(_quote_mailbox(folder), readonly=False)
            if st == "OK":
                uid_str = ",".join(str(u) for u in uids)
                imap.uid("STORE", uid_str, op, f"({flag})")


def move_remote_messages_batch(
    account: AccountConfig,
    folder_uids: dict[str, list[int]],
    dst_folder: str | None,
) -> None:
    """Move ou exclui várias mensagens em lote reutilizando uma única conexão."""
    password = get_password(account.id, account.email)
    if not password or not folder_uids:
        return
    with _imap_session(account, password) as imap:
        for src_folder, uids in folder_uids.items():
            if not uids:
                continue
            st, _ = imap.select(_quote_mailbox(src_folder), readonly=False)
            if st != "OK":
                continue
            uid_str = ",".join(str(u) for u in uids)
            if dst_folder and dst_folder != src_folder:
                st_copy, _ = imap.uid("COPY", uid_str, _quote_mailbox(dst_folder))
                if st_copy == "OK":
                    imap.uid("STORE", uid_str, "+FLAGS.SILENT", r"(\Deleted)")
                    imap.expunge()
            else:
                imap.uid("STORE", uid_str, "+FLAGS.SILENT", r"(\Deleted)")
                imap.expunge()


# ---------------------------------------------------------------------------
# Envio SMTP e salvamento em Enviados / Rascunhos
# ---------------------------------------------------------------------------

_DATA_IMG_RE = re.compile(
    r'src=["\']data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)["\']',
    re.IGNORECASE,
)


def _html_to_plain(html_body: str) -> str:
    try:
        soup = BeautifulSoup(html_body, "html.parser")
        for br in soup.find_all("br"):
            br.replace_with("\n")
        for block in soup.find_all(["p", "div", "li", "h1", "h2", "h3", "blockquote"]):
            block.append("\n")
        return re.sub(r"\n{3,}", "\n\n", soup.get_text()).strip()
    except Exception:
        return re.sub(r"<[^>]+>", "", html_body).strip()


def _validate_header_no_crlf(value: str, field_name: str) -> str:
    """Rejeita Email Header Injection (CR/LF/NUL e quebras Unicode NEL/LS/PS) em qualquer cabeçalho de saída."""
    val = value or ""
    if _FORBIDDEN_HEADER_CHARS_RE.search(val):
        raise ValueError(f"Email Header Injection bloqueado: caracteres de quebra de linha/controle não são permitidos em '{field_name}'.")
    return val.strip()


def _extract_valid_envelope_addresses(raw_list: list[str]) -> list[str]:
    cleaned_inputs = [_validate_header_no_crlf(v, "destinatário") for v in raw_list if v and v.strip()]
    parsed = email.utils.getaddresses(cleaned_inputs)
    addrs: list[str] = []
    for _name, addr in parsed:
        addr = addr.strip()
        if not addr or _FORBIDDEN_HEADER_CHARS_RE.search(addr) or not _STRICT_EMAIL_RE.match(addr):
            raise ValueError(f"Endereço de e-mail inválido: {addr or '(vazio)'}")
        addrs.append(addr)
    return list(dict.fromkeys(addrs))


def build_email_message(
    account: AccountConfig,
    to_list: list[str],
    subject: str,
    body_text: str,
    cc_list: list[str] | None = None,
    bcc_list: list[str] | None = None,
    attachments: list[Path] | None = None,
    in_reply_to: str = "",
    references: str = "",
    body_html: str = "",
) -> EmailMessage:
    msg = EmailMessage()
    clean_name = _validate_header_no_crlf(account.name, "From")
    clean_email = _validate_header_no_crlf(account.email, "From")
    if not _STRICT_EMAIL_RE.match(clean_email):
        raise ValueError(f"Endereço de remetente inválido: {clean_email!r}")

    # Valida sintaxe de todos os destinatários informados (mesmo em rascunhos, quando presentes)
    for field_lbl, raw_addrs in (("To", to_list), ("Cc", cc_list or []), ("Bcc", bcc_list or [])):
        non_empty = [_validate_header_no_crlf(a, field_lbl) for a in raw_addrs if a and a.strip()]
        if non_empty:
            _extract_valid_envelope_addresses(non_empty)

    sender = email.utils.formataddr((clean_name, clean_email)) if clean_name else clean_email
    msg["From"] = sender
    msg["To"] = ", ".join(_validate_header_no_crlf(a, "To") for a in to_list if a.strip())
    if cc_list:
        msg["Cc"] = ", ".join(_validate_header_no_crlf(a, "Cc") for a in cc_list if a.strip())
    if bcc_list:
        msg["Bcc"] = ", ".join(_validate_header_no_crlf(a, "Bcc") for a in bcc_list if a.strip())
    msg["Subject"] = _validate_header_no_crlf(subject, "Subject")
    msg["Date"] = email.utils.formatdate(localtime=True)
    domain = clean_email.split("@")[-1] if "@" in clean_email else "noctalia.local"
    msg["Message-ID"] = email.utils.make_msgid(domain=domain)

    if in_reply_to:
        msg["In-Reply-To"] = _validate_header_no_crlf(in_reply_to, "In-Reply-To")
    if references:
        msg["References"] = _validate_header_no_crlf(references, "References")

    plain_final = body_text.strip() if body_text.strip() else (_html_to_plain(body_html) if body_html else "")
    msg.set_content(plain_final, subtype="plain", charset="utf-8")

    if body_html.strip():
        # Converte imagens inline data:URI para cid: MIME related parts
        inline_images: list[tuple[str, str, str, bytes]] = []

        def _replace_data_img(match: re.Match[str]) -> str:
            ctype = match.group(1).lower()
            b64_data = re.sub(r"\s+", "", match.group(2))
            try:
                raw = base64.b64decode(b64_data)
            except Exception:
                return match.group(0)
            cid = email.utils.make_msgid(domain=domain).strip("<>")
            maintype, subtype = ctype.split("/", 1)
            inline_images.append((cid, maintype, subtype, raw))
            return f'src="cid:{cid}"'

        processed_html = _DATA_IMG_RE.sub(_replace_data_img, body_html)
        # Sanitiza HTML de saída antes de enviar (remove <script>, on*, javascript:)
        out_soup = BeautifulSoup(processed_html, "html.parser")
        for bad in out_soup(["script", "iframe", "object", "embed", "form", "meta", "base", "link"]):
            bad.decompose()
        for tag in out_soup.find_all(True):
            for attr_name in list(tag.attrs.keys()):
                low_attr = attr_name.lower()
                if low_attr.startswith("on"):
                    del tag.attrs[attr_name]
                elif low_attr in ("href", "src", "xlink:href", "action", "formaction"):
                    hv = str(tag.attrs.get(attr_name, "")).strip().lower()
                    if hv.startswith(("javascript:", "vbscript:", "file:")):
                        del tag.attrs[attr_name]
        processed_html = str(out_soup)
        wrapped_html = (
            "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
            "<style>body{font-family:system-ui,-apple-system,sans-serif;font-size:14px;line-height:1.6;}"
            "blockquote{margin:8px 0;padding-left:12px;border-left:3px solid #999;color:#555;}"
            "pre,code{font-family:monospace;background:#f2f2f5;padding:2px 5px;border-radius:4px;}"
            "img{max-width:100%;height:auto;}</style></head>"
            f"<body>{processed_html}</body></html>"
        )
        msg.add_alternative(wrapped_html, subtype="html", charset="utf-8")
        if inline_images:
            html_part = msg.get_payload()[-1]
            for cid, maintype, subtype, raw in inline_images:
                html_part.add_related(
                    raw,
                    maintype=maintype,
                    subtype=subtype,
                    cid=f"<{cid}>",
                )

    for path in attachments or []:
        if not path.is_file():
            continue
        file_size = path.stat().st_size
        if file_size > MAX_OUTGOING_ATTACHMENT_BYTES:
            raise ValueError(
                f"Anexo '{path.name}' excede o limite de {MAX_OUTGOING_ATTACHMENT_BYTES // (1024 * 1024)} MB."
            )
        mime_type, _ = mimetypes.guess_type(str(path))
        if mime_type and "/" in mime_type:
            maintype, subtype = mime_type.split("/", 1)
        else:
            maintype, subtype = "application", "octet-stream"
        raw_clean_name = _validate_header_no_crlf(path.name, "anexo")
        safe_att_name = sanitize_attachment_display_name(raw_clean_name)
        msg.add_attachment(
            path.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=safe_att_name,
        )

    return msg


def send_email(
    account: AccountConfig,
    db: MailDatabase,
    to_addrs: list[str],
    subject: str,
    body_text: str,
    cc_addrs: list[str] | None = None,
    bcc_addrs: list[str] | None = None,
    attachments: list[Path] | None = None,
    in_reply_to: str = "",
    references: str = "",
    body_html: str = "",
) -> None:
    password = get_password(account.id, account.email)
    if not password:
        raise RuntimeError("Senha da conta não encontrada.")

    msg = build_email_message(
        account=account,
        to_list=to_addrs,
        subject=subject,
        body_text=body_text,
        cc_list=cc_addrs,
        bcc_list=bcc_addrs,
        attachments=attachments,
        in_reply_to=in_reply_to,
        references=references,
        body_html=body_html,
    )

    all_recipients = _extract_valid_envelope_addresses(
        list(to_addrs) + list(cc_addrs or []) + list(bcc_addrs or [])
    )
    if not all_recipients:
        raise ValueError("Informe ao menos um destinatário válido.")

    try:
        with _smtp_session(account, password) as smtp:
            # Remove Bcc do cabeçalho antes de enviar
            send_bytes = _bytes_without_bcc(msg)
            smtp.sendmail(_validate_header_no_crlf(account.email, "From"), all_recipients, send_bytes)
    except (socket.timeout, TimeoutError, smtplib.SMTPServerDisconnected) as exc:
        raise RuntimeError(
            f"Tempo esgotado ou conexão interrompida ({SMTP_TIMEOUT}s) ao enviar via {account.smtp_host}."
        ) from exc
    except ssl.SSLError as exc:
        raise RuntimeError(f"Erro SSL/TLS ao enviar via {account.smtp_host}: {exc}") from exc

    # Salva cópia na pasta Enviados caso o servidor não salve automaticamente
    if not account.auto_saves_sent:
        sent_folder = db.get_folder_by_role(account.id, "sent")
        if sent_folder:
            try:
                _append_to_folder(account, password, sent_folder.remote_name, msg.as_bytes(), r"(\Seen)")
            except Exception:
                pass


def save_draft(
    account: AccountConfig,
    db: MailDatabase,
    to_addrs: list[str],
    subject: str,
    body_text: str,
    cc_addrs: list[str] | None = None,
    bcc_addrs: list[str] | None = None,
    attachments: list[Path] | None = None,
    body_html: str = "",
) -> None:
    password = get_password(account.id, account.email)
    if not password:
        raise RuntimeError("Senha da conta não encontrada.")
    drafts = db.get_folder_by_role(account.id, "drafts")
    if not drafts:
        raise RuntimeError("Pasta de Rascunhos não encontrada na conta.")
    msg = build_email_message(
        account=account,
        to_list=to_addrs,
        subject=subject,
        body_text=body_text,
        cc_list=cc_addrs,
        bcc_list=bcc_addrs,
        attachments=attachments,
        body_html=body_html,
    )
    _append_to_folder(account, password, drafts.remote_name, msg.as_bytes(), r"(\Draft \Seen)")


def _append_to_folder(
    account: AccountConfig, password: str, folder_name: str, raw_msg: bytes, flags: str
) -> None:
    with _imap_session(account, password) as imap:
        st, resp = imap.append(
            _quote_mailbox(folder_name),
            flags,
            imaplib.Time2Internaldate(time.time()),
            raw_msg,
        )
        if st != "OK":
            detail = _decode_bytes(resp[0]) if resp and resp[0] else st
            raise RuntimeError(f"Servidor IMAP recusou gravação na pasta '{folder_name}': {detail}")


def _bytes_without_bcc(msg: EmailMessage) -> bytes:
    if "Bcc" not in msg:
        return msg.as_bytes()
    bcc_val = msg["Bcc"]
    del msg["Bcc"]
    try:
        return msg.as_bytes()
    finally:
        msg["Bcc"] = bcc_val
