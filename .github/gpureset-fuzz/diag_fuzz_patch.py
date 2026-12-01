"""Scratch only, never in a PR. Switches read from the environment by a patched build.

Encoder (only where the tree has the retired-encoder module):
  CAP_DIAG_ENCODER_FAIL_AT=<n>        from the n-th video frame queued in this process on, the encoder returns an encode
      error for every frame and poses as a failed h264_nvenc until it has been replaced with the software encoder.
  CAP_DIAG_ENCODER_FAIL_SLOW_MS=<ms>  each failing frame takes that long to fail.
  CAP_DIAG_RETIRE_HOLD_MS=<ms>|forever  the thread that frees the retired encoder waits that long before the free.
Capture source (Windows):
  CAP_DIAG_REMOVE_DEVICE_AT_MS=<ms>   the capture device of one capture thread is removed that long after the thread
      starts (a copy that runs past its source texture; a software device answers that by removing itself).
  CAP_DIAG_REMOVE_DEVICE_SEGMENT=<k>  which capture thread of the process (1 = first, 2 = the one a resume starts).
  CAP_DIAG_DOUBLE_SOURCE_STOP=1       once Stop has been answered the source is sent a second Stop; the outcome is logged.
  CAP_DIAG_SLOW_DEVICE_STATE_MS=<ms>  the stop-time device question waits that long first (where the tree has it).
Engine example (pause mode):
  FUZZ_SEGMENT_MS=<ms> length of each of the two segments, FUZZ_PAUSE_MS=<ms> length of the pause,
  FUZZ_DOUBLE_STOP=seq|join a second stop after or together with the first. Prints the stop-time notice field where the
  tree has it, and logs at debug level.
Usage: diag_fuzz_patch.py <repo root>"""
import os
import sys

root = sys.argv[1]


def patch(path, edits):
    p = root + "/" + path
    s = open(p).read()
    for old, new in edits:
        assert s.count(old) == 1, (path, s.count(old), old[:90])
        s = s.replace(old, new)
    open(p, "w").write(s)


ONLY_EXAMPLE = os.environ.get("FUZZ_ONLY_EXAMPLE") == "1"

EIO = "ffmpeg::Error::Other {\n                errno: ffmpeg::error::EIO,\n            }"

if ONLY_EXAMPLE:
    print("encoder and capture switches skipped: example only")
elif os.path.exists(root + "/crates/enc-ffmpeg/src/video/retired_encoder.rs"):
    patch(
        "crates/enc-ffmpeg/src/video/retired_encoder.rs",
        [
            (
                """        let started = Instant::now();
        #[cfg(test)]
        if let Some(hold) = hold {
            hold.block();
        }
""",
                """        let started = Instant::now();
        #[cfg(test)]
        if let Some(hold) = hold {
            hold.block();
        }
        diag::hold();
""",
            ),
            (
                """pub(crate) struct RetiredEncoder {
""",
                """pub(crate) mod diag {
    use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};

    static FRAMES: AtomicU64 = AtomicU64::new(0);
    static REPLACED: AtomicBool = AtomicBool::new(false);

    fn number(name: &str) -> Option<u64> {
        std::env::var(name).ok()?.trim().parse().ok()
    }

    pub(crate) fn posing() -> bool {
        number("CAP_DIAG_ENCODER_FAIL_AT").is_some_and(|at| {
            !REPLACED.load(Ordering::SeqCst) && FRAMES.load(Ordering::SeqCst) > at
        })
    }

    pub(crate) fn frame_fails() -> bool {
        let Some(at) = number("CAP_DIAG_ENCODER_FAIL_AT") else {
            return false;
        };
        if REPLACED.load(Ordering::SeqCst) {
            return false;
        }
        let frame = FRAMES.fetch_add(1, Ordering::SeqCst);
        if frame < at {
            return false;
        }
        if let Some(ms) = number("CAP_DIAG_ENCODER_FAIL_SLOW_MS") {
            std::thread::sleep(std::time::Duration::from_millis(ms));
        }
        tracing::warn!(frame, "DIAG encoder frame failed");
        true
    }

    pub(crate) fn replaced() {
        if posing() {
            REPLACED.store(true, Ordering::SeqCst);
            tracing::warn!("DIAG posed hardware encoder replaced");
        }
    }

    pub(crate) fn hold() {
        match std::env::var("CAP_DIAG_RETIRE_HOLD_MS").as_deref() {
            Ok("forever") => {
                tracing::warn!("DIAG retired encoder held forever");
                loop {
                    std::thread::park();
                }
            }
            Ok(ms) => {
                if let Ok(ms) = ms.trim().parse::<u64>() {
                    tracing::warn!(ms, "DIAG retired encoder held");
                    std::thread::sleep(std::time::Duration::from_millis(ms));
                }
            }
            Err(_) => {}
        }
    }
}

pub(crate) struct RetiredEncoder {
""",
            ),
        ],
    )
    patch(
        "crates/enc-ffmpeg/src/video/h264.rs",
        [
            (
                """    pub fn is_hardware(&self) -> bool {
        #[cfg(test)]
        if self.injected_failure.is_some() {
            return true;
        }
""",
                """    pub fn is_hardware(&self) -> bool {
        #[cfg(test)]
        if self.injected_failure.is_some() {
            return true;
        }
        #[cfg(windows)]
        if retired_encoder::diag::posing() {
            return true;
        }
""",
            ),
            (
                """        #[cfg(windows)]
        if let Some(release) = self.release_thread_for_failed_encoder() {
            self.install_software_retiring(opened, release);
            return Ok(());
        }
""",
                """        #[cfg(windows)]
        if let Some(release) = self.release_thread_for_failed_encoder() {
            retired_encoder::diag::replaced();
            self.install_software_retiring(opened, release);
            return Ok(());
        }
""",
            ),
            (
                """        #[cfg(test)]
        if let Some(codec) = self.injected_failure.and_then(|failure| failure.posing_as) {
            return codec.to_owned();
        }
        self.codec_name()
""",
                """        #[cfg(test)]
        if let Some(codec) = self.injected_failure.and_then(|failure| failure.posing_as) {
            return codec.to_owned();
        }
        if retired_encoder::diag::posing() {
            return "h264_nvenc".to_owned();
        }
        self.codec_name()
""",
            ),
            (
                """        #[cfg(test)]
        if let Some(error) = self.injected_codec_failure() {
            return Err(QueueFrameError::Encode(error));
        }
""",
                """        #[cfg(test)]
        if let Some(error) = self.injected_codec_failure() {
            return Err(QueueFrameError::Encode(error));
        }
        #[cfg(windows)]
        if retired_encoder::diag::frame_fails() {
            return Err(QueueFrameError::Encode(ffmpeg::Error::Other {
                errno: ffmpeg::error::EIO,
            }));
        }
""",
            ),
            (
                """        #[cfg(test)]
        if let Some(failure) = &self.injected_failure
            && failure.frames_until_failure == 0
        {
            return Err(failure.error);
        }
        self.base.process_eof(output, &mut self.encoder)
""",
                """        #[cfg(test)]
        if let Some(failure) = &self.injected_failure
            && failure.frames_until_failure == 0
        {
            return Err(failure.error);
        }
        #[cfg(windows)]
        if retired_encoder::diag::posing() {
            tracing::warn!("DIAG posed hardware encoder fails its flush");
            return Err(ffmpeg::Error::Other {
                errno: ffmpeg::error::EIO,
            });
        }
        self.base.process_eof(output, &mut self.encoder)
""",
            ),
        ],
    )
    print("encoder diag ok")
elif os.environ.get("FUZZ_POSE_ENCODER_WITHOUT_RELEASE_THREAD") == "1":
    # A tree without the release thread: the same failing-frames switch, kept in h264.rs. The replaced encoder is
    # freed where this tree frees it, inline on the encoder thread; there is no hold.
    patch(
        "crates/enc-ffmpeg/src/video/h264.rs",
        [
            (
                """pub struct ConversionRequirements {
""",
                """#[cfg(windows)]
mod diag {
    use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};

    static FRAMES: AtomicU64 = AtomicU64::new(0);
    static REPLACED: AtomicBool = AtomicBool::new(false);

    fn number(name: &str) -> Option<u64> {
        std::env::var(name).ok()?.trim().parse().ok()
    }

    pub(super) fn posing() -> bool {
        number("CAP_DIAG_ENCODER_FAIL_AT").is_some_and(|at| {
            !REPLACED.load(Ordering::SeqCst) && FRAMES.load(Ordering::SeqCst) > at
        })
    }

    pub(super) fn frame_fails() -> bool {
        let Some(at) = number("CAP_DIAG_ENCODER_FAIL_AT") else {
            return false;
        };
        if REPLACED.load(Ordering::SeqCst) {
            return false;
        }
        let frame = FRAMES.fetch_add(1, Ordering::SeqCst);
        if frame < at {
            return false;
        }
        if let Some(ms) = number("CAP_DIAG_ENCODER_FAIL_SLOW_MS") {
            std::thread::sleep(std::time::Duration::from_millis(ms));
        }
        tracing::warn!(frame, "DIAG encoder frame failed");
        true
    }

    pub(super) fn replaced() {
        if posing() {
            REPLACED.store(true, Ordering::SeqCst);
            tracing::warn!("DIAG posed hardware encoder replaced");
        }
    }
}

pub struct ConversionRequirements {
""",
            ),
            (
                """    pub fn is_hardware(&self) -> bool {
        #[cfg(test)]
        if self.injected_failure.is_some() {
            return true;
        }
""",
                """    pub fn is_hardware(&self) -> bool {
        #[cfg(test)]
        if self.injected_failure.is_some() {
            return true;
        }
        #[cfg(windows)]
        if diag::posing() {
            return true;
        }
""",
            ),
            (
                """        let opened = builder.open_software(self.output_width, self.output_height)?;
        self.install_software(opened);
        Ok(())
""",
                """        let opened = builder.open_software(self.output_width, self.output_height)?;
        #[cfg(windows)]
        diag::replaced();
        self.install_software(opened);
        Ok(())
""",
            ),
            (
                """        #[cfg(test)]
        if let Some(error) = self.injected_codec_failure() {
            return Err(QueueFrameError::Encode(error));
        }
""",
                """        #[cfg(test)]
        if let Some(error) = self.injected_codec_failure() {
            return Err(QueueFrameError::Encode(error));
        }
        #[cfg(windows)]
        if diag::frame_fails() {
            return Err(QueueFrameError::Encode(ffmpeg::Error::Other {
                errno: ffmpeg::error::EIO,
            }));
        }
""",
            ),
            (
                """        #[cfg(test)]
        if let Some(failure) = &self.injected_failure
            && failure.frames_until_failure == 0
        {
            return Err(failure.error);
        }
        self.base.process_eof(output, &mut self.encoder)
""",
                """        #[cfg(test)]
        if let Some(failure) = &self.injected_failure
            && failure.frames_until_failure == 0
        {
            return Err(failure.error);
        }
        #[cfg(windows)]
        if diag::posing() {
            tracing::warn!("DIAG posed hardware encoder fails its flush");
            return Err(ffmpeg::Error::Other {
                errno: ffmpeg::error::EIO,
            });
        }
        self.base.process_eof(output, &mut self.encoder)
""",
            ),
        ],
    )
    print("encoder diag ok (tree without a release thread: switch in h264.rs, free inline)")
else:
    print("encoder diag skipped: no retired-encoder module in this tree")

w = "crates/recording/src/sources/screen_capture/windows.rs"
ws = open(root + "/" + w).read()
edits = [] if ONLY_EXAMPLE else [
    (
        """                let mut error_tx = error_tx;
                let mut d3d_device = d3d_device;
""",
        """                let mut error_tx = error_tx;
                let mut d3d_device = d3d_device;
                diag_arm_device_removal(&d3d_device);
""",
    ),
    (
        """    fn stop(&mut self) -> futures::future::BoxFuture<'_, anyhow::Result<()>> {
        let (tx, rx) = oneshot::channel();
        let _ = self.ctrl_tx.send(VideoControl::Stop(tx));

        async {
            rx.await??;
            Ok(())
        }
        .boxed()
    }
""",
        """    fn stop(&mut self) -> futures::future::BoxFuture<'_, anyhow::Result<()>> {
        let (tx, rx) = oneshot::channel();
        let _ = self.ctrl_tx.send(VideoControl::Stop(tx));
        let diag_ctrl = self.ctrl_tx.clone();

        async move {
            let first = rx.await;
            if std::env::var_os("CAP_DIAG_DOUBLE_SOURCE_STOP").is_some() {
                let (again, answer) = oneshot::channel();
                let sent = diag_ctrl.try_send(VideoControl::Stop(again)).is_ok();
                let answer = tokio::time::timeout(Duration::from_secs(3), answer).await;
                let outcome = match answer {
                    Err(_) => "no answer in 3 s",
                    Ok(Err(_)) => "dropped unanswered",
                    Ok(Ok(Ok(()))) => "answered ok",
                    Ok(Ok(Err(_))) => "answered with an error",
                };
                warn!(sent, outcome, "DIAG second source stop");
            }
            first??;
            Ok(())
        }
        .boxed()
    }
""",
    ),
    (
        """#[derive(Debug, Clone, thiserror::Error)]
pub enum StartCapturingError {
""",
        """static DIAG_CAPTURE_THREADS: AtomicU32 = AtomicU32::new(0);

fn diag_arm_device_removal(device: &ID3D11Device) {
    let index = DIAG_CAPTURE_THREADS.fetch_add(1, atomic::Ordering::AcqRel) + 1;
    let number = |name: &str| {
        std::env::var(name)
            .ok()
            .and_then(|value| value.trim().parse::<u64>().ok())
    };
    let Some(ms) = number("CAP_DIAG_REMOVE_DEVICE_AT_MS") else {
        return;
    };
    if u64::from(index) != number("CAP_DIAG_REMOVE_DEVICE_SEGMENT").unwrap_or(1) {
        return;
    }
    let device = device.clone();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(ms));
        let removed = diag_remove_device(&device);
        warn!(index, ms, removed, "DIAG capture device removal attempted");
    });
}

fn diag_remove_device(device: &ID3D11Device) -> bool {
    let texture = |width: u32, height: u32| {
        let mut texture = None;
        unsafe {
            device.CreateTexture2D(
                &D3D11_TEXTURE2D_DESC {
                    Width: width,
                    Height: height,
                    MipLevels: 1,
                    ArraySize: 1,
                    Format: ::windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT_B8G8R8A8_UNORM,
                    SampleDesc: DXGI_SAMPLE_DESC {
                        Count: 1,
                        Quality: 0,
                    },
                    Usage: D3D11_USAGE_DEFAULT,
                    BindFlags: D3D11_BIND_SHADER_RESOURCE.0 as u32,
                    CPUAccessFlags: 0,
                    MiscFlags: 0,
                },
                None,
                Some(&mut texture),
            )
        }
        .ok()
        .and(texture)
    };
    let (Some(source), Some(target)) = (texture(16, 16), texture(64, 64)) else {
        return false;
    };
    let Ok(context) = (unsafe { device.GetImmediateContext() }) else {
        return false;
    };
    unsafe {
        context.CopySubresourceRegion(
            &target,
            0,
            0,
            0,
            0,
            &source,
            0,
            Some(&D3D11_BOX {
                left: 0,
                top: 0,
                front: 0,
                right: 64,
                bottom: 64,
                back: 1,
            }),
        );
        context.Flush();
    }
    unsafe { device.GetDeviceRemovedReason() }.is_err()
}

#[derive(Debug, Clone, thiserror::Error)]
pub enum StartCapturingError {
""",
    ),
]
slow_old = """            let called = std::time::Instant::now();
            let removed = unsafe { device.GetDeviceRemovedReason() }
"""
if ONLY_EXAMPLE:
    pass
elif slow_old in ws:
    edits.append(
        (
            slow_old,
            """            if let Some(ms) = std::env::var("CAP_DIAG_SLOW_DEVICE_STATE_MS")
                .ok()
                .and_then(|value| value.trim().parse::<u64>().ok())
            {
                std::thread::sleep(Duration::from_millis(ms));
            }
            let called = std::time::Instant::now();
            let removed = unsafe { device.GetDeviceRemovedReason() }
""",
        )
    )
    print("stop-time question diag ok")
else:
    print("stop-time question diag skipped: not in this tree")
patch(w, edits)
print("capture diag ok")

e = "crates/recording/examples/recording-benchmark.rs"
notice = "screen_stopped_updating_at" in open(root + "/crates/recording/src/studio_recording.rs").read()
report = (
    """    match &first {
        Ok(completed) => println!(
            "FUZZ first stop: ok, screen stopped updating at {:?}",
            completed.screen_stopped_updating_at
        ),
        Err(error) => println!("FUZZ first stop: err {error}"),
    }
"""
    if notice
    else """    match &first {
        Ok(_) => println!("FUZZ first stop: ok, no notice field in this tree"),
        Err(error) => println!("FUZZ first stop: err {error}"),
    }
"""
)
patch(
    e,
    [
        ('std::env::set_var("RUST_LOG", "info")', 'std::env::set_var("RUST_LOG", "debug")'),
        (
            """    let segment_duration = duration_secs / 4;

    println!("Recording segment 1...");
    tokio::time::sleep(Duration::from_secs(segment_duration)).await;
""",
            """    let fuzz_ms = |name: &str, default: u64| {
        std::env::var(name)
            .ok()
            .and_then(|value| value.trim().parse::<u64>().ok())
            .unwrap_or(default)
    };
    let segment = Duration::from_millis(fuzz_ms("FUZZ_SEGMENT_MS", duration_secs / 4 * 1000));
    let pause = Duration::from_millis(fuzz_ms("FUZZ_PAUSE_MS", 1000));

    println!("Recording segment 1...");
    tokio::time::sleep(segment).await;
""",
        ),
        (
            """    handle.resume().await?;
    println!("Resume took: {:?}", resume_start.elapsed());
""",
            """    match handle.resume().await {
        Ok(()) => println!("Resume took: {:?}", resume_start.elapsed()),
        Err(error) => println!("FUZZ resume: err {error}"),
    }
""",
        ),
        (
            """    println!("Pause took: {:?}", pause_start.elapsed());

    tokio::time::sleep(Duration::from_secs(1)).await;
""",
            """    println!("Pause took: {:?}", pause_start.elapsed());

    tokio::time::sleep(pause).await;
""",
        ),
        (
            """    println!("Recording segment 2...");
    tokio::time::sleep(Duration::from_secs(segment_duration)).await;

    println!("Stopping...");
    let stop_start = Instant::now();
    let _ = handle.stop().await?;
    println!("Stop took: {:?}", stop_start.elapsed());
""",
            """    println!("Recording segment 2...");
    tokio::time::sleep(segment).await;

    println!("Stopping...");
    let stop_start = Instant::now();
    let double = std::env::var("FUZZ_DOUBLE_STOP").unwrap_or_default();
    let (first, second) = if double == "join" {
        let (first, second) = tokio::join!(handle.stop(), handle.stop());
        (first, Some(second))
    } else {
        (handle.stop().await, None)
    };
    println!("Stop took: {:?}", stop_start.elapsed());
"""
            + report
            + """    let second = match (second, double.as_str()) {
        (Some(second), _) => Some(second),
        (None, "seq") => {
            let again = Instant::now();
            let second = handle.stop().await;
            println!("FUZZ second stop took: {:?}", again.elapsed());
            Some(second)
        }
        _ => None,
    };
    match &second {
        Some(Ok(_)) => println!("FUZZ second stop: ok"),
        Some(Err(error)) => println!("FUZZ second stop: err {error}"),
        None => {}
    }
    println!("FUZZ project: {}", dir.path().display());
    if let Err(error) = first {
        std::mem::forget(dir);
        return Err(error.into());
    }
""",
        ),
    ],
)
print("example diag ok")
