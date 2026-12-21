"""Configurações, contas, presets de provedores e armazenamento seguro via libsecret."""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import gi

gi.require_version("Secret", "1")
from gi.repository import Secret

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "noctalia-mail"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "noctalia-mail"
CONFIG_FILE = CONFIG_DIR / "config.json"
LEGACY_FALLBACK_SECRETS_FILE = CONFIG_DIR / ".secrets.json"

_SETTINGS_LOCK = threading.RLock()
# Cache apenas em memória volátil (RAM) caso o chaveiro da sessão não esteja acessível; nunca persiste senha em texto/base64 no disco
_VOLATILE_PASSWORDS: dict[str, str] = {}

SECRET_SCHEMA = Secret.Schema.new(
    "dev.noctalia.Mail.Account",
    Secret.SchemaFlags.NONE,
    {
        "account_id": Secret.SchemaAttributeType.STRING,
        "email": Secret.SchemaAttributeType.STRING,
    },
)

PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "gmail": {
        "label": "Gmail / Google Workspace",
        "domains": ["gmail.com", "googlemail.com"],
        "imap_host": "imap.gmail.com",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 465,
        "smtp_security": "ssl",
        "auto_saves_sent": True,
        "hint": "Use uma Senha de App do Google (Conta Google → Segurança → Verificação em duas etapas → Senhas de app).",
    },
    "outlook": {
        "label": "Outlook / Hotmail / Live",
        "domains": ["outlook.com", "hotmail.com", "live.com", "msn.com", "outlook.com.br", "hotmail.com.br"],
        "imap_host": "outlook.office365.com",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "smtp-mail.outlook.com",
        "smtp_port": 587,
        "smtp_security": "starttls",
        "auto_saves_sent": True,
        "hint": "Requer IMAP habilitado nas configurações do Outlook (pode exigir senha de app).",
    },
    "icloud": {
        "label": "iCloud Mail",
        "domains": ["icloud.com", "me.com", "mac.com"],
        "imap_host": "imap.mail.me.com",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "smtp.mail.me.com",
        "smtp_port": 587,
        "smtp_security": "starttls",
        "auto_saves_sent": False,
        "hint": "Gere uma senha específica de app em appleid.apple.com.",
    },
    "yahoo": {
        "label": "Yahoo Mail",
        "domains": ["yahoo.com", "yahoo.com.br", "ymail.com"],
        "imap_host": "imap.mail.yahoo.com",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "smtp.mail.yahoo.com",
        "smtp_port": 465,
        "smtp_security": "ssl",
        "auto_saves_sent": True,
        "hint": "Use uma Senha de App gerada nas configurações de segurança da conta Yahoo.",
    },
    "fastmail": {
        "label": "Fastmail",
        "domains": ["fastmail.com", "fastmail.fm"],
        "imap_host": "imap.fastmail.com",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "smtp.fastmail.com",
        "smtp_port": 465,
        "smtp_security": "ssl",
        "auto_saves_sent": True,
        "hint": "Gere uma senha de app com acesso IMAP e SMTP em Configurações → Privacidade e Segurança.",
    },
    "zoho": {
        "label": "Zoho Mail",
        "domains": ["zoho.com", "zohomail.com"],
        "imap_host": "imap.zoho.com",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "smtp.zoho.com",
        "smtp_port": 465,
        "smtp_security": "ssl",
        "auto_saves_sent": False,
        "hint": "Ative o acesso IMAP nas configurações do Zoho Mail.",
    },
    "proton": {
        "label": "Proton Mail Bridge (Local)",
        "domains": ["proton.me", "protonmail.com", "pm.me"],
        "imap_host": "127.0.0.1",
        "imap_port": 1143,
        "imap_security": "starttls",
        "smtp_host": "127.0.0.1",
        "smtp_port": 1025,
        "smtp_security": "starttls",
        "auto_saves_sent": True,
        "hint": "Use a senha gerada pelo aplicativo Proton Mail Bridge rodando localmente.",
    },
    "custom": {
        "label": "Personalizado (IMAP / SMTP)",
        "domains": [],
        "imap_host": "",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "",
        "smtp_port": 465,
        "smtp_security": "ssl",
        "auto_saves_sent": False,
        "hint": "Informe os dados IMAP e SMTP fornecidos pelo seu provedor de e-mail.",
    },
}


def detect_preset_for_email(email_address: str) -> str | None:
    if "@" not in email_address:
        return None
    domain = email_address.rsplit("@", 1)[1].strip().lower()
    for key, preset in PROVIDER_PRESETS.items():
        if domain in preset["domains"]:
            return key
    return None


@dataclass
class AccountConfig:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    email: str = ""
    username: str = ""
    provider: str = "custom"
    imap_host: str = ""
    imap_port: int = 993
    imap_security: str = "ssl"  # ssl | starttls | none
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_security: str = "ssl"  # ssl | starttls | none
    signature: str = ""
    auto_saves_sent: bool = False
    enabled: bool = True

    @property
    def effective_username(self) -> str:
        return self.username.strip() or self.email.strip()

    @property
    def display_label(self) -> str:
        return self.name.strip() or self.email.strip()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AccountConfig":
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)


@dataclass
class AppSettings:
    sync_interval_minutes: int = 3
    close_to_tray: bool = True
    notifications_enabled: bool = True
    block_remote_images: bool = True
    max_messages_per_folder: int = 120
    window_width: int = 1260
    window_height: int = 780
    sidebar_visible: bool = True
    group_conversations: bool = True
    accounts: list[AccountConfig] = field(default_factory=list)
    active_account_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "sync_interval_minutes": self.sync_interval_minutes,
            "close_to_tray": self.close_to_tray,
            "notifications_enabled": self.notifications_enabled,
            "block_remote_images": self.block_remote_images,
            "max_messages_per_folder": self.max_messages_per_folder,
            "window_width": self.window_width,
            "window_height": self.window_height,
            "sidebar_visible": self.sidebar_visible,
            "group_conversations": self.group_conversations,
            "active_account_id": self.active_account_id,
            "accounts": [a.to_dict() for a in self.accounts],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppSettings":
        accounts = [AccountConfig.from_dict(a) for a in data.get("accounts", [])]
        return cls(
            sync_interval_minutes=max(1, int(data.get("sync_interval_minutes", 3))),
            close_to_tray=bool(data.get("close_to_tray", True)),
            notifications_enabled=bool(data.get("notifications_enabled", True)),
            block_remote_images=bool(data.get("block_remote_images", True)),
            max_messages_per_folder=int(data.get("max_messages_per_folder", 120)),
            window_width=int(data.get("window_width", 1260)),
            window_height=int(data.get("window_height", 780)),
            sidebar_visible=bool(data.get("sidebar_visible", True)),
            group_conversations=bool(data.get("group_conversations", True)),
            accounts=accounts,
            active_account_id=str(data.get("active_account_id", "")),
        )

    def get_account(self, account_id: str) -> AccountConfig | None:
        if not account_id:
            return self.accounts[0] if self.accounts else None
        for acc in self.accounts:
            if acc.id == account_id:
                return acc
        return None

    def get_active_account(self) -> AccountConfig | None:
        acc = self.get_account(self.active_account_id)
        if acc is None and self.accounts:
            return self.accounts[0]
        return acc


def ensure_dirs() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for d in (CONFIG_DIR, DATA_DIR):
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass


def _atomic_write_private(path: Path, content: str) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(tmp), flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_settings() -> AppSettings:
    ensure_dirs()
    # Remove eventual arquivo legado em Base64 de versões anteriores
    try:
        LEGACY_FALLBACK_SECRETS_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    if not CONFIG_FILE.exists():
        return AppSettings()
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return AppSettings.from_dict(raw)
    except Exception:
        return AppSettings()


def save_settings(settings: AppSettings) -> None:
    with _SETTINGS_LOCK:
        ensure_dirs()
        _atomic_write_private(
            CONFIG_FILE,
            json.dumps(settings.to_dict(), indent=2, ensure_ascii=False),
        )


# ---------------------------------------------------------------------------
# Armazenamento seguro de senhas (libsecret / variáveis de ambiente / RAM)
# ---------------------------------------------------------------------------

def _env_password_for(account_id: str) -> str:
    norm_id = re.sub(r"[^A-Za-z0-9]", "_", account_id or "").upper()
    if norm_id:
        specific = os.environ.get(f"NOCTALIA_MAIL_PASSWORD_{norm_id}", "")
        if specific:
            return specific
    return os.environ.get("NOCTALIA_MAIL_PASSWORD", "")


def store_password(account_id: str, email: str, password: str) -> bool:
    """Armazena a senha exclusivamente no chaveiro criptografado (libsecret).

    Se o chaveiro estiver indisponível, mantém apenas na RAM da sessão atual (nunca grava em disco).
    """
    try:
        LEGACY_FALLBACK_SECRETS_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        ok = Secret.password_store_sync(
            SECRET_SCHEMA,
            {"account_id": account_id, "email": email},
            Secret.COLLECTION_DEFAULT,
            f"Noctalia Mail ({email})",
            password,
            None,
        )
        if ok:
            _VOLATILE_PASSWORDS.pop(account_id, None)
            return True
    except Exception:
        pass
    _VOLATILE_PASSWORDS[account_id] = password
    return False


def get_password(account_id: str, email: str) -> str:
    env_pw = _env_password_for(account_id)
    if env_pw:
        return env_pw
    try:
        pw = Secret.password_lookup_sync(
            SECRET_SCHEMA,
            {"account_id": account_id, "email": email},
            None,
        )
        if pw:
            return pw
    except Exception:
        pass
    return _VOLATILE_PASSWORDS.get(account_id, "")


def delete_password(account_id: str, email: str) -> None:
    _VOLATILE_PASSWORDS.pop(account_id, None)
    try:
        Secret.password_clear_sync(
            SECRET_SCHEMA,
            {"account_id": account_id, "email": email},
            None,
        )
    except Exception:
        pass
    try:
        LEGACY_FALLBACK_SECRETS_FILE.unlink(missing_ok=True)
    except OSError:
        pass
