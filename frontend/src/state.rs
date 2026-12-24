//! Shared application state. Every view reads and writes the same program text.

use dioxus::prelude::*;
use gloo_timers::future::TimeoutFuture;
use serde_json::Value;

use crate::api::{self, Blocks, CheckReport, Span};

pub const STARTER: &str = r#"// Bienvenue dans PtahCAD Studio.
// Décrivez la pièce par ses paramètres et ses contraintes : l'arbre et la 3D suivent.
module studio.demo

param width: Length = 40mm in [20mm, 200mm]
param height: Length = 20mm
param thickness: Length = 3mm
param hole_diameter: Length = 3mm
param spacing: Length = 30mm

let hole = cylinder(radius = hole_diameter / 2, height = thickness)

assert holes_fit: spacing + hole_diameter < width

part plate {
    material = PLA
    geometry = difference(
        box(width, height, thickness),
        translate(hole, (-spacing / 2, 0mm, 0mm)),
        translate(hole, (spacing / 2, 0mm, 0mm))
    )
}
"#;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Mode {
    Scan,
    Modeling,
    Optimization,
    Simulation,
    Machining,
}

impl Mode {
    pub const ALL: [Mode; 5] = [
        Mode::Scan,
        Mode::Modeling,
        Mode::Optimization,
        Mode::Simulation,
        Mode::Machining,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Mode::Scan => "Scan",
            Mode::Modeling => "Modélisation",
            Mode::Optimization => "Optimisation",
            Mode::Simulation => "Simulation",
            Mode::Machining => "Usinage",
        }
    }
}

/// Each of the Optimisation, Simulation and Usinage workbenches has a mechanical and an
/// electronic side (PCB placement and routing, circuit simulation, an order).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Domain {
    Mechanical,
    Electronic,
}

impl Domain {
    pub const ALL: [Domain; 2] = [Domain::Mechanical, Domain::Electronic];

    pub fn label(self) -> &'static str {
        match self {
            Domain::Mechanical => "Mécanique",
            Domain::Electronic => "Électronique",
        }
    }
}

/// What is selected in the tree; it decides what the central view shows.
#[derive(Clone, PartialEq, Debug, Default)]
pub enum Selection {
    #[default]
    Nothing,
    /// A declaration without a view of its own (parameter, constraint…), by its span.
    Decl(Span),
    Sketch(String),
    Part(String),
    /// One node of a part's geometry tree (an intermediate CSG step).
    Node {
        part: String,
        span: Span,
        label: String,
    },
    Assembly(String),
    Laser(String),
    /// A ``generate`` block: its regions and result show in the Optimisation tab.
    Generate(String),
    /// An object of the reference library, shown on its own before insertion.
    Library(String),
}

impl Selection {
    /// The scene request this selection needs: (part filter, preview node).
    fn scene_key(&self) -> (Option<String>, Option<(String, Span)>) {
        match self {
            Selection::Part(p) => (Some(p.clone()), None),
            Selection::Node { part, span, .. } => (None, Some((part.clone(), span.clone()))),
            _ => (None, None),
        }
    }
}

/// What is picked by a click on the scan in the Scan tab.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum ScanTool {
    #[default]
    Look,
    Hole,
    Zone,
    Mount,
}

/// A mounting hole pointed on a scan: centre (mm, scan frame) and diameter.
#[derive(Clone, PartialEq, Debug)]
pub struct ScanHole {
    pub x: f64,
    pub y: f64,
    pub z: f64,
    pub d: f64,
}

/// A box the object needs kept clear (connector, airflow), in the scan frame.
#[derive(Clone, PartialEq, Debug)]
pub struct ScanZone {
    pub center: [f64; 3],
    pub size: [f64; 3],
}

/// The scan being turned into a library object, kept across tab switches.
#[derive(Clone, PartialEq, Debug)]
pub struct ScanDraft {
    pub upload: Option<String>,
    /// The last preview from the server: mesh, sizes, repair report.
    pub preview: Option<Value>,
    pub unit: String,
    pub align: bool,
    pub turns: Vec<(String, i32)>,
    /// Overall sizes measured by hand along X, Y and Z, as typed (mm).
    pub known: [String; 3],
    pub tool: ScanTool,
    pub holes: Vec<ScanHole>,
    pub zones: Vec<ScanZone>,
    /// Mount point and outward axis; default: centre of the holes, underside, -Z.
    pub mount: Option<([f64; 3], [f64; 3])>,
    pub id: String,
    pub label: String,
    pub category: String,
    pub mass_g: String,
}

impl Default for ScanDraft {
    fn default() -> Self {
        Self {
            upload: None,
            preview: None,
            unit: "auto".into(),
            align: true,
            turns: Vec::new(),
            known: Default::default(),
            tool: ScanTool::Look,
            holes: Vec::new(),
            zones: Vec::new(),
            mount: None,
            id: String::new(),
            label: String::new(),
            category: "Scans".into(),
            mass_g: String::new(),
        }
    }
}

#[derive(Clone, Copy)]
pub struct AppState {
    /// The program: the single source of truth.
    pub source: Signal<String>,
    pub check: Signal<CheckReport>,
    /// Block projection of the program (feeds the tree and the property panel).
    pub blocks: Signal<Blocks>,
    pub mode: Signal<Mode>,
    pub dsl_view: Signal<bool>,
    /// The left column shows the library of reference objects instead of the tree.
    pub library_view: Signal<bool>,
    pub selection: Signal<Selection>,
    /// Scene shown in the 3D view (meshes, assemblies, laser sheets) for the selection.
    pub scene: Signal<Option<Value>>,
    pub building: Signal<bool>,
    pub agent_open: Signal<bool>,
    /// Errors of the last call (network, server), shown under the diagnostics.
    pub status: Signal<Option<String>>,
    /// The last generative-design run, kept across tab switches.
    pub generative: Signal<Option<api::GenerateJob>>,
    /// Mechanical or electronic side of the Optimisation workbench.
    pub optimization_domain: Signal<Domain>,
    /// Mechanical or electronic side of the Simulation workbench.
    pub simulation_domain: Signal<Domain>,
    /// Mechanical or electronic side of the Usinage workbench.
    pub machining_domain: Signal<Domain>,
    /// The last order of the boards, and the text it was made for, kept across tab switches.
    pub order: Signal<Option<api::Order>>,
    pub ordered: Signal<String>,
    /// The Scan tab's work in progress.
    pub scan: Signal<ScanDraft>,
    generation: Signal<u64>,
}

impl AppState {
    pub fn new() -> Self {
        Self {
            source: Signal::new(STARTER.to_string()),
            check: Signal::new(CheckReport::default()),
            blocks: Signal::new(Blocks::default()),
            mode: Signal::new(Mode::Modeling),
            dsl_view: Signal::new(false),
            library_view: Signal::new(false),
            selection: Signal::new(Selection::Nothing),
            scene: Signal::new(None),
            building: Signal::new(false),
            agent_open: Signal::new(true),
            status: Signal::new(None),
            generative: Signal::new(None),
            optimization_domain: Signal::new(Domain::Mechanical),
            simulation_domain: Signal::new(Domain::Mechanical),
            machining_domain: Signal::new(Domain::Mechanical),
            order: Signal::new(None),
            ordered: Signal::new(String::new()),
            scan: Signal::new(ScanDraft::default()),
            generation: Signal::new(0),
        }
    }

    /// Replace the program text (every view re-derives from it).
    pub fn set_source(mut self, text: String) {
        if *self.source.peek() != text {
            self.source.set(text);
        }
    }

    pub fn select(mut self, selection: Selection) {
        if *self.selection.peek() != selection {
            self.selection.set(selection);
        }
    }

    pub fn status(mut self, error: Option<String>) {
        self.status.set(error);
    }
}

/// Keep the check report, the blocks and the scene in step with the text and
/// the selection. Builds wait for typing to pause; stale answers are dropped.
pub fn use_sync(state: AppState) {
    let AppState {
        mut check,
        mut blocks,
        mut scene,
        mut building,
        mut generation,
        ..
    } = state;

    use_effect(move || {
        let source = state.source.read().clone();
        spawn(async move {
            match api::check(&source).await {
                Ok(report) if *state.source.peek() == source => check.set(report),
                Ok(_) => {}
                Err(e) => state.status(Some(e)),
            }
        });
        let source = state.source.peek().clone();
        spawn(async move {
            if let Ok(b) = api::blocks(&source).await
                && *state.source.peek() == source
            {
                blocks.set(b);
            }
        });
    });

    use_effect(move || {
        let source = state.source.read().clone();
        let selection = state.selection.read().clone();
        let mode = *state.mode.read();
        let needs_3d = !matches!(selection, Selection::Sketch(_)) || mode != Mode::Modeling;
        if !needs_3d || mode == Mode::Scan {
            return;
        }
        let ticket = *generation.peek() + 1;
        generation.set(ticket);
        spawn(async move {
            TimeoutFuture::new(450).await;
            if *generation.peek() != ticket {
                return;
            }
            building.set(true);
            let (part, node) = selection.scene_key();
            let result = match (&part, &node) {
                (_, Some((p, span))) => api::preview(&source, p, span).await,
                _ => api::scene(&source, part.as_deref()).await,
            };
            if *generation.peek() == ticket {
                match result {
                    // Keep the last good view while the program does not build.
                    Ok(s) if s["ok"].as_bool().unwrap_or(false) || scene.peek().is_none() => {
                        scene.set(Some(s));
                        state.status(None);
                    }
                    Ok(_) => {}
                    Err(e) => state.status(Some(e)),
                }
                building.set(false);
            }
        });
    });
}
