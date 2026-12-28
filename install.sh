#!/bin/bash
# Installs WeAreBoss on a cPanel/WHM server. Run as root from this folder.
# The first time it also installs the programs that this server needs. With --only-plugin it does not.
set -e
T=/usr/local/cpanel/whostmgr/docroot/cgi/weareboss
cd "$(dirname "$0")"
said() { /usr/libexec/platform-python -c 'import json, sys; print(" ".join(str(v) for v in json.load(sys.stdin).values()))' || true; }
[ "$(id -u)" = 0 ] || { echo "Run this as root."; exit 1; }
[ -x /usr/local/cpanel/bin/register_appconfig ] || { echo "cPanel/WHM was not found."; exit 1; }
[ -x /usr/libexec/platform-python ] && command -v dnf >/dev/null || { echo "This needs AlmaLinux, Rocky Linux, CloudLinux or RHEL, version 8 or 9."; exit 1; }
FIRST=1; [ -e "$T/index.cgi" ] && FIRST=0; [ "$1" = --only-plugin ] && FIRST=0
install -d -m 755 "$T"; cp -r plugin/. "$T/"; chown -R root:root "$T"; chmod 600 "$T"/*; chmod 700 "$T"/*.py "$T"/*.cgi
install -m 644 plugin/icon.svg /usr/local/cpanel/whostmgr/docroot/addon_plugins/weareboss.svg
/usr/local/cpanel/bin/register_appconfig "$PWD/weareboss.conf"
if [ $FIRST = 1 ]; then
  "$T/guard.py" auto | said
  "$T/programs.py" setup | said
fi
echo "Done. Open WHM > Plugins > WeAreBoss."
