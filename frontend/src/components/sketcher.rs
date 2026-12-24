//! 2D sketcher in the manner of FreeCAD's Sketcher, solved by SolveSpace.
//!
//! Drawing creates points and edges; constraints are DSL predicates such as
//! `horizontal(l1)` or `length(l1) == 20mm`. Each change writes the `sketch`
//! block into the program and the server solves it: what you see is always
//! what the compiler will build.

use dioxus::prelude::*;

use crate::api::{self, Diagnostic, SketchConstraint, SketchEdge, SketchModel, SketchPoint};
use crate::state::{AppState, Selection};

const W: f64 = 700.0;
const H: f64 = 460.0;
const PICK_PX: f64 = 9.0;

#[derive(Clone, Copy, PartialEq, Debug)]
enum Tool {
    Select,
    Point,
    Line,
    Arc,
}

#[derive(Clone, PartialEq, Debug)]
enum Sel {
    Point(String),
    Edge(String),
}

#[derive(Clone, Copy, PartialEq, Debug)]
struct View {
    scale: f64, // px per mm
    ox: f64,    // screen position of the sketch origin
    oy: f64,
}

impl View {
    fn to_screen(self, x: f64, y: f64) -> (f64, f64) {
        (self.ox + x * self.scale, self.oy - y * self.scale)
    }
    fn to_sketch(self, sx: f64, sy: f64) -> (f64, f64) {
        ((sx - self.ox) / self.scale, (self.oy - sy) / self.scale)
    }
}

#[derive(Clone, PartialEq, Default)]
struct Solve {
    ok: bool,
    dof: Option<i64>,
    closed: bool,
    diagnostics: Vec<Diagnostic>,
}

fn fresh(prefix: &str, taken: impl Iterator<Item = String>) -> String {
    let taken: Vec<String> = taken.collect();
    (1..)
        .map(|i| format!("{prefix}{i}"))
        .find(|n| !taken.contains(n))
        .unwrap_or_default()
}

fn mentions(text: &str, name: &str) -> bool {
    text.split(|c: char| !(c.is_alphanumeric() || c == '_'))
        .any(|t| t == name)
}

fn point(m: &SketchModel, name: &str) -> Option<(f64, f64)> {
    m.points.iter().find(|p| p.name == name).map(|p| (p.x, p.y))
}

fn dist(a: (f64, f64), b: (f64, f64)) -> f64 {
    ((a.0 - b.0).powi(2) + (a.1 - b.1).powi(2)).sqrt()
}

fn fmt_mm(v: f64) -> String {
    let s = format!("{:.3}", v);
    let s = s.trim_end_matches('0').trim_end_matches('.');
    format!("{}mm", if s == "-0" { "0" } else { s })
}

/// Distance in pixels from a screen point to a segment.
fn seg_dist(p: (f64, f64), a: (f64, f64), b: (f64, f64)) -> f64 {
    let (dx, dy) = (b.0 - a.0, b.1 - a.1);
    let len2 = dx * dx + dy * dy;
    let t = if len2 == 0.0 {
        0.0
    } else {
        (((p.0 - a.0) * dx + (p.1 - a.1) * dy) / len2).clamp(0.0, 1.0)
    };
    dist(p, (a.0 + t * dx, a.1 + t * dy))
}

fn arc_path(v: View, c: (f64, f64), s: (f64, f64), e: (f64, f64)) -> String {
    let r = dist(c, s);
    let a0 = (s.1 - c.1).atan2(s.0 - c.0);
    let mut a1 = (e.1 - c.1).atan2(e.0 - c.0);
    if a1 <= a0 {
        a1 += std::f64::consts::TAU;
    }
    let large = if a1 - a0 > std::f64::consts::PI { 1 } else { 0 };
    let end = (c.0 + r * a1.cos(), c.1 + r * a1.sin());
    let (sx, sy) = v.to_screen(s.0, s.1);
    let (ex, ey) = v.to_screen(end.0, end.1);
    let rp = r * v.scale;
    // Counter-clockwise in sketch coordinates is sweep 0 once Y points down.
    format!("M {sx} {sy} A {rp} {rp} 0 {large} 0 {ex} {ey}")
}

/// The view that frames every point of the model.
fn fit(m: &SketchModel) -> Option<View> {
    if m.points.is_empty() {
        return None;
    }
    let (minx, maxx) = m
        .points
        .iter()
        .fold((f64::MAX, f64::MIN), |(a, b), p| (a.min(p.x), b.max(p.x)));
    let (miny, maxy) = m
        .points
        .iter()
        .fold((f64::MAX, f64::MIN), |(a, b), p| (a.min(p.y), b.max(p.y)));
    let scale = ((W - 120.0) / (maxx - minx).max(1.0))
        .min((H - 120.0) / (maxy - miny).max(1.0))
        .clamp(0.5, 80.0);
    Some(View {
        scale,
        ox: W / 2.0 - (minx + maxx) / 2.0 * scale,
        oy: H / 2.0 + (miny + maxy) / 2.0 * scale,
    })
}

#[component]
pub fn Sketcher(name: String) -> Element {
    let mut state = use_context::<AppState>();
    let mut model = use_signal(SketchModel::default);
    let mut tool = use_signal(|| Tool::Line);
    let mut selection = use_signal(Vec::<Sel>::new);
    let mut pending = use_signal(Vec::<String>::new); // clicked points of the edge in progress
    let mut dragging = use_signal(|| None::<String>);
    let mut view = use_signal(|| View {
        scale: 8.0,
        ox: 120.0,
        oy: 420.0,
    });
    let mut solve = use_signal(Solve::default);
    let mut value = use_signal(String::new);
    let mut cursor = use_signal(|| (0.0f64, 0.0f64));

    // Write the model into the program and let SolveSpace settle it.
    let apply = move || {
        let m = model.peek().clone();
        if m.name.is_empty() {
            return;
        }
        let source = state.source.peek().clone();
        spawn(async move {
            match api::sketch_apply(&source, &m).await {
                Ok(r) => {
                    if let Some(s) = r.source.clone() {
                        state.set_source(s);
                    }
                    model.set(r.model);
                    solve.set(Solve {
                        ok: r.ok,
                        dof: r.dof,
                        closed: r.closed,
                        diagnostics: r.diagnostics,
                    });
                    state.status.set(None);
                }
                Err(e) => state.status.set(Some(e)),
            }
        });
    };

    let open = move |name: String| {
        let source = state.source.peek().clone();
        spawn(async move {
            match api::sketch_extract(&source, &name).await {
                Ok(r) => {
                    if let Some(v) = fit(&r.model) {
                        view.set(v);
                    }
                    model.set(r.model);
                    solve.set(Solve {
                        ok: r.ok,
                        dof: r.dof,
                        closed: r.closed,
                        diagnostics: r.diagnostics,
                    });
                    selection.set(Vec::new());
                    pending.set(Vec::new());
                }
                Err(e) => state.status.set(Some(e)),
            }
        });
    };

    // Open the sketch selected in the tree. A name the program does not have
    // yet starts an empty sketch, written into the program at the first point.
    use_effect(use_reactive((&name,), move |(name,)| {
        let known = state
            .check
            .peek()
            .summary
            .as_ref()
            .is_some_and(|s| s.sketches.contains(&name));
        if known {
            open(name);
        } else {
            model.set(SketchModel {
                name,
                ..Default::default()
            });
            solve.set(Solve::default());
            selection.set(Vec::new());
            pending.set(Vec::new());
        }
    }));

    // ---- picking ---------------------------------------------------------------
    let pick_point = move |sx: f64, sy: f64| -> Option<String> {
        let v = *view.peek();
        model
            .peek()
            .points
            .iter()
            .map(|p| (p.name.clone(), dist((sx, sy), v.to_screen(p.x, p.y))))
            .filter(|(_, d)| *d <= PICK_PX)
            .min_by(|a, b| a.1.total_cmp(&b.1))
            .map(|(n, _)| n)
    };
    let pick_edge = move |sx: f64, sy: f64| -> Option<String> {
        let v = *view.peek();
        let m = model.peek();
        m.edges
            .iter()
            .filter_map(|e| {
                let pts: Vec<(f64, f64)> = e.points.iter().filter_map(|n| point(&m, n)).collect();
                let d = match (e.kind.as_str(), pts.as_slice()) {
                    ("line", [a, b]) => {
                        seg_dist((sx, sy), v.to_screen(a.0, a.1), v.to_screen(b.0, b.1))
                    }
                    ("arc", [c, s, _]) => {
                        let (cx, cy) = v.to_screen(c.0, c.1);
                        (dist((sx, sy), (cx, cy)) - dist(*c, *s) * v.scale).abs()
                    }
                    _ => f64::INFINITY,
                };
                (d <= PICK_PX).then(|| (e.name.clone(), d))
            })
            .min_by(|a, b| a.1.total_cmp(&b.1))
            .map(|(n, _)| n)
    };
    // An existing point under the cursor, or a new one on the 0.5 mm grid.
    let mut point_at = move |sx: f64, sy: f64| -> String {
        if let Some(n) = pick_point(sx, sy) {
            return n;
        }
        let (x, y) = view.peek().to_sketch(sx, sy);
        let snap = |v: f64| (v * 2.0).round() / 2.0;
        let mut m = model.write();
        let name = fresh("p", m.points.iter().map(|p| p.name.clone()));
        m.points.push(SketchPoint {
            name: name.clone(),
            x: snap(x),
            y: snap(y),
        });
        name
    };

    let on_down = move |e: MouseEvent| {
        let c = e.element_coordinates();
        let (sx, sy) = (c.x, c.y);
        if model.peek().name.is_empty() {
            return;
        }
        match *tool.peek() {
            Tool::Select => {
                let hit = pick_point(sx, sy)
                    .map(Sel::Point)
                    .or_else(|| pick_edge(sx, sy).map(Sel::Edge));
                let shift = e.modifiers().shift();
                let mut sel = selection.write();
                match hit {
                    Some(h) => {
                        if let Sel::Point(n) = &h {
                            dragging.set(Some(n.clone()));
                        }
                        if sel.contains(&h) {
                            sel.retain(|s| *s != h);
                        } else {
                            if !shift && sel.len() >= 2 {
                                sel.clear();
                            }
                            sel.push(h);
                        }
                    }
                    None => sel.clear(),
                }
            }
            Tool::Point => {
                point_at(sx, sy);
                apply();
            }
            Tool::Line => {
                let p = point_at(sx, sy);
                let start = pending.peek().first().cloned();
                match start {
                    Some(a) if a != p => {
                        let mut m = model.write();
                        let name = fresh("l", m.edges.iter().map(|e| e.name.clone()));
                        m.edges.push(SketchEdge {
                            name,
                            kind: "line".into(),
                            points: vec![a, p.clone()],
                        });
                        drop(m);
                        pending.set(vec![p]); // keep drawing a polyline
                        apply();
                    }
                    _ => pending.set(vec![p]),
                }
            }
            Tool::Arc => {
                let p = point_at(sx, sy);
                let mut clicks = pending.peek().clone();
                clicks.push(p);
                if clicks.len() == 3 {
                    let mut m = model.write();
                    let name = fresh("a", m.edges.iter().map(|e| e.name.clone()));
                    m.edges.push(SketchEdge {
                        name,
                        kind: "arc".into(),
                        points: clicks,
                    });
                    drop(m);
                    pending.set(Vec::new());
                    apply();
                } else {
                    pending.set(clicks);
                }
            }
        }
    };

    let on_move = move |e: MouseEvent| {
        let c = e.element_coordinates();
        let (x, y) = view.peek().to_sketch(c.x, c.y);
        cursor.set((x, y));
        if let Some(name) = dragging.peek().clone() {
            let mut m = model.write();
            if let Some(p) = m.points.iter_mut().find(|p| p.name == name) {
                p.x = (x * 10.0).round() / 10.0;
                p.y = (y * 10.0).round() / 10.0;
            }
        }
    };

    let on_up = move |_| {
        if dragging.peek().is_some() {
            dragging.set(None);
            apply();
        }
    };

    let on_wheel = move |e: WheelEvent| {
        let factor = if e.delta().strip_units().y < 0.0 {
            1.15
        } else {
            1.0 / 1.15
        };
        let mut v = view.write();
        v.scale = (v.scale * factor).clamp(0.5, 80.0);
    };

    // ---- constraints -------------------------------------------------------------
    let mut add = move |text: String| {
        model
            .write()
            .constraints
            .push(SketchConstraint { text, label: None });
        selection.set(Vec::new());
        apply();
    };
    let typed = move |fallback: f64| -> String {
        let v = value.peek().trim().to_string();
        if v.is_empty() {
            fmt_mm(fallback)
        } else if v.chars().last().is_some_and(|c| c.is_ascii_digit()) {
            format!("{v}mm")
        } else {
            v
        }
    };

    let sel = selection.read().clone();
    let m = model.read().clone();
    let edge_kind = |n: &str| {
        m.edges
            .iter()
            .find(|e| e.name == n)
            .map(|e| e.kind.clone())
            .unwrap_or_default()
    };
    let (points_sel, lines_sel, arcs_sel): (Vec<String>, Vec<String>, Vec<String>) = {
        let mut p = vec![];
        let mut l = vec![];
        let mut a = vec![];
        for s in &sel {
            match s {
                Sel::Point(n) => p.push(n.clone()),
                Sel::Edge(n) if edge_kind(n) == "line" => l.push(n.clone()),
                Sel::Edge(n) => a.push(n.clone()),
            }
        }
        (p, l, a)
    };
    let edge_len = |n: &str| -> f64 {
        m.edges
            .iter()
            .find(|e| e.name == n)
            .and_then(|e| Some(dist(point(&m, &e.points[0])?, point(&m, e.points.get(1)?)?)))
            .unwrap_or(10.0)
    };
    let arc_radius = |n: &str| -> f64 {
        m.edges
            .iter()
            .find(|e| e.name == n)
            .and_then(|e| Some(dist(point(&m, &e.points[0])?, point(&m, e.points.get(1)?)?)))
            .unwrap_or(10.0)
    };

    let mut actions: Vec<(String, String)> = Vec::new(); // (label, constraint text)
    match (
        points_sel.as_slice(),
        lines_sel.as_slice(),
        arcs_sel.as_slice(),
    ) {
        ([], [l], []) => {
            actions.push(("Horizontale".into(), format!("horizontal({l})")));
            actions.push(("Verticale".into(), format!("vertical({l})")));
            actions.push((
                "Longueur".into(),
                format!("length({l}) == {}", typed(edge_len(l))),
            ));
        }
        ([], [a, b], []) => {
            actions.push(("Parallèles".into(), format!("parallel({a}, {b})")));
            actions.push((
                "Perpendiculaires".into(),
                format!("perpendicular({a}, {b})"),
            ));
            actions.push(("Égales".into(), format!("equal({a}, {b})")));
        }
        ([], [], [a]) => {
            actions.push((
                "Rayon".into(),
                format!("radius({a}) == {}", typed(arc_radius(a))),
            ));
        }
        ([], [l], [a]) => actions.push(("Tangentes".into(), format!("tangent({l}, {a})"))),
        ([], [], [a, b]) => {
            actions.push(("Tangents".into(), format!("tangent({a}, {b})")));
            actions.push(("Rayons égaux".into(), format!("equal({a}, {b})")));
        }
        ([p], [], []) => {
            let (x, y) = point(&m, p).unwrap_or_default();
            actions.push(("Fixer x".into(), format!("{p}.x == {}", typed(x))));
            actions.push(("Fixer y".into(), format!("{p}.y == {}", typed(y))));
        }
        ([p, q], [], []) => {
            let d = point(&m, p)
                .zip(point(&m, q))
                .map(|(a, b)| dist(a, b))
                .unwrap_or(10.0);
            actions.push((
                "Distance".into(),
                format!("distance({p}, {q}) == {}", typed(d)),
            ));
            actions.push(("Même x".into(), format!("{p}.x == {q}.x")));
        }
        ([p], [e], []) | ([p], [], [e]) => {
            actions.push(("Sur l'arête".into(), format!("on({p}, {e})")))
        }
        _ => {}
    }

    // A part made from the closed profile, appended to the program.
    let make_part = move |how: &str| {
        let name = model.peek().name.clone();
        let arg = if how == "extrude" {
            typed(5.0)
        } else {
            "360deg".to_string()
        };
        let snippet = format!(
            "part {name}_piece {{\n    material = PLA\n    geometry = {how}({name}, {arg})\n}}"
        );
        let source = state.source.peek().clone();
        spawn(async move {
            match api::insert(&source, &snippet, None).await {
                Ok(edited) => {
                    state.set_source(edited.source);
                    state.select(Selection::Part(format!("{name}_piece")));
                }
                Err(e) => state.status.set(Some(e)),
            }
        });
    };

    let delete_selection = move |_| {
        let sel = selection.peek().clone();
        let mut m = model.write();
        let mut gone: Vec<String> = Vec::new();
        for s in &sel {
            if let Sel::Point(n) = s {
                gone.push(n.clone());
            }
        }
        let mut edges_gone: Vec<String> = m
            .edges
            .iter()
            .filter(|e| e.points.iter().any(|p| gone.contains(p)))
            .map(|e| e.name.clone())
            .collect();
        edges_gone.extend(sel.iter().filter_map(|s| {
            if let Sel::Edge(n) = s {
                Some(n.clone())
            } else {
                None
            }
        }));
        m.points.retain(|p| !gone.contains(&p.name));
        m.edges.retain(|e| !edges_gone.contains(&e.name));
        let names: Vec<String> = gone.iter().chain(edges_gone.iter()).cloned().collect();
        m.constraints
            .retain(|c| !names.iter().any(|n| mentions(&c.text, n)));
        drop(m);
        selection.set(Vec::new());
        apply();
    };

    // ---- drawing ---------------------------------------------------------------
    let v = view();
    let grid_step = if v.scale >= 4.0 { 10.0 } else { 50.0 };
    let (x0, y1) = v.to_sketch(0.0, 0.0);
    let (x1, y0) = v.to_sketch(W, H);
    let gx: Vec<f64> = {
        let start = (x0 / grid_step).floor() as i64;
        let end = (x1 / grid_step).ceil() as i64;
        (start..=end).map(|i| i as f64 * grid_step).collect()
    };
    let gy: Vec<f64> = {
        let start = (y0 / grid_step).floor() as i64;
        let end = (y1 / grid_step).ceil() as i64;
        (start..=end).map(|i| i as f64 * grid_step).collect()
    };
    let is_sel = |s: Sel| sel.contains(&s);
    let s = solve();
    let (cx, cy) = cursor();

    rsx! {
        div { class: "sketcher",
            div { class: "sketch-bar",
                span { class: "sketch-title", "✎ {m.name}" }
                div { class: "spacer" }
                for (t, label) in [(Tool::Select, "↖ Sélection"), (Tool::Point, "• Point"), (Tool::Line, "／ Ligne"), (Tool::Arc, "◜ Arc")] {
                    button {
                        class: if tool() == t { "tool active" } else { "tool" },
                        onclick: move |_| { tool.set(t); pending.set(Vec::new()); },
                        "{label}"
                    }
                }
                button { onclick: move |_| apply(), "Résoudre" }
                if let Some(d) = s.dof {
                    span { class: if d == 0 { "badge ok" } else { "badge warn" },
                        if d == 0 { "contrainte complète" } else { "{d} DDL" }
                    }
                }
                if !m.name.is_empty() {
                    span { class: if s.closed { "badge ok" } else { "badge" },
                        if s.closed { "profil fermé" } else { "profil ouvert" }
                    }
                }
            }
            div { class: "sketch-main",
                svg {
                    class: "sketch-canvas",
                    width: "{W}",
                    height: "{H}",
                    view_box: "0 0 {W} {H}",
                    onmousedown: on_down,
                    onmousemove: on_move,
                    onmouseup: on_up,
                    onwheel: on_wheel,
                    for x in gx.iter() {
                        line { key: "gx{x}", class: if *x == 0.0 { "axis" } else { "grid" },
                            x1: "{v.to_screen(*x, 0.0).0}", y1: "0", x2: "{v.to_screen(*x, 0.0).0}", y2: "{H}" }
                    }
                    for y in gy.iter() {
                        line { key: "gy{y}", class: if *y == 0.0 { "axis" } else { "grid" },
                            x1: "0", y1: "{v.to_screen(0.0, *y).1}", x2: "{W}", y2: "{v.to_screen(0.0, *y).1}" }
                    }
                    for e in m.edges.iter() {
                        {
                            let pts: Vec<(f64, f64)> = e.points.iter().filter_map(|n| point(&m, n)).collect();
                            let class = if is_sel(Sel::Edge(e.name.clone())) { "edge selected" } else { "edge" };
                            match (e.kind.as_str(), pts.as_slice()) {
                                ("line", [a, b]) => {
                                    let (ax, ay) = v.to_screen(a.0, a.1);
                                    let (bx, by) = v.to_screen(b.0, b.1);
                                    rsx! {
                                        line { key: "{e.name}", class: "{class}", x1: "{ax}", y1: "{ay}", x2: "{bx}", y2: "{by}" }
                                        text { class: "label", x: "{(ax + bx) / 2.0 + 4.0}", y: "{(ay + by) / 2.0 - 4.0}", "{e.name}" }
                                    }
                                }
                                ("arc", [c, st, en]) => {
                                    let (lx, ly) = v.to_screen(c.0, c.1);
                                    rsx! {
                                        path { key: "{e.name}", class: "{class}", d: "{arc_path(v, *c, *st, *en)}" }
                                        text { class: "label", x: "{lx + 4.0}", y: "{ly + 12.0}", "{e.name}" }
                                    }
                                }
                                _ => rsx! {},
                            }
                        }
                    }
                    for p in m.points.iter() {
                        {
                            let (px, py) = v.to_screen(p.x, p.y);
                            let class = if is_sel(Sel::Point(p.name.clone())) { "pt selected" }
                                else if pending.read().contains(&p.name) { "pt pending" } else { "pt" };
                            rsx! {
                                circle { key: "{p.name}", class: "{class}", cx: "{px}", cy: "{py}", r: "4.5" }
                                text { class: "label pt-label", x: "{px + 6.0}", y: "{py - 6.0}", "{p.name}" }
                            }
                        }
                    }
                    if m.name.is_empty() {
                        text { class: "hint", x: "24", y: "40", "Ouvrez une esquisse du programme ou créez-en une nouvelle." }
                    }
                    text { class: "coords", x: "{W - 150.0}", y: "{H - 12.0}", "x {cx:.1}  y {cy:.1} mm" }
                }
                aside { class: "sketch-side",
                    h4 { "Contraindre" }
                    if actions.is_empty() {
                        p { class: "muted",
                            "Sélectionnez une ou deux entités (outil Sélection, Maj pour ajouter)."
                        }
                    }
                    input {
                        class: "value",
                        placeholder: "valeur (ex. 20 ou knob_radius)",
                        value: "{value}",
                        oninput: move |e| value.set(e.value()),
                    }
                    div { class: "actions",
                        for (label, text) in actions {
                            button { key: "{label}", title: "{text}", onclick: move |_| add(text.clone()), "{label}" }
                        }
                        if !sel.is_empty() {
                            button { class: "danger", onclick: delete_selection, "Supprimer la sélection" }
                        }
                    }
                    h4 { "Contraintes ({m.constraints.len()})" }
                    ul { class: "constraints",
                        for (i, c) in m.constraints.iter().enumerate() {
                            li { key: "{i}-{c.text}",
                                code { "{c.text}" }
                                button {
                                    class: "mini danger",
                                    onclick: move |_| {
                                        model.write().constraints.remove(i);
                                        apply();
                                    },
                                    "✕"
                                }
                            }
                        }
                    }
                    for (i, d) in s.diagnostics.iter().enumerate() {
                        div { key: "{i}", class: "diag {d.severity}", span { class: "code", "{d.code}" } " {d.message}" }
                    }
                    if s.closed {
                        h4 { "Créer une pièce" }
                        div { class: "actions",
                            button {
                                title: "extrude(esquisse, hauteur) : la valeur saisie donne la hauteur (5 mm par défaut)",
                                onclick: move |_| make_part("extrude"),
                                "Extruder"
                            }
                            button {
                                title: "revolve(esquisse, 360deg) : x devient le rayon, y la hauteur",
                                onclick: move |_| make_part("revolve"),
                                "Révolution"
                            }
                        }
                    }
                    div { class: "zoom",
                        button { onclick: move |_| view.write().scale *= 1.25, "＋" }
                        button { onclick: move |_| view.write().scale /= 1.25, "－" }
                        button {
                            onclick: move |_| {
                                if let Some(v) = fit(&model.peek()) {
                                    view.set(v);
                                }
                            },
                            "Cadrer"
                        }
                    }
                }
            }
        }
    }
}
