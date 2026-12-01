/// Fixed-capacity stereo PCM ring shared by the AudioRecord reader thread and
/// the Oboe callback. All storage is allocated up front.
pub struct PcmRing {
    buffer: Vec<f32>,
    head: usize,
    write: usize,
    len: usize,
}

impl PcmRing {
    pub fn new(frames: usize) -> Self {
        let frames = frames.max(1);
        Self {
            buffer: vec![0.0; frames * 2],
            head: 0,
            write: 0,
            len: 0,
        }
    }

    pub fn clear(&mut self) {
        self.head = 0;
        self.write = 0;
        self.len = 0;
    }

    pub fn push_i16(&mut self, pcm: &[i16], frames: usize) {
        let capacity = self.buffer.len() / 2;
        let frames = frames.min(pcm.len() / 2).min(capacity);
        for frame in 0..frames {
            let index = self.write * 2;
            self.buffer[index] = pcm[frame * 2] as f32 / 32768.0;
            self.buffer[index + 1] = pcm[frame * 2 + 1] as f32 / 32768.0;
            self.write = (self.write + 1) % capacity;
        }
        self.len = (self.len + frames).min(capacity);
        if self.len == capacity {
            self.head = self.write;
        }
    }

    /// Copies exactly `out.len() / 2` frames when available. On underrun it
    /// writes silence and returns false without consuming a partial block.
    pub fn read_stereo(&mut self, out: &mut [f32]) -> bool {
        let frames = out.len() / 2;
        if frames == 0 {
            return true;
        }
        if self.len < frames {
            out.fill(0.0);
            return false;
        }
        let capacity = self.buffer.len() / 2;
        for frame in 0..frames {
            let index = (self.head + frame) % capacity;
            out[frame * 2] = self.buffer[index * 2];
            out[frame * 2 + 1] = self.buffer[index * 2 + 1];
        }
        self.head = (self.head + frames) % capacity;
        self.len -= frames;
        true
    }

    pub fn available_frames(&self) -> usize {
        self.len
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ring_buffers_and_converts_i16_stereo() {
        let mut ring = PcmRing::new(8);
        let pcm = [0i16, 16384, -16384, 32767];
        ring.push_i16(&pcm, 2);
        assert_eq!(ring.available_frames(), 2);

        let mut out = [0.0f32; 4];
        assert!(ring.read_stereo(&mut out));
        assert!((out[1] - 0.5).abs() < 1e-5);
        assert!((out[2] + 0.5).abs() < 1e-5);
        assert_eq!(ring.available_frames(), 0);

        assert!(!ring.read_stereo(&mut out));
        assert_eq!(out, [0.0; 4]);
    }

    #[test]
    fn ring_overwrites_oldest_frames_when_full() {
        let mut ring = PcmRing::new(2);
        for value in 0..6 {
            ring.push_i16(&[value, value], 1);
        }
        assert_eq!(ring.available_frames(), 2);
        let mut out = [0.0f32; 4];
        assert!(ring.read_stereo(&mut out));
        assert!((out[0] - 4.0 / 32768.0).abs() < 1e-6);
        assert!((out[2] - 5.0 / 32768.0).abs() < 1e-6);
    }
}
