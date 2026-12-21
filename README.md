# Noctalia Mail

Cliente de e-mail minimalista, compacto e seguro em **GTK4 + Libadwaita + WebKitGTK 6.0**, feito sob medida para **Noctalia + Umbriel** e inspirado na arquitetura visual do [Omamail](https://github.com/ArchGuima/omamail).

## Recursos

- **Visual compacto e integrado ao Noctalia**: layout reto (`0px border-radius`) com barra superior unificada, barra de ações clássica, sidebar full-bleed e barra de status inferior com badge de modo e dicas de atalhos. A paleta acompanha dinamicamente `~/.config/gtk-4.0/noctalia.css`.
- **Tray icon nativo**: `org.kde.StatusNotifierItem` + `com.canonical.dbusmenu` integrado à barra do Noctalia, com indicador de não lidos e menu de contexto (Abrir/Ocultar, Novo e-mail, Sincronizar, Contas e configurações, Sair).
- **Recebimento e envio (IMAP / SMTP)**:
  - Sincronização incremental com cache local SQLite e carregamento sob demanda de anexos.
  - Contagem real de mensagens/não lidos em todas as pastas via `STATUS (MESSAGES UNSEEN)` e suporte a flags RFC 6154.
  - Agrupamento por conversa (**threads**), seleção múltipla com ações em lote e menu de contexto.
  - Leitor em 3 modos: **Leitor**, **Original** e **Texto**, com zoom (`Ctrl+=` / `Ctrl+-` / `Ctrl+0`) e impressão.
  - Compositor HTML completo (negrito, itálico, sublinhado, tachado, `H1`/`H2`/`P`, listas, citação, bloco de código, links e imagens inline via arquivo ou área de transferência), enviando `multipart/alternative` + `cid:`.
  - Busca avançada com operadores: `from:`, `to:`, `subject:`, `has:attachment`, `is:unread`, `is:read`, `is:starred`.
- **Múltiplas contas e presets**: Gmail, Outlook/Hotmail, iCloud, Yahoo, Fastmail, Zoho, Proton Mail Bridge e IMAP/SMTP personalizado, com teste de conexão.
- **Notificações nativas**: alertas assíncronos via `org.freedesktop.Notifications` (clicar abre a mensagem).

## Segurança

- **Credenciais**: armazenadas exclusivamente via `libsecret` (chaveiro do sistema) ou variáveis de ambiente (`NOCTALIA_MAIL_PASSWORD_<ACCOUNT_ID>` / `NOCTALIA_MAIL_PASSWORD`). Sem fallback de senha em disco (quando o chaveiro está indisponível, mantém apenas em RAM durante a sessão).
- **Transporte**: `ssl.create_default_context()` com `CERT_REQUIRED`, `check_hostname=True` e `TLSv1.2+`; bloqueio de conexão sem criptografia fora de `localhost`/`127.0.0.1`.
- **Proteção contra injeção e XSS**:
  - Bloqueio estrito de Email Header Injection (`\r`, `\n`, `\x00`, `\v`, `\f`, `\u0085`, `\u2028`, `\u2029`).
  - CSP restritivo no leitor (bloqueando scripts e rastreadores externos por padrão) e `script-src 'nonce-...'` no compositor.
  - Colagem e arraste higienizados no editor HTML; `decide-policy` em modo *deny-by-default*.
- **Anexos**: diretório privado `0700`, gravação `0600` com `O_NOFOLLOW`, proteção contra Path Traversal e Unicode RLO spoofing, além de bloqueio de abertura direta para extensões executáveis/perigosas.
- **Cache local**: diretórios `0700` e arquivos `config.json` / `mail.db` em `0600`.

## Dependências

- Python 3.10+
- GTK 4, Libadwaita 1, WebKitGTK 6.0, libsecret (`python-gobject`)
- `beautifulsoup4` e `Pillow`

No Arch / CachyOS:
```bash
sudo pacman -S python-gobject gtk4 libadwaita webkitgtk-6.0 libsecret python-beautifulsoup4 python-pillow
```

## Instalação e uso

```bash
git clone https://github.com/ArchGuima/noctalia-mail.git
cd noctalia-mail
./install.sh
```

```bash
noctalia-mail             # Abre normalmente
noctalia-mail --minimized # Inicia minimizado na bandeja do Noctalia
```

### Autostart no Umbriel (opcional)
Adicione `"noctalia-mail --minimized"` na lista `autostart` em `~/.config/umbriel/config.toml`.

### Atalhos de teclado
| Atalho | Ação |
| --- | --- |
| `C` / `Ctrl+N` | Escrever novo e-mail |
| `R` / `A` / `F` | Responder / Responder a todos / Encaminhar |
| `S` / `U` | Favoritar / Alternar lido e não lido |
| `E` / `Del` | Arquivar / Excluir |
| `X` / `Ctrl+Clique` | Selecionar para ações em lote |
| `J` / `K` | Próxima / Mensagem anterior |
| `/` | Focar busca |
| `F5` / `Ctrl+R` | Sincronizar agora |
| `Ctrl+,` | Contas e configurações |
| `Ctrl+=` / `Ctrl+-` / `Ctrl+0` | Zoom no leitor |
| `Ctrl+Enter` | Enviar (no compositor) |
| `?` | Abrir folha de atalhos |

## Licença

[MIT](LICENSE)
