//! Who goes with whom, for the smallest sum.

/// The column of each row, none twice, whose sum is the smallest (the Hungarian method). There
/// are at least as many columns as rows.
pub fn matched(cost: &[Vec<f64>]) -> Vec<usize> {
    let (rows, columns) = (cost.len(), cost.first().map_or(0, Vec::len));
    let (mut by_row, mut by_column) = (vec![0.0; rows + 1], vec![0.0; columns + 1]);
    let mut holder = vec![0; columns + 1]; // column -> row, both from 1
    let mut way = vec![0; columns + 1];
    for row in 1..=rows {
        holder[0] = row;
        let mut j = 0;
        let mut least = vec![f64::INFINITY; columns + 1];
        let mut used = vec![false; columns + 1];
        while holder[j] != 0 {
            used[j] = true;
            let i = holder[j];
            let (mut step, mut next) = (f64::INFINITY, 0);
            for k in (1..=columns).filter(|&k| !used[k]) {
                let now = cost[i - 1][k - 1] - by_row[i] - by_column[k];
                if now < least[k] {
                    (least[k], way[k]) = (now, j);
                }
                if least[k] < step {
                    (step, next) = (least[k], k);
                }
            }
            for k in 0..=columns {
                if used[k] {
                    by_row[holder[k]] += step;
                    by_column[k] -= step;
                } else {
                    least[k] -= step;
                }
            }
            j = next;
        }
        while j != 0 {
            holder[j] = holder[way[j]];
            j = way[j];
        }
    }
    let mut out = vec![0; rows];
    for k in 1..=columns {
        if holder[k] != 0 {
            out[holder[k] - 1] = k - 1;
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::random::Random;

    /// The smallest sum, by trying everything.
    fn best(cost: &[Vec<f64>], row: usize, taken: &mut Vec<bool>) -> f64 {
        if row == cost.len() {
            return 0.0;
        }
        let mut least = f64::INFINITY;
        for j in 0..taken.len() {
            if !taken[j] {
                taken[j] = true;
                least = least.min(cost[row][j] + best(cost, row + 1, taken));
                taken[j] = false;
            }
        }
        least
    }

    #[test]
    fn nothing_does_better() {
        let mut r = Random::new(1);
        for _ in 0..300 {
            let n = 1 + r.below(5);
            let m = n + r.below(3);
            let cost: Vec<Vec<f64>> = (0..n)
                .map(|_| (0..m).map(|_| r.share()).collect())
                .collect();
            let got = matched(&cost);
            let sum: f64 = got.iter().zip(&cost).map(|(&j, row)| row[j]).sum();
            assert!((sum - best(&cost, 0, &mut vec![false; m])).abs() < 1e-9);
            assert!((0..n).all(|i| !got[..i].contains(&got[i])));
        }
    }
}
