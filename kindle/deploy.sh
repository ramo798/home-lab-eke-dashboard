#!/bin/bash
# Deploy the eke-dashboard Kindle client onto a USB-mounted Kindle.
set -euo pipefail

KINDLE_VOLUME="${KINDLE_VOLUME:-/Volumes/Kindle}"
EJECT="${EJECT:-0}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ ! -d "$KINDLE_VOLUME/documents" ]; then
    echo "error: Kindle not mounted at $KINDLE_VOLUME (no documents/ dir)." >&2
    echo "Connect the Kindle over USB and select 'USB drive mode', then retry." >&2
    exit 1
fi

DEST_APP="$KINDLE_VOLUME/eke-dashboard"
DEST_DOC="$KINDLE_VOLUME/documents/EkeDashboard.sh"

# Copy the app directory and the library scriptlet.
mkdir -p "$DEST_APP"
COPYFILE_DISABLE=1 cp "$SCRIPT_DIR/eke-dashboard/dashboard.sh" "$DEST_APP/dashboard.sh"
COPYFILE_DISABLE=1 cp "$SCRIPT_DIR/eke-dashboard/config.sh" "$DEST_APP/config.sh"
COPYFILE_DISABLE=1 cp "$SCRIPT_DIR/documents/EkeDashboard.sh" "$DEST_DOC"

# Apply optional overrides to the copied config.
if [ -n "${DASHBOARD_URL:-}" ]; then
    sed -i '' "s|^DASHBOARD_URL=.*|DASHBOARD_URL=\"$DASHBOARD_URL\"|" "$DEST_APP/config.sh"
fi
if [ -n "${REFRESH_SECONDS:-}" ]; then
    sed -i '' "s|^REFRESH_SECONDS=.*|REFRESH_SECONDS=$REFRESH_SECONDS|" "$DEST_APP/config.sh"
fi

# Ensure LF line endings (strip any CR).
for f in "$DEST_APP/dashboard.sh" "$DEST_APP/config.sh" "$DEST_DOC"; do
    if grep -q $'\r' "$f" 2>/dev/null; then
        tr -d '\r' <"$f" >"$f.lf" && mv "$f.lf" "$f"
    fi
    chmod +x "$f"
done

# Clean up AppleDouble / metadata junk on the FAT volume.
dot_clean -m "$DEST_APP" 2>/dev/null || true
dot_clean -m "$KINDLE_VOLUME/documents" 2>/dev/null || true
find "$DEST_APP" -name '._*' -delete 2>/dev/null || true
rm -f "$KINDLE_VOLUME/documents/._EkeDashboard.sh" 2>/dev/null || true

echo "Deployed:"
echo "  $DEST_APP/dashboard.sh"
echo "  $DEST_APP/config.sh"
echo "  $DEST_DOC"

if [ "$EJECT" = "1" ]; then
    diskutil eject "$KINDLE_VOLUME" || true
    echo "Kindle ejected."
fi

cat <<'EOF'

Next steps:
  1. Eject the Kindle (or use EJECT=1 ./kindle/deploy.sh).
  2. On the Kindle home screen, tap the "Eke Dashboard" scriptlet in the library.
  3. Press the power button (or tap the scriptlet again) to stop and return home.
  Logs: /mnt/us/eke-dashboard/dashboard.log on the device.
EOF
