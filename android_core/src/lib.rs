mod capture;
mod decoder;
mod hrir;
mod player;
mod usb_dac;

use decoder::decode_file;
use hrir::HrirBank;
use jni::objects::{JByteArray, JClass, JShortArray, JString};
use jni::sys::{jboolean, jfloat, jint};
use jni::JNIEnv;
use once_cell::sync::Lazy;
use player::AndroidAudioPlayer;
use usb_dac::UsbDacController;
use std::sync::Mutex;

static PLAYER: Lazy<Mutex<AndroidAudioPlayer>> = Lazy::new(|| Mutex::new(AndroidAudioPlayer::new()));
static DEBUG_LOG_PATH: Mutex<Option<String>> = Mutex::new(None);

pub fn debug_log_path() -> Option<String> {
    DEBUG_LOG_PATH.lock().ok().and_then(|g| g.clone())
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_setDebugLogPath(
    mut env: JNIEnv,
    _cls: JClass,
    path: JString,
) {
    if let Some(p) = jstring_to_string(&mut env, &path) {
        if let Ok(mut g) = DEBUG_LOG_PATH.lock() {
            *g = Some(p);
        }
    }
}

fn jstring_to_string(env: &mut JNIEnv, value: &JString) -> Option<String> {
    env.get_string(value).ok().map(|text| text.into())
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_initHrirBank(
    env: JNIEnv,
    _cls: JClass,
    bytes: JByteArray,
) -> jboolean {
    let data = match env.convert_byte_array(&bytes) {
        Ok(data) => data,
        Err(_) => return 0,
    };
    let bank = match HrirBank::from_bytes(&data) {
        Ok(bank) => bank,
        Err(error) => {
            eprintln!("[rexa] HRIR bank rejected: {error}");
            return 0;
        }
    };
    match PLAYER.lock() {
        Ok(mut player) => {
            player.load_bank(bank);
            1
        }
        Err(_) => 0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_loadTrack(
    mut env: JNIEnv,
    _cls: JClass,
    path: JString,
) -> jint {
    let Some(path) = jstring_to_string(&mut env, &path) else {
        return 0;
    };
    let decoded = match decode_file(&path) {
        Ok(decoded) => decoded,
        Err(error) => {
            eprintln!("[rexa] decode failed: {error}");
            return 0;
        }
    };
    match PLAYER.lock() {
        Ok(mut player) => {
            if player.load_track(decoded.samples, decoded.sample_rate) {
                decoded.sample_rate as jint
            } else {
                0
            }
        }
        Err(_) => 0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_setPlaying(
    _env: JNIEnv,
    _cls: JClass,
    playing: jboolean,
) {
    if let Ok(mut player) = PLAYER.lock() {
        player.set_playing(playing != 0);
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_setDspEnabled(
    _env: JNIEnv,
    _cls: JClass,
    enabled: jboolean,
) {
    if let Ok(mut player) = PLAYER.lock() {
        player.set_dsp_enabled(enabled != 0);
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_setVolume(
    _env: JNIEnv,
    _cls: JClass,
    volume: jfloat,
) {
    if let Ok(mut player) = PLAYER.lock() {
        player.set_volume(volume);
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_setBitPerfect(
    _env: JNIEnv,
    _cls: JClass,
    enabled: jboolean,
) {
    if let Ok(mut player) = PLAYER.lock() {
        player.set_bit_perfect(enabled != 0);
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_isBitPerfect(
    _env: JNIEnv,
    _cls: JClass,
) -> jboolean {
    match PLAYER.lock() {
        Ok(player) => player.bit_perfect() as jboolean,
        Err(_) => 0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_startDebugRecord(
    mut env: JNIEnv,
    _cls: JClass,
    path: JString,
) -> jboolean {
    let Some(path) = jstring_to_string(&mut env, &path) else {
        return 0;
    };
    match PLAYER.lock() {
        Ok(mut player) => player.start_debug_record(path) as jboolean,
        Err(_) => 0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_stopDebugRecord(
    _env: JNIEnv,
    _cls: JClass,
) {
    if let Ok(mut player) = PLAYER.lock() {
        player.stop_debug_record();
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_seek(
    _env: JNIEnv,
    _cls: JClass,
    ratio: jfloat,
) {
    if let Ok(mut player) = PLAYER.lock() {
        player.seek(ratio);
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_getProgress(
    _env: JNIEnv,
    _cls: JClass,
) -> jfloat {
    match PLAYER.lock() {
        Ok(player) => player.progress(),
        Err(_) => 0.0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_getDurationSec(
    _env: JNIEnv,
    _cls: JClass,
) -> jfloat {
    match PLAYER.lock() {
        Ok(player) => player.duration_sec(),
        Err(_) => 0.0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_consumeFinished(
    _env: JNIEnv,
    _cls: JClass,
) -> jboolean {
    match PLAYER.lock() {
        Ok(player) if player.consume_finished() => 1,
        _ => 0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_getSampleRate(
    _env: JNIEnv,
    _cls: JClass,
) -> jint {
    match PLAYER.lock() {
        Ok(player) => player.effective_sample_rate() as jint,
        Err(_) => 0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_getOutputInfo(
    mut env: JNIEnv,
    _cls: JClass,
) -> jni::sys::jstring {
    let info = match PLAYER.lock() {
        Ok(player) => player.output_info(),
        Err(_) => "Unknown".to_string(),
    };
    env.new_string(info).map(|s| s.into_raw()).unwrap_or(std::ptr::null_mut())
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_startCapture(
    _env: JNIEnv,
    _cls: JClass,
    sample_rate: jint,
) -> jboolean {
    if sample_rate <= 0 {
        return 0;
    }
    match PLAYER.lock() {
        Ok(mut player) => {
            if player.start_capture(sample_rate as u32) {
                1
            } else {
                0
            }
        }
        Err(_) => 0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_stopCapture(
    _env: JNIEnv,
    _cls: JClass,
) {
    if let Ok(mut player) = PLAYER.lock() {
        player.stop_capture();
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_pushCapturePcm(
    env: JNIEnv,
    _cls: JClass,
    pcm: JShortArray,
    frames: jint,
) {
    if frames <= 0 {
        return;
    }
    let frames = frames as usize;
    let available = env.get_array_length(&pcm).unwrap_or(0) as usize;
    let frames = frames.min(available / 2);
    if frames == 0 {
        return;
    }
    let mut samples = vec![0i16; frames * 2];
    if env.get_short_array_region(&pcm, 0, &mut samples).is_err() {
        return;
    }
    if let Ok(mut player) = PLAYER.lock() {
        player.push_capture_i16(&samples, frames);
    }
}


#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_setUsbDacFd(
    mut env: JNIEnv,
    _cls: JClass,
    fd: jint,
    interface: jint,
    descriptors: JByteArray,
) -> jboolean {
    let desc: Option<Vec<u8>> = if descriptors.is_null() {
        None
    } else {
        env.convert_byte_array(&descriptors).ok()
    };
    match PLAYER.lock() {
        Ok(mut player) => player.set_usb_dac_fd(fd as i32, interface as u8, desc) as jboolean,
        Err(_) => 0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_setUsbDacEnabled(
    _env: JNIEnv,
    _cls: JClass,
    enabled: jboolean,
) -> jboolean {
    match PLAYER.lock() {
        Ok(mut player) => player.set_usb_dac_enabled(enabled != 0) as jboolean,
        Err(_) => 0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_restartOutput(
    _env: JNIEnv,
    _cls: JClass,
    device_id: jint,
) {
    #[cfg(target_os = "android")]
    if let Ok(mut player) = PLAYER.lock() {
        player.restart_output(device_id as i32);
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_getUsbDacStatus(
    mut env: JNIEnv,
    _cls: JClass,
) -> jni::sys::jstring {
    let info = match PLAYER.lock() {
        Ok(player) => player.usb_dac_status(),
        Err(_) => "Unknown".to_string(),
    };
    env.new_string(info).map(|s| s.into_raw()).unwrap_or(std::ptr::null_mut())
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_isUsbDacEnabled(
    _env: JNIEnv,
    _cls: JClass,
) -> jboolean {
    match PLAYER.lock() {
        Ok(player) => player.usb_dac_is_enabled() as jboolean,
        Err(_) => 0,
    }
}

#[no_mangle]
pub extern "system" fn Java_com_rexa_player_NativeEngine_release(
    _env: JNIEnv,
    _cls: JClass,
) {
    if let Ok(mut player) = PLAYER.lock() {
        player.release();
    }
}
