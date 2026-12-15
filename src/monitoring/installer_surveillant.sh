#!/bin/bash
# Rend le surveillant de Qwen (et le serveur de livraison) permanents : ils redémarrent avec l'ordinateur.
# À lancer par l'utilisateur : bash ~/scripts/surveillance/installer_surveillant.sh
set -e
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/surveillant-qwen.service <<U
[Unit]
Description=Surveillant de Qwen (alertes ntfy + incidents.md pour Claude)
[Service]
ExecStart=/usr/bin/python3 -u %h/scripts/surveillance/surveillant.py
Restart=always
RestartSec=30
[Install]
WantedBy=default.target
U
cat > ~/.config/systemd/user/livraison.service <<U
[Unit]
Description=Livraison privée de fichiers au téléphone (Tailscale :9192)
After=network-online.target
[Service]
ExecStart=/usr/bin/python3 -u %h/scripts/livraison/serveur.py
Restart=always
RestartSec=15
[Install]
WantedBy=default.target
U
systemctl --user stop surveillant-qwen livraison 2>/dev/null || true
systemctl --user daemon-reload
systemctl --user enable --now surveillant-qwen livraison
systemctl --user is-active surveillant-qwen livraison
echo "✅ Surveillant et livraison permanents."
