#!/bin/sh
# Stop BroBot and remove its service. Your data stays in this folder.
set -eu
APP=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
if [ ! -f /etc/systemd/system/brobot.service ] && [ ! -f /etc/systemd/system/brobot-firewall.service ]; then
    echo "The service is not installed. To remove BroBot, delete this folder: $APP"
    exit 0
fi
for name in brobot brobot-firewall; do
    [ -f "/etc/systemd/system/$name.service" ] || continue
    sudo systemctl disable --now "$name"
    sudo rm "/etc/systemd/system/$name.service"
done
sudo rm -f /etc/systemd/system/brobot.service.d/firewall.conf
sudo systemctl daemon-reload
cat <<TEXT
The service is removed. Still there, for you to delete if you want:
  $APP            the program, your settings, data and backups
  ollama rm NAME  removes an AI model (see: ollama list)
Also remove its access to Google: https://myaccount.google.com/connections
TEXT
