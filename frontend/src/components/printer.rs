//! A Klipper printer in the Usinage tab: its address (the one of Mainsail), its
//! state and temperatures, and the current print with pause, resume and cancel.
//! Parts are sent from the 3D printing files of the tab; a G-code sliced
//! elsewhere can be sent from here. Every call goes through the studio's API,
//! which relays it to Moonraker on the local network.

use dioxus::prelude::*;
use gloo_timers::future::TimeoutFuture;
use serde_json::{Value, json};

use crate::api::{self, PrinterConf};
use crate::state::AppState;

const STORAGE_KEY: &str = "ptahcad.printer";
const POLL_MS: u32 = 3_000;

/// The printer remembered by this browser, as JSON, or "".
const LOAD_JS: &str = r#"dioxus.send(localStorage.getItem('ptahcad.printer') || '');"#;
const SAVE_JS: &str =
    r#"const [k, v] = await dioxus.recv(); localStorage.setItem(k, v); dioxus.send('');"#;
const CONFIRM_JS: &str = r#"const msg = await dioxus.recv(); dioxus.send(window.confirm(msg));"#;
/// Read the chosen G-code file as base64: `[name, base64]`, or `null`.
const READ_FILE_JS: &str = r#"
const input = document.getElementById('gcode-file');
const file = input && input.files && input.files[0];
if (!file) { dioxus.send(null); return; }
const bytes = new Uint8Array(await file.arrayBuffer());
let bin = '';
for (let i = 0; i < bytes.length; i += 0x8000) {
  bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
}
input.value = '';
dioxus.send([file.name, btoa(bin)]);
"#;

/// Ask the user before something physical happens.
pub async fn confirm(message: String) -> bool {
    let mut eval = document::eval(CONFIRM_JS);
    if eval.send(json!(message)).is_err() {
        return false;
    }
    eval.recv::<bool>().await.unwrap_or(false)
}

fn save(conf: &PrinterConf) {
    let value = serde_json::to_string(conf).unwrap_or_default();
    spawn(async move {
        let mut eval = document::eval(SAVE_JS);
        let _ = eval.send(json!([STORAGE_KEY, value]));
        let _ = eval.recv::<Value>().await;
    });
}

fn temp(t: &Value) -> String {
    let current = t["current"].as_f64().unwrap_or(0.0);
    match t["target"].as_f64() {
        Some(target) if target > 0.0 => format!("{current:.0} / {target:.0} °C"),
        _ => format!("{current:.0} °C"),
    }
}

fn klipper_label(state: &str) -> &'static str {
    match state {
        "ready" => "prêt",
        "startup" => "en démarrage",
        "shutdown" => "arrêté",
        "error" => "en erreur",
        _ => "état inconnu",
    }
}

fn job_label(state: &str) -> &'static str {
    match state {
        "standby" => "en attente",
        "printing" => "impression en cours",
        "paused" => "en pause",
        "complete" => "terminée",
        "cancelled" => "annulée",
        "error" => "en erreur",
        _ => "inconnu",
    }
}

/// The printer shared by the panel and the file rows of the Usinage tab.
#[derive(Clone, Copy, PartialEq)]
pub struct PrinterState {
    pub conf: Signal<PrinterConf>,
    pub status: Signal<Option<Value>>,
    pub busy: Signal<Option<String>>,
    pub slicer: Signal<Value>,
}

impl PrinterState {
    pub fn connected(&self) -> bool {
        self.status.read().as_ref().is_some_and(|s| s["ok"] == true)
    }

    pub async fn refresh(mut self, app: AppState) {
        let conf = self.conf.peek().clone();
        if conf.url.trim().is_empty() {
            return;
        }
        match api::printer_status(&conf).await {
            Ok(s) => self.status.set(Some(s)),
            Err(e) => {
                self.status.set(None);
                app.status(Some(e));
            }
        }
    }

    /// Slice a part of the program and send it, starting the print if asked.
    pub fn send_part(mut self, app: AppState, path: String, start: bool) {
        spawn(async move {
            let name = path.rsplit('/').next().unwrap_or("").to_string();
            if start
                && !confirm(format!(
                    "Trancher {name} et lancer l'impression sur {} ?",
                    self.conf.peek().url
                ))
                .await
            {
                return;
            }
            self.busy
                .set(Some(format!("Tranchage et envoi de {name}…")));
            let conf = self.conf.peek().clone();
            let source = app.source.peek().clone();
            match api::printer_print(&conf, &source, &path, start).await {
                Ok(r) => {
                    let what = if r["started"] == true {
                        "lancée"
                    } else {
                        "envoyée"
                    };
                    app.status(Some(format!(
                        "{name} : {what} ({})",
                        r["path"].as_str().unwrap_or("")
                    )));
                }
                Err(e) => app.status(Some(e)),
            }
            self.busy.set(None);
            self.refresh(app).await;
        });
    }
}

pub fn use_printer() -> PrinterState {
    let state = PrinterState {
        conf: use_signal(PrinterConf::default),
        status: use_signal(|| None),
        busy: use_signal(|| None),
        slicer: use_signal(|| Value::Null),
    };
    use_hook(move || {
        let PrinterState {
            mut conf,
            mut slicer,
            ..
        } = state;
        spawn(async move {
            let mut eval = document::eval(LOAD_JS);
            let stored = eval.recv::<String>().await.unwrap_or_default();
            let config = api::printer_config().await.unwrap_or(Value::Null);
            slicer.set(config["slicer"].clone());
            match serde_json::from_str::<PrinterConf>(&stored) {
                Ok(saved) => conf.set(saved),
                Err(_) => conf.set(PrinterConf {
                    url: config["default_url"].as_str().unwrap_or("").into(),
                    api_key: String::new(),
                }),
            }
        });
    });
    state
}

#[component]
pub fn PrinterPanel(printer: PrinterState) -> Element {
    let app = use_context::<AppState>();
    let PrinterState {
        mut conf,
        status,
        mut busy,
        slicer,
    } = printer;

    // Follow the print while connected.
    use_future(move || async move {
        loop {
            TimeoutFuture::new(POLL_MS).await;
            if printer.connected() && busy.peek().is_none() {
                printer.refresh(app).await;
            }
        }
    });

    let connect = move |_| {
        save(&conf.peek());
        spawn(async move {
            busy.set(Some("Connexion…".into()));
            printer.refresh(app).await;
            busy.set(None);
        });
    };
    let act = move |action: &'static str, question: &'static str| {
        spawn(async move {
            if !confirm(question.into()).await {
                return;
            }
            if let Err(e) = api::printer_control(&conf.peek(), action).await {
                app.status(Some(e));
            }
            printer.refresh(app).await;
        });
    };
    let send_gcode = move |_| {
        spawn(async move {
            let mut eval = document::eval(READ_FILE_JS);
            let Ok(Value::Array(file)) = eval.recv::<Value>().await else {
                return;
            };
            let name = file[0].as_str().unwrap_or("piece.gcode").to_string();
            let data = file[1].as_str().unwrap_or("").to_string();
            let start = confirm(format!(
                "Lancer l'impression de {name} tout de suite ? (Annuler : l'envoyer sans la lancer)"
            ))
            .await;
            busy.set(Some(format!("Envoi de {name}…")));
            match api::printer_gcode(&conf.peek(), &name, &data, start).await {
                Ok(r) => app.status(Some(format!(
                    "{name} : {} ({})",
                    if r["started"] == true {
                        "lancée"
                    } else {
                        "envoyée"
                    },
                    r["path"].as_str().unwrap_or("")
                ))),
                Err(e) => app.status(Some(e)),
            }
            busy.set(None);
            printer.refresh(app).await;
        });
    };

    let s = status();
    let sl = slicer();
    let job = s
        .as_ref()
        .map(|s| s["print"].clone())
        .unwrap_or(Value::Null);
    let job_state = job["state"].as_str().unwrap_or("").to_string();
    let progress = (job["progress"].as_f64().unwrap_or(0.0) * 100.0).round();
    rsx! {
        section { class: "machine printer",
            header {
                span { class: "machine-icon", "🖨" }
                div { class: "machine-title",
                    h4 { "Imprimante Klipper" }
                    span { class: "muted",
                        match s.as_ref() {
                            Some(s) => format!(
                                "{} · Klipper {}",
                                s["hostname"].as_str().unwrap_or("?"),
                                klipper_label(s["klipper"].as_str().unwrap_or("")),
                            ),
                            None => "non connectée".to_string(),
                        }
                    }
                }
            }
            div { class: "printer-conf",
                input {
                    placeholder: "Adresse de Mainsail, ex. http://voron.local",
                    value: "{conf.read().url}",
                    oninput: move |e| conf.write().url = e.value(),
                }
                input {
                    r#type: "password",
                    placeholder: "Clé d'API (si Moonraker en demande une)",
                    value: "{conf.read().api_key}",
                    oninput: move |e| conf.write().api_key = e.value(),
                }
                button { disabled: busy().is_some() || conf.read().url.trim().is_empty(),
                    onclick: connect,
                    if printer.connected() { "Actualiser" } else { "Connecter" }
                }
            }
            if let Some(msg) = busy() {
                p { class: "muted", "{msg}" }
            }
            if let Some(s) = s.as_ref() && s["klipper"] != "ready" {
                p { class: "machining-error", "Klipper : {s[\"message\"].as_str().unwrap_or(\"\")}" }
            }
            if let Some(s) = s.as_ref() && s["klipper"] == "ready" {
                div { class: "printer-status",
                    span { "Buse {temp(&s[\"temperatures\"][\"extruder\"])}" }
                    span { "Plateau {temp(&s[\"temperatures\"][\"heater_bed\"])}" }
                    span { "Impression : {job_label(&job_state)}" }
                    if let Some(f) = job["filename"].as_str() {
                        span { class: "file-name", "{f} · {progress} %" }
                    }
                }
                div { class: "machining-actions",
                    if job_state == "printing" {
                        button { onclick: move |_| act("pause", "Mettre l'impression en pause ?"), "Pause" }
                    }
                    if job_state == "paused" {
                        button { onclick: move |_| act("resume", "Reprendre l'impression ?"), "Reprendre" }
                    }
                    if job_state == "printing" || job_state == "paused" {
                        button { class: "danger",
                            onclick: move |_| act("cancel", "Annuler l'impression en cours ?"),
                            "Annuler"
                        }
                    }
                    label { class: "button",
                        "Envoyer un G-code…"
                        input { id: "gcode-file", r#type: "file", accept: ".gcode,.gco,.g",
                            style: "display:none", onchange: send_gcode,
                        }
                    }
                }
            }
            p { class: "machine-note",
                if sl["ready"] == true {
                    "Trancheur : {sl[\"path\"].as_str().unwrap_or(\"\")} avec le profil {sl[\"config\"][0].as_str().unwrap_or(\"\")}. "
                    "Chaque pièce STL ci-dessous peut être tranchée puis envoyée ou imprimée."
                } else if sl["found"] == true {
                    "Trancheur trouvé ({sl[\"path\"].as_str().unwrap_or(\"\")}) mais sans profil pour cette imprimante : "
                    "exportez-le et indiquez-le avec PTAHCAD_SLICER_CONFIG avant de lancer l'API. "
                    "En attendant, envoyez un G-code tranché ailleurs."
                } else {
                    "Aucun trancheur trouvé sur cet ordinateur (PrusaSlicer, SuperSlicer ou OrcaSlicer, "
                    "ou PTAHCAD_SLICER). Vous pouvez envoyer un G-code tranché ailleurs."
                }
            }
        }
    }
}
