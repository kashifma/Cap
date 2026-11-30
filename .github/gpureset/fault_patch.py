"""fault_patch.py <repo>: scratch-only, env-gated fault for the gpureset rig. Never part of a PR.

CAP_DIAG_ENCODER_THREAD=hang:<frame>: the Windows Studio screen encoder thread never returns at that frame.
"""
import pathlib, sys

m4s = pathlib.Path(sys.argv[1]) / "crates/recording/src/output_pipeline/win_fragmented_m4s.rs"
old = """                 -> anyhow::Result<()> {
                    let encode_start = std::time::Instant::now();
"""
new = """                 -> anyhow::Result<()> {
                    if let Ok(spec) = std::env::var("CAP_DIAG_ENCODER_THREAD")
                        && let Some((kind, frame)) = spec.split_once(':')
                        && kind == "hang"
                        && frame.parse::<u64>().ok() == Some(*total_frames)
                    {
                        warn!("STOPPROGRESS_DIAG encoder thread hang at frame {}", *total_frames);
                        loop {
                            std::thread::sleep(Duration::from_secs(3600));
                        }
                    }
                    let encode_start = std::time::Instant::now();
"""
text = m4s.read_text()
assert text.count(old) == 1, text.count(old)
m4s.write_text(text.replace(old, new, 1))
print("patched", m4s)
