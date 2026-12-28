use gravion::{Manifest, SCHEMA_VERSION, VALID_KINDS};
use std::env;
use std::fs;
use std::process;

const VERSION: &str = env!("CARGO_PKG_VERSION");

fn usage() -> &'static str {
    "gravion — modular package manifest validator\n\n\
Usage:\n  \
  gravion init [name]     Print a starter key=value manifest\n  \
  gravion check <file>    Validate a manifest file\n  \
  gravion schema          Print schema version and valid kinds\n  \
  gravion --version       Print version\n  \
  gravion --help          Print this help"
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let Some(cmd) = args.first().map(String::as_str) else {
        println!("{}", usage());
        return;
    };

    match cmd {
        "--help" | "-h" => println!("{}", usage()),
        "--version" | "-v" => println!("{VERSION}"),
        "schema" => println!("schema_version={SCHEMA_VERSION}\nkinds={}", VALID_KINDS.join(",")),
        "init" => {
            let name = args.get(1).map(String::as_str).unwrap_or("example-module");
            print!("{}", Manifest::starter(name).to_kv());
        }
        "check" => {
            let Some(path) = args.get(1) else {
                eprintln!("error: gravion check requires a file path");
                process::exit(2);
            };
            let content = match fs::read_to_string(path) {
                Ok(c) => c,
                Err(err) => {
                    eprintln!("error: could not read {path}: {err}");
                    process::exit(2);
                }
            };
            let manifest = match Manifest::parse_kv(&content) {
                Ok(m) => m,
                Err(errs) => {
                    for e in errs {
                        eprintln!("- {e}");
                    }
                    process::exit(1);
                }
            };
            let errors = manifest.validate();
            if errors.is_empty() {
                println!("OK: manifest is valid");
            } else {
                eprintln!("INVALID ({} error(s)):", errors.len());
                for e in errors {
                    eprintln!("- {e}");
                }
                process::exit(1);
            }
        }
        other => {
            eprintln!("error: unknown command \"{other}\"\n\n{}", usage());
            process::exit(2);
        }
    }
}
