//! Scan: bring a real object into the studio. A 3D scan (a file from the
//! scanner's software, or from its export folder) is repaired into a closed
//! solid, set upright, and given its constraints by pointing on it: mounting
//! holes, the mount point, the zones to keep clear. It then becomes an object
//! of the library, ready to be placed on a robot (ADR-030).

use dioxus::prelude::*;
use serde_json::{Value, json};

use crate::api;
use crate::components::viewer::call_viewer;
use crate::state::{AppState, Mode, ScanDraft, ScanHole, ScanTool, ScanZone, Selection};

const VIEWER_JS: Asset = asset!("/assets/viewer.js");

/// Pick a scan file and send it to the API; send back the preview (or an error).
const UPLOAD_JS: &str = r#"
const input = Object.assign(document.createElement('input'), {type: 'file', accept: '.stl,.obj,.ply'});
input.onchange = async () => {
  const file = input.files && input.files[0];
  if (!file) { dioxus.send(JSON.stringify({cancel: true})); return; }
  try {
    const res = await fetch('/api/scan/upload?name=' + encodeURIComponent(file.name), {method: 'POST', body: file, headers: {...(localStorage.getItem('ptahcad-token') ? {Authorization: 'Bearer ' + localStorage.getItem('ptahcad-token')} : {})}});
    const text = await res.text();
    if (!res.ok) {
      let detail = text; try { detail = JSON.parse(text).detail; } catch (e) {}
      dioxus.send(JSON.stringify({error: String(detail)}));
    } else dioxus.send(text);
  } catch (e) { dioxus.send(JSON.stringify({error: String(e)})); }
};
input.click();
"#;

/// Clicks on the scan come back here as `[point, normal]`.
const PICK_JS: &str = r#"
for (let i = 0; i < 200 && !window.roboViewer; i++) await new Promise(r => setTimeout(r, 50));
if (window.roboViewer) window.roboViewer.onPick = (p, n) => dioxus.send([p, n]);
await new Promise(() => {});
"#;

fn options(d: &ScanDraft) -> Value {
    let known: serde_json::Map<String, Value> = ["x", "y", "z"]
        .iter()
        .zip(&d.known)
        .filter_map(|(axis, text)| Some((axis.to_string(), json!(number(text)?))))
        .collect();
    json!({
        "known": known,
        "unit": d.unit,
        "align": d.align,
        "turns": d.turns.iter().map(|(a, q)| json!([a, q])).collect::<Vec<_>>(),
    })
}

/// The mount point and its outward axis: the one pointed, else the centre of
/// the holes on the underside, facing down.
fn mount(d: &ScanDraft) -> ([f64; 3], [f64; 3]) {
    if let Some(m) = d.mount {
        return m;
    }
    let z0 = d
        .preview
        .as_ref()
        .and_then(|p| p["bbox_mm"][0][2].as_f64())
        .unwrap_or(0.0);
    let n = d.holes.len().max(1) as f64;
    let (x, y) = if d.holes.is_empty() {
        (0.0, 0.0)
    } else {
        (
            d.holes.iter().map(|h| h.x).sum::<f64>() / n,
            d.holes.iter().map(|h| h.y).sum::<f64>() / n,
        )
    };
    ([x, y, z0], [0.0, 0.0, -1.0])
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn show(state: AppState, reframe: bool) {
    let d = state.scan.peek().clone();
    let Some(preview) = d.preview.clone() else {
        return;
    };
    let (p, a) = mount(&d);
    let data = json!({
        "mesh": preview["mesh"],
        "holes": d.holes.iter().map(|h| json!({"x": h.x, "y": h.y, "z": h.z, "d": h.d})).collect::<Vec<_>>(),
        "zones": d.zones.iter().map(|z| json!({"center": z.center, "size": z.size})).collect::<Vec<_>>(),
        "mount": [p, a],
        "picking": d.tool != ScanTool::Look,
        "reframe": reframe,
    });
    spawn(async move {
        let eval = document::eval(&call_viewer("setScan"));
        let _ = eval.send(data);
    });
}

/// A new preview from the server: keep it, propose a name from the file.
fn received(mut state: AppState, preview: Value) {
    let mut d = state.scan.peek().clone();
    let file = preview["file"].as_str().unwrap_or("scan").to_string();
    if d.id.is_empty() || d.upload.as_deref() != preview["upload"].as_str() {
        let stem: String = file
            .rsplit_once('.')
            .map(|(s, _)| s)
            .unwrap_or(&file)
            .to_lowercase()
            .chars()
            .map(|c| if c.is_ascii_alphanumeric() { c } else { '_' })
            .collect();
        let stem = stem.trim_matches('_').to_string();
        d.id = if stem.starts_with(|c: char| c.is_ascii_lowercase()) {
            format!("scan_{stem}")
        } else {
            "scan_objet".into()
        };
        d.label = format!("{file} (scan)");
        d.holes.clear();
        d.zones.clear();
        d.mount = None;
        d.known = Default::default();
        // The mass the scan came with: the simulations use it.
        d.mass_g = preview["mass_g"]
            .as_f64()
            .map(|m| m.to_string())
            .unwrap_or_default();
    }
    d.upload = preview["upload"].as_str().map(str::to_string);
    d.preview = Some(preview);
    state.scan.set(d);
    state.status(None);
    show(state, true);
}

/// The vertical holes measured on the scan, ready to be used as mounting holes.
fn measured_holes(preview: &Value) -> Vec<ScanHole> {
    let rounds = preview["measures"]["rounds"].as_array();
    rounds
        .into_iter()
        .flatten()
        .filter(|r| r["kind"] == "hole" && r["axis"] == "z")
        .filter_map(|r| {
            Some(ScanHole {
                x: round2(r["center"][0].as_f64()?),
                y: round2(r["center"][1].as_f64()?),
                z: r["to"].as_f64()?,
                d: round2(r["d"].as_f64()?),
            })
        })
        .collect()
}

/// Unit, axes or turns changed: prepare again. Points picked in the old
/// frame no longer mean anything, so they are cleared.
fn reprepare(mut state: AppState, mut busy: Signal<bool>, mut note: Signal<Option<String>>) {
    let mut d = state.scan.peek().clone();
    let Some(upload) = d.upload.clone() else {
        return;
    };
    if !d.holes.is_empty() || !d.zones.is_empty() || d.mount.is_some() {
        d.holes.clear();
        d.zones.clear();
        d.mount = None;
        note.set(Some(
            "Scan recalculé : trous, zones et repère sont à placer de nouveau.".into(),
        ));
    }
    state.scan.set(d.clone());
    busy.set(true);
    spawn(async move {
        match api::scan_prepare(&upload, options(&d)).await {
            Ok(p) => received(state, p),
            Err(e) => state.status(Some(e)),
        }
        busy.set(false);
    });
}

fn number(v: &str) -> Option<f64> {
    v.trim().replace(',', ".").parse::<f64>().ok()
}

#[component]
pub fn ScanBench() -> Element {
    let mut state = use_context::<AppState>();
    let mut busy = use_signal(|| false);
    let note = use_signal(|| None::<String>);
    let mut saved = use_signal(|| None::<Value>);
    let mut inbox = use_resource(api::scan_inbox);

    // Clicks on the scan, turned into holes, zones or the mount point.
    use_effect(move || {
        spawn(async move {
            let mut eval = document::eval(PICK_JS);
            while let Ok((p, n)) = eval.recv::<([f64; 3], [f64; 3])>().await {
                let mut d = state.scan.peek().clone();
                match d.tool {
                    ScanTool::Look => continue,
                    ScanTool::Hole => {
                        let diameter = d.holes.last().map(|h| h.d).unwrap_or(3.0);
                        d.holes.push(ScanHole {
                            x: p[0],
                            y: p[1],
                            z: p[2],
                            d: diameter,
                        });
                    }
                    ScanTool::Zone => {
                        let s = 20.0;
                        d.zones.push(ScanZone {
                            center: [0, 1, 2].map(|i| round2(p[i] + n[i] * s / 2.0)),
                            size: [s, s, s],
                        });
                    }
                    ScanTool::Mount => d.mount = Some((p, n)),
                }
                state.scan.set(d);
                show(state, false);
            }
        });
    });

    // The view is re-created on each visit of the tab: show the scan again.
    use_effect(move || show(state, true));

    let d = state.scan.read().clone();
    let preview = d.preview.clone();
    let (mp, ma) = mount(&d);

    let import_file = move |_| {
        spawn(async move {
            busy.set(true);
            let mut eval = document::eval(UPLOAD_JS);
            if let Ok(text) = eval.recv::<String>().await {
                let v: Value = serde_json::from_str(&text).unwrap_or_default();
                if let Some(e) = v["error"].as_str() {
                    state.status(Some(format!("scan refusé : {e}")));
                } else if v["cancel"].is_null() {
                    saved.set(None);
                    received(state, v);
                }
            }
            busy.set(false);
        });
    };

    let mut set_tool = move |t: ScanTool| {
        let mut d = state.scan.peek().clone();
        d.tool = t;
        state.scan.set(d);
        show(state, false);
    };

    let mut open_file = move |name: String| {
        busy.set(true);
        spawn(async move {
            match api::scan_from_inbox(&name).await {
                Ok(p) => {
                    saved.set(None);
                    received(state, p)
                }
                Err(e) => state.status(Some(e)),
            }
            busy.set(false);
            inbox.restart();
        });
    };

    let save = move |_| {
        let d = state.scan.peek().clone();
        let Some(upload) = d.upload.clone() else {
            return;
        };
        let (p, a) = mount(&d);
        let meta = json!({
            "id": d.id,
            "label": d.label,
            "category": d.category,
            "mass_g": number(&d.mass_g),
            "holes": d.holes.iter().map(|h| json!({"x": h.x, "y": h.y, "z": h.z, "d": h.d})).collect::<Vec<_>>(),
            "keep_clear": d.zones.iter().map(|z| json!({"center": z.center, "size": z.size})).collect::<Vec<_>>(),
            "mount": p,
            "mount_axis": a,
        });
        busy.set(true);
        spawn(async move {
            match api::scan_save(&upload, options(&d), meta).await {
                Ok(r) => saved.set(Some(r)),
                Err(e) => saved.set(Some(json!({"error": e}))),
            }
            busy.set(false);
        });
    };

    rsx! {
        document::Script { src: VIEWER_JS, r#type: "module" }
        div { class: "workbench scan",
            div { class: "side wide",
                h3 { "Scanner une pièce" }
                p { class: "muted small",
                    "Un objet réel (carte, moteur, batterie) devient un objet de la bibliothèque : son enveloppe scannée, ses trous de fixation et les zones à laisser libres. On le pose ensuite sur le robot, et le compilateur signale les collisions."
                }

                div { class: "report",
                    h4 { "1. Récupérer le scan" }
                    div { class: "row",
                        button { class: "primary", disabled: busy(), onclick: import_file,
                            if busy() { "Traitement…" } else { "Importer un fichier (STL, OBJ, PLY)" }
                        }
                    }
                    match &*inbox.read() {
                        Some(Ok(listing)) => rsx! {
                            p { class: "muted small",
                                "Dossier du scanner : "
                                code { {listing["folder"].as_str().unwrap_or("").to_string()} }
                                if !listing["exists"].as_bool().unwrap_or(false) { " (à créer : y faire exporter le logiciel du scanner)" }
                            }
                            for f in listing["files"].as_array().cloned().unwrap_or_default() {
                                {
                                    let name = f["name"].as_str().unwrap_or("").to_string();
                                    let kb = f["bytes"].as_f64().unwrap_or(0.0) / 1024.0;
                                    rsx! {
                                        div { key: "{name}", class: "row inbox",
                                            span { class: "label", "{name}" }
                                            if let Some(m) = f["mass_g"].as_f64() { span { class: "muted small num", "{m} g" } }
                                            span { class: "muted small num", "{kb:.0} Ko" }
                                            button {
                                                disabled: busy(),
                                                onclick: move |_| open_file(name.clone()),
                                                "Ouvrir"
                                            }
                                        }
                                    }
                                }
                            }
                            button { class: "small", onclick: move |_| inbox.restart(), "Actualiser" }
                        },
                        Some(Err(e)) => rsx! { p { class: "muted small", "Dossier du scanner indisponible : {e}" } },
                        None => rsx! {},
                    }
                }

                if let Some(p) = preview.clone() {
                    div { class: "report",
                        h4 { "2. Mettre d'aplomb" }
                        div { class: "kv",
                            span { "Fichier" } span { {p["file"].as_str().unwrap_or("").to_string()} }
                            span { "Taille" } span { class: "num",
                                {p["size_mm"].as_array().map(|s| s.iter().map(|v| format!("{:.1}", v.as_f64().unwrap_or(0.0))).collect::<Vec<_>>().join(" × ")).unwrap_or_default()} " mm"
                            }
                            span { "Volume" } span { class: "num", {format!("{:.1} cm³", p["volume_mm3"].as_f64().unwrap_or(0.0) / 1000.0)} }
                            span { "Réparation" } span { {p["method"].as_str().unwrap_or("").to_string()} }
                            span { "Réparé à" } span { class: "num", {format!("{} mm près", p["voxel_mm"])} }
                            span { "Triangles" } span { class: "num", {format!("{} (scan : {})", p["triangles"], p["raw"]["triangles"])} }
                        }
                        for (i, w) in p["warnings"].as_array().cloned().unwrap_or_default().iter().enumerate() {
                            p { key: "w{i}", class: "warn small", {w.as_str().unwrap_or("").to_string()} }
                        }
                        div { class: "row",
                            label { "Unité du fichier " }
                            select {
                                value: "{d.unit}",
                                onchange: move |e| {
                                    let mut d = state.scan.peek().clone();
                                    d.unit = e.value();
                                    state.scan.set(d);
                                    reprepare(state, busy, note);
                                },
                                option { value: "auto", "automatique ({p[\"unit\"].as_str().unwrap_or(\"\")})" }
                                option { value: "mm", "mm" }
                                option { value: "cm", "cm" }
                                option { value: "m", "m" }
                                option { value: "in", "pouce" }
                            }
                        }
                        label { class: "small",
                            input {
                                r#type: "checkbox",
                                checked: d.align,
                                onchange: move |e| {
                                    let mut d = state.scan.peek().clone();
                                    d.align = e.checked();
                                    state.scan.set(d);
                                    reprepare(state, busy, note);
                                },
                            }
                            " Aligner sur les axes (le plus long selon X, le plus fin selon Z, côté non scanné en bas)"
                        }
                        div { class: "row",
                            for axis in ["x", "y", "z"] {
                                button {
                                    key: "{axis}",
                                    disabled: busy(),
                                    title: "Quart de tour autour de {axis.to_uppercase()}",
                                    onclick: move |_| {
                                        let mut d = state.scan.peek().clone();
                                        d.turns.push((axis.to_string(), 1));
                                        state.scan.set(d);
                                        reprepare(state, busy, note);
                                    },
                                    "↻ {axis.to_uppercase()}"
                                }
                            }
                            if !d.turns.is_empty() {
                                button {
                                    onclick: move |_| {
                                        let mut d = state.scan.peek().clone();
                                        d.turns.clear();
                                        state.scan.set(d);
                                        reprepare(state, busy, note);
                                    },
                                    "Annuler les rotations"
                                }
                            }
                        }
                        if let Some(n) = note() { p { class: "muted small", "{n}" } }
                    }

                    div { class: "report",
                        h4 { "3. Cotes mesurées" }
                        p { class: "muted small",
                            "Distances entre faces opposées, calculées sur tous les points de chaque face. Une seule cote prise au pied à coulisse corrige l'échelle de tout le scan ; selon Z, elle donne l'épaisseur quand le dessous n'a pas été vu."
                        }
                        table { class: "edit",
                            tr { th { "axe" } th { "scan (mm)" } th { "mesurée à la main" } }
                            for (i, axis) in ["x", "y", "z"].into_iter().enumerate() {
                                tr { key: "k{axis}",
                                    td { {axis.to_uppercase()} }
                                    td { class: "num",
                                        {
                                            p["measures"]["dimensions"].as_array().into_iter().flatten()
                                                .find(|m| m["axis"] == axis)
                                                .and_then(|m| m["size_mm"].as_f64())
                                                .map(|v| format!("{v:.2}"))
                                                .unwrap_or_else(|| "face non vue".into())
                                        }
                                    }
                                    td {
                                        input {
                                            class: "num",
                                            value: "{d.known[i]}",
                                            disabled: busy(),
                                            onchange: move |e| {
                                                let mut d = state.scan.peek().clone();
                                                d.known[i] = e.value();
                                                state.scan.set(d);
                                                reprepare(state, busy, note);
                                            },
                                        }
                                    }
                                }
                            }
                        }
                        if let Some(k) = p["scale_correction"].as_f64() {
                            p { class: "small", {format!("Échelle corrigée de {:+.2} %.", (k - 1.0) * 100.0)} }
                        }
                        {
                            let found = measured_holes(&p);
                            rsx! {
                                if !found.is_empty() {
                                    div { class: "row",
                                        span { class: "small", "{found.len()} trou(s) vertical(aux) mesuré(s)" }
                                        button {
                                            disabled: busy(),
                                            onclick: move |_| {
                                                let mut d = state.scan.peek().clone();
                                                d.holes = found.clone();
                                                state.scan.set(d);
                                                show(state, false);
                                            },
                                            "Les prendre comme trous de fixation"
                                        }
                                    }
                                }
                            }
                        }
                    }

                    div { class: "report",
                        h4 { "4. Contraintes" }
                        p { class: "muted small", "Choisissez un outil puis cliquez sur le scan (glisser fait tourner la vue)." }
                        div { class: "switch tools",
                            for (tool, label) in [(ScanTool::Look, "Regarder"), (ScanTool::Hole, "Trou"), (ScanTool::Zone, "Zone libre"), (ScanTool::Mount, "Repère")] {
                                button {
                                    key: "{label}",
                                    class: if d.tool == tool { "active" } else { "" },
                                    onclick: move |_| set_tool(tool),
                                    "{label}"
                                }
                            }
                        }
                        p { class: "small",
                            b { "Repère de montage : " }
                            span { class: "num", {format!("({:.1}, {:.1}, {:.1}) mm, axe ({:.2}, {:.2}, {:.2})", mp[0], mp[1], mp[2], ma[0], ma[1], ma[2])} }
                            if d.mount.is_none() { span { class: "muted", " (centre des trous, dessous)" } }
                            if d.mount.is_some() {
                                button { class: "small", onclick: move |_| {
                                    let mut d = state.scan.peek().clone(); d.mount = None; state.scan.set(d); show(state, false);
                                }, "Par défaut" }
                            }
                        }
                        if !d.holes.is_empty() {
                            table { class: "edit",
                                tr { th { "trou" } th { "x" } th { "y" } th { "⌀" } th {} }
                                for (i, h) in d.holes.iter().enumerate() {
                                    tr { key: "h{i}",
                                        td { "{i + 1}" }
                                        for (k, v) in [(0usize, h.x), (1, h.y), (2, h.d)] {
                                            td { key: "{k}",
                                                input {
                                                    class: "num",
                                                    value: "{v}",
                                                    onchange: move |e| {
                                                        let Some(x) = number(&e.value()) else { return };
                                                        let mut d = state.scan.peek().clone();
                                                        if let Some(h) = d.holes.get_mut(i) {
                                                            match k { 0 => h.x = x, 1 => h.y = x, _ => h.d = x.max(0.1) }
                                                        }
                                                        state.scan.set(d);
                                                        show(state, false);
                                                    },
                                                }
                                            }
                                        }
                                        td { button { class: "small", onclick: move |_| {
                                            let mut d = state.scan.peek().clone(); d.holes.remove(i); state.scan.set(d); show(state, false);
                                        }, "✕" } }
                                    }
                                }
                            }
                        }
                        if !d.zones.is_empty() {
                            table { class: "edit",
                                tr { th { "zone" } th { "centre x, y, z" } th { "taille x, y, z" } th {} }
                                for (i, z) in d.zones.iter().enumerate() {
                                    tr { key: "z{i}",
                                        td { "{i + 1}" }
                                        for (k, v) in [(0usize, z.center), (1, z.size)] {
                                            td { key: "{k}",
                                                input {
                                                    class: "num wide",
                                                    value: "{v[0]}, {v[1]}, {v[2]}",
                                                    onchange: move |e| {
                                                        let parts: Vec<f64> = e.value().split([',', ';', ' ']).filter_map(number).collect();
                                                        if parts.len() != 3 { return; }
                                                        let mut d = state.scan.peek().clone();
                                                        if let Some(z) = d.zones.get_mut(i) {
                                                            let v = [parts[0], parts[1], parts[2]];
                                                            if k == 0 { z.center = v } else { z.size = v.map(|x| x.abs().max(0.1)) }
                                                        }
                                                        state.scan.set(d);
                                                        show(state, false);
                                                    },
                                                }
                                            }
                                        }
                                        td { button { class: "small", onclick: move |_| {
                                            let mut d = state.scan.peek().clone(); d.zones.remove(i); state.scan.set(d); show(state, false);
                                        }, "✕" } }
                                    }
                                }
                            }
                        }
                    }

                    div { class: "report",
                        h4 { "5. Ajouter à la bibliothèque" }
                        div { class: "kv form",
                            span { "Nom (DSL)" }
                            input { value: "{d.id}", oninput: move |e| { let mut d = state.scan.peek().clone(); d.id = e.value(); state.scan.set(d); } }
                            span { "Libellé" }
                            input { value: "{d.label}", oninput: move |e| { let mut d = state.scan.peek().clone(); d.label = e.value(); state.scan.set(d); } }
                            span { "Catégorie" }
                            input { value: "{d.category}", oninput: move |e| { let mut d = state.scan.peek().clone(); d.category = e.value(); state.scan.set(d); } }
                            span { "Masse (g)" }
                            input { value: "{d.mass_g}", placeholder: "pesée", oninput: move |e| { let mut d = state.scan.peek().clone(); d.mass_g = e.value(); state.scan.set(d); } }
                        }
                        div { class: "row",
                            button { class: "primary", disabled: busy() || d.id.is_empty(), onclick: save, "Ajouter à la bibliothèque" }
                        }
                        if let Some(r) = saved() {
                            if let Some(e) = r["error"].as_str() {
                                p { class: "warn small", "{e}" }
                            } else {
                                {
                                    let id = r["id"].as_str().unwrap_or("").to_string();
                                    rsx! {
                                        p { class: "small",
                                            "Enregistré : "
                                            code { {r["files"].as_array().map(|f| f.iter().filter_map(|x| x.as_str()).collect::<Vec<_>>().join(", ")).unwrap_or_default()} }
                                        }
                                        for (i, dg) in r["diagnostics"].as_array().cloned().unwrap_or_default().iter().enumerate() {
                                            div { key: "d{i}", class: "diag {dg[\"severity\"].as_str().unwrap_or(\"\")}",
                                                span { class: "code", {dg["code"].as_str().unwrap_or("").to_string()} }
                                                span { {dg["message"].as_str().unwrap_or("").to_string()} }
                                            }
                                        }
                                        button {
                                            onclick: move |_| {
                                                state.library_view.set(true);
                                                state.dsl_view.set(false);
                                                state.select(Selection::Library(id.clone()));
                                                state.mode.set(Mode::Modeling);
                                            },
                                            "Voir dans la bibliothèque et l'insérer"
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            div { class: "center",
                div { class: "viewer",
                    div { id: "viewer3d", class: "canvas" }
                    if preview.is_none() {
                        div { class: "viewer-empty", "Importez un scan, ou ouvrez un fichier du dossier du scanner." }
                    }
                    div { class: "caption", "Scan" }
                    if preview.is_some() {
                        div { class: "parts-legend",
                            span { class: "dot avoid", "trous de fixation" }
                            span { class: "dot load", "zones à laisser libres" }
                            span { class: "dot fixed", "repère de montage" }
                        }
                    }
                }
            }
        }
    }
}
