//! Optimisation > Électronique: automatic placement of the components of each
//! board (ADR-026). The board is first drawn as it is, with its connections and
//! where they cross. Then the compiler proposes positions; the board is drawn
//! before and after, and the proposal is applied to the program text on demand:
//! the text stays the source of truth.

use dioxus::prelude::*;
use serde_json::Value;

use crate::api;
use crate::state::AppState;

fn f(v: &Value) -> f64 {
    v.as_f64().unwrap_or(0.0)
}

fn rect(v: &Value) -> Option<[f64; 4]> {
    let a = v.as_array()?;
    (a.len() == 4).then(|| [f(&a[0]), f(&a[1]), f(&a[2]), f(&a[3])])
}

/// A connection still to draw, from one pad to another.
struct Link {
    net: String,
    refs: Vec<String>, // the two parts that it joins
    a: (f64, f64),
    b: (f64, f64),
}

fn links(board: &Value, view: View) -> Vec<Link> {
    let key = if view == View::After {
        "links_after"
    } else {
        "links_before"
    };
    let at = |v: &Value| (f(&v[0]), f(&v[1]));
    board[key]
        .as_array()
        .map(|all| {
            all.iter()
                .map(|k| Link {
                    net: k["net"].as_str().unwrap_or("").to_string(),
                    refs: k["refs"]
                        .as_array()
                        .map(|a| {
                            a.iter()
                                .filter_map(Value::as_str)
                                .map(String::from)
                                .collect()
                        })
                        .unwrap_or_default(),
                    a: at(&k["a"]),
                    b: at(&k["b"]),
                })
                .collect()
        })
        .unwrap_or_default()
}

/// Where two connections of different nets cross: one of the two has to go to the other side
/// of the board there, through a hole.
fn crossings(links: &[Link]) -> Vec<(f64, f64)> {
    let mut out = vec![];
    for (i, one) in links.iter().enumerate() {
        let (ux, uy) = (one.b.0 - one.a.0, one.b.1 - one.a.1);
        for other in &links[i + 1..] {
            let (vx, vy) = (other.b.0 - other.a.0, other.b.1 - other.a.1);
            let (wx, wy) = (other.a.0 - one.a.0, other.a.1 - one.a.1);
            let turn = ux * vy - uy * vx;
            if one.net == other.net || turn.abs() < 1e-9 {
                continue;
            }
            let (s, t) = ((wx * vy - wy * vx) / turn, (wx * uy - wy * ux) / turn);
            let inside = 1e-6..1.0 - 1e-6;
            if inside.contains(&s) && inside.contains(&t) {
                out.push((one.a.0 + s * ux, one.a.1 + s * uy));
            }
        }
    }
    out
}

#[derive(Clone, Copy, PartialEq)]
enum View {
    Before,
    After,
}

/// The size of a name written inside its part, mm: at most `most`, and nothing under half of
/// that, which would not be read.
fn fitting(name: &str, width: f64, height: f64, most: f64) -> Option<f64> {
    let letters = 0.62 * name.len() as f64; // the width of a letter, for a height of 1
    let size = most.min(0.8 * height).min(width / letters);
    (size > 0.5 * most).then_some(size)
}

/// One board, seen from the top (Y up), bottom-side parts dashed. The part under the mouse is
/// told to `over`, and its connections are lit.
#[component]
fn BoardDrawing(
    board: Value,
    view: View,
    show_nets: bool,
    over: Signal<Option<String>>,
) -> Element {
    let key = if view == View::After {
        "after_rect"
    } else {
        "before_rect"
    };
    let outline: Vec<(f64, f64)> = board["outline"]
        .as_array()
        .map(|a| a.iter().map(|p| (f(&p[0]), f(&p[1]))).collect())
        .unwrap_or_default();
    let (mut x0, mut y0, mut x1, mut y1) = (f64::MAX, f64::MAX, f64::MIN, f64::MIN);
    for &(x, y) in &outline {
        x0 = x0.min(x);
        y0 = y0.min(y);
        x1 = x1.max(x);
        y1 = y1.max(y);
    }
    if outline.is_empty() {
        return rsx! {};
    }
    let pad = 1.0;
    let view_box = format!(
        "{} {} {} {}",
        x0 - pad,
        -y1 - pad,
        x1 - x0 + 2.0 * pad,
        y1 - y0 + 2.0 * pad
    );
    let poly = outline
        .iter()
        .map(|(x, y)| format!("{x},{}", -y))
        .collect::<Vec<_>>()
        .join(" ");
    let parts = board["parts"].as_array().cloned().unwrap_or_default();
    let lines = if show_nets {
        links(&board, view)
    } else {
        vec![]
    };
    let crossed = crossings(&lines);
    let font = ((x1 - x0).min(y1 - y0) / 28.0).clamp(0.25, 2.0);
    rsx! {
        svg { class: "board-drawing", view_box: "{view_box}",
            polygon { points: "{poly}", class: "outline" }
            for h in board["holes"].as_array().cloned().unwrap_or_default().into_iter() {
                circle { cx: "{f(&h[0])}", cy: "{-f(&h[1])}", r: "{f(&h[2])}", class: "hole" }
            }
            for p in parts.into_iter() {
                if let Some(r) = rect(&p[key]) {
                    {
                        let bottom = p["side"] == "bottom";
                        let fixed = p["fixed"].as_bool().unwrap_or(false);
                        let class = match (bottom, fixed) {
                            (true, true) => "part bottom fixed",
                            (true, false) => "part bottom",
                            (false, true) => "part fixed",
                            (false, false) => "part",
                        };
                        let name = p["ref"].as_str().unwrap_or("").to_string();
                        let here = name.clone();
                        let size = fitting(&name, r[2] - r[0], r[3] - r[1], font);
                        rsx! {
                            g { key: "{name}",
                                onmouseenter: move |_| over.set(Some(here.clone())),
                                onmouseleave: move |_| over.set(None),
                                rect {
                                    x: "{r[0]}", y: "{-r[3]}", width: "{r[2] - r[0]}", height: "{r[3] - r[1]}",
                                    class: "{class}",
                                }
                                if let Some(size) = size {
                                    text {
                                        x: "{(r[0] + r[2]) / 2.0}", y: "{-(r[1] + r[3]) / 2.0 + size * 0.35}",
                                        font_size: "{size}", text_anchor: "middle", class: "ref",
                                        "{name}"
                                    }
                                }
                            }
                        }
                    }
                }
            }
            for k in lines.iter() {
                line { x1: "{k.a.0}", y1: "{-k.a.1}", x2: "{k.b.0}", y2: "{-k.b.1}",
                    class: if over.read().as_ref().is_some_and(|o| k.refs.contains(o)) { "ratsnest lit" } else { "ratsnest" },
                }
            }
            for (x, y) in crossed {
                circle { cx: "{x}", cy: "{-y}", r: "{font * 0.18}", class: "crossing" }
            }
        }
    }
}

#[component]
fn BoardPlacement(board: Value) -> Element {
    let mut view = use_signal(|| View::After);
    let mut nets = use_signal(|| true);
    let mut listed = use_signal(|| false);
    let over = use_signal(|| None::<String>);
    let name = board["name"].as_str().unwrap_or("").to_string();
    let before = &board["before"];
    let after = &board["after"];
    let parts = board["parts"].as_array().cloned().unwrap_or_default();
    let moved: Vec<Value> = parts
        .iter()
        .filter(|p| !p["fixed"].as_bool().unwrap_or(false) && p["before"] != p["after"])
        .cloned()
        .collect();
    let fixed = parts
        .iter()
        .filter(|p| p["fixed"].as_bool().unwrap_or(false))
        .count();
    let legal = board["legal"].as_bool().unwrap_or(false);
    let still = moved.is_empty();
    let pointed = over().map(|o| {
        let value = parts.iter().find(|p| p["ref"] == o.as_str());
        let value = value.and_then(|p| p["value"].as_str()).unwrap_or("");
        format!("{o} {value}")
    });
    // One figure for the board as it is, two once something has moved.
    let told = |key: &str, digits: usize| {
        let (old, new) = (f(&before[key]), f(&after[key]));
        if still {
            format!("{new:.digits$}")
        } else {
            format!("{old:.digits$} → {new:.digits$}")
        }
    };
    rsx! {
        section { class: "circuit-board placement-board",
            header {
                h4 { "{name}" }
                span { class: "muted", "{parts.len()} composants, dont {fixed} fixes (pastilles, fixed = true)" }
            }
            div { class: "circuit-cards",
                div { class: "card",
                    span { class: "muted", "Longueur des liaisons" }
                    strong { "{told(\"wire_mm\", 0)} mm" }
                }
                div { class: "card",
                    span { class: "muted", "Croisements de liaisons" }
                    strong { "{told(\"crossings\", 0)}" }
                    span { class: "muted", "chacun oblige une piste à changer de face" }
                }
                div { class: "card",
                    span { class: "muted", "Recouvrements (dégagement compris)" }
                    strong { "{told(\"overlaps\", 0)}" }
                }
                div { class: "card",
                    span { class: "muted", "Hors du contour" }
                    strong { "{told(\"outside\", 0)}" }
                }
                div { class: "card",
                    span { class: "muted", "Placement" }
                    strong { class: if legal { "ok" } else { "warn" }, if legal { "valide" } else { "à reprendre" } }
                }
            }
            if !still {
                if board["better"] == true {
                    p { class: "placement-advice ok", "Cette proposition est meilleure que la disposition du programme." }
                } else {
                    p { class: "placement-advice warn",
                        "Cette proposition est moins bonne que la disposition du programme : gardez celle du programme, ou lancez une recherche plus longue."
                    }
                }
            }
            div { class: "placement-view",
                div { class: "picks",
                    if !still {
                        button { class: if view() == View::Before { "mini active" } else { "mini" }, onclick: move |_| view.set(View::Before), "Avant" }
                        button { class: if view() == View::After { "mini active" } else { "mini" }, onclick: move |_| view.set(View::After), "Après" }
                    }
                    button { class: if nets() { "mini active" } else { "mini" }, onclick: move |_| nets.toggle(), "Liaisons" }
                    if let Some(what) = pointed {
                        span { class: "legend-text", "{what}" }
                    } else {
                        span { class: "muted legend-text", "trait plein : dessus · pointillé : dessous · gris : fixe · points : croisements · la souris sur un composant montre ses liaisons" }
                    }
                }
                BoardDrawing { board: board.clone(), view: view(), show_nets: nets(), over }
            }
            if !still {
                button { class: "link", onclick: move |_| listed.toggle(),
                    if listed() { "Cacher les positions" } else { "Voir les positions des {moved.len()} composants déplacés" }
                }
                if listed() {
                    table { class: "placement-table",
                        thead { tr { th { "Réf." } th { "Avant (x, y, rot.)" } th { "Après" } } }
                        tbody {
                            for p in moved.into_iter() {
                                tr { key: "{p[\"ref\"]}",
                                    td { class: "mono", "{p[\"ref\"].as_str().unwrap_or(\"\")}" }
                                    td { class: "num",
                                        "{f(&p[\"before\"][\"x_mm\"]):.2}, {f(&p[\"before\"][\"y_mm\"]):.2} · {f(&p[\"before\"][\"rotation_deg\"]):.0}°"
                                    }
                                    td { class: "num",
                                        "{f(&p[\"after\"][\"x_mm\"]):.2}, {f(&p[\"after\"][\"y_mm\"]):.2} · {f(&p[\"after\"][\"rotation_deg\"]):.0}°"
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

/// How long to search: the name here, and how many times the usual number of tries.
const EFFORTS: [(&str, f64); 3] = [("courte", 0.3), ("normale", 1.0), ("longue", 3.0)];
/// How much of the present positions a search keeps when it improves them.
const WARM: f64 = 0.1;

#[component]
pub fn Placement() -> Element {
    let state = use_context::<AppState>();
    let mut report = use_signal(|| None::<Value>);
    let mut built_for = use_signal(String::new);
    let mut busy = use_signal(|| false);
    let mut clearance = use_signal(|| "0.25".to_string());
    let mut effort = use_signal(|| 1usize);
    // Whether to forget the present positions; None: only when they are not good.
    let mut afresh = use_signal(|| None::<bool>);
    let source = (state.source)();
    let stale = built_for() != source;

    let mut ask = move |heat: f64, effort: f64| {
        let source = state.source.peek().clone();
        let gap = clearance
            .peek()
            .replace(',', ".")
            .parse::<f64>()
            .unwrap_or(0.25);
        busy.set(effort > 0.0);
        spawn(async move {
            let found = api::place(&source, gap, heat, effort).await;
            if effort == 0.0 && (*busy.peek() || *state.source.peek() != source) {
                return; // a search has started since, or another program is open
            }
            match found {
                Ok(r) => {
                    report.set(Some(r));
                    built_for.set(source);
                }
                Err(e) => {
                    report.set(Some(Value::Null));
                    state.status(Some(e));
                }
            }
            busy.set(false);
        });
    };
    // The board as it is, each time that another program is open.
    use_effect(move || {
        let source = (state.source)();
        if *built_for.peek() != source && !*busy.peek() {
            ask(0.0, 0.0);
        }
    });

    let r = report();
    let boards = r
        .as_ref()
        .and_then(|r| r["boards"].as_array().cloned())
        .unwrap_or_default();
    let good = boards
        .iter()
        .all(|b| b["before"] != Value::Null && b["legal"] == true);
    let fresh = afresh().unwrap_or(!good);
    let proposal = r
        .as_ref()
        .and_then(|r| r["source"].as_str().map(str::to_string))
        .filter(|s| *s != source);
    let messages: Vec<Value> = r
        .as_ref()
        .and_then(|r| r["diagnostics"].as_array().cloned())
        .unwrap_or_default()
        .into_iter()
        .filter(|d| {
            d["severity"] != "info"
                && d["code"]
                    .as_str()
                    .is_some_and(|c| c.contains("PCB") || d["severity"] == "error")
        })
        .collect();
    rsx! {
        div { class: "workbench circuit",
            div { class: "machining-head",
                h3 { "Placement des composants" }
                p { class: "muted",
                    "Chaque trait est une liaison à tracer, chaque point un croisement : une des deux pistes y change de face, par un trou. "
                    "« Placer » cherche des liaisons plus courtes qui se croisent moins, sans que deux composants se touchent ; "
                    "ceux marqués fixed = true ne bougent pas. "
                    "Rien ne change dans le programme tant que vous n'appliquez pas la proposition."
                }
                div { class: "machining-actions",
                    label { class: "muted", "Dégagement " }
                    input { class: "clearance", value: "{clearance}", oninput: move |e| clearance.set(e.value()) }
                    span { class: "muted", "mm" }
                    select { value: if fresh { "afresh" } else { "better" },
                        onchange: move |e| afresh.set(Some(e.value() == "afresh")),
                        option { value: "better", selected: !fresh, "Améliorer la disposition actuelle" }
                        option { value: "afresh", selected: fresh, "Repartir de zéro" }
                    }
                    select { onchange: move |e| effort.set(e.value().parse().unwrap_or(1)),
                        for (k, (name, _)) in EFFORTS.iter().enumerate() {
                            option { key: "{k}", value: "{k}", selected: k == effort(), "Recherche {name}" }
                        }
                    }
                    button { class: "primary", disabled: busy(),
                        onclick: move |_| ask(if fresh { 1.0 } else { WARM }, EFFORTS[effort()].1),
                        if busy() { "Placement…" } else { "Placer les composants" }
                    }
                    if let Some(text) = proposal.clone() {
                        button {
                            disabled: busy() || stale,
                            onclick: move |_| {
                                state.set_source(text.clone());
                                state.status(None);
                            },
                            "Appliquer au programme"
                        }
                    }
                    if busy() {
                        span { class: "muted", "Compter une à deux minutes pour une carte de 180 composants." }
                    }
                }
            }
            if !messages.is_empty() {
                div { class: "machining-error",
                    ul {
                        for d in messages.into_iter() {
                            li { "{d[\"code\"].as_str().unwrap_or(\"\")} : {d[\"message\"].as_str().unwrap_or(\"\")}" }
                        }
                    }
                }
            }
            if r.is_none() {
                p { class: "muted", "Lecture des cartes du programme…" }
            } else if boards.is_empty() && r.as_ref().is_some_and(|r| r["ok"] == true) {
                p { class: "muted", "Le programme ne décrit aucune carte. L'exemple « demo_board » en est une." }
            }
            for b in boards.into_iter() {
                BoardPlacement { key: "{b[\"name\"]}", board: b }
            }
        }
    }
}
