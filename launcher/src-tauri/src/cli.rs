//! The launcher's own command line, for a desktop shortcut that starts the game through it:
//!
//! ```text
//! Kalamar.exe --play full|training|roam [--minimized]
//! ```
//!
//! `--play` names an offline mode: `full` (the full game, from its title screen), `training` (the shooting range) or
//! `roam` (free roam in the hub); the page launches it exactly as its button would, with the profile and options of the
//! launcher, as soon as the install status is known (an incomplete profile or a missing install is reported on screen as
//! usual). `--minimized` opens the launcher in the taskbar instead of in front of the game.
//!
//! Headless setup (used by external launchers such as RecompLauncher):
//!
//! ```text
//! Kalamar.exe --prepare --install-dir=<dir> [--game=<base.nsp|xci>] [--update=<update.nsp>]
//!     [--prod-keys=<prod.keys>] [--jobs=<n>] [--allow-prereqs] [--force-rebuild] [--free-build-files] [--low-priority]
//! ```

use serde::Serialize;

/// Arguments for headless setup mode (`--prepare`).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct PrepareCli {
    pub install_dir: String,
    pub game: String,
    pub update: String,
    pub prod_keys: String,
    pub cpu_target: Option<String>,
    pub jobs: u32,
    pub allow_prereqs: bool,
    pub force_rebuild: bool,
    pub free_build_files: bool,
    pub low_priority: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize)]
pub struct Cli {
    /// The mode id the Play screen uses: `original`, `range` or `hub`.
    pub play: Option<&'static str>,
    pub minimized: bool,
    /// Arguments that were understood badly (an unknown mode, a missing value), shown to the person once.
    pub invalid: Vec<String>,
}

/// Mode id for a `--play` value (also accepts the ids themselves).
pub fn mode_for(value: &str) -> Option<&'static str> {
    match value.trim().to_ascii_lowercase().as_str() {
        "full" | "original" => Some("original"),
        "training" | "range" => Some("range"),
        "roam" | "hub" => Some("hub"),
        _ => None,
    }
}

/// Parses the arguments after the program name.
pub fn parse<I: IntoIterator<Item = String>>(args: I) -> Cli {
    let mut cli = Cli::default();
    let mut it = args.into_iter();
    while let Some(a) = it.next() {
        let (name, inline) = match a.split_once('=') {
            Some((n, v)) => (n.to_string(), Some(v.to_string())),
            None => (a.clone(), None),
        };
        match name.as_str() {
            "--minimized" => cli.minimized = true,
            "--play" => match inline.or_else(|| it.next()) {
                Some(v) => match mode_for(&v) {
                    Some(m) => cli.play = Some(m),
                    None => cli.invalid.push(format!("--play {}", v.chars().take(32).collect::<String>())),
                },
                None => cli.invalid.push("--play".into()),
            },
            _ => {}
        }
    }
    cli
}

/// Parses `--prepare` headless setup arguments. Returns `None` when `--prepare` is not present.
pub fn parse_prepare<I: IntoIterator<Item = String>>(args: I) -> Option<PrepareCli> {
    let mut active = false;
    let mut p = PrepareCli::default();
    let mut it = args.into_iter();
    while let Some(a) = it.next() {
        let (name, inline) = match a.split_once('=') {
            Some((n, v)) => (n.to_string(), Some(v.to_string())),
            None => (a.clone(), None),
        };
        match name.as_str() {
            "--prepare" => active = true,
            "--install-dir" => {
                if let Some(v) = inline.or_else(|| it.next()) {
                    p.install_dir = v;
                }
            }
            "--game" => {
                if let Some(v) = inline.or_else(|| it.next()) {
                    p.game = v;
                }
            }
            "--update" => {
                if let Some(v) = inline.or_else(|| it.next()) {
                    p.update = v;
                }
            }
            "--prod-keys" => {
                if let Some(v) = inline.or_else(|| it.next()) {
                    p.prod_keys = v;
                }
            }
            "--cpu" => {
                if let Some(v) = inline.or_else(|| it.next()) {
                    let norm = v.trim().to_ascii_lowercase();
                    if matches!(norm.as_str(), "auto" | "v2" | "v3") {
                        p.cpu_target = Some(norm);
                    }
                }
            }
            "--jobs" => {
                if let Some(v) = inline.or_else(|| it.next()) {
                    p.jobs = v.parse::<u32>().unwrap_or(0);
                }
            }
            "--allow-prereqs" => p.allow_prereqs = true,
            "--force-rebuild" => p.force_rebuild = true,
            "--free-build-files" => p.free_build_files = true,
            "--low-priority" => p.low_priority = true,
            _ => {}
        }
    }
    active.then_some(p)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn p(args: &[&str]) -> Cli {
        parse(args.iter().map(|s| s.to_string()))
    }

    #[test]
    fn modes_and_minimized() {
        assert_eq!(p(&[]), Cli::default());
        assert_eq!(p(&["--play", "full"]).play, Some("original"));
        assert_eq!(p(&["--play", "training"]).play, Some("range"));
        assert_eq!(p(&["--play=roam", "--minimized"]), Cli { play: Some("hub"), minimized: true, invalid: vec![] });
        assert_eq!(p(&["--minimized"]).play, None);
        assert_eq!(p(&["--PLAY", "FULL"]).play, None); // option names are exact, values are not case sensitive
        assert_eq!(p(&["--play", "Full"]).play, Some("original"));
    }

    #[test]
    fn bad_values_are_reported_not_acted_on() {
        let c = p(&["--play", "story", "--minimized"]);
        assert_eq!((c.play, c.minimized, c.invalid.as_slice()), (None, true, &["--play story".to_string()][..]));
        assert_eq!(p(&["--play"]).invalid, vec!["--play"]);
        // LAN is never started from a shortcut; other arguments are ignored
        assert_eq!(p(&["--play", "lan"]).play, None);
        assert_eq!(p(&["--whatever", "x"]), Cli::default());
    }

    #[test]
    fn prepare_flags_parse_both_inline_and_separate() {
        assert_eq!(parse_prepare(Vec::<String>::new()), None);
        assert_eq!(parse_prepare(["--play", "full"].map(String::from)), None);
        let got = parse_prepare([
            "--prepare",
            "--install-dir=/tmp/g",
            "--game=/tmp/base.nsp",
            "--update",
            "/tmp/upd.nsp",
            "--prod-keys=/tmp/prod.keys",
            "--cpu=v2",
            "--jobs=8",
            "--allow-prereqs",
            "--force-rebuild",
        ].map(String::from))
        .unwrap();
        assert_eq!(got.install_dir, "/tmp/g");
        assert_eq!(got.game, "/tmp/base.nsp");
        assert_eq!(got.update, "/tmp/upd.nsp");
        assert_eq!(got.prod_keys, "/tmp/prod.keys");
        assert_eq!(got.cpu_target.as_deref(), Some("v2"));
        assert_eq!(got.jobs, 8);
        assert!(got.allow_prereqs && got.force_rebuild && !got.free_build_files && !got.low_priority);
    }
}
