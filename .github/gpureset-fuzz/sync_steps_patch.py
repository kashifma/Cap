"""Scratch only, never in a PR. Applied after steplog_patch.py and finish_steps_patch.py. Log lines only (each reads a
clock or two flags that already exist; no statement of the tree is moved):
  STEPLOG sync: segment synced            index, sync_us, on (thread name): every durable sync of a finished segment,
                                          during the recording (inline or on the background thread) and at finish
  STEPLOG sync: renamed tmp segment synced  sync_us, on: the sync after a leftover tmp segment is renamed at finish
  STEPLOG sync: manifest file synced      sync_us, on: the file sync inside every manifest write
  STEPLOG finish: bookkeeping thread stopped  waited_us, call_in_flight, request_pending: how long finish waited for
                                          the background bookkeeping thread, whether it was inside a call when finish
                                          asked, and whether a request was still queued for it
The backlog left for Stop is read from the lines themselves: the segment syncs logged after "bookkeeping thread
stopped" by the finishing thread, minus the last segment, which is always synced at finish.
An anchor a tree does not have is skipped and printed. Usage: sync_steps_patch.py <repo root>"""
import sys

p = sys.argv[1] + "/crates/enc-ffmpeg/src/mux/segmented_stream.rs"
s = open(p).read()
done, skipped = [], []
ON = 'on = std::thread::current().name().unwrap_or("unnamed")'


def edit(name, old, new):
    global s
    if s.count(old) != 1:
        skipped.append(f"{name} ({s.count(old)} matches)")
        return
    s = s.replace(old, new)
    done.append(name)


edit("segment sync time",
     """            // manifest still vouches for.
            sync_file(&segment_path);
""",
     """            // manifest still vouches for.
            let steplog_sync = std::time::Instant::now();
            sync_file(&segment_path);
            tracing::info!(
                index,
                sync_us = steplog_sync.elapsed().as_micros() as u64,
                %s,
                "STEPLOG sync: segment synced"
            );
""" % ON)
edit("renamed tmp segment sync time",
     """                        sync_file(&final_path);
""",
     """                        let steplog_sync = std::time::Instant::now();
                        sync_file(&final_path);
                        tracing::info!(
                            sync_us = steplog_sync.elapsed().as_micros() as u64,
                            %s,
                            "STEPLOG sync: renamed tmp segment synced"
                        );
""" % ON)
edit("manifest file sync time",
     """    file.sync_all()?;
""",
     """    let steplog_sync = std::time::Instant::now();
    file.sync_all()?;
    tracing::info!(
        sync_us = steplog_sync.elapsed().as_micros() as u64,
        %s,
        "STEPLOG sync: manifest file synced"
    );
""" % ON)
edit("bookkeeping thread stop: state when asked",
     """            requests.stop = true;
            self.shared.changed.notify_all();
            while !requests.exited {
""",
     """            let steplog_asked = std::time::Instant::now();
            let (steplog_busy, steplog_pending) = (requests.busy, requests.pending);
            requests.stop = true;
            self.shared.changed.notify_all();
            while !requests.exited {
""")
edit("bookkeeping thread stop: waited",
     """            drop(requests);
            if thread.join().is_err() {
""",
     """            drop(requests);
            tracing::info!(
                waited_us = steplog_asked.elapsed().as_micros() as u64,
                call_in_flight = steplog_busy,
                request_pending = steplog_pending,
                "STEPLOG finish: bookkeeping thread stopped"
            );
            if thread.join().is_err() {
""")
open(p, "w").write(s)
print("sync steps applied:", "; ".join(done))
print("sync steps skipped:", "; ".join(skipped) or "none")
