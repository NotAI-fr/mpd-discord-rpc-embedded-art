# MPD Discord RPC — Embedded Cover Art

An unofficial Linux add-on for [`mpd-discord-rpc`](https://github.com/JakeStanger/mpd-discord-rpc) that makes Discord Rich Presence use the cover embedded in the currently playing MPD track first, rather than an unrelated MusicBrainz match. If MPD has no embedded/local artwork, the original online lookup remains the fallback.

The installer leaves the distro/AUR-managed executable alone. It builds a patched copy under `~/.local/bin/` and points the existing `systemd --user` service at it. Only that one process runs; no terminal windows need to stay open.

## Requirements

You need all of the following:

- Linux with `systemd --user`.
- A working MPD server and a working Discord desktop client.
- The upstream `mpd-discord-rpc` package and its user service (`mpd-discord-rpc.service`).
- `git`, Rust/Cargo and Python 3.10+ in `PATH` (Python is only used during install).
- Internet access when building and while showing covers to Discord.

### Arch Linux

Install build/runtime dependencies:

```bash
sudo pacman -S --needed git rust python
```

Install `mpd-discord-rpc` separately if you don't already have it. For example, with an AUR helper:

```bash
yay -S mpd-discord-rpc
```

The package/source names can differ on other distributions. This repository does **not** install or configure MPD itself, install Discord, or install the upstream `mpd-discord-rpc` package for you.


## Install

Once requirements are installed:

```bash
git clone https://github.com/NotAI-fr/mpd-discord-rpc-embedded-art.git
cd mpd-discord-rpc-embedded-art
bash install.sh
```

1. Checks required commands and confirms the upstream user service exists.
2. Clones upstream `mpd-discord-rpc` at `v1.11.0`, then applies a guarded patch. On a reinstall it reuses the existing clone (and its build cache) but resets it to a clean copy of the pinned version first.
3. Builds with Cargo's lockfile (`--locked`) and only switches the user service after a successful build.
4. Installs the helper command and a systemd override, then enables and starts the service.

The package-managed binary is not replaced. The first build downloads Rust dependencies and may take a little while.

## Everyday commands

```bash
mpd-discord-art start
mpd-discord-art stop
mpd-discord-art restart
mpd-discord-art status
mpd-discord-art logs
```

- `start` / `stop` start or stop the full setup.
- `restart` restarts the service.
- `status` shows the systemd user service.
- `logs` follows the combined logs; press `Ctrl+C` to stop viewing logs, not the service.

Raw service controls are also available:

```bash
systemctl --user status mpd-discord-rpc.service
systemctl --user enable mpd-discord-rpc.service   # start at user login
systemctl --user disable mpd-discord-rpc.service  # disable autostart
journalctl --user -fu mpd-discord-rpc.service
```

The helper is installed to `~/.local/bin/mpd-discord-art`. If your shell cannot find it, ensure `~/.local/bin` is on your `PATH`, then open a new shell.

## How the artwork path works

1. When the song changes, the patched RPC asks MPD for the track's cover (the embedded picture first, then a `cover.jpg`-style file in the album folder).
2. Discord can only show an image from a public `https://` link, so the cover is uploaded once to a temporary image host: [litterbox.catbox.moe](https://litterbox.catbox.moe) (kept 72 hours). If that fails it tries [catbox.moe](https://catbox.moe) (kept permanently), then [uguu.se](https://uguu.se) (kept 3 hours).
3. The link is remembered in `~/.cache/mpd-discord-rpc-art/uploads.tsv` and reused for every song with the same cover until it is about to expire, then the cover is uploaded again.
4. If the track has no local cover, or every upload fails, the original MusicBrainz / Cover Art Archive lookup is used.

Pausing, seeking or editing the queue does not re-read or re-upload anything.

### Privacy and reliability notes

- Covers you play are uploaded to a third-party host and are reachable by anyone with the link until they expire (never, for catbox.moe). Only the cover image is uploaded, never your music files or file names.
- These free hosts are run by small teams and are occasionally down or blocked by some networks; that is why there is a second host and the MusicBrainz fallback.
- Set `MPD_DISCORD_RPC_EMBEDDED_ART=0` in the service environment to turn uploading off and use only the online lookup.

## Troubleshooting

```bash
mpd-discord-art status
journalctl --user -u mpd-discord-rpc.service -n 100 --no-pager
```

- **Service won't start:** use `status` and the journal command above.
- **Cover missing or a question mark:** switch tracks and run `mpd-discord-art logs`; look for `Uploaded cover to` (success) or `Cover upload to ... failed` (that host is down or blocked).
- **Missing dependency:** install the command named in the installer's error message.
- **Source mismatch:** the patcher stops instead of guessing if the upstream source structure differs. Review the error before changing or deleting the source clone.

## Uninstall / rollback

Restore the original package-managed systemd service configuration:

```bash
bash uninstall.sh
```

Remove the add-on's user-local binary, source clone, state, and cached cover too:

```bash
bash uninstall.sh --purge
```

Neither option uninstalls the distro/AUR `mpd-discord-rpc` package. `--purge` removes the add-on's `~/.local/bin/mpd-discord-rpc`, so use it only if that path is the copy installed by this project.

## Development checks

```bash
python -m unittest discover -s tests -v
python -m compileall -q patch_source.py
bash -n install.sh uninstall.sh mpd-discord-art
```

## Attribution

This is an independent add-on, not affiliated with or endorsed by Jake Stanger, Discord, or the image hosts. It fetches the upstream [`mpd-discord-rpc`](https://github.com/JakeStanger/mpd-discord-rpc) source at install time; upstream has its own MIT license. This repository's own installer and helper scripts are MIT-licensed.
