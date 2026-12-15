#!/bin/bash
# Moins d'arrêts du GPU pour Halogen (13/11/2026) : le noyau « compacte » la mémoire et déplace des pages que le GPU
# utilise → Halogen gèle (4,6 min perdues sur les 33 min du rejeu E106). À lancer UNE fois : sudo bash ce_fichier
set -e
[ "$(id -u)" = 0 ] || { echo "À lancer avec sudo : sudo bash $0"; exit 1; }
cat > /etc/sysctl.d/90-halogen-gpu.conf <<'CONF'
# Halogen : pas de compactage mémoire proactif ni de récupération « boostée » qui évincent les files GPU (13/11/2026)
vm.compaction_proactiveness = 0
vm.watermark_boost_factor = 0
CONF
sysctl -p /etc/sysctl.d/90-halogen-gpu.conf
echo "OK. Pour annuler : sudo rm /etc/sysctl.d/90-halogen-gpu.conf && sudo sysctl vm.compaction_proactiveness=20 vm.watermark_boost_factor=15000"
