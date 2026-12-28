use flok::{assign_lanes, format_lanes, validate_members};
use std::env;
use std::process;

const VERSION: &str = env!("CARGO_PKG_VERSION");

fn usage() -> &'static str {
    "flok — deterministic worker-group lane allocator\n\n\
Usage:\n  \
  flok assign <lanes> <name...>   Assign members evenly across lanes\n  \
  flok check <name...>            Validate member names for uniqueness and format\n  \
  flok --version                  Print version\n  \
  flok --help                     Print this help"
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
        "check" => {
            let names = &args[1..];
            match validate_members(names) {
                Ok(sorted) => println!("OK: {} valid member(s): {}", sorted.len(), sorted.join(", ")),
                Err(errs) => {
                    for e in errs {
                        eprintln!("- {e}");
                    }
                    process::exit(1);
                }
            }
        }
        "assign" => {
            let Some(lane_arg) = args.get(1) else {
                eprintln!("error: flok assign requires <lanes> <name...>");
                process::exit(2);
            };
            let lane_count: usize = match lane_arg.parse() {
                Ok(n) => n,
                Err(_) => {
                    eprintln!("error: invalid lane count \"{lane_arg}\"");
                    process::exit(2);
                }
            };
            let names = &args[2..];
            match assign_lanes(names, lane_count) {
                Ok(lanes) => println!("{}", format_lanes(&lanes)),
                Err(errs) => {
                    for e in errs {
                        eprintln!("- {e}");
                    }
                    process::exit(1);
                }
            }
        }
        other => {
            eprintln!("error: unknown command \"{other}\"\n\n{}", usage());
            process::exit(2);
        }
    }
}
