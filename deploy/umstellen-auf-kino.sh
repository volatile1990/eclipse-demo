#!/usr/bin/env bash
# Stellt Eclipse Demo auf Eclipse Kino um (einmalig, auf dem Heimserver als root).
#
#   sudo bash umstellen-auf-kino.sh /tmp/eclipse-kino-<commit>.tar.gz <commit>
#
# Schritte: Release auspacken, Daten sichern, Mount von Demos/Preview auf die
# ganze Cinema-Freigabe umstellen (der alte Mount bleibt bis zum Schluss),
# Caddy-Block demo.home.arpa durch
# kino.home.arpa (mit Weiterleitung) ersetzen, Container neu bauen und prüfen.
# Bricht beim ersten Fehler ab; die Caddy-Änderung wird bei einem Fehler
# zurückgenommen.
set -euo pipefail

ARCHIVE=${1:?Pfad zum Release-Archiv fehlt}
COMMIT=${2:?Commit fehlt}
REL=/opt/eclipse-demo/releases/$COMMIT
OLD_UNIT='srv-eclipse\x2ddemo-media-preview.mount'
NEW_UNIT='srv-eclipse\x2ddemo-media-cinema.mount'
CADDYFILE=/srv/nexus/conf/Caddyfile
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo starten." >&2; exit 1; }

echo "== Release $COMMIT auspacken"
mkdir -p "$REL"
tar -xzf "$ARCHIVE" -C "$REL"
test -f "$REL/deploy/compose.yaml"

echo "== Daten sichern"
mkdir -p /var/backups/eclipse-demo
tar -czf "/var/backups/eclipse-demo/data-$STAMP.tar.gz" -C /srv/eclipse-demo data

echo "== Mount umstellen"
install -m 0644 "$REL/deploy/systemd/eclipse-demo-cinema.mount" "/etc/systemd/system/$NEW_UNIT"
install -d -o 10050 -g 10050 /srv/eclipse-demo/media/cinema
systemctl daemon-reload
systemctl enable --now "$NEW_UNIT"
mountpoint -q /srv/eclipse-demo/media/cinema
test -d /srv/eclipse-demo/media/cinema/Movies
test -d /srv/eclipse-demo/media/cinema/Demos/Preview

echo "== Caddy: demo.home.arpa -> kino.home.arpa"
python3 - "$CADDYFILE" "$REL/deploy/Caddyfile.eclipse-demo-site" "$STAMP" <<'PY'
import os, subprocess, sys, time, urllib.request, ssl
from pathlib import Path

config, new_block_path, stamp = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
OLD_BLOCK = '''# Eclipse Demo (Demo-Launcher für den Zidoo). Heimnetz und VPN.
http://demo.home.arpa {
    redir https://demo.home.arpa{uri} 308
}

https://demo.home.arpa {
    tls {
        issuer internal {
            ca nexus
        }
    }
    encode zstd gzip
    route {
        @demoOutsideTrusted not remote_ip 192.168.1.0/24 192.168.9.0/24
        respond @demoOutsideTrusted "Nur im Heimnetz oder über VPN erreichbar." 403
        reverse_proxy http://eclipse-demo:8080 {
            header_up -X-Orbit-Legacy-Feed
        }
        header {
            Strict-Transport-Security "max-age=31536000"
        }
    }
}
'''
if config.is_symlink():
    sys.exit('Caddyfile ist ein Symlink; bitte von Hand prüfen.')
original = config.read_text(encoding='utf-8')
new_block = new_block_path.read_text(encoding='utf-8')
if 'kino.home.arpa' in original:
    print('kino.home.arpa steht schon im Caddyfile; nichts zu tun.')
    sys.exit(0)
if original.count(OLD_BLOCK) != 1:
    sys.exit('Der alte demo.home.arpa-Block steht nicht genau einmal unverändert im Caddyfile; '
             'bitte von Hand ersetzen (neuer Block: ' + str(new_block_path) + ').')
updated = original.replace(OLD_BLOCK, new_block)
mode = config.stat().st_mode & 0o777
pending = config.with_name('Caddyfile.kino-pending')
backup = Path('/var/backups/eclipse-demo/Caddyfile-before-' + stamp)

def caddy(*args):
    r = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=45)
    if r.returncode:
        raise RuntimeError('docker ' + ' '.join(args) + ' fehlgeschlagen:\n' + r.stderr[-2000:])

def write(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())

def wait_ok(host):
    ctx = ssl._create_unverified_context()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen('https://' + host + '/api/health', context=ctx, timeout=4) as r:
                if r.status == 200:
                    return
        except Exception:
            pass
        time.sleep(0.5)
    raise RuntimeError(host + ' antwortet nicht')

write(pending, updated)
try:
    caddy('exec', 'nexus-proxy', 'caddy', 'validate', '--config', '/etc/caddy/' + pending.name,
          '--adapter', 'caddyfile')
    write(backup, original)
    if config.read_text(encoding='utf-8') != original:
        raise RuntimeError('Caddyfile hat sich währenddessen geändert')
    os.replace(pending, config)
    try:
        caddy('kill', '--signal=USR1', 'nexus-proxy')
        wait_ok('kino.home.arpa')
    except Exception:
        write(pending, original)
        os.replace(pending, config)
        caddy('kill', '--signal=USR1', 'nexus-proxy')
        raise
    print('Caddy umgestellt; Sicherung:', backup)
finally:
    if pending.exists():
        pending.unlink()
PY

echo "== Container neu bauen"
ln -sfn "$REL" /opt/eclipse-demo/current
cd /opt/eclipse-demo/current/deploy
EDEMO_IMAGE="eclipse-demo:$COMMIT" docker compose -p eclipse-demo up -d --build

echo "== Alten Mount abschalten"
if systemctl is-enabled --quiet "$OLD_UNIT" 2>/dev/null || systemctl is-active --quiet "$OLD_UNIT"; then
    systemctl disable --now "$OLD_UNIT"
fi

echo "== Prüfen"
for i in $(seq 1 30); do
    if docker exec eclipse-demo python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)" 2>/dev/null; then
        break
    fi
    sleep 2
done
docker exec eclipse-demo sh -c 'echo "STORM_HOST=$STORM_HOST BEQ_ENABLED=$BEQ_ENABLED"; ffprobe -version | head -1; ls /media/cinema'
docker exec eclipse-demo python -c "
import json, urllib.request
s = json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/state', timeout=10))
print('Name:', s.get('name'))
print('Zidoo:', s['zidoo'].get('online'), s['zidoo'].get('folder'))
print('Storm:', (s.get('storm') or {}).get('error') or 'ok', [p['name'] for p in (s.get('storm') or {}).get('presets', [])])
print('Messung:', s.get('analysis'))
"
echo "Fertig: https://kino.home.arpa (demo.home.arpa leitet weiter)."
