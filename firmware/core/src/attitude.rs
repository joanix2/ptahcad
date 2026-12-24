//! Where down is, from a gyroscope that drifts and an accelerometer that shakes.
//!
//! The direction of gravity is followed in the frame of the robot: the gyroscope turns it,
//! the accelerometer pulls it back slowly, all the less that the robot is accelerating. A
//! gyroscope at rest does not read zero: what it reads while nothing moves is taken away.

/// A vector in the frame of the robot: forward, left, up.
pub type Vector = [f32; 3];

/// Standard gravity, m/s².
pub const G: f32 = 9.80665;
/// How long the accelerometer takes to win against the gyroscope, s.
const SLOW: f32 = 1.0;
/// Readings looked at together to say that nothing moves.
const STILL: u16 = 400;
/// The most that a gyroscope at rest moves, rad/s, and what it may read, rad/s.
const QUIET: f32 = 0.03;
const BIAS: f32 = 0.2;

/// One reading of the sensor, in the frame of the robot.
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Sample {
    /// Turning, rad/s.
    pub gyro: Vector,
    /// Acceleration and gravity together, m/s²: (0, 0, 9.8) for a robot at rest.
    pub accel: Vector,
}

/// What is known of the posture.
#[derive(Debug, Clone)]
pub struct Attitude {
    /// The direction of gravity, length 1: (0, 0, -1) for a robot standing straight.
    pub down: Vector,
    /// The last turning speed, its drift taken away, rad/s.
    pub gyro: Vector,
    /// The last acceleration, m/s².
    pub accel: Vector,
    /// What the gyroscope reads at rest.
    pub bias: Vector,
    /// A reading came.
    pub ready: bool,
    low: Vector,
    high: Vector,
    sum: Vector,
    count: u16,
}

impl Default for Attitude {
    fn default() -> Self {
        Self::new()
    }
}

fn length(v: Vector) -> f32 {
    libm::sqrtf(v.iter().map(|x| x * x).sum())
}

fn unit(v: Vector) -> Option<Vector> {
    let n = length(v);
    (n > 1e-6).then(|| v.map(|x| x / n))
}

impl Attitude {
    /// Straight, until a reading says otherwise.
    pub const fn new() -> Self {
        Self {
            down: [0.0, 0.0, -1.0],
            gyro: [0.0; 3],
            accel: [0.0; 3],
            bias: [0.0; 3],
            ready: false,
            low: [f32::MAX; 3],
            high: [f32::MIN; 3],
            sum: [0.0; 3],
            count: 0,
        }
    }

    /// Takes a reading that comes `dt` seconds after the last one.
    pub fn update(&mut self, sample: Sample, dt: f32) {
        self.rest(&sample);
        let w = [0, 1, 2].map(|k| sample.gyro[k] - self.bias[k]);
        (self.gyro, self.accel) = (w, sample.accel);
        let pull = length(sample.accel);
        let seen = unit(sample.accel.map(|a| -a));
        if !self.ready {
            if let Some(seen) = seen {
                (self.down, self.ready) = (seen, true);
            }
            return;
        }
        // A direction fixed in the world turns the other way in the frame of the robot.
        let d = self.down;
        let turned = [
            d[0] + dt * (d[1] * w[2] - d[2] * w[1]),
            d[1] + dt * (d[2] * w[0] - d[0] * w[2]),
            d[2] + dt * (d[0] * w[1] - d[1] * w[0]),
        ];
        // The accelerometer tells gravity only when nothing else pulls: trusted at 1 g, no
        // longer at all when it is a quarter away from it.
        let trust = (1.0 - 4.0 * (pull / G - 1.0).abs()).max(0.0) * dt / SLOW;
        let seen = seen.unwrap_or(turned);
        let mixed = [0, 1, 2].map(|k| turned[k] + trust * (seen[k] - turned[k]));
        self.down = unit(mixed).unwrap_or(d);
    }

    /// Learns what the gyroscope reads when nothing moves.
    fn rest(&mut self, s: &Sample) {
        for k in 0..3 {
            self.low[k] = self.low[k].min(s.gyro[k]);
            self.high[k] = self.high[k].max(s.gyro[k]);
            self.sum[k] += s.gyro[k];
        }
        self.count += 1;
        let moved = (0..3).any(|k| self.high[k] - self.low[k] > QUIET)
            || (length(s.accel) / G - 1.0).abs() > 0.05;
        if self.count >= STILL && !moved {
            let mean = self.sum.map(|x| x / f32::from(self.count));
            if mean.iter().all(|x| x.abs() < BIAS) {
                self.bias = mean;
            }
        }
        if moved || self.count >= STILL {
            (self.low, self.high, self.sum, self.count) =
                ([f32::MAX; 3], [f32::MIN; 3], [0.0; 3], 0);
        }
    }
}

/// The motion sensors LSM6DS3 and LSM6DS3TR-C, as their datasheets describe them.
pub mod lsm6ds3 {
    use super::{G, Sample, Vector};

    /// Added to an address to read it.
    pub const READ: u8 = 0x80;
    /// Says who it is.
    pub const WHO: u8 = 0x0F;
    /// What the two chips answer.
    pub const NAMES: [u8; 2] = [0x69, 0x6A];
    /// Start again from nothing.
    pub const RESET: (u8, u8) = (0x12, 0x01);
    /// Readings a second.
    pub const RATE: f32 = 416.0;
    /// 416 Hz and ±8 g; 416 Hz and ±1000 °/s; whole readings, addresses that follow; four
    /// wires only.
    pub const SETUP: [(u8, u8); 4] = [(0x12, 0x44), (0x10, 0x6C), (0x11, 0x68), (0x13, 0x04)];
    /// Bits 0 and 1: a new acceleration, a new turning speed.
    pub const STATUS: u8 = 0x1E;
    /// The first of the twelve bytes of a reading.
    pub const DATA: u8 = 0x22;

    const TURN: f32 = 0.035 * core::f32::consts::PI / 180.0; // rad/s for one, at ±1000 °/s
    const PULL: f32 = 0.000_244 * G; // m/s² for one, at ±8 g

    /// The reading in the frame of the robot; `axes`: the directions forward, left and up of
    /// the robot in the frame of the sensor.
    pub fn sample(bytes: &[u8; 12], axes: &[Vector; 3]) -> Sample {
        let at = |k: usize| f32::from(i16::from_le_bytes([bytes[2 * k], bytes[2 * k + 1]]));
        let turn = |v: Vector| axes.map(|a| a[0] * v[0] + a[1] * v[1] + a[2] * v[2]);
        Sample {
            gyro: turn([at(0) * TURN, at(1) * TURN, at(2) * TURN]),
            accel: turn([at(3) * PULL, at(4) * PULL, at(5) * PULL]),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const DT: f32 = 1.0 / lsm6ds3::RATE;

    fn close(a: Vector, b: Vector, within: f32) {
        assert!(
            length([a[0] - b[0], a[1] - b[1], a[2] - b[2]]) < within,
            "{a:?} {b:?}"
        );
    }

    /// What the sensor reads on a robot leaning forward by `pitch`, turning at `rate`.
    fn leaning(pitch: f32, rate: f32) -> Sample {
        Sample {
            gyro: [0.0, rate, 0.0],
            accel: [-G * pitch.sin(), 0.0, G * pitch.cos()],
        }
    }

    #[test]
    fn a_robot_at_rest_knows_where_down_is() {
        let mut a = Attitude::new();
        a.update(leaning(0.3, 0.0), DT);
        assert!(a.ready);
        close(a.down, [0.3_f32.sin(), 0.0, -0.3_f32.cos()], 1e-6);
    }

    #[test]
    fn the_gyroscope_is_followed_at_once() {
        let mut a = Attitude::new();
        a.update(leaning(0.0, 0.0), DT);
        let (mut pitch, rate) = (0.0_f32, 2.0);
        for _ in 0..100 {
            pitch += rate * DT;
            // The accelerometer reads anything: the robot is shaken.
            a.update(
                Sample {
                    gyro: [0.0, rate, 0.0],
                    accel: [15.0, 3.0, 2.0],
                },
                DT,
            );
        }
        close(a.down, [pitch.sin(), 0.0, -pitch.cos()], 0.01);
    }

    #[test]
    fn the_accelerometer_wins_in_the_end() {
        let mut a = Attitude::new();
        a.update(leaning(0.5, 0.0), DT);
        for _ in 0..3000 {
            a.update(leaning(0.0, 0.0), DT);
        }
        close(a.down, [0.0, 0.0, -1.0], 0.01);
    }

    #[test]
    fn the_drift_is_learned_at_rest_and_not_while_turning() {
        let mut a = Attitude::new();
        let drift = [0.02, -0.03, 0.01];
        for k in 0..2 * STILL {
            let noise = if k % 2 == 0 { 0.004 } else { -0.004 };
            a.update(
                Sample {
                    gyro: drift.map(|d| d + noise),
                    accel: [0.0, 0.0, G],
                },
                DT,
            );
        }
        close(a.bias, drift, 1e-3);
        for _ in 0..2 * STILL {
            a.update(
                Sample {
                    gyro: [0.0, 0.0, 1.0],
                    accel: [0.0, 0.0, G],
                },
                DT,
            );
        }
        close(a.bias, drift, 1e-3); // a steady turn is not a drift
    }

    #[test]
    fn a_reading_is_put_in_the_frame_of_the_robot() {
        let mut bytes = [0; 12];
        bytes[0..2].copy_from_slice(&1000_i16.to_le_bytes()); // turning about x, 35 °/s
        bytes[10..12].copy_from_slice(&4098_i16.to_le_bytes()); // 1 g along z
        let straight =
            lsm6ds3::sample(&bytes, &[[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]);
        close(straight.gyro, [35_f32.to_radians(), 0.0, 0.0], 1e-5);
        close(straight.accel, [0.0, 0.0, G], 0.01);
        // The sensor lies on its side: its x axis is up, its z axis is forward.
        let side = lsm6ds3::sample(
            &bytes,
            &[[0.0, 0.0, 1.0], [0.0, -1.0, 0.0], [1.0, 0.0, 0.0]],
        );
        close(side.gyro, [0.0, 0.0, 35_f32.to_radians()], 1e-5);
        close(side.accel, [G, 0.0, 0.0], 0.01);
    }
}
