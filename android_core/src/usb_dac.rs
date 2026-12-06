//! Minimal USB audio (UAC1/2/3) driver for Android.
//!
//! Goal: bypass AudioFlinger/Oboe and stream raw PCM straight to an external
//! USB DAC over the isochronous OUT endpoint, so the DAC gets the cleanest
//! possible path. Intentionally small: parses the config/interface/endpoint
//! descriptors via usbfs ioctls on an fd provided by Kotlin (UsbManager), and
//! submits isochronous URBs via a pre-allocated ring buffer.
//!
//! Ownership: the fd is owned by Kotlin (UsbDeviceConnection). Rust never
//! closes the fd or releases the interface; it only parses descriptors,
//! submits/reaps URBs, and drains the ring on close.

use std::io;
use std::os::unix::io::{AsRawFd, RawFd};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

#[cfg(target_os = "android")]
use std::sync::Mutex;

#[cfg(target_os = "android")]
use std::ffi::CString;
#[cfg(target_os = "android")]
use std::os::raw::c_char;

#[cfg(target_os = "android")]
extern "C" {
    fn __android_log_print(prio: i32, tag: *const c_char, fmt: *const c_char, ...) -> i32;
}

#[cfg(target_os = "android")]
fn rexa_log(message: &str) {
    let tag = CString::new("REXA").unwrap();
    let fmt = CString::new("%s").unwrap();
    let msg = CString::new(message).unwrap_or_else(|_| CString::new("REXA log").unwrap());
    unsafe {
        __android_log_print(4, tag.as_ptr(), fmt.as_ptr(), msg.as_ptr());
    }
    // Also append to the Kotlin-owned debug file (rexa_debug.log) so the
    // Rust-side diagnostics survive without logcat access.
    if let Some(path) = crate::debug_log_path() {
        use std::io::Write;
        let line = format!("[rust] {}
", message);
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
            let _ = f.write_all(line.as_bytes());
        }
    }
}

#[cfg(not(target_os = "android"))]
fn rexa_log(message: &str) {
    eprintln!("[REXA] {message}");
}

// ── ioctl encoding (linux/usbdevice_fs.h) ─────────────────────────────────
// _IOC(dir,type,nr,size) = (dir << 30) | (size << 16) | (type << 8) | nr

#[cfg(target_os = "android")]
const IOC_READ: u32 = 2;
#[cfg(target_os = "android")]
const IOC_WRITE: u32 = 1;
#[cfg(target_os = "android")]
const IOC_DIR_BITS: u32 = 30;
#[cfg(target_os = "android")]
const IOC_TYPE_VAL: u32 = 0x55; // 'U'

#[cfg(target_os = "android")]
const fn ioc(dir: u32, size: u32, nr: u32) -> u32 {
    (dir << IOC_DIR_BITS) | (size << 16) | (IOC_TYPE_VAL << 8) | nr
}
#[cfg(target_os = "android")]
const fn ior(size: u32, nr: u32) -> u32 { ioc(IOC_READ, size, nr) }
#[cfg(target_os = "android")]
const fn iow(size: u32, nr: u32) -> u32 { ioc(IOC_WRITE, size, nr) }
#[cfg(target_os = "android")]
const fn iwr(size: u32, nr: u32) -> u32 { ioc(IOC_READ | IOC_WRITE, size, nr) }
#[cfg(target_os = "android")]
const fn io(nr: u32) -> u32 { ioc(0, 0, nr) }

// ── usbfs ioctl numbers ────────────────────────────────────────────────────

#[cfg(target_os = "android")]
const USBDEVFS_CONTROL: u32 = iwr(24, 0);
#[cfg(target_os = "android")]
const USBDEVFS_SUBMITURB: u32 = ior(56, 10);
#[cfg(target_os = "android")]
const USBDEVFS_DISCARDURB: u32 = io(11);
#[cfg(target_os = "android")]
const USBDEVFS_REAPURBNDELAY: u32 = iow(8, 13);
#[cfg(target_os = "android")]
const USBDEVFS_SETINTERFACE: u32 = ior(8, 4);

// ── usbfs flag/type constants ──────────────────────────────────────────────

#[cfg(target_os = "android")]
const USBDEVFS_URB_TYPE_ISO: u8 = 0;
#[cfg(target_os = "android")]
const USBDEVFS_URB_ISO_ASAP: u32 = 0x02;

// ── Descriptor constants ───────────────────────────────────────────────────

const DESC_CONFIGURATION: u8 = 0x02;
const DESC_DEVICE: u8 = 0x01;
const DESC_INTERFACE: u8 = 0x04;
const DESC_ENDPOINT: u8 = 0x05;
const DESC_CS_INTERFACE: u8 = 0x24;

const USB_ENDPOINT_ISOCHRONOUS: u8 = 0x01;

// ── usbdevfs structures (repr(C), matching linux/usbdevice_fs.h) ───────────

#[cfg(target_os = "android")]
#[repr(C)]
#[derive(Default)]
struct UsbdevfsIsoPacketDesc {
    length: u32,
    actual_length: u32,
    status: u32,
}

#[cfg(target_os = "android")]
#[repr(C)]
#[derive(Default)]
struct UsbdevfsUrb {
    type_: u8,
    endpoint: u8,
    _pad: [u8; 2],
    status: i32,
    flags: u32,
    _pad2: [u8; 4],
    buffer: *mut u8,
    buffer_length: i32,
    actual_length: i32,
    start_frame: i32,
    number_of_packets: i32,
    error_count: i32,
    signr: u32,
    usercontext: *mut u8,
}

#[cfg(target_os = "android")]
#[repr(C)]
#[derive(Default)]
struct UsbdevfsCtrlTransfer {
    bRequestType: u8,
    bRequest: u8,
    wValue: u16,
    wIndex: u16,
    wLength: u16,
    timeout: u32,
    _pad: [u8; 4],
    data: *mut u8,
}

#[cfg(target_os = "android")]
#[repr(C)]
#[derive(Default)]
struct UsbdevfsSetInterface {
    interface: u32,
    altsetting: u32,
}

#[cfg(target_os = "android")]
fn sizeof_urb() -> usize { std::mem::size_of::<UsbdevfsUrb>() }
#[cfg(target_os = "android")]
fn sizeof_packet_desc() -> usize { std::mem::size_of::<UsbdevfsIsoPacketDesc>() }

// ── ioctl wrappers ─────────────────────────────────────────────────────────

#[cfg(target_os = "android")]
fn ioctl(fd: RawFd, request: u32, arg: *mut std::ffi::c_void) -> i32 {
    unsafe { libc::ioctl(fd, request as i32, arg) }
}

#[cfg(target_os = "android")]
fn get_descriptor(fd: RawFd, desc_type: u8, desc_index: u8, length: u16) -> io::Result<Vec<u8>> {
    let mut buf = vec![0u8; length as usize];
    let mut ctrl = UsbdevfsCtrlTransfer {
        bRequestType: 0x80, // standard, device-to-host, device
        bRequest: 0x06,     // GET_DESCRIPTOR
        wValue: ((desc_type as u16) << 8) | desc_index as u16,
        wIndex: 0,
        wLength: length,
        timeout: 0,
        _pad: [0; 4],
        data: buf.as_mut_ptr(),
    };
    let ret = ioctl(fd, USBDEVFS_CONTROL, &mut ctrl as *mut UsbdevfsCtrlTransfer as *mut std::ffi::c_void);
    if ret < 0 { return Err(io::Error::last_os_error()); }
    buf.truncate(ret as usize);
    Ok(buf)
}


/// Locate the configuration descriptor inside the raw descriptor blob that
/// Android exposes via `UsbDeviceConnection.getRawDescriptors()`. The blob is
/// the device descriptor followed by one or more configuration descriptors.
#[cfg(target_os = "android")]
fn find_config_in_raw(raw: &[u8]) -> Option<Vec<u8>> {
    let mut off = 0usize;
    while off + 2 <= raw.len() {
        let len = raw[off] as usize;
        let dtype = raw[off + 1];
        if len < 2 || off + len > raw.len() {
            break;
        }
        if dtype == DESC_CONFIGURATION && len >= 9 {
            let total = u16::from_le_bytes([raw[off + 2], raw[off + 3]]) as usize;
            let end = (off + total).min(raw.len());
            if end - off >= 9 {
                return Some(raw[off..end].to_vec());
            }
        }
        off += len;
    }
    None
}

/// Read the configuration descriptor. Some devices/kernels return a
/// zero-length reply for a `GET_DESCRIPTOR(cfg)` whose wLength (e.g. 4096)
/// exceeds the actual descriptor size, so read the 9-byte header first and
/// then request exactly wTotalLength.
#[cfg(target_os = "android")]
fn read_config_descriptor(fd: RawFd) -> io::Result<Vec<u8>> {
    if let Ok(hdr) = get_descriptor(fd, DESC_CONFIGURATION, 0, 9) {
        if hdr.len() >= 4 {
            let total = u16::from_le_bytes([hdr[2], hdr[3]]) as usize;
            rexa_log(&format!("usb_dac: config header wTotalLength={total}"));
            if (9..=4096).contains(&total) {
                if let Ok(full) = get_descriptor(fd, DESC_CONFIGURATION, 0, total as u16) {
                    if full.len() >= 9 {
                        return Ok(full);
                    }
                }
            }
        }
    }
    // Fallbacks for kernels/devices that dislike oversized or header-only reads.
    for len in [512u16, 255, 4096] {
        if let Ok(d) = get_descriptor(fd, DESC_CONFIGURATION, 0, len) {
            if d.len() >= 9 {
                return Ok(d);
            }
        }
    }
    Err(io::Error::new(
        io::ErrorKind::Other,
        "cannot read USB config descriptor",
    ))
}

#[cfg(target_os = "android")]
fn control_transfer_out(fd: RawFd, b_request_type: u8, b_request: u8, w_value: u16, w_index: u16, data: &[u8]) -> io::Result<u32> {
    let mut buf = data.to_vec();
    let mut ctrl = UsbdevfsCtrlTransfer {
        bRequestType: b_request_type,
        bRequest: b_request,
        wValue: w_value,
        wIndex: w_index,
        wLength: buf.len() as u16,
        timeout: 0,
        _pad: [0; 4],
        data: buf.as_mut_ptr(),
    };
    let ret = ioctl(fd, USBDEVFS_CONTROL, &mut ctrl as *mut UsbdevfsCtrlTransfer as *mut std::ffi::c_void);
    if ret < 0 { return Err(io::Error::last_os_error()); }
    Ok(ret as u32)
}

#[cfg(target_os = "android")]
fn control_transfer_in(fd: RawFd, b_request_type: u8, b_request: u8, w_value: u16, w_index: u16, buf: &mut [u8]) -> io::Result<u32> {
    let mut ctrl = UsbdevfsCtrlTransfer {
        bRequestType: b_request_type,
        bRequest: b_request,
        wValue: w_value,
        wIndex: w_index,
        wLength: buf.len() as u16,
        timeout: 0,
        _pad: [0; 4],
        data: buf.as_mut_ptr(),
    };
    let ret = ioctl(fd, USBDEVFS_CONTROL, &mut ctrl as *mut UsbdevfsCtrlTransfer as *mut std::ffi::c_void);
    if ret < 0 { return Err(io::Error::last_os_error()); }
    Ok(ret as u32)
}

// ── Ring buffer of pre-allocated URBs ──────────────────────────────────────

#[cfg(target_os = "android")]
const NUM_URBS: usize = 80;
#[cfg(target_os = "android")]
const PACKETS_PER_URB: usize = 8;
#[cfg(target_os = "android")]
const URB_BUFFER_SIZE: usize = 16 * 1024;

#[cfg(target_os = "android")]
struct UrbSlot {
    raw: *mut u8,          // heap buffer: sizeof(UsbdevfsUrb) + PACKETS_PER_URB * sizeof(UsbdevfsIsoPacketDesc)
    buffer: *mut u8,       // data buffer
}

#[cfg(target_os = "android")]
impl UrbSlot {
    fn new() -> io::Result<Self> {
        let struct_size = sizeof_urb() + PACKETS_PER_URB * sizeof_packet_desc();
        let raw = unsafe { std::alloc::alloc(std::alloc::Layout::from_size_align(struct_size, 8).unwrap()) };
        if raw.is_null() { return Err(io::Error::last_os_error()); }
        unsafe { std::ptr::write_bytes(raw, 0, struct_size); }
        let buffer = unsafe { std::alloc::alloc(std::alloc::Layout::from_size_align(URB_BUFFER_SIZE, 8).unwrap()) };
        if buffer.is_null() {
            unsafe { std::alloc::dealloc(raw, std::alloc::Layout::from_size_align(struct_size, 8).unwrap()); }
            return Err(io::Error::last_os_error());
        }
        unsafe { std::ptr::write_bytes(buffer, 0, URB_BUFFER_SIZE); }
        Ok(Self { raw, buffer })
    }

    fn free(&mut self) {
        if !self.raw.is_null() {
            let struct_size = sizeof_urb() + PACKETS_PER_URB * sizeof_packet_desc();
            unsafe { std::alloc::dealloc(self.raw, std::alloc::Layout::from_size_align(struct_size, 8).unwrap()); }
            self.raw = std::ptr::null_mut();
        }
        if !self.buffer.is_null() {
            unsafe { std::alloc::dealloc(self.buffer, std::alloc::Layout::from_size_align(URB_BUFFER_SIZE, 8).unwrap()); }
            self.buffer = std::ptr::null_mut();
        }
    }

    /// Hand the buffers over to the kernel (which may still be writing into
    /// them after we failed to unlink the URB). Leaks the memory on purpose:
    /// freeing it would let USB completions corrupt the process heap.
    fn leak(&mut self) {
        self.raw = std::ptr::null_mut();
        self.buffer = std::ptr::null_mut();
    }
}

#[cfg(target_os = "android")]
impl Drop for UrbSlot {
    fn drop(&mut self) { self.free(); }
}

// ── Driver ─────────────────────────────────────────────────────────────────

#[cfg(target_os = "android")]
// The URB ring holds heap-allocated buffers owned by this struct; it is only
// ever used from one thread at a time (the USB render thread), so it is safe
// to move/share between threads.
unsafe impl Send for UsbDac {}
#[cfg(target_os = "android")]
unsafe impl Sync for UsbDac {}

#[cfg(target_os = "android")]
pub struct UsbDac {
    fd: RawFd,
    interface: u8,
    alt_setting: u8,
    endpoint: u8,
    max_packet: u16,
    binterval: u8,
    high_speed: bool,
    subslot_size: u8,
    ac_interface: u8,
    clocks: Vec<(u8, u8)>,
    sample_rate: u32,
    active: AtomicBool,
    ring: Vec<UrbSlot>,
    submit_idx: usize,
    urbs_in_flight: usize,
    frame_accumulator: f64,
    residual_buf: Vec<u8>,
}


#[cfg(target_os = "android")]
fn hex_str(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{:02x}", b)).collect::<Vec<_>>().join(" ")
}

#[cfg(target_os = "android")]
impl UsbDac {
    /// Open a DAC over an fd provided by Kotlin (UsbManager.openDevice()).
    ///
    /// The caller (Kotlin) owns the fd, the interface claim, and the device
    /// connection lifecycle. Rust only parses descriptors and submits URBs.
    pub fn open_fd(fd: RawFd, interface: u8, raw_desc: Option<&[u8]>) -> io::Result<Self> {
        // Kotlin already claimed the interface (and set the configuration)
        // via UsbDeviceConnection.claimInterface(iface, true). Rust re-applies
        // the streaming alternate setting when needed (see ensure_alt_setting):
        // claiming the interface can unbind the kernel audio driver, and that
        // teardown may reset the interface to alternate setting 0 *after*
        // Kotlin called setInterface().

        // Speed detection: USB 2.0+ devices connected at high speed have
        // isochronous bInterval expressed in microframes (125 us), not 1 ms
        // frames. Packet sizing must use the right interval or playback runs
        // at the wrong rate.
        let mut high_speed = false;
        let mut dev_desc: Option<Vec<u8>> = None;
        if let Some(raw) = raw_desc {
            if raw.len() >= 4 {
                dev_desc = Some(raw[0..18.min(raw.len())].to_vec());
            }
        }
        if dev_desc.is_none() {
            dev_desc = get_descriptor(fd, DESC_DEVICE, 0, 18).ok();
        }
        if let Some(d) = dev_desc {
            if d.len() >= 4 {
                let bcd_usb = u16::from_le_bytes([d[2], d[3]]);
                high_speed = bcd_usb >= 0x0200;
                rexa_log(&format!("usb_dac: device bcdUSB=0x{bcd_usb:04x} high_speed={high_speed}"));
            }
        }

        // Parse config descriptor linearly. Endpoint descriptors may be
        // interleaved with class-specific descriptors, so walk every
        // descriptor and track the current interface + alternate setting.
        // Prefer the control-transfer read; fall back to Kotlin's raw
        // descriptor blob when the kernel returns an empty reply.
        let config_desc = match read_config_descriptor(fd) {
            Ok(d) if d.len() >= 9 => d,
            other => {
                let err_msg = match &other {
                    Ok(d) => format!("empty reply ({} bytes)", d.len()),
                    Err(e) => e.to_string(),
                };
                match raw_desc.and_then(find_config_in_raw) {
                    Some(d) => {
                        rexa_log(&format!(
                            "usb_dac: control read failed ({err_msg}), using Kotlin raw descriptors"
                        ));
                        d
                    }
                    None => {
                        return Err(match other {
                            Err(e) => e,
                            Ok(_) => io::Error::new(
                                io::ErrorKind::Other,
                                "empty config descriptor",
                            ),
                        })
                    }
                }
            }
        };
        rexa_log(&format!("usb_dac: config_desc len={} hex={}", config_desc.len(), hex_str(&config_desc)));
        let mut endpoint: Option<(u8, u16, u8, u8)> = None; // addr, max_packet, alt, binterval
        let mut current_iface: u8 = 0xFF;
        let mut current_alt: u8 = 0xFF;
        let mut offset = 9usize; // skip config header (9 bytes)
        while offset + 2 < config_desc.len() {
            let len = config_desc[offset] as usize;
            let dtype = config_desc[offset + 1];
            if len == 0 || offset + len > config_desc.len() { break; }
            if dtype == DESC_INTERFACE {
                current_iface = config_desc[offset + 2];
                current_alt = config_desc[offset + 3];
            } else if dtype == DESC_ENDPOINT {
                let addr = config_desc[offset + 2];
                let max_packet = u16::from_le_bytes([config_desc[offset + 4], config_desc[offset + 5]]) & 0x07ff;
                let binterval = if len >= 7 { config_desc[offset + 6] } else { 1 };
                // bmAttributes is at offset+3; isochronous = 0x01
                let ep_type_iso = (config_desc[offset + 3] & 0x03) == USB_ENDPOINT_ISOCHRONOUS;
                let is_out = (addr & 0x80) == 0;
                rexa_log(&format!("usb_dac: iface={} alt={} ep=0x{:02x} attrs=0x{:02x} max_packet={} bInterval={} out={} iso={}", current_iface, current_alt, addr, config_desc[offset + 3], max_packet, binterval, is_out, ep_type_iso));
                if current_iface == interface && ep_type_iso && is_out {
                    endpoint = Some((addr, max_packet, current_alt, binterval));
                    break;
                }
            }
            offset += len;
        }
        let (endpoint_addr, max_packet, alt_setting, binterval) = endpoint.ok_or_else(|| {
            io::Error::new(io::ErrorKind::NotFound, "no isochronous OUT endpoint found")
        })?;

        // Streaming format: the AS interface class-specific FORMAT_TYPE
        // descriptor tells us the sample container size (bSubslotSize). The
        // ADI-2 exposes 4-byte/32-bit samples, so sending 16-bit frames would
        // be interpreted as 32-bit samples and play at the wrong rate/pitch.
        let mut subslot_size: u8 = 2;
        let mut seen_target_iface = false;
        let mut offset = 9usize;
        while offset + 2 < config_desc.len() {
            let len = config_desc[offset] as usize;
            let dtype = config_desc[offset + 1];
            if len == 0 || offset + len > config_desc.len() { break; }
            if dtype == DESC_INTERFACE {
                seen_target_iface = config_desc[offset + 2] == interface
                    && config_desc[offset + 3] == alt_setting;
            } else if dtype == DESC_CS_INTERFACE && seen_target_iface && len >= 6
                && config_desc[offset + 2] == 0x02 // AS FORMAT_TYPE
            {
                let format_type = config_desc[offset + 3];
                let subslot = config_desc[offset + 4];
                let resolution = config_desc[offset + 5];
                if format_type == 0x01 && (subslot == 2 || subslot == 3 || subslot == 4) && subslot != 0 {
                    subslot_size = subslot;
                }
                rexa_log(&format!("usb_dac: format type={format_type} subslot={subslot} bits={resolution}"));
            }
            offset += len;
        }

        // Parse the Audio Control interface (subclass 0x01 = USB_SUBCLASS_AUDIOCONTROL)
        // and its UAC2 clock source descriptors, needed for UAC2 SET_CUR/GET_CUR.
        // NOTE: subclass 0x02 is AudioStreaming, not AudioControl.
        let mut ac_interface: u8 = 0xFF;
        let mut clocks: Vec<(u8, u8)> = Vec::new();
        let mut in_ac = false;
        let mut offset = 9usize;
        while offset + 2 < config_desc.len() {
            let len = config_desc[offset] as usize;
            let dtype = config_desc[offset + 1];
            if len == 0 || offset + len > config_desc.len() { break; }
            if dtype == DESC_INTERFACE {
                let subclass = config_desc[offset + 6];
                in_ac = subclass == 0x01; // USB_SUBCLASS_AUDIOCONTROL
                if in_ac {
                    ac_interface = config_desc[offset + 2];
                    rexa_log(&format!("usb_dac: AC interface id={ac_interface}"));
                }
            } else if dtype == DESC_CS_INTERFACE && in_ac && len >= 8 {
                let subtype = config_desc[offset + 2];
                if subtype == 0x0a { // UAC2 clock source
                    let clock_id = config_desc[offset + 3];
                    let bm_controls = config_desc[offset + 5];
                    clocks.push((clock_id, bm_controls));
                    rexa_log(&format!("usb_dac: clock source id={clock_id} bmAttributes=0x{:02x} bmControls=0x{bm_controls:02x}", config_desc[offset + 4]));
                }
            }
            offset += len;
        }
        rexa_log(&format!("usb_dac: endpoint addr=0x{endpoint_addr:02x} max_packet={max_packet} alt={alt_setting} bInterval={binterval} subslot={subslot_size}"));

        // Allocate ring buffer
        let mut ring = Vec::with_capacity(NUM_URBS);
        for _ in 0..NUM_URBS {
            ring.push(UrbSlot::new()?);
        }

        Ok(Self {
            fd,
            interface,
            alt_setting,
            endpoint: endpoint_addr,
            max_packet,
            binterval,
            high_speed,
            subslot_size,
            ac_interface,
            clocks,
            sample_rate: 48_000, // overwritten by set_sample_rate
            active: AtomicBool::new(false),
            ring,
            submit_idx: 0,
            urbs_in_flight: 0,
            frame_accumulator: 0.0,
            residual_buf: Vec::new(),
        })
    }

    /// Read the interface's current alternate setting (standard GET_INTERFACE).
    fn get_alt_setting(&self) -> Option<u8> {
        let mut buf = [0u8; 1];
        match control_transfer_in(self.fd, 0x81, 0x0A, 0, self.interface as u16, &mut buf) {
            Ok(n) if n >= 1 => Some(buf[0]),
            _ => None,
        }
    }

    fn set_alt_setting(&self, alt: u8) -> io::Result<()> {
        let mut s = UsbdevfsSetInterface {
            interface: self.interface as u32,
            altsetting: alt as u32,
        };
        let ret = ioctl(self.fd, USBDEVFS_SETINTERFACE, &mut s as *mut UsbdevfsSetInterface as *mut std::ffi::c_void);
        if ret < 0 { Err(io::Error::last_os_error()) } else { Ok(()) }
    }

    /// Make sure the streaming alternate setting is active. Returns true when
    /// the interface ends up at the streaming alt setting.
    fn ensure_alt_setting(&self) -> bool {
        let current = self.get_alt_setting();
        if current == Some(self.alt_setting) {
            return true;
        }
        if let Some(cur) = current {
            rexa_log(&format!("usb_dac: alt setting is {cur}, expected {} — re-applying", self.alt_setting));
        }
        match self.set_alt_setting(self.alt_setting) {
            Ok(()) => {
                let now = self.get_alt_setting();
                rexa_log(&format!("usb_dac: set alt {} -> now {now:?}", self.alt_setting));
                now == Some(self.alt_setting) || now.is_none()
            }
            Err(e) => {
                rexa_log(&format!("usb_dac: set alt {} failed: {e}", self.alt_setting));
                false
            }
        }
    }


    pub fn sample_rate(&self) -> u32 { self.sample_rate }

    /// Program the DAC's sample rate to track_rate. If the DAC rejects the
    /// requested rate, fall back to track_rate / 2, / 4, ... until the DAC
    /// accepts it (or we hit a floor). Returns the rate actually programmed
    /// (read back from the DAC whenever possible).
    pub fn apply_sample_rate(&mut self, track_rate: u32) -> u32 {
        let mut rate = track_rate.max(1);
        loop {
            if let Some(actual) = self.program_rate(rate) {
                self.sample_rate = actual;
                rexa_log(&format!("usb_dac: DAC programmed to {actual} Hz (track was {track_rate} Hz)"));
                return actual;
            }
            if rate <= 8000 || rate / 2 < 8000 {
                // Nothing worked — report the actual DAC rate if we can
                // read it back, otherwise the nominal requested rate.
                let truth = self.read_back_rate().unwrap_or(track_rate.max(1));
                self.sample_rate = truth;
                rexa_log(&format!("usb_dac: all rates failed; DAC is at {truth} Hz"));
                return truth;
            }
            rexa_log(&format!("usb_dac: DAC rejected {rate} Hz, trying {rate}/2", rate=rate));
            rate /= 2;
        }
    }

    /// Read back the DAC's current sample rate via UAC2 GET_CUR (interface)
    /// or UAC1 GET_CUR (endpoint). Returns Some(rate) on success.
    fn read_back_rate(&self) -> Option<u32> {
        self.read_back_rate_for(None)
    }

    /// Read back a specific clock source's rate (or any, if `clock_id` is None).
    fn read_back_rate_for(&self, clock_id: Option<u8>) -> Option<u32> {
        if self.ac_interface != 0xFF {
            for &(cid, _) in &self.clocks {
                if let Some(want) = clock_id {
                    if cid != want { continue; }
                }
                let mut buf = [0u8; 4];
                let w_index = (self.ac_interface as u16) | ((cid as u16) << 8);
                let ret = control_transfer_in(self.fd, 0xA1, 0x01, 0x0100, w_index, &mut buf);
                match &ret {
                    Ok(_) => {
                        let rate = u32::from_le_bytes(buf);
                        if rate > 0 {
                            rexa_log(&format!("usb_dac: GET_CUR readback rate={rate} (ac={} clock={cid})", self.ac_interface));
                            return Some(rate);
                        }
                        rexa_log(&format!("usb_dac: GET_CUR returned 0 (ac={} clock={cid})", self.ac_interface));
                    }
                    Err(e) => rexa_log(&format!(
                        "usb_dac: GET_CUR failed (ac={} clock={cid}, idx=0x{w_index:04x}): {e}",
                        self.ac_interface
                    )),
                }
            }
        }
        // UAC1 endpoint-style fallback. Only meaningful for devices with no
        // AudioControl clock sources: on UAC2 devices this request returns
        // garbage (observed: 0x23F30 on the ADI-2), so never trust it there.
        if self.ac_interface == 0xFF || self.clocks.is_empty() {
            let ep = self.endpoint & 0x0f;
            let mut buf = [0u8; 3];
            let ret = control_transfer_in(self.fd, 0xA2, 0x81, 0x0100, ep as u16, &mut buf);
            if let Ok(_) = ret {
                let rate = buf[0] as u32 | (buf[1] as u32) << 8 | (buf[2] as u32) << 16;
                // Reject implausible readbacks (uninitialised/garbage data).
                if (8000..=1_536_000).contains(&rate) && rate % 100 == 0 {
                    rexa_log(&format!("usb_dac: GET_CUR readback rate={rate} (endpoint)"));
                    return Some(rate);
                }
            }
        }
        None
    }

    /// Send the UAC SET_CUR control transfer. Returns Some(actual_rate) if
    /// the DAC accepted the rate (verified by a GET_CUR read-back where
    /// possible), or None if the DAC rejected it.
    fn program_rate(&self, rate: u32) -> Option<u32> {
        // UAC2: CLASS|INTERFACE|OUT = 0x21, wValue = SAM_FREQ<<8,
        // wIndex = ctrl_intf | (clock<<8)
        if self.ac_interface != 0xFF && !self.clocks.is_empty() {
            let data4 = rate.to_le_bytes();
            for &(clock_id, _) in &self.clocks {
                let w_index = (self.ac_interface as u16) | ((clock_id as u16) << 8);
                let uac2 = control_transfer_out(self.fd, 0x21, 0x01, 0x0100, w_index, &data4);
                match &uac2 {
                    Ok(_) => {}
                    Err(e) => rexa_log(&format!(
                        "usb_dac: UAC2 SET_CUR failed rate={rate} (ac={} clock={clock_id}, idx=0x{w_index:04x}): {e}",
                        self.ac_interface
                    )),
                }
                if uac2.is_ok() {
                    if let Some(readback) = self.read_back_rate_for(Some(clock_id)) {
                        if readback == rate {
                            rexa_log(&format!("usb_dac: UAC2 SET_CUR verified rate={rate} (ac={} clock={clock_id})", self.ac_interface));
                            return Some(readback);
                        }
                        rexa_log(&format!("usb_dac: UAC2 SET_CUR readback={readback} != requested {rate}"));
                    } else {
                        rexa_log(&format!("usb_dac: UAC2 SET_CUR sent rate={rate} (no readback)"));
                        return Some(rate);
                    }
                }
            }
        }
        // UAC1: CLASS|ENDPOINT|OUT = 0x22, wValue = SAMPLE_RATE<<8 = 0x0100, wIndex = endpoint addr
        let ep = self.endpoint & 0x0f;
        let data3 = [rate as u8, (rate >> 8) as u8, (rate >> 16) as u8];
        let uac1 = control_transfer_out(self.fd, 0x22, 0x01, 0x0100, ep as u16, &data3);
        if uac1.is_ok() {
            if let Some(readback) = self.read_back_rate() {
                if readback == rate {
                    rexa_log(&format!("usb_dac: UAC1 SET_CUR verified rate={rate}"));
                    return Some(readback);
                }
                rexa_log(&format!("usb_dac: UAC1 SET_CUR readback={readback} != requested {rate}"));
            } else {
                rexa_log(&format!("usb_dac: UAC1 SET_CUR sent rate={rate} (no readback)"));
                return Some(rate);
            }
        }
        rexa_log(&format!("usb_dac: SET_CUR rejected rate={rate} (uac1={:?}, ac_interface={:?})", uac1, self.ac_interface));
        None
    }

    pub fn set_sample_rate(&mut self, rate: u32) { self.sample_rate = rate; }

    /// Best-effort: put the DAC back on a rate the Android USB audio HAL is
    /// likely to open (48 kHz) before we hand the device back to the kernel.
    /// A clock left at the track rate could otherwise make the HAL fail to
    /// claim the device, which shows up as "USB off but still no sound".
    pub fn restore_default_rate(&mut self) {
        if let Some(actual) = self.program_rate(48000) {
            self.sample_rate = actual;
            rexa_log(&format!("usb_dac: restored default {actual} Hz for Android mixer"));
        } else {
            rexa_log("usb_dac: could not restore default 48000 Hz");
        }
    }

    pub fn max_packet(&self) -> u16 { self.max_packet }
    pub fn endpoint(&self) -> u8 { self.endpoint }

    fn submit_urb(&mut self, slot_raw: *mut u8, slot_buffer: *mut u8, pkt_sizes: &[u32], total_bytes: usize) -> io::Result<()> {
        let urb = slot_raw as *mut UsbdevfsUrb;
        unsafe {
            (*urb).type_ = USBDEVFS_URB_TYPE_ISO;
            (*urb).flags = USBDEVFS_URB_ISO_ASAP;
            (*urb).endpoint = self.endpoint & 0x0f;
            (*urb).status = 0;
            (*urb).buffer = slot_buffer;
            (*urb).buffer_length = total_bytes as i32;
            (*urb).actual_length = 0;
            (*urb).start_frame = 0;
            (*urb).number_of_packets = pkt_sizes.len() as i32;
            (*urb).error_count = 0;
            (*urb).signr = 0;
            (*urb).usercontext = std::ptr::null_mut();
            for (i, &size) in pkt_sizes.iter().enumerate() {
                let desc = (slot_raw as *mut u8).add(sizeof_urb() + i * sizeof_packet_desc()) as *mut UsbdevfsIsoPacketDesc;
                (*desc).length = size;
                (*desc).actual_length = 0;
                (*desc).status = 0;
            }
        }
        let ret = ioctl(self.fd, USBDEVFS_SUBMITURB, urb as *mut UsbdevfsUrb as *mut std::ffi::c_void);
        if ret < 0 { return Err(io::Error::last_os_error()); }
        self.submit_idx = (self.submit_idx + 1) % NUM_URBS;
        self.urbs_in_flight += 1;
        Ok(())
    }

    fn reap_oldest(&mut self, timeout_ms: u32) -> io::Result<bool> {
        let mut completed: *mut UsbdevfsUrb = std::ptr::null_mut();
        let iterations = (timeout_ms as u32) * 8; // ~125µs each
        for _ in 0..iterations {
            let ret = ioctl(self.fd, USBDEVFS_REAPURBNDELAY, &mut completed as *mut *mut UsbdevfsUrb as *mut std::ffi::c_void);
            if ret == 0 && !completed.is_null() {
                self.urbs_in_flight = self.urbs_in_flight.saturating_sub(1);
                return Ok(true);
            }
            if ret < 0 {
                let err = io::Error::last_os_error();
                if err.raw_os_error() == Some(libc::EAGAIN) {
                    std::thread::sleep(std::time::Duration::from_micros(125));
                    continue;
                }
                return Err(err);
            }
            std::thread::sleep(std::time::Duration::from_micros(125));
        }
        Ok(false) // timeout
    }

    /// Submit interleaved stereo PCM (f32, -1..=1). The container size is
    /// taken from the DAC's format descriptor (2/3/4 bytes per sample). Blocks
    /// when the URB ring is full.
    pub fn write_pcm(&mut self, pcm: &[f32]) -> io::Result<()> {
        if pcm.is_empty() { return Ok(()); }
        let subslot = self.subslot_size as usize;
        let bytes_per_frame = 2 * subslot; // 2 channels
        let mut data: Vec<u8> = Vec::with_capacity(pcm.len() * subslot);
        for &s in pcm {
            let v = s.clamp(-1.0, 1.0);
            match subslot {
                2 => {
                    let x = (v * 32767.0) as i16;
                    data.extend_from_slice(&x.to_le_bytes());
                }
                3 => {
                    let x = (v * 8388607.0) as i32;
                    let b = x.to_le_bytes();
                    data.extend_from_slice(&b[0..3]);
                }
                _ => {
                    let x = (v * 2147483647.0) as i32;
                    data.extend_from_slice(&x.to_le_bytes());
                }
            }
        }
        // Prepend residual from previous call
        if !self.residual_buf.is_empty() {
            let mut merged = std::mem::take(&mut self.residual_buf);
            merged.extend_from_slice(&data);
            data = merged;
        }
        let mut offset = 0usize;
        // Packet interval: high-speed isochronous bInterval is in microframes
        // (2^(bInterval-1) * 125 us); full-speed is in 1 ms frames. Packets
        // must only carry one interval worth of audio or playback runs fast.
        let interval_us = if self.high_speed {
            125u64 * (1u64 << (self.binterval.max(1).min(16) - 1))
        } else {
            1000u64 * self.binterval.max(1) as u64
        };
        let fpmf = self.sample_rate as f64 * interval_us as f64 / 1_000_000.0;
        while offset < data.len() {
            let mut pkt_sizes: Vec<u32> = Vec::with_capacity(PACKETS_PER_URB);
            let mut urb_bytes = 0usize;
            for _ in 0..PACKETS_PER_URB {
                let remaining = data.len() - offset - urb_bytes;
                if remaining <= 0 { break; }
                let acc = self.frame_accumulator + fpmf;
                let max_frames = (self.max_packet as usize / bytes_per_frame).max(1);
                let frames = (acc as usize).min(max_frames);
                let b = frames * bytes_per_frame;
                if b == 0 || b > remaining { break; }
                self.frame_accumulator = acc - frames as f64;
                pkt_sizes.push(b as u32);
                urb_bytes += b;
            }
            if pkt_sizes.is_empty() || urb_bytes == 0 {
                // Not enough data for a full URB — save for next call
                let leftover = data.len() - offset;
                if leftover > 0 {
                    self.residual_buf = data[offset..].to_vec();
                }
                break;
            }
            if self.urbs_in_flight >= NUM_URBS {
                // Block until at least one URB completes so the thread stays
                // in sync with the DAC instead of racing ahead. Bounded wait:
                // if the DAC is stalled we return an error rather than hang.
                let mut waited = 0u32;
                while self.urbs_in_flight >= NUM_URBS {
                    if self.reap_oldest(100)? { break; }
                    waited += 100;
                    if waited >= 2000 {
                        rexa_log("usb_dac: reap timeout (ring full)");
                        return Err(io::Error::new(io::ErrorKind::TimedOut, "reap timeout"));
                    }
                }
            }
            let slot_raw = self.ring[self.submit_idx].raw;
            let slot_buffer = self.ring[self.submit_idx].buffer;
            unsafe {
                std::ptr::copy_nonoverlapping(data[offset..offset + urb_bytes].as_ptr(), slot_buffer, urb_bytes);
            }
            if let Err(e) = self.submit_urb(slot_raw, slot_buffer, &pkt_sizes, urb_bytes) {
                // ENOENT means the kernel no longer has the endpoint active:
                // the streaming alternate setting was reset (kernel audio driver
                // teardown after we force-claimed the interface). Re-apply it and
                // retry this URB once.
                if e.raw_os_error() == Some(libc::ENOENT) && self.ensure_alt_setting() {
                    if let Err(e2) = self.submit_urb(slot_raw, slot_buffer, &pkt_sizes, urb_bytes) {
                        rexa_log(&format!("usb_dac: submit_urb retry failed: {e2}"));
                        return Err(e2);
                    }
                } else {
                    rexa_log(&format!("usb_dac: submit_urb failed: {e}"));
                    return Err(e);
                }
            }
            offset += urb_bytes;
        }
        Ok(())
    }

    /// Stop the DAC. Unlinks every queued URB and drains it before the ring
    /// buffers are freed. Without this the kernel keeps writing USB completion
    /// data into freed heap memory (which showed up as random SIGSEGVs in
    /// libbinder later on). Does NOT close the fd or release the interface —
    /// Kotlin owns both.
    pub fn close(&mut self) -> io::Result<()> {
        self.active.store(false, Ordering::Release);
        if self.urbs_in_flight > 0 {
            for slot in self.ring.iter() {
                // Synchronously unlink. Returns EINVAL if the URB already
                // completed or was never submitted; harmless.
                ioctl(self.fd, USBDEVFS_DISCARDURB, slot.raw as *mut std::ffi::c_void);
            }
            let deadline = std::time::Instant::now() + std::time::Duration::from_millis(300);
            loop {
                if self.urbs_in_flight == 0 || std::time::Instant::now() >= deadline {
                    break;
                }
                match self.reap_oldest(20) {
                    Ok(true) => {}
                    _ => break,
                }
            }
        }
        if self.urbs_in_flight > 0 {
            rexa_log(&format!(
                "usb_dac: {} URBs still in flight at close; leaking ring buffers",
                self.urbs_in_flight
            ));
            for slot in self.ring.iter_mut() {
                slot.leak();
            }
            self.urbs_in_flight = 0;
        }
        rexa_log("usb_dac: closed");
        Ok(())
    }
}

#[cfg(target_os = "android")]
impl Drop for UsbDac {
    fn drop(&mut self) {
        let _ = self.close();
    }
}

// ── Player-side wrapper ───────────────────────────────────────────────────

pub struct UsbDacController {
    #[cfg(target_os = "android")]
    dac: Option<UsbDac>,
    #[cfg(target_os = "android")]
    pending_fd: Option<RawFd>,
    #[cfg(target_os = "android")]
    pending_interface: u8,
    #[cfg(target_os = "android")]
    pending_desc: Option<Vec<u8>>,
    #[cfg(target_os = "android")]
    status: Arc<Mutex<String>>,
}

impl UsbDacController {
    pub fn new() -> Self {
        Self {
            #[cfg(target_os = "android")]
            dac: None,
            #[cfg(target_os = "android")]
            pending_fd: None,
            #[cfg(target_os = "android")]
            pending_interface: 0,
            #[cfg(target_os = "android")]
            pending_desc: None,
            #[cfg(target_os = "android")]
            status: Arc::new(Mutex::new("USB DAC: off".to_string())),
        }
    }

    /// Kotlin passes the fd from UsbDeviceConnection.getFileDescriptor() and
    /// the interface index it claimed. Rust stores this and uses it when the
    /// DAC is enabled.
    #[cfg(target_os = "android")]
    pub fn set_fd(&mut self, fd: RawFd, interface: u8) {
        self.pending_fd = Some(fd);
        self.pending_interface = interface;
    }

    /// Same as [set_fd], plus the raw descriptors Android exposes through
    /// `UsbDeviceConnection.getRawDescriptors()`. Used as a fallback when the
    /// kernel refuses to return the config descriptor via usbfs.
    #[cfg(target_os = "android")]
    pub fn set_fd_with_desc(&mut self, fd: RawFd, interface: u8, desc: Option<Vec<u8>>) {
        self.set_fd(fd, interface);
        self.pending_desc = desc;
    }

    pub fn actual_rate(&self) -> u32 {
        #[cfg(target_os = "android")]
        {
            self.dac.as_ref().map(|d| d.sample_rate()).unwrap_or(0)
        }
        #[cfg(not(target_os = "android"))]
        {
            0
        }
    }

    pub fn set_enabled(&mut self, enabled: bool, sample_rate: u32) -> bool {
        #[cfg(not(target_os = "android"))]
        {
            let _ = enabled;
            return false;
        }
        #[cfg(target_os = "android")]
        {
            if enabled {
                // Tear down a previous instance first. It shares the same fd,
                // so its pending URBs must be unlinked and drained before we
                // allocate a new ring (otherwise the kernel completes them
                // into freed memory).
                if self.dac.is_some() {
                    self.close();
                }
                let fd = match self.pending_fd {
                    Some(f) => f,
                    None => {
                        if let Ok(mut s) = self.status.lock() { *s = "USB DAC: no fd set (Kotlin must call setUsbDacFd first)".to_string(); }
                        rexa_log("usb_dac: enable FAILED: no fd set");
                        return false;
                    }
                };
                match UsbDac::open_fd(fd, self.pending_interface, self.pending_desc.as_deref()) {
                    Ok(mut dac) => {
                        let actual = dac.apply_sample_rate(sample_rate.max(1));
                        dac.set_sample_rate(actual);
                        // Claiming the interface can unbind the kernel audio
                        // driver, whose teardown resets the alt setting to 0.
                        // Make sure the streaming alt setting is active before
                        // the first URB is submitted.
                        if !dac.ensure_alt_setting() {
                            rexa_log("usb_dac: warning: streaming alt setting not active");
                        }
                        let info = format!("USB DAC: {} Hz, max_packet={}", dac.sample_rate(), dac.max_packet());
                        dac.active.store(true, Ordering::Release);
                        self.dac = Some(dac);
                        if let Ok(mut s) = self.status.lock() { *s = info.clone(); }
                        rexa_log(&format!("usb_dac: enabled ({info})"));
                        true
                    }
                    Err(e) => {
                        if let Ok(mut s) = self.status.lock() { *s = format!("USB DAC: failed: {e}"); }
                        rexa_log(&format!("usb_dac: enable FAILED: {e}"));
                        false
                    }
                }
            } else {
                if let Some(dac) = self.dac.as_mut() {
                    dac.restore_default_rate();
                }
                self.close();
                if let Ok(mut s) = self.status.lock() { *s = "USB DAC: off".to_string(); }
                true
            }
        }
    }

    pub fn status(&self) -> String {
        #[cfg(target_os = "android")]
        {
            self.status.lock().map(|s| s.clone()).unwrap_or_else(|_| "USB DAC: unknown".to_string())
        }
        #[cfg(not(target_os = "android"))]
        {
            "USB DAC: off (not available on this platform)".to_string()
        }
    }

    pub fn write_pcm(&mut self, pcm: &[f32]) -> io::Result<()> {
        #[cfg(not(target_os = "android"))]
        {
            let _ = pcm;
            return Ok(());
        }
        #[cfg(target_os = "android")]
        {
            if let Some(dac) = self.dac.as_mut() {
                dac.write_pcm(pcm)
            } else {
                Err(io::Error::new(io::ErrorKind::NotConnected, "USB DAC not enabled"))
            }
        }
    }

    pub fn is_enabled(&self) -> bool {
        #[cfg(target_os = "android")]
        {
            self.dac.as_ref().map(|d| d.active.load(Ordering::Acquire)).unwrap_or(false)
        }
        #[cfg(not(target_os = "android"))]
        {
            false
        }
    }

    pub fn close(&mut self) {
        #[cfg(target_os = "android")]
        {
            if let Some(mut dac) = self.dac.take() {
                let _ = dac.close();
            }
        }
    }
}

impl Drop for UsbDacController {
    fn drop(&mut self) { self.close(); }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn controller_starts_disabled() {
        let c = UsbDacController::new();
        assert!(!c.is_enabled());
        assert!(c.status().contains("off"));
    }
}
