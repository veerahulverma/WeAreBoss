#!/bin/bash
# Opens WHM and cPanel for every domain again, stops the redirect and the scheduled jobs, then removes the plugin.
# Settings of the Security page stay as they are. Run as root.
set -e
T=/usr/local/cpanel/whostmgr/docroot/cgi/weareboss
"$T/engine.py" off >/dev/null
[ -x "$T/guard.py" ] && "$T/guard.py" uninstall
[ -x "$T/tasks.py" ] && "$T/tasks.py" off
/usr/local/cpanel/bin/unregister_appconfig weareboss
rm -f /usr/local/cpanel/whostmgr/docroot/addon_plugins/weareboss.svg
rm -rf "$T" /var/cpanel/weareboss
echo "WeAreBoss was removed."
