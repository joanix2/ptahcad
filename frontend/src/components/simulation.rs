//! Simulation: each assembly exported to MuJoCo (MJCF), with measured masses,
//! pose agreement with the kinematics and a short stability run.

use dioxus::prelude::*;
use serde_json::Value;

use crate::api;
use crate::components::viewer::Viewer3D;
use crate::state::AppState;

const DOWNLOAD_JS: &str = r#"
const [name, text] = await dioxus.recv();
const url = URL.createObjectURL(new Blob([text], {type: 'application/xml'}));
const a = Object.assign(document.createElement('a'), {href: url, download: name});
document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
"#;

fn fmt(v: &Value, digits: usize) -> String {
    v.as_f64()
        .map(|x| format!("{x:.digits$}"))
        .unwrap_or_else(|| "—".into())
}

#[component]
pub fn Simulation() -> Element {
    let state = use_context::<AppState>();
    let assemblies = state
        .check
        .read()
        .summary
        .as_ref()
        .map(|s| s.assemblies.clone())
        .unwrap_or_default();
    let mut chosen = use_signal(|| None::<String>);
    let mut report = use_signal(|| None::<Value>);
    let mut busy = use_signal(|| false);
    let current = chosen()
        .filter(|c| assemblies.contains(c))
        .or_else(|| assemblies.first().cloned());

    let run = {
        let current = current.clone();
        move |_| {
            let source = state.source.peek().clone();
            let target = current.clone();
            busy.set(true);
            spawn(async move {
                match api::simulate(&source, target.as_deref()).await {
                    Ok(r) => report.set(Some(r)),
                    Err(e) => state.status(Some(e)),
                }
                busy.set(false);
            });
        }
    };

    let r = report();
    rsx! {
        div { class: "workbench",
            div { class: "side wide",
                h3 { "Simulation physique" }
                if assemblies.is_empty() {
                    p { class: "muted", "Aucun assemblage à simuler. Déclarez un assemblage avec ses liaisons (exemples : hinge, two_servo_arm)." }
                } else {
                    select {
                        value: current.clone().unwrap_or_default(),
                        onchange: move |e| { chosen.set(Some(e.value())); report.set(None); },
                        for a in assemblies.iter() { option { key: "{a}", value: "{a}", "{a}" } }
                    }
                    button { class: "primary", disabled: busy(), onclick: run,
                        if busy() { "Simulation…" } else { "Lancer dans MuJoCo" }
                    }
                }
                if let Some(r) = r {
                    for (i, a) in r["assemblies"].as_array().cloned().unwrap_or_default().into_iter().enumerate() {
                        {
                            let checks = a["checks"].clone();
                            let dynamics = checks["dynamics"].clone();
                            let stable = dynamics["stable"].as_bool().unwrap_or(false);
                            let max_err = checks["poses"].as_array().map(|p| {
                                p.iter().filter_map(|x| x["max_error"].as_f64()).fold(0.0f64, f64::max)
                            });
                            let name = a["name"].as_str().unwrap_or("modele").to_string();
                            let xml = a["mjcf_xml"].as_str().unwrap_or("").to_string();
                            rsx! {
                                div { key: "{i}", class: "report",
                                    h4 { "{name}" }
                                    div { class: "kv",
                                        span { "Masse calculée" } span { class: "num", "{fmt(&checks[\"mass\"][\"computed_kg\"], 4)} kg" }
                                        span { "Masse dans MuJoCo" } span { class: "num", "{fmt(&checks[\"mass\"][\"mujoco_kg\"], 4)} kg" }
                                        span { "Écart de pose max" } span { class: "num", {max_err.map(|e| format!("{e:.1e} m")).unwrap_or_default()} }
                                        span { "Durée simulée" } span { class: "num", "{fmt(&dynamics[\"duration_s\"], 2)} s" }
                                        span { "Stabilité" } span { class: if stable { "badge ok" } else { "badge err" }, if stable { "stable" } else { "instable" } }
                                    }
                                    table {
                                        tr { th { "pièce" } th { "masse" } th { "centre (mm)" } }
                                        for (p, m) in a["parts"].as_object().cloned().unwrap_or_default() {
                                            tr { key: "{p}",
                                                td { "{p}" }
                                                td { class: "num", {format!("{:.1} g", m["mass_kg"].as_f64().unwrap_or(0.0) * 1000.0)} }
                                                td { class: "num",
                                                    {m["centre_m"].as_array().map(|c| c.iter().map(|v| format!("{:.1}", v.as_f64().unwrap_or(0.0) * 1000.0)).collect::<Vec<_>>().join(", ")).unwrap_or_default()}
                                                }
                                            }
                                        }
                                    }
                                    button {
                                        onclick: move |_| {
                                            let payload = (format!("{name}.xml"), xml.clone());
                                            spawn(async move {
                                                let eval = document::eval(DOWNLOAD_JS);
                                                let _ = eval.send(payload);
                                            });
                                        },
                                        "Télécharger le MJCF"
                                    }
                                }
                            }
                        }
                    }
                    for (i, d) in r["diagnostics"].as_array().cloned().unwrap_or_default().iter().enumerate() {
                        div { key: "d{i}", class: "diag {d[\"severity\"].as_str().unwrap_or(\"\")}",
                            span { class: "code", {d["code"].as_str().unwrap_or("").to_string()} }
                            span { {d["message"].as_str().unwrap_or("").to_string()} }
                        }
                    }
                }
                div { class: "card future",
                    h4 { "Apprentissage par renforcement" }
                    p { class: "muted small", "Prochain jalon : environnements d'entraînement générés depuis l'assemblage." }
                }
            }
            div { class: "center",
                Viewer3D { assembly: current.clone(), caption: current.clone().map(|c| format!("Assemblage {c}")) }
            }
        }
    }
}
