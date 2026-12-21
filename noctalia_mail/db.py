"""Cache local SQLite para inicialização instantânea, busca rápida e leitura offline."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import DATA_DIR, ensure_dirs

DB_PATH = DATA_DIR / "mail.db"

_SUBJ_PREFIX_RE = re.compile(r"^\s*((re|fwd?|enc|res|aw|sv)\s*:\s*)+", re.IGNORECASE)


def normalize_subject(subject: str) -> str:
    cleaned = _SUBJ_PREFIX_RE.sub("", subject or "").strip()
    return re.sub(r"\s+", " ", cleaned).lower()


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass
class ThreadSummary:
    thread_key: str
    latest: "MessageRecord"
    message_ids: list[int]
    count: int
    unread_count: int
    any_starred: bool
    any_attachments: bool
    participants: str


@dataclass
class FolderRecord:
    account_id: str
    remote_name: str
    role: str  # inbox | sent | drafts | archive | junk | trash | custom
    display_name: str
    uidvalidity: int = 0
    unread_count: int = 0
    total_count: int = 0
    remote_unread: int = 0
    remote_total: int = 0


@dataclass
class AttachmentRecord:
    id: int
    message_db_id: int
    filename: str
    content_type: str
    size: int
    content_id: str = ""
    data: bytes = b""


@dataclass
class MessageRecord:
    id: int
    account_id: str
    folder: str
    uid: int
    message_id: str
    subject: str
    from_name: str
    from_addr: str
    to_addrs: str
    cc_addrs: str
    date_ts: int
    snippet: str
    body_text: str
    body_html: str
    is_read: bool
    is_starred: bool
    has_attachments: bool
    in_reply_to: str = ""
    references_hdr: str = ""
    attachments: list[AttachmentRecord] = field(default_factory=list)


class MailDatabase:
    def __init__(self, path: Path = DB_PATH) -> None:
        ensure_dirs()
        self.path = path
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS folders (
                    account_id TEXT NOT NULL,
                    remote_name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    uidvalidity INTEGER DEFAULT 0,
                    remote_unread INTEGER DEFAULT 0,
                    remote_total INTEGER DEFAULT 0,
                    PRIMARY KEY (account_id, remote_name)
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    folder TEXT NOT NULL,
                    uid INTEGER NOT NULL,
                    message_id TEXT DEFAULT '',
                    subject TEXT DEFAULT '',
                    from_name TEXT DEFAULT '',
                    from_addr TEXT DEFAULT '',
                    to_addrs TEXT DEFAULT '',
                    cc_addrs TEXT DEFAULT '',
                    date_ts INTEGER DEFAULT 0,
                    snippet TEXT DEFAULT '',
                    body_text TEXT DEFAULT '',
                    body_html TEXT DEFAULT '',
                    is_read INTEGER DEFAULT 0,
                    is_starred INTEGER DEFAULT 0,
                    has_attachments INTEGER DEFAULT 0,
                    in_reply_to TEXT DEFAULT '',
                    references_hdr TEXT DEFAULT '',
                    UNIQUE (account_id, folder, uid)
                );

                CREATE INDEX IF NOT EXISTS idx_messages_folder_date
                    ON messages (account_id, folder, date_ts DESC);

                CREATE INDEX IF NOT EXISTS idx_messages_unread
                    ON messages (account_id, folder, is_read);

                CREATE INDEX IF NOT EXISTS idx_messages_starred
                    ON messages (account_id, is_starred, date_ts DESC);

                CREATE TABLE IF NOT EXISTS attachments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_db_id INTEGER NOT NULL,
                    filename TEXT NOT NULL,
                    content_type TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    content_id TEXT DEFAULT '',
                    data BLOB NOT NULL,
                    FOREIGN KEY (message_db_id) REFERENCES messages(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_attachments_msg
                    ON attachments (message_db_id);
                """
            )
            # Migração suave para bancos já existentes
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(folders)").fetchall()}
            if "remote_unread" not in cols:
                self._conn.execute("ALTER TABLE folders ADD COLUMN remote_unread INTEGER DEFAULT 0")
            if "remote_total" not in cols:
                self._conn.execute("ALTER TABLE folders ADD COLUMN remote_total INTEGER DEFAULT 0")

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    @property
    def is_closed(self) -> bool:
        return self._closed

    # ------------------------------------------------------------------
    # Folders
    # ------------------------------------------------------------------
    def upsert_folders(self, account_id: str, folders: list[FolderRecord]) -> None:
        with self._lock:
            if self._closed:
                return
            with self._conn:
                existing_names = {
                    row["remote_name"]
                    for row in self._conn.execute(
                        "SELECT remote_name FROM folders WHERE account_id = ?", (account_id,)
                    )
                }
                new_names = {f.remote_name for f in folders}
                for f in folders:
                    self._conn.execute(
                        """
                        INSERT INTO folders (account_id, remote_name, role, display_name, uidvalidity, remote_unread, remote_total)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(account_id, remote_name) DO UPDATE SET
                            role = excluded.role,
                            display_name = excluded.display_name
                        """,
                        (account_id, f.remote_name, f.role, f.display_name, f.uidvalidity, f.remote_unread, f.remote_total),
                    )
                removed = existing_names - new_names
                for remote_name in removed:
                    self._conn.execute(
                        "DELETE FROM messages WHERE account_id = ? AND folder = ?",
                        (account_id, remote_name),
                    )
                    self._conn.execute(
                        "DELETE FROM folders WHERE account_id = ? AND remote_name = ?",
                        (account_id, remote_name),
                    )

    def update_folder_remote_counts(
        self, account_id: str, remote_name: str, total: int, unread: int
    ) -> None:
        with self._lock:
            if self._closed:
                return
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE folders SET remote_total = ?, remote_unread = ?
                    WHERE account_id = ? AND remote_name = ?
                    """,
                    (max(0, int(total)), max(0, int(unread)), account_id, remote_name),
                )

    def adjust_folder_counts(
        self,
        account_id: str,
        remote_name: str,
        total_delta: int = 0,
        unread_delta: int = 0,
    ) -> None:
        """Ajusta contadores remotos em cache imediatamente após ações locais."""
        with self._lock:
            if self._closed:
                return
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE folders
                    SET remote_total = MAX(0, COALESCE(remote_total, 0) + ?),
                        remote_unread = MAX(0, COALESCE(remote_unread, 0) + ?)
                    WHERE account_id = ? AND remote_name = ?
                    """,
                    (int(total_delta), int(unread_delta), account_id, remote_name),
                )

    def get_folders(self, account_id: str) -> list[FolderRecord]:
        with self._lock:
            if self._closed:
                return []
            rows = self._conn.execute(
                """
                SELECT f.account_id, f.remote_name, f.role, f.display_name, f.uidvalidity,
                       COALESCE(f.remote_unread, 0) AS remote_unread,
                       COALESCE(f.remote_total, 0) AS remote_total,
                       COALESCE(SUM(CASE WHEN m.is_read = 0 THEN 1 ELSE 0 END), 0) AS unread_count,
                       COUNT(m.id) AS total_count
                FROM folders f
                LEFT JOIN messages m
                  ON m.account_id = f.account_id AND m.folder = f.remote_name
                WHERE f.account_id = ?
                GROUP BY f.account_id, f.remote_name
                """,
                (account_id,),
            ).fetchall()
            role_order = {
                "inbox": 0,
                "sent": 1,
                "drafts": 2,
                "archive": 3,
                "junk": 4,
                "trash": 5,
                "custom": 6,
            }
            result = [
                FolderRecord(
                    account_id=r["account_id"],
                    remote_name=r["remote_name"],
                    role=r["role"],
                    display_name=r["display_name"],
                    uidvalidity=r["uidvalidity"],
                    unread_count=r["unread_count"],
                    total_count=r["total_count"],
                    remote_unread=r["remote_unread"],
                    remote_total=r["remote_total"],
                )
                for r in rows
            ]
            result.sort(key=lambda x: (role_order.get(x.role, 9), x.display_name.lower()))
            return result

    def get_folder_by_role(self, account_id: str, role: str) -> FolderRecord | None:
        for f in self.get_folders(account_id):
            if f.role == role:
                return f
        return None

    def get_folder_uidvalidity(self, account_id: str, folder: str) -> int:
        with self._lock:
            if self._closed:
                return 0
            row = self._conn.execute(
                "SELECT uidvalidity FROM folders WHERE account_id = ? AND remote_name = ?",
                (account_id, folder),
            ).fetchone()
            return int(row["uidvalidity"]) if row else 0

    def set_folder_uidvalidity(self, account_id: str, folder: str, uidvalidity: int) -> None:
        with self._lock:
            if self._closed:
                return
            with self._conn:
                self._conn.execute(
                    "UPDATE folders SET uidvalidity = ? WHERE account_id = ? AND remote_name = ?",
                    (uidvalidity, account_id, folder),
                )

    def clear_folder_messages(self, account_id: str, folder: str) -> None:
        with self._lock:
            if self._closed:
                return
            with self._conn:
                self._conn.execute(
                    "DELETE FROM messages WHERE account_id = ? AND folder = ?",
                    (account_id, folder),
                )

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------
    def get_folder_uids(self, account_id: str, folder: str) -> dict[int, tuple[bool, bool]]:
        """Retorna {uid: (is_read, is_starred)} para sincronização incremental."""
        with self._lock:
            if self._closed:
                return {}
            rows = self._conn.execute(
                "SELECT uid, is_read, is_starred FROM messages WHERE account_id = ? AND folder = ?",
                (account_id, folder),
            ).fetchall()
            return {int(r["uid"]): (bool(r["is_read"]), bool(r["is_starred"])) for r in rows}

    def upsert_message(
        self,
        account_id: str,
        folder: str,
        uid: int,
        data: dict[str, Any],
        attachments: list[dict[str, Any]],
    ) -> int:
        with self._lock:
            if self._closed:
                return 0
            with self._conn:
                cur = self._conn.execute(
                    """
                    INSERT INTO messages (
                        account_id, folder, uid, message_id, subject,
                        from_name, from_addr, to_addrs, cc_addrs, date_ts,
                        snippet, body_text, body_html, is_read, is_starred,
                        has_attachments, in_reply_to, references_hdr
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, folder, uid) DO UPDATE SET
                        subject = excluded.subject,
                        is_read = excluded.is_read,
                        is_starred = excluded.is_starred,
                        snippet = excluded.snippet,
                        body_text = excluded.body_text,
                        body_html = excluded.body_html,
                        has_attachments = excluded.has_attachments
                    """,
                    (
                        account_id,
                        folder,
                        uid,
                        data.get("message_id", ""),
                        data.get("subject", ""),
                        data.get("from_name", ""),
                        data.get("from_addr", ""),
                        data.get("to_addrs", ""),
                        data.get("cc_addrs", ""),
                        int(data.get("date_ts", 0)),
                        data.get("snippet", ""),
                        data.get("body_text", ""),
                        data.get("body_html", ""),
                        1 if data.get("is_read") else 0,
                        1 if data.get("is_starred") else 0,
                        1 if attachments else 0,
                        data.get("in_reply_to", ""),
                        data.get("references_hdr", ""),
                    ),
                )
                row = self._conn.execute(
                    "SELECT id FROM messages WHERE account_id = ? AND folder = ? AND uid = ?",
                    (account_id, folder, uid),
                ).fetchone()
                msg_id = int(row["id"]) if row else int(cur.lastrowid)

                if attachments:
                    self._conn.execute("DELETE FROM attachments WHERE message_db_id = ?", (msg_id,))
                    for att in attachments:
                        self._conn.execute(
                            """
                            INSERT INTO attachments (message_db_id, filename, content_type, size, content_id, data)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (
                                msg_id,
                                att["filename"],
                                att["content_type"],
                                len(att["data"]),
                                att.get("content_id", ""),
                                att["data"],
                            ),
                        )
                return msg_id

    def update_message_flags_by_uid(
        self, account_id: str, folder: str, uid: int, is_read: bool, is_starred: bool
    ) -> None:
        with self._lock:
            if self._closed:
                return
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE messages SET is_read = ?, is_starred = ?
                    WHERE account_id = ? AND folder = ? AND uid = ?
                    """,
                    (1 if is_read else 0, 1 if is_starred else 0, account_id, folder, uid),
                )

    def update_message_flags_by_id(
        self, msg_id: int, is_read: bool | None = None, is_starred: bool | None = None
    ) -> None:
        with self._lock:
            if self._closed:
                return
            with self._conn:
                if is_read is not None:
                    row = self._conn.execute(
                        "SELECT account_id, folder, is_read FROM messages WHERE id = ?",
                        (msg_id,),
                    ).fetchone()
                    if row and bool(row["is_read"]) != bool(is_read):
                        delta = -1 if is_read else 1
                        self._conn.execute(
                            "UPDATE messages SET is_read = ? WHERE id = ?",
                            (1 if is_read else 0, msg_id),
                        )
                        self._conn.execute(
                            """
                            UPDATE folders
                            SET remote_unread = MAX(0, COALESCE(remote_unread, 0) + ?)
                            WHERE account_id = ? AND remote_name = ?
                            """,
                            (delta, row["account_id"], row["folder"]),
                        )
                if is_starred is not None:
                    self._conn.execute(
                        "UPDATE messages SET is_starred = ? WHERE id = ?",
                        (1 if is_starred else 0, msg_id),
                    )

    def delete_uids(self, account_id: str, folder: str, uids: list[int]) -> None:
        if not uids:
            return
        with self._lock:
            if self._closed:
                return
            with self._conn:
                # Divide em blocos para não exceder limite de variáveis SQLite
                for i in range(0, len(uids), 400):
                    chunk = uids[i : i + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    self._conn.execute(
                        f"DELETE FROM messages WHERE account_id = ? AND folder = ? AND uid IN ({placeholders})",
                        [account_id, folder, *chunk],
                    )

    def delete_message_by_id(self, msg_id: int) -> None:
        with self._lock:
            if self._closed:
                return
            with self._conn:
                row = self._conn.execute(
                    "SELECT account_id, folder, is_read FROM messages WHERE id = ?",
                    (msg_id,),
                ).fetchone()
                self._conn.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
                if row:
                    unread_delta = -1 if not bool(row["is_read"]) else 0
                    self._conn.execute(
                        """
                        UPDATE folders
                        SET remote_total = MAX(0, COALESCE(remote_total, 0) - 1),
                            remote_unread = MAX(0, COALESCE(remote_unread, 0) + ?)
                        WHERE account_id = ? AND remote_name = ?
                        """,
                        (unread_delta, row["account_id"], row["folder"]),
                    )

    def delete_account_data(self, account_id: str) -> None:
        with self._lock:
            if self._closed:
                return
            with self._conn:
                self._conn.execute("DELETE FROM messages WHERE account_id = ?", (account_id,))
                self._conn.execute("DELETE FROM folders WHERE account_id = ?", (account_id,))

    def list_messages(
        self,
        account_id: str,
        folder: str | None = None,
        starred_only: bool = False,
        unread_only: bool = False,
        search: str = "",
        limit: int = 200,
    ) -> list[MessageRecord]:
        clauses = ["account_id = ?"]
        params: list[Any] = [account_id]

        if starred_only:
            clauses.append("is_starred = 1")
        elif folder:
            clauses.append("folder = ?")
            params.append(folder)

        if unread_only:
            clauses.append("is_read = 0")

        if search.strip():
            # Suporte a operadores estilo Omamail: from:, subject:, has:attachment, is:unread, is:starred
            tokens = search.strip().split()
            free_terms: list[str] = []
            for tok in tokens:
                low = tok.lower()
                if low.startswith("from:") and len(tok) > 5:
                    val = f"%{_escape_like(tok[5:])}%"
                    clauses.append("(from_name LIKE ? ESCAPE '\\' OR from_addr LIKE ? ESCAPE '\\')")
                    params.extend([val, val])
                elif low.startswith("to:") and len(tok) > 3:
                    val = f"%{_escape_like(tok[3:])}%"
                    clauses.append("to_addrs LIKE ? ESCAPE '\\'")
                    params.append(val)
                elif low.startswith("subject:") and len(tok) > 8:
                    val = f"%{_escape_like(tok[8:])}%"
                    clauses.append("subject LIKE ? ESCAPE '\\'")
                    params.append(val)
                elif low in ("has:attachment", "has:attachments", "tem:anexo"):
                    clauses.append("has_attachments = 1")
                elif low in ("is:unread", "nao:lido"):
                    clauses.append("is_read = 0")
                elif low in ("is:read", "lido"):
                    clauses.append("is_read = 1")
                elif low in ("is:starred", "estrela"):
                    clauses.append("is_starred = 1")
                else:
                    free_terms.append(tok)

            if free_terms:
                q = f"%{_escape_like(' '.join(free_terms))}%"
                clauses.append(
                    "(subject LIKE ? ESCAPE '\\' OR from_name LIKE ? ESCAPE '\\' OR from_addr LIKE ? ESCAPE '\\' OR to_addrs LIKE ? ESCAPE '\\' OR snippet LIKE ? ESCAPE '\\' OR body_text LIKE ? ESCAPE '\\')"
                )
                params.extend([q, q, q, q, q, q])

        where = " AND ".join(clauses)
        params.append(limit)

        with self._lock:
            if self._closed:
                return []
            rows = self._conn.execute(
                f"""
                SELECT id, account_id, folder, uid, message_id, subject,
                       from_name, from_addr, to_addrs, cc_addrs, date_ts,
                       snippet, '' AS body_text, '' AS body_html,
                       is_read, is_starred, has_attachments, in_reply_to, references_hdr
                FROM messages
                WHERE {where}
                ORDER BY date_ts DESC, uid DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [self._row_to_message(r) for r in rows]

    def list_threads(
        self,
        account_id: str,
        folder: str | None = None,
        starred_only: bool = False,
        unread_only: bool = False,
        search: str = "",
        limit: int = 300,
    ) -> list[ThreadSummary]:
        """Agrupa mensagens em conversas usando References / In-Reply-To e assunto normalizado."""
        msgs = self.list_messages(
            account_id=account_id,
            folder=folder,
            starred_only=starred_only,
            unread_only=unread_only,
            search=search,
            limit=limit,
        )
        if not msgs:
            return []

        # Union-Find por Message-ID / References / In-Reply-To e fallback por assunto normalizado
        parent: dict[int, int] = {m.id: m.id for m in msgs}

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        msgid_owner: dict[str, int] = {}
        subj_owner: dict[str, int] = {}

        for m in msgs:
            tokens: list[str] = []
            if m.message_id:
                tokens.append(m.message_id.strip().lower())
            if m.in_reply_to:
                tokens.extend(re.findall(r"<[^>]+>", m.in_reply_to.lower()) or [m.in_reply_to.strip().lower()])
            if m.references_hdr:
                tokens.extend(re.findall(r"<[^>]+>", m.references_hdr.lower()))

            for tok in tokens:
                if not tok:
                    continue
                if tok in msgid_owner:
                    union(m.id, msgid_owner[tok])
                else:
                    msgid_owner[tok] = m.id

            norm_subj = normalize_subject(m.subject)
            if norm_subj and norm_subj != "(sem assunto)":
                if norm_subj in subj_owner:
                    union(m.id, subj_owner[norm_subj])
                else:
                    subj_owner[norm_subj] = m.id

        groups: dict[int, list[MessageRecord]] = {}
        for m in msgs:
            root = find(m.id)
            groups.setdefault(root, []).append(m)

        threads: list[ThreadSummary] = []
        for root_id, items in groups.items():
            # Ordena cronologicamente (mais antigo -> mais recente)
            items.sort(key=lambda x: (x.date_ts, x.uid))
            latest = items[-1]
            # Lista nomes distintos dos participantes (mais recentes primeiro, máx 3)
            seen_names: list[str] = []
            for item in reversed(items):
                nm = (item.from_name or item.from_addr or "Desconhecido").strip()
                first_name = nm.split()[0] if len(items) > 1 and " " in nm else nm
                if first_name and first_name not in seen_names:
                    seen_names.append(first_name)
                if len(seen_names) >= 3:
                    break
            participants = ", ".join(reversed(seen_names))
            threads.append(
                ThreadSummary(
                    thread_key=f"thread-{root_id}",
                    latest=latest,
                    message_ids=[i.id for i in items],
                    count=len(items),
                    unread_count=sum(1 for i in items if not i.is_read),
                    any_starred=any(i.is_starred for i in items),
                    any_attachments=any(i.has_attachments for i in items),
                    participants=participants,
                )
            )

        threads.sort(key=lambda t: (t.latest.date_ts, t.latest.uid), reverse=True)
        return threads

    def get_messages_by_ids(self, msg_ids: list[int]) -> list[MessageRecord]:
        result: list[MessageRecord] = []
        for mid in msg_ids:
            m = self.get_message(mid)
            if m is not None:
                result.append(m)
        result.sort(key=lambda x: (x.date_ts, x.uid))
        return result

    def get_message(self, msg_id: int) -> MessageRecord | None:
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
            if not row:
                return None
            msg = self._row_to_message(row)
            # Carrega apenas metadados dos anexos (BLOB sob demanda via get_attachment_data)
            att_rows = self._conn.execute(
                "SELECT id, message_db_id, filename, content_type, size, content_id FROM attachments WHERE message_db_id = ?",
                (msg_id,),
            ).fetchall()
            msg.attachments = [
                AttachmentRecord(
                    id=int(a["id"]),
                    message_db_id=int(a["message_db_id"]),
                    filename=a["filename"],
                    content_type=a["content_type"],
                    size=int(a["size"]),
                    content_id=a["content_id"] or "",
                    data=b"",
                )
                for a in att_rows
            ]
            return msg

    def get_attachment_data(self, att_id: int) -> bytes:
        with self._lock:
            if self._closed:
                return b""
            row = self._conn.execute(
                "SELECT data FROM attachments WHERE id = ?", (att_id,)
            ).fetchone()
            return bytes(row["data"]) if row and row["data"] is not None else b""

    def get_total_unread_inbox(self) -> int:
        with self._lock:
            if self._closed:
                return 0
            rows = self._conn.execute(
                """
                SELECT COALESCE(f.remote_unread, 0) AS remote_unread,
                       COALESCE(SUM(CASE WHEN m.is_read = 0 THEN 1 ELSE 0 END), 0) AS local_unread
                FROM folders f
                LEFT JOIN messages m
                  ON m.account_id = f.account_id AND m.folder = f.remote_name
                WHERE f.role = 'inbox'
                GROUP BY f.account_id, f.remote_name
                """
            ).fetchall()
            return sum(max(int(r["remote_unread"]), int(r["local_unread"])) for r in rows)

    def get_starred_count(self, account_id: str) -> int:
        with self._lock:
            if self._closed:
                return 0
            row = self._conn.execute(
                "SELECT COUNT(id) AS cnt FROM messages WHERE account_id = ? AND is_starred = 1",
                (account_id,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    @staticmethod
    def _row_to_message(r: sqlite3.Row) -> MessageRecord:
        return MessageRecord(
            id=int(r["id"]),
            account_id=r["account_id"],
            folder=r["folder"],
            uid=int(r["uid"]),
            message_id=r["message_id"] or "",
            subject=r["subject"] or "(Sem assunto)",
            from_name=r["from_name"] or "",
            from_addr=r["from_addr"] or "",
            to_addrs=r["to_addrs"] or "",
            cc_addrs=r["cc_addrs"] or "",
            date_ts=int(r["date_ts"] or 0),
            snippet=r["snippet"] or "",
            body_text=r["body_text"] or "",
            body_html=r["body_html"] or "",
            is_read=bool(r["is_read"]),
            is_starred=bool(r["is_starred"]),
            has_attachments=bool(r["has_attachments"]),
            in_reply_to=r["in_reply_to"] or "",
            references_hdr=r["references_hdr"] or "",
        )
