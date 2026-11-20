#!/bin/sh
# Installe (ou met à jour) le service systemd « tablette ».
# À lancer depuis le dossier du dépôt, avec l'utilisateur qui s'est connecté à Claude Code :
#   ./deploy/install-pi.sh
set -eu
DIR=$(cd "$(dirname "$0")/.." && pwd)
USER_NAME=$(id -un)
HOME_DIR=$HOME

mkdir -p "$HOME_DIR/.claude"   # requis par ReadWritePaths du service
[ -f "$DIR/config.json" ] || cp "$DIR/config.example.json" "$DIR/config.json"
[ -f "$HOME_DIR/.claude/.credentials.json" ] || \
  echo "Attention : $HOME_DIR/.claude/.credentials.json absent, l'usage Claude ne s'affichera pas (voir README)."

sed -e "s|@USER@|$USER_NAME|g" -e "s|@DIR@|$DIR|g" -e "s|@HOME@|$HOME_DIR|g" \
  "$DIR/deploy/tablette.service" | sudo tee /etc/systemd/system/tablette.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now tablette
sudo systemctl restart tablette
sleep 2
systemctl --no-pager --lines=5 status tablette || true
PORT=$(python3 -c "import json;print(json.load(open('$DIR/config.json')).get('port',8080))")
echo
echo "Tableau de bord : http://$(hostname -I | awk '{print $1}'):$PORT"
