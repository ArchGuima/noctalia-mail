#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
APP_DIR="$HOME/.local/share/applications"
ICON_DIR="$HOME/.local/share/icons/hicolor/scalable/apps"

mkdir -p "$BIN_DIR" "$APP_DIR" "$ICON_DIR"

chmod +x "$PROJECT_DIR/bin/noctalia-mail"
ln -sf "$PROJECT_DIR/bin/noctalia-mail" "$BIN_DIR/noctalia-mail"
cp "$PROJECT_DIR/assets/dev.noctalia.Mail.svg" "$ICON_DIR/dev.noctalia.Mail.svg"

cat > "$APP_DIR/dev.noctalia.Mail.desktop" <<EOF
[Desktop Entry]
Name=Noctalia Mail
GenericName=Cliente de E-mail
Comment=Cliente de e-mail minimalista para Noctalia e Umbriel
Exec=$BIN_DIR/noctalia-mail
Icon=dev.noctalia.Mail
Terminal=false
Type=Application
Categories=Network;Email;
Keywords=email;mail;imap;smtp;noctalia;
StartupWMClass=dev.noctalia.Mail
StartupNotify=true
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APP_DIR" 2>/dev/null || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
fi

echo "Noctalia Mail instalado em $BIN_DIR/noctalia-mail"
