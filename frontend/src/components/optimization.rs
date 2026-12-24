//! Optimisation: unknowns, constraints and objectives of the program, solved
//! by the compiler's solvers with the reason for each value.

use dioxus::prelude::*;
use serde_json::Value;

use crate::api;
use crate::components::generative::{GenerativePanel, GenerativeView};
use crate::components::properties::BlockCard;
use crate::components::viewer::Viewer3D;
use crate::state::{AppState, Selection};

const KINDS: [&str; 6] = [
    "unknown", "require", "prefer", "minimize", "maximize", "assert",
];

#[component]
pub fn Optimization() -> Element {
    let state = use_context::<AppState>();
    let mut report = use_signal(|| None::<Value>);
    let mut tab = use_signal(|| None::<bool>); // Some(true): generative design
    let generates: Vec<String> = state
        .check
        .read()
        .summary
        .as_ref()
        .map(|s| s.generates.clone())
        .unwrap_or_default();
    let selected = match (state.selection)() {
        Selection::Generate(n) if generates.contains(&n) => Some(n),
        _ => generates.first().cloned(),
    };
    let generative = tab().unwrap_or(!generates.is_empty());
    let mut busy = use_signal(|| false);
    let blocks: Vec<_> = state
        .blocks
        .read()
        .blocks
        .iter()
        .filter(|b| KINDS.contains(&b.kind.as_str()))
        .cloned()
        .collect();

    let solve = move |_| {
        let source = state.source.peek().clone();
        busy.set(true);
        spawn(async move {
            match api::solve(&source).await {
                Ok(r) => report.set(Some(r)),
                Err(e) => state.status(Some(e)),
            }
            busy.set(false);
        });
    };

    let r = report();
    if generative {
        return rsx! {
            div { class: "workbench",
                div { class: "side wide",
                    div { class: "switch",
                        button { class: "active", "Design génératif" }
                        button { onclick: move |_| tab.set(Some(false)), "Dimensions" }
                    }
                    if generates.len() > 1 {
                        select {
                            onchange: move |e: FormEvent| state.select(Selection::Generate(e.value())),
                            for g in generates.iter() {
                                option { key: "{g}", value: "{g}", selected: selected.as_deref() == Some(g.as_str()), "{g}" }
                            }
                        }
                    }
                    match selected.clone() {
                        Some(name) => rsx! { GenerativePanel { name } },
                        None => rsx! {
                            p { class: "muted",
                                "Ce programme n'a pas de bloc « generate ». Ajoutez-en un depuis l'arbre (+ Ajouter, Design génératif) ou ouvrez l'exemple support_tube."
                            }
                        },
                    }
                }
                div { class: "center",
                    match selected {
                        Some(name) => rsx! { GenerativeView { name } },
                        None => rsx! { Viewer3D { caption: "Pièces".to_string() } },
                    }
                }
            }
        };
    }
    rsx! {
        div { class: "workbench",
            div { class: "side wide",
                div { class: "switch",
                    button { onclick: move |_| tab.set(Some(true)), "Design génératif" }
                    button { class: "active", "Dimensions" }
                }
                h3 { "Problème de conception" }
                p { class: "muted small",
                    "Les inconnues sont choisies par le solveur sous les contraintes (require, prefer) et selon l'objectif (minimize, maximize)."
                }
                if blocks.is_empty() {
                    p { class: "muted", "Ce programme n'a ni inconnue ni objectif : ajoutez-en depuis l'arbre (+ Ajouter, Inconnue, Exigence, Objectif)." }
                }
                for b in blocks {
                    BlockCard { key: "{b.span.start}", block: b }
                }
                button { class: "primary", disabled: busy(), onclick: solve,
                    if busy() { "Résolution…" } else { "Résoudre" }
                }
                if let Some(r) = r {
                    div { class: "report",
                        div {
                            span { class: if r["ok"].as_bool().unwrap_or(false) { "badge ok" } else { "badge err" },
                                {r["status"].as_str().unwrap_or("non résolu").to_string()}
                            }
                            if let Some(s) = r["solver"].as_str() { span { class: "muted", " solveur {s}" } }
                        }
                        table {
                            for (name, value) in r["values"].as_object().cloned().unwrap_or_default() {
                                tr { key: "{name}",
                                    td { code { "{name}" } }
                                    td { class: "num", {value.as_str().unwrap_or("").to_string()} }
                                    td { class: "why",
                                        for (i, why) in r["explanation"][&name].as_array().cloned().unwrap_or_default().iter().enumerate() {
                                            div { key: "{i}", {why.as_str().unwrap_or("").to_string()} }
                                        }
                                    }
                                }
                            }
                        }
                        for (i, d) in r["diagnostics"].as_array().cloned().unwrap_or_default().iter().enumerate() {
                            div { key: "{i}", class: "diag {d[\"severity\"].as_str().unwrap_or(\"\")}",
                                span { class: "code", {d["code"].as_str().unwrap_or("").to_string()} }
                                span { {d["message"].as_str().unwrap_or("").to_string()} }
                            }
                        }
                    }
                }
            }
            div { class: "center",
                Viewer3D { caption: "Pièces avec les valeurs résolues".to_string() }
            }
        }
    }
}
