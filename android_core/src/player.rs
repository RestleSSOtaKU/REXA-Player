use crate::capture::PcmRing;
use crate::hrir::{
    apply_hf_extension_spectra, apply_tonal_curve, build_spectra, build_tonal_curve, clamp_spectra,
    HrirBank,
};
use hrtf_core::{hrtf_engine_set_params, DspParams, HrtfEngine};
use std::fs::File;
use std::io::{Seek, SeekFrom, Write};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

#[cfg(target_os = "android")]
use oboe::{
    AudioOutputCallback, AudioOutputStreamSafe, AudioStream, AudioStreamAsync, AudioStreamBase,
    AudioStreamBuilder, AudioStreamSafe, DataCallbackResult, Output, PerformanceMode, SharingMode,
    Stereo,
};
#[cfg(target_os = "android")]
use std::ffi::CString;
#[cfg(target_os = "android")]
use std::os::raw::c_char;

#[cfg(target_os = "android")]
extern "C" {
    fn __android_log_print(prio: i32, tag: *const c_char, fmt: *const c_char, ...) -> i32;
}

pub const BLOCK_FRAMES: usize = 4096;
pub const FFT_SIZE: usize = 8192;
const MAX_RENDER_FRAMES: usize = BLOCK_FRAMES * 8;
const DEFAULT_SAMPLE_RATE: u32 = 48_000;
const PEAK_CEILING: f32 = 0.94406; // -0.5 dBFS, same as desktop Hard Clip mode
const TRIM_RELEASE_PER_BLOCK: f32 = 1.015;

#[cfg(target_os = "android")]
fn rexa_log(message: &str) {
    let tag = CString::new("REXA").unwrap();
    let fmt = CString::new("%s").unwrap();
    let msg = CString::new(message).unwrap_or_else(|_| CString::new("REXA log").unwrap());
    unsafe {
        __android_log_print(4, tag.as_ptr(), fmt.as_ptr(), msg.as_ptr());
    }
}

#[cfg(not(target_os = "android"))]
fn rexa_log(message: &str) {
    eprintln!("[REXA] {message}");
}

fn default_params() -> DspParams {
    DspParams {
        volume: 0.44,
        bass_db: 0.0,
        treble_db: 0.0,
        tonal_match: true,
        bypass: false,
        bit_perfect: false,
        // Rust must report true peaks so the host limiter can see them.
        hard_clip: false,
    }
}

struct RingBuffer {
    data: Vec<f32>,
    read: usize,
    write: usize,
    len: usize,
}

impl RingBuffer {
    fn new(frames: usize) -> Self {
        Self {
            data: vec![0.0; frames * 2],
            read: 0,
            write: 0,
            len: 0,
        }
    }

    fn capacity_frames(&self) -> usize {
        self.data.len() / 2
    }

    fn clear(&mut self) {
        self.read = 0;
        self.write = 0;
        self.len = 0;
    }

    fn push(&mut self, src: &[f32]) {
        let cap = self.capacity_frames();
        let frames = src.len() / 2;
        let take = frames.min(cap - self.len);
        for i in 0..take {
            let w = (self.write + i) % cap;
            self.data[w * 2] = src[i * 2];
            self.data[w * 2 + 1] = src[i * 2 + 1];
        }
        self.write = (self.write + take) % cap;
        self.len += take;
    }

    fn push_frames(&mut self, src: &[(f32, f32)]) {
        let cap = self.capacity_frames();
        let take = src.len().min(cap - self.len);
        for i in 0..take {
            let w = (self.write + i) % cap;
            self.data[w * 2] = src[i].0;
            self.data[w * 2 + 1] = src[i].1;
        }
        self.write = (self.write + take) % cap;
        self.len += take;
    }

    fn pop(&mut self, dst: &mut [(f32, f32)]) -> usize {
        let cap = self.capacity_frames();
        let take = dst.len().min(self.len);
        for i in 0..take {
            let r = (self.read + i) % cap;
            dst[i] = (self.data[r * 2], self.data[r * 2 + 1]);
        }
        self.read = (self.read + take) % cap;
        self.len -= take;
        take
    }
}

/// Debug-only tap on the exact stereo frames handed to Oboe. It records the
/// post-DSP/post-limiter stream (not a user-facing export feature).
struct DebugSink {
    buffer: Mutex<RingBuffer>,
    wake: Condvar,
    active: AtomicBool,
    dropped: AtomicU64,
}

impl DebugSink {
    fn new(frames: usize) -> Self {
        Self {
            buffer: Mutex::new(RingBuffer::new(frames)),
            wake: Condvar::new(),
            active: AtomicBool::new(false),
            dropped: AtomicU64::new(0),
        }
    }

    fn capture(&self, frames: &[(f32, f32)]) {
        if !self.active.load(Ordering::Acquire) {
            return;
        }
        if let Ok(mut ring) = self.buffer.lock() {
            let before = ring.len;
            ring.push_frames(frames);
            if ring.len - before != frames.len() {
                self.dropped
                    .fetch_add((frames.len() - (ring.len - before)) as u64, Ordering::Relaxed);
            }
        }
        self.wake.notify_one();
    }
}

fn write_wav_header(file: &mut File, sample_rate: u32) -> std::io::Result<()> {
    file.write_all(b"RIFF")?;
    file.write_all(&36u32.to_le_bytes())?;
    file.write_all(b"WAVEfmt ")?;
    file.write_all(&16u32.to_le_bytes())?;
    file.write_all(&1u16.to_le_bytes())?; // PCM
    file.write_all(&2u16.to_le_bytes())?; // stereo
    file.write_all(&sample_rate.to_le_bytes())?;
    file.write_all(&(sample_rate * 4).to_le_bytes())?; // byte rate
    file.write_all(&4u16.to_le_bytes())?; // block align
    file.write_all(&16u16.to_le_bytes())?; // bits per sample
    file.write_all(b"data")?;
    file.write_all(&0u32.to_le_bytes())
}

fn patch_wav_size(file: &mut File, data_bytes: u32) -> std::io::Result<()> {
    file.seek(SeekFrom::Start(4))?;
    file.write_all(&(36u32 + data_bytes).to_le_bytes())?;
    file.seek(SeekFrom::Start(40))?;
    file.write_all(&data_bytes.to_le_bytes())?;
    file.seek(SeekFrom::End(0))?;
    file.flush()
}

fn debug_writer_loop(
    sink: Arc<DebugSink>,
    path: String,
    sample_rate: u32,
) -> std::io::Result<()> {
    let mut file = File::create(&path)?;
    write_wav_header(&mut file, sample_rate)?;

    let mut frames = vec![(0.0f32, 0.0f32); 4096];
    let mut pcm = vec![0u8; frames.len() * 4];
    let mut total_bytes = 0u64;

    loop {
        let got = {
            let mut ring = match sink.buffer.lock() {
                Ok(ring) => ring,
                Err(_) => break,
            };
            if ring.len == 0 {
                if !sink.active.load(Ordering::Acquire) {
                    break;
                }
                let (guard, _) = match sink.wake.wait_timeout(ring, Duration::from_millis(100)) {
                    Ok(result) => result,
                    Err(_) => break,
                };
                ring = guard;
                if ring.len == 0 && !sink.active.load(Ordering::Acquire) {
                    break;
                }
            }
            ring.pop(&mut frames)
        };

        if got > 0 {
            for i in 0..got {
                let l = frames[i].0.clamp(-1.0, 1.0);
                let r = frames[i].1.clamp(-1.0, 1.0);
                let li = if l < 0.0 { l * 32768.0 } else { l * 32767.0 } as i16;
                let ri = if r < 0.0 { r * 32768.0 } else { r * 32767.0 } as i16;
                pcm[i * 4..i * 4 + 2].copy_from_slice(&li.to_le_bytes());
                pcm[i * 4 + 2..i * 4 + 4].copy_from_slice(&ri.to_le_bytes());
            }
            file.write_all(&pcm[..got * 4])?;
            total_bytes += (got * 4) as u64;
            sink.wake.notify_one();
        }
    }

    patch_wav_size(&mut file, total_bytes.min(u32::MAX as u64) as u32)?;
    let dropped = sink.dropped.load(Ordering::Relaxed);
    if dropped > 0 {
        rexa_log(&format!("debug recorder dropped {dropped} frames (ring full)"));
    }
    rexa_log(&format!("debug recording written to {path} ({total_bytes} bytes)"));
    Ok(())
}

pub struct AudioState {
    engine: HrtfEngine,
    params: DspParams,
    samples: Vec<f32>,
    frame_pos: usize,
    playing: bool,
    finished: bool,
    samples_open: bool,
    capture_open: bool,
    input: Vec<f32>,
    output: Vec<f32>,
    viz: Vec<f32>,
    // Fully rendered frames waiting for the next Oboe callback. Keeping this
    // inside AudioState decouples fixed 4096-frame DSP blocks from the
    // callback's burst size while still rendering synchronously in the
    // callback (no render thread, no underrun fill).
    ready: RingBuffer,
    trim_gain: f32,
}

impl AudioState {
    fn new(sample_rate: u32) -> Self {
        let mut state = Self {
            engine: HrtfEngine::new(sample_rate as f32, BLOCK_FRAMES, FFT_SIZE),
            params: default_params(),
            samples: Vec::new(),
            frame_pos: 0,
            playing: false,
            finished: false,
            samples_open: false,
            capture_open: false,
            input: vec![0.0; BLOCK_FRAMES * 2],
            output: vec![0.0; BLOCK_FRAMES * 2],
            viz: vec![0.0; BLOCK_FRAMES],
            ready: RingBuffer::new(MAX_RENDER_FRAMES),
            trim_gain: 1.0,
        };
        state.push_params();
        state
    }

    fn push_params(&mut self) {
        let params = self.params;
        unsafe {
            hrtf_engine_set_params(&mut self.engine as *mut HrtfEngine, params);
        }
    }

    fn apply_limiter(out: &mut [f32], trim_gain: &mut f32) {
        let frames = out.len() / 2;
        if frames == 0 {
            return;
        }
        let peak = out.iter().fold(0.0f32, |max, &s| max.max(s.abs()));

        // Match the desktop limiter: one target per block and a linear ramp.
        // The old running-max gain followed each new transient, which produced
        // discrete 1-2 dB steps on high-dynamic-range material.
        let target = if peak * *trim_gain > PEAK_CEILING {
            PEAK_CEILING / peak.max(1e-12)
        } else {
            (*trim_gain * TRIM_RELEASE_PER_BLOCK).min(1.0)
        };
        let start = *trim_gain;
        let inv_frames = 1.0 / frames as f32;
        for f in 0..frames {
            let t = f as f32 * inv_frames;
            let gain = start + (target - start) * t;
            for sample in out[f * 2..f * 2 + 2].iter_mut() {
                *sample = (*sample * gain).clamp(-PEAK_CEILING, PEAK_CEILING);
            }
        }
        *trim_gain = target;
    }

    fn clear_ready(&mut self) {
        self.ready.clear();
    }

    /// Render one fixed-size DSP block. Oboe bursts are not necessarily a
    /// multiple of BLOCK_FRAMES (44.1 kHz asks for 5759 here), so rendering
    /// exact callback-sized windows put a DSP seam on every callback. All
    /// blocks are now 4096 frames, matching desktop, and surplus output waits
    /// in `ready` for the next callback.
    fn render_one_block(&mut self, capture: &Mutex<PcmRing>) -> bool {
        let all = self.samples.len() / 2;
        let frames = if self.capture_open {
            BLOCK_FRAMES
        } else if self.samples_open && self.playing {
            all.saturating_sub(self.frame_pos).min(BLOCK_FRAMES)
        } else {
            0
        };
        if frames == 0 {
            return false;
        }

        self.input[..frames * 2].fill(0.0);
        if self.capture_open {
            if let Ok(mut ring) = capture.try_lock() {
                ring.read_stereo(&mut self.input[..frames * 2]);
            }
        } else {
            let start = self.frame_pos * 2;
            self.input[..frames * 2].copy_from_slice(&self.samples[start..start + frames * 2]);
            self.frame_pos += frames;
            if self.frame_pos >= all {
                self.playing = false;
                self.finished = true;
            }
        }

        {
            let out = &mut self.output[..frames * 2];
            let viz = &mut self.viz[..frames];
            self.engine
                .process_interleaved(&self.input[..frames * 2], out, viz);
            if !self.params.bypass {
                Self::apply_limiter(out, &mut self.trim_gain);
            } else {
                self.trim_gain = 1.0;
            }
            self.ready.push(&out[..frames * 2]);
        }
        true
    }

    /// Fill `dst` from already-rendered blocks, rendering fixed 4096-frame
    /// blocks synchronously until enough frames are queued. Returns false
    /// only when nothing at all could be produced (stopped or finished).
    fn process_frames(
        &mut self,
        n: usize,
        capture: &Mutex<PcmRing>,
        dst: &mut [(f32, f32)],
    ) -> bool {
        let total = n.min(dst.len()).min(self.ready.capacity_frames());
        if total == 0 {
            return false;
        }
        while self.ready.len < total {
            if !self.render_one_block(capture) {
                break;
            }
        }
        self.ready.pop(dst) == total && total > 0
    }
}

#[cfg(target_os = "android")]
struct OboeCallback {
    state: Arc<Mutex<AudioState>>,
    capture: Arc<Mutex<PcmRing>>,
    debug: Arc<DebugSink>,
}

#[cfg(target_os = "android")]
impl AudioOutputCallback for OboeCallback {
    type FrameType = (f32, Stereo);

    fn on_audio_ready(
        &mut self,
        _stream: &mut dyn AudioOutputStreamSafe,
        frames: &mut [(f32, f32)],
    ) -> DataCallbackResult {
        // Desktop parity: callback asks for N frames; fixed 4096-frame DSP
        // blocks are rendered synchronously here and surplus frames stay in
        // AudioState.ready. No render thread, no callback-boundary DSP seam.
        let n = frames.len().min(MAX_RENDER_FRAMES);
        let ready = if let Ok(mut state) = self.state.lock() {
            state.process_frames(n, &self.capture, frames)
        } else {
            false
        };
        if !ready {
            frames.fill((0.0, 0.0));
        }
        self.debug.capture(frames);
        DataCallbackResult::Continue
    }
}

pub struct AndroidAudioPlayer {
    state: Arc<Mutex<AudioState>>,
    capture: Arc<Mutex<PcmRing>>,
    debug: Arc<DebugSink>,
    debug_writer: Option<JoinHandle<()>>,
    bank: Option<HrirBank>,
    params: DspParams,
    sample_rate: u32,
    tonal_curve: Option<Vec<f32>>,
    #[cfg(target_os = "android")]
    stream: Option<AudioStreamAsync<Output, OboeCallback>>,
}

impl AndroidAudioPlayer {
    pub fn new() -> Self {
        let state = Arc::new(Mutex::new(AudioState::new(DEFAULT_SAMPLE_RATE)));
        let capture = Arc::new(Mutex::new(PcmRing::new(BLOCK_FRAMES * 4)));
        let debug = Arc::new(DebugSink::new(BLOCK_FRAMES * 4));

        Self {
            state,
            capture,
            debug,
            debug_writer: None,
            bank: None,
            params: default_params(),
            sample_rate: DEFAULT_SAMPLE_RATE,
            tonal_curve: None,
            #[cfg(target_os = "android")]
            stream: None,
        }
    }

    pub fn load_bank(&mut self, bank: HrirBank) {
        self.bank = Some(bank);
        self.apply_hrir(None);
    }

    pub fn apply_hrir(&mut self, audio: Option<&[f32]>) {
        let Some(bank) = self.bank.clone() else {
            return;
        };
        let mut spectra = build_spectra(&bank, 60.0, 0.0, self.sample_rate, FFT_SIZE);
        if self.params.tonal_match {
            let curve = if let Some(audio) = audio {
                let c = build_tonal_curve(&bank, 60.0, 0.0, self.sample_rate, FFT_SIZE, Some(audio));
                self.tonal_curve = Some(c.clone());
                c
            } else if let Some(cached) = &self.tonal_curve {
                cached.clone()
            } else {
                build_tonal_curve(&bank, 60.0, 0.0, self.sample_rate, FFT_SIZE, None)
            };
            apply_tonal_curve(&mut spectra, &curve);
        }
        apply_hf_extension_spectra(&mut spectra, &bank, 60.0, 0.0, self.sample_rate, FFT_SIZE);
        clamp_spectra(&mut spectra, FFT_SIZE, BLOCK_FRAMES);
        if let Ok(mut state) = self.state.lock() {
            state.engine.load_hrir_spectra(
                &spectra.ll,
                &spectra.rl,
                &spectra.lr,
                &spectra.rr,
                &spectra.ll_raw,
                &spectra.rl_raw,
            );
            // Don't reset engine overlap state on HRIR reload to avoid clicks/pumping on resume.
            // reset_state() is called explicitly on track load/seek.
        }
    }

    pub fn load_track(&mut self, samples: Vec<f32>, sample_rate: u32) -> bool {
        if sample_rate == 0 || samples.is_empty() {
            return false;
        }
        self.reset_for_mode(sample_rate, Some(samples), false);
        true
    }

    pub fn start_capture(&mut self, sample_rate: u32) -> bool {
        if sample_rate == 0 {
            return false;
        }
        self.reset_for_mode(sample_rate, None, true);
        true
    }

    fn reset_for_mode(&mut self, sample_rate: u32, samples: Option<Vec<f32>>, capture: bool) {
        self.close_stream();
        self.sample_rate = sample_rate;
        if let Ok(mut ring) = self.capture.lock() {
            ring.clear();
        }

        let audio_ref = samples.as_deref();
        let mut state = AudioState::new(sample_rate);
        state.params = self.params;
        state.push_params();
        state.capture_open = capture;
        if let Ok(mut current) = self.state.lock() {
            *current = state;
        }
        self.apply_hrir(audio_ref);
        if let Some(samples) = samples {
            if let Ok(mut current) = self.state.lock() {
                current.samples = samples;
                current.samples_open = true;
                current.playing = true;
            }
        }
        self.open_stream();
    }

    pub fn stop_capture(&mut self) {
        if let Ok(mut state) = self.state.lock() {
            state.capture_open = false;
            state.playing = false;
            state.frame_pos = 0;
            state.engine.reset_state();
            state.clear_ready();
            state.trim_gain = 1.0;
        }
        if let Ok(mut ring) = self.capture.lock() {
            ring.clear();
        }
        self.close_stream();
    }

    pub fn push_capture_i16(&mut self, pcm: &[i16], frames: usize) {
        if let Ok(mut ring) = self.capture.lock() {
            ring.push_i16(pcm, frames);
        }
    }

    pub fn set_playing(&mut self, playing: bool) {
        if let Ok(mut state) = self.state.lock() {
            if state.samples_open {
                if !playing {
                    state.playing = false;
                    state.engine.reset_state();
                    state.clear_ready();
                    state.trim_gain = 1.0;
                } else {
                    // Pressing Play after the track finished should restart it.
                    let total = state.samples.len() / 2;
                    if total > 0 && state.frame_pos >= total {
                        state.frame_pos = 0;
                        state.finished = false;
                        state.engine.reset_state();
                        state.clear_ready();
                    }
                    state.playing = true;
                    state.trim_gain = 1.0;
                }
            }
        }
    }

    pub fn seek(&mut self, ratio: f32) {
        if let Ok(mut state) = self.state.lock() {
            if !state.samples_open {
                return;
            }
            let total = state.samples.len() / 2;
            state.frame_pos = ((ratio.clamp(0.0, 1.0) * total as f32) as usize).min(total);
            state.finished = false;
            state.trim_gain = 1.0;
            state.engine.reset_state();
            state.clear_ready();
        }
    }

    pub fn progress(&self) -> f32 {
        if let Ok(state) = self.state.lock() {
            if !state.samples_open || state.capture_open {
                return -1.0;
            }
            let total = state.samples.len() / 2;
            if total > 0 {
                return state.frame_pos as f32 / total as f32;
            }
        }
        -1.0
    }

    pub fn duration_sec(&self) -> f32 {
        if let Ok(state) = self.state.lock() {
            if state.samples_open && !state.capture_open && self.sample_rate > 0 {
                return (state.samples.len() / 2) as f32 / self.sample_rate as f32;
            }
        }
        0.0
    }

    pub fn consume_finished(&self) -> bool {
        if let Ok(mut state) = self.state.lock() {
            if state.finished {
                state.finished = false;
                return true;
            }
        }
        false
    }

    pub fn sample_rate(&self) -> u32 {
        self.sample_rate
    }

    pub fn set_dsp_enabled(&mut self, enabled: bool) {
        self.params.bypass = !enabled;
        if let Ok(mut state) = self.state.lock() {
            state.params = self.params;
            state.push_params();
            state.engine.reset_state();
            state.clear_ready();
            state.trim_gain = 1.0;
        }
    }

    pub fn set_volume(&mut self, volume: f32) {
        let new_volume = volume.clamp(0.0, 1.0);
        let lowered = new_volume < self.params.volume;
        self.params.volume = new_volume;
        if let Ok(mut state) = self.state.try_lock() {
            state.params = self.params;
            state.push_params();
            if lowered {
                state.clear_ready();
                state.trim_gain = 1.0;
            }
        }
    }

    pub fn effective_sample_rate(&self) -> u32 {
        #[cfg(target_os = "android")]
        if let Some(stream) = &self.stream {
            let rate = stream.get_sample_rate();
            if rate > 0 {
                return rate as u32;
            }
        }
        self.sample_rate
    }

    /// Start a debug WAV tap on the exact post-DSP frames sent to Oboe.
    pub fn start_debug_record(&mut self, path: String) -> bool {
        if self.debug_writer.is_some() {
            return false;
        }
        if let Ok(mut ring) = self.debug.buffer.lock() {
            ring.clear();
        }
        self.debug.dropped.store(0, Ordering::Relaxed);
        self.debug.active.store(true, Ordering::Release);
        let sink = self.debug.clone();
        let rate = self.effective_sample_rate();
        let writer_path = path.clone();
        let handle = thread::Builder::new()
            .name("rexa-debug-wav".into())
            .spawn(move || {
                if let Err(error) = debug_writer_loop(sink, writer_path, rate) {
                    rexa_log(&format!("debug recorder failed: {error}"));
                }
            });
        match handle {
            Ok(handle) => {
                self.debug_writer = Some(handle);
                true
            }
            Err(_) => {
                self.debug.active.store(false, Ordering::Release);
                false
            }
        }
    }

    pub fn stop_debug_record(&mut self) {
        self.debug.active.store(false, Ordering::Release);
        self.debug.wake.notify_all();
        if let Some(handle) = self.debug_writer.take() {
            let _ = handle.join();
        }
    }

    pub fn release(&mut self) {
        self.stop_debug_record();
        self.close_stream();
        if let Ok(mut ring) = self.capture.lock() {
            ring.clear();
        }
    }

    #[cfg(target_os = "android")]
    fn close_stream(&mut self) {
        if let Some(mut stream) = self.stream.take() {
            let _ = stream.stop();
        }
    }

    #[cfg(not(target_os = "android"))]
    fn close_stream(&mut self) {}

    #[cfg(target_os = "android")]
    fn open_stream(&mut self) {
        let callback = OboeCallback {
            state: self.state.clone(),
            capture: self.capture.clone(),
            debug: self.debug.clone(),
        };
        let builder = AudioStreamBuilder::default();
        let result = builder
            .set_performance_mode(PerformanceMode::None)
            .set_sharing_mode(SharingMode::Shared)
            .set_sample_rate(self.sample_rate as i32)
            .set_channel_count::<Stereo>()
            .set_format::<f32>()
            .set_callback(callback)
            .open_stream();
        match result {
            Ok(mut stream) => {
                let burst = stream.get_frames_per_burst().max(1) as usize;
                rexa_log(&format!(
                    "Oboe burst {burst} frames, fixed {BLOCK_FRAMES}-frame DSP in callback"
                ));
                let _ = stream.start();
                self.stream = Some(stream);
            }
            Err(error) => {
                rexa_log(&format!("Oboe stream failed: {error:?}"));
            }
        }
    }

    #[cfg(not(target_os = "android"))]
    fn open_stream(&mut self) {}
}

impl Drop for AndroidAudioPlayer {
    fn drop(&mut self) {
        self.release();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_match_desktop_safe_dsp_path() {
        let params = default_params();
        assert!(!params.hard_clip);
        assert!(params.tonal_match);
        assert!(!params.bypass);
        assert!(!params.bit_perfect);
    }

    #[test]
    fn limiter_enforces_minus_half_dbfs_ceiling() {
        let mut state = AudioState::new(48_000);
        let mut out = vec![1.5f32, -1.5f32, 1.2f32, -1.2f32];
        AudioState::apply_limiter(&mut out, &mut state.trim_gain);
        assert!(state.trim_gain < 1.0);
        // Second block starts from the reduced trim gain and should stay at/under ceiling.
        let mut out2 = vec![1.5f32, -1.5f32, 1.2f32, -1.2f32];
        AudioState::apply_limiter(&mut out2, &mut state.trim_gain);
        let peak = out2.iter().map(|s| s.abs()).fold(0.0f32, f32::max);
        assert!(peak <= PEAK_CEILING + 1e-3, "peak {peak}");
    }

    #[test]
    fn limiter_ramp_uses_one_target_per_block() {
        let mut trim = 1.0f32;
        let mut out = vec![0.2f32, 0.2f32, 3.0f32, 3.0f32];
        AudioState::apply_limiter(&mut out, &mut trim);
        assert!((trim - PEAK_CEILING / 3.0).abs() < 1e-6);
        // The second frame keeps the ramp gain instead of jumping at the peak.
        assert!((out[2] - out[3]).abs() < 1e-6);
        assert!(out[2].abs() <= PEAK_CEILING + 1e-6);
    }

    #[test]
    fn render_ring_preserves_order_without_dropping_frames() {
        let mut ring = RingBuffer::new(16);
        let input: Vec<f32> = (0..32).map(|i| i as f32).collect();
        ring.push(&input);
        let mut out = vec![(0.0f32, 0.0f32); 16];
        assert_eq!(ring.pop(&mut out), 16);
        for i in 0..16 {
            assert_eq!(out[i], (input[i * 2], input[i * 2 + 1]));
        }
    }

    #[test]
    fn arbitrary_callback_bursts_do_not_cut_dsp_blocks() {
        let burst = 5759usize;
        let total = burst * 3;
        let samples: Vec<f32> = (0..total * 2)
            .map(|i| ((i % 997) as f32 / 997.0) - 0.5)
            .collect();
        let mut state = AudioState::new(44_100);
        state.params.bypass = true;
        state.push_params();
        state.samples = samples.clone();
        state.samples_open = true;
        state.playing = true;
        let capture = Mutex::new(PcmRing::new(16));
        let mut out = vec![(0.0f32, 0.0f32); total];
        for chunk in out.chunks_mut(burst) {
            assert!(state.process_frames(chunk.len(), &capture, chunk));
        }
        let volume = default_params().volume;
        for i in 0..total {
            assert!((out[i].0 - samples[i * 2] * volume).abs() < 1e-6, "L {i}");
            assert!((out[i].1 - samples[i * 2 + 1] * volume).abs() < 1e-6, "R {i}");
        }
    }
}
