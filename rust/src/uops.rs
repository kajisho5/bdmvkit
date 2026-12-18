//! User operations: remote keys a title or a menu does not allow
//! (bdmvkit/uops.py).

/// The names, and the UO_mask_table bits each sets (counted from the most
/// significant).
pub const KEYS: &[(&str, &[u32])] = &[
    ("menu", &[0, 24]),
    ("title", &[0]),
    ("search", &[1, 2, 3]),
    ("next", &[4]),
    ("prev", &[5]),
    ("stop", &[7]),
    ("pause", &[8]),
    ("fast_forward", &[11]),
    ("rewind", &[12]),
    ("audio", &[21]),
    ("subtitle", &[26, 27]),
];

pub fn known(name: &str) -> bool {
    KEYS.iter().any(|(n, _)| *n == name)
}

/// uops.mask: the UO mask of the keys `names` turns off (every name known).
pub fn mask(names: &[String]) -> u64 {
    let mut out = 0u64;
    for n in names {
        if let Some((_, bits)) = KEYS.iter().find(|(k, _)| k == n) {
            for bit in *bits {
                out |= 1 << (63 - bit);
            }
        }
    }
    out
}
