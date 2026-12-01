fn main() {
    // Oboe needs the Android NDK C++ runtime. Keep host `cargo test`
    // independent of the NDK by only emitting these links for Android.
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("android") {
        // NDK r27 no longer ships the static libc++ archives used by the old
        // prototype; link the shared runtime that cargo-ndk packages instead.
        println!("cargo:rustc-link-lib=c++_shared");
    }
}
