//! Chance that repeats itself: the same seed gives the same board everywhere.

/// SplitMix64, by Sebastiano Vigna (public domain).
pub struct Random {
    state: u64,
    spare: Option<f64>,
}

impl Random {
    /// The same numbers for the same seed.
    pub fn new(seed: u64) -> Self {
        let mut out = Self {
            state: !seed,
            spare: None,
        };
        // Two seeds in a row would else give the same numbers, one place later.
        out.state = out.bits();
        out
    }

    fn bits(&mut self) -> u64 {
        self.state = self.state.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.state;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }

    /// From 0 to 1, 1 left out.
    pub fn share(&mut self) -> f64 {
        (self.bits() >> 11) as f64 / (1u64 << 53) as f64
    }

    /// One of the first `n` whole numbers.
    pub fn below(&mut self, n: usize) -> usize {
        ((self.share() * n as f64) as usize).min(n - 1)
    }

    /// Around zero, `spread` being the standard deviation (Box and Muller).
    pub fn around(&mut self, spread: f64) -> f64 {
        if let Some(one) = self.spare.take() {
            return one * spread;
        }
        let far = (-2.0 * (1.0 - self.share()).ln()).sqrt();
        let (sin, cos) = (2.0 * std::f64::consts::PI * self.share()).sin_cos();
        self.spare = Some(far * sin);
        far * cos * spread
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chance_is_even_and_repeats() {
        let mut r = Random::new(3);
        let n = 100_000;
        let mean = (0..n).map(|_| r.share()).sum::<f64>() / f64::from(n);
        assert!((mean - 0.5).abs() < 0.01);
        let square = (0..n).map(|_| r.around(2.0).powi(2)).sum::<f64>() / f64::from(n);
        assert!((square - 4.0).abs() < 0.1);
        let (mut a, mut b) = (Random::new(7), Random::new(7));
        assert!((0..100).all(|_| a.below(10) == b.below(10)));
    }
}
