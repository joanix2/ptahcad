//! DSL view: the whole program as text, and the files it produces.

use dioxus::prelude::*;

use crate::state::AppState;

#[component]
pub fn Editor() -> Element {
    let state = use_context::<AppState>();
    let source = state.source.read().clone();
    let lines = source.lines().count().max(1);
    let flagged: Vec<usize> = state
        .check
        .read()
        .diagnostics
        .iter()
        .filter_map(|d| d.span.as_ref().map(|s| s.line))
        .collect();

    rsx! {
        div { class: "editor",
            div { class: "gutter",
                for n in 1..=lines {
                    div { key: "{n}", class: if flagged.contains(&n) { "ln flagged" } else { "ln" }, "{n}" }
                }
            }
            textarea {
                class: "code",
                spellcheck: false,
                value: "{source}",
                oninput: move |e| state.set_source(e.value()),
            }
        }
    }
}

/// The program file, then what the compiler generates from it.
#[component]
pub fn FileList() -> Element {
    let state = use_context::<AppState>();
    let module = state
        .blocks
        .read()
        .module
        .clone()
        .unwrap_or_else(|| "main".into());
    let summary = state.check.read().summary.clone().unwrap_or_default();
    let sheets: Vec<String> = state
        .scene
        .read()
        .as_ref()
        .and_then(|s| s["laser_sheets"].as_array().cloned())
        .unwrap_or_default()
        .iter()
        .filter_map(|s| s["name"].as_str().map(String::from))
        .collect();
    rsx! {
        div { class: "files",
            h4 { "Source" }
            div { class: "file active", "📄 {module}.ptah" }
            h4 { "Fichiers générés" }
            for p in summary.parts.iter() {
                div { key: "{p}",
                    div { class: "file gen", "🧊 impression-3d/{p}.stl" }
                    div { class: "file gen", "🧊 impression-3d/{p}.step" }
                }
            }
            for s in sheets.iter() {
                div { key: "{s}", class: "file gen", "✂ decoupe-laser/{s}" }
            }
            p { class: "muted small", "« Exporter la fabrication » télécharge ces fichiers dans une archive." }
        }
    }
}
