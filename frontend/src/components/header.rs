//! Top bar: examples, workbench tabs, fabrication export, agent toggle.

use dioxus::prelude::*;

use crate::api;
use crate::state::{AppState, Mode, Selection};

/// Download every manufacturing file as one zip, straight from the browser.
const EXPORT_JS: &str = r#"
const source = await dioxus.recv();
const res = await fetch('/api/export', {
  method: 'POST', headers: {'Content-Type': 'application/json', ...(localStorage.getItem('ptahcad-token') ? {Authorization: 'Bearer ' + localStorage.getItem('ptahcad-token')} : {})},
  body: JSON.stringify({source}),
});
if (!res.ok) { dioxus.send(await res.text()); return; }
const url = URL.createObjectURL(await res.blob());
const a = Object.assign(document.createElement('a'), {href: url, download: 'ptahcad-fabrication.zip'});
document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
dioxus.send('');
"#;

/// Let the user pick the box generator's parametres.json; send back its text.
const PICK_JSON_JS: &str = r#"
const input = Object.assign(document.createElement('input'), {type: 'file', accept: '.json,application/json'});
input.onchange = async () => {
  const file = input.files && input.files[0];
  dioxus.send(file ? JSON.stringify({name: file.name, text: await file.text()}) : '');
};
input.click();
"#;

#[component]
pub fn Header() -> Element {
    let mut state = use_context::<AppState>();
    let examples = use_resource(api::examples);
    let ok = state.check.read().ok;
    let mode = (state.mode)();
    let agent_open = (state.agent_open)();

    rsx! {
        header { class: "toolbar",
            div { class: "brand", span { class: "logo", "◆" } " PtahCAD" }
            select {
                class: "examples",
                onchange: move |e| {
                    let name = e.value();
                    if let Some(Ok(list)) = examples.read().as_ref()
                        && let Some(ex) = list.iter().find(|x| x.name == name)
                    {
                        state.set_source(ex.source.clone());
                        state.select(Selection::Nothing);
                    }
                },
                option { value: "", "Exemples…" }
                if let Some(Ok(list)) = examples.read().as_ref() {
                    for ex in list.iter() {
                        option { key: "{ex.name}", value: "{ex.name}", "{ex.name}" }
                    }
                }
            }
            button {
                title: "Importer le parametres.json du générateur de boîtes : la boîte devient un programme PtahCAD",
                onclick: move |_| {
                    spawn(async move {
                        let mut eval = document::eval(PICK_JSON_JS);
                        let Ok(picked) = eval.recv::<String>().await else { return };
                        if picked.is_empty() {
                            return;
                        }
                        let file: serde_json::Value = serde_json::from_str(&picked).unwrap_or_default();
                        let text = file["text"].as_str().unwrap_or_default();
                        let params = match serde_json::from_str::<serde_json::Value>(text) {
                            Ok(v) if v.is_object() => v,
                            _ => {
                                state.status(Some("ce fichier n'est pas un JSON de boîte".into()));
                                return;
                            }
                        };
                        match api::import_box(params, "coffret").await {
                            Ok(source) => {
                                state.set_source(source);
                                state.select(Selection::Laser("coffret_cut".into()));
                                state.status(None);
                            }
                            Err(e) => state.status(Some(e)),
                        }
                    });
                },
                "Importer une boîte (JSON)"
            }
            nav { class: "modes",
                for m in Mode::ALL {
                    button {
                        class: if mode == m { "mode active" } else { "mode" },
                        onclick: move |_| state.mode.set(m),
                        "{m.label()}"
                    }
                }
            }
            div { class: "spacer" }
            span { class: if ok { "badge ok" } else { "badge err" },
                if ok { "programme valide" } else { "erreurs" }
            }
            if (state.building)() { span { class: "badge", "construction…" } }
            button {
                disabled: !ok,
                title: "STL et STEP pour l'impression 3D, SVG pour la découpe laser",
                onclick: move |_| {
                    let source = state.source.peek().clone();
                    spawn(async move {
                        let mut eval = document::eval(EXPORT_JS);
                        let _ = eval.send(source);
                        if let Ok(err) = eval.recv::<String>().await {
                            state.status((!err.is_empty()).then_some(err));
                        }
                    });
                },
                "Exporter la fabrication"
            }
            button {
                class: if agent_open { "toggle active" } else { "toggle" },
                title: "Afficher ou masquer l'agent",
                onclick: move |_| state.agent_open.set(!agent_open),
                "✦ Agent"
            }
            if let api::Session::SignedIn(user) = api::SESSION() {
                span { class: "account muted", title: "Compte {user.role}", "{user.name}" }
                button {
                    class: "mini",
                    title: "Se déconnecter de ce navigateur",
                    onclick: move |_| api::sign_out(),
                    "⏻"
                }
            }
        }
    }
}
