//! Headless `--prepare` setup mode for external launchers such as RecompLauncher.
//!
//! Emits UTF-8 `progress <0-1> <text>` lines while building, prints `wrong-input <id> <reason>` when a player-picked
//! file fails validation (`game`, `update`, or `prod`), and exits 0 only when the game is built and ready to play.

use crate::cli::PrepareCli;
use crate::config;
use crate::datadir;
use crate::installer::{self, InstallError, InstallRequest, Installer, Layout, Snapshot};
use std::io::Write;
use std::path::Path;
use std::sync::{Arc, Mutex};

/// Maps an installer input-validation error to a `wrong-input <id> <reason>` line when applicable.
pub fn wrong_input_line(err: &InstallError) -> Option<String> {
    let param = |k: &str| err.params.iter().find(|(n, _)| n == k).map(|(_, v)| v.as_str()).unwrap_or("");
    match err.code.as_str() {
        "file_missing" => match param("which") {
            "base" => Some("wrong-input game Base game file is missing.".into()),
            "update" => Some("wrong-input update Update file is missing.".into()),
            "keys" => Some("wrong-input prod prod.keys file is missing.".into()),
            _ => None,
        },
        "base_bad" => {
            let check = param("check");
            Some(format!("wrong-input game Invalid Splatoon 3 base game file ({check})."))
        }
        "update_bad" | "update_previous" => {
            let check = param("check");
            Some(format!("wrong-input update Invalid Splatoon 3 {} update file ({check}).", installer::gamever::CURRENT.display))
        }
        "keys_bad" => {
            let check = param("check");
            Some(format!("wrong-input prod Invalid Switch prod.keys file ({check})."))
        }
        _ => None,
    }
}

fn progress_text(snap: &Snapshot) -> String {
    let step = snap.current.map(|s| s.name()).unwrap_or("setup");
    match (&snap.stage, &snap.detail) {
        (Some(stage), Some(detail)) if !detail.is_empty() => format!("{step}: {stage} ({detail})"),
        (Some(stage), _) if !stage.is_empty() => format!("{step}: {stage}"),
        _ => step.to_string(),
    }
}

fn emit_line(line: &str) {
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "{line}");
    let _ = out.flush();
}

/// Runs headless setup if `--prepare` was passed on the command line. Returns `Some(exit_code)` when handled.
pub fn run_if_requested() -> Option<i32> {
    let cli = crate::cli::parse_prepare(std::env::args().skip(1))?;
    Some(run(cli))
}

fn run(cli: PrepareCli) -> i32 {
    if cli.install_dir.trim().is_empty() {
        emit_line("Missing --install-dir=<path>.");
        return 1;
    }
    let data_dir = datadir::current().dir.clone();
    if let Err(e) = std::fs::create_dir_all(&data_dir) {
        emit_line(&format!("Could not create launcher data folder: {e}"));
        return 1;
    }
    let bundle_dir = match installer::bundle::resolve(None, &data_dir) {
        Ok(d) => d,
        Err(e) => {
            emit_line(&format!("Bundled runtime source is missing: {e}"));
            return 1;
        }
    };
    let install_path = Path::new(&cli.install_dir);
    let lay = Layout::new(install_path);
    if !cli.force_rebuild
        && let Some(check) = installer::update_check_for(install_path, &bundle_dir, cli.cpu_target.as_deref())
        && !check.available
        && lay.game_exe().is_file()
    {
        let mut cfg = config::load(&data_dir);
        cfg.root = Some(lay.game().display().to_string());
        cfg.install.dir = Some(cli.install_dir.clone());
        cfg.install.pending = false;
        cfg.graphics.cpu_target = cli.cpu_target.clone().unwrap_or_else(|| "auto".into());
        if let Err(e) = config::save(&data_dir, &cfg) {
            emit_line(&format!("Could not save the installation settings: {e}"));
            return 1;
        }
        emit_line("progress 1 Already built");
        return 0;
    }
    let req = InstallRequest {
        install_dir: cli.install_dir.clone(),
        base_nsp: cli.game,
        update_nsp: cli.update,
        prod_keys: cli.prod_keys,
        jobs: cli.jobs,
        allow_prereqs: cli.allow_prereqs,
        force_rebuild: cli.force_rebuild,
        free_build_files: cli.free_build_files,
        low_priority: cli.low_priority,
        cpu_target: cli.cpu_target.clone(),
    };
    emit_line("progress 0 Starting setup");
    let last_msg = Arc::new(Mutex::new(String::new()));
    let last_msg2 = last_msg.clone();
    let emit: installer::Emit = Arc::new(move |snap: &Snapshot| {
        let frac = snap.overall.clamp(0.0, 1.0);
        let msg = progress_text(snap);
        let mut prev = last_msg2.lock().unwrap_or_else(|p| p.into_inner());
        let line = format!("progress {frac:.2} {msg}");
        if *prev != line {
            *prev = line.clone();
            emit_line(&line);
        }
    });
    let data_dir_cb = data_dir.clone();
    let install_dir_cb = cli.install_dir.clone();
    let on_root: installer::OnRoot = Arc::new(move |root: &Path| {
        let mut cfg = config::load(&data_dir_cb);
        cfg.root = Some(root.display().to_string());
        cfg.install.dir = Some(install_dir_cb.clone());
        let _ = config::save(&data_dir_cb, &cfg);
    });
    let inst = Installer::default();
    let snap = inst.run_blocking(req, Some(bundle_dir), emit, on_root);
    match snap.outcome {
        Some("done") => {
            let mut cfg = config::load(&data_dir);
            cfg.root = Some(lay.game().display().to_string());
            cfg.install.dir = Some(cli.install_dir);
            cfg.install.pending = false;
            cfg.graphics.cpu_target = cli.cpu_target.clone().unwrap_or_else(|| "auto".into());
            if let Err(e) = config::save(&data_dir, &cfg) {
                emit_line(&format!("Could not save the installation settings: {e}"));
                return 1;
            }
            emit_line("progress 1 Ready");
            0
        }
        Some("reboot") => {
            emit_line("A restart is required to finish installing build prerequisites. Restart your PC and run Set Up again.");
            1
        }
        _ => {
            if let Some(err) = &snap.error {
                if let Some(line) = wrong_input_line(err) {
                    emit_line(&line);
                    return 1;
                }
                for line in err.tail.iter().rev().take(8).rev() {
                    if !line.trim().is_empty() {
                        emit_line(line);
                    }
                }
                emit_line(&format!("Setup failed during {} ({}).", err.step.name(), err.code));
            } else {
                emit_line("Setup did not complete.");
            }
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::installer::StepId;

    fn err(code: &str, params: &[(&str, &str)]) -> InstallError {
        InstallError {
            step: StepId::Checks,
            code: code.into(),
            params: params.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect(),
            log: None,
            tail: Vec::new(),
            exit_code: None,
        }
    }

    #[test]
    fn maps_input_errors_to_wrong_input_lines() {
        assert_eq!(wrong_input_line(&err("file_missing", &[("which", "base")])), Some("wrong-input game Base game file is missing.".into()));
        assert_eq!(wrong_input_line(&err("file_missing", &[("which", "update")])), Some("wrong-input update Update file is missing.".into()));
        assert_eq!(wrong_input_line(&err("file_missing", &[("which", "keys")])), Some("wrong-input prod prod.keys file is missing.".into()));
        assert_eq!(wrong_input_line(&err("base_bad", &[("check", "other_title")])), Some("wrong-input game Invalid Splatoon 3 base game file (other_title).".into()));
        assert_eq!(wrong_input_line(&err("keys_bad", &[("check", "missing_keys")])), Some("wrong-input prod Invalid Switch prod.keys file (missing_keys).".into()));
        assert!(wrong_input_line(&err("update_bad", &[("check", "wrong_version")])).unwrap().starts_with("wrong-input update "));
        assert!(wrong_input_line(&err("update_previous", &[("check", "update_previous")])).unwrap().starts_with("wrong-input update "));
        assert_eq!(wrong_input_line(&err("cpu_v2", &[])), None);
    }
}
