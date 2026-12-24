//! Library of reference objects (servos, boards, motors, bearings): look at
//! one in 3D, read where its dimensions come from, insert it in the program.

use dioxus::prelude::*;

use crate::api::{self, LibraryItem};
use crate::components::viewer::call_viewer;
use crate::state::{AppState, Selection};

const VIEWER_JS: Asset = asset!("/assets/viewer.js");

fn use_items() -> Resource<Result<Vec<LibraryItem>, String>> {
    use_resource(api::library)
}

#[component]
pub fn LibraryPanel() -> Element {
    let state = use_context::<AppState>();
    let items = use_items();
    let selected = match (state.selection)() {
        Selection::Library(id) => Some(id),
        _ => None,
    };
    let list = match &*items.read() {
        Some(Ok(list)) => list.clone(),
        Some(Err(e)) => return rsx! { p { class: "muted", "Bibliothèque indisponible : {e}" } },
        None => return rsx! { p { class: "muted", "Chargement…" } },
    };
    let mut categories: Vec<String> = list.iter().map(|i| i.category.clone()).collect();
    categories.dedup();
    categories.sort();
    categories.dedup();
    rsx! {
        div { class: "tree library",
            p { class: "muted small",
                "Objets de référence aux cotes relevées. Leur enveloppe (…_envelope) sert aussi de zone à garder ou interdite dans un design génératif."
            }
            for cat in categories {
                div { key: "{cat}", class: "tree-group",
                    div { class: "group-title", "{cat}" }
                    for item in list.iter().filter(|i| i.category == cat) {
                        div {
                            key: "{item.id}",
                            class: if selected.as_deref() == Some(item.id.as_str()) { "row selected" } else { "row" },
                            onclick: {
                                let id = item.id.clone();
                                move |_| state.select(Selection::Library(id.clone()))
                            },
                            span { class: "icon", "◇" }
                            span { class: "label", "{item.label}" }
                        }
                    }
                }
            }
        }
    }
}

#[component]
pub fn LibraryPreview(id: String) -> Element {
    let mut state = use_context::<AppState>();
    let items = use_items();
    let mut message = use_signal(|| None::<String>);
    let item = match &*items.read() {
        Some(Ok(list)) => list.iter().find(|i| i.id == id).cloned(),
        _ => None,
    };

    use_effect(use_reactive((&item,), move |(item,)| {
        let Some(item) = item else { return };
        message.set(None);
        spawn(async move {
            match api::scene(&item.snippet, None).await {
                Ok(scene) => {
                    let eval = document::eval(&call_viewer("setScene"));
                    let _ = eval.send(scene);
                }
                Err(e) => state.status(Some(e)),
            }
        });
    }));

    let Some(item) = item else {
        return rsx! { div { class: "viewer-empty", "Chargement…" } };
    };
    let insert = {
        let id = item.id.clone();
        let label = item.label.clone();
        move |_| {
            let source = state.source.peek().clone();
            let id = id.clone();
            let label = label.clone();
            spawn(async move {
                match api::library_insert(&source, &id).await {
                    Ok(done) => {
                        state.set_source(done.source);
                        message.set(Some(format!("« {label} » ajouté à la fin du programme.")));
                    }
                    Err(e) => message.set(Some(e)),
                }
            });
        }
    };
    let open_part = {
        let id = item.id.clone();
        move |_| {
            state.library_view.set(false);
            state.select(Selection::Part(id.clone()));
        }
    };
    let in_program = state
        .source
        .read()
        .contains(&format!("component {} ", item.id));

    rsx! {
        document::Script { src: VIEWER_JS, r#type: "module" }
        div { class: "viewer",
            div { id: "viewer3d", class: "canvas" }
            div { class: "caption", "{item.label}" }
        }
        div { class: "library-card",
            div { class: "row",
                if in_program {
                    button { onclick: open_part, "Voir dans l'arbre" }
                } else {
                    button { class: "primary", onclick: insert, "Insérer dans le programme" }
                }
                if let Some(m) = message() { span { class: "muted", "{m}" } }
            }
            p { b { "Source des cotes : " } "{item.source}" }
            if !item.note.is_empty() { p { class: "muted", "{item.note}" } }
            if let Some(env) = &item.envelope {
                p { class: "muted small", "Enveloppe utilisable dans un design génératif : " code { "{env}" } }
            }
        }
    }
}
