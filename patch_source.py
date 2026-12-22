#!/usr/bin/env python3
"""Apply the embedded-art patch to mpd-discord-rpc/src/main.rs.

Every edit is an exact text replacement that must match the expected number of
times. If upstream changes shape, the patcher stops without writing anything.
"""
from pathlib import Path
import sys

MARKER = "fn publish_embedded_art("

if len(sys.argv) != 2:
    raise SystemExit(f"Usage: {sys.argv[0]} /path/to/mpd-discord-rpc/src/main.rs")

path = Path(sys.argv[1])
if not path.is_file():
    raise SystemExit(f"Source file not found: {path}")
s = path.read_text()

if MARKER in s:
    if "fn cover_url(" in s:
        print("Embedded-art patch already present and verified.")
        sys.exit(0)
    raise SystemExit(
        "Source has an older or unknown embedded-art patch. "
        "Reset the source clone (git checkout --force <tag>) and rerun."
    )


def replace(old: str, new: str, count: int, what: str) -> None:
    global s
    found = s.count(old)
    if found != count:
        raise SystemExit(f"Expected {count} {what}, found {found}; no source patch written.")
    s = s.replace(old, new)


replace(
    "use std::time::Duration;",
    "use std::fs;\n"
    "use std::hash::{Hash, Hasher};\n"
    "use std::path::PathBuf;\n"
    "use std::sync::Mutex;\n"
    "use std::time::Duration;",
    1,
    "Duration import line",
)

replace(
    "service.update_state(&status, current_song).await;",
    "service.update_state(&mpd, &status, current_song).await;",
    2,
    "update_state calls",
)

replace(
    "async fn update_state(&mut self, status: &Status, current_song: Option<SongInQueue>) {",
    "async fn update_state(&mut self, mpd: &MultiHostClient, status: &Status, current_song: Option<SongInQueue>) {",
    1,
    "update_state signature",
)

replace(
    "let url = self.album_art_client.get_album_art_url(song).await;",
    "let url = cover_url(mpd, &mut self.album_art_client, song).await;",
    1,
    "MusicBrainz artwork lookup",
)

# Discord sometimes drops presence updates (rate limits, reconnects), which
# leaves an old song showing. Re-send the current state every 15 seconds while
# connected so the status always catches up.
replace(
    "    loop {\n        tokio::select! {\n",
    "    let mut refresh = tokio::time::interval(Duration::from_secs(15));\n"
    "    refresh.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);\n"
    "    let mut waiting_for_discord = false;\n"
    "    loop {\n        tokio::select! {\n"
    "            _ = sleep(Duration::from_secs(IDLE_TIME)), if waiting_for_discord => {\n"
    "                if discord_running() {\n"
    "                    waiting_for_discord = false;\n"
    "                    service.start();\n"
    "                }\n"
    "            }\n"
    "            _ = refresh.tick() => {\n"
    "                if DISCORD_READY.load(std::sync::atomic::Ordering::Relaxed) {\n"
    "                    if let Ok((Some(status), current_song)) = mpd.with_client(|client| async move {\n"
    "                        let status = client.command(commands::Status).await.ok();\n"
    "                        let current_song = if status.is_some() {\n"
    "                            client.command(commands::CurrentSong).await.ok().flatten()\n"
    "                        } else {\n"
    "                            None\n"
    "                        };\n"
    "                        (status, current_song)\n"
    "                    }).await {\n"
    "                        debug!(\"Periodic presence refresh\");\n"
    "                        service.update_state(&mpd, &status, current_song).await;\n"
    "                    }\n"
    "                }\n"
    "            }\n",
    1,
    "main event loop",
)
replace(
    "                    ServiceEvent::Ready => {\n",
    "                    ServiceEvent::Ready => {\n"
    "                        DISCORD_READY.store(true, std::sync::atomic::Ordering::Relaxed);\n",
    1,
    "Discord ready handler",
)
# Retrying the connection every 3 seconds fills the log while Discord is closed.
# Wait quietly until Discord accepts connections instead.
replace(
    "                        error!(\"{err}\");\n"
    "                        sleep(Duration::from_secs(IDLE_TIME)).await;\n"
    "                        service.start();\n",
    "                        DISCORD_READY.store(false, std::sync::atomic::Ordering::Relaxed);\n"
    "                        info!(\"Discord is not reachable ({err}); waiting for it to open\");\n"
    "                        waiting_for_discord = true;\n",
    1,
    "Discord error handler",
)

# A message sent while Discord is closed never gets a reply, and upstream waits
# for that reply forever. Don't send while disconnected, and use a watchdog for
# the moment between Discord closing and us noticing.
replace(
    "            info!(\"discord rpc disconnected\");\n",
    "            info!(\"discord rpc disconnected\");\n"
    "            DISCORD_READY.store(false, std::sync::atomic::Ordering::Relaxed);\n",
    1,
    "Discord disconnect handler",
)
replace(
    "        const MAX_BYTES: usize = 128;\n",
    "        const MAX_BYTES: usize = 128;\n\n"
    "        if !DISCORD_READY.load(std::sync::atomic::Ordering::Relaxed) {\n"
    "            return;\n"
    "        }\n",
    1,
    "update_state start",
)
replace(
    "                let res = self.drpc.set_activity(",
    "                let _watchdog = DiscordWatchdog::start();\n"
    "                let res = self.drpc.set_activity(",
    1,
    "set_activity call",
)
replace(
    "        } else if let Err(why) = self.drpc.clear_activity() {\n",
    "        } else if let Err(why) = {\n"
    "            let _watchdog = DiscordWatchdog::start();\n"
    "            self.drpc.clear_activity()\n"
    "        } {\n",
    1,
    "clear_activity call",
)

HELPERS = r'''/// Whether the Discord connection is up; nothing is sent to Discord otherwise.
static DISCORD_READY: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// Whether Discord accepts connections (its socket file can outlive it).
fn discord_running() -> bool {
    let root = std::env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir);
    discord_presence::connection::location::SocketId::blank()
        .resolve_path(root)
        .is_some_and(|path| std::os::unix::net::UnixStream::connect(path).is_ok())
}

/// Exits the program if Discord doesn't reply in time; the supervisor restarts
/// it. Discord can hold back a reply for 15 seconds when rate limiting.
struct DiscordWatchdog(tokio::task::JoinHandle<()>);

impl DiscordWatchdog {
    fn start() -> Self {
        Self(tokio::spawn(async {
            sleep(Duration::from_secs(30)).await;
            error!("Discord did not reply for 30 seconds; restarting");
            std::process::exit(1);
        }))
    }
}

impl Drop for DiscordWatchdog {
    fn drop(&mut self) {
        self.0.abort();
    }
}

/// Last song we looked up a cover for, the tunnel address at that time, and the
/// URL we found (if any). MPD sends events for pause, seek and queue edits too;
/// this looks up each song only once per tunnel, whether or not a cover was found.
static LAST_ART: Mutex<Option<(String, String, Option<String>)>> = Mutex::new(None);

fn art_dir() -> Option<PathBuf> {
    std::env::var_os("MPD_DISCORD_RPC_ART_DIR").map(PathBuf::from)
}

/// The cover from MPD, or else from MusicBrainz.
async fn cover_url(mpd: &MultiHostClient, online: &mut AlbumArtClient, song: Song) -> Option<String> {
    // The supervisor writes this file while a working tunnel exists.
    let base_url = fs::read_to_string(art_dir()?.join("tunnel-url")).unwrap_or_default();
    if let Some((uri, base, url)) = LAST_ART.lock().ok()?.as_ref() {
        // Without a tunnel, keep the link Discord may already have loaded.
        if *uri == song.url && (*base == base_url || base_url.is_empty()) {
            return url.clone();
        }
    }
    if base_url.is_empty() {
        return None;
    }

    let uri = song.url.clone();
    let mut url = embedded_art_url(mpd, &base_url, &song.url).await;
    if url.is_none() {
        // Upstream sets no time limit, and the status can't update while we wait.
        url = tokio::time::timeout(Duration::from_secs(10), online.get_album_art_url(song))
            .await
            .ok()
            .flatten();
    }
    if let Ok(mut last) = LAST_ART.lock() {
        *last = Some((uri, base_url, url.clone()));
    }
    url
}

async fn embedded_art_url(mpd: &MultiHostClient, base_url: &str, song_uri: &str) -> Option<String> {
    let uri = song_uri.to_owned();
    match mpd.with_client(|client| async move { client.album_art(&uri).await }).await {
        Ok(Ok(Some((data, mime)))) => publish_embedded_art(base_url, &data, mime.as_deref()),
        Ok(Ok(None)) => None,
        Ok(Err(err)) => {
            debug!("MPD artwork lookup failed: {err:?}");
            None
        }
        Err(err) => {
            debug!("MPD artwork lookup failed: {err:?}");
            None
        }
    }
}

fn publish_embedded_art(base_url: &str, data: &[u8], mime: Option<&str>) -> Option<String> {
    let extension = image_extension(data, mime)?;
    let art_dir = art_dir()?;

    if let Err(err) = fs::create_dir_all(&art_dir) {
        error!("Could not create artwork directory: {err}");
        return None;
    }

    // Each distinct image gets its own file name, so a URL Discord has cached
    // always keeps pointing at the same picture.
    let mut hasher = std::collections::hash_map::DefaultHasher::new();
    data.hash(&mut hasher);
    let filename = format!("{:016x}.{extension}", hasher.finish());
    let destination = art_dir.join(&filename);
    if !destination.is_file() {
        let temporary = art_dir.join(format!(".{filename}.tmp"));
        if let Err(err) = fs::write(&temporary, data) {
            error!("Could not write embedded artwork: {err}");
            return None;
        }
        if let Err(err) = fs::rename(&temporary, &destination) {
            error!("Could not publish embedded artwork: {err}");
            let _ = fs::remove_file(&temporary);
            return None;
        }
    }
    prune_old_art(&art_dir, &filename);

    let url = format!("{}/{filename}", base_url.trim_end_matches('/'));
    info!("Published MPD artwork at {url}");
    Some(url)
}

/// Keep the current cover and the previous one (Discord may still be fetching
/// it); delete older covers.
fn prune_old_art(art_dir: &std::path::Path, current: &str) {
    static PREVIOUS: Mutex<Option<String>> = Mutex::new(None);
    let Ok(mut previous) = PREVIOUS.lock() else { return };
    if previous.as_deref() == Some(current) {
        return;
    }
    let keep_previous = previous.replace(current.to_owned());
    let Ok(entries) = fs::read_dir(art_dir) else { return };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        if name == current || Some(name) == keep_previous.as_deref() {
            continue;
        }
        let is_cover = name.starts_with("cover.")
            || name.split_once('.').is_some_and(|(stem, _)| {
                stem.len() == 16 && stem.bytes().all(|b| b.is_ascii_hexdigit())
            });
        if is_cover {
            let _ = fs::remove_file(entry.path());
        }
    }
}

fn image_extension(data: &[u8], mime: Option<&str>) -> Option<&'static str> {
    let from_mime = mime
        .and_then(|value| value.split(';').next())
        .map(|value| value.trim().to_ascii_lowercase())
        .and_then(|value| match value.as_str() {
            "image/jpeg" | "image/jpg" => Some("jpg"),
            "image/png" => Some("png"),
            "image/webp" => Some("webp"),
            "image/gif" => Some("gif"),
            "image/avif" => Some("avif"),
            _ => None,
        });
    from_mime.or_else(|| {
        if data.starts_with(b"\xFF\xD8\xFF") {
            Some("jpg")
        } else if data.starts_with(b"\x89PNG\r\n\x1A\n") {
            Some("png")
        } else if data.starts_with(b"RIFF") && data.get(8..12).is_some_and(|tag| tag == b"WEBP") {
            Some("webp")
        } else if data.starts_with(b"GIF87a") || data.starts_with(b"GIF89a") {
            Some("gif")
        } else if data.len() >= 12
            && &data[4..8] == b"ftyp"
            && (&data[8..12] == b"avif" || &data[8..12] == b"avis")
        {
            Some("avif")
        } else {
            None
        }
    })
}

'''

anchor = "/// Extracts the formatting tokens from a formatting string"
replace(anchor, HELPERS + anchor, 1, "helper insertion point")

path.write_text(s)
print("Patched main.rs to prefer MPD artwork, cache the image, and keep the MusicBrainz fallback.")
