package com.rexa.player

import android.content.Context
import android.content.Intent
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager
import android.app.PendingIntent
import android.media.AudioDeviceInfo
import android.media.AudioManager

/**
 * Owns the USB DAC connection for the Android edition.
 *
 * The fd returned by UsbDeviceConnection.getFileDescriptor() is handed to the
 * Rust engine (via NativeEngine.setUsbDacFd) which parses descriptors and
 * writes PCM via usbfs ioctls. Kotlin owns the fd lifecycle: the connection
 * is held here (never GC'd) and released/closed explicitly in [release].
 *
 * This is a best-effort enhancement: the Rust driver requires an isochronous
 * OUT endpoint (class 1, audio). If the device does not expose one, enable()
 * fails and the caller falls back to the normal output path.
 */
object UsbDacManager {

    const val TAG = "UsbDac"
    const val ACTION_USB_PERMISSION = "com.rexa.player.USB_PERMISSION"

    /** Invoked with true/false when the system delivers the USB permission broadcast. */
    var onPermissionResult: ((Boolean) -> Unit)? = null

    sealed class EnableResult {
        data object Success : EnableResult()
        data class NeedsPermission(val pendingIntent: PendingIntent) : EnableResult()
        data class Failed(val reason: String) : EnableResult()
    }

    private var connection: UsbDeviceConnection? = null
    private var device: UsbDevice? = null
    private var interfaceIndex: Int = -1
    private var appContext: Context? = null
    private var claimedInterfaces: List<UsbInterface> = emptyList()

    private fun usbManager(context: Context): UsbManager? =
        context.getSystemService(Context.USB_SERVICE) as? UsbManager

    /**
     * Finds the connected USB audio device that exposes an isochronous OUT
     * endpoint (the playback path for USB audio class devices).
     */
    fun findAudioDevice(context: Context): UsbDevice? {
        val usb = usbManager(context) ?: return null
        // Most USB audio DACs report bDeviceClass = 0 (vendor-specific) and
        // carry the audio class at the interface level, so scan interfaces
        // rather than only the device descriptor.
        return usb.deviceList.values.firstOrNull { dev ->
            for (i in 0 until dev.interfaceCount) {
                if (hasIsoOutEndpoint(dev.getInterface(i))) return@firstOrNull true
            }
            false
        }
    }

    /**
     * Returns the index of the first interface on [dev] that is a USB audio
     * class interface (or vendor-specific audio-ish interface) carrying an
     * isochronous OUT endpoint — the playback path for USB audio class DACs.
     */
    private fun findIsoOutInterface(dev: UsbDevice): Int {
        for (i in 0 until dev.interfaceCount) {
            val iface = dev.getInterface(i)
            if (iface.interfaceClass == UsbConstants.USB_CLASS_AUDIO && hasIsoOutEndpoint(iface)) {
                return i
            }
        }
        // Fall back to any interface with an isochronous OUT endpoint.
        for (i in 0 until dev.interfaceCount) {
            if (hasIsoOutEndpoint(dev.getInterface(i))) return i
        }
        return -1
    }

    private fun hasIsoOutEndpoint(iface: UsbInterface): Boolean {
        for (i in 0 until iface.endpointCount) {
            val ep = iface.getEndpoint(i)
            if (ep.type == UsbConstants.USB_ENDPOINT_XFER_ISOC &&
                ep.direction == UsbConstants.USB_DIR_OUT
            ) return true
        }
        return false
    }

    fun hasPermission(context: Context, device: UsbDevice): Boolean =
        usbManager(context)?.hasPermission(device) == true

    /**
     * Builds the PendingIntent required by UsbManager.requestPermission.
     * The system shows the permission dialog when this is launched; the caller
     * should check permission state on the next ON_RESUME.
     */
    fun permissionIntent(context: Context, device: UsbDevice): PendingIntent {
        val intent = Intent(ACTION_USB_PERMISSION)
        return PendingIntent.getBroadcast(
            context, 0, intent,
            PendingIntent.FLAG_IMMUTABLE
        )
    }

    /**
     * Opens the DAC and hands the fd to Rust. On success the DAC is live and
     * the caller must call [release] when the user turns it off.
     */
    fun enable(context: Context): EnableResult {
        appContext = context.applicationContext
        val usb = usbManager(context) ?: return EnableResult.Failed("USB service unavailable")
        for (d in usb.deviceList.values) {
            DebugLog.event(TAG, "device vid=${d.vendorId} pid=${d.productId} class=${d.deviceClass} ifaces=${d.interfaceCount}")
        }
        val dev = findAudioDevice(context)
            ?: return EnableResult.Failed("No USB audio device found")

        if (!usb.hasPermission(dev)) {
            DebugLog.event(TAG, "permission missing — requesting")
            val intent = permissionIntent(context, dev)
            usb.requestPermission(dev, intent)
            return EnableResult.NeedsPermission(intent)
        }

        // Pick the interface carrying the isochronous OUT endpoint.
        val ifaceIndex = findIsoOutInterface(dev)
        if (ifaceIndex < 0) {
            return EnableResult.Failed("No audio interface with isochronous OUT endpoint on USB device")
        }
        val ifaceId = dev.getInterface(ifaceIndex).id
        DebugLog.event(TAG, "using interface index $ifaceIndex (id=$ifaceId class=${dev.getInterface(ifaceIndex).interfaceClass})")

        val conn = usb.openDevice(dev)
            ?: return EnableResult.Failed("Failed to open USB device")
        val iface = dev.getInterface(ifaceIndex)

        // Claim every interface of the device, not just the streaming one.
        // The AudioControl interface (id 0) carries the UAC2 clock source:
        // usbfs refuses class requests to an interface that this fd has not
        // claimed, and a half-detached kernel audio driver can reset the
        // streaming alternate setting. Claiming all interfaces force-detaches
        // snd-usb-audio for good so the alt setting sticks.
        val claimed = mutableListOf<UsbInterface>()
        fun claim(i: UsbInterface): Boolean {
            if (claimed.any { it.id == i.id }) return true
            val ok = conn.claimInterface(i, true)
            DebugLog.event(TAG, "claim iface id=${i.id} class=${i.interfaceClass} ok=$ok")
            if (ok) claimed.add(i)
            return ok
        }
        if (!claim(iface)) {
            conn.close()
            return EnableResult.Failed("Failed to claim audio interface")
        }
        for (i in 0 until dev.interfaceCount) {
            val other = dev.getInterface(i)
            if (other.id != iface.id && other.interfaceClass == UsbConstants.USB_CLASS_AUDIO) {
                claim(other)
            }
        }
        claimedInterfaces = claimed.toList()

        // claimInterface() leaves the interface at alternate setting 0 (control).
        // The isochronous OUT endpoint lives in the streaming alternate setting —
        // without setInterface() the kernel never activates it and URBs go nowhere.
        val altSetting = iface.alternateSetting
        if (altSetting > 0 && !conn.setInterface(iface)) {
            releaseClaimed(conn)
            conn.close()
            return EnableResult.Failed("Failed to set streaming alternate setting $altSetting")
        }
        DebugLog.event(TAG, "claimed iface id=$ifaceId alternateSetting=$altSetting")

        val fd = conn.fileDescriptor
        if (fd < 0) {
            releaseClaimed(conn)
            conn.close()
            return EnableResult.Failed("Failed to get file descriptor")
        }

        // Hand the fd to Rust. Rust does NOT close the fd — Kotlin owns it.
        // Also pass the raw descriptors: on some kernels/devices a usbfs
        // GET_DESCRIPTOR(configuration) returns nothing, and Rust needs the
        // endpoints/clock sources to drive the DAC.
        val rawDesc = runCatching { conn.rawDescriptors }.getOrNull()
        DebugLog.event(TAG, "raw descriptors: ${rawDesc?.size ?: 0} bytes")
        val fdOk = NativeEngine.setUsbDacFd(fd, ifaceId, rawDesc)
        if (!fdOk) {
            releaseClaimed(conn)
            conn.close()
            return EnableResult.Failed("Rust rejected the fd")
        }

        val ok = NativeEngine.setUsbDacEnabled(true)
        if (!ok) {
            val status = NativeEngine.getUsbDacStatus()
            releaseClaimed(conn)
            conn.close()
            return EnableResult.Failed("Rust failed to enable DAC ($status)")
        }

        connection = conn
        device = dev
        interfaceIndex = ifaceIndex
        DebugLog.event(TAG, "enabled iface=$ifaceIndex fd=$fd status=${NativeEngine.getUsbDacStatus()}")
        return EnableResult.Success
    }

    /**
     * Stops the DAC, releases the interface and closes the connection.
     * Safe to call anytime.
     */
    fun release() {
        DebugLog.event(TAG, "release")
        val conn = connection
        val dev = device
        val ifaceIdx = interfaceIndex
        connection = null
        device = null
        interfaceIndex = -1
        val wasActive = conn != null && dev != null && ifaceIdx >= 0

        // Stop the Rust USB renderer and drain its URBs while the fd is still
        // valid. This does not re-open the normal output path on purpose.
        // Only do this when a DAC was actually enabled — otherwise this would
        // close the regular output stream and never reopen it.
        if (wasActive) {
            NativeEngine.setUsbDacEnabled(false)
        }

        conn?.let { c ->
            for (iface in claimedInterfaces) {
                runCatching { c.releaseInterface(iface) }
            }
            runCatching { c.close() }
        }
        claimedInterfaces = emptyList()

        if (wasActive) routeOutputAfterUsbRelease()
    }

    /**
     * Re-opens the normal (Android mixer) output after the DAC was released.
     *
     * Prefer whatever output is actually connected now — USB if the DAC is
     * still plugged in (Android's mixer will drive it again once
     * snd-usb-audio re-binds), otherwise Bluetooth, wired, then the speaker.
     * Never force the speaker just because the USB route looked stale: after
     * a short settle delay the detached card is valid again.
     */
    private fun routeOutputAfterUsbRelease() {
        val ctx = appContext
        if (ctx == null) {
            NativeEngine.restartOutput(0)
            return
        }
        Thread({
            // Let AudioPolicy / snd-usb-audio re-bind the card we just handed
            // back. Re-opening too early latches a dead route (silence).
            Thread.sleep(600)
            val am = ctx.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
            val devs = runCatching {
                am?.getDevices(AudioManager.GET_DEVICES_OUTPUTS)?.toList()
            }.getOrNull().orEmpty()
            val target = pickMixerOutput(devs)
            DebugLog.event(
                TAG,
                "restart output device=${target?.id} type=${target?.type} devs=" +
                    devs.joinToString { "${it.id}:${it.type}" },
            )
            NativeEngine.restartOutput(target?.id ?: 0)
        }, "rexa-output-route").start()
    }

    /** Priority: USB → Bluetooth → wired → speaker, i.e. what is connected now. */
    private fun pickMixerOutput(devs: List<AudioDeviceInfo>): AudioDeviceInfo? {
        fun firstOf(vararg types: Int) =
            devs.firstOrNull { dev -> types.any { it == dev.type } }
        return firstOf(
            AudioDeviceInfo.TYPE_USB_DEVICE,
            AudioDeviceInfo.TYPE_USB_HEADSET,
            AudioDeviceInfo.TYPE_USB_ACCESSORY,
        ) ?: firstOf(
            AudioDeviceInfo.TYPE_BLUETOOTH_A2DP,
            AudioDeviceInfo.TYPE_BLUETOOTH_SCO,
        ) ?: firstOf(
            AudioDeviceInfo.TYPE_WIRED_HEADSET,
            AudioDeviceInfo.TYPE_WIRED_HEADPHONES,
            AudioDeviceInfo.TYPE_LINE_ANALOG,
            AudioDeviceInfo.TYPE_LINE_DIGITAL,
        ) ?: firstOf(
            AudioDeviceInfo.TYPE_BUILTIN_SPEAKER,
        ) ?: devs.firstOrNull()
    }

    /** True if a DAC is currently held open. */
    fun isActive(): Boolean = connection != null

    private fun releaseClaimed(conn: UsbDeviceConnection) {
        for (iface in claimedInterfaces) {
            runCatching { conn.releaseInterface(iface) }
        }
        claimedInterfaces = emptyList()
    }
}
