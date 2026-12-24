//! The motion sensor LSM6DS3TR-C, as its datasheet describes it: what the robot feels,
//! behind four wires.

/// Standard gravity, m/s².
const G: f32 = 9.80665;

/// The sensor.
#[derive(Debug, Clone)]
pub struct Sensor {
    registers: [u8; 128],
    address: Option<u8>, // the register that the next byte reads or writes, and the reading bit
    selected: bool,
    ready_at: u64, // µs
    now: u64,
    /// Turning, in the frame of the sensor, rad/s.
    pub gyro: [f32; 3],
    /// Acceleration and gravity, in the frame of the sensor, m/s².
    pub accel: [f32; 3],
    /// Its supply is there; without it, it answers nothing and forgets everything.
    pub powered: bool,
}

impl Default for Sensor {
    fn default() -> Self {
        let mut out = Self {
            registers: [0; 128],
            address: None,
            selected: false,
            ready_at: 0,
            now: 0,
            gyro: [0.0; 3],
            accel: [0.0, 0.0, G],
            powered: true,
        };
        out.forget();
        out
    }
}

/// The readings a second of an entry of the table of the datasheet.
fn rate(code: u8) -> Option<f32> {
    let rates = [
        12.5, 26.0, 52.0, 104.0, 208.0, 416.0, 833.0, 1660.0, 3330.0, 6660.0,
    ];
    rates.get(usize::from(code).checked_sub(1)?).copied()
}

impl Sensor {
    fn forget(&mut self) {
        self.registers = [0; 128];
        self.registers[0x0F] = 0x6A;
        self.registers[0x12] = 0x04; // addresses follow one another
        self.ready_at = u64::MAX;
    }

    /// The wire that selects it, low (`true`) or high.
    pub fn select(&mut self, on: bool) {
        if on != self.selected {
            self.address = None;
        }
        self.selected = on;
    }

    /// Tells it the time, µs.
    pub fn at(&mut self, us: u64) {
        self.now = us;
        if !self.powered {
            self.forget();
        }
    }

    /// One byte in, one byte out.
    pub fn exchange(&mut self, byte: u8) -> u8 {
        if !self.selected || !self.powered {
            return 0xFF;
        }
        let Some(address) = self.address else {
            self.address = Some(byte);
            return 0xFF;
        };
        let at = usize::from(address & 0x7F);
        let follow = self.registers[0x12] & 4 != 0;
        self.address = Some(if follow {
            address & 0x80 | (address + 1) & 0x7F
        } else {
            address
        });
        if address & 0x80 != 0 {
            return self.read(at);
        }
        self.write(at, byte);
        0xFF
    }

    fn read(&mut self, at: usize) -> u8 {
        let [fast, turning] = [0x10, 0x11].map(|r| rate(self.registers[r] >> 4));
        let ready = self.now >= self.ready_at;
        match at {
            0x1E if ready => u8::from(fast.is_some()) | u8::from(turning.is_some()) << 1,
            0x22..=0x2D => {
                let k = (at - 0x22) / 2;
                let one = if k < 3 {
                    let scale =
                        [8.75, 17.5, 35.0, 70.0][usize::from(self.registers[0x11] >> 2 & 3)];
                    self.gyro[k].to_degrees() * 1000.0 / scale
                } else {
                    let scale =
                        [0.061, 0.488, 0.122, 0.244][usize::from(self.registers[0x10] >> 2 & 3)];
                    self.accel[k - 3] / G * 1000.0 / scale
                };
                if at == 0x2D
                    && let Some(rate) = turning
                {
                    self.ready_at = self.now + (1e6 / rate) as u64;
                }
                let on = if k < 3 { turning } else { fast }.is_some();
                let value = if on { one.round() as i16 } else { 0 };
                value.to_le_bytes()[at % 2]
            }
            _ => self.registers[at],
        }
    }

    fn write(&mut self, at: usize, value: u8) {
        if at == 0x12 && value & 1 != 0 {
            return self.forget();
        }
        if at != 0x0F {
            self.registers[at] = value;
        }
        if at == 0x11 {
            self.ready_at = rate(value >> 4).map_or(u64::MAX, |r| self.now + (1e6 / r) as u64);
        }
    }
}
