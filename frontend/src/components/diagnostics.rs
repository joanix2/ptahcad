//! Diagnostics of the compiler, with their code, line and hint.

use dioxus::prelude::*;

use crate::state::AppState;

#[component]
pub fn DiagnosticsPanel() -> Element {
    let state = use_context::<AppState>();
    let check = state.check.read();
    let scene_diags: Vec<crate::api::Diagnostic> = state
        .scene
        .read()
        .as_ref()
        .and_then(|s| s.get("diagnostics").cloned())
        .and_then(|d| serde_json::from_value(d).ok())
        .unwrap_or_default();
    let status = (state.status)();

    rsx! {
        div { class: "diagnostics",
            if let Some(err) = status {
                div { class: "diag error", "⚠ {err}" }
            }
            if check.diagnostics.is_empty() && scene_diags.is_empty() {
                div { class: "diag none", "Aucun diagnostic." }
            }
            for (i, d) in check.diagnostics.iter().chain(scene_diags.iter()).enumerate() {
                div { key: "{i}", class: "diag {d.severity}",
                    span { class: "code", "{d.code}" }
                    if let Some(s) = &d.span { span { class: "where", "l.{s.line}:{s.column}" } }
                    span { "{d.message}" }
                    if let Some(h) = &d.hint { span { class: "hint", "→ {h}" } }
                }
            }
        }
    }
}
