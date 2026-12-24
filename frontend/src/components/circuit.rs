//! Simulation > Électronique: the circuit of each board, simulated by the
//! compiler (ADR-025): node voltages, the current and power of every element,
//! battery life, the transient of the scenario set by `simulate`, and the
//! ngspice cross-check of the operating point.

use dioxus::prelude::*;
use serde_json::{Value, json};

use crate::api;
use crate::components::talking::Talking;
use crate::state::AppState;

/// Save text as a file: `[text, filename]`.
const SAVE_JS: &str = r#"
const [text, name] = await dioxus.recv();
const href = URL.createObjectURL(new Blob([text], {type: 'text/plain'}));
const a = Object.assign(document.createElement('a'), {href, download: name});
document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(href);
"#;

fn save(text: String, name: String) {
    spawn(async move {
        let eval = document::eval(SAVE_JS);
        let _ = eval.send(json!([text, name]));
    });
}

const COLORS: [&str; 8] = [
    "#5b8def", "#4fbf8f", "#f2a541", "#e5677d", "#b48ef0", "#4cc3d9", "#d9c24c", "#9aa3b5",
];

fn f(v: &Value) -> f64 {
    v.as_f64().unwrap_or(0.0)
}

fn num(x: f64, unit: &str) -> String {
    let a = x.abs();
    let digits = if a >= 100.0 {
        0
    } else if a >= 10.0 {
        1
    } else if a >= 1.0 {
        2
    } else {
        3
    };
    format!("{x:.digits$} {unit}")
}

fn time(seconds: f64) -> String {
    if seconds >= 1.0 {
        num(seconds, "s")
    } else if seconds >= 1e-3 {
        num(seconds * 1e3, "ms")
    } else {
        num(seconds * 1e6, "µs")
    }
}

fn hours(h: f64) -> String {
    if h >= 1.0 {
        num(h, "h")
    } else {
        format!("{:.0} min", h * 60.0)
    }
}

/// One chart: the selected series over time, axes in the series' own unit.
#[component]
fn Chart(times: Vec<f64>, series: Vec<(String, Vec<f64>)>, unit: String) -> Element {
    const W: f64 = 640.0;
    const H: f64 = 220.0;
    const L: f64 = 66.0;
    const B: f64 = 26.0;
    let t_end = times.last().copied().unwrap_or(1.0).max(1e-12);
    let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
    for (_, ys) in &series {
        for &y in ys {
            lo = lo.min(y);
            hi = hi.max(y);
        }
    }
    if !lo.is_finite() {
        (lo, hi) = (0.0, 1.0);
    }
    lo = lo.min(0.0);
    if hi - lo < 1e-9 {
        hi = lo + 1.0;
    }
    let pad = (hi - lo) * 0.08;
    let (lo, hi) = (lo - if lo < 0.0 { pad } else { 0.0 }, hi + pad);
    let x = move |t: f64| L + (W - L - 8.0) * t / t_end;
    let y = move |v: f64| 8.0 + (H - B - 8.0) * (1.0 - (v - lo) / (hi - lo));
    let ticks: Vec<f64> = (0..=4).map(|k| lo + (hi - lo) * k as f64 / 4.0).collect();
    let lines: Vec<(String, String, &str)> = series
        .iter()
        .enumerate()
        .map(|(k, (name, ys))| {
            let points = times
                .iter()
                .zip(ys)
                .map(|(&t, &v)| format!("{:.1},{:.1}", x(t), y(v)))
                .collect::<Vec<_>>()
                .join(" ");
            (name.clone(), points, COLORS[k % COLORS.len()])
        })
        .collect();
    rsx! {
        svg { class: "chart", view_box: "0 0 {W} {H}",
            for v in ticks.iter().copied() {
                line { x1: "{L}", x2: "{W - 8.0}", y1: "{y(v):.1}", y2: "{y(v):.1}", class: "grid" }
                text { x: "{L - 6.0}", y: "{y(v) + 4.0:.1}", class: "tick", text_anchor: "end", "{num(v, &unit)}" }
            }
            for k in 0..=4 {
                text {
                    x: "{x(t_end * k as f64 / 4.0):.1}", y: "{H - 8.0}", class: "tick",
                    text_anchor: if k == 0 { "start" } else if k == 4 { "end" } else { "middle" },
                    "{time(t_end * k as f64 / 4.0)}"
                }
            }
            for (name, points, color) in lines {
                polyline { key: "{name}", points: "{points}", stroke: "{color}", fill: "none", stroke_width: "1.6" }
            }
        }
        div { class: "legend",
            for (k, (name, _)) in series.iter().enumerate() {
                span { key: "{name}",
                    i { style: "background: {COLORS[k % COLORS.len()]}" }
                    "{name}"
                }
            }
        }
    }
}

/// The board's report: summary cards, transient curves, voltages, elements.
#[component]
fn Board(board: Value) -> Element {
    let name = board["name"].as_str().unwrap_or("").to_string();
    let mut picked = use_signal(Vec::<String>::new);
    let mut picked_currents = use_signal(Vec::<String>::new);
    if board["simulated"].as_bool() != Some(true) {
        return rsx! {
            section { class: "circuit-board",
                h4 { "{name}" }
                p { class: "muted",
                    "Pas de modèle électrique : donnez un « model » aux composants (pcb.circuit) "
                    "ou un « circuit » à la carte."
                }
            }
        };
    }
    let dc = &board["dc"];
    let empty = serde_json::Map::new();
    let voltages = dc["voltages_V"].as_object().unwrap_or(&empty).clone();
    let ground = board["ground"].as_str().unwrap_or("GND").to_string();
    let sources = dc["sources"].as_array().cloned().unwrap_or_default();
    let mut elements = dc["elements"].as_array().cloned().unwrap_or_default();
    elements.sort_by(|a, b| f(&b["power_mW"]).abs().total_cmp(&f(&a["power_mW"]).abs()));
    let floating: Vec<String> = board["floating"]
        .as_array()
        .map(|a| {
            a.iter()
                .filter_map(|n| n.as_str().map(str::to_string))
                .collect()
        })
        .unwrap_or_default();
    let ngspice = &board["ngspice"];
    let spice = board["spice"].as_str().unwrap_or("").to_string();
    let transient = &board["transient"];
    let times: Vec<f64> = transient["times_s"]
        .as_array()
        .map(|a| a.iter().map(f).collect())
        .unwrap_or_default();
    let tv = transient["voltages_V"]
        .as_object()
        .cloned()
        .unwrap_or_default();
    let ti = transient["currents_mA"]
        .as_object()
        .cloned()
        .unwrap_or_default();
    // By default, the nets that move the most over the run.
    let mut moving: Vec<(f64, String)> = tv
        .iter()
        .map(|(k, ys)| {
            let ys = ys.as_array().map(Vec::as_slice).unwrap_or_default();
            let lo = ys.iter().map(f).fold(f64::INFINITY, f64::min);
            let hi = ys.iter().map(f).fold(f64::NEG_INFINITY, f64::max);
            (hi - lo, k.clone())
        })
        .filter(|(swing, _)| *swing > 1e-3)
        .collect();
    moving.sort_by(|a, b| b.0.total_cmp(&a.0));
    let moving: Vec<String> = moving.into_iter().take(4).map(|(_, k)| k).collect();
    let shown: Vec<String> = if picked().is_empty() {
        moving
    } else {
        picked()
    };
    let shown_currents: Vec<String> = if picked_currents().is_empty() {
        ti.keys()
            .filter(|k| k.contains("~cell") || k.contains(".L("))
            .take(3)
            .cloned()
            .collect()
    } else {
        picked_currents()
    };
    let series =
        |data: &serde_json::Map<String, Value>, keys: &[String]| -> Vec<(String, Vec<f64>)> {
            keys.iter()
                .filter_map(|k| {
                    data.get(k)
                        .and_then(Value::as_array)
                        .map(|ys| (k.clone(), ys.iter().map(f).collect()))
                })
                .collect()
        };
    let v_series = series(&tv, &shown);
    let i_series = series(&ti, &shown_currents);
    let dissipated = f(&dc["dissipated_mW"]);
    let file = format!("{name}.cir");
    rsx! {
        section { class: "circuit-board",
            header {
                h4 { "{name}" }
                span { class: "muted", "{board[\"elements\"]} éléments · masse {ground}" }
                span { class: "spacer" }
                button { onclick: move |_| save(spice.clone(), file.clone()), "Netlist SPICE (.cir)" }
            }
            div { class: "circuit-cards",
                for s in sources.iter().filter(|s| f(&s["power_mW"]) > 0.0 || s["capacity_mAh"].as_f64().is_some()) {
                    div { class: "card", key: "{s[\"name\"]}",
                        span { class: "muted",
                            if s["capacity_mAh"].as_f64().is_some() { "Batterie · " } else { "Source · " }
                            "{s[\"name\"].as_str().unwrap_or(\"\")}"
                        }
                        strong { "{num(f(&s[\"voltage_V\"]), \"V\")} · {num(f(&s[\"current_mA\"]), \"mA\")}" }
                        if let Some(mean) = s["mean_current_mA"].as_f64() {
                            span { "moyenne sur le scénario : {num(mean, \"mA\")}" }
                        }
                        if let Some(h) = s["run_time_h"].as_f64() {
                            span { class: "big", "autonomie {hours(h)}" }
                            span { class: "muted", "{num(f(&s[\"capacity_mAh\"]), \"mAh\")}" }
                        }
                    }
                }
                div { class: "card",
                    span { class: "muted", "Puissance dissipée (repos)" }
                    strong { "{num(dissipated, \"mW\")}" }
                }
                div { class: "card",
                    span { class: "muted", "Contrôle ngspice" }
                    if ngspice["available"].as_bool() == Some(true) {
                        strong { class: if ngspice["agrees"] == false { "warn" } else { "ok" },
                            "écart max {num(f(&ngspice[\"max_difference_mV\"]), \"mV\")}"
                        }
                    } else {
                        span { "ngspice absent : netlist seule" }
                    }
                }
            }
            if !floating.is_empty() {
                Floating { names: floating }
            }
            if !times.is_empty() {
                div { class: "circuit-plots",
                    div { class: "plot",
                        h5 { "Tensions · transitoire {time(f(&transient[\"stop_s\"]))}, pas {time(f(&transient[\"step_s\"]))}" }
                        Chart { times: times.clone(), series: v_series, unit: "V".to_string() }
                        div { class: "picks",
                            for k in tv.keys().cloned() {
                                {
                                    let on = shown.contains(&k);
                                    let key = k.clone();
                                    let current = shown.clone();
                                    rsx! {
                                        button {
                                            key: "{k}", class: if on { "mini active" } else { "mini" },
                                            onclick: move |_| {
                                                let mut next = current.clone();
                                                if let Some(p) = next.iter().position(|n| *n == key) { next.remove(p); } else { next.push(key.clone()); }
                                                picked.set(next);
                                            },
                                            "{k}"
                                        }
                                    }
                                }
                            }
                        }
                    }
                    div { class: "plot",
                        h5 { "Courants des sources et des bobines" }
                        Chart { times: times.clone(), series: i_series, unit: "mA".to_string() }
                        div { class: "picks",
                            for k in ti.keys().cloned() {
                                {
                                    let on = shown_currents.contains(&k);
                                    let key = k.clone();
                                    let current = shown_currents.clone();
                                    rsx! {
                                        button {
                                            key: "{k}", class: if on { "mini active" } else { "mini" },
                                            onclick: move |_| {
                                                let mut next = current.clone();
                                                if let Some(p) = next.iter().position(|n| *n == key) { next.remove(p); } else { next.push(key.clone()); }
                                                picked_currents.set(next);
                                            },
                                            "{k}"
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            div { class: "circuit-tables",
                table {
                    thead { tr { th { "Net" } th { "Tension (repos)" } } }
                    tbody {
                        for (net, v) in voltages.iter() {
                            tr { key: "{net}",
                                td { class: "mono", "{net}" }
                                td { class: "num", "{num(f(v), \"V\")}" }
                            }
                        }
                    }
                }
                table {
                    thead { tr { th { "Élément" } th { "Courant" } th { "Puissance" } } }
                    tbody {
                        for e in elements.iter() {
                            tr { key: "{e[\"name\"]}",
                                td { class: "mono", "{e[\"name\"].as_str().unwrap_or(\"\")}" }
                                td { class: "num", "{num(f(&e[\"current_mA\"]), \"mA\")}" }
                                td { class: "num", "{num(f(&e[\"power_mW\"]), \"mW\")}" }
                            }
                        }
                    }
                }
            }
        }
    }
}

#[component]
pub fn CircuitSimulation() -> Element {
    let state = use_context::<AppState>();
    let mut report = use_signal(|| None::<Value>);
    let mut built_for = use_signal(String::new);
    let mut busy = use_signal(|| false);
    let source = (state.source)();
    let stale = built_for() != source;

    let mut run = move || {
        let source = state.source.peek().clone();
        busy.set(true);
        spawn(async move {
            match api::circuit(&source).await {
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
    use_hook(run);

    let r = report();
    let boards = r
        .as_ref()
        .and_then(|r| r["boards"].as_array().cloned())
        .unwrap_or_default();
    let errors: Vec<Value> = r
        .as_ref()
        .and_then(|r| r["diagnostics"].as_array().cloned())
        .unwrap_or_default()
        .into_iter()
        .filter(|d| d["severity"] == "error")
        .collect();
    rsx! {
        div { class: "workbench circuit",
            div { class: "machining-head",
                h3 { "Simulation électronique" }
                p { class: "muted",
                    "Le circuit de chaque carte, simulé depuis le programme : tensions de repos, courants, "
                    "autonomie de la batterie et transitoire du scénario « simulate ». "
                    "Le point de repos est recalculé par ngspice pour contrôle."
                }
                div { class: "machining-actions",
                    button { class: "primary", disabled: busy(), onclick: move |_| run(),
                        if busy() { "Simulation…" } else { "Simuler" }
                    }
                    if stale && !busy() && r.is_some() {
                        span { class: "muted", "Le programme a changé depuis la simulation." }
                    }
                }
            }
            if !errors.is_empty() {
                div { class: "machining-error",
                    ul {
                        for d in errors.into_iter() {
                            li { "{d[\"code\"].as_str().unwrap_or(\"\")} : {d[\"message\"].as_str().unwrap_or(\"\")}" }
                        }
                    }
                }
            }
            if r.is_some() && boards.is_empty() {
                p { class: "muted", "Aucune carte dans le programme." }
            }
            if !boards.is_empty() {
                Talking {}
            }
            for b in boards.into_iter() {
                Board { key: "{b[\"name\"]}", board: b }
            }
        }
    }
}

/// The nets that a single element of the circuit is on. A few are a wire that was forgotten; many
/// are the pins of chips that have no electrical model, and the list is only noise.
#[component]
fn Floating(names: Vec<String>) -> Element {
    let mut open = use_signal(|| false);
    if names.len() <= 8 {
        return rsx! {
            p { class: "circuit-warning",
                "Nœuds en l'air (un seul élément y est relié) : {names.join(\", \")}"
            }
        };
    }
    rsx! {
        p { class: "muted",
            "{names.len()} liaisons ne touchent qu'un seul élément simulé : ce sont surtout des broches de puces, dont le modèle ne calcule que l'alimentation. "
            button { class: "link", onclick: move |_| open.toggle(), if open() { "Les cacher" } else { "Les voir" } }
        }
        if open() {
            p { class: "muted mono", "{names.join(\", \")}" }
        }
    }
}
