//! Frames on a wire that may lose or change bytes: consistent overhead byte stuffing (COBS),
//! a zero between two frames, and a CRC at the end of each.

/// The longest payload of a frame, its check left out.
pub const LONGEST: usize = 512;
/// Room for a whole frame on the wire.
pub const ON_WIRE: usize = LONGEST + 2 + (LONGEST + 2) / 254 + 2;

/// CRC-16/CCITT-FALSE: polynomial 0x1021, starting from 0xFFFF.
pub fn crc16(bytes: &[u8]) -> u16 {
    bytes.iter().fold(0xFFFF, |crc, &b| {
        let mut x = (crc >> 8) as u8 ^ b;
        x ^= x >> 4;
        let x = u16::from(x);
        (crc << 8) ^ (x << 12) ^ (x << 5) ^ x
    })
}

/// Writes the frame of `payload` into `out`; its length, or `None` when it does not fit.
pub fn encode(payload: &[u8], out: &mut [u8]) -> Option<usize> {
    if payload.len() > LONGEST {
        return None;
    }
    let check = crc16(payload).to_le_bytes();
    let mut code_at = 0;
    let mut at = 1;
    let mut code = 1_u8;
    for &b in payload.iter().chain(&check) {
        if b != 0 {
            *out.get_mut(at)? = b;
            at += 1;
            code += 1;
        }
        if b == 0 || code == 0xFF {
            *out.get_mut(code_at)? = code;
            code_at = at;
            at += 1;
            code = 1;
        }
    }
    *out.get_mut(code_at)? = code;
    *out.get_mut(at)? = 0;
    Some(at + 1)
}

/// Puts back together the frames that arrive byte after byte.
pub struct Deframer {
    bytes: [u8; LONGEST + 2],
    len: usize,
    left: u8,     // bytes before the next code
    zero: bool,   // the code just read stands for a zero, once another one follows
    broken: bool, // too long, or cut: wait for the next frame
    /// Frames thrown away since the start.
    pub lost: u32,
}

impl Default for Deframer {
    fn default() -> Self {
        Self::new()
    }
}

impl Deframer {
    /// Nothing received yet.
    pub const fn new() -> Self {
        Self {
            bytes: [0; LONGEST + 2],
            len: 0,
            left: 0,
            zero: false,
            broken: false,
            lost: 0,
        }
    }

    /// Takes one byte; the payload of the frame that it ends, if it is whole.
    pub fn push(&mut self, b: u8) -> Option<&[u8]> {
        if b == 0 {
            let len = self.len;
            let whole = !self.broken && self.left == 0 && len >= 2;
            let empty = self.left == 0 && !self.zero && !self.broken;
            (self.len, self.left, self.zero, self.broken) = (0, 0, false, false);
            if whole {
                let (payload, check) = self.bytes[..len].split_at(len - 2);
                if crc16(payload).to_le_bytes() == *check {
                    return Some(&self.bytes[..len - 2]);
                }
            }
            if !empty {
                self.lost += 1;
            }
            return None;
        }
        if self.left == 0 {
            if self.zero {
                self.store(0);
            }
            self.left = b - 1;
            self.zero = b != 0xFF;
        } else {
            self.store(b);
            self.left -= 1;
        }
        None
    }

    fn store(&mut self, b: u8) {
        if let Some(slot) = self.bytes.get_mut(self.len) {
            *slot = b;
            self.len += 1;
        } else {
            self.broken = true;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn wire(payload: &[u8]) -> Vec<u8> {
        let mut out = [0; ON_WIRE];
        let n = encode(payload, &mut out).unwrap();
        out[..n].to_vec()
    }

    fn read(d: &mut Deframer, bytes: &[u8]) -> Vec<Vec<u8>> {
        bytes
            .iter()
            .filter_map(|&b| d.push(b).map(<[u8]>::to_vec))
            .collect()
    }

    #[test]
    fn the_check_is_the_usual_one() {
        assert_eq!(crc16(b"123456789"), 0x29B1);
    }

    #[test]
    fn every_payload_comes_back() {
        let mut d = Deframer::new();
        for n in 0..=LONGEST {
            for step in [0_usize, 1, 7, 255] {
                let payload: Vec<u8> = (0..n).map(|i| (i * step) as u8).collect();
                let frame = wire(&payload);
                assert_eq!(frame.iter().filter(|&&b| b == 0).count(), 1);
                assert_eq!(read(&mut d, &frame), [payload]);
            }
        }
        assert_eq!(d.lost, 0);
        assert!(encode(&[0; LONGEST + 1], &mut [0; ON_WIRE]).is_none());
        assert!(encode(&[1; 40], &mut [0; 20]).is_none());
    }

    #[test]
    fn a_changed_byte_is_seen_and_the_next_frame_is_read() {
        let good = wire(b"walk");
        for k in 0..good.len() - 1 {
            for flip in 1..=255_u8 {
                let mut bad = good.clone();
                bad[k] ^= flip;
                bad.extend(&good);
                let mut d = Deframer::new();
                let got = read(&mut d, &bad);
                assert_eq!(got.last().unwrap(), b"walk");
                assert!(got.len() == 1, "{k} {flip}");
                assert!(d.lost > 0);
            }
        }
    }

    #[test]
    fn noise_never_stops_it() {
        let mut d = Deframer::new();
        for _ in 0..3 * LONGEST {
            assert!(d.push(0x55).is_none());
        }
        assert!(d.push(0).is_none());
        assert_eq!(read(&mut d, &[0, 0, 0]).len(), 0);
        assert_eq!(read(&mut d, &wire(b"ok")), [b"ok"]);
        assert_eq!(d.lost, 1);
        // Frames cut as soon as they begin.
        assert_eq!(read(&mut d, &[1, 0, 0x55, 0, 0xFF, 0, 1, 2, 3, 0]).len(), 0);
        assert_eq!(d.lost, 5);
    }
}
