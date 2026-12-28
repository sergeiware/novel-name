use std::collections::BTreeSet;

pub fn validate_members(names: &[String]) -> Result<Vec<String>, Vec<String>> {
    let mut errors = Vec::new();
    let mut seen = BTreeSet::new();
    let mut cleaned = Vec::with_capacity(names.len());

    if names.is_empty() {
        errors.push("at least one member name is required".to_string());
    }

    for raw in names {
        let name = raw.trim();
        if !is_valid_member(name) {
            errors.push(format!(
                "invalid member name \"{name}\": use lowercase letters, digits, or hyphens starting with a letter"
            ));
            continue;
        }
        if !seen.insert(name.to_string()) {
            errors.push(format!("duplicate member name \"{name}\""));
            continue;
        }
        cleaned.push(name.to_string());
    }

    if errors.is_empty() {
        cleaned.sort();
        Ok(cleaned)
    } else {
        Err(errors)
    }
}

pub fn is_valid_member(name: &str) -> bool {
    if name.is_empty() || name.len() > 32 {
        return false;
    }
    let mut chars = name.chars();
    match chars.next() {
        Some(c) if c.is_ascii_lowercase() => {}
        _ => return false,
    }
    chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
}

pub fn assign_lanes(names: &[String], lane_count: usize) -> Result<Vec<Vec<String>>, Vec<String>> {
    if lane_count == 0 {
        return Err(vec!["lane count must be at least 1".to_string()]);
    }
    let sorted = validate_members(names)?;
    let mut lanes: Vec<Vec<String>> = vec![Vec::new(); lane_count];
    for (idx, member) in sorted.into_iter().enumerate() {
        lanes[idx % lane_count].push(member);
    }
    Ok(lanes)
}

pub fn format_lanes(lanes: &[Vec<String>]) -> String {
    lanes
        .iter()
        .enumerate()
        .map(|(i, members)| {
            if members.is_empty() {
                format!("lane-{}: (empty)", i + 1)
            } else {
                format!("lane-{}: {}", i + 1, members.join(", "))
            }
        })
        .collect::<Vec<_>>()
        .join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn assign_lanes_balances_deterministically() {
        let names: Vec<String> = ["delta", "alpha", "charlie", "bravo"]
            .into_iter()
            .map(String::from)
            .collect();
        let lanes = assign_lanes(&names, 2).expect("valid assignment");
        assert_eq!(
            lanes,
            vec![
                vec!["alpha".to_string(), "charlie".to_string()],
                vec!["bravo".to_string(), "delta".to_string()],
            ]
        );
        assert_eq!(
            format_lanes(&lanes),
            "lane-1: alpha, charlie\nlane-2: bravo, delta"
        );
    }

    #[test]
    fn validate_members_rejects_duplicates_and_bad_names() {
        let names = vec![
            "ok-1".to_string(),
            "ok-1".to_string(),
            "Bad_Name".to_string(),
        ];
        let errs = validate_members(&names).unwrap_err();
        assert_eq!(errs.len(), 2);
    }
}
