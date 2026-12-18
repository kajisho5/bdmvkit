//! The machine-readable contract (`bdmvkit contract --json`): the committed
//! contract/contract.json, which is the Python command's output unchanged
//! (a unit test of the Python package keeps it so).

pub const CONTRACT: &str = include_str!("../../contract/contract.json");

#[cfg(test)]
mod tests {
    #[test]
    fn the_contract_names_this_version() {
        let want = format!("\"version\": \"{}\",", env!("CARGO_PKG_VERSION"));
        assert!(super::CONTRACT.contains(&want), "rust/Cargo.toml's version is not the package's");
    }
}
