//! Model tree, as in FreeCAD: parameters, constraints, sketches, parts with
//! their construction history (extrusions, unions, differences…), assemblies
//! and laser boxes. Selecting a node changes the central view.

use dioxus::prelude::*;

use crate::api::{self, Block, Expr, Template};
use crate::components::properties::insert;
use crate::state::{AppState, Selection};

#[derive(Clone, PartialEq)]
struct Node {
    key: String,
    icon: &'static str,
    label: String,
    detail: Option<String>,
    selection: Selection,
    children: Vec<Node>,
}

fn icon(function: &str) -> &'static str {
    match function {
        "extrude" => "⬆",
        "revolve" => "⟳",
        "union" => "∪",
        "difference" => "∖",
        "intersection" => "∩",
        "box" => "▣",
        "cylinder" => "◎",
        "sphere" => "●",
        "cone" => "▲",
        "translate" => "↔",
        "rotate" => "↻",
        _ => "ƒ",
    }
}

struct Names {
    sketches: Vec<String>,
    shapes: Vec<(String, Expr)>, // program-level `let` bound to a geometry call
}

/// The construction history of a geometry expression.
fn expr_nodes(part: &str, expr: &Expr, names: &Names, depth: usize) -> Option<Node> {
    if depth > 24 {
        return None;
    }
    match expr {
        Expr::Call {
            function,
            args,
            span,
        } => {
            let children = args
                .iter()
                .filter_map(|a| expr_nodes(part, &a.value, names, depth + 1))
                .collect();
            Some(Node {
                key: format!("{part}:{}", span.start),
                icon: icon(function),
                label: function.clone(),
                detail: None,
                selection: Selection::Node {
                    part: part.into(),
                    span: span.clone(),
                    label: function.clone(),
                },
                children,
            })
        }
        Expr::Text { text, span } => {
            if names.sketches.contains(text) {
                return Some(Node {
                    key: format!("{part}:{}", span.start),
                    icon: "✎",
                    label: text.clone(),
                    detail: Some("esquisse".into()),
                    selection: Selection::Sketch(text.clone()),
                    children: vec![],
                });
            }
            let (_, bound) = names.shapes.iter().find(|(n, _)| n == text)?;
            let inner = expr_nodes(part, bound, names, depth + 1);
            Some(Node {
                key: format!("{part}:{}", span.start),
                icon: inner.as_ref().map(|n| n.icon).unwrap_or("ƒ"),
                label: text.clone(),
                detail: inner.as_ref().map(|n| n.label.clone()),
                selection: Selection::Node {
                    part: part.into(),
                    span: span.clone(),
                    label: text.clone(),
                },
                children: inner.map(|n| n.children).unwrap_or_default(),
            })
        }
        Expr::Tuple { .. } => None,
    }
}

fn value_expr(b: &Block) -> Option<Expr> {
    b.fields
        .iter()
        .find(|f| f.key == "value")
        .and_then(|f| f.expr.clone())
}

fn decl(b: &Block, icon: &'static str) -> Node {
    let detail = b
        .fields
        .iter()
        .find(|f| matches!(f.key.as_str(), "value" | "expr"))
        .map(|f| f.text.clone());
    Node {
        key: format!("d{}", b.span.start),
        icon,
        label: b.name.clone().unwrap_or_else(|| b.label.clone()),
        detail,
        selection: Selection::Decl(b.span.clone()),
        children: vec![],
    }
}

fn build_tree(blocks: &[Block]) -> Vec<(String, Vec<Node>)> {
    let names = Names {
        sketches: blocks
            .iter()
            .filter(|b| b.kind == "sketch")
            .filter_map(|b| b.name.clone())
            .collect(),
        shapes: blocks
            .iter()
            .filter(|b| b.kind == "let")
            .filter_map(|b| match (b.name.clone(), value_expr(b)) {
                (Some(n), Some(e @ Expr::Call { .. })) => Some((n, e)),
                _ => None,
            })
            .collect(),
    };
    let mut functions = vec![];
    let mut params = vec![];
    let mut constraints = vec![];
    let mut sketches = vec![];
    let mut parts = vec![];
    let mut assemblies = vec![];
    let mut lasers = vec![];
    let mut generates = vec![];
    for b in blocks {
        let name = b.name.clone().unwrap_or_default();
        match b.kind.as_str() {
            "param" => params.push(decl(b, "𝑥")),
            "unknown" => params.push(decl(b, "?")),
            "let" => params.push(decl(b, "=")),
            "require" | "prefer" | "minimize" | "maximize" | "assert" => {
                let mut n = decl(b, "⊢");
                n.label = format!("{} {}", b.label, b.name.clone().unwrap_or_default());
                constraints.push(n)
            }
            "sketch" => {
                let constraints = b.children.iter().filter(|c| c.kind == "constrain").count();
                sketches.push(Node {
                    key: format!("s{name}"),
                    icon: "✎",
                    label: name.clone(),
                    detail: Some(format!("{constraints} contraintes")),
                    selection: Selection::Sketch(name),
                    children: vec![],
                })
            }
            "part" | "component" => {
                let mut children: Vec<Node> = b
                    .children
                    .iter()
                    .filter(|c| c.kind == "geometry")
                    .filter_map(|g| g.fields.first().and_then(|f| f.expr.clone()))
                    .filter_map(|e| expr_nodes(&name, &e, &names, 0))
                    .collect();
                children.extend(
                    b.children
                        .iter()
                        .filter(|c| c.kind == "interface")
                        .map(|c| decl(c, "⊕")),
                );
                let material = b
                    .children
                    .iter()
                    .find(|c| c.kind == "material")
                    .and_then(|c| c.fields.first())
                    .map(|f| f.text.clone());
                parts.push(Node {
                    key: format!("p{name}"),
                    icon: if b.kind == "component" { "⚙" } else { "◆" },
                    label: name.clone(),
                    detail: material,
                    selection: Selection::Part(name),
                    children,
                })
            }
            "assembly" => {
                let children = b
                    .children
                    .iter()
                    .filter(|c| matches!(c.kind.as_str(), "instance" | "joint"))
                    .map(|c| {
                        let mut n = decl(c, if c.kind == "joint" { "⚲" } else { "▢" });
                        n.selection = Selection::Assembly(name.clone());
                        n
                    })
                    .collect();
                assemblies.push(Node {
                    key: format!("a{name}"),
                    icon: "⛓",
                    label: name.clone(),
                    detail: None,
                    selection: Selection::Assembly(name),
                    children,
                })
            }
            "import" => functions.push(Node {
                detail: b.fields.first().map(|f| f.text.clone()),
                ..decl(b, "⧉")
            }),
            "fn" => functions.push(Node {
                detail: Some("fonction".into()),
                ..decl(b, "ƒ")
            }),
            "type" => functions.push(Node {
                detail: Some("type".into()),
                ..decl(b, "τ")
            }),
            "laser_cut" => lasers.push(Node {
                key: format!("c{name}"),
                icon: "✂",
                label: name.clone(),
                detail: Some("plaques".into()),
                selection: Selection::Laser(name),
                children: vec![],
            }),
            "generate" => generates.push(Node {
                key: format!("g{name}"),
                icon: "✣",
                label: name.clone(),
                detail: Some("design génératif".into()),
                selection: Selection::Generate(name),
                children: vec![],
            }),
            _ => {}
        }
    }
    [
        ("Bibliothèques et fonctions", functions),
        ("Paramètres", params),
        ("Contraintes", constraints),
        ("Esquisses", sketches),
        ("Pièces", parts),
        ("Assemblages", assemblies),
        ("Découpe laser", lasers),
        ("Design génératif", generates),
    ]
    .into_iter()
    .filter(|(_, n)| !n.is_empty())
    .map(|(g, n)| (g.to_string(), n))
    .collect()
}

/// Give the template's declared name a suffix if the program already uses it.
fn unique_snippet(t: &Template, blocks: &[Block]) -> (String, Option<String>) {
    let mut words = t.snippet.split_whitespace();
    let (Some(_kw), Some(raw)) = (words.next(), words.next()) else {
        return (t.snippet.clone(), None);
    };
    let base: String = raw
        .chars()
        .take_while(|c| c.is_alphanumeric() || *c == '_')
        .collect();
    if base.is_empty() || matches!(t.kind.as_str(), "require" | "minimize") {
        return (t.snippet.clone(), None);
    }
    let taken: Vec<String> = blocks.iter().filter_map(|b| b.name.clone()).collect();
    let name = std::iter::once(base.clone())
        .chain((2..).map(|i| format!("{base}{i}")))
        .find(|n| !taken.contains(n))
        .unwrap_or(base.clone());
    (t.snippet.replacen(&base, &name, 1), Some(name))
}

#[component]
pub fn ModelTree() -> Element {
    let state = use_context::<AppState>();
    let templates = use_resource(api::templates);
    let mut adding = use_signal(|| false);
    let blocks = state.blocks.read().blocks.clone();
    let groups = build_tree(&blocks);
    let program_templates: Vec<Template> = templates
        .read()
        .as_ref()
        .and_then(|r| r.as_ref().ok())
        .map(|t| {
            t.iter()
                .filter(|t| t.context == "program")
                .cloned()
                .collect()
        })
        .unwrap_or_default();

    rsx! {
        div { class: "tree",
            div { class: "tree-head",
                span { "Modèle" }
                div { class: "spacer" }
                button { class: "mini", onclick: move |_| adding.toggle(), if adding() { "×" } else { "+ Ajouter" } }
            }
            if adding() {
                div { class: "palette",
                    for t in program_templates {
                        button {
                            key: "{t.kind}",
                            class: "chip kind-{t.kind}",
                            onclick: {
                                let t = t.clone();
                                let blocks = blocks.clone();
                                move |_| {
                                    let (snippet, name) = unique_snippet(&t, &blocks);
                                    insert(state, snippet, None);
                                    adding.set(false);
                                    if let Some(name) = name {
                                        match t.kind.as_str() {
                                            "sketch" => state.select(Selection::Sketch(name)),
                                            "part" => state.select(Selection::Part(name)),
                                            _ => {}
                                        }
                                    }
                                }
                            },
                            "{t.label}"
                        }
                    }
                }
            }
            if !state.blocks.read().ok {
                p { class: "warn", "Le programme ne s'analyse pas : ouvrez la vue DSL pour le corriger." }
            }
            for (group, nodes) in groups {
                div { key: "{group}", class: "tree-group",
                    div { class: "group-title", "{group}" }
                    for n in nodes {
                        TreeNode { key: "{n.key}", node: n, depth: 0 }
                    }
                }
            }
        }
    }
}

#[component]
fn TreeNode(node: Node, depth: usize) -> Element {
    let state = use_context::<AppState>();
    let mut open = use_signal(|| depth < 3);
    let selected = *state.selection.read() == node.selection;
    let has_children = !node.children.is_empty();
    let selection = node.selection.clone();
    rsx! {
        div { class: "tree-node",
            div {
                class: if selected { "row selected" } else { "row" },
                style: "padding-left: {6 + depth * 14}px",
                onclick: move |_| state.select(selection.clone()),
                span {
                    class: "twisty",
                    onclick: move |e| {
                        e.stop_propagation();
                        open.toggle();
                    },
                    if has_children { if open() { "▾" } else { "▸" } } else { "" }
                }
                span { class: "icon", "{node.icon}" }
                span { class: "label", "{node.label}" }
                if let Some(d) = &node.detail { span { class: "detail", "{d}" } }
            }
            if open() {
                for c in node.children.iter() {
                    TreeNode { key: "{c.key}", node: c.clone(), depth: depth + 1 }
                }
            }
        }
    }
}
