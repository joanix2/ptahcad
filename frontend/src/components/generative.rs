//! Design génératif: the regions of a `generate` block, a run that removes
//! material iteration by iteration ("simulate, trim, repeat"), and the
//! smoothed result coloured by stress, ready to print.

use dioxus::prelude::*;
use gloo_timers::future::TimeoutFuture;
use serde_json::{Value, json};

use crate::api::{self, GenerateJob, GenerateStep};
use crate::components::properties::BlockCard;
use crate::state::AppState;

const VIEWER_JS: Asset = asset!("/assets/viewer.js");

const SET_TOPOLOGY: &str = r#"
    const msg = await dioxus.recv();
    for (let i = 0; i < 200 && !window.roboViewer; i++) await new Promise(r => setTimeout(r, 50));
    const el = document.getElementById('viewer3d');
    if (window.roboViewer && el) { window.roboViewer.mount(el); window.roboViewer.setTopology(msg.data, msg.reframe); }
"#;

fn running(job: &GenerateJob) -> bool {
    matches!(job.state.as_str(), "queued" | "running")
}

/// Start a run of the block `name` and poll it until it ends.
pub fn launch(mut state: AppState, name: String, verify: bool) {
    let source = state.source.peek().clone();
    spawn(async move {
        let id = match api::generate_start(&source, &name, verify).await {
            Ok(id) => id,
            Err(e) => {
                state.status(Some(e));
                return;
            }
        };
        loop {
            match api::generate_status(&id).await {
                Ok(job) => {
                    let done = !running(&job);
                    state.generative.set(Some(job));
                    if done {
                        break;
                    }
                }
                Err(e) => {
                    state.status(Some(e));
                    break;
                }
            }
            TimeoutFuture::new(600).await;
        }
    });
}

/// The 3D view of one block: its regions, then the run's current or final shape.
#[component]
pub fn GenerativeView(name: String) -> Element {
    let state = use_context::<AppState>();
    let mut setup = use_signal(|| None::<Value>);
    let mut shown_job = use_signal(String::new);

    // The regions as set up, without running (they follow the text).
    use_effect(use_reactive((&name,), move |(name,)| {
        let source = state.source.read().clone();
        spawn(async move {
            match api::generate_regions(&source, &name).await {
                Ok(r) => setup.set(Some(r)),
                Err(e) => state.status(Some(e)),
            }
        });
    }));

    let job = state.generative.read().clone().filter(|j| j.name == name);

    // Push what there is to see to three.js: the run if any, else the setup.
    use_effect(use_reactive((&name,), move |(_name,)| {
        let job = state.generative.read().clone().filter(|j| j.name == _name);
        let setup = setup.read().clone();
        let (data, key) = match (&job, &setup) {
            (Some(j), _) => {
                let raw = &j.raw;
                let (mesh, stress) = match raw.get("result").filter(|r| !r.is_null()) {
                    Some(r) => (r["mesh"].clone(), r["stress"].clone()),
                    None => (raw["preview"].clone(), Value::Null),
                };
                let max = raw["result"]["stats"]["max_von_mises_mpa"].clone();
                (
                    json!({ "regions": raw["regions"], "mesh": mesh, "stress": stress,
                            "max_stress": max, "show_regions": stress.is_null() }),
                    j.id.clone(),
                )
            }
            (None, Some(s)) => (
                json!({ "regions": s["regions"], "show_regions": true }),
                format!("setup:{_name}"),
            ),
            (None, None) => return,
        };
        let reframe = *shown_job.peek() != key;
        shown_job.set(key);
        spawn(async move {
            let eval = document::eval(SET_TOPOLOGY);
            let _ = eval.send(json!({ "data": data, "reframe": reframe }));
        });
    }));

    let result = job.as_ref().and_then(|j| j.result.clone());
    let caption = match &job {
        Some(j) if running(j) => format!(
            "{name} · itération {} · {:.0} % du volume",
            j.history.last().map(|s| s.iteration).unwrap_or(0),
            j.history
                .last()
                .map(|s| s.volume_fraction * 100.0)
                .unwrap_or(100.0)
        ),
        Some(_) if result.is_some() => format!("{name} · forme finale, contrainte de von Mises"),
        _ => format!("{name} · zones du problème"),
    };
    let max_stress = result
        .as_ref()
        .and_then(|r| r.stats["max_von_mises_mpa"].as_f64());

    rsx! {
        document::Script { src: VIEWER_JS, r#type: "module" }
        div { class: "viewer",
            div { id: "viewer3d", class: "canvas" }
            div { class: "caption", "{caption}" }
            div { class: "parts-legend",
                if let Some(max) = max_stress {
                    span { class: "stress-scale",
                        span { "0" }
                        span { class: "ramp" }
                        span { "{max:.2} MPa" }
                    }
                } else {
                    span { class: "dot keep", "à garder" }
                    span { class: "dot avoid", "interdit" }
                    span { class: "dot fixed", "appui" }
                    span { class: "dot load", "charge" }
                }
            }
        }
    }
}

fn sparkline(history: &[GenerateStep]) -> Element {
    if history.len() < 2 {
        return rsx! {};
    }
    let (w, h) = (260.0, 70.0);
    let n = (history.len() - 1) as f64;
    let cmax = history
        .iter()
        .map(|s| s.compliance_nmm)
        .fold(f64::MIN, f64::max)
        .max(1e-12);
    let path = |f: &dyn Fn(&GenerateStep) -> f64| -> String {
        history
            .iter()
            .enumerate()
            .map(|(i, s)| {
                let x = i as f64 / n * w;
                let y = h - f(s) * (h - 4.0) - 2.0;
                format!("{}{x:.1},{y:.1}", if i == 0 { "M" } else { "L" })
            })
            .collect::<Vec<_>>()
            .join(" ")
    };
    let comp = path(&|s| s.compliance_nmm / cmax);
    let vol = path(&|s| s.volume_fraction);
    rsx! {
        svg { class: "spark", view_box: "0 0 {w} {h}", width: "100%", height: "70",
            path { d: "{vol}", class: "vol" }
            path { d: "{comp}", class: "comp" }
        }
        div { class: "spark-legend",
            span { class: "vol", "volume" }
            span { class: "comp", "souplesse (compliance)" }
        }
    }
}

/// Settings, run controls and the measured result of one block.
#[component]
pub fn GenerativePanel(name: String) -> Element {
    let state = use_context::<AppState>();
    let block = state
        .blocks
        .read()
        .blocks
        .iter()
        .find(|b| b.kind == "generate" && b.name.as_deref() == Some(name.as_str()))
        .cloned();
    let job = state.generative.read().clone().filter(|j| j.name == name);
    let busy = job.as_ref().is_some_and(running);
    let valid = state.check.read().ok;
    let mut verify = use_signal(|| true);
    let mut caps = use_signal(|| None::<Value>);
    use_hook(move || {
        spawn(async move {
            if let Ok(c) = api::generate_capabilities().await {
                caps.set(Some(c));
            }
        });
    });
    let caps_now = caps.read().clone();
    let has_ccx = caps_now
        .as_ref()
        .and_then(|c| c["calculix"].as_bool())
        .unwrap_or(false);
    let device = caps_now
        .as_ref()
        .map(|c| {
            let solver = c["solver"].as_str().unwrap_or("numpy");
            let dev = c["device"].as_str().unwrap_or("cpu");
            if dev == "cpu" {
                format!("{solver} sur le processeur")
            } else {
                format!("{solver} sur le GPU ({dev})")
            }
        })
        .unwrap_or_default();

    let start = {
        let name = name.clone();
        move |_| launch(state, name.clone(), has_ccx && *verify.peek())
    };
    let stop = {
        let job = job.clone();
        move |_| {
            if let Some(j) = &job {
                let id = j.id.clone();
                spawn(async move {
                    let _ = api::generate_cancel(&id).await;
                });
            }
        }
    };

    let stats = job
        .as_ref()
        .and_then(|j| j.result.as_ref())
        .map(|r| r.stats.clone());
    let f = |v: &Value, k: &str| v[k].as_f64().unwrap_or(0.0);
    let cases: Vec<f64> = stats
        .as_ref()
        .and_then(|s| s["case_compliance_nmm"].as_array().cloned())
        .unwrap_or_default()
        .iter()
        .filter_map(Value::as_f64)
        .collect();
    let ccx = stats
        .as_ref()
        .map(|s| s["calculix"].clone())
        .filter(|c| c["ran"].as_bool() == Some(true));
    // CalculiX (C3D8I) against the voxel model, case by case.
    let ccx_rows: Vec<(usize, f64, f64, f64, f64)> = ccx
        .as_ref()
        .and_then(|c| c["cases"].as_array().cloned())
        .unwrap_or_default()
        .iter()
        .enumerate()
        .map(|(i, c)| {
            let ours = cases.get(i).copied().unwrap_or(0.0);
            let theirs = c["compliance_nmm"].as_f64().unwrap_or(0.0);
            let gap = if ours > 0.0 {
                (theirs / ours - 1.0) * 100.0
            } else {
                0.0
            };
            (
                i + 1,
                theirs,
                gap,
                c["max_von_mises_mpa"].as_f64().unwrap_or(0.0),
                c["max_displacement_mm"].as_f64().unwrap_or(0.0),
            )
        })
        .collect();

    rsx! {
        if let Some(b) = block {
            BlockCard { block: b }
        }
        p { class: "muted small",
            "Le domaine est découpé en voxels. À chaque itération, un calcul par éléments finis donne l'énergie de déformation de chaque voxel ; on retire ceux qui travaillent le moins, jusqu'au volume visé (BESO)."
        }
        div { class: "row",
            if busy {
                button { class: "danger", onclick: stop, "Arrêter" }
            } else {
                button { class: "primary", disabled: !valid, onclick: start, "Lancer l'optimisation" }
            }
            label { class: "check small",
                title: if has_ccx { "Recalcule la forme finale avec CalculiX (éléments C3D8I)" } else { "CalculiX (ccx) n'est pas installé sur le serveur" },
                input { r#type: "checkbox", disabled: !has_ccx || busy, checked: has_ccx && verify(),
                    onchange: move |e| verify.set(e.checked()) }
                " Vérifier avec CalculiX"
            }
        }
        if !device.is_empty() {
            p { class: "muted small", "Solveur : multigrille sans matrice, {device}." }
        }
        if let Some(j) = &job {
            div { class: "report",
                div {
                    span { class: match j.state.as_str() { "done" => "badge ok", "failed" => "badge err", _ => "badge" },
                        {match j.state.as_str() {
                            "queued" => "en attente",
                            "running" => "en cours",
                            "done" => "terminé",
                            "cancelled" => "arrêté",
                            _ => "échec",
                        }}
                    }
                    span { class: "muted", " {j.history.len()} itérations · {j.elapsed:.0} s" }
                }
                {sparkline(&j.history)}
                if let Some(s) = &stats {
                    table {
                        tr { td { "Volume gardé" } td { class: "num", "{f(s, \"volume_fraction\") * 100.0:.1} %" } td { class: "why", "visé {f(s, \"target_volume\") * 100.0:.0} %" } }
                        tr { td { "Volume imprimé" } td { class: "num", "{f(s, \"mesh_volume_mm3\") / 1000.0:.1} cm³" }
                            td { class: "why", if s.get("mass_g").is_some() { "{f(s, \"mass_g\"):.0} g" } }
                        }
                        tr { td { "Souplesse" } td { class: "num", "{f(s, \"compliance_nmm\"):.3} N·mm" }
                            td { class: "why", "bloc plein : {f(s, \"compliance_full_nmm\"):.3} N·mm" }
                        }
                        tr { td { "Déplacement max" } td { class: "num", "{f(s, \"max_displacement_mm\") * 1000.0:.1} µm" } td {} }
                        tr { td { "Von Mises max" } td { class: "num", "{f(s, \"max_von_mises_mpa\"):.2} MPa" } td { class: "why", "estimation linéaire sur voxels" } }
                        tr { td { "Voxels" } td { class: "num", "{f(s, \"voxel_mm\"):.2} mm" } td { class: "why", "{f(s, \"design_voxels\"):.0} dans le domaine" } }
                        if s.get("min_member_mm").is_some() {
                            tr { td { "Épaisseur mini" } td { class: "num", "{f(s, \"min_member_mm\"):.1} mm" }
                                td { class: "why",
                                    "buse {f(s, \"nozzle_mm\"):.2} mm"
                                    if f(s, "thickened_voxels") > 0.0 { " · {f(s, \"thickened_voxels\"):.0} voxels ajoutés" }
                                    if f(s, "thin_voxels_left") > 0.0 { " · {f(s, \"thin_voxels_left\"):.0} encore fins" }
                                }
                            }
                        }
                        if cases.len() > 1 {
                            for (i, c) in cases.iter().enumerate() {
                                tr { key: "case{i}", td { "Cas de charge {i + 1}" } td { class: "num", "{c:.3} N·mm" } td { class: "why", "souplesse" } }
                            }
                        }
                    }
                    if !ccx_rows.is_empty() {
                        h4 { class: "small", "Contrôle CalculiX (C3D8I)" }
                        table {
                            for (i, comp, gap, _, _) in ccx_rows.iter().copied() {
                                tr { key: "ccx{i}",
                                    td { if ccx_rows.len() > 1 { "Souplesse, cas {i}" } else { "Souplesse" } }
                                    td { class: "num", "{comp:.3} N·mm" }
                                    td { class: "why", "{gap:+.1} % par rapport aux voxels" }
                                }
                            }
                            for (i, _, _, vm, disp) in ccx_rows.iter().copied() {
                                tr { key: "ccxs{i}",
                                    td { if ccx_rows.len() > 1 { "Von Mises max, cas {i}" } else { "Von Mises max" } }
                                    td { class: "num", "{vm:.2} MPa" }
                                    td { class: "why", "points de Gauss · dépl. {disp * 1000.0:.1} µm" }
                                }
                            }
                        }
                    }
                    if !j.result.as_ref().is_some_and(|r| r.converged) {
                        p { class: "muted small", "Pas encore convergé : la souplesse bougeait encore à l'arrêt." }
                    }
                }
                for (i, d) in j.diagnostics.iter().enumerate() {
                    div { key: "{i}", class: "diag {d[\"severity\"].as_str().unwrap_or(\"\")}",
                        span { class: "code", {d["code"].as_str().unwrap_or("").to_string()} }
                        span { {d["message"].as_str().unwrap_or("").to_string()} }
                    }
                }
            }
        }
        div { class: "card future",
            h4 { "Ce que le résultat garantit" }
            p { class: "muted small",
                "La forme la plus rigide trouvée pour ce volume, sous ces charges (tous les cas de charge ensemble), pour un matériau élastique linéaire. Le contrôle CalculiX recalcule les mêmes voxels avec des éléments plus précis en flexion : l'écart dit de combien le modèle de calcul flattait la pièce. Ce n'est toujours pas une preuve de résistance : l'impression (couches, remplissage) compte autant que la forme."
            }
        }
    }
}
