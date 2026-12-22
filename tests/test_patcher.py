import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHER = ROOT / "patch_source.py"

FIXTURE = '''use std::time::Duration;
async fn f() {
    loop {
        tokio::select! {
            Some(event) = rx.recv() => {
                match event {
                    ServiceEvent::Ready => {
                    },
                    ServiceEvent::Error(err) => {
                        error!("{err}");
                        sleep(Duration::from_secs(IDLE_TIME)).await;
                        service.start();
                    }
                }
            },
        }
    }
    if let Ok((Some(status), current_song)) = mpd.with_client(|client| async move {
        (status, current_song)
    }).await {
        service.update_state(&status, current_song).await;
    }
    if let Ok((Some(status), current_song)) = mpd.with_client(|client| async move {
        (status, current_song)
    }).await {
        service.update_state(&status, current_song).await;
    }
}
fn new() {
        drpc.on_disconnected(|_| {
            info!("discord rpc disconnected");
        });
}
async fn update_state(&mut self, status: &Status, current_song: Option<SongInQueue>) {
        const MAX_BYTES: usize = 128;
        if playing {
    let url = self.album_art_client.get_album_art_url(song).await;
                let res = self.drpc.set_activity(|act| act);
        } else if let Err(why) = self.drpc.clear_activity() {
        }
}
/// Extracts the formatting tokens from a formatting string
'''


class PatcherTests(unittest.TestCase):
    def test_patches_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "main.rs"
            source.write_text(FIXTURE)
            first = subprocess.run([sys.executable, str(PATCHER), str(source)], text=True, capture_output=True)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            patched = source.read_text()
            self.assertEqual(patched.count("service.update_state(&mpd, &status, current_song)"), 3)
            self.assertEqual(patched.count("let url = cover_url(mpd, &mut self.album_art_client, song).await;"), 1)
            self.assertEqual(patched.count("refresh.tick()"), 1)
            self.assertEqual(patched.count("DISCORD_READY.store("), 3)
            self.assertEqual(patched.count("DiscordWatchdog::start()"), 2)
            second = subprocess.run([sys.executable, str(PATCHER), str(source)], text=True, capture_output=True)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertIn("already present and verified", second.stdout)

    def test_refuses_unknown_source_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "main.rs"
            source.write_text("fn main() {}\n")
            before = source.read_text()
            result = subprocess.run([sys.executable, str(PATCHER), str(source)], text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(source.read_text(), before)

    def test_refuses_older_patch_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "main.rs"
            source.write_text(FIXTURE + "fn publish_embedded_art(artwork: Option<(Vec<u8>, Option<String>)>) {}\n")
            before = source.read_text()
            result = subprocess.run([sys.executable, str(PATCHER), str(source)], text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(source.read_text(), before)


class SupervisorTests(unittest.TestCase):
    def test_cloudflare_error_is_not_a_tunnel(self):
        spec = importlib.util.spec_from_file_location("supervisor", ROOT / "supervisor.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        error = 'failed to request quick Tunnel: Post "https://api.trycloudflare.com/tunnel": dial tcp'
        self.assertIsNone(module.TUNNEL_PATTERN.search(error))
        self.assertTrue(module.TUNNEL_PATTERN.search("|  https://some-words-here.trycloudflare.com  |"))


class ArtServerTests(unittest.TestCase):
    def test_only_hashed_cover_names_are_allowed(self):
        spec = importlib.util.spec_from_file_location("art_server", ROOT / "art-server.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(module.ALLOWED.fullmatch("0123456789abcdef.jpg"))
        for name in ["cover.jpg", "../music/song.flac", "0123456789abcdef.flac", "0123456789ABCDEF.jpg", ""]:
            self.assertIsNone(module.ALLOWED.fullmatch(name), name)


if __name__ == "__main__":
    unittest.main()
