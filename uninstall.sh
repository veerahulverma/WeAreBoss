#!/bin/bash
# Opens WHM and cPanel for every domain again, stops the redirect, the alerts and the scheduled jobs, then removes the plugin.
# Settings made on the Security, Speed and other pages stay as they are. Run as root.
set -e
T=/usr/local/cpanel/whostmgr/docroot/cgi/weareboss
busy=$(systemctl list-units --plain --no-legend --type=service --state=active,activating 'weareboss-*' | awk '$1 != "weareboss-mailrun.service" {print $1}')
[ -z "$busy" ] || { echo "WeAreBoss is still working (${busy//$'\n'/, }). Run this again when it has finished."; exit 1; }
if [ -x "$T/speed.py" ]; then
  "$T/speed.py" off >/dev/null 2>&1 || true
  if [ -e /var/cpanel/weareboss/speed-trial.json ]; then
    echo "A speed change could not be put back, so nothing was removed. Open the Speed page and press Put back now."
    exit 1
  fi
fi
if [ -x "$T/malware.py" ] && ! "$T/malware.py" off; then
  echo "The files that were locked away could not be moved to a safe place, so nothing was removed."
  exit 1
fi
"$T/engine.py" off >/dev/null
[ -x "$T/guard.py" ] && "$T/guard.py" uninstall
[ -x "$T/tasks.py" ] && "$T/tasks.py" off
# Every page with scheduled work or something to stop has a command "off"
for p in programs sites wordpress mails debug backups settings; do [ -x "$T/$p.py" ] && "$T/$p.py" off >/dev/null 2>&1 || true; done
systemctl stop 'weareboss-*.timer' 2>/dev/null || true
rm -f /etc/cron.d/weareboss-* /run/weareboss-alerts.json
/usr/local/cpanel/bin/unregister_appconfig weareboss
rm -f /usr/local/cpanel/whostmgr/docroot/addon_plugins/weareboss.svg
rm -rf "$T" /var/cpanel/weareboss
[ ! -d /var/cpanel/weareboss-quarantine ] || echo "Harmful files that you locked away are in /var/cpanel/weareboss-quarantine."
echo "WeAreBoss was removed."
