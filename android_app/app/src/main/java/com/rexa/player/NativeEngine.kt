package com.rexa.player

object NativeEngine {
    init {
        System.loadLibrary("c++_shared")
        System.loadLibrary("rexa_android")
    }

    external fun initHrirBank(bytes: ByteArray): Boolean
    external fun loadTrack(path: String): Int
    external fun setPlaying(playing: Boolean)
    external fun setDspEnabled(enabled: Boolean)
    external fun setVolume(volume: Float)
    external fun startDebugRecord(path: String): Boolean
    external fun stopDebugRecord()
    external fun seek(ratio: Float)
    external fun getProgress(): Float
    external fun getDurationSec(): Float
    external fun consumeFinished(): Boolean
    external fun getSampleRate(): Int
    external fun getOutputInfo(): String

    external fun startCapture(sampleRate: Int): Boolean
    external fun stopCapture()
    external fun pushCapturePcm(pcm: ShortArray, frames: Int)

    external fun setBitPerfect(enabled: Boolean)
    external fun isBitPerfect(): Boolean

    external fun setUsbDacFd(fd: Int, interfaceIndex: Int, descriptors: ByteArray?): Boolean
    external fun setUsbDacEnabled(enabled: Boolean): Boolean
    external fun restartOutput(deviceId: Int)
    external fun getUsbDacStatus(): String
    external fun isUsbDacEnabled(): Boolean

    external fun release()
    external fun setDebugLogPath(path: String)
}
