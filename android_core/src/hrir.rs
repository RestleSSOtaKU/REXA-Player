use num_complex::Complex32;
use realfft::RealFftPlanner;
use std::f32::consts::PI;

#[derive(Clone, Debug)]
pub struct HrirBank {
    pub fs: u32,
    pub ir_len: usize,
    pub positions: Vec<(f32, f32)>, // (azimuth_deg, elevation_deg)
    pub irs: Vec<Vec<f32>>,         // [position][2 * ir_len], interleaved L/R
}

impl HrirBank {
    pub fn from_bytes(data: &[u8]) -> Result<Self, String> {
        if data.len() < 16 || &data[0..4] != b"REXH" {
            return Err("Invalid HRIR bank header".into());
        }
        let fs = u32::from_le_bytes(data[4..8].try_into().unwrap());
        let n_pos = u32::from_le_bytes(data[8..12].try_into().unwrap()) as usize;
        let ir_len = u32::from_le_bytes(data[12..16].try_into().unwrap()) as usize;
        if fs == 0 || n_pos == 0 || ir_len == 0 {
            return Err("Invalid HRIR bank dimensions".into());
        }

        let per_position = 8usize
            .checked_add(ir_len.checked_mul(8).ok_or("HRIR bank too large")?)
            .ok_or("HRIR bank too large")?;
        let total = 16usize
            .checked_add(n_pos.checked_mul(per_position).ok_or("HRIR bank too large")?)
            .ok_or("HRIR bank too large")?;
        if data.len() < total {
            return Err("Truncated HRIR bank".into());
        }

        let mut offset = 16;
        let mut positions = Vec::with_capacity(n_pos);
        let mut irs = Vec::with_capacity(n_pos);
        for _ in 0..n_pos {
            let az = f32::from_le_bytes(data[offset..offset + 4].try_into().unwrap());
            let el = f32::from_le_bytes(data[offset + 4..offset + 8].try_into().unwrap());
            offset += 8;
            let mut ir = Vec::with_capacity(ir_len * 2);
            for _ in 0..(ir_len * 2) {
                ir.push(f32::from_le_bytes(data[offset..offset + 4].try_into().unwrap()));
                offset += 4;
            }
            positions.push((az, el));
            irs.push(ir);
        }
        Ok(Self { fs, ir_len, positions, irs })
    }

    pub fn nearest(&self, az: f32, el: f32) -> &[f32] {
        let mut best_i = 0;
        let mut best_d = f32::MAX;
        for (i, &(paz, pel)) in self.positions.iter().enumerate() {
            // Wrap azimuth so -179 and +179 are neighbours.
            let mut da = (paz - az).abs() % 360.0;
            if da > 180.0 {
                da = 360.0 - da;
            }
            let d = da * da + (pel - el) * (pel - el);
            if d < best_d {
                best_d = d;
                best_i = i;
            }
        }
        &self.irs[best_i]
    }
}

#[derive(Clone, Debug)]
pub struct HrirSpectra {
    pub ll: Vec<Complex32>,
    pub rl: Vec<Complex32>,
    pub lr: Vec<Complex32>,
    pub rr: Vec<Complex32>,
    pub ll_raw: Vec<Complex32>,
    pub rl_raw: Vec<Complex32>,
}

/// Windowed-sinc resampling with an anti-alias cutoff when downsampling.
/// This runs on a control thread only; never call it from an audio callback.
fn resample_channel(
    ir: &[f32],
    channel: usize,
    src_fs: u32,
    dst_fs: u32,
    ir_len: usize,
    fft_size: usize,
) -> Vec<f32> {
    let mut out = vec![0.0f32; fft_size];
    let ratio = src_fs as f64 / dst_fs as f64;
    let out_len = ((ir_len as f64 / ratio).round() as usize).min(fft_size);
    if out_len == 0 {
        return out;
    }

    let cutoff = 1.0 / ratio.max(1.0);
    let radius = (8.0 * ratio.max(1.0)).min(64.0);
    let radius_i = radius.ceil() as isize;
    let pi = PI as f64;

    for i in 0..out_len {
        let src = i as f64 * ratio;
        let lo = (src.floor() as isize - radius_i).max(0);
        let hi = (src.floor() as isize + radius_i).min(ir_len as isize - 1);
        let mut acc = 0.0f64;
        let mut norm = 0.0f64;
        for j in lo..=hi {
            let x = src - j as f64;
            if x.abs() > radius {
                continue;
            }
            let arg = pi * x * cutoff;
            let sinc = if arg.abs() < 1e-9 {
                cutoff
            } else {
                arg.sin() / arg
            };
            let window = 0.54 + 0.46 * (pi * x / radius).cos();
            let weight = sinc * window;
            acc += ir[j as usize * 2 + channel] as f64 * weight;
            norm += weight;
        }
        out[i] = if norm.abs() > 1e-9 {
            (acc / norm) as f32
        } else {
            0.0
        };
    }
    out
}

fn make_spectrum(
    ir: &[f32],
    channel: usize,
    bank: &HrirBank,
    target_fs: u32,
    fft_size: usize,
    r2c: &dyn realfft::RealToComplex<f32>,
) -> (Vec<Complex32>, Vec<f32>) {
    let padded = resample_channel(ir, channel, bank.fs, target_fs, bank.ir_len, fft_size);
    let ir_len_out = ((bank.ir_len as f64 * target_fs as f64 / bank.fs as f64).round() as usize)
        .min(fft_size);
    let time_ir = padded[..ir_len_out].to_vec();
    let mut time = padded;
    let mut spec = vec![Complex32::default(); fft_size / 2 + 1];
    let _ = r2c.process(&mut time, &mut spec);
    (spec, time_ir)
}

fn true_delay_samples(ir: &[f32]) -> f32 {
    let mut pk = 0.0f32;
    let mut peak_idx = 0usize;
    for (i, s) in ir.iter().enumerate() {
        let a = s.abs();
        if a > pk {
            pk = a;
            peak_idx = i;
        }
    }
    if pk <= 0.0 {
        return 0.0;
    }
    let thresh = 0.25 * pk;
    for (i, s) in ir.iter().enumerate() {
        if s.abs() >= thresh {
            return i as f32;
        }
    }
    peak_idx as f32
}

fn apply_hf_extension(
    spec: &mut [Complex32],
    ir_time: &[f32],
    ipsi_ref: f32,
    xf_ratio: f32,
    target_fs: u32,
) {
    let spec_len = spec.len();
    let delay = true_delay_samples(ir_time);
    let nyquist = target_fs as f32 / 2.0;
    for k in 0..spec_len {
        let f = k as f32 * nyquist / (spec_len - 1).max(1) as f32;
        let hf_mask = 0.5 * (1.0 + ((f - 14000.0) / 1500.0).tanh());
        if hf_mask <= 0.0001 {
            continue;
        }
        let lf_mask = 1.0 - hf_mask;
        let w = 2.0 * PI * f / target_fs as f32;
        let phase = -w * delay;
        let ext = Complex32::new(ipsi_ref * xf_ratio * phase.cos(), ipsi_ref * xf_ratio * phase.sin());
        spec[k] = spec[k] * lf_mask + ext * hf_mask;
    }
}

pub fn build_spectra(
    bank: &HrirBank,
    az: f32,
    el: f32,
    target_fs: u32,
    fft_size: usize,
) -> HrirSpectra {
    let left_ir = bank.nearest(az, el);
    let right_ir = bank.nearest(-az, el);
    let mut planner = RealFftPlanner::<f32>::new();
    let r2c = planner.plan_fft_forward(fft_size);

    let (ll, _) = make_spectrum(left_ir, 0, bank, target_fs, fft_size, r2c.as_ref());
    let (lr, _) = make_spectrum(left_ir, 1, bank, target_fs, fft_size, r2c.as_ref());
    let (rl, _) = make_spectrum(right_ir, 0, bank, target_fs, fft_size, r2c.as_ref());
    let (rr, _) = make_spectrum(right_ir, 1, bank, target_fs, fft_size, r2c.as_ref());

    HrirSpectra {
        ll_raw: ll.clone(),
        rl_raw: rl.clone(),
        ll,
        rl,
        lr,
        rr,
    }
}

/// Apply desktop-style HF extension to tonal-corrected (norm) spectra.
/// Anchors from 10-13 kHz magnitudes of current spectra, blends above 14 kHz.
pub fn apply_hf_extension_spectra(
    spectra: &mut HrirSpectra,
    bank: &HrirBank,
    az: f32,
    el: f32,
    target_fs: u32,
    fft_size: usize,
) {
    let left_ir = bank.nearest(az, el);
    let right_ir = bank.nearest(-az, el);
    let ll_time = resample_channel(left_ir, 0, bank.fs, target_fs, bank.ir_len, fft_size);
    let lr_time = resample_channel(left_ir, 1, bank.fs, target_fs, bank.ir_len, fft_size);
    let rl_time = resample_channel(right_ir, 0, bank.fs, target_fs, bank.ir_len, fft_size);
    let rr_time = resample_channel(right_ir, 1, bank.fs, target_fs, bank.ir_len, fft_size);
    let ir_len_out = ((bank.ir_len as f64 * target_fs as f64 / bank.fs as f64).round() as usize)
        .min(fft_size);
    let ll_t = &ll_time[..ir_len_out];
    let lr_t = &lr_time[..ir_len_out];
    let rl_t = &rl_time[..ir_len_out];
    let rr_t = &rr_time[..ir_len_out];

    let spec_len = spectra.ll.len();
    let nyquist = target_fs as f32 / 2.0;
    let mut ipsi_l_sum = 0.0f32;
    let mut ipsi_r_sum = 0.0f32;
    let mut xf_rl_sum = 0.0f32;
    let mut xf_lr_sum = 0.0f32;
    let mut count = 0usize;
    for k in 0..spec_len {
        let f = k as f32 * nyquist / (spec_len - 1).max(1) as f32;
        if (10000.0..=13000.0).contains(&f) {
            let mag_ll = spectra.ll[k].norm().max(1e-12);
            let mag_rr = spectra.rr[k].norm().max(1e-12);
            ipsi_l_sum += mag_ll;
            ipsi_r_sum += mag_rr;
            xf_rl_sum += spectra.rl[k].norm() / mag_ll;
            xf_lr_sum += spectra.lr[k].norm() / mag_rr;
            count += 1;
        }
    }
    let (ipsi_ref_l, ipsi_ref_r, xf_rl, xf_lr) = if count > 0 {
        let c = count as f32;
        (ipsi_l_sum / c, ipsi_r_sum / c, xf_rl_sum / c, xf_lr_sum / c)
    } else {
        (1.0, 1.0, 0.25, 0.25)
    };

    apply_hf_extension(&mut spectra.ll, ll_t, ipsi_ref_l, 1.0, target_fs);
    apply_hf_extension(&mut spectra.rr, rr_t, ipsi_ref_r, 1.0, target_fs);
    apply_hf_extension(&mut spectra.rl, rl_t, ipsi_ref_l, xf_rl, target_fs);
    apply_hf_extension(&mut spectra.lr, lr_t, ipsi_ref_r, xf_lr, target_fs);
}

/// Desktop `_clamp_ir_fft`: truncate the effective HRIR to the overlap-add
/// tail the engine can reproduce, then fade the last 64 taps. Tonal Match is a
/// zero-phase magnitude curve, so its time-domain impulse rings before the
/// HRIR peak; in a circular FFT that energy lands near the end of the buffer
/// and wraps into the next block as a click. This must run after tonal EQ and
/// HF extension, for all four processed spectra and the raw viz spectra.
pub fn clamp_spectra(spectra: &mut HrirSpectra, fft_size: usize, block_size: usize) {
    let max_ir = fft_size.saturating_sub(block_size).max(64).min(fft_size);
    let spec_len = fft_size / 2 + 1;
    let mut planner = RealFftPlanner::<f32>::new();
    let c2r = planner.plan_fft_inverse(fft_size);
    let r2c = planner.plan_fft_forward(fft_size);
    let mut time = vec![0.0f32; fft_size];
    let mut spec_copy = vec![Complex32::default(); spec_len];
    let mut spec_out = vec![Complex32::default(); spec_len];

    for spec in [
        &mut spectra.ll,
        &mut spectra.rl,
        &mut spectra.lr,
        &mut spectra.rr,
        &mut spectra.ll_raw,
        &mut spectra.rl_raw,
    ] {
        if spec.len() != spec_len {
            continue;
        }
        spec_copy.copy_from_slice(spec);
        let _ = c2r.process(&mut spec_copy, &mut time);
        let inv_n = 1.0 / fft_size as f32;
        for s in &mut time { *s *= inv_n; }
        let fade_len = 64usize.min(max_ir);
        for i in max_ir - fade_len..max_ir {
            let t = (i - (max_ir - fade_len)) as f32 / fade_len as f32;
            time[i] *= 1.0 - t;
        }
        for s in &mut time[max_ir..] { *s = 0.0; }
        let _ = r2c.process(&mut time, &mut spec_out);
        spec.copy_from_slice(&spec_out);
    }
}

fn hann_window(n: usize) -> Vec<f32> {
    if n <= 1 { return vec![1.0; n]; }
    (0..n).map(|i| 0.5 - 0.5 * ((2.0 * PI * i as f32) / (n - 1) as f32).cos()).collect()
}

fn uniform_smooth(data: &[f32], width: usize) -> Vec<f32> {
    if width <= 1 || data.is_empty() { return data.to_vec(); }
    let half = width / 2;
    let mut out = vec![0.0f32; data.len()];
    for i in 0..data.len() {
        let lo = i.saturating_sub(half);
        let hi = (i + half).min(data.len() - 1);
        let mut sum = 0.0f32;
        for v in &data[lo..=hi] { sum += *v; }
        out[i] = sum / (hi - lo + 1) as f32;
    }
    out
}

fn welch_psd(signal: &[f32], r2c: &dyn realfft::RealToComplex<f32>, nperseg: usize) -> Vec<f32> {
    let spec_len = nperseg / 2 + 1;
    if signal.len() < nperseg || nperseg < 2 { return vec![0.0; spec_len]; }
    let win = hann_window(nperseg);
    let win_sqr_sum: f32 = win.iter().map(|w| w * w).sum();
    let hop = nperseg / 2;
    let mut acc = vec![0.0f32; spec_len];
    let mut count = 0usize;
    let mut pos = 0usize;
    while pos + nperseg <= signal.len() {
        let mut buf = vec![0.0f32; nperseg];
        for i in 0..nperseg { buf[i] = signal[pos + i] * win[i]; }
        let mut spec = vec![Complex32::default(); spec_len];
        let _ = r2c.process(&mut buf, &mut spec);
        for (a, s) in acc.iter_mut().zip(spec.iter()) {
            *a += s.norm_sqr();
        }
        count += 1;
        pos += hop;
    }
    if count == 0 { return acc; }
    let scale = 1.0 / (count as f32 * win_sqr_sum.max(1e-12));
    for a in &mut acc { *a *= scale; }
    acc
}

fn fft_convolve(signal: &[f32], ir: &[f32]) -> Vec<f32> {
    if signal.is_empty() || ir.is_empty() { return Vec::new(); }
    let out_len = signal.len() + ir.len() - 1;
    let n = out_len.next_power_of_two();
    let mut planner = RealFftPlanner::<f32>::new();
    let r2c = planner.plan_fft_forward(n);
    let c2r = planner.plan_fft_inverse(n);
    let spec_len = n / 2 + 1;

    let mut a = vec![0.0f32; n];
    a[..signal.len()].copy_from_slice(signal);
    let mut b = vec![0.0f32; n];
    b[..ir.len()].copy_from_slice(ir);
    let mut sa = vec![Complex32::default(); spec_len];
    let mut sb = vec![Complex32::default(); spec_len];
    let _ = r2c.process(&mut a, &mut sa);
    let _ = r2c.process(&mut b, &mut sb);
    for i in 0..spec_len { sa[i] *= sb[i]; }
    let mut out = vec![0.0f32; n];
    let _ = c2r.process(&mut sa, &mut out);
    let inv = 1.0 / n as f32;
    for s in &mut out { *s *= inv; }
    out.truncate(out_len);
    out
}

fn resample_ir_to_fs(ir: &[f32], channel: usize, bank: &HrirBank, target_fs: u32) -> Vec<f32> {
    let ratio = bank.fs as f64 / target_fs as f64;
    let out_len = ((bank.ir_len as f64 / ratio).round() as usize).max(1);
    let mut out = vec![0.0f32; out_len];
    let cutoff = 1.0 / ratio.max(1.0);
    let radius = (8.0 * ratio.max(1.0)).min(64.0);
    let radius_i = radius.ceil() as isize;
    let pi = PI as f64;
    for i in 0..out_len {
        let src = i as f64 * ratio;
        let lo = (src.floor() as isize - radius_i).max(0);
        let hi = (src.floor() as isize + radius_i).min(bank.ir_len as isize - 1);
        let mut acc = 0.0f64;
        let mut norm = 0.0f64;
        for j in lo..=hi {
            let x = src - j as f64;
            if x.abs() > radius { continue; }
            let arg = pi * x * cutoff;
            let sinc = if arg.abs() < 1e-9 { cutoff } else { arg.sin() / arg };
            let window = 0.54 + 0.46 * (pi * x / radius).cos();
            let w = sinc * window;
            acc += ir[j as usize * 2 + channel] as f64 * w;
            norm += w;
        }
        out[i] = if norm.abs() > 1e-9 { (acc / norm) as f32 } else { 0.0 };
    }
    out
}

/// Desktop-like tonal match: compare input PSD to HRTF-processed output PSD and
/// return a linear magnitude correction curve over fft_size/2+1 bins.
/// When audio is unavailable, returns a flat curve (no wrong correction).
pub fn build_tonal_curve(
    bank: &HrirBank,
    az: f32,
    el: f32,
    target_fs: u32,
    fft_size: usize,
    audio: Option<&[f32]>,
) -> Vec<f32> {
    let spec_len = fft_size / 2 + 1;
    let flat = vec![1.0f32; spec_len];
    let Some(audio) = audio else { return flat; };
    let frames = audio.len() / 2;
    if frames < 1024 { return flat; }

    let left_ir = bank.nearest(az, el);
    let right_ir = bank.nearest(-az, el);
    let ipsi_l = resample_ir_to_fs(left_ir, 0, bank, target_fs);
    let contra_l = resample_ir_to_fs(left_ir, 1, bank, target_fs);
    let contra_r = resample_ir_to_fs(right_ir, 0, bank, target_fs);
    let ipsi_r = resample_ir_to_fs(right_ir, 1, bank, target_fs);

    let window_size = ((target_fs as usize) * 3).min(frames);
    if window_size < 1024 { return flat; }

    let mut indices = Vec::new();
    if frames > window_size * 3 {
        // Pick 10%, peak-energy, 90% windows like desktop.
        let mut smooth_energy = vec![0.0f64; frames];
        let mut acc = 0.0f64;
        for i in 0..frames {
            let l = audio[i * 2] as f64;
            let r = audio[i * 2 + 1] as f64;
            acc += l * l + r * r;
            if i >= window_size { 
                let j = i - window_size;
                let lj = audio[j * 2] as f64;
                let rj = audio[j * 2 + 1] as f64;
                acc -= lj * lj + rj * rj;
            }
            smooth_energy[i] = acc;
        }
        let mut peak = window_size - 1;
        for i in peak..frames { if smooth_energy[i] > smooth_energy[peak] { peak = i; } }
        let peak_start = peak.saturating_sub(window_size / 2).min(frames - window_size);
        indices.push((frames as f32 * 0.1) as usize);
        indices.push(peak_start);
        indices.push(frames.saturating_sub((frames as f32 * 0.1) as usize + window_size));
    } else {
        indices.push(0);
    }

    let n_fft_psd = 8192usize.min(window_size).max(1024);
    let psd_len = n_fft_psd / 2 + 1;
    let mut planner = RealFftPlanner::<f32>::new();
    let r2c = planner.plan_fft_forward(n_fft_psd);
    let mut p_in_acc = vec![0.0f32; psd_len];
    let mut p_out_acc = vec![0.0f32; psd_len];
    let mut win_count = 0usize;

    for start in indices {
        let start = start.min(frames.saturating_sub(window_size));
        let mut l = vec![0.0f32; window_size];
        let mut r = vec![0.0f32; window_size];
        for i in 0..window_size {
            l[i] = audio[(start + i) * 2];
            r[i] = audio[(start + i) * 2 + 1];
        }
        let l_ll = fft_convolve(&l, &ipsi_l);
        let l_rl = fft_convolve(&r, &contra_r);
        let r_lr = fft_convolve(&l, &contra_l);
        let r_rr = fft_convolve(&r, &ipsi_r);
        let n_out = l_ll.len().min(l_rl.len()).min(r_lr.len()).min(r_rr.len());
        let mut l_out = vec![0.0f32; n_out];
        let mut r_out = vec![0.0f32; n_out];
        for i in 0..n_out { l_out[i] = l_ll[i] + l_rl[i]; r_out[i] = r_lr[i] + r_rr[i]; }

        let p_in_l = welch_psd(&l, r2c.as_ref(), n_fft_psd);
        let p_in_r = welch_psd(&r, r2c.as_ref(), n_fft_psd);
        let p_out_l = welch_psd(&l_out, r2c.as_ref(), n_fft_psd);
        let p_out_r = welch_psd(&r_out, r2c.as_ref(), n_fft_psd);
        for i in 0..psd_len {
            p_in_acc[i] += 0.5 * (p_in_l[i] + p_in_r[i]);
            p_out_acc[i] += 0.5 * (p_out_l[i] + p_out_r[i]);
        }
        win_count += 1;
    }
    if win_count == 0 { return flat; }
    let inv = 1.0 / win_count as f32;

    let psd_fs = target_fs as f32;
    let mut ratio_db = vec![0.0f32; psd_len];
    for i in 0..psd_len {
        let p_in = p_in_acc[i] * inv + 1e-12;
        let p_out = p_out_acc[i] * inv + 1e-12;
        ratio_db[i] = 10.0 * (p_in / p_out).log10();
    }
    let mut ratio_db = uniform_smooth(&ratio_db, 15);
    for i in 0..psd_len {
        let f = i as f32 * psd_fs / (n_fft_psd as f32);
        let mut v = ratio_db[i].clamp(-24.0, 12.0);
        if f > 4000.0 { v = v.clamp(-24.0, 6.0); }
        if f < 20.0 { v = 0.0; }
        if f < 120.0 { v = v.clamp(-24.0, 0.0); }
        ratio_db[i] = v;
    }
    let nyquist = psd_fs / 2.0;
    let bypass_fc = (15500.0f32).min(nyquist * 0.85);
    let end_fc = nyquist;
    for i in 0..psd_len {
        let f = i as f32 * psd_fs / (n_fft_psd as f32);
        let taper = if f < bypass_fc { 1.0 }
            else if f <= end_fc { ((end_fc - f) / (end_fc - bypass_fc).max(1.0)).clamp(0.0, 1.0) }
            else { 0.0 };
        ratio_db[i] *= taper;
    }

    // Interpolate ratio_db (over PSD bins) to engine FFT bins.
    let mut curve = vec![1.0f32; spec_len];
    for i in 0..spec_len {
        let f = i as f32 * target_fs as f32 / fft_size as f32;
        let psd_bin = f * n_fft_psd as f32 / psd_fs;
        let lo = (psd_bin.floor() as usize).min(psd_len - 1);
        let hi = (lo + 1).min(psd_len - 1);
        let t = (psd_bin - lo as f32).clamp(0.0, 1.0);
        let db = ratio_db[lo] * (1.0 - t) + ratio_db[hi] * t;
        curve[i] = 10.0f32.powf(db / 20.0);
    }
    curve
}

/// Tonal Match modifies the processed HRTF only. Raw spectra stay untouched so
/// the phase-locked "HRIR only" path remains the uncorrected reference.
pub fn apply_tonal_curve(spectra: &mut HrirSpectra, curve: &[f32]) {
    for (value, gain) in spectra.ll.iter_mut().zip(curve) {
        *value *= *gain;
    }
    for (value, gain) in spectra.rl.iter_mut().zip(curve) {
        *value *= *gain;
    }
    for (value, gain) in spectra.lr.iter_mut().zip(curve) {
        *value *= *gain;
    }
    for (value, gain) in spectra.rr.iter_mut().zip(curve) {
        *value *= *gain;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bank_bytes() -> Vec<u8> {
        let mut bytes = Vec::new();
        bytes.extend_from_slice(b"REXH");
        bytes.extend_from_slice(&48_000u32.to_le_bytes());
        bytes.extend_from_slice(&2u32.to_le_bytes());
        bytes.extend_from_slice(&4u32.to_le_bytes());
        for &(az, el) in &[(60.0f32, 0.0f32), (-60.0f32, 0.0f32)] {
            bytes.extend_from_slice(&az.to_le_bytes());
            bytes.extend_from_slice(&el.to_le_bytes());
            for i in 0..8 {
                bytes.extend_from_slice(&(i as f32 * 0.1).to_le_bytes());
            }
        }
        bytes
    }

    #[test]
    fn parses_bank_and_finds_nearest_position() {
        let bank = HrirBank::from_bytes(&bank_bytes()).unwrap();
        assert_eq!(bank.fs, 48_000);
        assert_eq!(bank.ir_len, 4);
        assert_eq!(bank.positions.len(), 2);
        assert_eq!(bank.nearest(60.0, 0.0), &bank.irs[0]);
        assert_eq!(bank.nearest(-60.0, 0.0), &bank.irs[1]);
    }

    #[test]
    fn spectra_keep_raw_references_and_tonal_curve_only_touches_processed() {
        let bank = HrirBank::from_bytes(&bank_bytes()).unwrap();
        let mut spectra = build_spectra(&bank, 30.0, 0.0, 48_000, 64);
        assert_eq!(spectra.ll.len(), 33);
        assert_eq!(spectra.ll_raw.len(), 33);
        let raw_before = spectra.ll_raw.clone();
        let curve = vec![2.0f32; spectra.ll.len()];
        apply_tonal_curve(&mut spectra, &curve);
        assert_eq!(spectra.ll_raw, raw_before);
    }

    #[test]
    fn clamp_spectra_truncates_tonal_eq_ringing_from_overlap_tail() {
        let bank = HrirBank::from_bytes(&bank_bytes()).unwrap();
        let fft_size = 128usize;
        let block_size = 64usize;
        let mut spectra = build_spectra(&bank, 30.0, 0.0, 48_000, fft_size);
        let curve: Vec<f32> = (0..spectra.ll.len())
            .map(|i| if i % 3 == 0 { 3.0 } else { 0.4 })
            .collect();
        apply_tonal_curve(&mut spectra, &curve);
        clamp_spectra(&mut spectra, fft_size, block_size);

        let mut planner = RealFftPlanner::<f32>::new();
        let c2r = planner.plan_fft_inverse(fft_size);
        let mut spec = spectra.ll.clone();
        let mut time = vec![0.0f32; fft_size];
        let _ = c2r.process(&mut spec, &mut time);
        let tail_energy: f32 = time[fft_size - block_size..].iter().map(|s| s * s).sum();
        assert!(tail_energy < 1e-8, "tail energy {tail_energy}");
    }
}
