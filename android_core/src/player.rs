use crate::capture::PcmRing;
use crate::usb_dac::UsbDacController;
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
    AudioStreamBuilder, AudioStreamSafe, ContentType, DataCallbackResult, Output, PerformanceMode,
    SharingMode, Stereo, Usage,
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
const PEAK_CEILING: f32 = 0.94406; // -0.5 dBFS hard cap, emergency only
const SAFE_TARGET: f32 = 0.89125;   // -1.0 dBFS target (attenuate-only, never boost)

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
    sample_rate: u32,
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
    output_gain: f32,
    // Peak of post-DSP signal at input_gain=1.0, scanned once per track/load.
    // Used to compute a fixed, clean output gain for the current track.
    post_dsp_peak_unity: f32,
}

impl AudioState {
    fn new(sample_rate: u32) -> Self {
        let mut state = Self {
            sample_rate,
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
            output_gain: 1.0,
            post_dsp_peak_unity: 0.0,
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

    fn apply_static_output(out: &mut [f32], output_gain: f32) -> u32 {
        if output_gain <= 0.0 {
            out.fill(0.0);
            return 0;
        }
        if (output_gain - 1.0).abs() > 1e-6 {
            for s in out.iter_mut() {
                *s *= output_gain;
            }
        }
        // Emergency clamp only - normal path should never hit this.
        let mut clamped = 0u32;
        for s in out.iter_mut() {
            if *s > PEAK_CEILING { *s = PEAK_CEILING; clamped += 1; }
            else if *s < -PEAK_CEILING { *s = -PEAK_CEILING; clamped += 1; }
        }
        clamped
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
        // Simple clean chain:
        // 1) full signal into DSP (float, no pre-attenuation)
        // 2) fixed post-DSP makeup to SAFE_TARGET (-1 dBFS), no dynamics
        // 3) user volume applied as final listening level only
        let out = &mut self.output[..frames * 2];
        let viz = &mut self.viz[..frames];
        self.engine
            .process_interleaved(&self.input[..frames * 2], out, viz);
        if !self.params.bit_perfect {
            let vol = self.params.volume.clamp(0.0, 1.0);
            let final_gain = self.output_gain * vol;
            let clamped = Self::apply_static_output(out, final_gain);
            if clamped > 0 {
                static CLAMP_LOG: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
                let n = CLAMP_LOG.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                if n < 30 || n % 200 == 0 {
                    rexa_log(&format!("EMERGENCY_CLAMP samples={clamped} gain={:.4} vol={:.3} final={:.4}", self.output_gain, vol, final_gain));
                }
            }
        }
        self.ready.push(&out[..frames * 2]);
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
fn usb_dac_thread(
    state: Arc<Mutex<AudioState>>,
    capture: Arc<Mutex<PcmRing>>,
    usb_dac: Arc<Mutex<UsbDacController>>,
    stop: Arc<AtomicBool>,
) {
    let mut frames = vec![(0.0f32, 0.0f32); 2048];
    let mut pcm: Vec<f32> = Vec::with_capacity(2048 * 2);
    rexa_log("usb_dac_thread: started");
    loop {
        if stop.load(Ordering::Relaxed) {
            break;
        }
        let n = frames.len();
        let mut track_rate = 0u32;
        let ok = {
            let mut st = match state.lock() {
                Ok(st) => st,
                Err(_) => {
                    thread::sleep(Duration::from_millis(5));
                    continue;
                }
            };
            track_rate = st.sample_rate;
            st.process_frames(n, &capture, &mut frames)
        };
        if !ok {
            thread::sleep(Duration::from_millis(5));
            continue;
        }
        // Decimate by an integer power of two if the DAC runs at a lower
        // rate than the track (e.g. 384 kHz track -> 192 kHz DAC).
        let dac_rate = usb_dac.lock().map(|d| d.actual_rate()).unwrap_or(0);
        let ratio = if track_rate > 0 && dac_rate > 0 && track_rate > dac_rate {
            (track_rate / dac_rate) as usize
        } else {
            1
        };
        let out_count = if ratio > 1 { n / ratio } else { n };
        pcm.clear();
        if ratio > 1 {
            for i in 0..out_count {
                let mut sum_l = 0.0f32;
                let mut sum_r = 0.0f32;
                for j in 0..ratio {
                    let idx = i * ratio + j;
                    if idx < n {
                        let (l, r) = frames[idx];
                        sum_l += l;
                        sum_r += r;
                    }
                }
                pcm.push(sum_l / ratio as f32);
                pcm.push(sum_r / ratio as f32);
            }
        } else {
            for &(l, r) in frames[..out_count].iter() {
                pcm.push(l);
                pcm.push(r);
            }
        }
        if let Ok(mut dac) = usb_dac.lock() {
            if let Err(e) = dac.write_pcm(&pcm) {
                rexa_log(&format!("usb_dac_thread: write_pcm error: {e}"));
                thread::sleep(Duration::from_millis(20));
            }
        }
    }
    rexa_log("usb_dac_thread: stopped");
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
    fixed_output_gain: f32,
    fixed_output_gain_bypass: f32,
    tonal_curve: Option<Vec<f32>>,
    output_info_state: Arc<Mutex<String>>,
    #[cfg(target_os = "android")]
    stream: Option<AudioStreamAsync<Output, OboeCallback>>,
    /// Explicit AAudio output device id chosen by Kotlin. 0 means "let the
    /// system route us" (default). Set when the USB route was just detached so
    /// Oboe cannot latch onto a stale USB device that no longer pulls data.
    #[cfg(target_os = "android")]
    preferred_device_id: i32,
    usb_dac: Arc<Mutex<UsbDacController>>,
    #[cfg(target_os = "android")]
    usb_stop: Option<Arc<AtomicBool>>,
    #[cfg(target_os = "android")]
    usb_handle: Option<JoinHandle<()>>,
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
            fixed_output_gain: 1.0,
            fixed_output_gain_bypass: 1.0,
            tonal_curve: None,
            output_info_state: Arc::new(Mutex::new("Shared/None".to_string())),
            #[cfg(target_os = "android")]
            stream: None,
            #[cfg(target_os = "android")]
            preferred_device_id: 0,
            usb_dac: Arc::new(Mutex::new(UsbDacController::new())),
            #[cfg(target_os = "android")]
            usb_stop: None,
            #[cfg(target_os = "android")]
            usb_handle: None,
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
        state.output_gain = 1.0;
        self.fixed_output_gain = 1.0;
        self.fixed_output_gain_bypass = 1.0;
        if let Ok(mut current) = self.state.lock() {
            *current = state;
        }
        // Re-program the DAC to the new track's rate if it's enabled.
        // The DSP still runs at the track rate; the DAC is re-tuned to it
        // (or to a power-of-2 downscale of it) so the stream stays in sync.
        if let Ok(mut dac) = self.usb_dac.lock() {
            if dac.is_enabled() {
                let ok = dac.set_enabled(true, sample_rate);
                rexa_log(&format!("reset_for_mode: usb_dac re-enabled -> {ok}"));
            }
        }
        self.apply_hrir(audio_ref);
        // One attenuate-only gain from the *source* peak, applied equally to
        // DSP and dry paths. HRTF processing preserves RMS but raises peaks,
        // so per-path peak normalization would make DSP quieter; a shared
        // source-peak gain keeps DSP/Bypass and Float/Hard Clip loudness-matched.
        let source_peak = audio_ref
            .map(|s| s.iter().fold(0.0f32, |m, &v| m.max(v.abs())))
            .unwrap_or(0.0);
        let fixed_out = if source_peak > 1e-6 { (SAFE_TARGET / source_peak).min(1.0) } else { 1.0 };
        self.fixed_output_gain = fixed_out;
        self.fixed_output_gain_bypass = fixed_out;
        rexa_log(&format!("track source_peak={source_peak:.4} gain={fixed_out:.3} safe={SAFE_TARGET:.5}"));
        if let Some(samples) = samples {
            if let Ok(mut current) = self.state.lock() {
                current.samples = samples;
                current.samples_open = true;
                current.playing = true;
                current.output_gain = fixed_out;
                current.post_dsp_peak_unity = source_peak;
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
            state.output_gain = 1.0;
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
            // Level-matched A/B: DSP and bypass use separate fixed gains,
            // both targeting SAFE_TARGET, so toggling DSP compares effect, not loudness.
            state.output_gain = if enabled { self.fixed_output_gain } else { self.fixed_output_gain_bypass };
        }
    }

    pub fn set_volume(&mut self, volume: f32) {
        let new_volume = volume.clamp(0.0, 1.0);
        self.params.volume = new_volume;
        if let Ok(mut state) = self.state.try_lock() {
            state.params.volume = new_volume;
        }
    }

    /// Enable/disable our own bit-perfect mode (no volume scaling, no
    /// limiter, raw post-DSP signal sent as-is). This is the fallback for
    /// devices without the native Android 14 preferred-mixer-attributes path.
    pub fn set_bit_perfect(&mut self, enabled: bool) {
        self.params.bit_perfect = enabled;
        if let Ok(mut state) = self.state.lock() {
            state.params.bit_perfect = enabled;
            state.push_params();
        }
    }

    pub fn bit_perfect(&self) -> bool {
        self.params.bit_perfect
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

    pub fn output_info(&self) -> String {
        self.output_info_state.lock().map(|s| s.clone()).unwrap_or_else(|_| "Unknown".to_string())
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
        #[cfg(target_os = "android")]
        {
            if let Ok(mut dac) = self.usb_dac.lock() {
                dac.close();
            }
        }
        if let Ok(mut ring) = self.capture.lock() {
            ring.clear();
        }
    }

    #[cfg(target_os = "android")]
    fn close_stream(&mut self) {
        if let Some(mut stream) = self.stream.take() {
            let _ = stream.stop();
        }
        self.stop_usb_dac_thread();
    }

    #[cfg(not(target_os = "android"))]
    fn close_stream(&mut self) {}

    #[cfg(target_os = "android")]
    fn open_stream(&mut self) {
        let usb_on = self.usb_dac.lock().map(|d| d.is_enabled()).unwrap_or(false);
        if usb_on {
            self.start_usb_dac_thread();
            if let Ok(mut s) = self.output_info_state.lock() {
                *s = self.usb_dac.lock().map(|d| d.status()).unwrap_or_else(|_| "USB DAC".to_string());
            }
            return;
        }
        // Clone the Arcs once so the builder closures do not borrow `self`;
        // we need to mutate `preferred_device_id` if an explicit device id
        // turns out to be stale.
        let cb_state = self.state.clone();
        let cb_capture = self.capture.clone();
        let cb_debug = self.debug.clone();
        let sample_rate = self.sample_rate as i32;
        let make_callback = || OboeCallback {
            state: cb_state.clone(),
            capture: cb_capture.clone(),
            debug: cb_debug.clone(),
        };

        let try_open = |device_id: i32, sharing: SharingMode, perf: PerformanceMode| {
            let mut builder = AudioStreamBuilder::default()
                .set_performance_mode(perf)
                .set_sharing_mode(sharing)
                .set_usage(Usage::Media)
                .set_content_type(ContentType::Music)
                .set_sample_rate(sample_rate)
                .set_channel_count::<Stereo>()
                .set_format::<f32>();
            if device_id > 0 {
                builder = builder.set_device_id(device_id);
            }
            builder.set_callback(make_callback()).open_stream()
        };

        // Prefer cleanest path for external DACs: Exclusive first, then Shared.
        let attempts = [
            ("Exclusive/LowLatency", SharingMode::Exclusive, PerformanceMode::LowLatency),
            ("Exclusive/None", SharingMode::Exclusive, PerformanceMode::None),
            ("Shared/LowLatency", SharingMode::Shared, PerformanceMode::LowLatency),
            ("Shared/None", SharingMode::Shared, PerformanceMode::None),
        ];

        let mut opened: Option<(String, AudioStreamAsync<Output, OboeCallback>)> = None;
        for (label, sharing, perf) in attempts {
            match try_open(self.preferred_device_id, sharing, perf) {
                Ok(stream) => {
                    opened = Some((label.to_string(), stream));
                    break;
                }
                Err(err) => {
                    rexa_log(&format!("Oboe open failed {label}: {err:?}"));
                }
            }
        }

        // If an explicit device id is stale (unplugged/re-added while we were
        // detached), every attempt above fails. Drop the preference and let
        // Android route us instead of staying silent.
        if opened.is_none() && self.preferred_device_id > 0 {
            rexa_log(&format!(
                "Oboe: device {} unavailable, falling back to default route",
                self.preferred_device_id
            ));
            self.preferred_device_id = 0;
            for (label, sharing, perf) in attempts {
                match try_open(0, sharing, perf) {
                    Ok(stream) => {
                        opened = Some((label.to_string(), stream));
                        break;
                    }
                    Err(err) => {
                        rexa_log(&format!("Oboe open failed {label}: {err:?}"));
                    }
                }
            }
        }

        match opened {
            Some((label, mut stream)) => {
                let burst = stream.get_frames_per_burst().max(1) as usize;
                let sr = stream.get_sample_rate();
                let info = format!("{label}@{sr}Hz burst={burst}");
                rexa_log(&format!("Oboe opened {info}, fixed {BLOCK_FRAMES}-frame DSP"));
                if let Ok(mut s) = self.output_info_state.lock() { *s = info; }
                let _ = stream.start();
                self.stream = Some(stream);
            }
            None => {
                if let Ok(mut s) = self.output_info_state.lock() { *s = "Open failed".to_string(); }
                rexa_log("Oboe stream failed: no sharing/perf mode opened");
            }
        }
    }

    #[cfg(not(target_os = "android"))]
    fn open_stream(&mut self) {}

    #[cfg(target_os = "android")]
    fn start_usb_dac_thread(&mut self) {
        self.stop_usb_dac_thread();
        let stop = Arc::new(AtomicBool::new(false));
        let stop2 = stop.clone();
        let state = self.state.clone();
        let capture = self.capture.clone();
        let usb_dac = self.usb_dac.clone();
        let handle = thread::spawn(move || usb_dac_thread(state, capture, usb_dac, stop2));
        self.usb_stop = Some(stop);
        self.usb_handle = Some(handle);
    }

    #[cfg(target_os = "android")]
    fn stop_usb_dac_thread(&mut self) {
        if let Some(stop) = self.usb_stop.take() {
            stop.store(true, Ordering::Relaxed);
        }
        if let Some(handle) = self.usb_handle.take() {
            let _ = handle.join();
        }
    }

    #[cfg(not(target_os = "android"))]
    pub fn set_usb_dac_fd(&mut self, _fd: i32, _interface: u8, _desc: Option<Vec<u8>>) -> bool {
        false
    }

    #[cfg(not(target_os = "android"))]
    pub fn set_usb_dac_enabled(&mut self, _enabled: bool) -> bool {
        false
    }

    #[cfg(target_os = "android")]
    pub fn set_usb_dac_fd(&mut self, fd: i32, interface: u8, desc: Option<Vec<u8>>) -> bool {
        match self.usb_dac.lock() {
            Ok(mut dac) => {
                dac.set_fd_with_desc(fd, interface, desc);
                true
            }
            Err(_) => false,
        }
    }

    #[cfg(target_os = "android")]
    pub fn set_usb_dac_enabled(&mut self, enabled: bool) -> bool {
        // Stop the render thread before touching the DAC: it must not submit a
        // URB while we unlink/drain the ring.
        self.stop_usb_dac_thread();
        let ok = {
            let mut dac = match self.usb_dac.lock() {
                Ok(d) => d,
                Err(_) => return false,
            };
            dac.set_enabled(enabled, self.sample_rate)
        };
        rexa_log(&format!("set_usb_dac_enabled({enabled}) -> {ok}"));
        if !ok {
            return false;
        }
        self.close_stream();
        if enabled {
            // USB mode bypasses Android's mixer entirely; drop any explicit
            // device preference left over from a previous USB-off session.
            self.preferred_device_id = 0;
            self.open_stream();
        }
        true
    }

    /// Re-open the output path (Oboe). Used after the USB connection has been
    /// fully released so Android's audio policy has dropped the detached
    /// USB-audio route before we ask for a new stream. `device_id` is an
    /// Android AudioDeviceInfo id (0 = system default).
    #[cfg(target_os = "android")]
    pub fn restart_output(&mut self, device_id: i32) {
        self.preferred_device_id = device_id.max(0);
        rexa_log(&format!("restart_output: device_id={}", self.preferred_device_id));
        self.close_stream();
        self.open_stream();
    }

    #[cfg(target_os = "android")]
    pub fn usb_dac_status(&self) -> String {
        self.usb_dac.lock().map(|d| d.status()).unwrap_or_else(|_| "USB DAC: unknown".to_string())
    }

    #[cfg(not(target_os = "android"))]
    pub fn usb_dac_status(&self) -> String {
        "USB DAC: not available on this platform".to_string()
    }

    #[cfg(target_os = "android")]
    pub fn usb_dac_is_enabled(&self) -> bool {
        self.usb_dac.lock().map(|d| d.is_enabled()).unwrap_or(false)
    }

    #[cfg(not(target_os = "android"))]
    pub fn usb_dac_is_enabled(&self) -> bool {
        false
    }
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
    fn synthetic_signals_no_clipping_at_100_volume() {
        // Exercises real playback path: pre-DSP input gain, engine (no HRIR -> passthrough),
        // post-DSP fixed output gain + safety limiter. Bypass/bit-perfect disabled.
        let make = |kind: &str, n: usize| -> Vec<f32> {
            let mut v = vec![0.0f32; n * 2];
            for i in 0..n {
                let t = i as f32 / 48_000.0;
                let s = match kind {
                    "sine0db" => (2.0 * std::f32::consts::PI * 997.0 * t).sin(),
                    "sine_low" => (2.0 * std::f32::consts::PI * 60.0 * t).sin(),
                    "square" => if (2.0 * std::f32::consts::PI * 997.0 * t).sin() >= 0.0 { 1.0 } else { -1.0 },
                    "dc_plus_sine" => (0.9 + 0.3 * (2.0 * std::f32::consts::PI * 100.0 * t).sin()).clamp(-1.0, 1.0),
                    "impulse_train" => if i % 128 == 0 { 1.0 } else { 0.0 },
                    "hot_sine" => 1.2 * (2.0 * std::f32::consts::PI * 440.0 * t).sin(),
                    "whiteish" => (i * 1103515245 + 12345) as i32 as f32 / i32::MAX as f32,
                    _ => 0.0,
                };
                let s = s.clamp(-1.5, 1.5);
                v[i * 2] = s;
                v[i * 2 + 1] = s * 0.9;
            }
            v
        };

        for kind in ["sine0db","sine_low","square","dc_plus_sine","impulse_train","hot_sine","whiteish"] {
            let samples = make(kind, 48_000);
            let input_peak = samples.iter().map(|s| s.abs()).fold(0.0f32, f32::max);
            let fixed_gain = if input_peak > 1e-6 { (SAFE_TARGET / input_peak).min(1.0) } else { 1.0 };
            let mut st = AudioState::new(48_000);
            st.params.volume = 1.0;
            st.params.bypass = false;
            st.params.bit_perfect = false;
            st.params.hard_clip = false;
            st.samples = samples;
            st.samples_open = true;
            st.playing = true;
            st.output_gain = fixed_gain;
            st.post_dsp_peak_unity = input_peak;
            let mut peak = 0.0f32;
            let mut blocks = 0;
            let cap = Mutex::new(PcmRing::new(1024));
            while st.playing && blocks < 200 {
                let mut out = vec![(0.0f32,0.0f32); BLOCK_FRAMES];
                if !st.process_frames(BLOCK_FRAMES, &cap, &mut out) { break; }
                for (l,r) in out {
                    peak = peak.max(l.abs()).max(r.abs());
                }
                blocks += 1;
            }
            assert!(peak <= SAFE_TARGET + 2e-3, "{kind} peak {peak} gain {fixed_gain}");
            assert!(blocks > 0, "{kind} produced no blocks");
            eprintln!("TEST {kind} peak={peak:.6} outg={fixed_gain:.3} in_peak={input_peak:.3}");
        }
    }

    #[test]
    fn defaults_match_desktop_safe_dsp_path() {
        let params = default_params();
        assert!(!params.hard_clip);
        assert!(params.tonal_match);
        assert!(!params.bypass);
        assert!(!params.bit_perfect);
    }

    #[test]
    fn static_output_applies_gain_and_emergency_clamps() {
        let mut out = vec![1.0f32, -1.0f32, 0.5f32, -0.5f32];
        AudioState::apply_static_output(&mut out, SAFE_TARGET);
        let peak = out.iter().map(|s| s.abs()).fold(0.0f32, f32::max);
        assert!((peak - SAFE_TARGET).abs() < 1e-6, "peak {peak}");
        let mut hot = vec![2.0f32, -2.0f32];
        AudioState::apply_static_output(&mut hot, 1.0);
        assert!(hot.iter().all(|s| s.abs() <= PEAK_CEILING + 1e-6));
    }

    #[test]
    fn emergency_clamp_only_for_unexpected_overshoot() {
        let mut out = vec![2.0f32, -2.0f32];
        AudioState::apply_static_output(&mut out, 1.0);
        assert!(out.iter().all(|s| s.abs() <= PEAK_CEILING + 1e-6));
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
