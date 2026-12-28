use std::collections::BTreeMap;

pub const SCHEMA_VERSION: &str = "1.0";
pub const VALID_KINDS: &[&str] = &["module", "cli", "service", "adapter"];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Manifest {
    pub schema_version: String,
    pub name: String,
    pub version: String,
    pub kind: String,
    pub entry: String,
}

impl Manifest {
    pub fn starter(name: &str) -> Self {
        Self {
            schema_version: SCHEMA_VERSION.to_string(),
            name: name.to_string(),
            version: "0.1.0".to_string(),
            kind: "module".to_string(),
            entry: "src/main.rs".to_string(),
        }
    }

    pub fn to_kv(&self) -> String {
        format!(
            "schema_version={}\nname={}\nversion={}\nkind={}\nentry={}\n",
            self.schema_version, self.name, self.version, self.kind, self.entry
        )
    }

    pub fn parse_kv(input: &str) -> Result<Self, Vec<String>> {
        let mut map = BTreeMap::new();
        let mut errors = Vec::new();
        for (idx, raw_line) in input.lines().enumerate() {
            let line = raw_line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            match line.split_once('=') {
                Some((k, v)) => {
                    map.insert(k.trim().to_string(), v.trim().to_string());
                }
                None => errors.push(format!("line {}: expected key=value", idx + 1)),
            }
        }
        if !errors.is_empty() {
            return Err(errors);
        }
        Ok(Self {
            schema_version: map
                .get("schema_version")
                .cloned()
                .unwrap_or_else(|| SCHEMA_VERSION.to_string()),
            name: map.get("name").cloned().unwrap_or_default(),
            version: map.get("version").cloned().unwrap_or_default(),
            kind: map.get("kind").cloned().unwrap_or_default(),
            entry: map.get("entry").cloned().unwrap_or_default(),
        })
    }

    pub fn validate(&self) -> Vec<String> {
        let mut errors = Vec::new();
        if self.schema_version != SCHEMA_VERSION {
            errors.push(format!("schema_version must be \"{SCHEMA_VERSION}\""));
        }
        if !is_valid_name(&self.name) {
            errors.push(
                "name must be lowercase alphanumeric/hyphens starting with a letter (1-63 chars)"
                    .to_string(),
            );
        }
        if !is_valid_semver(&self.version) {
            errors.push("version must be valid MAJOR.MINOR.PATCH semver".to_string());
        }
        if !VALID_KINDS.contains(&self.kind.as_str()) {
            errors.push(format!("kind must be one of: {}", VALID_KINDS.join(", ")));
        }
        if self.entry.trim().is_empty() {
            errors.push("entry must be non-empty".to_string());
        }
        errors
    }
}

pub fn is_valid_name(name: &str) -> bool {
    if name.is_empty() || name.len() > 63 {
        return false;
    }
    let mut chars = name.chars();
    match chars.next() {
        Some(c) if c.is_ascii_lowercase() => {}
        _ => return false,
    }
    chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
}

pub fn is_valid_semver(version: &str) -> bool {
    let core = version.split(['-', '+']).next().unwrap_or("");
    let parts: Vec<&str> = core.split('.').collect();
    parts.len() == 3 && parts.iter().all(|p| !p.is_empty() && p.chars().all(|c| c.is_ascii_digit()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn starter_manifest_round_trips_and_validates() {
        let m = Manifest::starter("sample-tool");
        let text = m.to_kv();
        let parsed = Manifest::parse_kv(&text).expect("valid kv");
        assert_eq!(parsed, m);
        assert!(parsed.validate().is_empty());
    }

    #[test]
    fn invalid_manifest_reports_all_errors() {
        let bad = Manifest {
            schema_version: "2.0".to_string(),
            name: "Bad_Name".to_string(),
            version: "1.2".to_string(),
            kind: "unknown".to_string(),
            entry: "".to_string(),
        };
        let errors = bad.validate();
        assert_eq!(errors.len(), 5);
    }
}
