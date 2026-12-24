//! Decodes and re-encodes each case through the generated Rust model. No network.
#[allow(dead_code, unused_imports)]
mod models; // Copied from the generated client by the test.

use std::collections::BTreeMap;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let cases: BTreeMap<String, String> = serde_json::from_reader(std::io::stdin())?;
    let mut report: BTreeMap<String, Option<String>> = BTreeMap::new();
    for (name, raw) in cases {
        let encoded = match serde_json::from_str::<models::EdgeInput>(&raw) {
            Ok(value) => Some(serde_json::to_string(&value)?),
            Err(_) => None,
        };
        report.insert(name, encoded);
    }
    println!("{}", serde_json::to_string(&report)?);
    Ok(())
}
