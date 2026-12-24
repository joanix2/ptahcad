//! 3D view (three.js) with joint sliders, and the laser sheet view.

use dioxus::prelude::*;
use serde_json::{Value, json};

use crate::api;
use crate::state::AppState;

const VIEWER_JS: Asset = asset!("/assets/viewer.js");

/// Wait for the viewer module, then call one of its methods with the data sent.
pub(crate) fn call_viewer(method: &str) -> String {
    format!(
        r#"
        const data = await dioxus.recv();
        for (let i = 0; i < 200 && !window.roboViewer; i++) await new Promise(r => setTimeout(r, 50));
        const el = document.getElementById('viewer3d');
        if (window.roboViewer && el) {{ window.roboViewer.mount(el); window.roboViewer.{method}(data); }}
        "#
    )
}

#[derive(Clone, PartialEq)]
struct JointUi {
    id: String,
    unit: String,
    min: f64,
    max: f64,
}

fn joints(scene: &Value) -> Vec<JointUi> {
    let mut out = Vec::new();
    for asm in scene["assemblies"].as_array().into_iter().flatten() {
        for j in asm["joints"].as_array().into_iter().flatten() {
            // A coupled joint (gear, rack) has no slider: it moves with its leader.
            if j["follows"].is_string() {
                continue;
            }
            let unit = j["unit"].as_str().unwrap_or("").to_string();
            let Some((lo, hi)) = j["lower_si"].as_f64().zip(j["upper_si"].as_f64()) else {
                continue;
            };
            let scale = if unit == "deg" {
                180.0 / std::f64::consts::PI
            } else {
                1000.0
            };
            out.push(JointUi {
                id: j["id"].as_str().unwrap_or("").to_string(),
                unit,
                min: lo * scale,
                max: hi * scale,
            });
        }
    }
    out
}

/// Keep only one assembly (and hide free parts) when an assembly is selected.
fn focus(scene: &Value, assembly: Option<&str>) -> Value {
    let Some(name) = assembly else {
        return scene.clone();
    };
    let mut s = scene.clone();
    let kept: Vec<Value> = scene["assemblies"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|a| a["name"] == name)
        .cloned()
        .collect();
    s["assemblies"] = Value::Array(kept);
    s["only_assemblies"] = json!(true);
    s
}

/// Set one joint (from its slider on screen or in the headset), solve the pose and
/// show it. The headset panel is told the values so that both agree.
fn move_joint(state: AppState, mut pose: Signal<Vec<(String, String)>>, id: String, value: String) {
    let mut current = pose.peek().clone();
    current.retain(|(k, _)| *k != id);
    current.push((id, value));
    pose.set(current.clone());
    let values: serde_json::Map<String, Value> = current
        .iter()
        .map(|(k, v)| (k.clone(), Value::String(v.clone())))
        .collect();
    let source = state.source.peek().clone();
    spawn(async move {
        let eval = document::eval(&call_viewer("setJointValues"));
        let _ = eval.send(Value::Object(values));
        match api::pose(&source, &current).await {
            Ok(placed) => {
                let eval = document::eval(&call_viewer("setPose"));
                let _ = eval.send(placed);
            }
            Err(err) => state.status(Some(err)),
        }
    });
}

/// Joints moved in the headset (WebXR panel) come back here as `[id, value]`.
const HEADSET_JOINTS_JS: &str = r#"
    for (let i = 0; i < 200 && !window.roboViewer; i++) await new Promise(r => setTimeout(r, 50));
    if (window.roboViewer) window.roboViewer.onJoint = (id, value) => dioxus.send([id, value]);
    await new Promise(() => {});
"#;

#[component]
pub fn Viewer3D(assembly: Option<String>, caption: Option<String>) -> Element {
    let state = use_context::<AppState>();
    let pose = use_signal(Vec::<(String, String)>::new);

    use_effect(move || {
        spawn(async move {
            let mut eval = document::eval(HEADSET_JOINTS_JS);
            while let Ok((id, value)) = eval.recv::<(String, String)>().await {
                move_joint(state, pose, id, value);
            }
        });
    });

    // Each new scene (or focus) goes to three.js and resets the joint sliders.
    use_effect(use_reactive((&assembly,), move |(assembly,)| {
        let Some(scene) = state.scene.read().clone() else {
            return;
        };
        let mut pose = pose;
        pose.set(Vec::new());
        let shown = focus(&scene, assembly.as_deref());
        spawn(async move {
            let eval = document::eval(&call_viewer("setScene"));
            let _ = eval.send(shown);
        });
    }));

    let scene = state.scene.read().clone();
    let shown = scene.as_ref().map(|s| focus(s, assembly.as_deref()));
    let joint_list = shown.as_ref().map(joints).unwrap_or_default();
    let parts: Vec<String> = scene
        .as_ref()
        .and_then(|s| s["parts"].as_array().cloned())
        .unwrap_or_default()
        .iter()
        .map(|p| {
            let name = p["name"]
                .as_str()
                .unwrap_or("?")
                .replace("__apercu", "aperçu");
            match p["solid"]["volume_mm3"].as_f64() {
                Some(v) => format!("{name} · {v:.0} mm³"),
                None => name,
            }
        })
        .collect();

    rsx! {
        document::Script { src: VIEWER_JS, r#type: "module" }
        div { class: "viewer",
            div { id: "viewer3d", class: "canvas" }
            if scene.is_none() {
                div { class: "viewer-empty",
                    if (state.building)() { "Construction des solides…" } else { "Rien à afficher pour l'instant." }
                }
            }
            if let Some(c) = caption { div { class: "caption", "{c}" } }
            if !parts.is_empty() {
                div { class: "parts-legend",
                    for p in parts { span { key: "{p}", "{p}" } }
                }
            }
        }
        if !joint_list.is_empty() {
            div { class: "joints",
                h4 { "Liaisons" }
                for j in joint_list {
                    {
                        let current = pose.read().iter().find(|(k, _)| *k == j.id).map(|(_, v)| v.clone());
                        let shown = current.clone().unwrap_or_else(|| format!("0{}", j.unit));
                        let number = current
                            .map(|v| v.trim_end_matches(|c: char| c.is_alphabetic()).to_string())
                            .unwrap_or_else(|| "0".into());
                        rsx! {
                            div { key: "{j.id}", class: "joint",
                                label { "{j.id}" }
                                input {
                                    r#type: "range",
                                    min: "{j.min}",
                                    max: "{j.max}",
                                    step: "any",
                                    value: "{number}",
                                    oninput: {
                                        let j = j.clone();
                                        move |e: FormEvent| {
                                            let value = format!("{}{}", e.value(), j.unit);
                                            move_joint(state, pose, j.id.clone(), value);
                                        }
                                    },
                                }
                                span { class: "value", "{shown}" }
                            }
                        }
                    }
                }
            }
        }
    }
}

/// A laser box or a laser_cut: the 3D view (box assembled, or plates laid flat)
/// or the cut sheets.
#[component]
pub fn LaserView(name: String) -> Element {
    let mut sheets = use_signal(|| false);
    let caption = format!("{name} : vue 3D");
    rsx! {
        div { class: "laser-view",
            div { class: "switch laser-switch",
                button {
                    class: if !sheets() { "active" } else { "" },
                    onclick: move |_| sheets.set(false),
                    "Vue 3D"
                }
                button {
                    class: if sheets() { "active" } else { "" },
                    onclick: move |_| sheets.set(true),
                    "Planches de découpe"
                }
            }
            if sheets() {
                LaserSheets { name: Some(name.clone()) }
            } else {
                Viewer3D { caption }
            }
        }
    }
}

/// The sheets of one laser box (or of all of them), as cut.
#[component]
pub fn LaserSheets(name: Option<String>) -> Element {
    let state = use_context::<AppState>();
    let sheets: Vec<(String, String)> = state
        .scene
        .read()
        .as_ref()
        .and_then(|s| s["laser_sheets"].as_array().cloned())
        .unwrap_or_default()
        .iter()
        .filter(|s| name.as_deref().is_none_or(|n| s["box"] == n))
        .map(|s| {
            (
                s["name"].as_str().unwrap_or("").to_string(),
                s["svg"].as_str().unwrap_or("").to_string(),
            )
        })
        .collect();
    rsx! {
        div { class: "sheets-view",
            if sheets.is_empty() {
                p { class: "muted", if (state.building)() { "Découpe des panneaux…" } else { "Aucune planche." } }
            }
            for (n, svg) in sheets {
                figure { key: "{n}",
                    div { class: "sheet", dangerous_inner_html: "{svg}" }
                    figcaption { "{n}" }
                }
            }
        }
    }
}
