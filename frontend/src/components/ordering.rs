//! Usinage > Électronique: each board of the program made ready for its house (ADR-033).
//! The server draws the tracks, checks everything and writes the files; this page tells the
//! verdict, shows the real tracks and the board in 3D, and gives the files.

use dioxus::core::spawn_forever;
use dioxus::prelude::*;
use gloo_timers::future::TimeoutFuture;
use serde_json::{Value, json};

use crate::api;
use crate::state::{AppState, Domain, Mode};

/// What the server does, in order, and how it is said here.
const STEPS: [(&str, &str); 4] = [
    ("tracks", "Tracer les pistes"),
    ("copper", "Contrôler le cuivre et la chaleur"),
    ("review", "Relire le schéma, les pièces et leur stock"),
    ("files", "Écrire les fichiers, le programme et la vue en 3D"),
];

/// The views of a board: the file of the order, and its name here.
const VIEWS: [(&str, &str); 5] = [
    ("view", "En 3D"),
    ("F.Cu", "Pistes du dessus"),
    ("B.Cu", "Pistes du dessous"),
    ("top", "Dessus"),
    ("bottom", "Dessous"),
];

/// The files to download, and what each one is for.
const FILES: [(&str, &str); 7] = [
    ("guide", "Comment commander, pas à pas"),
    ("gerbers", "Le cuivre et les trous, pour l'usine"),
    ("bom", "La liste des pièces, pour l'usine"),
    ("cpl", "La place des pièces, pour l'usine"),
    ("program", "Le programme à mettre dans la puce"),
    ("tool", "De quoi parler à la carte (Python)"),
    ("kicad", "La carte, pour l'ouvrir dans KiCad"),
];

/// Fetch a file with the sign-in token, then show it in the element of this id, or save it
/// under this name: `[url, id, name]`. A picture or a frame cannot send the token itself.
const FETCH_JS: &str = r#"
const [url, id, name] = await dioxus.recv();
const token = localStorage.getItem('ptahcad-token');
const res = await fetch(url, {headers: token ? {Authorization: 'Bearer ' + token} : {}});
if (!res.ok) { dioxus.send(await res.text()); return; }
const href = URL.createObjectURL(await res.blob());
if (id) {
  const el = document.getElementById(id);
  if (el) { if (el.dataset.held) URL.revokeObjectURL(el.dataset.held); el.src = el.dataset.held = href; }
} else {
  const a = Object.assign(document.createElement('a'), {href, download: name});
  document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(href);
}
dioxus.send('');
"#;

fn fetch(state: AppState, url: String, id: String, name: String) {
    spawn(async move {
        let mut eval = document::eval(FETCH_JS);
        if eval.send(json!([url, id, name])).is_err() {
            return;
        }
        if let Ok(Value::String(err)) = eval.recv::<Value>().await
            && !err.is_empty()
        {
            state.status(Some(format!("Fichier refusé : {err}")));
        }
    });
}

fn text(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}

fn list(v: &Value) -> Vec<Value> {
    v.as_array().cloned().unwrap_or_default()
}

/// Start an order and follow it to its end; it goes on while other pages are open.
fn launch(mut state: AppState) {
    let source = state.source.peek().clone();
    spawn_forever(async move {
        let id = match api::order_start(&source).await {
            Ok(id) => id,
            Err(e) => return state.status(Some(e)),
        };
        state.ordered.set(source);
        loop {
            match api::order_status(&id).await {
                Ok(order) => {
                    let over = !order.running();
                    state.order.set(Some(order));
                    if over {
                        break;
                    }
                }
                Err(e) => {
                    state.order.set(None);
                    state.status(Some(e));
                    break;
                }
            }
            TimeoutFuture::new(700).await;
        }
    });
}

#[component]
pub fn Ordering() -> Element {
    let state = use_context::<AppState>();
    let tools = use_resource(api::board_tools);
    let order = state.order.read().clone();
    let running = order.as_ref().is_some_and(api::Order::running);
    let stale = order.is_some() && *state.ordered.read() != *state.source.read();
    let missing = match tools.read().as_ref() {
        Some(Ok(t)) => list(&t["missing"]),
        _ => vec![],
    };
    let has_board = state
        .check
        .read()
        .summary
        .as_ref()
        .is_some_and(|s| !s.boards.is_empty());
    let id = order.as_ref().map(|o| o.id.clone()).unwrap_or_default();
    rsx! {
        div { class: "workbench circuit ordering",
            div { class: "machining-head",
                h3 { "Commander la carte" }
                p { class: "muted",
                    "PtahCAD trace les pistes, contrôle la carte, essaie son programme sur une puce simulée "
                    "et prépare les fichiers de l'usine. Compter une à trois minutes. Rien n'est commandé ni payé ici."
                }
                div { class: "machining-actions",
                    if running {
                        button { class: "danger",
                            onclick: move |_| {
                                let id = id.clone();
                                spawn(async move {
                                    if let Err(e) = api::order_stop(&id).await {
                                        state.status(Some(e));
                                    }
                                });
                            },
                            "Arrêter"
                        }
                    } else {
                        button { class: "primary", disabled: !has_board || !missing.is_empty(),
                            onclick: move |_| launch(state),
                            if order.is_some() { "Refaire" } else { "Préparer la commande" }
                        }
                    }
                    if !has_board {
                        span { class: "muted", "Le programme ne décrit aucune carte. L'exemple « demo_board » en est une." }
                    }
                    if stale && !running {
                        span { class: "circuit-warning", "Le programme a changé depuis : cette commande est celle d'avant." }
                    }
                }
            }
            if !missing.is_empty() {
                div { class: "machining-error",
                    p { "Il manque des logiciels sur le serveur du studio :" }
                    ul {
                        for t in missing.iter() {
                            li { key: "{t[\"name\"]}", b { "{text(&t[\"name\"])}" } " : " code { "{text(&t[\"install\"])}" } }
                        }
                    }
                }
            }
            if let Some(o) = order {
                if o.running() {
                    Steps { order: o }
                } else if o.state == "stopped" {
                    p { class: "muted", "Arrêté avant la fin." }
                } else if o.state == "failed" {
                    div { class: "machining-error", p { "La commande s'est arrêtée sur une erreur :" } pre { "{o.error}" } }
                } else {
                    Problems { diagnostics: o.diagnostics.clone() }
                    for b in o.boards.iter() {
                        BoardOrder { key: "{o.id}{b[\"board\"]}", job: o.id.clone(), board: b.clone() }
                    }
                }
            }
        }
    }
}

/// The errors of the program itself: without a board, there is nothing else to show.
#[component]
fn Problems(diagnostics: Vec<Value>) -> Element {
    let errors: Vec<Value> = diagnostics
        .into_iter()
        .filter(|d| d["severity"] == "error")
        .collect();
    if errors.is_empty() {
        return rsx! {};
    }
    rsx! {
        div { class: "machining-error",
            ul {
                for d in errors.iter() {
                    li { "{text(&d[\"message\"])}" }
                }
            }
        }
    }
}

/// Where a running order is.
#[component]
fn Steps(order: api::Order) -> Element {
    let board = order.said.last().map(|s| s.board.clone());
    let at = order
        .said
        .last()
        .and_then(|s| STEPS.iter().position(|(k, _)| *k == s.step));
    rsx! {
        section { class: "circuit-board",
            header {
                h4 { if let Some(b) = board { "{b}" } else { "Lecture du programme…" } }
                span { class: "muted", "{order.seconds:.0} s" }
            }
            ul { class: "order-steps",
                for (k, (_, label)) in STEPS.iter().enumerate() {
                    li { key: "{k}",
                        class: match at { Some(n) if k < n => "done", Some(n) if k == n => "now", _ => "" },
                        "{label}"
                    }
                }
            }
        }
    }
}

/// One board: the verdict first, then what it rests on, its views and its files.
#[component]
fn BoardOrder(job: String, board: Value) -> Element {
    let mut state = use_context::<AppState>();
    let mut view = use_signal(|| "view");
    let mut notes = use_signal(|| false);
    let name = text(&board["board"]).to_string();
    let ok = board["ok"].as_bool().unwrap_or(false);
    let files = board["files"].clone();
    let frame = format!("order-view-{name}");
    let base = format!("/api/board/order/{job}/{name}");
    let findings = list(&board["findings"]);
    let serious = findings.iter().filter(|f| f["level"] != "note");
    let asides: Vec<Value> = findings
        .iter()
        .filter(|f| f["level"] == "note")
        .cloned()
        .collect();
    let prices = list(&board["prices"]);
    let size = list(&board["size_mm"]);
    let millimetres: Vec<String> = size
        .iter()
        .filter_map(|v| v.as_f64())
        .map(|v| format!("{v:.0}"))
        .collect();
    let unrouted = findings.iter().any(|f| f["code"] == "unrouted");

    let wanted = (base.clone(), frame.clone());
    use_effect(use_reactive((&wanted,), move |((base, frame),)| {
        let kind = view();
        fetch(
            state,
            format!("{base}/file/{kind}"),
            format!("{frame}-{kind}"),
            String::new(),
        );
    }));

    rsx! {
        section { class: "circuit-board order",
            header {
                h4 { "{name}" }
                span { class: "muted", "{millimetres.join(\" × \")} mm, {board[\"layers\"]} couches de cuivre" }
            }
            p { class: if ok { "verdict ok" } else { "verdict no" }, "{text(&board[\"verdict\"])}" }
            ul { class: "order-steps",
                for s in list(&board["steps"]) {
                    li { key: "{s[\"name\"]}", class: if s["ok"] == true { "done" } else { "failed" }, "{text(&s[\"text\"])}" }
                }
            }
            for f in serious {
                p { class: if f["level"] == "error" { "finding error" } else { "finding warning" }, "{text(&f[\"text\"])}" }
            }
            if unrouted {
                button { class: "link",
                    onclick: move |_| {
                        state.optimization_domain.set(Domain::Electronic);
                        state.mode.set(Mode::Optimization);
                    },
                    "Replacer les composants (Optimisation > Électronique)"
                }
            }
            if !asides.is_empty() {
                button { class: "link", onclick: move |_| notes.toggle(),
                    if notes() { "Cacher les remarques" } else { "Voir {asides.len()} remarques" }
                }
                if notes() {
                    for f in asides.iter() {
                        p { class: "finding note", "{text(&f[\"text\"])}" }
                    }
                }
            }
            if !prices.is_empty() {
                div { class: "circuit-cards",
                    for p in prices.iter() {
                        div { class: "card", key: "{p[\"boards\"]}",
                            span { class: "muted", "{p[\"boards\"]} cartes assemblées" }
                            strong { "≈ {p[\"total\"].as_f64().unwrap_or(0.0):.0} {text(&p[\"money\"])}" }
                            span { class: "muted", "{p[\"total\"].as_f64().unwrap_or(0.0) / p[\"boards\"].as_f64().unwrap_or(1.0):.0} {text(&p[\"money\"])} la carte" }
                        }
                    }
                }
            }
            div { class: "picks",
                for (kind, label) in VIEWS {
                    if files[kind].is_string() {
                        button { key: "{kind}", class: if view() == kind { "mini active" } else { "mini" },
                            onclick: move |_| view.set(kind),
                            "{label}"
                        }
                    }
                }
            }
            if view() == "view" {
                iframe { id: "{frame}-view", class: "order-solid", title: "{name} en 3D" }
            } else {
                img { id: "{frame}-{view}", class: "order-flat", alt: "{name} : {view}" }
            }
            ul { class: "machine-files order-files",
                for (kind, what) in FILES {
                    if let Some(path) = files[kind].as_str() {
                        {
                            let file = path.rsplit('/').next().unwrap_or(path).to_string();
                            let url = format!("{base}/file/{kind}");
                            let saved = file.clone();
                            rsx! {
                                li { key: "{kind}",
                                    span { class: "file-name", "{file}" }
                                    span { class: "muted", "{what}" }
                                    button { class: "link", onclick: move |_| fetch(state, url.clone(), String::new(), saved.clone()), "Télécharger" }
                                }
                            }
                        }
                    }
                }
            }
            div { class: "machining-actions",
                button { class: "primary",
                    onclick: move |_| fetch(state, format!("{base}/zip"), String::new(), format!("{name}.zip")),
                    "Tout télécharger (.zip)"
                }
                span { class: "muted", "Le guide COMMANDER.md, dans le dossier, dit quoi faire de chaque fichier." }
            }
        }
    }
}
