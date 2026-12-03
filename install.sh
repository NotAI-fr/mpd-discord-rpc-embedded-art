#!/usr/bin/env bash
set -euo pipefail

PACKAGE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/src/mpd-discord-rpc-embedded-art"
BIN_DIR="$HOME/.local/bin"
LIBEXEC_DIR="$HOME/.local/libexec/mpd-discord-rpc-embedded-art"
ART_DIR="$HOME/.cache/mpd-discord-rpc-art"
DROPIN_DIR="$HOME/.config/systemd/user/mpd-discord-rpc.service.d"
DROPIN="$DROPIN_DIR/embedded-art.conf"
UPSTREAM_REF="${MPD_DISCORD_RPC_UPSTREAM_REF:-v1.11.0}"

fail() { echo "ERROR: $*" >&2; exit 1; }
for cmd in git cargo rustc python3 systemctl install; do
    command -v "$cmd" >/dev/null 2>&1 || fail "Required command '$cmd' was not found. Install it and retry."
done
systemctl --user cat mpd-discord-rpc.service >/dev/null 2>&1 || fail "The mpd-discord-rpc user systemd service was not found. Install mpd-discord-rpc first."

mkdir -p "$(dirname "$SRC_DIR")" "$BIN_DIR" "$LIBEXEC_DIR" "$ART_DIR" "$DROPIN_DIR"

if [[ ! -d "$SRC_DIR/.git" ]]; then
    [[ ! -e "$SRC_DIR" ]] || fail "Refusing to overwrite non-git path: $SRC_DIR"
    echo "Cloning upstream mpd-discord-rpc source into $SRC_DIR"
    git clone --depth 1 --branch "$UPSTREAM_REF" https://github.com/JakeStanger/mpd-discord-rpc.git "$SRC_DIR"
else
    # Reuse the clone (keeps Cargo's build cache) but always reset it to a clean
    # copy of the pinned upstream version, dropping any previous patch.
    echo "Updating existing source tree to upstream $UPSTREAM_REF: $SRC_DIR"
    git -C "$SRC_DIR" fetch --depth 1 origin "refs/tags/$UPSTREAM_REF:refs/tags/$UPSTREAM_REF" 2>/dev/null \
        || git -C "$SRC_DIR" fetch --depth 1 origin "$UPSTREAM_REF"
    if git -C "$SRC_DIR" rev-parse -q --verify "refs/tags/$UPSTREAM_REF^{commit}" >/dev/null; then
        git -C "$SRC_DIR" checkout --quiet --force --detach "refs/tags/$UPSTREAM_REF"
    else
        git -C "$SRC_DIR" checkout --quiet --force --detach FETCH_HEAD
    fi
fi

# Older versions ran a Python supervisor, a local image server and a Cloudflare
# tunnel from here; none of that is needed any more.
rm -rf "$LIBEXEC_DIR"
find "$ART_DIR" -maxdepth 1 -type f ! -name uploads.tsv -delete 2>/dev/null || true
install -m755 "$PACKAGE_DIR/mpd-discord-art" "$BIN_DIR/mpd-discord-art"

python3 "$PACKAGE_DIR/patch_source.py" "$SRC_DIR/src/main.rs"
echo "Building patched RPC binary (package-managed binary is left untouched)..."
cargo build --locked --release --manifest-path "$SRC_DIR/Cargo.toml"
install -Dm755 "$SRC_DIR/target/release/mpd-discord-rpc" "$BIN_DIR/mpd-discord-rpc"

cat > "$DROPIN" <<EOF
[Service]
ExecStart=
ExecStart="$BIN_DIR/mpd-discord-rpc"
Environment="MPD_DISCORD_RPC_ART_DIR=$ART_DIR"
Restart=on-failure
RestartSec=5
EOF

systemctl --user daemon-reload
systemctl --user enable mpd-discord-rpc.service >/dev/null
systemctl --user restart mpd-discord-rpc.service
sleep 2
if ! systemctl --user is-active --quiet mpd-discord-rpc.service; then
    echo "The service did not remain active. Recent logs:" >&2
    journalctl --user -u mpd-discord-rpc.service -n 80 --no-pager >&2 || true
    fail "Installation files are in place, but the service failed to start."
fi

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "NOTE: $BIN_DIR is not on PATH. Add 'export PATH=\"$BIN_DIR:\$PATH\"' to your shell profile, then open a new shell." ;;
esac

cat <<EOF

Installed: embedded-cover Discord Rich Presence

The service runs the patched mpd-discord-rpc. When a song with local cover art
plays, the cover is uploaded once to a temporary image host (litterbox.catbox.moe,
with catbox.moe and uguu.se as backups) so Discord can show it. If no local cover exists or every
upload fails, the usual online cover lookup is used.

Useful commands:
  mpd-discord-art status    Show service status
  mpd-discord-art logs      Follow the logs
  mpd-discord-art restart   Restart
  mpd-discord-art stop      Stop
  mpd-discord-art start     Start

Uninstall/revert:
  bash "$PACKAGE_DIR/uninstall.sh"
EOF
