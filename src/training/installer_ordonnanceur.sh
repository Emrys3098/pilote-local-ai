#!/bin/bash
# Installe l'ordonnanceur des entraînements de Qwen (service utilisateur, démarre avec la session).
#   bash ~/scripts/entrainement/installer_ordonnanceur.sh
set -e
cat > ~/.config/systemd/user/entrainement-ordonnanceur.service <<'EOF'
[Unit]
Description=Ordonnanceur des entraînements de Qwen (semaine 7 h-16 h, priorité à l'utilisateur)
After=halogen-flash.service ai-orchestrator.service

[Service]
ExecStart=/usr/bin/python3 -u %h/scripts/entrainement/ordonnanceur.py
StandardOutput=append:%h/scripts/entrainement/ordonnanceur.log
StandardError=append:%h/scripts/entrainement/ordonnanceur.log
# les travaux survivent à un redémarrage de l'ordonnanceur (il les ré-adopte par pid)
KillMode=process
Restart=always
RestartSec=15

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now entrainement-ordonnanceur
sleep 3
python3 ~/scripts/entrainement/ordonnanceur.py etat
echo "Ordonnanceur installé."
