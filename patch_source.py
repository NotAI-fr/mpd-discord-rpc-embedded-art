#!/usr/bin/env python3
"""Apply the embedded-art patch to mpd-discord-rpc/src/main.rs.

Every edit is an exact text replacement that must match the expected number of
times. If upstream changes shape, the patcher stops without writing anything.
"""
from pathlib import Path
import sys

MARKER = "fn upload_cover("

if len(sys.argv) != 2:
    raise SystemExit(f"Usage: {sys.argv[0]} /path/to/mpd-discord-rpc/src/main.rs")

path = Path(sys.argv[1])
if not path.is_file():
    raise SystemExit(f"Source file not found: {path}")
s = path.read_text()

OLD_PATCH_MARKERS = ("fn publish_embedded_art(", "MPD_DISCORD_RPC_ART_BASE_URL")
if MARKER in s or "fn embedded_art_url(" in s or any(m in s for m in OLD_PATCH_MARKERS):
    if MARKER in s and not any(m in s for m in OLD_PATCH_MARKERS):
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
    "let url = match embedded_art_url(mpd, &song.url).await {\n"
    "                    Some(url) => Some(url),\n"
    "                    None => self.album_art_client.get_album_art_url(song).await,\n"
    "                };",
    1,
    "MusicBrainz artwork lookup",
)

HELPERS = r"""/// Last song we looked up embedded art for, and the URL we got (if any).
/// MPD sends events for pause, seek and queue edits too; this avoids re-reading
/// and re-uploading the same cover every time.
static LAST_ART: Mutex<Option<(String, Option<String>)>> = Mutex::new(None);

async fn embedded_art_url(mpd: &MultiHostClient, song_uri: &str) -> Option<String> {
    if std::env::var("MPD_DISCORD_RPC_EMBEDDED_ART").is_ok_and(|value| value == "0") {
        return None;
    }
    if let Some((key, url)) = LAST_ART.lock().ok()?.as_ref() {
        if key == song_uri {
            return url.clone();
        }
    }

    let uri = song_uri.to_owned();
    let art = match mpd.with_client(|client| async move { client.album_art(&uri).await }).await {
        Ok(Ok(art)) => art,
        Ok(Err(err)) => {
            debug!("MPD artwork lookup failed: {err:?}");
            None
        }
        Err(err) => {
            debug!("MPD artwork lookup failed: {err:?}");
            None
        }
    };
    let url = match art {
        Some((data, mime)) => {
            let url = upload_cover(&data, mime.as_deref()).await;
            if url.is_none() {
                // Don't remember a failed upload; try again on the next event.
                return None;
            }
            url
        }
        None => None,
    };
    if let Ok(mut last) = LAST_ART.lock() {
        *last = Some((song_uri.to_owned(), url.clone()));
    }
    url
}

/// Temporary image hosts, tried in order. Discord can only show a cover from a
/// public https URL, so the cover is uploaded once and the link is reused until
/// shortly before it expires.
struct UploadHost {
    name: &'static str,
    url: &'static str,
    fields: &'static [(&'static str, &'static str)],
    file_field: &'static str,
    json: bool,
    lifetime_hours: u64,
}

const UPLOAD_HOSTS: &[UploadHost] = &[
    UploadHost {
        name: "litterbox.catbox.moe",
        url: "https://litterbox.catbox.moe/resources/internals/api.php",
        fields: &[("reqtype", "fileupload"), ("time", "72h")],
        file_field: "fileToUpload",
        json: false,
        lifetime_hours: 72,
    },
    // Permanent host from the same people as litterbox. Covers stay up, so
    // each cover is only ever uploaded once.
    UploadHost {
        name: "catbox.moe",
        url: "https://catbox.moe/user/api.php",
        fields: &[("reqtype", "fileupload")],
        file_field: "fileToUpload",
        json: false,
        lifetime_hours: 24 * 365 * 10,
    },
    UploadHost {
        name: "uguu.se",
        url: "https://uguu.se/upload",
        fields: &[],
        file_field: "files[]",
        json: true,
        lifetime_hours: 3,
    },
];

#[derive(serde::Deserialize)]
struct UguuResponse {
    files: Vec<UguuFile>,
}

#[derive(serde::Deserialize)]
struct UguuFile {
    url: String,
}

/// Uploaded covers: content hash -> (URL, expiry as unix seconds).
static UPLOADS: Mutex<Option<std::collections::HashMap<String, (String, u64)>>> = Mutex::new(None);

fn unix_now() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_secs())
}

fn uploads_file() -> Option<PathBuf> {
    std::env::var_os("MPD_DISCORD_RPC_ART_DIR")
        .map(PathBuf::from)
        .or_else(|| {
            std::env::var_os("HOME")
                .map(|home| PathBuf::from(home).join(".cache/mpd-discord-rpc-art"))
        })
        .map(|dir| dir.join("uploads.tsv"))
}

fn with_uploads<T>(f: impl FnOnce(&mut std::collections::HashMap<String, (String, u64)>) -> T) -> Option<T> {
    let mut guard = UPLOADS.lock().ok()?;
    let uploads = guard.get_or_insert_with(|| {
        let mut map = std::collections::HashMap::new();
        if let Some(text) = uploads_file().and_then(|path| fs::read_to_string(path).ok()) {
            for line in text.lines() {
                let mut parts = line.split('\t');
                if let (Some(hash), Some(url), Some(expires)) = (parts.next(), parts.next(), parts.next()) {
                    if let Ok(expires) = expires.parse() {
                        map.insert(hash.to_owned(), (url.to_owned(), expires));
                    }
                }
            }
        }
        map
    });
    Some(f(uploads))
}

fn save_uploads(uploads: &std::collections::HashMap<String, (String, u64)>) {
    let Some(path) = uploads_file() else { return };
    if let Some(dir) = path.parent() {
        let _ = fs::create_dir_all(dir);
    }
    let text: String = uploads
        .iter()
        .map(|(hash, (url, expires))| format!("{hash}\t{url}\t{expires}\n"))
        .collect();
    let temporary = path.with_extension("tmp");
    if fs::write(&temporary, text).and_then(|_| fs::rename(&temporary, &path)).is_err() {
        error!("Could not save the uploaded-cover list to {}", path.display());
    }
}

async fn upload_cover(data: &[u8], mime: Option<&str>) -> Option<String> {
    let (extension, content_type) = image_type(data, mime)?;
    let mut hasher = std::collections::hash_map::DefaultHasher::new();
    data.hash(&mut hasher);
    let hash = format!("{:016x}", hasher.finish());

    // Reuse a previous upload unless it expires within the hour.
    let now = unix_now();
    let cached = with_uploads(|uploads| {
        uploads.retain(|_, (_, expires)| *expires > now + 3600);
        uploads.get(&hash).map(|(url, _)| url.clone())
    })
    .flatten();
    if let Some(url) = cached {
        debug!("Reusing uploaded cover {url}");
        return Some(url);
    }

    static CLIENT: std::sync::OnceLock<Option<reqwest::Client>> = std::sync::OnceLock::new();
    let client = CLIENT
        .get_or_init(|| {
            reqwest::Client::builder()
                .user_agent(concat!("mpd-discord-rpc-embedded-art (", env!("CARGO_PKG_NAME"), "/", env!("CARGO_PKG_VERSION"), ")"))
                .timeout(Duration::from_secs(15))
                .build()
                .ok()
        })
        .as_ref()?;

    let boundary = format!("mpd-discord-rpc-art-{hash}");
    let mut base = Vec::new();
    for host in UPLOAD_HOSTS {
        base.clear();
        for (name, value) in host.fields {
            base.extend_from_slice(
                format!("--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n")
                    .as_bytes(),
            );
        }
        base.extend_from_slice(
            format!(
                "--{boundary}\r\nContent-Disposition: form-data; name=\"{}\"; filename=\"cover.{extension}\"\r\nContent-Type: {content_type}\r\n\r\n",
                host.file_field
            )
            .as_bytes(),
        );
        base.extend_from_slice(data);
        base.extend_from_slice(format!("\r\n--{boundary}--\r\n").as_bytes());

        let response = client
            .post(host.url)
            .header("Content-Type", format!("multipart/form-data; boundary={boundary}"))
            .body(base.clone())
            .send()
            .await
            .and_then(|r| r.error_for_status());
        let url = match response {
            Ok(response) if host.json => response
                .json::<UguuResponse>()
                .await
                .ok()
                .and_then(|r| r.files.into_iter().next())
                .map(|f| f.url),
            Ok(response) => response.text().await.ok().map(|t| t.trim().to_owned()),
            Err(err) => {
                error!("Cover upload to {} failed: {err}", host.name);
                continue;
            }
        };
        match url {
            Some(url) if url.starts_with("https://") => {
                info!("Uploaded cover to {}: {url}", host.name);
                let expires = now + host.lifetime_hours * 3600;
                with_uploads(|uploads| {
                    uploads.insert(hash.clone(), (url.clone(), expires));
                    save_uploads(uploads);
                });
                return Some(url);
            }
            other => error!("Cover upload to {} gave an unexpected reply: {other:?}", host.name),
        }
    }
    error!("All cover uploads failed; falling back to the online cover lookup");
    None
}

fn image_type(data: &[u8], mime: Option<&str>) -> Option<(&'static str, &'static str)> {
    let from_mime = mime
        .and_then(|value| value.split(';').next())
        .map(|value| value.trim().to_ascii_lowercase())
        .and_then(|value| match value.as_str() {
            "image/jpeg" | "image/jpg" => Some(("jpg", "image/jpeg")),
            "image/png" => Some(("png", "image/png")),
            "image/webp" => Some(("webp", "image/webp")),
            "image/gif" => Some(("gif", "image/gif")),
            _ => None,
        });
    from_mime.or_else(|| {
        if data.starts_with(b"\xFF\xD8\xFF") {
            Some(("jpg", "image/jpeg"))
        } else if data.starts_with(b"\x89PNG\r\n\x1A\n") {
            Some(("png", "image/png"))
        } else if data.starts_with(b"RIFF") && data.get(8..12).is_some_and(|tag| tag == b"WEBP") {
            Some(("webp", "image/webp"))
        } else if data.starts_with(b"GIF87a") || data.starts_with(b"GIF89a") {
            Some(("gif", "image/gif"))
        } else {
            None
        }
    })
}

"""

anchor = "/// Extracts the formatting tokens from a formatting string"
replace(anchor, HELPERS + anchor, 1, "helper insertion point")

path.write_text(s)
print("Patched main.rs to upload the MPD cover, reuse uploads, and keep the MusicBrainz fallback.")
