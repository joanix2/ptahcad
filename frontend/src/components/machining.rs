//! Usinage: every manufacturing file of the program, sorted by machine (3D
//! printer, laser cutter, JLCPCB, KiCad), to download one by one or by machine.

use dioxus::prelude::*;
use serde_json::{Value, json};

use crate::api;
use crate::components::printer::{PrinterPanel, use_printer};
use crate::state::AppState;

/// POST a request and save the answer as a file: `[url, body, filename]`.
const DOWNLOAD_JS: &str = r#"
const [url, body, name] = await dioxus.recv();
const res = await fetch(url, {
  method: 'POST', headers: {'Content-Type': 'application/json', ...(localStorage.getItem('ptahcad-token') ? {Authorization: 'Bearer ' + localStorage.getItem('ptahcad-token')} : {})},
  body: JSON.stringify(body),
});
if (!res.ok) { dioxus.send(await res.text()); return; }
const href = URL.createObjectURL(await res.blob());
const a = Object.assign(document.createElement('a'), {href, download: name});
document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(href);
dioxus.send('');
"#;

fn download(state: AppState, url: &'static str, body: Value, name: String) {
    spawn(async move {
        let mut eval = document::eval(DOWNLOAD_JS);
        if eval.send(json!([url, body, name])).is_err() {
            return;
        }
        if let Ok(Value::String(err)) = eval.recv::<Value>().await
            && !err.is_empty()
        {
            state.status(Some(format!("Téléchargement refusé : {err}")));
        }
    });
}

fn size(bytes: u64) -> String {
    match bytes {
        0..1_000 => format!("{bytes} o"),
        1_000..1_000_000 => format!("{:.1} ko", bytes as f64 / 1e3),
        _ => format!("{:.1} Mo", bytes as f64 / 1e6),
    }
}

fn icon(machine: &str) -> &'static str {
    match machine {
        "impression-3d" => "🧊",
        "decoupe-laser" => "✂",
        "jlcpcb" => "▦",
        "kicad" => "⌁",
        "assemblages" => "◇",
        _ => "📄",
    }
}

#[component]
pub fn Machining() -> Element {
    let state = use_context::<AppState>();
    let mut report = use_signal(|| None::<Value>);
    let mut built_for = use_signal(String::new);
    let mut busy = use_signal(|| false);
    let printer = use_printer();
    let source = (state.source)();
    let stale = built_for() != source;

    let mut prepare = move || {
        let source = state.source.peek().clone();
        busy.set(true);
        spawn(async move {
            match api::fabrication(&source).await {
                Ok(r) => {
                    report.set(Some(r));
                    built_for.set(source);
                }
                Err(e) => {
                    report.set(None);
                    state.status(Some(e));
                }
            }
            busy.set(false);
        });
    };
    // Build the files once when the tab opens; a build can take minutes, so a
    // changed program is only flagged, and rebuilt on demand.
    use_hook(prepare);

    let r = report();
    let ok = r.as_ref().and_then(|r| r["ok"].as_bool()).unwrap_or(false);
    rsx! {
        div { class: "workbench machining",
            div { class: "machining-head",
                h3 { "Usinage" }
                p { class: "muted",
                    "Les fichiers à envoyer à chaque machine, construits depuis le programme. "
                    "Un fichier ou toute une machine à la fois."
                }
                div { class: "machining-actions",
                    button { disabled: busy(), onclick: move |_| prepare(),
                        if busy() { "Construction…" } else { "Reconstruire" }
                    }
                    button { class: "primary", disabled: busy() || !ok,
                        onclick: move |_| download(
                            state, "/api/export",
                            json!({ "source": state.source.peek().clone() }),
                            "ptahcad-fabrication.zip".into(),
                        ),
                        "Tout télécharger (.zip)"
                    }
                    if stale && !busy() && r.is_some() {
                        span { class: "muted", "Le programme a changé depuis la construction." }
                    }
                }
            }
            PrinterPanel { printer }
            if busy() && r.is_none() {
                p { class: "muted", "Construction des pièces, des planches et des cartes…" }
            }
            if let Some(r) = r.clone() && !ok {
                div { class: "machining-error",
                    p { "Le programme ne se construit pas :" }
                    ul {
                        for d in r["diagnostics"].as_array().cloned().unwrap_or_default().into_iter()
                            .filter(|d| d["severity"] == "error")
                        {
                            li { "{d[\"code\"].as_str().unwrap_or(\"\")} : {d[\"message\"].as_str().unwrap_or(\"\")}" }
                        }
                    }
                }
            }
            if let Some(r) = r && ok {
                div { class: "machines",
                    for g in r["groups"].as_array().cloned().unwrap_or_default().into_iter() {
                        {
                            let id = g["id"].as_str().unwrap_or("").to_string();
                            let label = g["label"].as_str().unwrap_or("").to_string();
                            let note = g["note"].as_str().unwrap_or("").to_string();
                            let files = g["files"].as_array().cloned().unwrap_or_default();
                            let count = files.len();
                            let machine = id.clone();
                            rsx! {
                                section { key: "{id}", class: if count == 0 { "machine empty" } else { "machine" },
                                    header {
                                        span { class: "machine-icon", "{icon(&id)}" }
                                        div { class: "machine-title",
                                            h4 { "{label}" }
                                            span { class: "muted", if count == 0 { "aucun fichier" } else if count == 1 { "1 fichier" } else { "{count} fichiers" } }
                                        }
                                        if count > 0 {
                                            button {
                                                onclick: move |_| download(
                                                    state, "/api/export",
                                                    json!({ "source": state.source.peek().clone(), "machine": machine.clone() }),
                                                    format!("ptahcad-{machine}.zip"),
                                                ),
                                                "Télécharger (.zip)"
                                            }
                                        }
                                    }
                                    p { class: "machine-note", "{note}" }
                                    if count > 0 {
                                        ul { class: "machine-files",
                                            for f in files.into_iter() {
                                                {
                                                    let path = f["path"].as_str().unwrap_or("").to_string();
                                                    let name = f["name"].as_str().unwrap_or("").to_string();
                                                    let format = f["format"].as_str().unwrap_or("").to_uppercase();
                                                    let bytes = f["size"].as_u64().unwrap_or(0);
                                                    let file = name.clone();
                                                    let printable = path.starts_with("impression-3d/") && path.ends_with(".stl");
                                                    let can_print = printable && printer.connected()
                                                        && printer.slicer.read()["ready"] == true
                                                        && printer.busy.read().is_none();
                                                    let (send_path, print_path) = (path.clone(), path.clone());
                                                    rsx! {
                                                        li { key: "{path}",
                                                            span { class: "format", "{format}" }
                                                            span { class: "file-name", "{name}" }
                                                            span { class: "muted size", "{size(bytes)}" }
                                                            span { class: "file-actions",
                                                                button { class: "link",
                                                                    onclick: move |_| download(
                                                                        state, "/api/fabrication/file",
                                                                        json!({ "source": state.source.peek().clone(), "path": path.clone() }),
                                                                        file.clone(),
                                                                    ),
                                                                    "Télécharger"
                                                                }
                                                                if printable {
                                                                    button { class: "link", disabled: !can_print,
                                                                        title: "Trancher et envoyer à l'imprimante, sans lancer",
                                                                        onclick: move |_| printer.send_part(state, send_path.clone(), false),
                                                                        "Envoyer"
                                                                    }
                                                                    button { class: "link", disabled: !can_print,
                                                                        title: "Trancher, envoyer et lancer l'impression",
                                                                        onclick: move |_| printer.send_part(state, print_path.clone(), true),
                                                                        "Imprimer"
                                                                    }
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
