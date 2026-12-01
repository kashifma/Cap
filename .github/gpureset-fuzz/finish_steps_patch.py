"""Scratch only, never in a PR. Applied after steplog_patch.py. Adds finer STEPLOG lines inside the encoder's finish
(flush begins / returned, trailer begins / written, bookkeeping reclaimed, pending tmp files finalized, each segment
file renamed with its attempt number, pending segments flushed, orphaned segments collected, final manifest verified,
manifest finalized), the two muxer lines a tree with the older finish code does not get from steplog_patch.py, and one
line when the encoder thread ends that says how long ago its last frame was queued.
Log lines only, with one declared exception: the last-frame line needs the time of the last frame, so the encoder
thread stores one timestamp per frame in a process-wide atomic (one relaxed store per frame, nothing reads it until the
thread ends). An anchor a tree does not have is skipped and printed.
Usage: finish_steps_patch.py <repo root>"""
import re
import sys

root = sys.argv[1]
done, skipped = [], []


def edit(path, name, pattern, replacement, count=1, regex=False):
    p = root + "/" + path
    s = open(p).read()
    found = len(re.findall(pattern, s)) if regex else s.count(pattern)
    if found != count:
        skipped.append(f"{name} ({found} matches)")
        return
    s = re.sub(pattern, replacement, s) if regex else s.replace(pattern, replacement)
    open(p, "w").write(s)
    done.append(name)


SS = "crates/enc-ffmpeg/src/mux/segmented_stream.rs"
edit(SS, "flush", "                let result = encoder.flush_to(&mut sink);\n",
     """                tracing::info!("STEPLOG finish: flush begins");
                let result = encoder.flush_to(&mut sink);
                tracing::info!("STEPLOG finish: flush returned");
""")
edit(SS, "trailer",
     """        let trailer_result = self.output.write_trailer().inspect_err(|error| {
            tracing::warn!(%error, "Video trailer publication failed");
        });
""",
     """        tracing::info!("STEPLOG finish: trailer begins");
        let trailer_result = self.output.write_trailer().inspect_err(|error| {
            tracing::warn!(%error, "Video trailer publication failed");
        });
        tracing::info!("STEPLOG finish: trailer written");
""")
edit(SS, "bookkeeping reclaimed",
     """        let Some(ledger) = self.bookkeeping.reclaim_within(bookkeeping_limit) else {
            return Err(std::io::Error::from(super::write_behind::StorageStalled).into());
        };
""",
     """        let Some(ledger) = self.bookkeeping.reclaim_within(bookkeeping_limit) else {
            return Err(std::io::Error::from(super::write_behind::StorageStalled).into());
        };
        tracing::info!("STEPLOG finish: bookkeeping reclaimed");
""")
edit(SS, "pending tmp files, pending segments",
     r"(\n\s+)(\w+)\.finalize_pending_tmp_files\(\);\n(\s+)(\w+)\.flush_pending_segments\(\);\n",
     r"""\1\2.finalize_pending_tmp_files();\1tracing::info!("STEPLOG finish: pending tmp files finalized");
\3\4.flush_pending_segments();
\3tracing::info!("STEPLOG finish: pending segments flushed");
""", regex=True)
edit(SS, "orphaned segments",
     r"(\n\s+)(\w+)\.collect_orphaned_segments\(\);\n",
     r"""\1\2.collect_orphaned_segments();\1tracing::info!("STEPLOG finish: orphaned segments collected");
""", regex=True)
edit(SS, "final manifest verified and finalized",
     r"(\n\s+)(\w+)\.finalize_manifest\(([^)\n]*)\)\?;\n",
     r"""\1tracing::info!("STEPLOG finish: final manifest verified, finalizing it");\1\2.finalize_manifest(\3)?;\1tracing::info!("STEPLOG finish: manifest finalized");
""", regex=True)
edit(SS, "each rename",
     """            match std::fs::rename(from, to) {
                Ok(()) => return Ok(()),
""",
     """            match std::fs::rename(from, to) {
                Ok(()) => {
                    tracing::info!(attempt, "STEPLOG finish: segment file renamed");
                    return Ok(());
                }
""")

MUX = "crates/recording/src/output_pipeline/win_fragmented_m4s.rs"
edit(MUX, "muxer: finish begins (older finish code)",
     """    state.close_channel(thread_label);

    let thread_result = state
""",
     """    state.close_channel(thread_label);
    tracing::info!("STEPLOG muxer: finish begins, encoder channel closed");

    let thread_result = state
""")
edit(MUX, "muxer: encoder finish returned (older finish code)",
     """    let finalize_error = state
        .finish_encoder(timestamp, finish_label, health_tx)
        .err();
""",
     """    let finalize_error = state
        .finish_encoder(timestamp, finish_label, health_tx)
        .err();
    tracing::info!("STEPLOG muxer: encoder finish returned");
""")
edit(MUX, "last frame: the helpers",
     """fn finish_encoder_thread(
""",
     """static STEPLOG_LAST_FRAME_US: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

fn steplog_now_us() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |since| since.as_micros() as u64)
}

fn finish_encoder_thread(
""")
edit(MUX, "last frame: stored per frame",
     """                    let encode_start = std::time::Instant::now();

                    let encoded = match encoder.lock() {
""",
     """                    let encode_start = std::time::Instant::now();
                    STEPLOG_LAST_FRAME_US
                        .store(steplog_now_us(), std::sync::atomic::Ordering::Relaxed);

                    let encoded = match encoder.lock() {
""")
edit(MUX, "last frame: logged at the encoder thread's end",
     """                if total_frames > 0 {
                    debug!(
""",
     """                tracing::info!(
                    total_frames,
                    last_frame_us_ago = steplog_now_us().saturating_sub(
                        STEPLOG_LAST_FRAME_US.load(std::sync::atomic::Ordering::Relaxed)
                    ),
                    "STEPLOG encoder: thread ends, time since its last frame was queued"
                );
                if total_frames > 0 {
                    debug!(
""", count=2)

print("finer steps applied:", "; ".join(done))
print("finer steps skipped:", "; ".join(skipped) or "none")
