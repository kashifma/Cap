"""Scratch only, never in a PR. Adds log lines, and nothing else, around Stop and finish, so that the step that holds
the time of a slow stop can be read from the recorder's own log. Every line is one `tracing::info!` with a message that
starts with STEPLOG, written by the thread that runs the step, through the recorder's normal log writer (stderr).
No statement of the tree is moved, removed or reordered, with one exception that changes no behaviour: the device
question's helper thread releases its device reference by an explicit `drop` at the very end of its closure, where the
reference is released anyway, so that the line after it can say the thread has ended.
The same file is applied to every tree; an anchor that a tree does not have is skipped and printed.
Usage: steplog_patch.py <repo root>"""
import sys

root = sys.argv[1]
done, skipped = [], []


def insert(path, name, anchor, new, where="after", count=1):
    p = root + "/" + path
    s = open(p).read()
    if s.count(anchor) != count:
        skipped.append(f"{name} ({s.count(anchor)} matches)")
        return
    s = s.replace(anchor, {"after": anchor + new, "before": new + anchor, "replace": new}[where])
    open(p, "w").write(s)
    done.append(name)


CORE = "crates/recording/src/output_pipeline/core.rs"
insert(CORE, "pipeline: tasks ended, muxer lock",
       """            let muxer = muxer.lock_owned().await;
            let muxer_res = match &scope {
""",
       """            tracing::info!(tasks_exited, "STEPLOG pipeline: every task ended, taking the muxer");
""", where="before")
insert(CORE, "pipeline: muxer finish returned",
       """            let _ = done_tx.send(resolve_pipeline_completion(res, muxer_res, &stop_signal));
""",
       """            tracing::info!("STEPLOG pipeline: muxer finish returned, sending done");
""", where="before")
insert(CORE, "pipeline: stop waits for done",
       """            match tokio::time::timeout(PIPELINE_STOP_TIMEOUT, self.done_fut.clone()).await {
""",
       """            tracing::info!("STEPLOG pipeline: stop_with_outcome waits for done");
""", where="before")
insert(CORE, "pipeline: device answer read",
       """                #[cfg(windows)]
                screen_stopped_updating_at: self
                    .capture_exit
                    .screen_not_delivering
                    .load(Ordering::Acquire)
                    .then(|| self.video_timestamp_span.capture_end())
                    .flatten(),
""",
       """                #[cfg(windows)]
                screen_stopped_updating_at: {
                    let not_delivering = self
                        .capture_exit
                        .screen_not_delivering
                        .load(Ordering::Acquire);
                    tracing::info!(not_delivering, "STEPLOG pipeline: device answer read");
                    not_delivering
                }
                .then(|| self.video_timestamp_span.capture_end())
                .flatten(),
""", where="replace")

MUX = "crates/recording/src/output_pipeline/win_fragmented_m4s.rs"
insert(MUX, "muxer: finish begins",
       """    let limit = EncoderFinishWait::limit(wait);
    let progress = wait.map(EncoderFinishWait::progress);
    state.close_channel(thread_label);
""",
       """    tracing::info!(thread_label, "STEPLOG muxer: finish begins, encoder channel closed");
""")
insert(MUX, "muxer: encoder thread joined",
       """    let thread_error = match thread_result {
""",
       """    tracing::info!(thread_label, "STEPLOG muxer: encoder thread joined");
""", where="before")
insert(MUX, "muxer: finish_encoder begins and returns",
       """    let finalize_error = state
        .finish_encoder(timestamp, finish_label, health_tx, limit)
        .err();
""",
       """    tracing::info!(thread_label, "STEPLOG muxer: encoder finish returned");
""")
insert(MUX, "muxer: encoder state dropped",
       """            return Ok(Err(error));
        }

        Ok(Ok(()))
""",
       """            return Ok(Err(error));
        }
        tracing::info!("STEPLOG muxer: encoder state dropped, finish done");

        Ok(Ok(()))
""", where="replace", count=2)

WIN = "crates/recording/src/sources/screen_capture/windows.rs"
insert(WIN, "capture: Stop received",
       """                        Ok(VideoControl::Stop(reply)) => {
""",
       """                            info!("STEPLOG capture: Stop received by the capture thread");
""")
insert(WIN, "capture: capturer stopped, Stop answered (trees with the stop-time question)",
       """                            let _ = reply.send(stopped);
                            break;
""",
       """                            info!("STEPLOG capture: capturer stopped");
                            let _ = reply.send(stopped);
                            info!("STEPLOG capture: Stop answered");
                            break;
""", where="replace")
insert(WIN, "capture: capturer stopped and Stop answered (trees without the question)",
       """                            if let Some(mut cap) = capturer.take() {
                                let _ = reply.send(cap.stop().map_err(Into::into));
                            } else {
                                let _ = reply.send(Ok(()));
                            }
""",
       """                            info!("STEPLOG capture: capturer stopped");
                            info!("STEPLOG capture: Stop answered");
""")
insert(WIN, "capture: thread leaving",
       """                drop(drop_guard);

                Ok(())
""",
       """                info!("STEPLOG capture: capture thread leaves its loop");
""", where="before")
insert(WIN, "question: thread spawned",
       """    if let Err(error) = spawned {
        warn!(%error, "Could not ask the screen capture device for its state at stop");
""",
       """    info!("STEPLOG question: helper thread spawned");
""", where="before")
insert(WIN, "question: thread started",
       """            let called = std::time::Instant::now();
            let removed = unsafe { device.GetDeviceRemovedReason() }
""",
       """            info!("STEPLOG question: helper thread started");
""", where="before")
insert(WIN, "question: answer reported",
       """            report(removed.is_none());
""",
       """            info!("STEPLOG question: answer reported");
""")
insert(WIN, "question: thread ended",
       """                None => debug!(
                    call_us,
                    since_stop_request_us, "Screen capture device is present at stop"
                ),
            }
        });
""",
       """                None => debug!(
                    call_us,
                    since_stop_request_us, "Screen capture device is present at stop"
                ),
            }
            drop(device);
            info!("STEPLOG question: helper thread ended, device reference released");
        });
""", where="replace")
insert(WIN, "watch: drop begins",
       """impl Drop for DeviceRemovedWatch {
    fn drop(&mut self) {
        let started = Instant::now();
""",
       """        info!("STEPLOG watch: device-removed watch drop begins");
""")
insert(WIN, "watch: drop ended",
       """        let _ = unsafe { CloseHandle(self.event) };
        debug!(
            unwatch_us = started.elapsed().as_micros() as u64,
            "Capture device removal watch ended"
        );
""",
       """        info!(
            unwatch_us = started.elapsed().as_micros() as u64,
            "STEPLOG watch: device-removed watch drop ended"
        );
""")
insert(WIN, "worker: Stop answered",
       """                                let delivering = worker.answer_stop(d3d_device, frame_scaler);
""",
       """                                info!(delivering, "STEPLOG worker: recovery worker answered Stop");
""")
insert(WIN, "worker: channels closed after the loop",
       """                if worker.take().is_some() {
                    close_capture_channels(&video_tx, &mut error_tx);
                }
""",
       """                info!("STEPLOG capture: worker slot checked, closure-event channel closes with the thread");
""")
insert(WIN, "worker: stop ran",
       """    /// Runs after the capture thread has answered Stop, or has gone.
    fn stop(mut self, progress: &RecoveryProgress, stop: Option<StopWake>) {
""",
       """        info!("STEPLOG worker: recovery worker stop begins");
""")

RET = "crates/enc-ffmpeg/src/video/retired_encoder.rs"
try:
    insert(RET, "release thread: started",
           """                if let Ok(retired) = handed_over.recv() {
                    retired.release(&thread_codec);
                }
""",
           """                tracing::info!("STEPLOG release: release thread ended");
""")
    insert(RET, "release thread: handed over",
           """        PENDING.fetch_add(1, Ordering::SeqCst);
        if let Err(mpsc::SendError(retired)) = self.retired.send(retired) {
""",
           """        tracing::info!("STEPLOG release: failed encoder handed to the release thread");
""", where="before")
except FileNotFoundError:
    skipped.append("release thread lines (no release thread in this tree)")

CLI = "apps/cli/src/record.rs"
insert(CLI, "cli: stopped event",
       """    let recording_meta_exists = completed
        .project_path()
        .join("recording-meta.json")
        .exists();
""",
       """    tracing::info!("STEPLOG cli: recording completed, emitting the stopped event");
""", where="before")

print("applied:", "; ".join(done))
print("skipped:", "; ".join(skipped) or "none")
