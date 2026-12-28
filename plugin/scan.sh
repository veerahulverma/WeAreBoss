#!/bin/bash
# WeAreBoss: daily ImunifyAV update and scan. Started by /etc/cron.d/weareboss-scan. Results: /var/log/weareboss-scan.log

LOG=/var/log/weareboss-scan.log
URL=https://repo.imunify360.cloudlinux.com/defence360/imunify-force-update.sh
KEY=/etc/pki/rpm-gpg/RPM-GPG-KEY-CloudLinux-Imunify
SIGNER=9EE467641C635726A184D64B8C55A6628608CB71

# Keep one older log once this one passes 1 MB
[ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt 1048576 ] && mv -f "$LOG" "$LOG.1"
umask 077
exec >> "$LOG" 2>&1

say() { echo "$(date '+%F %T') $*"; }
run() { say "START $*"; "$@"; local rc=$?; [ $rc = 0 ] && say "OK $*" || say "FAILED ($rc) $*"; return $rc; }

say "===== ImunifyAV daily run ====="
W=$(mktemp -d) || exit 1
trap 'rm -rf "$W"' EXIT

# Updating version: run the vendor script only when it arrived whole and carries the vendor's signature
fetch() { wget -nv --timeout=30 --tries=3 -O "$2" "$1"; }
signed() {
    mkdir "$W/gpg" && gpg --homedir "$W/gpg" --batch --quiet --import "$KEY" &&
    gpg --homedir "$W/gpg" --batch --status-fd 1 --verify "$W/update.sh.sig" "$W/update.sh" 2>/dev/null | grep -q "^\[GNUPG:\] VALIDSIG $SIGNER "
}
if ! fetch "$URL" "$W/update.sh" || ! fetch "$URL.sig" "$W/update.sh.sig"; then
    say "FAILED download, so the version update was skipped"
elif ! signed; then
    say "FAILED signature check, so the version update was skipped"
else
    say "OK signature"
    run bash "$W/update.sh"
fi

# Update ImunifyAV's database and signatures
# The check refuses to run while ImunifyAV is awake, for example after the Protection page was opened
if imunify-antivirus checkdb 2>&1 | tee "$W/db" && [ "${PIPESTATUS[0]}" = 0 ]; then say "OK database check"
elif grep -q 'service is running' "$W/db"; then say "SKIPPED database check, ImunifyAV is in use"
else say "FAILED database check"
fi
run imunify-antivirus update

# Scan all users. This only queues the scans, they go on in the background
run imunify-antivirus malware user scan
say "===== finished ====="
